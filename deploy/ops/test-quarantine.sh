#!/bin/sh
# Proves quarantine.sh can only touch files it is allowed to touch.
#
# The failure this guards against is the one that matters: a tool meant to clean up
# leftover .deleted files removing a live video. Every check below works on a throwaway
# tree via PHY6_MEDIA_DIR; nothing here touches the archive.
#
# Run:  sh test-quarantine.sh ./quarantine.sh

set -u

Q=${1:-./quarantine.sh}
[ -f "$Q" ] || { echo "  FATAL no script at $Q"; exit 1; }

pass=0
fail=0
ok()  { printf '  PASS  %s\n' "$1"; pass=$((pass + 1)); }
bad() { printf '  FAIL  %s\n' "$1"; fail=$((fail + 1)); }

ROOT=$(mktemp -d "${TMPDIR:-/tmp}/phy6q.XXXXXX") || exit 1
trap 'rm -rf "$ROOT"' EXIT
export PHY6_MEDIA_DIR="$ROOT"
run() { sh "$Q" "$@" 2>&1; }

mk() {  # mk <channel> <name> [bytes]
    mkdir -p "$ROOT/$1"
    : >"$ROOT/$1/$2"
    [ "${3:-0}" -gt 0 ] && dd if=/dev/zero of="$ROOT/$1/$2" bs=1024 count="$3" 2>/dev/null
    return 0
}

# --- empty state ------------------------------------------------------------
out=$(run list)
case $out in *"nothing quarantined"*) ok "an empty archive reports nothing" ;; *) bad "empty list: $out" ;; esac

# --- listing ----------------------------------------------------------------
mk UCaaa "one.mp4.deleted" 4
mk UCaaa "two.mp4.deleted" 4
mk UCbbb "three.mp4.deleted" 4
mk UCaaa "live.mp4" 4
out=$(run list)
case $out in *"3 quarantined"*) ok "counts only quarantined files, not the live one" ;; *) bad "list count: $out" ;; esac
case $out in *"UCaaa"*) ok "groups by channel" ;; *) bad "no channel grouping: $out" ;; esac

# --- restore ----------------------------------------------------------------
out=$(run restore one)
[ -f "$ROOT/UCaaa/one.mp4" ] && [ ! -f "$ROOT/UCaaa/one.mp4.deleted" ] \
    && ok "restore renames the file back" || bad "restore did not rename back: $out"

# create a real clash: a quarantined copy next to a live file
mk UCaaa "one.mp4.deleted" 1
out=$(run restore one)
case $out in
    *"already exists"*) ok "restore refuses to clobber a live video" ;;
    *) bad "restore clobbered or errored wrongly: $out" ;;
esac
[ -f "$ROOT/UCaaa/one.mp4" ] && ok "the live video survived the refused restore" || bad "live video vanished"

# --- purge refuses unsafe requests -----------------------------------------
out=$(run purge)
case $out in *"--older-than"*) ok "purge without an age is refused" ;; *) bad "purge ran without an age: $out" ;; esac
out=$(run purge --older-than 1)
case $out in *"refusing"*) ok "purge under 7 days is refused without --force" ;; *) bad "young purge allowed: $out" ;; esac

# --- dry run -----------------------------------------------------------------
# Backdate the fixtures: a file created a second ago is correctly NOT "older than 30d".
find "$ROOT" -name "*.deleted" -exec touch -t 202001010000 {} +
before=$(find "$ROOT" -name "*.deleted" | wc -l | tr -d ' ')
out=$(run purge --older-than 30 --force)
after=$(find "$ROOT" -name "*.deleted" | wc -l | tr -d ' ')
[ "$before" = "$after" ] && ok "dry run removed nothing ($before files)" || bad "dry run deleted files"
case $out in *"DRY RUN"*) ok "dry run says so" ;; *) bad "no dry-run notice: $out" ;; esac

# --- apply -------------------------------------------------------------------
live_before=$(find "$ROOT" -name "*.mp4" -not -name "*.deleted" | wc -l | tr -d ' ')
out=$(run purge --older-than 30 --force --apply)
live_after=$(find "$ROOT" -name "*.mp4" -not -name "*.deleted" | wc -l | tr -d ' ')
left=$(find "$ROOT" -name "*.deleted" | wc -l | tr -d ' ')
[ "$left" = 0 ] && ok "purge --apply removed the quarantined files" || bad "$left quarantined files left"
[ "$live_before" = "$live_after" ] && ok "purge left every live video alone ($live_after)" || bad "purge deleted live videos"

# --- purge only touches old files --------------------------------------------
mk UCccc "old.mp4.deleted" 1
touch -d "2020-01-01" "$ROOT/UCccc/old.mp4.deleted" 2>/dev/null || touch -t 202001010000 "$ROOT/UCccc/old.mp4.deleted"
mk UCccc "new.mp4.deleted" 1
run purge --older-than 30 --force --apply >/dev/null
[ ! -f "$ROOT/UCccc/old.mp4.deleted" ] && ok "an old file was purged" || bad "old file not purged"
[ -f "$ROOT/UCccc/new.mp4.deleted" ] && ok "a recent file was kept" || bad "recent file was purged"

# --- never touches non-quarantined names -------------------------------------
mk UCddd "keep.mp4" 2
mk UCddd "keep.info.json" 1
run restore keep.mp4 >/dev/null 2>&1
[ -f "$ROOT/UCddd/keep.mp4" ] && ok "restore refuses a file that is not quarantined" || bad "restore touched a live file"

echo
echo "  $pass passed, $fail failed"
[ "$fail" -eq 0 ]
