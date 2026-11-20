#!/bin/sh
# PHY6: the change -> deploy loop for the TubeArchivist fork.
#
# Builds the app image on the NAS from app-v060 (a git clone of Gitea), then
# recreates ONLY the app container against the pinned tag. Nothing else in the
# stack restarts, so ES / redis / the VPN namespace keep their state.
#
# Why build on the NAS instead of shipping an image: the NAS already holds the
# whole BuildKit layer cache, so an incremental build is seconds, not minutes,
# and no registry is involved. Measured on ARK2 (2026-11-20):
#   no change        2s      backend change   5s
#   frontend change  14s     recreate+healthy 12s
#
# Refusals are deliberate. This script does not touch the running container
# until a build has SUCCEEDED, so a broken commit can never take the archive
# down. It never prunes, never deletes an image, never resets someone's edits
# without being told to.
#
#   ./redeploy.sh                 # deploy whatever origin/branch has now
#   ./redeploy.sh --push          # push local commits to Gitea first
#   ./redeploy.sh --force         # discard hand-edits in app-v060
#   ./redeploy.sh --no-verify     # skip the post-deploy health sweep
#   ./redeploy.sh --branch X      # deploy a different branch
#   ./redeploy.sh --tag X         # build under a different tag (compose unaffected)
#
# Run it from the workstation (it ssh's over itself) or as root on the NAS.
# Exit 0 means: built, recreated, healthy, and not leaking the home IP.

set -u

STACK_DIR=/srv/archive
APP_DIR=$STACK_DIR/app-v060
COMPOSE=$STACK_DIR/compose-v060-vpn.yaml   # absolute: the git work happens in APP_DIR
CT=ta-v060
HOME_IP_FILE=/root/.phy6-home-ip
SSH_HOST=${PHY6_SSH_HOST:-nas}

BRANCH=upgrade/v0.6.0
TAG=phy6-archive:0.6.0-phy6
PUSH=0
FORCE=0
VERIFY=1
HEALTH_TIMEOUT=240

while [ $# -gt 0 ]; do
    case $1 in
        --push)      PUSH=1 ;;
        --force)     FORCE=1 ;;
        --no-verify) VERIFY=0 ;;
        --branch)    BRANCH=$2; shift ;;
        --tag)       TAG=$2; shift ;;
        -h|--help)   sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
    shift
done

say()  { printf '\n== %s\n' "$*"; }
ok()   { printf '   ok   %s\n' "$*"; }
bad()  { printf '   FAIL %s\n' "$*" >&2; }
die()  { bad "$*"; exit 1; }

# --- mode selection --------------------------------------------------------
# Root on the NAS means run here; anything else means drive it over ssh. The
# script is piped through ssh rather than installed, so the version that runs is
# always the one in the repo, never a stale /root copy.
if [ "$(id -u)" != 0 ] || [ ! -d "$APP_DIR" ]; then
    command -v ssh >/dev/null 2>&1 || die "needs ssh to reach $SSH_HOST, or root on the NAS"
    args=''
    [ "$PUSH" = 1 ]      && args="$args --push"
    [ "$FORCE" = 1 ]     && args="$args --force"
    [ "$VERIFY" = 0 ]    && args="$args --no-verify"
    [ -n "$BRANCH" ]     && args="$args --branch $BRANCH"
    [ -n "$TAG" ]        && args="$args --tag $TAG"
    # shellcheck disable=SC2086
    exec ssh -T "$SSH_HOST" "sudo sh -s -- $args" <"$0"
fi

cd "$APP_DIR" || die "cannot cd $APP_DIR"

# --- gate 1: the source tree ----------------------------------------------
# A dirty clone means someone edited the app on the NAS. Those edits are not in
# git and a reset would destroy them, so stop and make it explicit.
DIRTY=$(git status --porcelain)
if [ -n "$DIRTY" ]; then
    if [ "$FORCE" != 1 ]; then
        bad "app-v060 has local modifications (not in git):"
        printf '%s\n' "$DIRTY" | sed 's/^/        /' >&2
        die "refusing to reset. Commit them, copy them out, or re-run with --force."
    fi
    say "--force: discarding local modifications in app-v060"
