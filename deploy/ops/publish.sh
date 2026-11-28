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
if [ -f deploy/ops/ops.env ]; then
    # A CRLF site file yields values with a trailing carriage return -- GIT_ASKPASS then names
    # a path that does not exist and every read of the private mirror fails as if the refs
    # were gone. Strip it once, here, rather than debugging credentials that are fine.
    eval "$(tr -d '\r' < deploy/ops/ops.env | grep -E '^[A-Za-z_][A-Za-z0-9_]*=' | sed 's/^/export /')"
fi
GIT_TERMINAL_PROMPT=0
export GIT_TERMINAL_PROMPT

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
        # --tags, not --follow-tags: a tag that points outside the pushed branches is
        # still part of what a visitor expects to find, and --follow-tags would skip it.
        say "pushing to $m"
        git push "$m" --all --tags 2>&1 | sed 's/^/        /' || die "push to $m failed"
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
for m in $present; do
    # Without this, an unreadable mirror (private repo, no GIT_ASKPASS) looks exactly like a
    # mirror that is missing every ref, and the message blames the push instead of the auth.
    git ls-remote "$m" >/dev/null 2>&1 || \
        die "cannot read $m -- that mirror rejected the read (set GIT_ASKPASS in deploy/ops/ops.env, or gh auth login), so a comparison against it would be meaningless"
done
refs=$(git for-each-ref --format='%(refname)' refs/heads refs/tags)
for ref in $refs; do
    want=$(git rev-parse "$ref")
    line=""
    for m in $present; do
        # an annotated tag resolves to two lines (the tag object and its peeled commit), so
        # take the first: comparing both against rev-parse reports a present tag as missing.
        got=$(git ls-remote "$m" "$ref" 2>/dev/null | head -1 | awk '{print $1}')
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
