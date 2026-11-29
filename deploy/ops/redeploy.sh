#!/bin/sh
# PHY6: the change -> deploy loop for the TubeArchivist fork.            v2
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
# Refusals are deliberate and every gate fails CLOSED: the running container is
# not touched until the build, the Django import check, the migration plan and
# the schema decision have all passed. Nothing here prunes an image it did not
# tag, deletes a backup it did not make, or resets someone's edits unbidden.
#
#   ./redeploy.sh                  # deploy whatever origin/branch has now
#   ./redeploy.sh --push           # push local commits to Gitea first
#   ./redeploy.sh --status         # what is live, what origin is, what I can revert to
#   ./redeploy.sh --history        # audit trail (last 20 deploys)
#   ./redeploy.sh --rollback       # back to the newest retained image
#   ./redeploy.sh --rollback REF   # back to a specific image id or keep- tag
#   ./redeploy.sh --gc             # prune retained images/backups beyond policy
#   ./redeploy.sh --schema-ok      # ALLOW a commit that carries unapplied migrations
#   ./redeploy.sh --worker         # roll ONLY the worker tier, when the queue is idle
#   ./redeploy.sh --allow-busy     # roll the worker even with downloads in flight
#   ./redeploy.sh --skip-preflight # emergency only: skip check + migrate --plan
#   ./redeploy.sh --force          # discard hand-edits in app-v060
#   ./redeploy.sh --no-verify      # skip the post-deploy health sweep
#   ./redeploy.sh --branch X       # deploy a different branch
#   ./redeploy.sh --tag X          # build under a different tag (compose unaffected)
#
# Run it from the workstation (it ssh's over itself) or as root on the NAS.
# Exit 0 means: built, recreated, healthy, verified, and not leaking the home IP.

set -u

# When this runs on the NAS the script has been copied to /tmp/phy6-redeploy.XXXX,
# so $0 is not the name an operator can retype. Keep the real one for the hints.
case ${0##*/} in phy6-redeploy.*) ME=deploy/ops/redeploy.sh ;; *) ME=$0 ;; esac

# Site configuration from deploy/ops/ops.env next to this script (git-ignored) when present;
# anything already in the environment wins. Nothing host-specific is committed.
_self_dir=$(CDPATH= cd -- "$(dirname -- "$0")" 2>/dev/null && pwd -P) || _self_dir=
if [ -n "${_self_dir:-}" ] && [ -r "$_self_dir/ops.env" ]; then
    set -a
    . "$_self_dir/ops.env"
    set +a
fi

# Paths are derived from where this script lives, so the repository carries no host layout:
# on the NAS the checkout is <stack>/app-<version>/deploy/ops/redeploy.sh. Override with
# PHY6_APP_DIR when the script is copied out of the tree (it is piped over ssh, for one).
# Two path identities: where this copy of the script lives, and where the stack lives. They are
# the same when run on the NAS as root, and differ when run from a workstation (this file is
# piped over ssh, and the paths it hands over must be the remote ones).
# This script copies itself to /tmp and re-execs, so $0 stops being inside the tree: the
# checkout is carried across that in PHY6_SELF_APP_DIR, and passed explicitly over ssh.
SELF_APP_DIR=${PHY6_SELF_APP_DIR:-$(CDPATH= cd -- "$(dirname -- "$0")/../.." 2>/dev/null && pwd -P)}
export PHY6_SELF_APP_DIR=$SELF_APP_DIR
if [ -z "${SELF_APP_DIR:-}" ] || [ ! -d "$SELF_APP_DIR/backend" ]; then
    echo "redeploy: cannot locate the checkout - run it from the tree, or set PHY6_STACK_DIR" >&2
    exit 78
fi
STACK_DIR=${PHY6_STACK_DIR:-$(dirname -- "$SELF_APP_DIR")}
APP_DIR=${PHY6_APP_DIR:-$STACK_DIR/app-v060}
COMPOSE=$STACK_DIR/compose-v060-vpn.yaml   # absolute: the git work happens in APP_DIR
CT=ta-v060                                 # app container (compose service: ta) - WEB TIER
CT_WORKER=ta-v060-worker                   # celery+beat container (compose service: ta-worker)
HOME_IP_FILE=/root/.phy6-home-ip
AUDIT=$STACK_DIR/deploy-history.jsonl      # append-only, one JSON object per run
BK_DIR=$STACK_DIR/backups                  # tank: a DIFFERENT pool than the live DB
LOCK=$STACK_DIR/.redeploy.lock
SSH_HOST=${PHY6_SSH_HOST:-}
OPS_NEEDED_ENV="PHY6_SSH_HOST"

# The branch this tree publishes and deploys. It is `master` now: the v0.6.0 work became
# the repository's default, and master had sat on upstream's 2023 TA_VERSION bump ever
# since. That was a fast-forward, not a rewrite -- master was an ancestor of this work.
BRANCH=master
TAG=phy6-ark2:1.0.0
PUSH=0
FORCE=0
VERIFY=1
SCHEMA_OK=0
ALLOW_BUSY=0
SKIP_PREFLIGHT=0
KEEP_RETAIN=10        # dated rollback tags to keep. Was 5 until 2026-11-29, when a day of
                      # speed work produced six deploys and 5 would have left anchors from
                      # that day alone; 10 spans roughly two days at this cadence.
BK_RETAIN=10         # db snapshots to keep
HEALTH_TIMEOUT=240
MODE=deploy          # deploy | status | history | rollback | gc | worker
RB_REF=
AFTER_SHA= PREV_SHA= LIVE_ID= IMAGE_ID= KEEP_TAG= BUILD_S=0 UP_S=0 MIG_HASH=

# NOTE: argument parsing happens AFTER the self-copy re-exec, not here. The
# re-exec used to sit below this loop, and the loop `shift`s every parameter
# away, so `exec sh "$SELF" "$@"` re-ran the script with an EMPTY argument list
# and every flag was silently dropped: --force, --worker, --rollback, --status,
# --gc, --schema-ok, --allow-busy all turned into a plain deploy. Prove any
# change here with `bash -x ./deploy/ops/redeploy.sh --status 2>&1 | grep exec`,
# which must show the flag in the exec line.

say()  { printf '\n== %s\n' "$*"; }
ok()   { printf '   ok   %s\n' "$*"; }
# --- phase timings ----------------------------------------------------------
# phase_start / phase_end <name>: every phase prints its own seconds, so a slow
# deploy is a measurement and not a debate. T_TOTAL opens when the lock is taken.
T_TOTAL=0 T_PHASE=0 PHASE_SUMMARY=''
phase_start() { T_PHASE=$(date +%s); }
phase_end()   {
    _d=$(( $(date +%s) - T_PHASE ))
    ok "$1: ${_d}s"
    PHASE_SUMMARY="$PHASE_SUMMARY $1=${_d}s"
}
say_total()   {
    printf '   phases:%s | total %ss\n' "$PHASE_SUMMARY" "$(( $(date +%s) - T_TOTAL ))"
}
warn() { printf '   WARN %s\n' "$*" >&2; }
bad()  { printf '   FAIL %s\n' "$*" >&2; }
die()  { bad "$*"; OUTCOME=${OUTCOME_OVERRIDE:-refused}; REASON="$*"; exit 1; }
# 'docker compose run' complains about the legacy tubearchivist containers living
# in the same compose project on every single call. Drop that line from logs meant
# for a human; keeping it would bury the real error.
noise() { grep -v 'Found orphan containers' || true; }

# --- audit trail -----------------------------------------------------------
# Every deploy appends exactly one line, including the ones that refused.
# Without it there is no way to answer "was the archive on 0.6.0 or on the old
# build last Tuesday", which is the first question asked after a bad night.
OUTCOME=refused
REASON="did not reach the deploy stage"
_esc() { printf '%s' "$1" | tr -d '"\\' | tr '\n' ' ' | cut -c1-300; }

# >>> resolve_image_sha
# resolve_image_sha <image-ref> — a short commit for an image, or the short image id.
#
# WHY THIS EXISTS: the rollback anchor was named from the `org.phy6.commit` label
# alone, so an image built outside redeploy.sh (plain `docker build`, no --label)
# produced `phy6-archive:keep-unknown-20261120T172435Z`. An audit trail that says
# "unknown" is worse than one that says "7cf002c2537f": the id can always be traced
# back to a build, the word cannot. Never emit a placeholder.
#
# Order: our own label -> the OCI standard label (other builders set it) -> image id.
resolve_image_sha() {
    local ref=$1 sha
    sha=$(docker inspect -f '{{index .Config.Labels "org.phy6.commit"}}' "$ref" 2>/dev/null || true)
    case $sha in
        '' | '<no value>'*) ;;                                   # fall through
        *) printf '%s' "$sha"; return 0 ;;
    esac
    sha=$(docker inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$ref" 2>/dev/null || true)
    case $sha in
        '' | '<no value>'*) ;;
        *) printf '%s' "$(printf '%s' "$sha" | cut -c1-12)"; return 0 ;;
    esac
    sha=$(docker inspect -f '{{.Id}}' "$ref" 2>/dev/null || true)
    printf '%s' "$(printf '%s' "${sha#sha256:}" | cut -c1-12)"
}
# <<< resolve_image_sha
audit() {
    # Rollbacks are audited too: "was the archive on 0.6.0 or on the old build last
    # Tuesday" is exactly the question a rollback raises, and a rollback that left
    # no trace was the hole in the first version of this.
    case $MODE in deploy|rollback|worker) ;; *) return 0 ;; esac
    printf '{"ts":"%s","mode":"%s","commit":"%s","prev":"%s","image":"%s","build_s":%s,"up_s":%s,"mig":"%s","outcome":"%s","reason":"%s"}\n' \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$(_esc "$MODE")" "$(_esc "$AFTER_SHA")" "$(_esc "$PREV_SHA")" \
        "$(_esc "$IMAGE_ID")" "$BUILD_S" "$UP_S" "$(_esc "$MIG_HASH")" \
        "$(_esc "$OUTCOME")" "$(_esc "$REASON")" >>"$AUDIT" 2>/dev/null \
        || printf '   WARN could not write audit log %s\n' "$AUDIT" >&2
}
LOCK_MKDIR=0
# One log per run, created by whoever runs the deploy. A fixed /tmp path is a trap: a
# previous run as another user leaves a file this user cannot write, and the probe then
# reports "worker not answering" because its own output went nowhere.
BUSY_LOG=$(mktemp "${TMPDIR:-/tmp}/phy6-busy-count.XXXXXX") || BUSY_LOG=/dev/null
release_lock() { [ "$LOCK_MKDIR" = 1 ] && rmdir "$LOCK.d" 2>/dev/null; rm -f "$BUSY_LOG"; return 0; }
on_exit() { release_lock; audit; }
trap on_exit EXIT

