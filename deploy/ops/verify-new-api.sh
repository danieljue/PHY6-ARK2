#!/usr/bin/env bash
# verify-new-api.sh - exercise the fork's endpoints against the live archive and revoke
# ONLY the token this run used.
#
# TOKEN FLOW
# ----------
#   1. TA_API_TOKEN_FILE set  -> read the token from that file (mode 600, one line)
#   2. TA_API_TOKEN set       -> use it
#   3. neither                -> mint a token for the superuser, remember its key, and
#                                delete that one key at the end
#
# The old version minted by deleting every token the user held (so any guard using one
# was broken by the test), and finished with `Token.objects.all().delete()` - every API
# token in the archive, for every user. Revocation is by key now: the token this run
# created, and nothing else. A token supplied by the caller is never revoked - it is not
# this script's to delete.
set -uo pipefail

CT=${CT:-ta-v060}
BASE=${BASE:-http://localhost:8000}
MINTED=0
TMPD=""
cleanup() { [ -n "$TMPD" ] && rm -rf "$TMPD"; }
trap cleanup EXIT

say() { printf '%s\n' "$*"; }

docker inspect "$CT" >/dev/null 2>&1 || { say "  $CT is not running"; exit 1; }

# --- resolve the token ------------------------------------------------------
if [ -n "${TA_API_TOKEN_FILE:-}" ]; then
    [ -r "$TA_API_TOKEN_FILE" ] || { say "  TA_API_TOKEN_FILE is not readable: $TA_API_TOKEN_FILE"; exit 1; }
    TOKEN=$(tr -d ' \t\r\n' <"$TA_API_TOKEN_FILE")
    ORIGIN="file $TA_API_TOKEN_FILE"
elif [ -n "${TA_API_TOKEN:-}" ]; then
    TOKEN=$TA_API_TOKEN
    ORIGIN="environment"
else
    # Mint through the container's own shell. The key is printed once, parsed here, and
    # later handed back as a key to delete - the token itself is never echoed.
    OUT=$(sudo docker exec "$CT" python manage.py shell -c "
from rest_framework.authtoken.models import Token
from django.contrib.auth import get_user_model
User = get_user_model()
user = User.objects.filter(is_superuser=True).first() or User.objects.first()
tok = Token.objects.filter(user=user).first()
if tok is None:
    tok = Token.objects.create(user=user)
    print('MINTED=1')
else:
    print('MINTED=0')
print('KEY=' + tok.key)
" 2>/dev/null)
    TOKEN=$(printf '%s\n' "$OUT" | sed -n 's/^KEY=//p' | tail -1)
    [ "$(printf '%s\n' "$OUT" | sed -n 's/^MINTED=//p' | tail -1)" = 1 ] && MINTED=1
    ORIGIN="minted for this run"
fi

if [ -z "${TOKEN:-}" ]; then
    say "  could not obtain an API token (set TA_API_TOKEN or TA_API_TOKEN_FILE)"
    exit 1
fi
say "  token from: $ORIGIN (${#TOKEN} chars)"

TMPD=$(mktemp -d "${TMPDIR:-/tmp}/phy6-api.XXXXXX") || exit 1
AUTH="Authorization: Token ${TOKEN}"

api()  { curl -s -m 20 -H "$AUTH" "$BASE$1"; }
code() { curl -s -m 20 -o /dev/null -w '%{http_code}' -H "$AUTH" "$BASE$1"; }
post() { curl -s -m 30 -o "$2" -w '%{http_code}' -X POST -H "$AUTH" \
              -H 'Content-Type: application/json' -d "$3" "$BASE$1"; }

echo "  --- coverage (archive) ---"
api "/api/coverage/" | head -c 260; echo
echo
echo "  --- queue stats ---"
api "/api/queue/stats/" | head -c 420; echo
echo
echo "  --- search filters ---"
api "/api/search/?query=engine&captions=none" | python3 -c "import json,sys; d=json.load(sys.stdin); v=d.get('results',{}).get('video_results') or []; print('   captions=none:', len(v), 'videos | first:', v[0]['youtube_id'] if v else 'none')"
api "/api/search/?query=engine&captions=asr"  | python3 -c "import json,sys; d=json.load(sys.stdin); v=d.get('results',{}).get('video_results') or []; print('   captions=asr :', len(v), 'videos | first:', v[0]['youtube_id'] if v else 'none')"
echo
echo "  --- transcript routes ---"
echo "   no format  -> $(code '/api/transcript/?video=CMXKhfTUTIw')"
echo "   format=vtt -> $(code '/api/transcript/?video=CMXKhfTUTIw&format=vtt')"
echo "   said       -> $(code '/api/said/?q=valve%20lash')"
api "/api/transcript/?video=CMXKhfTUTIw&format=vtt" | head -c 180; echo
echo
echo "  --- transcribe: captioned video (expect 409) ---"
printf '   status %s\n' "$(post '/api/transcribe/' "$TMPD/a.json" '{"video_id":"CMXKhfTUTIw"}')"
head -c 150 "$TMPD/a.json"; echo

echo
echo "  --- transcribe: captionless video (expect 200) ---"
VIDEO=$(api "/api/search/?query=engine&captions=none" | python3 -c "import json,sys; d=json.load(sys.stdin); r=d.get('results',{}).get('video_results') or []; print(r[0]['youtube_id'] if r else '')")
echo "   picked: ${VIDEO:-none}"
if [ -n "$VIDEO" ]; then
    printf '   status %s\n' "$(post '/api/transcribe/' "$TMPD/b.json" "{\"video_id\":\"$VIDEO\"}")"
    head -c 200 "$TMPD/b.json"; echo
    echo "   queue: $(api '/api/transcribe/?limit=3' | head -c 200)"
fi

# --- revoke exactly what this run created -----------------------------------
if [ "$MINTED" = 0 ]; then
    say "  token was supplied by the caller - left in place (this script does not revoke it)"
    exit 0
fi

# Delete by key. The key goes in on STDIN, not through -e: `docker exec -e NAME=value` puts the
# value in the docker client's argv, where ps and /proc/<pid>/cmdline show it -- which is
# precisely what the old comment claimed it avoided. The filter is on that key alone, never a
# sweep of Token.objects.
# Status comes from docker exec, not from `tail`: piping straight into tail made the pipeline's
# exit status tail's, so this branch could not run and a live token went unreported.
REVOKED=$(printf '%s\n' "$TOKEN" | sudo docker exec -i "$CT" python manage.py shell -c "
import sys
from rest_framework.authtoken.models import Token
key = sys.stdin.readline().strip()
n, _ = Token.objects.filter(key=key).delete()
print('revoked' if n else 'already gone')
" 2>&1)
RC=$?
if [ "$RC" != 0 ] || ! printf '%s' "$REVOKED" | grep -qE 'revoked|already gone'; then
    say "  WARNING: could not revoke the token minted by this run - remove it by hand:"
    say "           the token starts ${TOKEN:0:8}... ; delete that key in the container:"
    say "           docker exec -it $CT python manage.py shell -c \"from rest_framework.authtoken.models import Token; Token.objects.filter(key__startswith='${TOKEN:0:8}').delete()\""
    exit 1
fi
say "  token revoked"
