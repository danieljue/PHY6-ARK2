#!/bin/sh
# publish.sh -- push this repository to every mirror and prove the mirrors agree.
#
#   deploy/ops/publish.sh              # lint, push the branch of record + tags, verify mirrors
#                                      (BRANCH=<name> to publish a different one)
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

    # The audit removed two specific values. Match their shape, not their name: a template
    # that says WIREGUARD_PRIVATE_KEY= with nothing after it is legitimate (deploy/vpn.env.example
    # does exactly that), while a 44-character base64 value beside the name is the thing the
    # audit was about. The same for a password: upstream's placeholder is ten characters,
    # so a sixteen-character literal is somebody's actual password.
    wg_shape='WIREGUARD_(PRIVATE_)?KEY[[:space:]]*=[[:space:]]*[A-Za-z0-9+/]{40,}'
    pw_shape='TA_PASSWORD[[:space:]]*=[[:space:]]*[A-Za-z0-9_!@#%^&*.-]{16,}'
    for pat in "$wg_shape" "$pw_shape"; do
        n=$(git log "$BRANCH" --oneline -G"$pat" 2>/dev/null | grep -vc '^$' || true)
        [ "${n:-0}" = 0 ] || die "history still contains a credential ($n commits match $pat) -- refusing to publish"
    done
    ok "clean tree, no credential patterns in history"

    # Estate identifiers -- firewall and platform names, internal DNS, pool and vault paths,
    # index names, alias names -- must not be published either. The list lives in an untracked
    # file on purpose: writing the names into this script would publish the very thing the
    # check exists to prevent, and this script is itself published. One extended regex per
    # line; blanks and # comments ignored. No file = skipped, so a fresh clone still works.
    estate=deploy/ops/.estate-patterns
    if [ -f "$estate" ]; then
        estate_hits=0
        # Diffs are judged by what the unpublished range ADDS, not by every line its diffs
        # touch. A removal is negative exposure, and judging removals too would mean the
        # scrub commit that deletes a host name fails the very check it satisfies -- with
        # the string immutable on the mirrors either way (Git keeps force-pushed-away
        # objects by SHA), that is a check no fix can ever pass. Older hits are counted and
        # said out loud below, never hidden.
        hist_range="$BRANCH"
        if git rev-parse --abbrev-ref '@{u}' >/dev/null 2>&1; then
            hist_range='@{u}..HEAD'
        fi
        while IFS= read -r pat || [ -n "$pat" ]; do
            case $pat in ''|'#'*) continue ;; esac
            in_tree=$(git grep -I -l -E "$pat" -- . 2>/dev/null | wc -l)
            in_hist=$(
                git log -p "$hist_range" 2>/dev/null \
                    | grep -E '^\+' | grep -vE '^\+\+\+' | grep -icE "$pat" || true
            )
            ever=$(git log "$BRANCH" --oneline -G"$pat" 2>/dev/null | grep -vc '^$' || true)
            if [ "${in_tree:-0}" != 0 ] || [ "${in_hist:-0}" != 0 ]; then
                say "   ESTATE ${in_tree:-0} file(s) now, ${in_hist:-0} added line(s) not yet published"
                estate_hits=$((estate_hits + 1))
            elif [ "${ever:-0}" != 0 ]; then
                say "   ESTATE ${ever} older commit(s) carried it -- already published, recorded not fatal"
            fi
        done < "$estate"
        # The loops above check the TREE and the DIFFS. Neither sees a commit MESSAGE, so
        # prose alone could publish an estate name -- and did, before this check existed.
        # Only commits not yet on the upstream are judged: text already pushed stays as it
        # is, because rewriting a public repo to fix a sentence is worse than the sentence.
        # A hit here is cheap to fix while the commit is still local: amend the message.
        new_range='@{u}..HEAD'
        if git rev-parse --abbrev-ref '@{u}' >/dev/null 2>&1; then
            new_msgs=$(git log --format='%h %B' "$new_range" 2>/dev/null || true)
            if [ -n "$new_msgs" ]; then
                while IFS= read -r pat || [ -n "$pat" ]; do
                    case $pat in ''|'#'*) continue ;; esac
                    msg_hits=$(printf '%s\n' "$new_msgs" | grep -icE "$pat" || true)
                    if [ "${msg_hits:-0}" != 0 ]; then
                        say "   ESTATE ${msg_hits} line(s) in unpublished commit messages"
                        estate_hits=$((estate_hits + 1))
                    fi
                done < "$estate"
            fi
        fi
        [ "$estate_hits" = 0 ] || \
            die "$estate_hits estate pattern(s) matched -- scrub before publishing (list: $estate)"
        ok "no estate identifiers in the tree or in commits not yet published"
    else
        say "no $estate -- estate-identifier check skipped"
    fi

    if [ "${LINT:-1}" = 1 ]; then
        say "lint gate (the hooks .github/workflows/pre_commit.yml runs)"
        lint_failed=0
        head_at_lint=$(git rev-parse HEAD)
        if command -v wsl.exe >/dev/null 2>&1; then
            # pre-commit's npm-based hooks cannot install on this windows host: nodeenv's
            # internal clone trips over msys path translation and dies with "not a git
            # repository". Running the gate in wsl gives the same linux, the same hooks and
            # the same versions the workflow uses -- which is the point of a gate.
            wsl.exe -d "${LINT_DISTRO:-Ubuntu}" -- bash -s > "$LOG" 2>&1 <<'WSL_LINT' || lint_failed=1