# --- never run from the file this script is about to rewrite ----------------
# Gate 1 does `git reset --hard`, and on 2026-11-23 that rewrote THIS FILE while
# sh was still reading it from disk. The shell seeks by byte offset, so the newly
# inserted gate 1b was skipped without a word: the compose file was never
# installed, the worker tier was never created, and the deploy still reported
# "finished clean". Running from a private copy makes the script immune to its own
# checkout moving underneath it.
#
# This block MUST stay above the argument parser: "$@" is intact here, and the
# parser consumes it. Below the parser the re-exec silently passed no flags.
if [ "${PHY6_SELF_COPY:-0}" != 1 ]; then
    SELF=$(mktemp /tmp/phy6-redeploy.XXXXXX) || die "cannot create a temp copy of itself"
    cat "$0" >"$SELF" || die "cannot copy itself to $SELF"
    PHY6_SELF_COPY=1
    export PHY6_SELF_COPY
    exec sh "$SELF" "$@"
fi

# --- arguments --------------------------------------------------------------
while [ $# -gt 0 ]; do
    case $1 in
        --push)           PUSH=1 ;;
        --force)          FORCE=1 ;;
        --no-verify)      VERIFY=0 ;;
        --schema-ok)      SCHEMA_OK=1 ;;
        --allow-busy)     ALLOW_BUSY=1 ;;
        --worker)         MODE=worker ;;
        --skip-preflight) SKIP_PREFLIGHT=1 ;;
        --status)         MODE=status ;;
        --history)        MODE=history ;;
        --gc)             MODE=gc ;;
        --rollback)       MODE=rollback
                          case ${2:-} in
                              ''|-*) ;;
                              *) RB_REF=$2; shift ;;
                          esac ;;
        --branch)         BRANCH=$2; shift ;;
        --tag)            TAG=$2; shift ;;
        -h|--help)        awk 'NR>1 && /^set -u/{exit} NR>1{sub(/^# ?/,"");print}' "$0"; exit 0 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
    shift
done

mig_hash_live() {
    docker exec "$CT" python -c "import sqlite3,hashlib
c=sqlite3.connect('/cache/db.sqlite3')
r=[x[0] for x in c.execute('select app||\".\"||name from django_migrations order by 1')]
print(hashlib.sha256('|'.join(r).encode()).hexdigest()[:16], len(r))" 2>/dev/null || echo ''
}

