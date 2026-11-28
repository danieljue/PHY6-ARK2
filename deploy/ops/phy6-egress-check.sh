#!/bin/sh
# PHY6: egress leak guard for the TubeArchivist stack.
#
# The archive must never talk to YouTube from the home IP. gluetun is a hard
# compose dependency, so a tunnel failure normally means nothing starts - but a
# container can also lose its namespace, or gluetun can come up "healthy" and
# still route directly. This checks the only thing that matters: the address
# the archive's traffic actually leaves from.
#
# BOTH TIERS ARE CHECKED, worker first. That ordering is not cosmetic: every
# YouTube request - yt-dlp, thumbnails, comments, subtitles - is issued by the
# celery worker (task/tasks.py), not by the web container. Probing only the web
# tier proved nothing about the process that actually scrapes, so a worker
# recreated without network_mode: service:vpn would scrape from the home IP
# forever while this script reported ok.
#
# WHY A SINGLE MATCH IS NOT ENOUGH TO STOP ANYTHING
# ------------------------------------------------
# The containers are restart: unless-stopped. `docker stop` on them is permanent
# until a human runs `docker start`, so a false positive does not cost a restart -
# it takes the archive down and leaves it down. The reference address was a file
# (/root/.phy6-home-ip) written once: after an ordinary ISP re-lease that file is
# stale, and a tier leaving from any address that happens to equal it looked like
# a leak. So:
#   * the reference is the LIVE host address, fetched from the host itself each
#     run; the file is only a fallback, and a disagreement is logged as stale
#   * a tier is a suspect only if a second, independent probe reports the same
#     address seconds later
#   * containment needs CONFIRM consecutive suspect runs (default 3, i.e. 45 min
#     at */15), not one
#   * whatever this script stops is recorded and started again on the first clean
#     run - the guard knows what it took down
#   * no reference and no answer is inconclusive: log and do nothing
#
# Sequence on a confirmed leak: restart the VPN namespace, re-check after a settle,
# then (only after CONFIRM runs and a re-probe) stop the leaking tier(s), worker
# first. It deletes nothing and never edits config.
#
# CONFIG: env wins, then deploy/ops/ops.env next to this script (git-ignored).
#   EGRESS_CONFIRM   consecutive confirmed runs before stopping  default 3
#   HOME_IP_FILE     cached home address, fallback only        /root/.phy6-home-ip
#   LOG, STATE, SETTLE                                          as before

set -u

# Site configuration from deploy/ops/ops.env next to this script, when present. The
# installed copy lives in /root, where there is no ops.env - the defaults below stand.
_self_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" 2>/dev/null && pwd -P) || _self_dir=
if [ -n "${_self_dir:-}" ] && [ -r "$_self_dir/ops.env" ]; then
    set -a
    # shellcheck source=/dev/null
    . "$_self_dir/ops.env"
    set +a
fi

CT_WEB=${CT_WEB:-ta-v060}
CT_WORKER=${CT_WORKER:-ta-v060-worker}
VPN=${VPN:-ta-v060-vpn}
HOME_IP_FILE=${HOME_IP_FILE:-/root/.phy6-home-ip}
STATE=${STATE:-/root/.phy6-egress}
LOG=${LOG:-/root/phy6-egress.log}
SETTLE=${SETTLE:-20}
CONFIRM=${EGRESS_CONFIRM:-3}
STOPPED="$STATE.stopped"    # tiers this guard stopped, one per line
STRIKES="$STATE.strikes"    # consecutive runs that confirmed a leak
PROBE="$CT_WORKER $CT_WEB"

case $CONFIRM in
    ''|*[!0-9]*|0) CONFIRM=3 ;;
esac

DC="$(command -v docker || echo /usr/bin/docker)"

log() {
    printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >>"$LOG"
}

reading() {   # reading FILE DEFAULT - an integer, never empty
    v=$(cat "$1" 2>/dev/null | tr -dc '0-9' | head -c 6)
    printf '%s' "${v:-$2}"
}

