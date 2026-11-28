#!/bin/sh
# cutover-tiers.sh - move the live stack from "celery lives inside ta" to the
# split layout (ta = web/API, ta-worker = celery + beat) WITHOUT throwing away the
# task that is running right now.
#
# Why not just run redeploy.sh: the split changes WHERE celery lives, so installing
# it means recreating ta - and the old ta may be holding one long channel extract
# (2026-11-23: @examplechannel had been extracting for 4h). Recreating it to
# install the split would kill that work for a layout change the user cannot see.
#
# So this waits until the queue is genuinely quiet (N consecutive idle polls, not
# one lucky gap between videos), and then hands over to redeploy.sh, which does the
# real work: gate 1b installs the tracked compose file + seeds the frontend mount
# dir, gate 7 recreates only the web tier, gate 9 starts the worker tier.
#
# "Cannot tell" is its own state. Celery not answering is not an idle queue - a wedged
# worker, a broker that is down and a container mid-restart all look like that - so a
# mute worker never counts as an idle poll, and if the last answer before handover is
# not a number the cutover is refused with nothing touched. --now remains the explicit
# override for a human who accepts killing the in-flight task.
#
# usage: cutover-tiers.sh [--now] [--timeout SECONDS] [--poll SECONDS] [--dry-run]
#   --now          cut over immediately even if a task is in flight (KILLS it)
#   --timeout N    stop waiting after N seconds (default 43200 = 12h)
#   --poll N       seconds between queue checks (default 30)
#   --dry-run      report what the queue is doing and exit; touch nothing
#
# Runs on the NAS as root. Idempotent: if the worker tier is already up it says so
# and exits 0, so it is safe to leave in a loop or re-run after a failure.

set -eu

# Site configuration from deploy/ops/ops.env next to this script (git-ignored) when present;
# anything already in the environment wins. Nothing host-specific is committed.
_self_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" 2>/dev/null && pwd -P) || _self_dir=
if [ -n "${_self_dir:-}" ] && [ -r "$_self_dir/ops.env" ]; then
    set -a
    # shellcheck source=/dev/null
    . "$_self_dir/ops.env"
    set +a
fi

APP_DIR=${PHY6_APP_DIR:-$(CDPATH='' cd -- "$(dirname -- "$0")/../.." 2>/dev/null && pwd -P)}
STACK_DIR=${PHY6_STACK_DIR:-$(dirname -- "${APP_DIR:-/nonexistent}")}
[ -d "$APP_DIR/backend" ] || { echo "cutover-tiers: set PHY6_APP_DIR" >&2; exit 78; }
COMPOSE=$STACK_DIR/compose-v060-vpn.yaml
FE_DIR=$STACK_DIR/frontend
CT=ta-v060
CT_WORKER=ta-v060-worker

WAIT_MAX=43200
POLL=30
QUIET_TARGET=3          # consecutive idle polls before we believe it is really done
NOW=0
DRY=0

say() { printf '\n== %s\n' "$*"; }
ok()  { printf '   ok   %s\n' "$*"; }
warn(){ printf '   warn %s\n' "$*"; }
bad() { printf '   FAIL %s\n' "$*" >&2; }
die() { bad "$*"; exit 1; }

while [ $# -gt 0 ]; do
    case $1 in
        --now)     NOW=1 ;;
        --dry-run) DRY=1 ;;
        --timeout) shift; WAIT_MAX=${1:?--timeout needs a value} ;;
        --poll)    shift; POLL=${1:?--poll needs a value} ;;
        -h|--help) awk 'NR>1 && /^set -e/{exit} NR>1{sub(/^# ?/,"");print}' "$0"; exit 0 ;;
        *) die "unknown argument: $1" ;;
    esac
    shift
done

if [ "$(id -u)" != 0 ]; then
    die "run as root on the NAS (docker needs it): ssh <nas> \"sudo sh $0\""
fi
[ -d "$APP_DIR" ] || die "$APP_DIR does not exist"
docker inspect "$CT" >/dev/null 2>&1 || die "$CT is not running - nothing to migrate"

T0=$(date +%s)
STAMP=$(date -u +%Y%m%dT%H%M%SZ)

