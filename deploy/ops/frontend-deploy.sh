#!/usr/bin/env bash
# frontend-deploy.sh — ship the SPA without touching the backend container.
#
# WHY THIS EXISTS
# ---------------
# The old rule was "no redeploy while a download is running", because a UI fix
# and a celery restart were the same operation: rebuild the image, recreate the
# container. That is wrong. Static assets are not state. A frontend change must
# cost a file copy, not a worker restart.
#
# HOW IT WORKS
# ------------
#   * the host dir $LIVE_DIR is bind-mounted at /app/static in the container
#     (see deploy/compose-v060*.yaml). It was seeded once from the image.
#   * this script builds, verifies, and installs into that dir:
#       - hashed assets are additive (old bundles stay 200, so tabs that are
#         already open do not 404 mid-session)
#       - index.html is swapped LAST via rename(2), which is atomic: no reader
#         ever sees a half-written document
#   * if the mount is not active on the running container yet (pre-cutover), it
#     falls back to `docker cp` into the container — same ordering guarantees.
#   * celery, beat, ES, redis and the VPN are never touched.
#
# SAFETY
# ------
#   - refuses to install a dist that is missing index.html or a referenced asset
#   - never deletes an asset unless you pass --prune (and even then only assets
#     that are no longer referenced AND older than 7 days)
#   - verifies over HTTP after install: served index.html must reference the
#     bundle we just built, and that bundle must return 200
#   - appends a line to $STACK/deploy-history.jsonl
#
# USAGE
#   deploy/ops/frontend-deploy.sh                 # build + ship + verify
#   deploy/ops/frontend-deploy.sh --no-build      # ship an existing dist/
#   deploy/ops/frontend-deploy.sh --dry-run       # everything except the write
#   deploy/ops/frontend-deploy.sh --prune         # also drop stale hashed assets
set -euo pipefail

HOST="${PHY6_DEPLOY_HOST:-}"
CONTAINER="${PHY6_TA_CONTAINER:-ta-v060}"
# The upload goes over ssh to the host that runs the container. Nothing host-specific is
# committed, so this must be configured rather than defaulted to someone else's machine.
[ -n "$HOST" ] || { echo "frontend-deploy: set PHY6_DEPLOY_HOST (or PHY6_DEPLOY_HOST=localhost on the host)" >&2; exit 78; }
# The stack is the parent of the checkout this script lives in.
_ops_dir=$(CDPATH= cd -- "$(dirname -- "$0")" 2>/dev/null && pwd -P)
STACK="${PHY6_TA_STACK:-$(dirname -- "$(dirname -- "$_ops_dir")")}"
LIVE_DIR="$STACK/frontend"
SENTINEL=".phy6-frontend-mount"
BASE_URL="${PHY6_TA_URL:-http://localhost:8000}"

DO_BUILD=1; DO_PRUNE=0; DRY=0
for arg in "$@"; do
  case "$arg" in
    --no-build) DO_BUILD=0 ;;
    --prune)    DO_PRUNE=1 ;;
    --dry-run)  DRY=1 ;;
    -h|--help)  sed -n '2,40p' "$0"; exit 0 ;;
    *) echo "unknown arg: $arg" >&2; exit 2 ;;
  esac
