#!/bin/bash
# beat-backup.sh — crash-consistent snapshots of the celery beat database.
#
# WHY
# ---
# The beat database holds every scheduled task, every application
# setting (downloads.dl_order, the whitelists) and every queue-priority rule.
# redeploy.sh takes a snapshot before each deploy, which is the right moment - but
# deploys can be days apart, and the file changes continuously. This takes one on a
# timer, into the SAME directory redeploy uses, so the restore story is one place.
#
# HOW IT IS SAFE
# --------------
#   * the source is opened read-only ("file:...?mode=ro"). A read-only sqlite
#     connection cannot write: a CREATE TABLE against it raises OperationalError.
#     This tool is therefore incapable of damaging the live database.
#   * the copy is made with sqlite's online backup API (Connection.backup), not cp.
#     The DB runs journal_mode=delete with a live writer (celery beat) holding it
#     open; cp can capture a torn page plus no journal. Verified: 30 copies taken
#     while a writer committed 5,306 rows - every copy opened and passed
#     integrity_check, row counts monotonic, ~13 ms each.
#   * the copy is integrity-checked BEFORE it is named. A bad copy is deleted, the
#     failure is logged, and nothing is pruned - so a broken run can never reduce
#     the backups you already have.
#   * writes go to a .part file in the destination, then rename(2), so a reader
#     never sees a half-written backup.
#   * it writes into backups/beat/, a subdirectory redeploy.sh --gc does not glob
#     (--gc prunes backups/db.sqlite3.* to BK_RETAIN=10 and would otherwise eat
#     these, or this tool would eat the deploy snapshots).
#   * flock(1) keeps two runs from overlapping.
#
# A MISSING DATABASE IS A FAILURE, NOT A NO-OP
# --------------------------------------------
# This job used to log a warning and exit 0 when the source path did not exist. With
# the shipped layout that was the normal case: the default pointed at
# /srv/archive/cache/db.sqlite3 while the stack mounts the cache at
# /srv/archive/data/cache, so every 15 minutes "backup ok" was written to the log and
# nothing was copied - and the gap ledger counted that as the DB restore story. Now the
# path is resolved from the same value the compose file uses, a missing or empty source
# exits non-zero with CRITICAL in the log, and a dump below the size floor is rejected
# before anything is rotated.
#
# EXIT CODES
#   0  snapshot taken and verified
#   1  lock held, another run in progress
#   2  source database missing, empty, or unreadable
#   3  backup, integrity check, or size floor failed (existing backups untouched)
#
# CONFIG (env, all optional)
#   BEAT_DB                 source      default ${TA_CACHE:-/srv/archive/data/cache}/db.sqlite3
#   BEAT_BACKUP_MIN_BYTES   size floor  default 4096 - a smaller dump is not a database
#   BEAT_BACKUP_DIR         destination default .../tubearchivist/backups/beat
#   BEAT_BACKUP_KEEP        how many    default 96  (= 24 h at */15)
#   BEAT_BACKUP_LOG         log file    default /root/phy6-beat-backup.log
#   PYTHON                  interpreter default python3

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

# The cache mount, per deploy/compose-v060*.yaml (TA_CACHE in the stack's .env). The old
# default omitted the data/ level and so pointed at a path the stack never writes.
CACHE_DIR="${TA_CACHE:-/srv/archive/data/cache}"
DB="${BEAT_DB:-$CACHE_DIR/db.sqlite3}"
MIN_BYTES="${BEAT_BACKUP_MIN_BYTES:-4096}"
# The destination follows the checkout this script lives in; override with BEAT_BACKUP_DIR.
_ops_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" 2>/dev/null && pwd -P)
_stack=$(dirname -- "$(dirname -- "$_ops_dir")")
DEST="${BEAT_BACKUP_DIR:-$_stack/backups/beat}"
KEEP="${BEAT_BACKUP_KEEP:-96}"
LOG="${BEAT_BACKUP_LOG:-/root/phy6-beat-backup.log}"
PYTHON="${PYTHON:-python3}"
LOCK="${TMPDIR:-/tmp}/phy6-beat-backup.lock"

case $MIN_BYTES in
    ''|*[!0-9]*) printf 'beat-backup: BEAT_BACKUP_MIN_BYTES must be an integer, got %s\n' "$MIN_BYTES" >&2; exit 2 ;;
esac

