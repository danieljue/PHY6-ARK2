#!/bin/bash
# Pre-install test harness for beat-backup.sh. Run on the NAS:  sudo bash test-beat-backup.sh ./beat-backup.sh Everything happens in a scratch dir
# under /tmp; the real backup directory and the live database are never touched
# except as a read-only source.
set -u

SCRIPT="$1"
T=$(mktemp -d /tmp/beattest.XXXXXX)
DEST="$T/backups/beat"
LOG="$T/beat.log"
DB=${BEAT_DB:-/srv/archive/data/cache/db.sqlite3}
pass=0; fail=0
ok()  { printf '  PASS  %s%s\n' "$1" "${2:+  ($2)}"; pass=$((pass+1)); }
bad() { printf '  FAIL  %s%s\n' "$1" "${2:+  ($2)}"; fail=$((fail+1)); }
run() { BEAT_DB="${1:-$DB}" BEAT_BACKUP_DIR="$DEST" BEAT_BACKUP_LOG="$LOG" \
        BEAT_BACKUP_KEEP="${2:-96}" bash "$SCRIPT"; }

# 1 ------------------------------------------------------------------ happy path
mkdir -p "$DEST"
run >/dev/null 2>&1; rc=$?
count=$(find "$DEST" -name 'beat-*.sqlite3' | wc -l | tr -d ' ')
size=$(stat -c %s "$(find "$DEST" -name 'beat-*.sqlite3' | head -1)" 2>/dev/null || echo 0)
[ $rc -eq 0 ] && [ "$count" = 1 ] && ok "first run exits 0 and writes exactly one file" "$size bytes" \
    || bad "first run" "rc=$rc count=$count"
grep -q ' OK beat-' "$LOG" 2>/dev/null && ok "log records the snapshot" || bad "log line missing"

# 2 --------------------------------------------------- the copy is actually usable
python3 - "$(find "$DEST" -name 'beat-*.sqlite3' | head -1)" <<'PY' && ok "the backup opens and holds the schedules" || bad "backup unusable"
import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
assert c.execute("pragma integrity_check").fetchone()[0] == "ok"
assert c.execute("select count(*) from django_celery_beat_periodictask").fetchone()[0] >= 3
c.close()
PY

# 3 ------------------------------------------------- no .part files left behind
leftover=$(find "$DEST" -name '*.part' | wc -l | tr -d ' ')
[ "$leftover" = 0 ] && ok "no .part files left behind" || bad "leftover parts" "$leftover"

# 4 --------------------------------------------- missing/empty source => 2, never 0
run /nonexistent/db.sqlite3 >/dev/null 2>&1
rc=$?
count2=$(find "$DEST" -name 'beat-*.sqlite3' | wc -l | tr -d ' ')
[ $rc -eq 2 ] && ok "a missing database exits 2 (not a silent success)" || bad "missing source" "rc=$rc (expected 2)"
grep -q ' CRITICAL no database at ' "$LOG" 2>/dev/null && ok "a missing database is CRITICAL in the log" \
    || bad "missing source not logged as CRITICAL"
[ "$count2" = "$count" ] && ok "existing backups survive a failed run" || bad "backups deleted on failure"

: >"$T/empty.sqlite3"
run "$T/empty.sqlite3" >/dev/null 2>&1
rc=$?
[ $rc -eq 2 ] && ok "an empty database exits 2" || bad "empty source" "rc=$rc (expected 2)"
[ "$(find "$DEST" -name 'beat-*.sqlite3' | wc -l | tr -d ' ')" = "$count" ] \
    && ok "an empty source adds nothing to the backup dir" || bad "empty source produced a file"

# 5 --------------------------- corrupt source => 3, and nothing is pruned (KEEP=1)
mkdir -p "$T/corrupt"
head -c 4096 /dev/urandom >"$T/corrupt/db.sqlite3"
run "$T/corrupt/db.sqlite3" 1 >/dev/null 2>&1
rc=$?
after=$(find "$DEST" -name 'beat-*.sqlite3' | wc -l | tr -d ' ')
[ $rc -eq 3 ] && ok "a corrupt source exits 3" || bad "corrupt source" "rc=$rc (expected 3)"
[ "$after" = "$count2" ] && ok "a failed run prunes nothing even with KEEP=1" "still $after files" \
    || bad "pruned during failure" "$count2 -> $after"
parts=$(find "$DEST" -name '*.part' | wc -l | tr -d ' ')
[ "$parts" = 0 ] && ok "a failed run leaves no .part debris" || bad "debris after failure" "$parts parts"
grep -q ' CRITICAL backup or verification failed' "$LOG" 2>/dev/null \
    && ok "a failed run says CRITICAL in the log" || bad "failure was silent"

# 5b ------------------- a dump below the size floor is refused before anything rotates
before=$(find "$DEST" -name 'beat-*.sqlite3' | wc -l | tr -d ' ')
BEAT_BACKUP_MIN_BYTES=100000000 BEAT_DB="$DB" BEAT_BACKUP_DIR="$DEST" \
    BEAT_BACKUP_LOG="$LOG" BEAT_BACKUP_KEEP=96 bash "$SCRIPT" >/dev/null 2>&1
rc=$?
[ $rc -eq 3 ] && ok "a dump below the size floor exits 3" || bad "size floor" "rc=$rc (expected 3)"
[ "$(find "$DEST" -name 'beat-*.sqlite3' | wc -l | tr -d ' ')" = "$before" ] \
    && ok "the below-floor dump is not rotated in" || bad "floor did not block the rotation"
grep -q 'below the .* floor' "$LOG" 2>/dev/null && ok "the size floor is logged" || bad "size floor not logged"

# 6 --------------------------------------------------------------- retention
mkdir -p "$DEST"
for i in $(seq -w 1 30); do : >"$DEST/beat-20200101T0000${i}Z.sqlite3"; done
before=$(find "$DEST" -name 'beat-*.sqlite3' | wc -l | tr -d ' ')
run "$DB" 20 >/dev/null 2>&1
after=$(find "$DEST" -name 'beat-*.sqlite3' | wc -l | tr -d ' ')
newest_kept=$(find "$DEST" -name 'beat-*.sqlite3' -printf '%f\n' | sort -r | head -1)
[ "$after" -le 20 ] && ok "retention caps the directory at KEEP" "$before -> $after" || bad "retention" "$after remain"
case "$newest_kept" in beat-20200101T0000*) bad "retention kept an old file as newest" "$newest_kept";; *) ok "retention keeps the newest snapshot";; esac

# 7 ------------------------------------------- it never touches redeploy's files
touch "$DEST/../db.sqlite3.20260101T000000Z@abc"
run >/dev/null 2>&1
[ -f "$DEST/../db.sqlite3.20260101T000000Z@abc" ] && ok "deploy snapshots (a sibling dir up) are untouched" \
    || bad "deploy snapshot deleted"

# 8 -------------------------------------------------------------- lock contention
( flock -n 9 || exit 9; sleep 3 ) 9>"${TMPDIR:-/tmp}/phy6-beat-backup.lock" &
holder=$!
sleep 0.4
run >/dev/null 2>&1
rc=$?
wait $holder 2>/dev/null
[ $rc -eq 1 ] && ok "a second run refuses while the lock is held" || bad "lock not honoured" "rc=$rc"

echo
echo "  $pass passed, $fail failed   (scratch: $T)"
rm -rf "$T"
[ "$fail" -eq 0 ]