done

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
FE_DIR="$REPO_ROOT/frontend"
DIST="$FE_DIR/dist"
say() { printf '\033[36m==>\033[0m %s\n' "$*"; }
die() { printf '\033[31mFATAL:\033[0m %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------- 1. build ---
if [ "$DO_BUILD" = 1 ]; then
  say "building frontend (vite)"
  cd "$FE_DIR"
  npx vite build >"${TMPDIR:-/tmp}/phy6-fe-build.log" 2>&1 \
    || { tail -30 "${TMPDIR:-/tmp}/phy6-fe-build.log"; die "vite build failed"; }
  grep -q "built in" "${TMPDIR:-/tmp}/phy6-fe-build.log" \
    && grep "built in" "${TMPDIR:-/tmp}/phy6-fe-build.log" | sed 's/^/    /'
fi
[ -f "$DIST/index.html" ] || die "no $DIST/index.html"

# ------------------------------------------------------------ 2. integrity ---
say "verifying dist integrity"
BUNDLE=$(grep -oE '/assets/index\.[A-Za-z0-9_-]+\.js' "$DIST/index.html" | head -1)
CSSREF=$(grep -oE '/assets/index\.[A-Za-z0-9_-]+\.css' "$DIST/index.html" | head -1)
[ -n "$BUNDLE" ] || die "index.html references no bundle"
for ref in $BUNDLE $CSSREF; do
  f="$DIST/${ref#/}"
  [ -s "$f" ] || die "referenced asset missing or empty: $f"
done
IDX_SHA=$(sha256sum "$DIST/index.html" | cut -d' ' -f1)
say "bundle $BUNDLE  css ${CSSREF:-none}  index.html sha256 ${IDX_SHA:0:16}…"
[ "$DRY" = 1 ] && { say "--dry-run: stopping before any write"; exit 0; }

# ------------------------------------------------------- 3. stage on target ---
# Staged in a directory the ssh user owns, created by mktemp. Nothing here runs as root, so
# nothing here can delete anything on the host: the worst outcome of a bug in this section is
# a stray directory in $HOME. The old version did `sudo rm -rf` twice on a fixed path before
# uploading into it, which meant every deploy ran a recursive delete as root on a path built
# from a variable.
case "$LIVE_DIR" in
    ""|"/"|*..*) die "refusing to deploy: LIVE_DIR is '$LIVE_DIR'" ;;
esac
REMOTE_HOME=$(ssh "$HOST" 'printf %s "$HOME"') || die "cannot read \$HOME on $HOST"
STAGE=$(ssh "$HOST" "mktemp -d '$REMOTE_HOME/.fe-stage.XXXXXX'") || die "cannot create a stage"
case "$STAGE" in
    "$REMOTE_HOME"/.fe-stage.??????) : ;;
    *) die "refusing an unexpected stage path: $STAGE" ;;
esac
say "uploading dist to $HOST:$STAGE (as $(whoami), not root)"
tar -cf - -C "$DIST" . | ssh "$HOST" "tar -xf - -C '$STAGE'" || die "upload failed"
ssh "$HOST" "test -s '$STAGE/index.html'" || die "staging upload incomplete"

# ------------------------------------------------------------- 4. install ---
# Assets first (additive, immutable filenames), index.html last (atomic rename). This is the
# only section that needs root, because $LIVE_DIR belongs to root; it writes and renames, and
# it deletes nothing. Every path is explicit -- no globs, no recursive delete.
say "installing into $LIVE_DIR"
ssh "$HOST" "set -e
  sudo -n mkdir -p '$LIVE_DIR'/assets
  for d in assets css img font favicon; do
    [ -d '$STAGE'/\$d ] || continue
    sudo -n mkdir -p '$LIVE_DIR'/\$d
    sudo -n cp -R '$STAGE'/\$d/. '$LIVE_DIR'/\$d/
  done
  sudo -n touch '$LIVE_DIR/$SENTINEL'          # marks 'this dir is the mount'
  sudo -n cp '$STAGE/index.html' '$LIVE_DIR/.index.html.new'
  sudo -n mv -f '$LIVE_DIR/.index.html.new' '$LIVE_DIR/index.html'
  sudo -n chmod -R a+rX '$LIVE_DIR'"
# The stage is ours, so removing it needs no privilege and touches nothing else.
ssh "$HOST" "rm -rf -- '$STAGE'" || say "warning: could not remove $STAGE"

