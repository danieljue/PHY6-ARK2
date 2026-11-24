#!/bin/bash
# test-resolve-image-sha.sh — proves the rollback anchor can always be named.
#
# Extracts resolve_image_sha() verbatim from redeploy.sh (between its markers) and runs
# it against real images on this host, so what is tested is the shipped bytes, not a
# copy that can drift.
#
# The bug this guards: naming the anchor from `org.phy6.commit` alone produced
# phy6-archive:keep-unknown-20261120T172435Z for an image built without --label.
# Run on the NAS:  sudo bash test-resolve-image-sha.sh ./redeploy.sh
set -u

SCRIPT="${1:-./redeploy.sh}"
pass=0; fail=0
ok()  { printf '  PASS  %s%s\n' "$1" "${2:+  ($2)}"; pass=$((pass+1)); }
bad() { printf '  FAIL  %s%s\n' "$1" "${2:+  ($2)}"; fail=$((fail+1)); }

FN=$(sed -n '/^# >>> resolve_image_sha$/,/^# <<< resolve_image_sha$/p' "$SCRIPT")
if [ -z "$FN" ]; then
    printf '  FAIL  could not extract resolve_image_sha from %s\n' "$SCRIPT"
    exit 1
fi
eval "$FN"
ok "extracted the function from the shipped script" "$(printf '%s' "$FN" | wc -l | tr -d ' ') lines"

LABELLED=$(docker images --format '{{.Repository}}:{{.Tag}} {{.ID}}' | awk '$1 ~ /^phy6-archive:0.6.0/ {print $1; exit}')
if [ -n "${LABELLED:-}" ]; then
    GOT=$(resolve_image_sha "$LABELLED")
    WANT=$(docker inspect -f '{{index .Config.Labels "org.phy6.commit"}}' "$LABELLED")
    [ "$GOT" = "$WANT" ] && ok "a labelled image resolves to its commit" "$GOT" \
        || bad "labelled image" "got '$GOT' want '$WANT'"
else
    bad "no phy6-archive:0.6.0-* image to test the labelled path"
fi

UNLABELLED=$(docker images --format '{{.Repository}}:{{.Tag}}' | grep 'keep-unknown-' | head -1)
if [ -n "${UNLABELLED:-}" ]; then
    GOT=$(resolve_image_sha "$UNLABELLED")
    WANT=$(docker inspect -f '{{.Id}}' "$UNLABELLED" | sed 's/^sha256://' | cut -c1-12)
    [ "$GOT" = "$WANT" ] && ok "an unlabelled image resolves to its short image id" "$GOT" \
        || bad "unlabelled image" "got '$GOT' want '$WANT'"
    case $GOT in
        *unknown*) bad "placeholder leaked into the name" "$GOT" ;;
        *) ok "the word 'unknown' can no longer appear" ;;
    esac
    TAG="phy6-archive:keep-$GOT-20260101T000000Z"
    printf '%s' "$TAG" | grep -Eq '^phy6-archive:keep-[0-9a-f]{12}-[0-9]{8}T[0-9]{6}Z$' \
        && ok "the anchor tag it would produce is well formed" "$TAG" \
        || bad "malformed anchor tag" "$TAG"
else
    bad "no keep-unknown-* image on this host to test the fallback"
fi

OUT=$(resolve_image_sha "phy6-archive:does-not-exist-$$" 2>/dev/null)
[ -z "$OUT" ] && ok "an absent image yields nothing rather than a fake name" "exit ok" \
    || bad "absent image invented a name" "$OUT"

GOT=$(resolve_image_sha "$(docker images --format '{{.Repository}}:{{.Tag}}' | grep -m1 'keep-[0-9a-f]')")
printf '%s' "$GOT" | grep -Eq '^[0-9a-f]{7,12}$' \
    && ok "a normally-labelled anchor still resolves to its commit" "$GOT" \
    || bad "labelled anchor" "$GOT"

echo
echo "  $pass passed, $fail failed"
[ "$fail" -eq 0 ]
