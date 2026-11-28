#!/bin/sh
# Install the host-side guards, and the cron entry that keeps them running.
#
# The guards are ordinary shell scripts whose only site configuration is deploy/ops/ops.env
# (git-ignored: copy ops.env.example, fill it in, chmod 600). This installer copies the guards
# and that file into one directory, then writes a single cron.d entry that runs them on their
# own schedules. It assumes nothing about the host beyond cron and docker.
#
#   ./install-ops.sh                 install (idempotent; safe to re-run after a rebuild)
#   ./install-ops.sh --dry-run       print the plan, change nothing
#   ./install-ops.sh --dest DIR      install somewhere other than /usr/local/sbin
#
# Run as root, from the deploy/ops directory of this repository.

set -eu

SRC=$(cd "$(dirname "$0")" && pwd)
DEST=${OPS_INSTALL_DIR:-/usr/local/sbin}
CRON=/etc/cron.d/phy6-ops
DRY=0

say() { printf '  %s\n' "$*"; }
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
    case $1 in
        --dry-run) DRY=1 ;;
        --dest) shift; DEST=${1:?--dest needs a directory} ;;
        -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
        *) die "unknown argument: $1" ;;
    esac
    shift
done

[ "$DRY" = 1 ] || [ "$(id -u)" = 0 ] || die "run as root, or use --dry-run"
[ -f "$SRC/ops.env" ] || die "no $SRC/ops.env -- copy ops.env.example, fill it in, chmod 600"
# shellcheck disable=SC1091
. "$SRC/ops.env"

GUARDS="ta-watchdog.sh phy6-egress-check.sh egress-block.sh phy6-disk-guard.sh beat-backup.sh"

say "source:      $SRC"
say "install dir: $DEST"
say "cron entry:  $CRON"
[ "$DRY" = 1 ] && say "(dry run: nothing is written)"

[ "$DRY" = 1 ] || install -d -m 755 "$DEST"
for f in $GUARDS; do
    [ -f "$SRC/$f" ] || die "missing guard: $SRC/$f"
    [ "$DRY" = 1 ] || install -m 700 "$SRC/$f" "$DEST/$f" || die "could not install $f"
    say "guard:       $f"
done

# The guards read ops.env from their own directory, so it travels with them. It holds this
# deployment's addresses and paths: 600, and never in git.
[ "$DRY" = 0 ] && { install -m 600 "$SRC/ops.env" "$DEST/ops.env" || die "could not install ops.env"; }
say "config:      ops.env -> $DEST/ops.env (600)"

# One cron.d entry, rewritten in place. Schedules come from ops.env when set, so a site can
# change a cadence without editing this file.
WATCHDOG_EVERY=${CRON_WATCHDOG:-"*/5 * * * *"}
EGRESS_EVERY=${CRON_EGRESS:-"*/15 * * * *"}
BLOCK_EVERY=${CRON_EGRESS_BLOCK:-"* * * * *"}
DISK_EVERY=${CRON_DISK:-"17 * * * *"}
BEAT_EVERY=${CRON_BEAT:-"25 4 * * *"}

if [ "$DRY" = 0 ]; then
    cat > "$CRON" <<EOF
# Installed by deploy/ops/install-ops.sh -- re-run that instead of editing this file.
# Docker flushes DOCKER-USER whenever a network changes, which is why the egress block runs often.
SHELL=/bin/sh
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
$WATCHDOG_EVERY root $DEST/ta-watchdog.sh >/dev/null 2>&1
$EGRESS_EVERY root $DEST/phy6-egress-check.sh >/dev/null 2>&1
$BLOCK_EVERY root $DEST/egress-block.sh >/dev/null 2>&1
$DISK_EVERY root $DEST/phy6-disk-guard.sh >/dev/null 2>&1
$BEAT_EVERY root $DEST/beat-backup.sh >/dev/null 2>&1
EOF
    chmod 644 "$CRON"
fi
say "cron:        $CRON"

echo
say "installed. Run each guard once by hand before trusting the schedule -- they print what"
say "they would do, and none of them deletes data."
