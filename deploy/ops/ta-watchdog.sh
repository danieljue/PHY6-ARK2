#!/bin/sh
# PHY6: TubeArchivist watchdog.
#
# /api/health/ only proves Django is answering. The celery worker can be fully
# wedged - broker unreachable, pool dead, message stuck - while the web tier
# reports green. That exact state has occurred here: worker parked in
# epoll_wait, LLEN celery = 1, `inspect ping` silent, health 200.
#
# So this pings the WORKER and the BROKER, and restarts only after TWO
# consecutive failures, with a cooldown, so a momentary blip cannot cause a
# restart loop. A restart is safe: tasks are acked late, so an interrupted
# download is requeued rather than lost.
#
# Read-only apart from `docker restart`. Deletes nothing.

set -u

CT=ta-v060
RD=ta-v060-redis
STATE=/root/.phy6-ta-watchdog
LOG=/root/phy6-ta-watchdog.log
COOLDOWN=900        # seconds between restarts
MAXFAIL=2           # consecutive worker failures before acting

DC="$(command -v docker || echo /usr/bin/docker)"

log() {
    printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >>"$LOG"
}

# single instance
if ! mkdir "$STATE.lock" 2>/dev/null; then
    exit 0
fi
trap 'rmdir "$STATE.lock" 2>/dev/null' EXIT

fails=0
[ -f "$STATE.fails" ] && fails=$(cat "$STATE.fails" 2>/dev/null || echo 0)
last=0
[ -f "$STATE.last" ] && last=$(cat "$STATE.last" 2>/dev/null || echo 0)
now=$(date +%s)

# --- broker ---------------------------------------------------------------
redis_ok=0
if "$DC" exec "$RD" redis-cli ping 2>/dev/null | grep -q PONG; then
    redis_ok=1
fi

# --- worker ---------------------------------------------------------------
worker_ok=0
if [ "$redis_ok" = "1" ]; then
    if "$DC" exec "$CT" sh -c \
        'cd /app && timeout 40 /opt/venv/bin/celery -A task.celery inspect ping' \
        2>/dev/null | grep -q pong; then
        worker_ok=1
    fi
fi

# --- web ------------------------------------------------------------------
web_ok=0
if "$DC" exec "$CT" sh -c 'curl -fsS -m 10 http://localhost:8000/api/health/' \
    >/dev/null 2>&1; then
    web_ok=1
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

if [ "$redis_ok" = "0" ]; then
    log "ACTION restarting broker $RD"
    "$DC" restart "$RD" >/dev/null 2>&1
else
    log "ACTION restarting $CT"
    "$DC" restart "$CT" >/dev/null 2>&1
fi

echo "$now" >"$STATE.last"
echo 0 >"$STATE.fails"
log "restart issued; counter reset"

exit 0
