#!/bin/sh
# fast-code.sh - ship backend source into the RUNNING containers.
#
# Why this exists: every Python change used to mean `docker build` - minutes of
# NAS CPU, a full image bake, and a container recreate - to test a three-line fix.
# The code is imported from /app, so a copy plus a restart of the web tier is
# enough to see the change: ~15 s, no build, no image, and the celery worker keeps
# whatever it is doing.
#
# What it does NOT do, deliberately:
#   - it does not touch the celery worker unless asked (--worker): that tier owns
#     downloads, and restarting it requeues the task in flight
#   - it does not change dependencies, the Dockerfile, or anything under
#     requirements.txt - those need a real deploy (deploy/ops/redeploy.sh)
#   - it is ephemeral: the next `docker compose up -d` puts the baked image back.
#     That is the point. Iterate fast here, then bake with a normal deploy.
#
# Safety: a DB snapshot for THIS invocation before anything is copied, a syntax
# compile BEFORE restart, restore-from-image on failure, and a health check after.
# Nothing is deleted.
#
# WHY THE SNAPSHOT IS NOT OPTIONAL
# --------------------------------
# The container's boot command runs `manage.py migrate` (run.sh line 38, bare, under
# set -e), and this script restarts the container. So a copied tree that carries a new
# migration - the normal case when the quick fix touches a model - silently advances the
# LIVE schema: no snapshot, no migration plan, no gate. redeploy.sh exists precisely to
# not do that, and this shortcut used to sidestep it because "it only copies code".
# It copies whatever is in the checkout. So:
#   * the snapshot is taken here, first, from the running container's own sqlite
#     connection, integrity-checked, and named in the audit line. It goes in
#     backups/fastcode/, a subdirectory redeploy.sh --gc does not glob, so a morning of
#     quick iterations cannot push the deploy anchors out of their retention.
#   * if it cannot be taken, the script refuses (exit 4) and touches nothing
#   * --schema-ok is the explicit override: "I already have a snapshot, or this change
#     has no migration". It is the only way to run without one.
#
#   fast-code.sh                 # web tier only  (default)
#   fast-code.sh --worker        # web + worker   (worker will requeue its task)
#   fast-code.sh --dry-run       # show what would be copied, do nothing
#   fast-code.sh --no-restart    # copy only, restart later yourself
#   fast-code.sh --schema-ok     # skip the snapshot (no migration in this change)
#   fast-code.sh --force         # pre-split only: restart even if a task is running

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

APP_DIR=${PHY6_APP_DIR:-${APP_DIR:-$(CDPATH='' cd -- "$(dirname -- "$0")/../.." 2>/dev/null && pwd -P)}}
STACK_DIR=${PHY6_STACK_DIR:-${STACK_DIR:-$(dirname -- "${APP_DIR:-/nonexistent}")}}
AUDIT=${AUDIT:-$STACK_DIR/deploy-history.jsonl}
SRC=${SRC:-$APP_DIR/backend}
CT_WEB=${CT_WEB:-ta-v060}
CT_WORKER=${CT_WORKER:-ta-v060-worker}
IMAGE=${IMAGE:-phy6-archive:0.6.0-phy6}
SNAP_DIR=${SNAP_DIR:-$STACK_DIR/backups/fastcode}
PY=/opt/venv/bin/python
STAMP=$(date -u +%Y%m%dT%H%M%SZ)

DRY=0
RESTART=1
WORKER=0
FORCE=0
SCHEMA_OK=0
SNAP=""
for a in "$@"; do
    case $a in
        --dry-run)    DRY=1 ;;
        --no-restart) RESTART=0 ;;
        --worker)     WORKER=1 ;;
        --force)      FORCE=1 ;;
        --schema-ok)  SCHEMA_OK=1 ;;
        -h|--help)    awk 'NR>1 && /^set -e/{exit} NR>1{sub(/^# ?/,"");print}' "$0"; exit 0 ;;
        *) echo "unknown flag: $a" >&2; exit 2 ;;
    esac
done

say()  { printf '  %s\n' "$*"; }
die()  { printf 'fast-code: %s\n' "$*" >&2; exit 1; }
audit() {
    printf '{"ts":"%s","kind":"fastcode","commit":"%s","dirty":%s,"worker":%s,"snapshot":"%s"}\n' \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$GIT_REV" "$GIT_DIRTY" "$WORKER" "${SNAP:-none}" >>"$AUDIT"
}

command -v docker >/dev/null 2>&1 || die "docker not found"

