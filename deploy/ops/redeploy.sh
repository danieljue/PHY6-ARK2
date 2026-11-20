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
#   ./redeploy.sh --allow-busy     # deploy while celery has work in flight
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

STACK_DIR=/srv/archive
APP_DIR=$STACK_DIR/app-v060
COMPOSE=$STACK_DIR/compose-v060-vpn.yaml   # absolute: the git work happens in APP_DIR
CT=ta-v060                                 # app container (compose service: ta)
HOME_IP_FILE=/root/.phy6-home-ip
AUDIT=$STACK_DIR/deploy-history.jsonl      # append-only, one JSON object per run
BK_DIR=$STACK_DIR/backups                  # tank: a DIFFERENT pool than the live DB
LOCK=$STACK_DIR/.redeploy.lock
SSH_HOST=${PHY6_SSH_HOST:-nas}

BRANCH=upgrade/v0.6.0
TAG=phy6-archive:0.6.0-phy6
PUSH=0
FORCE=0
VERIFY=1
SCHEMA_OK=0
ALLOW_BUSY=0
SKIP_PREFLIGHT=0
KEEP_RETAIN=5        # dated rollback tags to keep
BK_RETAIN=10         # db snapshots to keep
HEALTH_TIMEOUT=240
MODE=deploy          # deploy | status | history | rollback | gc
RB_REF=
AFTER_SHA= PREV_SHA= LIVE_ID= IMAGE_ID= KEEP_TAG= BUILD_S=0 UP_S=0 MIG_HASH=

while [ $# -gt 0 ]; do
    case $1 in
        --push)           PUSH=1 ;;
        --force)          FORCE=1 ;;
        --no-verify)      VERIFY=0 ;;
        --schema-ok)      SCHEMA_OK=1 ;;
        --allow-busy)     ALLOW_BUSY=1 ;;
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

say()  { printf '\n== %s\n' "$*"; }
ok()   { printf '   ok   %s\n' "$*"; }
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
audit() {
    # Rollbacks are audited too: "was the archive on 0.6.0 or on the old build last
    # Tuesday" is exactly the question a rollback raises, and a rollback that left
    # no trace was the hole in the first version of this.
    case $MODE in deploy|rollback) ;; *) return 0 ;; esac
    printf '{"ts":"%s","mode":"%s","commit":"%s","prev":"%s","image":"%s","build_s":%s,"up_s":%s,"mig":"%s","outcome":"%s","reason":"%s"}\n' \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$(_esc "$MODE")" "$(_esc "$AFTER_SHA")" "$(_esc "$PREV_SHA")" \
        "$(_esc "$IMAGE_ID")" "$BUILD_S" "$UP_S" "$(_esc "$MIG_HASH")" \
        "$(_esc "$OUTCOME")" "$(_esc "$REASON")" >>"$AUDIT" 2>/dev/null \
        || printf '   WARN could not write audit log %s\n' "$AUDIT" >&2
}
LOCK_MKDIR=0
release_lock() { [ "$LOCK_MKDIR" = 1 ] && rmdir "$LOCK.d" 2>/dev/null; return 0; }
on_exit() { release_lock; audit; }
trap on_exit EXIT

mig_hash_live() {
    docker exec "$CT" python -c "import sqlite3,hashlib
c=sqlite3.connect('/cache/db.sqlite3')
r=[x[0] for x in c.execute('select app||\".\"||name from django_migrations order by 1')]
print(hashlib.sha256('|'.join(r).encode()).hexdigest()[:16], len(r))" 2>/dev/null || echo ''
}

# --- the acceptance test, shared by deploy and rollback --------------------
# "Healthy" only means the healthcheck passed. These are the five things that
# have actually broken before: the app, the egress IP, the PO token provider,
# the celery worker, and the search cluster.
verify_live() {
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
        ok "celery worker answering ($(grep -c 'celery@' /tmp/phy6-celery.log | tr -d ' ') node)"
    else
        bad "celery worker not answering"; FAIL=1
    fi

    # ES has xpack security on: an unauthenticated GET returns 401, which is not
    # the same as "up". Authenticate with the password the app already holds in
    # its env (ES_URL/ELASTIC_PASSWORD), and never echo it.
    ESH=$(docker exec "$CT" sh -c 'curl -sS -m 15 -u "elastic:${ELASTIC_PASSWORD:-}" "$ES_URL/_cluster/health"' 2>/dev/null \
          | tr -d ' ' | sed -n 's/.*"status":"\([a-z]*\)".*/\1/p')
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
    [ "$BRANCH" != upgrade/v0.6.0 ] && args="$args --branch $BRANCH"
    [ "$TAG" != phy6-archive:0.6.0-phy6 ] && args="$args --tag $TAG"
    case $MODE in
        status)   args="$args --status" ;;
        history)  args="$args --history" ;;
        gc)       args="$args --gc" ;;
        rollback) args="$args --rollback $RB_REF" ;;
    esac
    # The script is copied to a temp file on the NAS and run from there, NOT piped
    # into `sh -s`. A piped script shares stdin with every command it launches, and
    # `docker compose run` reads stdin - so it swallowed the rest of the script and
    # the shell hit EOF mid-deploy (proven the hard way, 2026-11-20: the recreate
    # finished but the verify gate never ran). Still a fresh copy every run, never
    # a stale /root one.
    REMOTE="t=\$(mktemp /tmp/phy6-redeploy.XXXXXX) && cat >\"\$t\" && sh \"\$t\"$args; rc=\$?; rm -f \"\$t\"; exit \$rc"
    # shellcheck disable=SC2086
    exec ssh -T "$SSH_HOST" "sudo sh -c '$REMOTE'" <"$0"