export PATH="$HOME/.local/bin:$PATH"
pre-commit run --all-files
WSL_LINT
        else
            command -v pre-commit >/dev/null 2>&1 || \
                die "pre-commit is not installed (pipx install pre-commit): github runs it on every push, so run it here first"
            pre-commit run --all-files > "$LOG" 2>&1 || lint_failed=1
        fi
        # "files were modified by this hook" is a diff, not a verdict. With pass_filenames:
        # false the hook cannot say whose write it saw, so a commit made *while* the gate runs
        # (or an editor save) is reported against eslint/prettier -- and the next person spends
        # a day chasing a formatter that is fine. Name the real cause when that is what happened.
        if [ "$(git rev-parse HEAD)" != "$head_at_lint" ] || [ -n "$(git status --porcelain)" ]; then
            die "HEAD or the worktree changed while lint was running -- that is what 'files were modified' meant, not the hook: re-run with the tree untouched"
        fi
        if [ "$lint_failed" = 1 ]; then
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
        # $BRANCH, not --all. A repository can legitimately hold a local branch that must never
        # be published -- an archive of a pre-sanitisation history, for instance -- and --all
        # would push it to every mirror, public ones included, while the mirror comparison below
        # still passed. Publishing names the branch of record explicitly.
        # Two pushes, not one: git refuses to combine --all and --tags ("options '--tags'
        # and '--all/--branches' cannot be used together"), and --follow-tags skips a tag that
        # points outside the pushed branches. Each is status-checked through a captured
        # variable -- piping git into sed makes the pipeline's status sed's, which is how a
        # rejected push was reported as a successful one and only the mirror comparison
        # noticed.
        for refspec in "$BRANCH" --tags; do
            say "pushing $refspec to $m"
            if ! out=$(git push "$m" "$refspec" 2>&1); then
                printf '%s\n' "$out" | sed 's/^/        /' >&2
                die "push of $refspec to $m failed"
            fi
            printf '%s\n' "$out" | grep -v '^Everything up-to-date$' | sed 's/^/        /'
        done
    done
elif [ "$DRY" = 1 ]; then
    for m in $present; do
        say "$m would receive branch: $BRANCH"
        say "$m would receive tags: $(git tag | wc -l | tr -d ' ')"
    done
    exit 0
fi

# --- the mirrors must agree ----------------------------------------------------------------
say "comparing mirrors"
status=0
tmp=$(mktemp -d "${TMPDIR:-/tmp}/publish.XXXXXX") || die "no temp dir for the mirror listings"
trap 'rm -rf "$tmp"' EXIT
for m in $present; do
    # One listing per mirror, not one per ref. The per-ref form cost 126 refs x 2 mirrors of
    # round trips, which is why this step used to take minutes and could be interrupted
    # before it ever printed a verdict -- a gate that cannot finish reads as a gate that
    # passed. An unreadable mirror (private repo, no GIT_ASKPASS) still fails here, loudly,
    # so "rejected the read" is never mistaken for "missing every ref".
    git ls-remote "$m" > "$tmp/$m.ls" 2>/dev/null || \
        die "cannot read $m -- that mirror rejected the read (set GIT_ASKPASS in deploy/ops/ops.env, or gh auth login), so a comparison against it would be meaningless"
done
refs=$(git for-each-ref --format='%(refname)' "refs/heads/$BRANCH" refs/tags)
for ref in $refs; do
    want=$(git rev-parse "$ref")
    line=""
    for m in $present; do
        # an annotated tag resolves to two lines (the tag object and its peeled commit), so
        # take the first match: comparing each of both against rev-parse reports a present
        # tag as missing.
        got=$(awk -v r="$ref" '$2 == r { print $1; exit }' "$tmp/$m.ls")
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