# --- pre-split guard ------------------------------------------------------
# Before the tier split, celery runs INSIDE ta-v060: restarting the "web tier"
# kills whatever download the worker was doing. That is exactly what this script
# claims not to do, so refuse while a task is in flight and let the caller decide.
# Post-split $CT_WORKER exists and the web tier owns nothing but uvicorn.
PRESPLIT=0
docker inspect "$CT_WORKER" >/dev/null 2>&1 || PRESPLIT=1

if [ "$PRESPLIT" = 1 ] && [ "$RESTART" = 1 ] && [ "$FORCE" = 0 ]; then
    if docker exec "CT_WEB" timeout 40 celery -A task.celery inspect active 2>/dev/null | grep -q "'id':"; then
        printf 'fast-code: REFUSING - celery still lives inside %s (pre-split layout)\n' "$CT_WEB" >&2
        printf '           restarting it would kill the download in flight.\n' >&2
        printf '           wait for the queue to drain, or pass --force if you accept that.\n' >&2
        exit 3
    fi
    say "pre-split layout, queue idle - the web restart will not interrupt anything"
fi

# --- preflight ------------------------------------------------------------
[ -d "$SRC/task" ] || die "no $SRC/task - is APP_DIR right? ($APP_DIR)"
docker inspect "$CT_WEB" >/dev/null 2>&1 || die "$CT_WEB is not running"

GIT_REV=$(git -C "$APP_DIR" rev-parse --short HEAD 2>/dev/null || echo unknown)
if [ -n "$(git -C "$APP_DIR" status --porcelain 2>/dev/null | head -1)" ]; then
    GIT_DIRTY=true
else
    GIT_DIRTY=false
fi

echo "fast-code: $GIT_REV (dirty=$GIT_DIRTY) -> $CT_WEB$([ "$WORKER" = 1 ] && echo " + $CT_WORKER")"

# Which files are actually new or changed, so this is not a blind copy.
if [ "$GIT_DIRTY" = true ]; then
    say "uncommitted:"
    git -C "$APP_DIR" status --porcelain | head -20 | sed 's/^/    /'
fi

if [ "$DRY" = 1 ]; then
    say "would copy: $SRC/ -> $CT_WEB:/app/  ($(du -sh "$SRC" 2>/dev/null | cut -f1))"
    [ "$WORKER" = 1 ] && say "would copy: $SRC/ -> $CT_WORKER:/app/"
    if [ "$SCHEMA_OK" = 1 ]; then
        say "would NOT snapshot (--schema-ok): the boot-time migrate would run unprotected"
    else
        say "would snapshot: $CT_WEB:/cache/db.sqlite3 -> $SNAP_DIR/db.sqlite3.$STAMP@fastcode"
    fi
    say "would syntax-check, then $([ "$RESTART" = 1 ] && echo restart || echo 'not restart')"
    exit 0
fi

# --- 0. schema snapshot (before the stack is touched) ----------------------
# Taken from inside the container: it holds the DB open, so sqlite's own backup API is
# the only consistent read; cp could capture a torn page. Integrity is checked on the
# copy before it leaves the container. If this fails, nothing is copied.
if [ "$SCHEMA_OK" = 1 ]; then
    say "snapshot skipped (--schema-ok) - a migration in this tree WILL run unprotected"
else
    mkdir -p "$SNAP_DIR" || die "cannot create $SNAP_DIR"
    SNAP="$SNAP_DIR/db.sqlite3.$(date -u +%Y%m%dT%H%M%SZ)@fastcode"
    say "snapshotting the live db -> $SNAP"
    if ! docker exec "$CT_WEB" "$PY" -c "import sqlite3
s = sqlite3.connect('file:/cache/db.sqlite3?mode=ro', uri=True)
d = sqlite3.connect('/tmp/fc.snap')
s.backup(d)
d.close()
print(sqlite3.connect('/tmp/fc.snap').execute('pragma integrity_check').fetchone()[0])" 2>/dev/null | grep -qx ok; then
        docker exec "$CT_WEB" rm -f /tmp/fc.snap >/dev/null 2>&1 || true
        SNAP=""
        printf 'fast-code: could not snapshot the live db - refusing to copy or restart.\n' >&2
        printf '           (a code refresh runs migrations on boot; without a snapshot that is\n' >&2
        printf '            an unprotected schema change. Fix the container, or pass --schema-ok\n' >&2
        printf '            if this change has no migration.)\n' >&2
        exit 4
    fi
    if ! docker cp "$CT_WEB:/tmp/fc.snap" "$SNAP" >/dev/null 2>&1; then
        docker exec "$CT_WEB" rm -f /tmp/fc.snap >/dev/null 2>&1 || true
        SNAP=""
        die "could not copy the snapshot out of $CT_WEB - nothing was touched"
    fi
    docker exec "$CT_WEB" rm -f /tmp/fc.snap >/dev/null 2>&1 || true
    [ -s "$SNAP" ] || { SNAP=""; die "snapshot landed empty - nothing was touched"; }
    ok_snap=$(stat -c %s "$SNAP" 2>/dev/null || echo 0)
    [ "$ok_snap" -ge 4096 ] || { rm -f "$SNAP"; SNAP=""; die "snapshot is only ${ok_snap}B - nothing was touched"; }
    say "snapshot ok ($((ok_snap / 1024))KB)"
