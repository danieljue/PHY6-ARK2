#!/usr/bin/env bash
# embed-coverage.sh — read-only answer to the phy6_embed coverage question.
#
# phy6_embed holds ~487k documents against ~238k in ta_video (about 2x), and
# nobody has checked why. This script counts both indices, the distinct
# youtube_id cardinality overall and per kind, and prints the ratio. It issues
# queries only: no writes, no deletes, no settings changes.
#
# Everything that identifies the estate comes from the environment, never from
# this file. Run it through deploy/ops/ops.env (sourced if present, values in
# the environment win):
#
#   PHY6_SSH_HOST    ssh target that runs the stack, or "localhost" when
#                    running on the host itself (required)
#   CT_ES            Elasticsearch container name, e.g. ta-v060-es (required)
#   ES_URL           Elasticsearch base URL as seen from inside that container
#                    (default: http://localhost:9200)
#   ES_USER          username (default: elastic)
#   ES_PASSWORD      password (required)
#
# Typical use:
#   bash deploy/ops/embed-coverage.sh
#   PHY6_SSH_HOST=localhost CT_ES=ta-v060-es \
#     ES_PASSWORD="$(grep '^ELASTIC_PASSWORD=' .env | cut -d= -f2-)" \
#     bash deploy/ops/embed-coverage.sh

set -euo pipefail

_ops_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
[ -r "$_ops_dir/ops.env" ] && . "$_ops_dir/ops.env"

: "${PHY6_SSH_HOST:?set PHY6_SSH_HOST (ssh target, or localhost when on the host)}"
: "${CT_ES:?set CT_ES (the Elasticsearch container name)}"
: "${ES_PASSWORD:?set ES_PASSWORD (the password for the elastic user)}"
ES_URL=${ES_URL:-http://localhost:9200}
ES_USER=${ES_USER:-elastic}
EMBED_INDEX=${EMBED_INDEX:-phy6_embed}
VIDEO_INDEX=${VIDEO_INDEX:-ta_video}

# Queries only. _count and _search cannot write; no method is ever passed.

_run() {
    if [ "$PHY6_SSH_HOST" = "localhost" ]; then
        "$@"
    else
        ssh -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 \
            "$PHY6_SSH_HOST" "$(printf '%q ' "$@")"
    fi
}

_count() {
    # GET <index>/_count -> {"count":N,...}
    _run docker exec "$CT_ES" curl -sS \
        -u "$ES_USER:$ES_PASSWORD" "$ES_URL/$1/_count" \
        | sed -n 's/.*"count":\([0-9]*\).*/\1/p'
}

embed_count=$(_count "$EMBED_INDEX")
video_count=$(_count "$VIDEO_INDEX")
if [ -z "$embed_count" ] || [ -z "$video_count" ]; then
    echo "ERROR: could not count $EMBED_INDEX / $VIDEO_INDEX" >&2
    exit 1
fi

# One aggregations query, read-only: distinct youtube_id overall, per kind, and
# the kind buckets. track_total_hits keeps the header count honest.
_aggs_body=$(cat <<'JSON'
{"size":0,"track_total_hits":true,"aggs":{"kinds":{"terms":{"field":"kind","size":10},"aggs":{"ids":{"cardinality":{"field":"youtube_id"}}}},"all_ids":{"cardinality":{"field":"youtube_id"}}}}
JSON
)
_agg=$(_run docker exec "$CT_ES" curl -sS \
    -u "$ES_USER:$ES_PASSWORD" \
    -H 'Content-Type: application/json' \
    "$ES_URL/$EMBED_INDEX/_search" \
    -d "$_aggs_body")

echo "embed-coverage: $EMBED_INDEX vs $VIDEO_INDEX (queries only, nothing written)"
echo "docs in $EMBED_INDEX : $embed_count"
echo "docs in $VIDEO_INDEX : $video_count"
awk -v e="$embed_count" -v v="$video_count" \
    'BEGIN { printf "ratio               : %.2fx\n", (v > 0 ? e / v : 0) }'
echo "distinct youtube_id : $(echo "$_agg" | grep -o '"all_ids":{"value":[0-9]*}' | grep -o '[0-9]*')"
echo "by kind (doc count / distinct youtube_id):"
echo "$_agg" | grep -o '"key":"[^"]*","doc_count":[0-9]*,"ids":{"value":[0-9]*}' \
    | while IFS= read -r row; do
        kind=$(echo "$row" | sed -n 's/^"key":"\([^"]*\)".*/\1/p')
        docs=$(echo "$row" | grep -o '"doc_count":[0-9]*' | grep -o '[0-9]*')
        ids=$(echo "$row" | grep -o '"value":[0-9]*' | grep -o '[0-9]*')
        printf '  %-12s %8s docs / %8s ids\n' "$kind" "$docs" "$ids"
    done
echo "---"
echo "$_agg"
