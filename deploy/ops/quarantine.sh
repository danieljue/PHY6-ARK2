#!/bin/sh
# PHY6: find, restore, and (only deliberately) purge quarantined media.
#
# A deleted video is RENAMED to <id>.mp4.deleted in its own channel folder - it is
# never unlinked. This is the tool that reads that state back:
#
#   quarantine.sh list                       what is quarantined, by channel
#   quarantine.sh list --older-than 30       only things quarantined a month ago
#   quarantine.sh restore <id|path>          undo a delete (rename back, atomically)
#   quarantine.sh purge --older-than 90      DRY RUN: show what would be removed
#   quarantine.sh purge --older-than 90 --apply   actually remove it
#
# Invariants, enforced here rather than assumed:
#   - only names ending in .deleted are ever touched by restore or purge
#   - restore refuses when the live file already exists (never clobbers a download)
#   - purge refuses below 7 days unless --force, and is a dry run without --apply
#
# Environment: PHY6_MEDIA_DIR (default /srv/archive/data/media)

set -u

MEDIA=${PHY6_MEDIA_DIR:-/srv/archive/data/media}
SUFFIX=.deleted
MIN_PURGE_DAYS=7

say()  { printf '  %s\n' "$*"; }
die()  { printf '  FATAL %s\n' "$*" >&2; exit 1; }

[ -d "$MEDIA" ] || die "media directory $MEDIA does not exist"

# Escape a path for find's -name pattern? Not needed: we always filter with a case test.
is_quarantined() {
    case $1 in
        *"$SUFFIX") return 0 ;;
        *) return 1 ;;
    esac
}

cmd=${1:-list}
shift 2>/dev/null || true
older=""
apply=0
force=0
target=""

while [ $# -gt 0 ]; do
    case $1 in
        --older-than) older=${2:?--older-than needs a number}; shift 2 ;;
        --apply) apply=1; shift ;;
        --force) force=1; shift ;;
        -*) die "unknown option $1" ;;
        *) target=$1; shift ;;
    esac
done

case $cmd in
list)
    if [ -n "$older" ]; then
        find "$MEDIA" -type f -name "*$SUFFIX" -mtime +"$older" >/tmp/phy6-q.$$ 2>/dev/null
    else
        find "$MEDIA" -type f -name "*$SUFFIX" >/tmp/phy6-q.$$ 2>/dev/null
    fi
    total=$(wc -l </tmp/phy6-q.$$ | tr -d ' ')
    if [ "$total" = 0 ]; then
        say "nothing quarantined${older:+ older than ${older}d}"
        rm -f /tmp/phy6-q.$$
        exit 0
    fi
    say "$total quarantined file(s)${older:+ older than ${older}d}"
    # du in one pass: the sum survives even when files leave the cache
    sum=$(xargs -a /tmp/phy6-q.$$ du -ch 2>/dev/null | tail -1 | cut -f1)
    say "space held: ${sum:-unknown}"
    say "by channel:"
    sed "s|$MEDIA/||" /tmp/phy6-q.$$ | cut -d/ -f1 | sort | uniq -c | sort -rn | head -10 |
        while read -r n channel; do say "  $n  $channel"; done
    say "restore one with: $0 restore <path>"
    rm -f /tmp/phy6-q.$$
    exit 0
    ;;
restore)
    [ -n "$target" ] || die "restore needs an id or a path"
    # Accept an id, a quarantine path, or a bare filename.
    found=""
    if [ -f "$target" ]; then
        found=$target
    else
        found=$(find "$MEDIA" -type f -name "*${target}*$SUFFIX" | head -1)
    fi
    [ -n "$found" ] || die "no quarantined file matching '$target'"
    is_quarantined "$found" || die "refusing: $found is not a quarantined file"

    live=$(printf '%s' "$found" | sed "s/$SUFFIX$//")
    if [ -e "$live" ]; then
        die "refusing to restore: $live already exists - remove or rename it first"
    fi
    mv -- "$found" "$live" || die "rename failed"
    say "restored $(basename "$live")"
    say "rescan the filesystem (Settings > Rescan, prefer local) to re-index it"
    exit 0
    ;;
purge)
    [ -n "$older" ] || die "purge needs --older-than DAYS (there is no 'purge everything')"
    if [ "$older" -lt "$MIN_PURGE_DAYS" ] && [ "$force" -eq 0 ]; then
        die "refusing to purge files younger than ${MIN_PURGE_DAYS} days without --force"
    fi
    find "$MEDIA" -type f -name "*$SUFFIX" -mtime +"$older" >/tmp/phy6-q.$$ 2>/dev/null
    total=$(wc -l </tmp/phy6-q.$$ | tr -d ' ')
    [ "$total" = 0 ] && { say "nothing to purge older than ${older}d"; rm -f /tmp/phy6-q.$$; exit 0; }
    sum=$(xargs -a /tmp/phy6-q.$$ du -ch 2>/dev/null | tail -1 | cut -f1)
    say "$total file(s), ${sum:-unknown}, older than ${older}d"
    if [ "$apply" -eq 0 ]; then
        say "DRY RUN - nothing removed. Re-run with --apply to delete these files."
        rm -f /tmp/phy6-q.$$
        exit 0
    fi
    removed=0
    while IFS= read -r f; do
        is_quarantined "$f" || continue        # belt and braces: never a live file
        rm -f -- "$f" && removed=$((removed + 1))
    done </tmp/phy6-q.$$
    say "purged $removed file(s)"
    rm -f /tmp/phy6-q.$$
    exit 0
    ;;
*)
    die "usage: $0 {list|restore|purge} [--older-than DAYS] [--apply] [--force] [target]"
    ;;
esac