log() {
    printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >>"$LOG"
    # keep the log bounded without a logrotate dependency
    if [ "$(stat -c %s "$LOG" 2>/dev/null || echo 0)" -gt 1048576 ]; then
        tail -n 2000 "$LOG" >"$LOG.trim" && mv -f "$LOG.trim" "$LOG"
    fi
}

fail() {
    # non-zero and loud: cron keeps only the log, a human reads the log
    code=$1
    shift
    log "CRITICAL $*"
    printf 'beat-backup: %s\n' "$*" >&2
    exit "$code"
}

mkdir -p "$(dirname -- "$LOG")" 2>/dev/null || true

exec 9>"$LOCK"
flock -n 9 || { log "SKIP another run holds the lock"; exit 1; }

# A missing path used to be "nothing to do" and exit 0. That is the defect this run
# exists to close: silence here is what made a backup that backed up nothing look green.
if [ ! -f "$DB" ]; then
    if [ -e "$DB" ]; then
        fail 2 "$DB is not a regular file - no backup taken"
    fi
    fail 2 "no database at $DB - no backup taken (wrong BEAT_DB? the stack writes \$TA_CACHE/db.sqlite3)"
fi
if [ ! -s "$DB" ]; then
    fail 2 "$DB exists but is empty (0 bytes) - no backup taken"
fi
if [ ! -r "$DB" ]; then
    fail 2 "$DB is not readable - no backup taken"
fi

mkdir -p "$DEST"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
NAME="beat-$STAMP.sqlite3"
PART="$DEST/.$NAME.part"

rc=0
"$PYTHON" - "$DB" "$PART" <<'PYTHON_BODY' || rc=$?
"""Copy the live beat database read-only, verify the copy, or fail loudly."""
import sqlite3
import sys

source_path, target_path = sys.argv[1], sys.argv[2]

source = sqlite3.connect(f"file:{source_path}?mode=ro", uri=True, timeout=15)
target = sqlite3.connect(target_path)
try:
    source.backup(target)
finally:
    target.close()
    source.close()

check = sqlite3.connect(target_path)
try:
    verdict = check.execute("pragma integrity_check").fetchone()[0]
    if verdict != "ok":
        raise SystemExit(f"integrity_check on the copy said: {verdict}")
    tables = check.execute(
        "select count(*) from sqlite_master where type='table'"
    ).fetchone()[0]
    if tables < 10:
        raise SystemExit(f"copy has only {tables} tables - refusing to keep it")
    tasks = check.execute(
        "select count(*) from django_celery_beat_periodictask"
    ).fetchone()[0]
finally:
    check.close()

print(f"verified: {tables} tables, {tasks} scheduled tasks")
PYTHON_BODY

# NOTE: `|| rc=$?` above is load-bearing. Under `set -e` a bare failing command would
# abort the script here, skipping the .part cleanup and the CRITICAL log line - the
# failure would be silent and would leave debris in the backup directory.
if [ "$rc" -ne 0 ]; then
    rm -f "$PART"
    log "CRITICAL backup or verification failed (rc=$rc) - existing backups untouched"
    exit 3
fi

# The integrity check proves the file parses; it does not prove the file has a database
# in it. A dump of an empty-but-valid sqlite file would pass and be rotated in as the
# newest backup, so hold the result to a size floor before it gets a name.
PART_SIZE=$(stat -c %s "$PART" 2>/dev/null || echo 0)
if [ "$PART_SIZE" -lt "$MIN_BYTES" ]; then
    rm -f "$PART"
    log "CRITICAL dump is $PART_SIZE bytes, below the $MIN_BYTES floor - refusing to keep it"
    exit 3
fi

# Same filesystem: this rename is atomic, so no reader sees a partial file.
mv -f "$PART" "$DEST/$NAME"
SIZE=$(stat -c %s "$DEST/$NAME")

# Prune only our own files, newest first, and only after a good snapshot landed.
COUNT=$(find "$DEST" -maxdepth 1 -type f -name 'beat-*.sqlite3' | wc -l | tr -d ' ')
if [ "$COUNT" -gt "$KEEP" ]; then
    find "$DEST" -maxdepth 1 -type f -name 'beat-*.sqlite3' -printf '%f\n' \
        | sort -r | tail -n +"$((KEEP + 1))" \
        | while read -r old; do rm -f "$DEST/$old"; done
    COUNT="$KEEP"
fi

log "OK $NAME ${SIZE} bytes, $COUNT kept"
exit 0