# --- /app/static is a HOST bind mount --------------------------------------
# The SPA baked into the image at /app/static is MASKED by bind-mounting
# $STACK_DIR/frontend over it, so whatever is on the host is what the browser
# gets. A frontend fix can therefore build clean, pass every gate, go healthy,
# and change nothing on screen (2026-11-23: the queue's "Move page to top"
# button shipped that way and the UI still ran a bundle from hours earlier).
# Mirror the IMAGE's own assets into the host dir -- from a throwaway container,
# because the live container's /app/static IS the mount -- and say out loud
# whether index.html actually changed, so "no visible change" is never a guess.
sync_frontend_from_image() {
    _img=$1
    _fe=$STACK_DIR/frontend
    # Is /app/static actually a host mount? Ask the running container, not the compose
    # text: a ${VAR} in the path, or a second compose file, made the old grep miss and the
    # function then returned 0 without a word -- which shipped a stale bundle while the
    # deploy reported success. That is the exact failure this function exists to prevent,
    # so the fallback is to look at what is really bound.
    _mounted=0
    if grep -q "$_fe:/app/static" "$COMPOSE" 2>/dev/null; then
        _mounted=1
    elif docker ps --format '{{.Names}}' 2>/dev/null | while read -r _c; do
            docker inspect "$_c" \
                --format '{{range .Mounts}}{{.Source}}:{{.Destination}}{{println}}{{end}}' \
                2>/dev/null
        done | grep -qx "$_fe:/app/static"; then
        _mounted=1
    fi

    if [ "$_mounted" = 0 ]; then
        if [ -f "$_fe/index.html" ]; then
            warn "no /app/static mount found, but $_fe holds an index.html - mirroring anyway"
        else
            return 0
        fi
    fi
    say "mirroring the SPA from $_img into $_fe"
    _old=$(md5sum "$_fe/index.html" 2>/dev/null | cut -d' ' -f1)
    if ! _tmp=$(docker create "$_img" 2>/dev/null); then
        warn "could not create a throwaway container - the UI would keep the host bundle"
        return 1
    fi
    if docker cp "$_tmp:/app/static/." "$_fe/" >/tmp/phy6-fe-mirror.log 2>&1; then
        docker rm -f "$_tmp" >/dev/null 2>&1
        _new=$(md5sum "$_fe/index.html" 2>/dev/null | cut -d' ' -f1)
        if [ -n "$_old" ] && [ "$_old" = "$_new" ]; then
            ok "SPA unchanged (index.html ${_new%"${_new#????????}"}) - same bundle as before"
        else
            ok "SPA refreshed: index.html ${_old%"${_old#????????}"} -> ${_new%"${_new#????????}"}"
        fi
        return 0
    fi
    docker rm -f "$_tmp" >/dev/null 2>&1
    bad "could not mirror the SPA into $_fe"
    sed 's/^/        /' /tmp/phy6-fe-mirror.log >&2
    return 1
}

# --- the acceptance test, shared by deploy and rollback --------------------
# "Healthy" only means the healthcheck passed. These are the five things that
# have actually broken before: the app, the egress IP, the PO token provider,
# the celery worker, and the search cluster.
verify_live() {
    say "verifying"
    FAIL=0

    # The slow probes are independent of the fast ones: launch the two egress
    # curls (network RTT each) and the celery inspect (multi-second) in the
    # background FIRST, run the fast local checks while they fly, then `wait`
    # and evaluate in the original order. Same probes, same verdicts, and the
    # wall clock of the slowest probe instead of the sum of them all.
    _CELERY_BG=0
    if docker inspect -f '{{.State.Running}}' "$CT_WORKER" 2>/dev/null | grep -q true; then
        _CELERY_BG=1
        ( docker exec "$CT_WORKER" timeout 40 celery -A task.celery inspect active >/tmp/phy6-celery.log 2>&1; \
          echo $? >/tmp/phy6-celery.rc ) &
    fi
    for TIER in "$CT_WORKER" "$CT"; do
        if docker inspect -f '{{.State.Running}}' "$TIER" 2>/dev/null | grep -q true; then
            ( docker exec "$TIER" curl -sS -m 20 https://api.ipify.org 2>/dev/null | tr -d '\r\n ' ) \
                >"/tmp/phy6-eg-$TIER" &
        fi
    done

    CODE=$(docker exec "$CT" curl -sS -m 15 -o /dev/null -w '%{http_code}' http://localhost:8000/api/health/ 2>/dev/null)
    if [ "$CODE" = 200 ]; then ok "api /health/ = 200"; else bad "api /health/ = ${CODE:-no answer}"; FAIL=1; fi

    POT=$(docker exec "$CT" curl -sS -m 10 -o /dev/null -w '%{http_code}' http://127.0.0.1:4416/ping 2>/dev/null)
    if [ "$POT" = 200 ]; then ok "po-token provider = 200"; else bad "po-token provider = ${POT:-no answer}"; FAIL=1; fi

    # ES has xpack security on: an unauthenticated GET returns 401, which is not
    # the same as "up". Authenticate with the password the app already holds in
    # its env (ES_URL/ELASTIC_PASSWORD), and never echo it.
    ESH=$(docker exec "$CT" sh -c 'curl -sS -m 15 -u "elastic:${ELASTIC_PASSWORD:-}" "$ES_URL/_cluster/health"' 2>/dev/null \
          | tr -d ' ' | sed -n 's/.*"status":"\([a-z]*\)".*/\1/p')

    # --- collect the parallel probes, in the original order and verdicts ----
    wait    # every background probe (egress and celery alike) must be home first
    # Egress is checked on BOTH tiers. The web container is what the user sees, but
    # the worker is what talks to YouTube: a worker that lost its VPN namespace would
    # scrape from the home IP while a web-only probe reported ok.
    #
    # A worker that is not running is skipped, not failed: gate 9 starts it AFTER this
    # gate, so a stack whose worker tier does not exist yet (first deploy after the
    # split) could otherwise never pass verification - the deploy was dead on arrival.
    # A --worker deploy is the exception: that one is explicitly about the worker.
    for TIER in "$CT_WORKER" "$CT"; do
        TIER_UP=$(docker inspect -f '{{.State.Running}}' "$TIER" 2>/dev/null || echo missing)
        if [ "$TIER_UP" != true ]; then
            if [ "$TIER" = "$CT_WORKER" ] && [ "$MODE" != worker ]; then
                warn "egress ($TIER): not running - skipped (gate 9 starts it after this gate)"
            else
                bad "egress ($TIER): not running"
                FAIL=1
            fi
            continue
        fi
        EG=$(cat "/tmp/phy6-eg-$TIER" 2>/dev/null)
        if [ -z "$EG" ]; then
            bad "egress ($TIER): no answer (inconclusive - tunnel or IP service down)"
            FAIL=1
        elif [ -f "$HOME_IP_FILE" ] && [ "$EG" = "$(cat "$HOME_IP_FILE")" ]; then
            bad "EGRESS LEAK ($TIER): leaving from the home IP ($EG)"
            FAIL=1
        else
            ok "egress ($TIER) $EG (not the home IP)"
        fi
        rm -f "/tmp/phy6-eg-$TIER"
    done

    # The worker lives in its own container, so ask it there. A web deploy must
    # not be judged on the worker's state: that coupling is exactly what the tier
    # split removed. Only a worker roll is held to this check.
    if [ "$_CELERY_BG" = 1 ]; then
        if [ "$(cat /tmp/phy6-celery.rc 2>/dev/null)" = 0 ]; then
            ok "celery worker answering ($(grep -c 'celery@' /tmp/phy6-celery.log | tr -d ' ') node)"
        else
            if [ "$MODE" = worker ]; then
                bad "celery worker not answering"; FAIL=1
            else
                warn "celery worker ($CT_WORKER) not answering - downloads are stalled, web tier is NOT affected"
            fi
        fi
    else
        if [ "$MODE" = worker ]; then
            bad "celery worker ($CT_WORKER) not running"; FAIL=1
        else
            warn "celery worker ($CT_WORKER) not running - downloads are stalled, web tier is NOT affected"
        fi
    fi

    case $ESH in
        green|yellow) ok "elasticsearch cluster: $ESH" ;;
        red)          bad "elasticsearch cluster: RED (search is broken)"; FAIL=1 ;;
        *)            bad "elasticsearch cluster: ${ESH:-no answer} (auth or reachability - search is unusable)"; FAIL=1 ;;
    esac

    if [ "$FAIL" = 1 ]; then
        OUTCOME=unverified
        REASON="$MODE reached a running container, but the verify sweep failed"
        die "$MODE is NOT verified - see the failures above"
    fi
}

# --- mode selection --------------------------------------------------------
# Root on the NAS means run here; anything else means drive it over ssh. The
# script is copied to a temp file over ssh rather than installed, so what runs is
# always the repo copy, never a stale /root one.
if [ "$(id -u)" != 0 ] || [ ! -d "$APP_DIR" ]; then
    [ -n "$SSH_HOST" ] || die "set PHY6_SSH_HOST (the NAS as ssh knows it), or run this as root on the NAS"
    command -v ssh >/dev/null 2>&1 || die "needs ssh to reach $SSH_HOST, or root on the NAS"
    if [ "$PUSH" = 1 ]; then
        git rev-parse --show-toplevel >/dev/null 2>&1 || die "--push needs a local git clone"
        # This clone's Gitea remote is named 'gitea', not 'origin'; the NAS clone
        # uses 'origin'. Push to whichever exists.
        PR=gitea
        git remote | grep -qx gitea || PR=origin
        say "pushing local $BRANCH to $PR"
        git push -q "$PR" HEAD:"$BRANCH" || die "git push $PR $BRANCH failed"
        ok "pushed $(git rev-parse --short HEAD)"
    fi
    args=''
    [ "$PUSH" = 1 ]           && args="$args --push"
    [ "$FORCE" = 1 ]          && args="$args --force"
    [ "$VERIFY" = 0 ]         && args="$args --no-verify"
    [ "$SCHEMA_OK" = 1 ]      && args="$args --schema-ok"
    [ "$ALLOW_BUSY" = 1 ]     && args="$args --allow-busy"
    [ "$SKIP_PREFLIGHT" = 1 ] && args="$args --skip-preflight"
    [ "$BRANCH" != master ] && args="$args --branch $BRANCH"
    [ "$TAG" != phy6-ark2:1.0.0 ] && args="$args --tag $TAG"
    case $MODE in
        status)   args="$args --status" ;;
        history)  args="$args --history" ;;
        gc)       args="$args --gc" ;;
        rollback) args="$args --rollback $RB_REF" ;;
        worker)   args="$args --worker" ;;
    esac
    # The script is copied to a temp file on the NAS and run from there, NOT piped
    # into `sh -s`. A piped script shares stdin with every command it launches, and
    # `docker compose run` reads stdin - so it swallowed the rest of the script and
    # the shell hit EOF mid-deploy (proven the hard way, 2026-11-20: the recreate
    # finished but the verify gate never ran). Still a fresh copy every run, never
    # a stale /root one.
    REMOTE="t=\$(mktemp /tmp/phy6-redeploy.XXXXXX) && cat >\"\$t\" && sh \"\$t\"$args; rc=\$?; rm -f \"\$t\"; exit \$rc"
    # shellcheck disable=SC2086
    exec ssh -T "$SSH_HOST" \
        "sudo env PHY6_SELF_APP_DIR='$APP_DIR' PHY6_APP_DIR='$APP_DIR' PHY6_STACK_DIR='$STACK_DIR' sh -c '$REMOTE'" <"$0"
