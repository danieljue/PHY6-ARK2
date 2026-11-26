"""Download queue numbers a page can show without paging 240,000 rows.

The archive's queue is six figures deep from years of subscriptions, and the UI listed
it newest-first with no sense of scale -- which reads as "downloads are broken" rather
than "downloads are behind". These are aggregates over the whole index, so the page can
say how much is waiting, how much was deliberately promoted, and which rules did the
promoting.
"""

from common.src.es_connect import ElasticWrap

QUEUE_INDEX = "ta_download"
RULE_INDEX = "phy6_queue_rule"

#: Anything at or above this was promoted on purpose (an epoch-second "download now").
BUMP_FLOOR = 1_000_000_000


def stats_body() -> dict:
    return {
        "size": 0,
        "track_total_hits": True,
        "aggs": {
            "by_status": {"terms": {"field": "status", "size": 10}},
            # ta_download stores channel_id as a keyword and channel_name as an
            # unaggregatable text field, so the ids are bucketed here and resolved to
            # names by the view. Asking for channel_name.keyword returns nothing.
            "by_channel": {"terms": {"field": "channel_id", "size": 8}},
            "by_type": {"terms": {"field": "vid_type", "size": 5}},
            "bumped": {"filter": {"range": {"dl_priority": {"gte": BUMP_FLOOR}}}},
            "no_priority": {"filter": {"bool": {"must_not": [{"exists": {"field": "dl_priority"}}]}}},
        },
    }


def rules_body() -> dict:
    return {
        "size": 50,
        "query": {"match_all": {}},
        "sort": [{"priority": {"order": "desc"}}],
        "_source": ["label", "field", "match", "value", "priority", "enabled"],
    }


def shape_stats(queue_response: dict, rule_response: dict | None = None) -> dict:
    aggs = (queue_response or {}).get("aggregations") or {}
    total = (((queue_response or {}).get("hits") or {}).get("total") or {}).get("value") or 0

    by_status = {
        bucket.get("key"): bucket.get("doc_count") or 0
        for bucket in ((aggs.get("by_status") or {}).get("buckets") or [])
    }
    top_channels = [
        {"channel_id": bucket.get("key"), "count": bucket.get("doc_count") or 0}
        for bucket in ((aggs.get("by_channel") or {}).get("buckets") or [])
    ]
    by_type = {
        bucket.get("key"): bucket.get("doc_count") or 0
        for bucket in ((aggs.get("by_type") or {}).get("buckets") or [])
    }

    rules = []
    for hit in (((rule_response or {}).get("hits") or {}).get("hits") or []):
        source = hit.get("_source") or {}
        rules.append(
            {
                "label": source.get("label"),
                "field": source.get("field"),
                "match": source.get("match"),
                "value": source.get("value"),
                "priority": source.get("priority"),
                "enabled": source.get("enabled"),
            }
        )

    pending = by_status.get("pending", 0)
    return {
        "total": total,
        "by_status": by_status,
        "pending": pending,
        "bumped": (aggs.get("bumped") or {}).get("doc_count") or 0,
        "never_prioritised": (aggs.get("no_priority") or {}).get("doc_count") or 0,
        "top_channels": top_channels,
        "by_type": by_type,
        "rules": rules,
    }


def resolve_channel_names(channel_ids) -> dict:
    """channel_id -> channel name, for the ids that dominate the queue.

    One lookup for the whole list: the queue buckets are ids, and a page that shows raw
    UC... strings tells nobody anything.
    """
    ids = [channel_id for channel_id in channel_ids if channel_id]
    if not ids:
        return {}

    body = {
        "size": len(ids),
        "query": {"terms": {"channel_id": ids}},
        "_source": ["channel_id", "channel_name"],
    }
    data, status = ElasticWrap("ta_channel/_search").get(data=body, timeout=30)
    if status != 200:
        return {}

    names = {}
    for hit in (((data or {}).get("hits") or {}).get("hits") or []):
        source = hit.get("_source") or {}
        if source.get("channel_id"):
            names[source["channel_id"]] = source.get("channel_name")
    return names


def fetch_stats() -> dict:
    """Queue aggregates plus the rules that shaped them."""
    data, status = ElasticWrap(f"{QUEUE_INDEX}/_search").get(data=stats_body(), timeout=30)
    if status != 200:
        raise RuntimeError(f"queue stats failed with status {status}")

    rules, rule_status = ElasticWrap(f"{RULE_INDEX}/_search").get(data=rules_body(), timeout=30)
    if rule_status != 200:
        # rules are decoration; a missing rule index must not blank the queue numbers
        rules = {}

    shaped = shape_stats(data, rules)

    names = resolve_channel_names(
        [entry.get("channel_id") for entry in shaped.get("top_channels") or []]
    )
    for entry in shaped.get("top_channels") or []:
        entry["channel"] = names.get(entry.get("channel_id")) or entry.get("channel_id")

    return shaped