# --- already done? ---------------------------------------------------------
if docker inspect -f '{{.State.Status}}' "$CT_WORKER" >/dev/null 2>&1; then
    WS=$(docker inspect -f '{{.State.Status}}{{if .State.Health}}/{{.State.Health.Status}}{{end}}' "$CT_WORKER")
    say "worker tier already exists ($CT_WORKER = $WS)"
    ok "nothing to cut over"
    printf '   roll it after a deploy with: %s/deploy/ops/redeploy.sh --worker\n' "$APP_DIR"
    exit 0
fi

# --- how busy is it? ------------------------------------------------------
# One "'id':" per in-flight task in celery's inspect output. Counting them beats
# pattern-matching task names: it does not care what the task is called.
#
# "No answer" is NOT "idle". A wedged worker, a broker that is down, or a container
# still mid-restart all answer nothing, and the first version of this script read that
# as an empty queue and handed over to redeploy - which recreates ta - killing the 4-hour
# extract that celery was in fact still running. So there are three states: a number,
# or '?' meaning "cannot tell". '?' never counts towards the quiet target, the wait
# loop treats it as busy, and a cutover is refused if the last word was '?'.
active_now() {
    if ! docker exec "$CT" timeout 40 celery -A task.celery inspect active >/tmp/phy6-cut-busy 2>/dev/null; then
        echo '?'
        return 0
    fi
    # inspect exits 0 but prints only the "-> node:" header when the worker is up and
    # empty; anything without a node header is not an answer either.
    grep -q '^-> ' /tmp/phy6-cut-busy 2>/dev/null || { echo '?'; return 0; }
    grep -o "'id':" /tmp/phy6-cut-busy 2>/dev/null | wc -l | tr -d ' '
}

# Ask up to 3 times before declaring the worker mute. Three consecutive no-answers is a
# fact about the stack; one is a timeout.
active_confirmed() {
    _try=1
    while [ "$_try" -le 3 ]; do
        _n=$(active_now)
        [ "$_n" != '?' ] && { printf '%s' "$_n"; return 0; }
        [ "$_try" -lt 3 ] && sleep 3
        _try=$((_try + 1))
    done
    printf '%s' '?'
}

first=$(active_confirmed)
say "queue state"
if [ "$first" = '?' ]; then
    warn "celery did not answer 3 times - CANNOT TELL whether a task is in flight"
    warn "not treating that as idle: a cutover now could kill a running extract"
elif [ "$first" = 0 ]; then
    ok "idle right now"
else
    warn "$first task(s) in flight:"
    grep -oE "'name': '[^']+'" /tmp/phy6-cut-busy 2>/dev/null | sed 's/^/        /' | head -5
    grep -oE "'args': \[[^]]*\]" /tmp/phy6-cut-busy 2>/dev/null | sed 's/^/        /' | head -5
fi

if [ "$DRY" = 1 ]; then
    if [ "$first" = '?' ]; then
        printf '\n   dry run: celery CANNOT be asked right now - a real run would wait, not cut over\n'
    fi
    printf '\n   dry run: would wait up to %ss for %s consecutive idle polls, then run redeploy.sh\n' \
        "$WAIT_MAX" "$QUIET_TARGET"
    printf '   would install: %s  ->  %s\n' "$APP_DIR/deploy/compose-v060-vpn.yaml" "$COMPOSE"
    printf '   frontend mount dir: %s (%s entries)\n' "$FE_DIR" \
        "$(find "$FE_DIR" -mindepth 1 -maxdepth 1 2>/dev/null | wc -l | tr -d ' ')"
    exit 0
fi

# --- wait for a real quiet period -----------------------------------------
if [ "$NOW" = 1 ]; then
    warn "--now: cutting over with the queue as it is - an in-flight task will be killed"
elif [ "$first" != 0 ]; then
    say "waiting for the queue to drain (poll ${POLL}s, quiet target ${QUIET_TARGET}, limit ${WAIT_MAX}s)"
    printf '   a running task is NOT interrupted, and "no answer" is NOT counted as idle;\n'
    printf '   this script just waits for the queue to be seen empty %s times in a row\n' "$QUIET_TARGET"
    quiet=0
    while : ; do
        n=$(active_now)
        if [ "$n" = 0 ]; then
            quiet=$((quiet + 1))
        else
            quiet=0
        fi
        printf '   %s  active=%s quiet=%s/%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$n" "$quiet" "$QUIET_TARGET"
        [ "$n" = '?' ] && printf '        (celery gave no answer - cannot tell, not counted as idle)\n'
        [ "$quiet" -ge "$QUIET_TARGET" ] && break
        ELAPSED=$(( $(date +%s) - T0 ))
        if [ "$ELAPSED" -ge "$WAIT_MAX" ]; then
            die "gave up after ${ELAPSED}s - the queue was never seen quiet. Re-run later, or --now to force it (kills the task)."
        fi
        sleep "$POLL"
    done
    ok "queue quiet"