fi

cd "$APP_DIR" || die "cannot cd $APP_DIR"

# (the self-copy guard lives above the argument parser -- see the comment there:
# below it, `"$@"` is always empty and every flag is silently dropped)

fetch_origin() {
    git fetch origin "$BRANCH" --quiet || die "git fetch failed (Gitea unreachable?)"
}

# ===========================================================================
# read-only modes
# ===========================================================================
if [ "$MODE" = history ]; then
    [ -f "$AUDIT" ] || { echo "no deploys recorded yet ($AUDIT)"; exit 0; }
    echo "== last 20 deploys ($AUDIT)"
    tail -20 "$AUDIT" | sed 's/^/  /'
    exit 0
fi

if [ "$MODE" = status ]; then
    say "live"
    if docker inspect "$CT" >/dev/null 2>&1; then
        printf '   container   %s  (%s, health=%s, started %s)\n' "$CT" \
            "$(docker inspect -f '{{.State.Status}}' "$CT")" \
            "$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$CT")" \
            "$(docker inspect -f '{{.State.StartedAt}}' "$CT")"
        printf '   image       %s => %s\n' "$TAG" "$(docker inspect -f '{{.Image}}' "$CT")"
        LBL=$(docker inspect -f '{{index .Config.Labels "org.phy6.commit"}}' "$CT" 2>/dev/null)
        case $LBL in '<no value>'*|'') warn "no org.phy6.commit label (image predates v2)" ;;
                     *) printf '   commit      %s\n' "$LBL" ;; esac
    else
        bad "container $CT does not exist"
    fi

    if fetch_origin >/dev/null 2>&1; then
        printf '   tree        %s  origin/%s %s  behind=%s\n' \
            "$(git rev-parse --short HEAD)" "$BRANCH" "$(git rev-parse --short origin/"$BRANCH")" \
            "$(git rev-list --count HEAD..origin/"$BRANCH" 2>/dev/null || echo '?')"
        [ -n "$(git status --porcelain)" ] && warn "app-v060 tree is DIRTY"
    else
        warn "could not reach Gitea; origin state unknown"
    fi

    # `docker images` prints in tag order, and a keep tag is `keep-<sha>-<stamp>`, so that is
    # alphabetical by the SHA: the twelve anchors shown were whichever commits happened to sort
    # last, not the twelve most recent. On 2026-11-29 this listed nothing newer than five days
    # old while 87 anchors existed, the newest six hours old — a status page that hides the
    # anchors it exists to show. Sort on CreatedAt instead, and name the named anchors, which
    # are deliberately outside the keep- namespace so `--gc` can never prune them.
    say "rollback anchors (keep-* tagged before every deploy, newest first)"
    KEEPS=$(docker images --format '{{.CreatedAt}}\t{{.Repository}}:{{.Tag}}\t{{.Size}}' \
        | grep -E ':keep-|:known-good-' | sort -r | head -12 \
        | awk -F'\t' '{printf "%s  %s  (built %s)\n", $2, $3, $1}')
    if [ -n "$KEEPS" ]; then printf '%s\n' "$KEEPS" | sed 's/^/   /'; else warn "none yet - the next deploy creates the first"; fi

    say "db snapshots ($BK_DIR)"
    if [ -d "$BK_DIR" ] && [ -n "$(ls -A "$BK_DIR" 2>/dev/null)" ]; then
        ls -1t "$BK_DIR"/db.sqlite3.* 2>/dev/null | head -8 | while read -r f; do
            printf '   %-58s %sKB\n' "$(basename "$f")" "$(($(stat -c %s "$f" 2>/dev/null || echo 0) / 1024))"
        done
        N=$(ls -1 "$BK_DIR"/db.sqlite3.* 2>/dev/null | wc -l | tr -d ' ')
        [ "$N" -gt 8 ] && printf '   ... %s total\n' "$N"
    else
        warn "no db snapshots yet"
    fi

    say "last deploys"
    if [ -f "$AUDIT" ]; then tail -5 "$AUDIT" | sed 's/^/   /'; else echo "   none recorded"; fi
    exit 0
fi

# --- single flight ---------------------------------------------------------
# Two deploys interleaving means one tags an image while the other recreates
# from it: the classic way to end up running something nobody built. flock is
# present on SCALE; the mkdir path covers a coreutils-less future.
take_lock() {
    if command -v flock >/dev/null 2>&1; then
        exec 9>"$LOCK" || die "cannot open $LOCK"
        flock -n 9 || die "another redeploy/rollback is already running ($LOCK)"
        ok "lock: $LOCK (flock)"
    else
        mkdir "$LOCK.d" 2>/dev/null || die "another redeploy is running, or stale $LOCK.d (rm -rf it if certain)"
        LOCK_MKDIR=1
        ok "lock: $LOCK.d (mkdir)"
    fi
}
take_lock
T_TOTAL=$(date +%s)

# --- rolling the worker tier ----------------------------------------------
# How many tasks is the worker ACTUALLY executing right now?
#
# Two traps this avoids:
#   * the broker queue can be empty while the worker is busy, because the message was
#     already prefetched into the worker and is no longer in Redis;
#   * celery's `active` list keeps a prefetched-but-never-run record forever after a
#     worker restart, with acknowledged=False -- a phantom that looks like a download.
#
# A record whose time_start predates the container cannot be executing. Prints -1 if
# the worker does not answer at all.
worker_live_count() {
    local log="$BUSY_LOG" started_at started_epoch live=0 ts
    if ! docker exec "$CT_WORKER" timeout 40 celery -A task.celery inspect active >"$log" 2>&1; then
        printf '%s' -1
        return 0
    fi
    if ! grep -q '{' "$log"; then
        printf '%s' 0
        return 0
    fi
    started_at=$(docker inspect -f '{{.State.StartedAt}}' "$CT_WORKER" 2>/dev/null)
    started_epoch=$(date -d "$started_at" +%s 2>/dev/null || echo 0)
    for ts in $(grep -o "time_start': [0-9]*" "$log" | awk '{print $2}'); do
        if [ "$started_epoch" -gt 0 ] && [ "$ts" -lt "$started_epoch" ]; then
            continue   # prefetched by a previous container: dead record
        fi
        live=$((live + 1))
    done
    printf '%s' "$live"
}

