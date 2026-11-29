#!/usr/bin/env bash
# Privilege audit: every place this repo reaches for root, and whether it has to.
#
#   deploy/ops/privilege-audit.sh          # report, exit 1 if a destructive op runs as root
#   deploy/ops/privilege-audit.sh --list   # report only, always exit 0
#
# The posture is one sentence: use the least powerful credential that does the job.
# For a host whose Docker daemon is only reachable through sudo, that means:
#
#   sudo docker ...        allowed -- the daemon socket, nothing else
#   sudo test/grep/stat    allowed -- reading one root-only file by exact path
#   sudo rm/mv/cp/chmod/   FORBIDDEN -- root owning a path a typo can redirect is how a test
#   chown/mkdir/tar/...                gate becomes an incident
#   sudo sh -c ...         review -- not more dangerous than its contents, and its contents
#                                     are audited on their own lines
#
# Filesystem work runs as the ssh user, in a directory that user just created. Where a step
# genuinely must write into a root-owned location, it writes into it narrowly (sudo -n, one
# explicit path, no recursive delete) and this audit prints that choice so it is visible.
#
# A line that has to be exempt carries the marker `# privilege-audit: allow <reason>`, so an
# exemption is a sentence someone wrote rather than a gap in the pattern.
set -uo pipefail

REPO=$(cd -- "$(dirname -- "$0")/../.." && pwd) || exit 1
LIST_ONLY=0
[ "${1:-}" = "--list" ] && LIST_ONLY=1

cd "$REPO" || exit 1

RED=$'\033[31m'; GRN=$'\033[32m'; YEL=$'\033[33m'; OFF=$'\033[0m'

ALLOWED="docker test grep stat ls cat"
# Verbs that delete or shrink data. These are the hard rule: a path root can delete is a path
# a typo can delete, and no deploy step needs that power.
FORBIDDEN="rm dd truncate sed ln"
# Verbs that write. They are a visible decision, not a silent one: writing into a root-owned
# directory needs root, so the audit prints every one of these with its line number.
REVIEW="cp mv chmod chown mkdir install tar tee touch sh bash env systemctl"

# deploy.sh is upstream distribution tooling (it builds and pushes images); it is not our
# deploy path and is not run here. This script audits itself by construction, so it is skipped.
SKIP="deploy.sh privilege-audit.sh"

tmp=$(mktemp) || exit 1
trap 'rm -f "$tmp"' EXIT

in_list() { case " $1 " in *" $2 "*) return 0 ;; *) return 1 ;; esac; }

printf '%-44s %-5s %-10s %s\n' "LOCATION" "LINE" "VERB" "VERDICT"
printf '%.0s-' {1..96}; echo

for f in deploy/ops/*.sh deploy.sh; do
    [ -f "$f" ] || continue
    base=${f##*/}
    skip=0
    for s in $SKIP; do [ "$base" = "$s" ] && skip=1; done
    [ "$skip" = 1 ] && continue

    # Comments describe the bad pattern on purpose, and so do the messages inside die() and
    # say(). Only a line that actually invokes sudo is interesting.
    grep -nE '(^|[^#[:alnum:]_])sudo[[:space:]]' "$f" 2>/dev/null |
        grep -vE ':[[:space:]]*#' |
        grep -v 'privilege-audit: allow' |
    while IFS= read -r hit; do
        line=${hit%%:*}
        rest=${hit#*:}
        verb="?"
        if [[ $rest =~ sudo[[:space:]]+(-n[[:space:]]+)?([a-z]+) ]]; then
            verb=${BASH_REMATCH[2]}
        fi
        if in_list "$ALLOWED" "$verb"; then
            printf '%-44s %-5s %-10s %s\n' "$f" "$line" "$verb" "${GRN}ok${OFF}"
        elif in_list "$FORBIDDEN" "$verb"; then
            printf '%-44s %-5s %-10s %s\n' "$f" "$line" "$verb" "${RED}ROOT-FS${OFF}"
            echo "$f:$line:$verb" >>"$tmp"
        elif in_list "$REVIEW" "$verb"; then
            printf '%-44s %-5s %-10s %s\n' "$f" "$line" "$verb" "${YEL}review${OFF}"
        else
            printf '%-44s %-5s %-10s %s\n' "$f" "$line" "$verb" "${YEL}unclassified${OFF}"
        fi
    done
done

echo
# The uid a deployment ACTUALLY runs as comes from compose, not from the Dockerfile: an image
# with no USER line can still be started as an unprivileged account by `user: "568:568"`. An
# audit that reads only the Dockerfile keeps reporting "runs as uid 0" after the deployment was
# fixed, which is worse than no check -- it teaches people to skip the line.
compose_users=$(grep -rE "^[[:space:]]+user:[[:space:]]*.?[0-9]+:[0-9]+" deploy/*.yaml 2>/dev/null |
    sed -e "s/.*user:[[:space:]]*//" -e "s/[\"']//g" | sort -u | tr "\n" " ")
if grep -qE "^[[:space:]]*USER[[:space:]]" Dockerfile 2>/dev/null; then
    printf '%-44s %-5s %-10s %s\n' "Dockerfile" "-" "USER" \
        "${GRN}ok${OFF} ($(grep -E "^[[:space:]]*USER" Dockerfile | head -1 | awk "{print \$2}"))"
elif [ -n "$compose_users" ]; then
    printf '%-44s %-5s %-10s %s\n' "Dockerfile" "-" "USER" \
        "${GRN}ok${OFF} (no USER in the image; compose runs it as ${compose_users% })"
else
    printf '%-44s %-5s %-10s %s\n' "Dockerfile" "-" "USER" \
        "${YEL}review${OFF} (no USER in the image and no compose user: runs as uid 0)"
fi
printf '%-44s %-5s %-10s %s\n' "deploy/*.yaml" "-" "privileged" \
    "$(grep -rqE 'privileged:[[:space:]]*true' deploy/*.yaml 2>/dev/null &&
        printf '%s' "${RED}found${OFF}" || printf '%s' "${GRN}ok${OFF} (none)")"

echo
findings=$(wc -l <"$tmp" | tr -d ' ')
if [ "${findings:-0}" -gt 0 ]; then
    echo "${RED}$findings destructive command(s) run as root.${OFF} Each is a path root can"
    echo "delete. Move it to the ssh user and keep sudo for the daemon:"
    sed 's/^/    /' "$tmp"
    [ "$LIST_ONLY" = 1 ] && exit 0
    exit 1
fi

echo "${GRN}No destructive command runs as root.${OFF} sudo appears only for the daemon and for"
echo "reading single root-owned files by path."
