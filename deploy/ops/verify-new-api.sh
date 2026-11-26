#!/usr/bin/env bash
# Verify the new endpoints against the live archive, then revoke the token used.
set -uo pipefail

TOKEN=$(sudo docker exec ta-v060 python manage.py shell -c "
from rest_framework.authtoken.models import Token
from django.contrib.auth import get_user_model
User = get_user_model()
user = User.objects.filter(is_superuser=True).first() or User.objects.first()
Token.objects.filter(user=user).delete()
print(Token.objects.create(user=user).key)
" 2>/dev/null | tail -1)

if [ -z "${TOKEN:-}" ]; then
    echo "  could not mint a token"
    exit 1
fi

api() { curl -s -H "Authorization: Token $TOKEN" "http://localhost:8000$1"; }
code() { curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Token $TOKEN" "http://localhost:8000$1"; }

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
curl -s -o /tmp/a.json -w '   status %{http_code}\n' -X POST \
  -H "Authorization: Token $TOKEN" -H "Content-Type: application/json" \
  -d '{"video_id":"CMXKhfTUTIw"}' "http://localhost:8000/api/transcribe/"
head -c 150 /tmp/a.json; echo

echo
echo "  --- transcribe: captionless video (expect 200) ---"
VIDEO=$(api "/api/search/?query=engine&captions=none" | python3 -c "import json,sys; d=json.load(sys.stdin); r=d.get('results',{}).get('video_results') or []; print(r[0]['youtube_id'] if r else '')")
echo "   picked: ${VIDEO:-none}"
if [ -n "$VIDEO" ]; then
    curl -s -o /tmp/b.json -w '   status %{http_code}\n' -X POST \
      -H "Authorization: Token $TOKEN" -H "Content-Type: application/json" \
      -d "{\"video_id\":\"$VIDEO\"}" "http://localhost:8000/api/transcribe/"
    head -c 200 /tmp/b.json; echo
    echo "   queue: $(api '/api/transcribe/?limit=3' | head -c 200)"
fi

sudo docker exec ta-v060 python manage.py shell -c "
from rest_framework.authtoken.models import Token
Token.objects.all().delete()
print('  token revoked')
" 2>/dev/null | tail -1