fi

BEFORE_SHA=$(git rev-parse --short HEAD)
say "fetching origin/$BRANCH"
git fetch origin "$BRANCH" --quiet || die "git fetch failed (Gitea unreachable?)"
git checkout -q "$BRANCH" 2>/dev/null || git checkout -q -B "$BRANCH" "origin/$BRANCH"
git reset --hard --quiet "origin/$BRANCH" || die "reset to origin/$BRANCH failed"
AFTER_SHA=$(git rev-parse --short HEAD)
ok "tree clean at $AFTER_SHA ($(git log -1 --pretty=%s))"
[ "$BEFORE_SHA" = "$AFTER_SHA" ] && ok "already at origin/$BRANCH - rebuilding anyway (idempotent)"

# --- gate 2: build ---------------------------------------------------------
# The image build is NOT a syntax gate. collectstatic does not import the whole
# app, so a file with a syntax error can build clean and only explode at boot -
# which means the first thing that notices is a dead container. Parse every
# backend module first (ast, no imports, no side effects, no __pycache__) and
# refuse before anything is built or restarted.
say "syntax check backend/"
if ! python3 -c 'import ast,sys,pathlib
bad=[]
for p in sorted(pathlib.Path(sys.argv[1]).rglob("*.py")):
    try: ast.parse(p.read_text(errors="replace"),str(p))
    except SyntaxError as e: bad.append("%s:%s: %s"%(p,e.lineno,e.msg))
if bad:
    print("\n".join(bad)); sys.exit(1)' "$APP_DIR/backend"; then
    die "backend syntax errors - nothing was built, nothing was restarted"
fi
ok "parsed $(find "$APP_DIR/backend" -name '*.py' | wc -l) modules clean"

# Whatever is running right now, remember it. If the build or the recreate goes
# wrong, this id is the way back.
PREV_IMG=$(docker image inspect -f '{{.Id}}' "$TAG" 2>/dev/null | cut -c8-19)
[ -n "$PREV_IMG" ] && ok "previous image: $TAG => $PREV_IMG"

say "building $TAG"
T0=$(date +%s)
if ! docker build -t "$TAG" --progress=plain . >/tmp/phy6-redeploy-build.log 2>&1; then
    bad "BUILD FAILED - the running container was not touched"
    tail -25 /tmp/phy6-redeploy-build.log | sed 's/^/        /' >&2
    exit 1
fi
T1=$(date +%s)
BUILD_S=$((T1 - T0))
ok "built in ${BUILD_S}s"
CACHED=$(grep -c 'CACHED$' /tmp/phy6-redeploy-build.log 2>/dev/null || echo 0)
ok "layer cache hits: $CACHED"

# --- gate 3: recreate only the app ----------------------------------------
# --no-deps because the VPN namespace, ES and redis are healthy and must not be
# bounced; ta shares the VPN container's netns, which survives on its own.
say "recreating $CT"
T2=$(date +%s)
docker compose -f "$COMPOSE" up -d --force-recreate --no-deps ta >/tmp/phy6-redeploy-up.log 2>&1 \
    || die "compose recreate failed - see /tmp/phy6-redeploy-up.log"

STATUS=unknown
i=0
while [ "$i" -lt "$HEALTH_TIMEOUT" ]; do
    STATUS=$(docker inspect -f '{{.State.Health.Status}}' "$CT" 2>/dev/null || echo missing)
    [ "$STATUS" = healthy ] && break
    [ "$STATUS" = missing ] && break
    sleep 1
    i=$((i + 1))
done
T3=$(date +%s)
UP_S=$((T3 - T2))