fi

# --- the last word, before anything is torn down --------------------------
# The wait loop can end on a clean poll and a task can start in the next second; and a
# worker that has gone mute must not be mistaken for a drained queue. One more look,
# with retries, and refuse unless the answer is a number.
if [ "$NOW" = 0 ]; then
    FINAL=$(active_confirmed)
    if [ "$FINAL" = '?' ]; then
        die "celery will not answer - cannot prove the queue is idle, so nothing was touched. Fix the worker (or wait for it to come back) and re-run; --now forces the cutover and kills whatever is running."
    fi
    if [ "$FINAL" != 0 ]; then
        die "a task started again ($FINAL in flight) - not cutting over. Re-run once it finishes."
    fi
    ok "confirmed idle immediately before handover"
fi

# --- hand over to the tested deploy path ----------------------------------
# Everything destructive lives in redeploy.sh: it pins the running image as a
# keep-* tag, snapshots db.sqlite3 to a different pool, installs the compose file,
# and recreates ONLY the web tier before starting the worker tier. Re-implementing
# that here would mean two copies of the rollback story to keep in sync.
say "handing over to redeploy.sh (waited $(( $(date +%s) - T0 ))s)"
RID="$STACK_DIR/cutover-$STAMP.log"
printf '   full deploy log: %s\n' "$RID"
if ! sh "$APP_DIR/deploy/ops/redeploy.sh" >"$RID" 2>&1; then
    bad "redeploy failed - see $RID"
    tail -30 "$RID" | sed 's/^/        /' >&2
    exit 1
fi
tail -12 "$RID" | sed 's/^/        /'
ok "redeploy finished clean"

# --- prove the split is real ----------------------------------------------
say "post-cutover proof"
W=$(docker inspect -f '{{.State.Status}}{{if .State.Health}}/{{.State.Health.Status}}{{end}}' "$CT_WORKER" 2>/dev/null || echo missing)
A=$(docker inspect -f '{{.State.Status}}{{if .State.Health}}/{{.State.Health.Status}}{{end}}' "$CT")
printf '   %-16s %s\n' "$CT" "$A"
printf '   %-16s %s\n' "$CT_WORKER" "$W"
if docker exec "$CT_WORKER" timeout 40 celery -A task.celery inspect active >/tmp/phy6-cut-worker 2>/dev/null; then
    ok "celery now answers from $CT_WORKER (not $CT)"
else
    bad "celery does not answer from $CT_WORKER - downloads are stopped, web tier is fine"
    printf '   fix: %s/deploy/ops/redeploy.sh --worker\n' "$APP_DIR"
    exit 1
fi
# The whole point of the split: celery must no longer be a child of the web tier.
INWEB=$(docker exec "$CT" sh -c 'ps ax 2>/dev/null | grep -c "[c]elery -A task" || true' 2>/dev/null | tr -d ' \r')
case $INWEB in
    0) ok "no celery process left inside $CT - the tiers are really split" ;;
    '') warn "could not list processes in $CT - split unverified (check by hand)" ;;
    *) bad "$INWEB celery process(es) still running inside $CT - the old command is still in use";;
esac
WEB=$(docker exec "$CT" curl -sf -o /dev/null -w '%{http_code}' http://localhost:8000/api/health/ 2>/dev/null || echo '?')
printf '   web health endpoint: %s\n' "$WEB"
[ "$WEB" = 200 ] || { bad "web tier is not answering /api/health/"; exit 1; }
printf '   frontend mount: '; docker exec "$CT" sh -c 'test -f /app/static/.phy6-frontend-mount && echo "ACTIVE (host dir)" || echo "not mounted (image copy)"'
say "done in $(( $(date +%s) - T0 ))s - web tier and worker tier now have independent lifecycles"
printf '   next frontend change:  deploy/ops/frontend-deploy.sh   (never touches a container)\n'
printf '   next backend change:   deploy/ops/redeploy.sh          (recreates ta only, worker keeps downloading)\n'
printf '   roll the worker later: deploy/ops/redeploy.sh --worker  (refuses while the queue is busy)\n'