# Single instance -- but a lock left behind by a SIGKILL, an OOM or a reboot used to make
# every later cron run exit 0 in silence, so the guard looked healthy while it had stopped
# guarding anything. Take the lock over when the pid that held it is gone.
if ! mkdir "$STATE.lock" 2>/dev/null; then
    _owner=$(cat "$STATE.lock/pid" 2>/dev/null || echo "")
    if [ -n "${_owner:-}" ] && kill -0 "$_owner" 2>/dev/null; then
        exit 0
    fi
    log "stale lock: owner ${_owner:-unknown} is not running - taking it over"
    rm -rf "$STATE.lock" 2>/dev/null
    mkdir "$STATE.lock" 2>/dev/null || exit 0
fi
printf '%s\n' "$$" >"$STATE.lock/pid" 2>/dev/null || true
trap 'rm -rf "$STATE.lock" 2>/dev/null' EXIT

# --- what does this host look like from outside? ---------------------------
# The live answer beats the cache: a stale file is the false positive this guard
# used to act on. The file is not rewritten here (redeploy.sh reads it), only
# reported, so a human decides whether the ISP really re-leased.
host_ip() {
    curl -sS -m 10 https://api.ipify.org 2>/dev/null | tr -d '\r\n '
}

cached_ip() {
    [ -r "$HOME_IP_FILE" ] && tr -d '\r\n ' <"$HOME_IP_FILE"
}

REF=$(host_ip)
if [ -n "$REF" ]; then
    CACHED=$(cached_ip)
    if [ -n "$CACHED" ] && [ "$CACHED" != "$REF" ]; then
        log "WARN home-ip cache is stale ($CACHED) - this host leaves from $REF; using the live value (refresh $HOME_IP_FILE to silence this)"
    fi
else
    REF=$(cached_ip)
    if [ -n "$REF" ]; then
        log "inconclusive: host address unknown - falling back to the cached $REF, and requiring ${CONFIRM} consecutive runs"
    fi
fi
if [ -z "${REF:-}" ]; then
    log "inconclusive: no host address from either the network or $HOME_IP_FILE - doing nothing"
    exit 0
fi

# --- start the VPN if it is down (unchanged, bounded) ----------------------
if ! "$DC" inspect -f '{{.State.Running}}' "$VPN" 2>/dev/null | grep -q true; then
    log "CRITICAL: $VPN not running - starting it"
    "$DC" start "$VPN" >/dev/null 2>&1 || true
    sleep "$SETTLE"
fi

egress() {
    "$DC" exec "$1" curl -sS -m 12 https://api.ipify.org 2>/dev/null | tr -d '\r\n '
}

# Prints "container ip" for every RUNNING tier whose traffic leaves from the reference.
# Inconclusive tiers are logged and skipped, never treated as a leak.
find_leaks() {
    for c in $PROBE; do
        if ! "$DC" inspect -f '{{.State.Running}}' "$c" 2>/dev/null | grep -q true; then
            log "skip: $c not running"
            continue
        fi
        ip=$(egress "$c")
        if [ -z "$ip" ]; then
            log "inconclusive: $c produced no egress IP (tunnel-broken or IP service down)"
            continue
        fi
        if [ "$ip" = "$REF" ]; then
            printf '%s %s\n' "$c" "$ip"
        else
            log "ok: $c egress $ip"
        fi
    done
}

# Second, independent probe. A single odd answer (DNS hiccup, IP service returning a
# cached value, one curl reusing a stale connection) must not be able to stop a tier.
confirm_leaks() {
    _out=""
    for _c in $1; do
        _first=$(printf '%s\n' "$2" | awk -v c="$_c" '$1 == c {print $2}')
        sleep 2
        _again=$(egress "$_c")
        if [ -n "$_again" ] && [ "$_again" = "$_first" ] && [ "$_again" = "$REF" ]; then
            _out="$_out $_c:$_again"
        else
            log "unconfirmed: $_c reported $_first then '${_again:-no answer}' - not acting on it"
        fi
    done
    printf '%s' "$_out" | sed 's/^ *//'
}