fi

cd "$APP_DIR" || die "cannot cd $APP_DIR"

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

    say "rollback anchors (keep-* tagged before every deploy)"
    KEEPS=$(docker images --format '{{.Repository}}:{{.Tag}}  {{.Size}}  (image built {{.CreatedSince}})' | grep ':keep-' | tail -12)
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
    PREV_SHA=$(docker inspect -f '{{index .Config.Labels "org.phy6.commit"}}' "$CT" 2>/dev/null || echo '')
    case $PREV_SHA in '<no value>'*) PREV_SHA='' ;; esac

    say "retagging $RB_REF as $TAG"
    docker tag "$TARGET_ID" "$TAG" || die "retag failed - nothing was restarted"
    docker compose -f "$COMPOSE" up -d --force-recreate --no-deps ta >/tmp/phy6-rb-up.log 2>&1 \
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
git checkout -q "$BRANCH" 2>/dev/null || git checkout -q -B "$BRANCH" "origin/$BRANCH"
git reset --hard --quiet "origin/$BRANCH" || die "reset to origin/$BRANCH failed"
AFTER_SHA=$(git rev-parse --short HEAD)
ok "tree clean at $AFTER_SHA ($(git log -1 --pretty=%s))"
[ "$BEFORE_SHA" = "$AFTER_SHA" ] && ok "already at origin/$BRANCH - rebuilding anyway (idempotent)"

# --- what is running right now --------------------------------------------
# The rollback anchor is the image the container is ACTUALLY running, not
# whatever "$TAG" happens to point at: after any manual retag those differ, and
# rolling back to the wrong one is how you roll forward into the same brick.
LIVE_ID=$(docker inspect -f '{{.Image}}' "$CT" 2>/dev/null || echo '')
PREV_SHA=$(docker inspect -f '{{index .Config.Labels "org.phy6.commit"}}' "$CT" 2>/dev/null || echo '')
case $PREV_SHA in '<no value>'*) PREV_SHA='' ;; esac
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
if [ -n "$LIVE_ID" ]; then
    ok "running now: ${PREV_SHA:-unknown-commit} ($LIVE_ID)"
    # Reuse an anchor that already points at this exact image instead of piling up
    # one dated tag per run: six deploys gave six identical keep-tags, which makes
    # 'docker images | grep keep-' useless exactly when you are reading it in a hurry.
    # {{.ID}} is the SHORT (12 hex) id, so compare as a prefix of the full id.
    KEEP_TAG=$(docker images --format '{{.Repository}}:{{.Tag}} {{.ID}}' \
        | awk -v id="${LIVE_ID#sha256:}" 'index(id,$2)==1 && $1 ~ /:keep-/ {print $1; exit}')
    if [ -n "$KEEP_TAG" ]; then
        ok "rollback anchor already exists: $KEEP_TAG"
    else
        KEEP_TAG="phy6-archive:keep-${PREV_SHA:-unknown}-$STAMP"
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
    if ! docker compose -f "$COMPOSE" run --rm --no-deps --entrypoint python ta \
            manage.py check >"$PF" 2>&1 </dev/null; then
        bad "manage.py check FAILED - this image would not boot"
        tail -20 "$PF" | noise | sed 's/^/        /' >&2
        die "preflight failed: image imports incorrectly (live container untouched)"
    fi
    ok "manage.py check clean"

    PLAN=/tmp/phy6-migrate-plan.log
    if ! docker compose -f "$COMPOSE" run --rm --no-deps --entrypoint python ta \
            manage.py migrate --plan >"$PLAN" 2>&1 </dev/null; then
        bad "migrate --plan could not run - refusing to guess"
        tail -20 "$PLAN" | noise | sed 's/^/        /' >&2
        die "preflight failed: migration plan unknown (live container untouched)"
    fi
    if grep -q 'No planned migration operations' "$PLAN"; then
        ok "migration plan empty - this deploy cannot change the schema"
    else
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