roll_worker_tier() {
    # Shared by `--worker` and by gate 9. Hard failure by default (the caller is a
    # worker roll), soft with argument "soft" so a *web* deploy that already passed
    # its own checks is not marked failed because the queue side would not roll.
    SOFT=${1:-hard}
    say "recreating $CT_WORKER"
    T2=$(date +%s)
    OUTCOME=worker_recreate_failed
    REASON="compose recreate of $CT_WORKER failed"
    if ! docker compose -f "$COMPOSE" --env-file "$STACK_DIR/.env" up -d --force-recreate --no-deps ta-worker >/tmp/phy6-worker-up.log 2>&1; then
        if [ "$SOFT" = soft ]; then
            warn "compose recreate of $CT_WORKER failed - web tier is fine, downloads are not"
            printf '   logs: /tmp/phy6-worker-up.log\n        \n'
            return 1
        fi
        die "compose recreate failed - see /tmp/phy6-worker-up.log"
    fi

    STATUS=unknown
    i=0
    while [ "$i" -lt "$HEALTH_TIMEOUT" ]; do
        STATUS=$(docker inspect -f '{{.State.Health.Status}}' "$CT_WORKER" 2>/dev/null || echo missing)
        [ "$STATUS" = healthy ] && break
        sleep 1
        i=$((i + 1))
    done
    UP_S=$(( $(date +%s) - T2 ))

    if [ "$STATUS" != healthy ]; then
        bad "$CT_WORKER is '$STATUS' after ${UP_S}s"
        docker logs --tail 40 "$CT_WORKER" 2>&1 | sed 's/^/        /' >&2
        if [ "$SOFT" = soft ]; then
            warn "$CT_WORKER is unhealthy - web tier is fine, downloads are stopped"
            printf '   fix by hand or: %s --worker\n' "$ME"
            return 1
        fi
        OUTCOME=worker_unhealthy
        REASON="worker unhealthy after roll; web tier untouched"
        die "worker roll FAILED - the web tier is still up and healthy, only downloads are stopped"
    fi
    ok "worker healthy in ${UP_S}s"

    # Booting is not serving: ask celery to answer before calling it done.
    if [ "$VERIFY" = 1 ]; then
        if docker exec "$CT_WORKER" timeout 40 celery -A task.celery inspect active >/tmp/phy6-celery.log 2>&1; then
            ok "celery worker answering ($(grep -c 'celery@' /tmp/phy6-celery.log | tr -d ' ') node)"
        else
            if [ "$SOFT" = soft ]; then
                warn "celery does not answer inside $CT_WORKER - downloads are stopped"
                return 1
            fi
            OUTCOME=worker_not_answering
            REASON="worker booted but celery does not answer"
            die "worker booted but celery does not answer - downloads are still stopped"
        fi
    fi
    return 0
}


# ===========================================================================
# --rollback: put a known-good image back, behind the same health gate
# ===========================================================================
if [ "$MODE" = rollback ]; then
    if [ -z "$RB_REF" ]; then
        RB_REF=$(docker images --format '{{.Repository}}:{{.Tag}}' | grep ':keep-' | while read -r t; do
                     printf '%s %s\n' "$(docker image inspect -f '{{.Created}}' "$t" 2>/dev/null)" "$t"
                 done | sort -r | head -1 | cut -d' ' -f2)
        [ -n "$RB_REF" ] || die "no keep-* image to roll back to; pass an explicit ref"
    fi
    docker image inspect "$RB_REF" >/dev/null 2>&1 || die "$RB_REF is not a local image"
    TARGET_ID=$(docker image inspect -f '{{.Id}}' "$RB_REF")
    LIVE_ID=$(docker inspect -f '{{.Image}}' "$CT" 2>/dev/null || echo none)
    say "rollback"
    printf '   now   %s\n   to    %s (%s)\n' "$LIVE_ID" "$RB_REF" "$TARGET_ID"

    MIG_BEFORE=$(mig_hash_live)
    OUTCOME=rolled_back
    REASON="manual rollback to $RB_REF"
    IMAGE_ID=$TARGET_ID
    # Commit labels for the audit line: after a rollback "which build is it now"
    # is the whole question, and the tag name is not the answer.
    AFTER_SHA=$(docker image inspect -f '{{index .Config.Labels "org.phy6.commit"}}' "$TARGET_ID" 2>/dev/null || echo '')
    case $AFTER_SHA in '<no value>'*) AFTER_SHA='' ;; esac
    PREV_SHA=$(resolve_image_sha "$CT")

    say "retagging $RB_REF as $TAG"
    docker tag "$TARGET_ID" "$TAG" || die "retag failed - nothing was restarted"
    # Same bind-mount trap in reverse: rolling the backend back while the host
    # dir keeps the newer SPA serves a UI that talks to an older API.
    sync_frontend_from_image "$TAG" || warn "SPA not mirrored - the UI may still be the newer bundle"
    docker compose -f "$COMPOSE" --env-file "$STACK_DIR/.env" up -d --force-recreate --no-deps ta >/tmp/phy6-rb-up.log 2>&1 \
        || die "recreate failed - see /tmp/phy6-rb-up.log"
    STATUS=unknown
    i=0
    while [ "$i" -lt "$HEALTH_TIMEOUT" ]; do
        STATUS=$(docker inspect -f '{{.State.Health.Status}}' "$CT" 2>/dev/null || echo missing)
        case $STATUS in healthy|missing) break ;; esac
        sleep 1
        i=$((i + 1))
    done
    if [ "$STATUS" != healthy ]; then
        docker logs --tail 30 "$CT" 2>&1 | sed 's/^/        /' >&2
        OUTCOME=rollback_failed
        die "the rolled-back image is '$STATUS' too - INVESTIGATE NOW (nothing else was touched)"
    fi
    ok "healthy after ${i}s"
    MIG_AFTER=$(mig_hash_live)
    if [ -n "$MIG_BEFORE" ] && [ -n "$MIG_AFTER" ] && [ "$MIG_BEFORE" != "$MIG_AFTER" ]; then
        warn "the migration set CHANGED during this rollback - code and schema may be out of step"
        warn "snapshots in $BK_DIR are the way back"
    fi
    # A rollback that is only "healthy" has not been shown to work either.
    if [ "$VERIFY" = 1 ]; then
        verify_live
    fi
    # The worker tier runs the same image. Leaving it on the new one after a
    # rollback would mean the web tier is old and the worker is new - the exact
    # split-brain the tier split exists to avoid. Roll it too, but never at the
    # cost of a download in flight: a rollback is urgent, not important.
    RB_BUSY=0
    if docker exec "$CT_WORKER" timeout 40 celery -A task.celery inspect active >/tmp/phy6-rb-busy.log 2>&1; then
        grep -q '{' /tmp/phy6-rb-busy.log && RB_BUSY=1
    fi
    if [ "$RB_BUSY" = 1 ]; then
        warn "worker kept its image (queue busy) - it is now AHEAD of the web tier"
        printf '   when the queue drains: %s --worker\n' "$ME"
    else
        roll_worker_tier soft || warn "worker did not roll back - it may still be ahead of the web tier"
    fi

    say "rolled back to $RB_REF"
    exit 0
fi

# ===========================================================================
# --gc: enforce retention. Only ever touches keep-* tags and db.sqlite3.* files.
# ===========================================================================
gc_keep_tags() {
    LIVE_ID=$(docker inspect -f '{{.Image}}' "$CT" 2>/dev/null || echo none)
    TMP=/tmp/phy6-keeps.$$
    # Order by the UTC stamp baked into the tag name, NOT by {{.CreatedAt}}: that is
    # the image's build time, so sorting on it can prune the anchor you just made and
    # keep an old one. The tag name is the only record of when the anchor was taken.
    docker images --format '{{.Repository}}:{{.Tag}} {{.ID}}' | grep ':keep-' \
        | while read -r t id; do
              st=$(printf '%s' "$t" | sed -n 's/.*-\([0-9]\{8\}T[0-9]\{6\}Z\)$/\1/p')
              printf '%s %s %s\n' "${st:-00000000T000000Z}" "$id" "$t"
          done | sort >"$TMP"
    # One anchor per image: the newest tag survives, older duplicates are pure noise
    # (six tags for one image is what made this function necessary). Select with
    # sort, not awk '>': awk reads '20261120T170000Z' as the number 20261120, so
    # every stamp compares equal and it keeps the OLDEST anchor.
    sort -r "$TMP" | awk '!seen[$2]++ {print $3}' >"$TMP.newest"
    awk 'NR==FNR {newest[$1]=1; next} !($3 in newest) {print $3}' "$TMP.newest" "$TMP" >"$TMP.dupes"
    while read -r t; do
        [ -n "$t" ] || continue
        docker rmi "$t" >/dev/null 2>&1 && ok "pruned duplicate anchor $t" || warn "could not prune $t"
    done <"$TMP.dupes"
    # Then keep the newest KEEP_RETAIN distinct images, and never the running one.
    awk 'NR==FNR {newest[$1]=1; next} ($3 in newest) {print $1" "$3}' "$TMP.newest" "$TMP" \
        | sort | cut -d' ' -f2 >"$TMP.distinct"
    TOTAL=$(wc -l <"$TMP.distinct" | tr -d ' ')
    if [ "$TOTAL" -gt "$KEEP_RETAIN" ]; then
        head -n $((TOTAL - KEEP_RETAIN)) "$TMP.distinct" | while read -r t; do
            if [ "$(docker image inspect -f '{{.Id}}' "$t" 2>/dev/null)" = "$LIVE_ID" ]; then
                warn "keeping $t (it is what is running)"
                continue
            fi
            docker rmi "$t" >/dev/null 2>&1 && ok "pruned $t" || warn "could not prune $t"
        done
    fi
    rm -f "$TMP" "$TMP.newest" "$TMP.dupes" "$TMP.distinct"
}
gc_backups() {
    [ -d "$BK_DIR" ] || return 0
    ls -1t "$BK_DIR"/db.sqlite3.* 2>/dev/null | tail -n +$((BK_RETAIN + 1)) | while read -r f; do
        rm -f "$f" && ok "pruned $(basename "$f")"
    done
}
if [ "$MODE" = gc ]; then
    say "retention: keep last $KEEP_RETAIN images, $BK_RETAIN db snapshots"
    gc_keep_tags
    gc_backups
    say "gc done"
    exit 0