# --- recovery: start back anything this guard stopped ----------------------
if [ -s "$STOPPED" ]; then
    log "guarded tiers were stopped earlier: $(tr '\n' ' ' <"$STOPPED")- re-checking before restart"
    _held=$(tr '\n' ' ' <"$STOPPED")
    LEAKS=$(find_leaks)
    if [ -n "$LEAKS" ]; then
        log "still leaking ($(printf '%s' "$LEAKS" | tr '\n' ' '))- leaving the stopped tiers down"
        exit 0
    fi
    _failed=""
    for c in $_held; do
        log "recovery: starting $c"
        "$DC" start "$c" >/dev/null 2>&1 || { log "CRITICAL: could not start $c"; _failed="$_failed $c"; }
    done
    sleep "$SETTLE"
    AFTER=$(find_leaks)
    if [ -n "$AFTER" ]; then
        CONFIRMED=$(confirm_leaks "$(printf '%s\n' "$AFTER" | awk '{print $1}')" "$AFTER")
        if [ -z "$CONFIRMED" ]; then
            # One odd answer is not a reason to take the archive down a second time.
            log "recovery: the leak did not repeat - leaving the restarted tiers running and watching"
            rm -f "$STOPPED" "$STRIKES"
            exit 0
        fi
        log "CRITICAL: a restarted tier leaks ($CONFIRMED)- containing again"
        : >"$STOPPED"
        _any=""
        _stoplist=$(printf '%s' "$CONFIRMED" | tr ' ' '\n' | cut -d: -f1)
        for c in $PROBE; do
            case " $(printf '%s' "$_stoplist" | tr '\n' ' ') " in
                *" $c "*) ;;
                *) continue ;;
            esac
            if "$DC" stop "$c" >/dev/null 2>&1; then
                printf '%s\n' "$c" >>"$STOPPED"
                _any=1
            else
                log "CRITICAL: failed to stop $c - the leak is NOT contained"
            fi
        done
        [ -n "$_any" ] || rm -f "$STOPPED"
        exit 0
    fi
    _still=""
    for c in $_failed; do
        printf '%s\n' "$c" >>"$STOPPED"
        _still=1
    done
    [ -n "$_still" ] || rm -f "$STOPPED"
    rm -f "$STRIKES"
    log "recovered: no tier is on $REF - restarted: $(printf '%s' "$_held" | tr '\n' ' ')"
    exit 0
fi

# --- normal run ------------------------------------------------------------
LEAKS=$(find_leaks)
if [ -z "$LEAKS" ]; then
    rm -f "$STRIKES"
    exit 0
fi

CONFIRMED=$(confirm_leaks "$(printf '%s\n' "$LEAKS" | awk '{print $1}')" "$LEAKS")
if [ -z "$CONFIRMED" ]; then
    log "suspect on $(printf '%s' "$LEAKS" | tr '\n' ' ')but it did not repeat - not acting"
    exit 0
fi

STRIKE=$(( $(reading "$STRIKES" 0) + 1 ))
printf '%s\n' "$STRIKE" >"$STRIKES"
log "LEAK confirmed ($CONFIRMED) strike $STRIKE/$CONFIRM - restarting $VPN"
"$DC" restart "$VPN" >/dev/null 2>&1 || true
sleep "$SETTLE"

LEAKS=$(find_leaks)
if [ -z "$LEAKS" ]; then
    log "recovered: no tier is on $REF after the VPN restart"
    rm -f "$STRIKES"
    exit 0
fi

if [ "$STRIKE" -lt "$CONFIRM" ]; then
    log "still on $REF after the VPN restart, but strike $STRIKE/$CONFIRM - warning only, stopping nothing yet (tiers: $(printf '%s' "$LEAKS" | tr '\n' ' '))"
    exit 0
fi

# Containment, and only now. Stop the leaking tiers, worker first, record them so the
# next clean run can start them again.
: >"$STOPPED"
for c in $PROBE; do
    case " $LEAKS " in
        *" $c "*) ;;
        *) continue ;;
    esac
    log "CRITICAL: $c is still on $REF after $CONFIRM confirmed runs - STOPPING it to contain"
    if "$DC" stop "$c" >/dev/null 2>&1; then
        printf '%s\n' "$c" >>"$STOPPED"
    else
        log "CRITICAL: failed to stop $c - the leak is NOT contained"
    fi
done
rm -f "$STRIKES"
exit 0