if [ "$STATUS" != healthy ]; then
    bad "$CT is '$STATUS' after ${UP_S}s"
    docker logs --tail 30 "$CT" 2>&1 | sed 's/^/        /' >&2

    # A container that boots broken is worse than an old one that works. Nothing
    # has been migrated and no data has been touched at this point, so putting
    # the previous image back is safe - and leaving it to a human at 3am is not.
    if [ -n "$PREV_IMG" ]; then
        say "auto-rollback to $PREV_IMG"
        docker tag "$PREV_IMG" "$TAG" || die "retag failed - STOP AND ROLL BACK BY HAND"
        docker compose -f "$COMPOSE" up -d --force-recreate --no-deps ta >/tmp/phy6-redeploy-rb.log 2>&1 \
            || die "rollback recreate failed - see /tmp/phy6-redeploy-rb.log"
        i=0
        while [ "$i" -lt "$HEALTH_TIMEOUT" ]; do
            STATUS=$(docker inspect -f '{{.State.Health.Status}}' "$CT" 2>/dev/null || echo missing)
            [ "$STATUS" = healthy ] && break
            sleep 1
            i=$((i + 1))
        done
        if [ "$STATUS" = healthy ]; then
            ok "rolled back to $PREV_IMG and healthy again"
            die "deploy of $AFTER_SHA REJECTED - archive is back on the previous build"
        fi
        bad "ROLLBACK ALSO UNHEALTHY ('$STATUS') - this is not the commit's fault. INVESTIGATE NOW."
        exit 1
    fi
    die "unhealthy and no previous image to roll back to"
fi
ok "healthy in ${UP_S}s"

# --- gate 4: prove it still works -----------------------------------------
# "Healthy" only means the healthcheck passed. These are the four things that
# have actually broken before: the app, the egress IP, the PO token provider,
# and the celery worker.
if [ "$VERIFY" = 1 ]; then
    say "verifying"
    FAIL=0

    CODE=$(docker exec "$CT" curl -sS -m 15 -o /dev/null -w '%{http_code}' http://localhost:8000/api/health/ 2>/dev/null)
    if [ "$CODE" = 200 ]; then ok "api /health/ = 200"; else bad "api /health/ = ${CODE:-no answer}"; FAIL=1; fi

    EG=$(docker exec "$CT" curl -sS -m 20 https://api.ipify.org 2>/dev/null | tr -d '\r\n ')
    if [ -z "$EG" ]; then
        bad "egress: no answer (inconclusive - tunnel or IP service down)"
        FAIL=1
    elif [ -f "$HOME_IP_FILE" ] && [ "$EG" = "$(cat "$HOME_IP_FILE")" ]; then
        bad "EGRESS LEAK: archive is leaving from the home IP ($EG)"
        FAIL=1
    else
        ok "egress $EG (not the home IP)"
    fi

    POT=$(docker exec "$CT" curl -sS -m 10 -o /dev/null -w '%{http_code}' http://127.0.0.1:4416/ping 2>/dev/null)
    if [ "$POT" = 200 ]; then ok "po-token provider = 200"; else bad "po-token provider = ${POT:-no answer}"; FAIL=1; fi

    if docker exec "$CT" celery -A task.celery inspect active >/tmp/phy6-celery.log 2>&1; then
        ok "celery worker answering ($(grep -c 'celery@' /tmp/phy6-celery.log) node)"
    else
        bad "celery worker not answering"; FAIL=1
    fi

    [ "$FAIL" = 1 ] && die "deployed but NOT verified - see the failures above"
fi

say "done"
printf '   build %ss + recreate %ss = %ss total\n' "$BUILD_S" "$UP_S" "$((BUILD_S + UP_S))"
printf '   deployed %s (%s)\n' "$AFTER_SHA" "$TAG"
[ -n "$PREV_IMG" ] && printf '   rollback: docker tag %s %s && docker compose -f %s up -d --force-recreate --no-deps ta\n' "$PREV_IMG" "$TAG" "$COMPOSE"
exit 0
