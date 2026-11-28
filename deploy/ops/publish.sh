#!/bin/sh
# publish.sh -- push this repository to every mirror and prove the mirrors agree.
#
#   deploy/ops/publish.sh              # lint, push branches + tags, verify the mirrors
#   deploy/ops/publish.sh --dry-run    # say what would be pushed, touch nothing
#   deploy/ops/publish.sh --check      # only compare the mirrors, push nothing
#   LINT=0 deploy/ops/publish.sh       # skip the lint gate (emergencies only)
#
# Three things this refuses to skip, because each one has already gone wrong once:
#   * a clean tree           -- half-edited work does not get published
#   * credential patterns    -- the publication audit, as a gate instead of a memory
#   * pre-commit             -- exactly what .github/workflows/pre_commit.yml runs, run here
#                               first, so a red lint is something you see instead of something
#                               you are told about after the branch is already public
#
# "Keep gitea and github the same" is a property to check, not an intention: after pushing,
# every branch and tag tip is compared across the mirrors and the script fails when one of
# them did not receive the last push. Remotes are read from git config, so a new mirror is
# one `git remote add`.

set -eu

MIRRORS=${MIRRORS:-"gitea github"}
BRANCH=$(git rev-parse --abbrev-ref HEAD)
DRY=0
CHECK_ONLY=0

while [ $# -gt 0 ]; do
    case $1 in
        --dry-run) DRY=1 ;;
        --check) CHECK_ONLY=1 ;;
        --branch) shift; BRANCH=${1:-$BRANCH} ;;
        -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
        *) echo "publish: unknown argument $1" >&2; exit 2 ;;
    esac
    shift
done

cd "$(dirname "$0")/../.." || exit 1

say() { printf '   %s\n' "$*"; }
ok()  { printf '   ok   %s\n' "$*"; }
die() { printf '   FAIL %s\n' "$*" >&2; exit 1; }
LOG=${TMPDIR:-/tmp}/phy6-lint.log

if [ "$CHECK_ONLY" = 0 ]; then
    [ -z "$(git status --porcelain)" ] || die "working tree is dirty; commit or stash first"

    # The two things the publication audit removed from history. If either is present, this
    # repo is not fit to publish, and pushing is how a leaked key gets a second life.
    pw=$(printf 'TA_PASS%s' 'WORD=')
    for needle in "WIREGUARD_PRIVATE_KEY=" "$pw"; do
        n=$(git log --all --oneline -S"$needle" 2>/dev/null | grep -vc '^$' || true)
        [ "${n:-0}" = 0 ] || die "history still contains $needle ($n commits) -- refusing to publish"
    done
    ok "clean tree, no credential patterns in history"

    if [ "${LINT:-1}" = 1 ]; then
        command -v pre-commit >/dev/null 2>&1 || \
            die "pre-commit is not installed (pipx install pre-commit): github runs it on every push, so run it here first"
        say "lint gate (the hooks .github/workflows/pre_commit.yml runs)"
        if ! pre-commit run --all-files > "$LOG" 2>&1; then
            tail -40 "$LOG" | sed 's/^/        /'
            die "pre-commit failed (full log: $LOG) -- fix, commit, push again"
        fi
        [ -z "$(git status --porcelain)" ] || die "pre-commit rewrote files (see $LOG); review, commit, push again"
        ok "pre-commit clean"
    fi
fi

present=""
for m in $MIRRORS; do
    if git remote get-url "$m" >/dev/null 2>&1; then
        present="$present $m"
    else
        say "skip $m (no such remote)"
    fi
done
[ -n "$present" ] || die "no mirrors configured (git remote add <name> <url>)"

if [ "$CHECK_ONLY" = 0 ] && [ "$DRY" = 0 ]; then
    for m in $present; do
        say "pushing to $m"
        git push "$m" --all --follow-tags 2>&1 | sed 's/^/        /' || die "push to $m failed"
    done
elif [ "$DRY" = 1 ]; then
    for m in $present; do
        say "$m would receive branches: $(git for-each-ref --format='%(refname:short)' refs/heads | tr '\n' ' ')"
        say "$m would receive tags: $(git tag | wc -l | tr -d ' ')"
    done
    exit 0
fi

# --- the mirrors must agree ----------------------------------------------------------------
say "comparing mirrors"
status=0
refs=$(git for-each-ref --format='%(refname)' refs/heads refs/tags)
for ref in $refs; do
    want=$(git rev-parse "$ref")
    line=""
    for m in $present; do
        got=$(git ls-remote "$m" "$ref" 2>/dev/null | awk '{print $1}')
        [ "$got" = "$want" ] || { line="$line ${m}=${got:-missing}"; status=1; }
    done
    [ -n "$line" ] && printf '   differs %s (want %s):%s\n' "$ref" "$(git rev-parse --short "$ref")" "$line"
done

if [ "$status" = 0 ]; then
    ok "every mirror agrees on $(echo "$refs" | grep -c . ) refs"
    ok "HEAD $BRANCH $(git rev-parse --short HEAD)"
else
    die "mirrors disagree -- one of them did not receive the last push"
fi
