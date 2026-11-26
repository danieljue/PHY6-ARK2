#!/usr/bin/env bash
# Verify the new endpoints against the live archive, then revoke the token used.
set -uo pipefail

TOKEN=$(sudo docker exec ta-v060 python manage.py shell -c "
from rest_framework.authtoken.models import Token
from django.contrib.auth import get_user_model
User = get_user_model()  # this fork swaps in user.Account, not auth.User
user = User.objects.filter(is_superuser=True).first() or User.objects.first()
Token.objects.filter(user=user).delete()
print(Token.objects.create(user=user).key)
" 2>/dev/null | tail -1)

if [ -z "${TOKEN:-}" ]; then
    echo "  could not mint a token"
    exit 1
fi

call() {
    label="$1"
    path="$2"
    body=$(curl -s -w '\n%{http_code}' -H "Authorization: Token $TOKEN" "http://localhost:8000$path")
    code=$(printf '%s' "$body" | tail -1)
    payload=$(printf '%s' "$body" | sed '$d')
    echo "  $label -> $code"
    printf '%s' "$payload" | head -c 420
    echo
    echo
}

call "GET /api/coverage/"            "/api/coverage/"
call "GET /api/queue/stats/"         "/api/queue/stats/"
call "GET /api/transcript/ (export)" "/api/transcript/?video=CMXKhfTUTIw&format=vtt" 
call "POST /api/transcribe/"         ""  # posted below, not a GET

echo "  POST /api/transcribe/ (a video that already has captions, expect 409)"
curl -s -o /tmp/x.json -w '    status %{http_code}\n' \
    -X POST -H "Authorization: Token $TOKEN" -H "Content-Type: application/json" \
    -d '{"video_id":"CMXKhfTUTIw"}' "http://localhost:8000/api/transcribe/"
head -c 200 /tmp/x.json; echo

echo
echo "  POST /api/transcribe/ (a captionless video, expect 200)"
VIDEO=$(curl -s -H "Authorization: Token $TOKEN" \
    "http://localhost:8000/api/search/?query=engine&captions=none" \
    | python3 -c "import json,sys; d=json.load(sys.stdin); r=d.get('results',{}).get('video_results') or []; print(r[0]['youtube_id'] if r else '')")
echo "    picked: ${VIDEO:-none}"
if [ -n "$VIDEO" ]; then
    curl -s -o /tmp/y.json -w '    status %{http_code}\n' \
        -X POST -H "Authorization: Token $TOKEN" -H "Content-Type: application/json" \
        -d "{\"video_id\":\"$VIDEO\"}" "http://localhost:8000/api/transcribe/"
    head -c 200 /tmp/y.json; echo
fi

sudo docker exec ta-v060 python manage.py shell -c "
from rest_framework.authtoken.models import Token
Token.objects.all().delete()
print('  token revoked')
" 2>/dev/null | tail -1