fi


# --- worker-only path ------------------------------------------------------
# The worker is rolled on its own schedule because rolling it kills whatever
# download is running. `--worker` advances ONLY the worker tier to the image
# already tagged $TAG: no fetch, no build, no touch of the web tier. A plain
# deploy rolls it too, but only when the queue is idle (see gate 9).
if [ "$MODE" = worker ]; then
    say "worker roll -> $TAG"
    IMAGE_ID=$(docker image inspect -f '{{.Id}}' "$TAG" 2>/dev/null) || die "image $TAG is not built yet - run a normal deploy first"
    PREV_SHA=$(git rev-parse --short HEAD 2>/dev/null || echo '')
    AFTER_SHA=$PREV_SHA
    BUSY=0
    LIVE_TASKS=$(worker_live_count)
    if [ "${LIVE_TASKS:-0}" -lt 0 ]; then
        warn "worker not answering - (re)creating it"
    elif [ "${LIVE_TASKS:-0}" -gt 0 ]; then
        BUSY=1
        if [ "$ALLOW_BUSY" != 1 ]; then
            bad "worker has $LIVE_TASKS live task(s) in flight:"
            grep -A3 '{' "$BUSY_LOG" | head -8 | sed 's/^/        /' >&2
            die "worker busy - recreating it now would kill a download mid-file (override with --allow-busy)"
        fi
        warn "--allow-busy: recreating the worker mid-task"
    else
        ok "worker idle"
    fi

    roll_worker_tier

    OUTCOME=ok
    REASON="worker rolled to $IMAGE_ID"
    printf '   %s on %s\n' "$CT_WORKER" "$IMAGE_ID"
    exit 0
fi

# ===========================================================================
# deploy
# ===========================================================================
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
fetch_origin
# Gate 1 only looks at uncommitted files. A clean clone can still be AHEAD of origin, and the
# reset below would throw those commits away -- recoverable from the reflog, but only if
# somebody notices they are gone. The header promises this script never resets unasked work.
if git rev-parse --verify --quiet "origin/$BRANCH" >/dev/null; then
    AHEAD=$(git rev-list --count "origin/$BRANCH..HEAD" 2>/dev/null || echo 0)
    if [ "${AHEAD:-0}" -gt 0 ] && [ "$FORCE" != 1 ]; then
        bad "app-v060 has $AHEAD commit(s) that are not on origin/$BRANCH:"
        git log --oneline "origin/$BRANCH..HEAD" | sed 's/^/        /' >&2
        die "the reset below would discard them. Push them, copy the patch out, or re-run with --force."
    fi
    [ "${AHEAD:-0}" -gt 0 ] && say "--force: discarding $AHEAD local commit(s) ahead of origin/$BRANCH"
fi
git checkout -q "$BRANCH" 2>/dev/null || git checkout -q -B "$BRANCH" "origin/$BRANCH"
git reset --hard --quiet "origin/$BRANCH" || die "reset to origin/$BRANCH failed"
AFTER_SHA=$(git rev-parse --short HEAD)
ok "tree clean at $AFTER_SHA ($(git log -1 --pretty=%s))"
[ "$BEFORE_SHA" = "$AFTER_SHA" ] && ok "already at origin/$BRANCH - rebuilding anyway (idempotent)"

# --- gate 1b: the compose file the script will actually be using -----------
# $COMPOSE lives OUTSIDE the checkout, so a compose change merged to git used to
# need a human to copy it in by hand - and it silently didn't happen (2026-11-23:
# the frontend bind mount sat in git for hours while the live stack had no mount
# at all, so every frontend deploy quietly fell back to `docker cp`). Install the
# tracked file, keep the previous one under a dated name, and prove it parses
# BEFORE a single container is touched.
# Gate 1b runs before the keep-tag block below, so the stamp it needs to date the
# compose backup has to be set here, not there. (set -u killed the deploy at the
# first use of an unset STAMP: nothing had been copied yet, so it failed safe.)
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
TRACKED_COMPOSE=$APP_DIR/deploy/compose-v060-vpn.yaml
if [ -f "$TRACKED_COMPOSE" ]; then
    if cmp -s "$TRACKED_COMPOSE" "$COMPOSE"; then
        ok "live compose already matches git"
    else
        COMPOSE_BAK=$COMPOSE.bak-$STAMP     # never pruned: this is the way back
        cp -a "$COMPOSE" "$COMPOSE_BAK" || die "cannot back up $COMPOSE"
        cp -a "$TRACKED_COMPOSE" "$COMPOSE" || die "cannot install the tracked compose file"
        ok "installed tracked compose (previous kept as $(basename "$COMPOSE_BAK"))"
    fi
    if ! docker compose -f "$COMPOSE" --env-file "$STACK_DIR/.env" config -q 2>/tmp/phy6-compose-err; then
        bad "the compose file does not parse:"
        sed 's/^/        /' /tmp/phy6-compose-err >&2
        if [ -n "${COMPOSE_BAK:-}" ]; then
            cp -a "$COMPOSE_BAK" "$COMPOSE" && warn "restored the previous compose file"
        fi
        die "compose gate failed - no container was touched"
    fi
    ok "compose parses"
else
    warn "no tracked compose at $TRACKED_COMPOSE - using the live file as-is"
fi

# The bind mount (compose line ~134) means an EMPTY host dir serves an empty
# /app/static: a blank UI, which looks exactly like a broken build. Seed it from
# the running container before the recreate can mount it.
FE_DIR=$STACK_DIR/frontend
if grep -q "$FE_DIR:/app/static" "$COMPOSE" 2>/dev/null; then
    mkdir -p "$FE_DIR" || die "cannot create $FE_DIR"
    if [ -z "$(ls -A "$FE_DIR" 2>/dev/null)" ]; then
        if docker exec "$CT" test -d /app/static 2>/dev/null; then
            docker cp "$CT:/app/static/." "$FE_DIR/" >/dev/null 2>&1 \
                && ok "seeded $FE_DIR from the running container ($(ls -1 "$FE_DIR" | wc -l | tr -d ' ') entries)" \
                || warn "could not seed $FE_DIR - the UI would come up blank"
        else
            warn "$FE_DIR is empty and $CT has no /app/static to seed from"
        fi
    else
        ok "frontend dir present ($(ls -1 "$FE_DIR" | wc -l | tr -d ' ') entries)"
    fi
fi

