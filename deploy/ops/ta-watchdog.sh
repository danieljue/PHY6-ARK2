#!/bin/sh
# PHY6: TubeArchivist watchdog.
#
# Two tiers now (2026-11-23): ta-v060 is web/API only, ta-v060-worker owns celery.
# That split matters here, because the original watchdog restarted ta-v060 to cure
# a wedged worker - which was correct when celery lived inside ta, and is now both
# useless (it does not touch the worker) and destructive (it kills the web tier and
# any download in flight for nothing).
#
# /api/health/ only proves Django is answering. The celery worker can be fully
# wedged - broker unreachable, pool dead, message stuck - while the web tier
# reports green. That exact state has occurred here: worker parked in
# epoll_wait, LLEN celery = 1, `inspect ping` silent, health 200.
#
# So this pings the WORKER and the BROKER, restarts ONLY the tier that is broken,
# and only after TWO consecutive failures with a cooldown, so a momentary blip or a
# boot in progress cannot cause a restart loop. A restart is safe: tasks are acked
# late, so an interrupted download is requeued rather than lost.
#
# Read-only apart from `docker restart`. Deletes nothing.

set -u

CT=${CT:-ta-v060}                  # web/API tier
CTW=${CTW:-ta-v060-worker}          # celery + beat
RD=${RD:-ta-v060-redis}
STATE=${STATE_DIR:-/root/.phy6-ta-watchdog}
LOG=${LOG_FILE:-/root/phy6-ta-watchdog.log}
COOLDOWN=900        # seconds between restarts
MAXFAIL=2           # consecutive worker failures before acting

DC="$(command -v docker || echo /usr/bin/docker)"

log() {
    printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >>"$LOG"
}

# single instance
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

fails=0
[ -f "$STATE.fails" ] && fails=$(cat "$STATE.fails" 2>/dev/null || echo 0)
last=0
[ -f "$STATE.last" ] && last=$(cat "$STATE.last" 2>/dev/null || echo 0)
now=$(date +%s)

# A container that is created/restarting, or still in health start_period, is not
# broken - it is booting. Judging it would restart it mid-boot forever.
# Returns 0 = booting, 1 = running and judgeable, 2 = docker could not answer.
# The 2 matters: `st=$(...) || return 0` made a container that does not exist (deleted,
# renamed, never created) indistinguishable from one that is booting, so every run logged
# "booting" and exited 0 and the missing tier was never restarted or reported.
booting() {
    st=$("$DC" inspect -f '{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$1" 2>/dev/null) || return 2
    [ -n "$st" ] || return 2
    case $st in
        created*|restarting*|*'|starting') return 0 ;;
    esac
    return 1
}

# --- broker ---------------------------------------------------------------
# The broker requires a password, so a bare `redis-cli ping` answers NOAUTH and this
# probe failed on every run since the day it was installed: redis_ok stayed 0, every
# check was a FAIL, and the cooldown let it restart redis every fifteen minutes. Each
# of those restarts dropped the worker's broker connection, kombu could not rebuild its
# pool and the celery consumer died with AttributeError('NoneType' ... 'hostname') -
# which looks exactly like the wedge this script exists to catch. The guard was
# manufacturing the fault it was reporting.
# Take the password from the container's own environment, the way its healthcheck does,
# so no secret is handled here or written anywhere.
redis_ok=0
if "$DC" exec "$RD" sh -c 'redis-cli -a "$REDIS_PASSWORD" --no-auth-warning ping' \
    2>/dev/null | grep -q PONG; then
    redis_ok=1
fi

# --- worker ---------------------------------------------------------------
# Pre-cutover there is no worker container and celery runs inside ta: fall back to
# $CT so this script is correct on both layouts instead of crying wolf until the
# split lands.
WEXEC=$CTW
"$DC" inspect "$CTW" >/dev/null 2>&1 || WEXEC=$CT

worker_ok=0
if [ "$redis_ok" = "1" ] && ! booting "$WEXEC"; then
    if "$DC" exec "$WEXEC" sh -c \
        'cd /app && timeout 40 /opt/venv/bin/celery -A task.celery inspect ping' \
        2>/dev/null | grep -q pong; then
        worker_ok=1
    fi
elif [ "$redis_ok" = "1" ]; then
    log "worker tier ($WEXEC) is booting - not judging it this round"
    exit 0
fi

# --- web ------------------------------------------------------------------
web_ok=0
if ! booting "$CT"; then
    if "$DC" exec "$CT" sh -c 'curl -fsS -m 10 http://localhost:8000/api/health/' \
        >/dev/null 2>&1; then
        web_ok=1
    fi
else
    log "web tier ($CT) is booting - not judging it this round"
    exit 0
fi

if [ "$redis_ok" = "1" ] && [ "$worker_ok" = "1" ] && [ "$web_ok" = "1" ]; then
    [ "$fails" != "0" ] && log "recovered (clearing $fails failure(s))"
    echo 0 >"$STATE.fails"
    exit 0
fi

fails=$((fails + 1))
echo "$fails" >"$STATE.fails"
log "FAIL redis=$redis_ok worker=$worker_ok web=$web_ok (consecutive=$fails)"

if [ "$fails" -lt "$MAXFAIL" ]; then
    exit 0
fi

if [ $((now - last)) -lt "$COOLDOWN" ]; then
    log "cooldown active ($((now - last))s since last restart) - not restarting"
    exit 0
fi

# Restart the broken tier, and only it. Web comes back in ~12s; the worker keeps
# its queue (redis is the broker) so a restart requeues the interrupted task.
if [ "$redis_ok" = "0" ]; then
    target=$RD
elif [ "$worker_ok" = "0" ]; then
    target=$WEXEC
else
    target=$CT
fi

log "ACTION restarting $target"
# The restart is the whole action. Writing the cooldown and resetting the counter after a
# failed restart told the next run "handled" and suppressed every retry for $COOLDOWN seconds
# while the tier stayed down -- a silent 15-minute outage recorded as a recovery.
if "$DC" restart "$target" >/dev/null 2>&1; then
    echo "$now" >"$STATE.last"
    echo 0 >"$STATE.fails"
    log "restart issued; counter reset"
else
    log "CRITICAL: restart of $target FAILED - tier is still down and no cooldown was recorded"
    exit 1
fi

exit 0