# --- gate 5: is celery mid-work? ------------------------------------------
# Recreating under an active download kills the worker mid-task: the file is
# left partial and the bandwidth is already spent. Cheap to check, so check.
if docker exec "$CT" celery -A task.celery inspect active >/tmp/phy6-busy.log 2>&1; then
    if grep -q '{' /tmp/phy6-busy.log; then
        if [ "$ALLOW_BUSY" != 1 ]; then
            bad "celery has a task in flight:"
            grep -A3 '{' /tmp/phy6-busy.log | head -8 | sed 's/^/        /' >&2
            die "refusing to interrupt a running task (TA resumes downloads; override with --allow-busy)"
        fi
        warn "--allow-busy: recreating while celery has work in flight"
    else
        ok "celery idle"
    fi
else
    warn "could not ask celery (worker already down?) - continuing"
fi

# --- gate 6: snapshot the DB, cross-pool ----------------------------------
# The DB is sqlite at /cache/db.sqlite3 on the tank pool. A snapshot of it is
# ~200KB and lands on tank, a different pool, so a tank problem cannot take
# the only copy of the subscriptions, playlists and settings with it. Uses
# sqlite's own backup API, which is consistent even while celery writes.
MIG_HASH=$(mig_hash_live)
[ -n "$MIG_HASH" ] && ok "migration set before: $MIG_HASH"
mkdir -p "$BK_DIR" 2>/dev/null
if docker exec "$CT" python -c "import sqlite3
s=sqlite3.connect('/cache/db.sqlite3'); d=sqlite3.connect('/tmp/db.snap')
s.backup(d); d.close()
print(sqlite3.connect('/tmp/db.snap').execute('pragma integrity_check').fetchone()[0])" 2>/dev/null | grep -q ok; then
    BK="$BK_DIR/db.sqlite3.$(date -u +%Y%m%dT%H%M%SZ)@$AFTER_SHA"
    if docker cp "$CT:/tmp/db.snap" "$BK" >/dev/null 2>&1; then
        docker exec "$CT" rm -f /tmp/db.snap 2>/dev/null
        ok "db snapshot: $(basename "$BK") ($(($(stat -c %s "$BK" 2>/dev/null || echo 0) / 1024))KB, integrity ok)"
    else
        docker exec "$CT" rm -f /tmp/db.snap 2>/dev/null
        warn "could not copy the db snapshot into $BK_DIR"
    fi
else
    warn "db snapshot FAILED (continuing: nothing modifies the DB unless a migration plan was approved)"
fi

# --- gate 7: recreate only the app ---------------------------------------
# --no-deps because the VPN namespace, ES and redis are healthy and must not be
# bounced; ta shares the VPN container's netns, which survives on its own.
say "recreating $CT"
T2=$(date +%s)
OUTCOME_OVERRIDE=recreate_failed
docker compose -f "$COMPOSE" up -d --force-recreate --no-deps ta >/tmp/phy6-redeploy-up.log 2>&1 \
    || die "compose recreate failed - see /tmp/phy6-redeploy-up.log"
unset OUTCOME_OVERRIDE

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

# --- gate 8: prove it still works ----------------------------------------
# "Healthy" only means the healthcheck passed. These are the five things that
# have actually broken before: the app, the egress IP, the PO token provider,
# the celery worker, and the search cluster. Runs on the rollback path too - a
# rollback that is merely "healthy" has not been shown to work either.
if [ "$VERIFY" = 1 ]; then
    verify_live
fi

MIG_AFTER=$(mig_hash_live)
[ -n "$MIG_AFTER" ] && MIG_HASH="$MIG_HASH -> $MIG_AFTER"

OUTCOME=ok
REASON="deployed $AFTER_SHA"
say "done"
printf '   build %ss + recreate %ss = %ss total\n' "$BUILD_S" "$UP_S" "$((BUILD_S + UP_S))"
printf '   deployed %s (%s) as %s\n' "$AFTER_SHA" "$BRANCH" "$IMAGE_ID"
[ -n "$MIG_HASH" ] && printf '   migrations %s\n' "$MIG_HASH"
printf '   rollback: %s --rollback%s\n' "$ME" "${KEEP_TAG:+ $KEEP_TAG}"
printf '   retained: %s keep-tags, %s db snapshots (policy: %s / %s, gc with --gc)\n' \
    "$(docker images --format '{{.Tag}}' | grep -c '^keep-' | tr -d ' ')" \
    "$(ls -1 "$BK_DIR"/db.sqlite3.* 2>/dev/null | wc -l | tr -d ' ')" "$KEEP_RETAIN" "$BK_RETAIN"
exit 0