# --- what is running right now --------------------------------------------
# The rollback anchor is the image the container is ACTUALLY running, not
# whatever "$TAG" happens to point at: after any manual retag those differ, and
# rolling back to the wrong one is how you roll forward into the same brick.
LIVE_ID=$(docker inspect -f '{{.Image}}' "$CT" 2>/dev/null || echo '')
PREV_SHA=$(resolve_image_sha "$CT")
if [ -n "$LIVE_ID" ]; then
    ok "running now: $PREV_SHA ($LIVE_ID)"
    # Reuse an anchor that already points at this exact image instead of piling up
    # one dated tag per run: six deploys gave six identical keep-tags, which makes
    # 'docker images | grep keep-' useless exactly when you are reading it in a hurry.
    # {{.ID}} is the SHORT (12 hex) id, so compare as a prefix of the full id.
    KEEP_TAG=$(docker images --format '{{.Repository}}:{{.Tag}} {{.ID}}' \
        | awk -v id="${LIVE_ID#sha256:}" 'index(id,$2)==1 && $1 ~ /:keep-/ {print $1; exit}')
    if [ -n "$KEEP_TAG" ]; then
        ok "rollback anchor already exists: $KEEP_TAG"
    else
        KEEP_TAG="phy6-archive:keep-$PREV_SHA-$STAMP"
        if docker tag "$LIVE_ID" "$KEEP_TAG" 2>/dev/null; then
            ok "pinned running image as $KEEP_TAG"
        else
            KEEP_TAG=""
            warn "could not pin the running image; the fallback anchor is a bare id (prunable)"
        fi
    fi
else
    warn "no running $CT - this deploy has no previous image to fall back to"
fi

# --- gate 2: parse every module -------------------------------------------
# The image build is NOT a syntax gate. collectstatic does not import the whole
# app, so a file with a syntax error can build clean and only explode at boot -
# meaning the first thing that notices is a dead container. Proven the hard way
# on 2026-11-20: `def broken_probe(:` shipped and crash-looped. Parse every
# backend module first (ast: no imports, no side effects, no __pycache__).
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
ok "parsed $(cd "$APP_DIR/backend" && find . -name '*.py' | wc -l | tr -d ' ') modules clean"

# --- gate 3: build --------------------------------------------------------
say "building $TAG"
T0=$(date +%s)
if ! docker build -t "$TAG" \
        --label "org.phy6.commit=$AFTER_SHA" \
        --label "org.phy6.branch=$BRANCH" \
        --label "org.phy6.built=$STAMP" \
        --progress=plain . >/tmp/phy6-redeploy-build.log 2>&1; then
    bad "BUILD FAILED - the running container was not touched"
    tail -25 /tmp/phy6-redeploy-build.log | sed 's/^/        /' >&2
    die "build failed"
fi
T1=$(date +%s)
BUILD_S=$((T1 - T0))
IMAGE_ID=$(docker image inspect -f '{{.Id}}' "$TAG")
ok "built in ${BUILD_S}s as $IMAGE_ID"
ok "layer cache hits: $(grep -c 'CACHED$' /tmp/phy6-redeploy-build.log 2>/dev/null || echo 0)"

# The image now holds the new SPA, but /app/static is a host bind mount, so the
# browser cannot see it until the host dir is refreshed.
phase_start
sync_frontend_from_image "$TAG" || die "frontend mirror failed - the browser would keep the old bundle"
phase_end mirror

# --- gate 4: preflight the NEW image without touching the live one --------
# "It builds" is not "it imports". manage.py check loads every app, so a bad
# import or a broken model dies here instead of during the recreate window.
# Then migrate --plan asks Django what it WOULD apply: an empty plan is the only
# state in which a recreate cannot change the schema behind our back.
if [ "$SKIP_PREFLIGHT" = 1 ]; then
    warn "--skip-preflight: not proving the image imports, not checking migrations"
else
    say "preflight $AFTER_SHA (one-off container, live app untouched)"
    PF=/tmp/phy6-preflight.log
    phase_start
    # ONE one-off container for both halves: two `compose run`s cost two
    # container starts per deploy. check first, then the plan; the
    # PHY6_CHECK_OK marker tells a failed import apart from a failed plan read.
    if ! docker compose -f "$COMPOSE" --env-file "$STACK_DIR/.env" run --rm --no-deps --entrypoint sh ta \
            -c 'python manage.py check && echo PHY6_CHECK_OK && python manage.py migrate --plan' \
            >"$PF" 2>&1 </dev/null; then
        if grep -q PHY6_CHECK_OK "$PF"; then
            bad "migrate --plan could not run - refusing to guess"
        else
            bad "manage.py check FAILED - this image would not boot"
        fi
        tail -20 "$PF" | noise | sed 's/^/        /' >&2
        if grep -q PHY6_CHECK_OK "$PF"; then
            die "preflight failed: migration plan unknown (live container untouched)"
        fi
        die "preflight failed: image imports incorrectly (live container untouched)"
    fi
    ok "manage.py check clean"
    PLAN=$PF    # the plan now shares the log with the check output
    phase_end preflight
    # Does this deploy carry schema changes? Gate 6 has to know: a snapshot failure is
    # survivable for a code-only deploy and fatal for one that will run migrations.
    SCHEMA_CHANGES=0
    if grep -q 'No planned migration operations' "$PLAN"; then
        ok "migration plan empty - this deploy cannot change the schema"
    else
        SCHEMA_CHANGES=1
        bad "this commit CARRIES SCHEMA CHANGES:"
        # Django prints plan lines UNINDENTED ('user.0002_x'), not '  user.0002_x';
        # matching '^ ' here silently showed the operator an empty list.
        sed -n '/^Planned operations:/,$p' "$PLAN" | tail -n +2 | noise | head -25 | sed 's/^/        /' >&2
        if [ "$SCHEMA_OK" != 1 ]; then
            die "refusing to migrate automatically. Review the plan, then re-run with --schema-ok (a db snapshot is taken first)."
        fi
        warn "--schema-ok given: run.sh WILL apply these during the recreate"
    fi
fi

# --- gate 5: what is the worker doing? (informational, does NOT block) -----
# This used to be a hard gate because celery lived inside $CT: recreating the
# app killed the worker mid-task and left a partial file with the bandwidth
# already spent. After the tier split, celery runs in $CT_WORKER and is not
# touched by `up -d --no-deps ta`, so an in-flight download no longer has any
# say over whether a web fix ships. It is still worth knowing.
# The ONE authoritative busy ask happens in gate 9 (worker_live_count), after
# the recreate and WITH phantom filtering (prefetched-but-dead records). Asking
# again here cost a second celery round trip per deploy and its unfiltered
# answer was the LESS accurate of the two. BUSY stays a belt-and-suspenders
# variable for gate 9's elif; nothing else reads it.
BUSY=0

# --- gate 6: snapshot the DB, cross-pool ----------------------------------
# The DB is sqlite at /cache/db.sqlite3 on the tank pool. A snapshot of it is
# ~200KB and lands on tank, a different pool, so a tank problem cannot take
# the only copy of the subscriptions, playlists and settings with it. Uses
# sqlite's own backup API, which is consistent even while celery writes.
phase_start
MIG_HASH=$(mig_hash_live)
[ -n "$MIG_HASH" ] && ok "migration set before: $MIG_HASH"
mkdir -p "$BK_DIR" 2>/dev/null
# docker cp from the container's tmpfs /tmp FAILS on ARK2 (2026-11-29, docker
# 28.3.1: "Could not find the file /tmp/db.snap" while the same path is visible
# to docker exec, and /cache copies fine) -- so the cp-based snapshot silently
# stopped landing on tank. Stream the backup over `docker exec` stdout instead:
# byte-identical (sha-verified before adoption), and the integrity marker rides
# on stderr so stdout stays pure file bytes.
BK="$BK_DIR/db.sqlite3.$(date -u +%Y%m%dT%H%M%SZ)@$AFTER_SHA"
if docker exec "$CT" python -c "import sqlite3,sys
s=sqlite3.connect('/cache/db.sqlite3'); d=sqlite3.connect('/tmp/db.snap')
s.backup(d); d.close()
print(sqlite3.connect('/tmp/db.snap').execute('pragma integrity_check').fetchone()[0], file=sys.stderr)
sys.stdout.buffer.write(open('/tmp/db.snap','rb').read())" 2>/tmp/phy6-snap.err >"$BK" \
   && grep -q ok /tmp/phy6-snap.err && [ -s "$BK" ]; then
    docker exec "$CT" rm -f /tmp/db.snap 2>/dev/null
    ok "db snapshot: $(basename "$BK") ($(($(stat -c %s "$BK" 2>/dev/null || echo 0) / 1024))KB, integrity ok)"
