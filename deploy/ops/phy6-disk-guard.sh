#!/bin/sh
# PHY6: disk guard for the TubeArchivist archive.
#
# The application refuses to start or continue downloads below a floor
# (backend/common/src/phy6_budget.py), but that only covers what the application does.
# This covers everything else: an index rebuild, Elasticsearch's own growth, a stray
# copy, or a media tree growing while nobody is watching.
#
# Sequence when the dataset drops below HARD_FLOOR_TB:
#   1. log CRITICAL
#   2. stop the app container (ta-v060) - containment beats availability
#   3. leave Elasticsearch and Redis running, so nothing is corrupted mid-write
# It never restarts the container by itself: restarting into a full pool is how you
# get a crash loop. Space must be freed deliberately, then `docker start ta-v060`.
#
# It also watches the Elasticsearch setting that turns a full disk into a read-only
# archive: the flood-stage watermark (default 95 %). If any index is already flagged
# read-only_allow_delete, that is logged as CRITICAL with the recovery command.
#
# Deletes nothing. Edits no config. Unknown values are treated as inconclusive.
#
# Config: /root/.phy6-disk.conf (optional)
#   WARN_TB=1.5
#   HARD_FLOOR_TB=0.5
#   DATASET=/srv/archive
#   DRY_RUN=0

set -u

# Site configuration from deploy/ops/ops.env next to this script (git-ignored) when present;
# anything already in the environment wins. Nothing host-specific is committed.
_self_dir=$(CDPATH= cd -- "$(dirname -- "$0")" 2>/dev/null && pwd -P) || _self_dir=
if [ -n "${_self_dir:-}" ] && [ -r "$_self_dir/ops.env" ]; then
    set -a
    . "$_self_dir/ops.env"
    set +a
fi

DATASET=${DATASET:-/srv/archive}
# Defaults, not assignments: ops.env above is the documented site config, and a DRY_RUN=1 or a
# custom threshold placed there used to be overwritten one line later -- which is how a guard
# that was supposed to rehearse instead stopped the app container.
WARN_TB=${WARN_TB:-1.5}
HARD_FLOOR_TB=${HARD_FLOOR_TB:-0.5}
DRY_RUN=${DRY_RUN:-0}
[ -f /root/.phy6-disk.conf ] && . /root/.phy6-disk.conf

CT=ta-v060
ES=ta-v060-es
STATE=/root/.phy6-disk
LOG=/root/phy6-disk.log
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

# --- free space on the dataset the containers actually write to ---------------
read -r TOTAL_BYTES AVAIL_BYTES <<EOF
$(df -B1 "$DATASET" 2>/dev/null | awk 'NR==2 {print $2, $4}')
EOF

if [ -z "${AVAIL_BYTES:-}" ]; then
    log "inconclusive: cannot read df for $DATASET - no action"
    exit 0
fi

FREE_TB=$(awk -v a="$AVAIL_BYTES" 'BEGIN {printf "%.2f", a/1024/1024/1024/1024}')
TOTAL_TB=$(awk -v t="$TOTAL_BYTES" 'BEGIN {printf "%.1f", t/1024/1024/1024/1024}')
FREE_PCT=$(awk -v a="$AVAIL_BYTES" -v t="$TOTAL_BYTES" 'BEGIN {printf "%.1f", 100*a/t}')

# --- Elasticsearch: flood-stage watermark and read-only indices ---------------
es_ro=""
es_watermark=""
if "$DC" inspect -f '{{.State.Running}}' "$ES" 2>/dev/null | grep -q true; then
    es_ro=$("$DC" exec "$ES" sh -c \
        'curl -sS -m 10 -u "elastic:$ELASTIC_PASSWORD" "http://localhost:9200/_all/_settings?flat_settings=true&filter_path=**.index.blocks.read_only_allow_delete"' \
        2>/dev/null | grep -c '"read_only_allow_delete": *"true"')
    es_watermark=$("$DC" exec "$ES" sh -c \
        'curl -sS -m 10 -u "elastic:$ELASTIC_PASSWORD" "http://localhost:9200/_cluster/settings?include_defaults=true&flat_settings=true"' \
        2>/dev/null | sed -n 's/.*"cluster.routing.allocation.disk.watermark.flood_stage":"\([^"]*\)".*/\1/p' | head -1)
fi

if [ "${es_ro:-0}" != "0" ]; then
    log "CRITICAL: ${es_ro} index/indices are read-only (flood stage). Free space first, then:"
    log "  PUT _all/_settings {\"index.blocks.read_only_allow_delete\": null}"
fi

if [ -n "${es_watermark:-}" ] && [ "$es_watermark" != "95%" ]; then
    log "WARN: ES flood_stage watermark is ${es_watermark} (expected 95%) - someone changed a safety limit"
fi

# --- decision ----------------------------------------------------------------
below_floor=$(awk -v f="$FREE_TB" -v m="$HARD_FLOOR_TB" 'BEGIN {print (f < m) ? 1 : 0}')
below_warn=$(awk -v f="$FREE_TB" -v m="$WARN_TB" 'BEGIN {print (f < m) ? 1 : 0}')

if [ "$below_floor" = "0" ] && [ "$below_warn" = "0" ]; then
    # healthy: log at most once per state transition
    if [ "$(cat "$STATE.last" 2>/dev/null || echo "")" != "ok" ]; then
        log "ok: ${FREE_TB} TB free (${FREE_PCT}% of ${TOTAL_TB} TB)"
        echo ok >"$STATE.last"
    fi
    exit 0
fi

if [ "$below_floor" = "0" ]; then
    if [ "$(cat "$STATE.last" 2>/dev/null || echo "")" != "warn" ]; then
        log "WARN: ${FREE_TB} TB free (${FREE_PCT}% of ${TOTAL_TB} TB), floor ${HARD_FLOOR_TB} TB - downloads still allowed, clean up soon"
        echo warn >"$STATE.last"
    fi
    exit 0
fi

# Below the hard floor.
if [ "$(cat "$STATE.last" 2>/dev/null || echo "")" = "stopped" ]; then
    # Already acted; do not spam. Report recovery if it happened.
    if awk -v f="$FREE_TB" -v m="$HARD_FLOOR_TB" 'BEGIN {exit !(f >= m)}'; then
        log "space recovered: ${FREE_TB} TB free - start manually: docker start $CT"
        echo warn >"$STATE.last"
    fi
    exit 0
fi

log "CRITICAL: ${FREE_TB} TB free (${FREE_PCT}% of ${TOTAL_TB} TB) is below hard floor ${HARD_FLOOR_TB} TB"

if [ "$DRY_RUN" = "1" ]; then
    log "DRY_RUN: would stop $CT (not stopped)"
    exit 0
fi

if "$DC" inspect -f '{{.State.Running}}' "$CT" 2>/dev/null | grep -q true; then
    log "ACTION stopping $CT to protect the pool (ES/Redis left up)"
    # The stop is the whole point of this branch. Recording "stopped" when the stop failed
    # tells the next run the situation is handled while downloads keep filling a pool that is
    # already below the floor.
    if "$DC" stop "$CT" >/dev/null 2>&1; then
        echo stopped >"$STATE.last"
        log "stopped. Free space, then: docker start $CT"
    else
        log "CRITICAL: the stop of $CT FAILED while the pool is below the floor -- downloads are still writing"
        exit 1
    fi
else
    echo stopped >"$STATE.last"
    log "$CT already not running"
fi

exit 0
