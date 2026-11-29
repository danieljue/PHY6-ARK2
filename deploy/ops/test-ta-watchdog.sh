#!/bin/sh
# test-ta-watchdog.sh - prove the tier-aware decision table with a fake docker.
#
# The watchdog is the one script that REBOOTS things on its own, so "it looks
# right" is not good enough: it once restarted ta-v060 to cure a wedged worker,
# which after the tier split would kill the web tier and any download while
# leaving the actual problem untouched. This runs the real script against a stub
# `docker` and asserts which container gets restarted.
#
#   sh deploy/ops/test-ta-watchdog.sh        # exits non-zero on any failure

set -u
HERE=$(cd "$(dirname "$0")" && pwd)
WD=$HERE/ta-watchdog.sh
[ -f "$WD" ] || { echo "missing $WD"; exit 1; }

TMP=$(mktemp -d "${TMPDIR:-/tmp}/phy6-wdtest.XXXXXX") || exit 1
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin"

# The stub decides from FAKE_* env vars and records every restart it is asked for.
cat >"$TMP/bin/docker" <<'STUB'
#!/bin/sh
# Stub docker. Handles both `inspect <ct>` and `inspect -f <tmpl> <ct>`:
# the watchdog asks for the template form when deciding whether a tier is
# still booting, and must not mistake a booting container for a dead one.
echo "$*" >>"$FAKE_CALLS"
if [ "$1" = inspect ]; then
    if [ "$2" = "-f" ]; then
        case $4 in        # docker inspect -f <template> <container>
            ta-v060-worker) echo "${FAKE_WORKER_STATUS:-running|healthy}"; exit 0 ;;
            ta-v060)        echo "${FAKE_WEB_STATUS:-running|healthy}";    exit 0 ;;
            *) exit 1 ;;
        esac
    fi
    case $2 in
        ta-v060-worker) [ "${FAKE_WORKER_EXISTS:-1}" = 1 ] || exit 1
                        echo 'running'; exit 0 ;;
        ta-v060)        echo 'running'; exit 0 ;;
        *) exit 1 ;;
    esac
fi
if [ "$1" = exec ]; then
    ct=$2; shift 2
    case $ct in
        ta-v060-redis)
            # The broker has requirepass set, so an unauthenticated ping answers NOAUTH.
            # Model that here: a fake that answers PONG to anything cannot fail the way
            # production failed, and this suite certified a probe that never passed.
            case "$*" in
                *redis-cli*-a*) [ "${FAKE_REDIS:-1}" = 1 ] && echo PONG ;;
                *) echo 'NOAUTH Authentication required.' ;;
            esac ;;
        ta-v060-worker)
            case "$*" in
                *celery*) [ "${FAKE_WORKER:-1}" = 1 ] && echo '{"celery@x": {"ok": "pong"}}' ;;
            esac ;;
        ta-v060)
            case "$*" in
                *health*) [ "${FAKE_WEB:-1}" = 1 ] && echo '{"status":"online"}' || exit 1 ;;
            esac ;;
    esac
    exit 0
fi
if [ "$1" = restart ]; then
    echo "$2" >>"$FAKE_RESTARTS"
fi
exit 0
STUB
chmod +x "$TMP/bin/docker"

pass=0; fail=0
tick() {                        # tick <FAKE_ENV...> -> runs the watchdog once
    rm -f "$TMP/calls" "$TMP/restarts"
    env -i PATH="$TMP/bin:$PATH" HOME="$TMP" \
        FAKE_CALLS="$TMP/calls" FAKE_RESTARTS="$TMP/restarts" \
        STATE_DIR="$TMP/state" LOG_FILE="$TMP/log" "$@" \
        sh "$WD"
    cat "$TMP/restarts" 2>/dev/null || true
}

check() {                       # check <label> <expected-restart-or-EMPTY> <env...>
    label=$1; want=$2; shift 2
    # two consecutive failures are required before any action
    tick "$@" >/dev/null
    got=$(tick "$@" | tr -d '\r' | paste -sd, -)
    if [ "$got" = "$want" ]; then
        printf '   ok   %-52s -> restart [%s]\n' "$label" "${got:-none}"
        pass=$((pass + 1))
    else
        printf '   FAIL %-52s -> restart [%s], wanted [%s]\n' "$label" "${got:-none}" "${want:-none}"
        fail=$((fail + 1))
    fi
    rm -f "$TMP"/state.* "$TMP/log"
}

echo "== watchdog decision table (fake docker, real script)"
check "everything healthy"                    ""     FAKE_REDIS=1 FAKE_WORKER=1 FAKE_WEB=1
check "broker down"                           "ta-v060-redis" FAKE_REDIS=0
check "worker wedged, web fine"               "ta-v060-worker" FAKE_REDIS=1 FAKE_WORKER=0 FAKE_WEB=1
check "web dead, worker fine"                 "ta-v060"       FAKE_REDIS=1 FAKE_WORKER=1 FAKE_WEB=0
check "worker container missing (pre-split)"  "ta-v060"       FAKE_REDIS=1 FAKE_WORKER=1 FAKE_WEB=0 FAKE_WORKER_EXISTS=0
check "worker booting (health=starting)"      ""     FAKE_REDIS=1 FAKE_WORKER=0 FAKE_WEB=1 FAKE_WORKER_STATUS='running|starting'
check "worker restarting"                     ""     FAKE_REDIS=1 FAKE_WORKER=0 FAKE_WEB=1 FAKE_WORKER_STATUS='restarting|none'

# The one that matters: a wedged worker must NEVER restart the web tier.
rm -f "$TMP"/state.* "$TMP/log"
tick FAKE_REDIS=1 FAKE_WORKER=0 FAKE_WEB=1 >/dev/null
got=$(tick FAKE_REDIS=1 FAKE_WORKER=0 FAKE_WEB=1 | tr -d '\r')
if [ "$got" = "ta-v060-worker" ]; then
    printf '   ok   %-52s -> restart [%s]\n' "wedged worker never restarts ta-v060" "$got"
    pass=$((pass + 1))
else
    printf '   FAIL %-52s -> restart [%s]\n' "wedged worker never restarts ta-v060" "${got:-none}"
    fail=$((fail + 1))
fi

printf '\n   %s passed, %s failed\n' "$pass" "$fail"
[ "$fail" = 0 ]