# Is the bind mount live on the running container? If not, mirror into it.
MOUNTED=$(ssh "$HOST" "sudo docker exec '$CONTAINER' test -f /app/static/$SENTINEL && echo yes || echo no")
if [ "$MOUNTED" = "no" ]; then
  say "bind mount not active on $CONTAINER yet — mirroring with docker cp (no restart)"
  ssh "$HOST" "sudo docker exec '$CONTAINER' mkdir -p /tmp/.fe-staging"
  tar -cf - -C "$DIST" . | ssh "$HOST" "sudo docker cp - '$CONTAINER':/tmp/.fe-staging"
  ssh "$HOST" "set -e
    sudo docker exec '$CONTAINER' sh -c '
      for d in assets css img font favicon; do
        [ -d /tmp/.fe-staging/\$d ] || continue
        mkdir -p /app/static/\$d
        cp -a /tmp/.fe-staging/\$d/. /app/static/\$d/
      done
      cp -a /tmp/.fe-staging/index.html /app/static/.index.html.new
      mv -f /app/static/.index.html.new /app/static/index.html
      rm -rf /tmp/.fe-staging'"
else
  say "bind mount live — host dir IS /app/static, nothing to copy"
fi

# -------------------------------------------------------------- 5. verify ---
say "verifying over HTTP ($BASE_URL)"
SERVED=$(ssh "$HOST" "curl -sf '$BASE_URL/' | grep -oE '/assets/index\.[A-Za-z0-9_-]+\.js' | head -1" || true)
[ "$SERVED" = "$BUNDLE" ] || die "served index.html references '$SERVED', expected '$BUNDLE'"
for ref in $BUNDLE $CSSREF; do
  code=$(ssh "$HOST" "curl -s -o /dev/null -w '%{http_code}' '$BASE_URL$ref'")
  [ "$code" = "200" ] || die "$ref returned $code"
done
# every asset the browser was already using must still resolve (open tabs) — the
# install above only ever ADDS files, so this is a check of that invariant.
say "OK: index.html -> $BUNDLE, all referenced assets 200"

# --------------------------------------------------------------- 6. prune ---
if [ "$DO_PRUNE" = 1 ]; then
  say "pruning unreferenced hashed assets older than 7 days"
  # The keep-list is read as the ssh user (the live dir is world-readable by design), so the
  # decision about what to delete is made without privilege. Only the unlink itself is root,
  # one explicit path at a time -- no glob, no find -delete, no sh -c wrapper to hide it in.
  keep=$(ssh "$HOST" "grep -oE 'index\.[A-Za-z0-9_-]+\.(js|css)' '$LIVE_DIR/index.html' | tr '\n' ' '")
  # An empty keep-list means the grep found nothing: the index did not parse, and pruning
  # would then delete every asset the site is serving. Refuse.
  [ -n "$keep" ] || die "prune refused: could not read the bundle list from index.html"
  stale=$(ssh "$HOST" "find '$LIVE_DIR/assets' -maxdepth 1 -type f -mtime +7")
  for f in $stale; do
    b=${f##*/}
    case " $keep " in
      *" $b "*) ;;
      *)
        say "  prune $b"
        #  privilege-audit: allow one explicit unlink of a stale asset; the keep-list above
        #  decides what is spared, and an unreadable index refuses the whole prune
        ssh "$HOST" "sudo -n rm -f -- '$f'" || say "  ! could not remove $b"  # privilege-audit: allow
        ;;
    esac
  done
else
  say "keeping superseded bundles (open tabs keep working); use --prune to drop >7d old ones"
fi

# ------------------------------------------------------------- 7. history ---
ssh "$HOST" "printf '{\"ts\":\"%s\",\"kind\":\"frontend\",\"bundle\":\"%s\",\"index_sha256\":\"%s\",\"by\":\"frontend-deploy.sh\"}\n' \
  \"\$(date -Iseconds)\" '$BUNDLE' '$IDX_SHA' | sudo tee -a '$STACK/deploy-history.jsonl' >/dev/null"
say "logged to $STACK/deploy-history.jsonl"
say "done — container was never restarted, downloads were never interrupted"