else
    rm -f "$BK"    # a partial stream must never look like a snapshot
    docker exec "$CT" rm -f /tmp/db.snap 2>/dev/null
    # A --schema-ok run has been told "a db snapshot is taken first". If it was not, the
    # recreate below advances the live schema with no way back, so this is a refusal and
    # not a warning. Code-only deploys can proceed: nothing touches the DB.
    if [ "${SCHEMA_CHANGES:-0}" = 1 ]; then
        die "db snapshot FAILED and this deploy carries migrations -- refusing to migrate without a backup"
    fi
    warn "db snapshot failed (continuing: no migration plan was approved, so nothing modifies the DB)"
fi
phase_end snapshot

# --- gate 7: recreate only the app ---------------------------------------
# --no-deps because the VPN namespace, ES and redis are healthy and must not be
# bounced; ta shares the VPN container's netns, which survives on its own.
say "recreating $CT"
phase_start
T2=$(date +%s)
OUTCOME_OVERRIDE=recreate_failed
docker compose -f "$COMPOSE" --env-file "$STACK_DIR/.env" up -d --force-recreate --no-deps ta >/tmp/phy6-redeploy-up.log 2>&1 \
    || die "compose recreate failed - see /tmp/phy6-redeploy-up.log"
unset OUTCOME_OVERRIDE
phase_end recreate

STATUS=unknown
i=0
while [ "$i" -lt "$HEALTH_TIMEOUT" ]; do
    STATUS=$(docker inspect -f '{{.State.Health.Status}}' "$CT" 2>/dev/null || echo missing)
    case $STATUS in healthy|missing) break ;; esac
    sleep 1
    i=$((i + 1))
done
T3=$(date +%s)
UP_S=$((T3 - T2))

if [ "$STATUS" != healthy ]; then
    bad "$CT is '$STATUS' after ${UP_S}s"
    docker logs --tail 30 "$CT" 2>&1 | sed 's/^/        /' >&2

    # A container that boots broken is worse than an old one that works, so put
    # the previous image back automatically. BUT run.sh applies migrations
    # during boot, so "nothing has been touched" only holds when the plan was
    # empty. If the migration set moved, say so loudly: the code is back, the
    # schema is not.
    MIG_NOW=$(mig_hash_live)
    if [ -n "$MIG_HASH" ] && [ -n "$MIG_NOW" ] && [ "$MIG_HASH" != "$MIG_NOW" ]; then
        bad "SCHEMA ADVANCED during this deploy ($MIG_HASH -> $MIG_NOW)"
        bad "the previous code is being restored, but the DB is now NEWER than it"
        warn "db snapshots in $BK_DIR - restoring one is a manual decision"
    fi

    if [ -n "$LIVE_ID" ]; then
        say "auto-rollback to $LIVE_ID"
        OUTCOME=rolled_back
        REASON="new image unhealthy ($STATUS); rolled back to $LIVE_ID"
        docker tag "$LIVE_ID" "$TAG" || die "retag failed - STOP AND ROLL BACK BY HAND"
        # /app/static is a HOST bind mount, so retagging the image does not put the SPA
        # back: the new bundle stays on the host and the rolled-back API would be served
        # with frontend code it does not have. Mirror the old image's assets first, the
        # same way --rollback does.
        sync_frontend_from_image "$LIVE_ID" || warn "SPA not restored to $LIVE_ID - the UI may be the newer bundle"
        docker compose -f "$COMPOSE" --env-file "$STACK_DIR/.env" up -d --force-recreate --no-deps ta >/tmp/phy6-redeploy-rb.log 2>&1 \
            || die "rollback recreate failed - see /tmp/phy6-redeploy-rb.log"
        i=0
        while [ "$i" -lt "$HEALTH_TIMEOUT" ]; do
            STATUS=$(docker inspect -f '{{.State.Health.Status}}' "$CT" 2>/dev/null || echo missing)
            [ "$STATUS" = healthy ] && break
            sleep 1
            i=$((i + 1))
        done
        if [ "$STATUS" = healthy ]; then
            ok "rolled back to $LIVE_ID and healthy again"
            OUTCOME_OVERRIDE=rolled_back
            die "deploy of $AFTER_SHA REJECTED - archive is back on the previous build"
        fi
        bad "ROLLBACK ALSO UNHEALTHY ('$STATUS') - this is not the commit's fault. INVESTIGATE NOW."
        OUTCOME=rollback_failed
        REASON="deploy AND rollback both unhealthy"
        exit 1
    fi
    die "unhealthy and no previous image to roll back to"
fi
ok "healthy in ${UP_S}s"
PHASE_SUMMARY="$PHASE_SUMMARY health=${UP_S}s"

# --- gate 8: prove it still works ----------------------------------------
# "Healthy" only means the healthcheck passed. These are the five things that
# have actually broken before: the app, the egress IP, the PO token provider,
# the celery worker, and the search cluster. Runs on the rollback path too - a
# rollback that is merely "healthy" has not been shown to work either.
if [ "$VERIFY" = 1 ]; then
    phase_start
    verify_live
    phase_end verify
fi

MIG_AFTER=$(mig_hash_live)
[ -n "$MIG_AFTER" ] && MIG_HASH="$MIG_HASH -> $MIG_AFTER"

# --- gate 9: the worker tier ----------------------------------------------
# This deploy recreated only $CT. The worker kept running, which is the whole
# point: an in-flight download was never interrupted, and nothing above judged
# this deploy on the queue's state. Worker code only changes when a commit
# touches task/ or the download path, so if the queue is idle, roll it now and
# leave one command meaning "everything is current".
phase_start
WORKER_ID=$(docker inspect -f '{{.Image}}' "$CT_WORKER" 2>/dev/null || echo '')
if [ "$WORKER_ID" = "$IMAGE_ID" ]; then
    ok "worker tier already on this image"
elif [ -z "$WORKER_ID" ]; then
    say "worker tier is not running - starting it"
    roll_worker_tier soft || FAILWORKER=1
elif [ "${BUSY:-0}" = 1 ]; then
    warn "worker still on $(printf '%s' "$WORKER_ID" | cut -c1-19) - queue busy, left alone"
    printf '   roll it once the queue drains: %s --worker\n' "$ME"
else
    # The broker queue being empty does NOT mean the worker is idle: a task it has
    # already prefetched sits in the worker, not in Redis. Rolling on "queue idle"
    # alone is how a 15-hour backup got killed mid-export. Ask the worker itself.
    LIVE_TASKS=$(worker_live_count)
    if [ "${LIVE_TASKS:-0}" -gt 0 ]; then
        BUSY=1
        warn "worker busy ($LIVE_TASKS live task(s)) - left alone, web tier is deployed"
        printf '   roll it when it finishes: %s --worker\n' "$ME"
    else
        say "queue idle - rolling the worker into step"
        roll_worker_tier soft || FAILWORKER=1
    fi
fi

OUTCOME=ok
REASON="deployed $AFTER_SHA"
[ -n "${FAILWORKER:-}" ] && REASON="deployed $AFTER_SHA (worker tier roll failed - web tier is fine)"
phase_end worker
say "done"
printf '   build %ss + recreate %ss = %ss total\n' "$BUILD_S" "$UP_S" "$((BUILD_S + UP_S))"
say_total
printf '   deployed %s (%s) as %s\n' "$AFTER_SHA" "$BRANCH" "$IMAGE_ID"
[ -n "$MIG_HASH" ] && printf '   migrations %s\n' "$MIG_HASH"
printf '   rollback: %s --rollback%s\n' "$ME" "${KEEP_TAG:+ $KEEP_TAG}"
printf '   retained: %s keep-tags, %s db snapshots (policy: %s / %s, gc with --gc)\n' \
    "$(docker images --format '{{.Tag}}' | grep -c '^keep-' | tr -d ' ')" \
    "$(ls -1 "$BK_DIR"/db.sqlite3.* 2>/dev/null | wc -l | tr -d ' ')" "$KEEP_RETAIN" "$BK_RETAIN"
exit 0