fi

# --- 1. copy --------------------------------------------------------------
# docker cp of a directory's contents (note the trailing /.) merges into the
# target: files that exist in the image but not here (staticfiles) are untouched.
docker cp "$SRC/." "$CT_WEB:/app/" || die "copy to $CT_WEB failed"
say "copied to $CT_WEB"

if [ "$WORKER" = 1 ]; then
    if docker inspect "$CT_WORKER" >/dev/null 2>&1; then
        docker cp "$SRC/." "$CT_WORKER:/app/" || die "copy to $CT_WORKER failed"
        say "copied to $CT_WORKER"
    else
        say "note: $CT_WORKER does not exist yet (pre-split) - web only"
        WORKER=0
    fi
fi

# --- 2. syntax gate -------------------------------------------------------
# compileall, not import: importing task.celery would open a redis connection and
# is far too slow to do before every quick change.
syntax_gate() {
    ct=$1
    docker exec "$ct" sh -c "cd /app && $PY -m compileall -q task common config channel video user playlist stats download appsettings manage.py backend_start.py" \
        >/dev/null 2>&1
}
gate_failed=0
if ! syntax_gate "$CT_WEB"; then
    gate_failed=1
fi
if [ "$WORKER" = 1 ] && ! syntax_gate "$CT_WORKER"; then
    gate_failed=1
fi

if [ "$gate_failed" = 1 ]; then
    printf 'fast-code: syntax error in the new code - nothing was restarted\n' >&2
    printf 'fast-code: the containers still run the old in-memory code. Fix, or restore:\n' >&2
    printf '           docker compose -f %s/compose-v060-vpn.yaml up -d %s\n' "$STACK_DIR" "$CT_WEB" >&2
    docker exec "$CT_WEB" sh -c "cd /app && $PY -m compileall task 2>&1 | grep -iE 'error|invalid' | head -5" >&2 || true
    exit 1
fi
say "syntax ok"

# --- 3. restart the web tier ---------------------------------------------
if [ "$RESTART" = 0 ]; then
    say "copied, not restarted (--no-restart). uvicorn still has the old code."
    audit
    exit 0
fi

restore_from_image() {
    # Rollback source of truth is the image, not a host copy: the image is what a
    # plain deploy would run, so restoring from it cannot restore something stale.
    tmp=phy6-fc-restore-$$
    docker rm -f "$tmp" >/dev/null 2>&1 || true
    if docker create --name "$tmp" "$IMAGE" >/dev/null 2>&1; then
        docker cp "$tmp:/app/task" - 2>/dev/null | docker cp - "$CT_WEB:/app/" || true
        docker rm -f "$tmp" >/dev/null 2>&1 || true
        say "restored /app/task from $IMAGE"
    else
        say "could not create a restore container from $IMAGE - manual fix needed"
    fi
}

say "restarting $CT_WEB (worker untouched)"
docker restart "$CT_WEB" >/dev/null

# wait for the API. 90 s covers migrations; a normal boot is ~12 s.
i=0
while [ "$i" -lt 45 ]; do
    if docker exec "$CT_WEB" curl -fsS -m 4 http://localhost:8000/api/health/ >/dev/null 2>&1; then
        say "health ok after $((i * 2))s"
        [ -n "$SNAP" ] && say "db snapshot: $SNAP"
        if [ "$WORKER" = 1 ]; then
            say "restarting $CT_WORKER - any task in flight will be requeued"
            docker restart "$CT_WORKER" >/dev/null
        fi
        audit
        echo "fast-code: done. This change is NOT in the image - run a normal deploy to bake it."
        exit 0
    fi
    i=$((i + 1))
    sleep 2
done

say "!! $CT_WEB did not answer /api/health/ within 90s - rolling the code back"
restore_from_image
docker restart "$CT_WEB" >/dev/null
i=0
while [ "$i" -lt 30 ]; do
    docker exec "$CT_WEB" curl -fsS -m 4 http://localhost:8000/api/health/ >/dev/null 2>&1 && \
        { say "rolled back, health ok again"; exit 1; }
    i=$((i + 1)); sleep 2
done
die "still unhealthy after rollback - check: docker logs $CT_WEB --tail 80"
