"""Caption coverage: how much of the archive a search can actually read.

A video with no caption track is invisible to every phrase search, and until this
existed nothing in the UI said so -- the archive looked complete while a third of it
was silent. These helpers build the aggregations and shape the answer; the view is thin
on purpose so the numbers can be tested without HTTP.
"""

from common.src.es_connect import ElasticWrap


def coverage_body(
    channel_id: str | None = None, channel_name: str | None = None
) -> dict:
    """ES body counting captioned vs silent videos, and which kind of caption.

    A video carrying both an auto track and a manual one counts once in ``captioned``
    and once in each source bucket, so the source counts are not expected to sum to the
    captioned total. That is stated in the response rather than hidden by picking one.
    """
    filters = []
    if channel_id:
        filters.append({"term": {"channel.channel_id": channel_id}})
    if channel_name:
        filters.append({"match_phrase": {"channel.channel_name": channel_name}})

    return {
        "size": 0,
        "track_total_hits": True,
        "query": {
            "bool": {
                "must": [{"exists": {"field": "media_url"}}],
                "filter": filters,
            }
        },
        "aggs": {
            "captioned": {
                "filter": {"exists": {"field": "subtitles.name"}},
                "aggs": {
                    "by_source": {"terms": {"field": "subtitles.source", "size": 10}}
                },
            },
            "silent": {
                "filter": {
                    "bool": {"must_not": [{"exists": {"field": "subtitles.name"}}]}
                }
            },
            "with_documents": {
                "filter": {"exists": {"field": "captions_cue_mapped.state"}},
            },
        },
    }


def shape_coverage(response: dict) -> dict:
    """ES response -> the numbers a page can render without knowing Elasticsearch."""
    aggs = response.get("aggregations") or {}
    total = ((response.get("hits") or {}).get("total") or {}).get("value") or 0

    captioned = (aggs.get("captioned") or {}).get("doc_count") or 0
    silent = (aggs.get("silent") or {}).get("doc_count") or 0

    # A sub-aggregation of a `filter` agg sits beside doc_count in the response --
    # aggs["captioned"]["by_source"] -- not under an "aggs" key. Reading the wrong path
    # is silent: it returns {} and every coverage call reports asr: 0.
    by_source = {}
    buckets = (aggs.get("captioned") or {}).get("by_source") or {}
    for bucket in buckets.get("buckets") or []:
        by_source[bucket.get("key") or "unknown"] = bucket.get("doc_count") or 0

    percent = round((captioned / total) * 100, 1) if total else 0.0

    return {
        "videos": total,
        "captioned": captioned,
        "silent": silent,
        "percent": percent,
        "by_source": by_source,
        "asr": by_source.get("asr", 0),
        "note": "a video with two tracks counts in both source buckets",
    }


def fetch_coverage(
    channel_id: str | None = None, channel_name: str | None = None
) -> dict:
    """Run the aggregation and return the shaped answer."""
    data, status = ElasticWrap("ta_video/_search").get(
        data=coverage_body(channel_id=channel_id, channel_name=channel_name), timeout=30
    )
    if status != 200:
        raise RuntimeError(f"coverage query failed with status {status}")
    return shape_coverage(data or {})
