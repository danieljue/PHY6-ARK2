"""
PHY6 explicit queue priority.

The queue has two levers: `status: pending|ignore`, and the integer
`dl_priority`, which outranks the order chosen by `downloads.dl_order`. Status
alone cannot express "run these twenty next" without throwing the rest away.

`dl_priority` values mean:

- 0 / missing  -> no opinion, the strategy decides as it always did
- small ints   -> assigned by keyword rules (e.g. welding = 300), so matching
                  videos drift to the front of the strategy's order
- epoch ints   -> an explicit operator bump ("move filtered to top"), which is
                  always larger than any rule value, so a bump always wins

The download loop asks this tier first and falls back to the strategy untouched,
so an archive with nothing bumped behaves exactly as before.
"""

import logging

import json
import re
import time
import uuid

from common.src.es_connect import ElasticWrap, update_by_query

logger = logging.getLogger(__name__)

PRIORITY_FIELD = "dl_priority"
QUEUE_INDEX = "ta_download"
RULE_INDEX = "phy6_queue_rule"
# fields on a queue doc that a keyword rule may match
RULE_FIELDS = ("title", "channel_name", "youtube_id")
MATCH_MODES = ("phrase", "all_words", "regex")
# every explicit bump is stamped at epoch-millis (~1.7e12), every rule value is
# a small int, so this boundary separates "the operator said now" from "a keyword
# said this is worth more than the rest"
BUMP_FLOOR = 1_000_000_000

# YouTube ids are [A-Za-z0-9_-]{11}. The bulk action line is built by hand, so an
# id carrying a quote or a newline would either break the NDJSON body or append
# a whole extra action -- i.e. the caller's string would become the request.
_ID_OK = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# The path a query has to use for each rule field, read off the live
# ta_download_v2 mapping: title and channel_name are `text` with a lowercased
# `.keyword` subfield, youtube_id is a bare `keyword`. Querying a path that does
# not exist is NOT an error in ES -- it silently matches nothing, which reads
# exactly like "this rule has no matches". Hence the explicit table.
FIELD_PATHS = {
    "title": ("title", "title.keyword"),
    "channel_name": ("channel_name", "channel_name.keyword"),
    "youtube_id": ("youtube_id", None),
}

_SORT_PRIORITY = [
    {PRIORITY_FIELD: {"order": "desc", "missing": "_last"}},
    {"timestamp": {"order": "asc"}},
]

# ES refuses to sort on a field that is not in the mapping at all
# ("No mapping found for [dl_priority] in order to sort on"), so the field is
# declared explicitly. PUT _mapping is additive and does not touch documents.
_MAPPING_OK = False


def ensure_mapping() -> bool:
    """declare dl_priority on the queue index once per process

    Returns False instead of raising: `ElasticWrap.put` raises ValueError on any
    non-2xx, and this sits on the download loop's hot path. A mapping problem
    must degrade to "no priority tier", never kill a run.
    """
    global _MAPPING_OK  # pylint: disable=global-statement
    if _MAPPING_OK:
        return True

    try:
        response, status = ElasticWrap(f"{QUEUE_INDEX}/_mapping").get(
            print_error=False
        )
    except Exception as exc:  # pylint: disable=broad-except
        logger.error(f"[priority] mapping read failed: {exc}")
        return False

    if status != 200 or not isinstance(response, dict):
        logger.warning(f"[priority] mapping read failed: status {status}")
        return False

    for node in response.values():
        # the contract above is "degrade, never raise": an unexpected body shape
        # (an error object, a list-valued key) must not take the download loop
        # down from __init__
        if not isinstance(node, dict):
            continue
        properties = node.get("mappings", {}).get("properties", {})
        if PRIORITY_FIELD in properties:
            _MAPPING_OK = True
            return True

    try:
        _, status = ElasticWrap(f"{QUEUE_INDEX}/_mapping").put(
            {"properties": {PRIORITY_FIELD: {"type": "long"}}}
        )
    except ValueError as exc:
        logger.error(f"[priority] mapping update failed: {exc}")
        return False
    if status != 200:
        logger.warning(f"[priority] mapping update failed: status {status}")
        return False
    _MAPPING_OK = True
    return True


def _must_not_error() -> list:
    """a failed download writes `message`; it must never be retried in a loop"""
    return [{"exists": {"field": "message"}}]


def _must_not_parked() -> dict:
    """the curator parks items it deliberately deferred (phy6_parked)

    Parking is additive and leaves status=pending, so the rest of the queue code
    knows nothing about it. The priority tier refuses to promote them: neither a
    bump nor a rule may undo a planning decision by accident.
    """
    return {"term": {"phy6_parked": True}}


def bump_value(value=None) -> int:
    """an explicit bump always sorts above every rule value

    Millisecond resolution so two bumps in the same second still order by when
    they were made instead of falling back to `timestamp asc`.
    """
    if value is not None:
        return int(value)
    return int(time.time() * 1000)


#: A rule id is this node's own document id, and it is concatenated into an
#: Elasticsearch path. ES resolves ``..`` segments, so an id such as
#: ``x/../../<index>`` turns a rule DELETE into a DELETE of an arbitrary index. Only
#: the alphabet a generated id uses is accepted.
_RULE_ID_OK = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _rule_id(rule_id: str) -> str:
    """A rule id that is safe to place in an Elasticsearch path."""
    if not isinstance(rule_id, str) or not _RULE_ID_OK.fullmatch(rule_id):
        raise ValueError(f"rule id must be 1-64 of [A-Za-z0-9_-], got {rule_id!r}")
    return rule_id


def _rule_clause(rule: dict) -> dict:
    """turn a stored rule into an es clause, using the path the mapping has"""
    field = rule.get("field") or "title"
    value = (rule.get("value") or "").strip()
    mode = rule.get("match") or "phrase"

    if field not in RULE_FIELDS:
        raise ValueError(f"rule field not supported: {field}")
    if mode not in MATCH_MODES:
        raise ValueError(f"rule match mode not supported: {mode}")
    if not value:
        raise ValueError("rule needs a value")

    text_path, keyword_path = FIELD_PATHS[field]

    if keyword_path is None:
        # bare keyword field: exact or pattern matching, there is no analyzer
        if mode == "regex":
            return {
                "regexp": {text_path: {"value": value, "case_insensitive": True}}
            }
        if "*" in value or "?" in value:
            return {
                "wildcard": {text_path: {"value": value, "case_insensitive": True}}
            }
        return {"term": {text_path: {"value": value}}}

    if mode == "regex":
        return {
            "regexp": {keyword_path: {"value": value, "case_insensitive": True}}
        }
    if mode == "all_words":
        return {"match": {text_path: {"query": value, "operator": "and"}}}
    return {"match_phrase": {text_path: {"query": value}}}


def _update_by_query(data: dict, label: str) -> tuple:
    """run update_by_query on the queue and say out loud when ES only did part

    Thin wrapper over ``common.src.es_connect.update_by_query`` so the queue
    module and every other bulk update share one definition of "partial".
    """
    return update_by_query(
        f"{QUEUE_INDEX}/_update_by_query?refresh=true", data, label
    )


class PriorityQueue:
    """the explicit tier the download loop checks before any strategy

    Two tiers on purpose:

    - an explicit operator bump (value >= BUMP_FLOOR) is an order, so it is
      eligible in every run, including an auto run that otherwise only touches
      subscription content
    - a keyword-rule value (1 .. BUMP_FLOOR-1) only reorders the pool a run is
      already allowed to touch, so a rule can never drag a manual queue entry
      into an automatic run

    ``auto_start`` is not durable: DownloaderBase._reset_auto() flips every true
    back to false at the end of each run, so the bump tier deliberately ignores
    it.
    """

    def _pick(self, must_list: list) -> tuple:
        """run one priority query, largest bump first, then oldest queued"""
        data = {
            "size": 1,
            "query": {
                "bool": {
                    "must": must_list,
                    "must_not": _must_not_error() + [_must_not_parked()],
                }
            },
            "sort": _SORT_PRIORITY,
        }
        response, status = ElasticWrap(f"{QUEUE_INDEX}/_search").post(data)
        if status != 200:
            logger.warning(f"[priority] queue query failed: {str(response)[:200]}")
            return False, "priority query failed"
        hits = response.get("hits", {}).get("hits", [])
        if not hits:
            return False, "empty"
        source = hits[0]["_source"]
        return source, f"priority {source.get(PRIORITY_FIELD, 0)}"

    def get_next(self, auto_only: bool) -> tuple:
        """next item with a bumped priority, or False"""
        if not ensure_mapping():
            return False, "priority mapping unavailable"

        # tier 1: an operator bump is unconditional
        video, message = self._pick(
            [
                {"term": {"status": {"value": "pending"}}},
                {"range": {PRIORITY_FIELD: {"gte": BUMP_FLOOR}}},
            ]
        )
        if video:
            return video, message

        # tier 2: keyword rules reorder within the pool this run may touch
        must = [
            {"term": {"status": {"value": "pending"}}},
            {"range": {PRIORITY_FIELD: {"gt": 0, "lt": BUMP_FLOOR}}},
        ]
        if auto_only:
            must.append({"term": {"auto_start": {"value": True}}})
        return self._pick(must)


class PriorityBump:
    """write side: bump, set, clear - by id list or by queue filter"""

    def __init__(self):
        self.updated = 0
        self.partial = False
        ensure_mapping()

    def _script(self, value: int, download_now: bool) -> dict:
        """painless script; download_now turns an item into an auto download"""
        if download_now:
            source = (
                "ctx._source.status = 'pending';"
                "ctx._source.auto_start = true;"
                "ctx._source.message = null;"
                f"ctx._source.{PRIORITY_FIELD} = params.value;"
            )
        else:
            source = f"ctx._source.{PRIORITY_FIELD} = params.value;"
        return {"source": source, "lang": "painless", "params": {"value": value}}

    def by_ids(self, youtube_ids: list, value=None, download_now=True) -> int:
        """bump an explicit list, preserving the caller's order"""
        youtube_ids = [i for i in youtube_ids if i]
        if not youtube_ids:
            return 0
        base = bump_value(value)
        # first id in the list must sort first: it gets the largest stamp
        lines = []
        for idx, youtube_id in enumerate(youtube_ids):
            if not _ID_OK.match(str(youtube_id)):
                logger.warning(f"[priority] refusing malformed id {youtube_id!r}")
                continue
            stamp = base + (len(youtube_ids) - idx)
            lines.append(
                json.dumps({"update": {"_index": QUEUE_INDEX, "_id": youtube_id}})
            )
            lines.append(json.dumps({"script": self._script(stamp, download_now)}))
        if not lines:
            return 0
        body = "\n".join(lines) + "\n"
        response, status = ElasticWrap(f"{QUEUE_INDEX}/_bulk?refresh=true").post(
            body, ndjson=True
        )
        if status != 200:
            logger.warning(f"[priority] bulk bump failed: {str(response)[:300]}")
            return 0
        items = response.get("items", []) if isinstance(response, dict) else []
        errors = [i for i in items if i.get("update", {}).get("error")]
        self.updated = len(items) - len(errors)
        if errors:
            logger.warning(f"[priority] {len(errors)} bulk bump errors, first: {errors[0]}")
        return self.updated

    def by_query(self, query: dict, value=None, download_now=True) -> int:
        """bump every queue doc matching an es query"""
        data = {
            "query": query,
            "script": self._script(bump_value(value), download_now),
            "conflicts": "proceed",
        }
        self.updated, self.partial = _update_by_query(data, "priority")
        return self.updated

    def clear(self, query: dict) -> int:
        """drop the explicit priority, back to strategy order

        The query is narrowed to docs that actually carry a priority, so "clear"
        on a huge filtered set stays cheap instead of rewriting every pending
        doc in the queue.
        """
        live = {"range": {PRIORITY_FIELD: {"gt": 0}}}
        if not query or query == {"match_all": {}}:
            scoped = live
        else:
            scoped = {"bool": {"must": [query, live]}}
        data = {
            "query": scoped,
            "script": {
                "source": f"ctx._source.{PRIORITY_FIELD} = 0;",
                "lang": "painless",
            },
            "conflicts": "proceed",
        }
        self.updated, self.partial = _update_by_query(data, "priority clear")
        return self.updated


class QueueRules:
    """keyword rules that assign a default priority as items enter the queue"""

    def ensure_index(self) -> None:
        """create the rule index once, dynamic mapping is fine here"""
        try:
            _, status = ElasticWrap(RULE_INDEX).get(print_error=False)
        except Exception as exc:  # pylint: disable=broad-except
            logger.error(f"[rule] index check failed: {exc}")
            return
        if status == 200:
            return
        try:
            ElasticWrap(RULE_INDEX).put(
                {
                    "mappings": {
                        "properties": {
                            "label": {"type": "keyword"},
                            "field": {"type": "keyword"},
                            "match": {"type": "keyword"},
                            "value": {"type": "keyword"},
                            "priority": {"type": "long"},
                            "enabled": {"type": "boolean"},
                        }
                    }
                }
            )
        except ValueError as exc:
            logger.error(f"[rule] index create failed: {exc}")

    def list_rules(self) -> list:
        """all rules, highest priority first"""
        data = {
            "size": 100,
            "query": {"match_all": {}},
            "sort": [{"priority": {"order": "desc"}}, {"label": {"order": "asc"}}],
        }
        response, status = ElasticWrap(f"{RULE_INDEX}/_search").post(data)
        if status != 200 or not isinstance(response, dict):
            if status != 404:  # 404 just means no rule has been created yet
                logger.warning(f"[rule] list failed: {str(response)[:200]}")
            return []
        rules = []
        for hit in response.get("hits", {}).get("hits", []):
            rule = hit["_source"]
            rule["id"] = hit["_id"]
            rules.append(rule)
        return rules

    def save(self, rule: dict, rule_id: str | None = None) -> str:
        """create or replace one rule"""
        payload = {
            "label": rule.get("label") or "",
            "field": rule.get("field") or "title",
            "match": rule.get("match") or "phrase",
            "value": rule.get("value") or "",
            "priority": int(rule.get("priority") or 100),
            "enabled": bool(rule.get("enabled", True)),
        }
        _rule_clause(payload)
        doc_id = _rule_id(rule_id) if rule_id else uuid.uuid4().hex
        response, status = ElasticWrap(
            f"{RULE_INDEX}/_doc/{doc_id}?refresh=true"
        ).post(payload)
        if status not in (200, 201):
            raise ValueError(f"rule save failed: {str(response)[:200]}")
        return doc_id

    def delete(self, rule_id: str) -> None:
        """remove one rule"""
        ElasticWrap(f"{RULE_INDEX}/_doc/{_rule_id(rule_id)}").delete(refresh=True)

    def _apply_rule(self, rule: dict, extra_query: dict | bool = False) -> tuple:
        """raise the priority of every pending doc this rule matches"""
        must = [
            {"term": {"status": {"value": "pending"}}},
            _rule_clause(rule),
        ]
        if extra_query:
            must.append(extra_query)
        query = {
            "bool": {
                "must": must,
                "must_not": _must_not_error() + [_must_not_parked()],
            }
        }
        script = {
            "source": (
                f"def cur = ctx._source.{PRIORITY_FIELD} != null"
                f" ? ctx._source.{PRIORITY_FIELD} : 0;"
                f" if (cur < params.p) {{ ctx._source.{PRIORITY_FIELD} = params.p; }}"
            ),
            "lang": "painless",
            "params": {"p": int(rule.get("priority") or 0)},
        }
        return _update_by_query(
            {"query": query, "script": script, "conflicts": "proceed"},
            f"rule {rule.get('label')}",
        )

    def apply(self, extra_query: dict | bool = False) -> dict:
        """assign rule priorities across the pending queue"""
        self.ensure_index()
        results = []
        partial = False
        for rule in self.list_rules():
            if not rule.get("enabled"):
                continue
            updated, rule_partial = self._apply_rule(rule, extra_query)
            partial = partial or rule_partial
            results.append(
                {
                    "rule": rule.get("label") or rule.get("value"),
                    "priority": rule.get("priority"),
                    "matched": updated,
                }
            )
        return {
            "rules": results,
            "total_matched": sum(i["matched"] for i in results),
            "partial": partial,
        }

    def reset_rule_tier(self) -> int:
        """zero every rule-assigned priority, bumps are left alone

        `_apply_rule` only ever raises a value, so without this a deleted or
        edited rule would leave the priority it handed out in place forever and
        the queue would keep honouring a rule that no longer exists.
        """
        data = {
            "query": {
                "bool": {
                    "must": [{"range": {PRIORITY_FIELD: {"gt": 0, "lt": BUMP_FLOOR}}}]
                }
            },
            "script": {
                "source": f"ctx._source.{PRIORITY_FIELD} = 0;",
                "lang": "painless",
            },
            "conflicts": "proceed",
        }
        updated, partial = _update_by_query(data, "rule tier reset")
        self.partial = partial
        return updated

    def recompute(self) -> dict:
        """rebuild the rule tier from the rules that exist right now"""
        self.ensure_index()
        cleared = self.reset_rule_tier()
        applied = self.apply()
        applied["cleared"] = cleared
        return applied


def describe_queue() -> dict:
    """counts per priority tier, for the UI and for probes"""
    empty = {"pending": None, "bumped": 0, "ruled": 0, "plain": 0}
    data = {
        "size": 0,
        # without this ES caps hits.total at 10_000 and the panel reports a
        # "pending" of 10000 on an archive that actually holds 240k+ rows
        "track_total_hits": True,
        "query": {"term": {"status": {"value": "pending"}}},
        "aggs": {
            "bumped": {"filter": {"range": {PRIORITY_FIELD: {"gte": BUMP_FLOOR}}}},
            "ruled": {
                "filter": {"range": {PRIORITY_FIELD: {"gt": 0, "lt": BUMP_FLOOR}}}
            },
            "plain": {
                "filter": {
                    "bool": {"must_not": [{"range": {PRIORITY_FIELD: {"gt": 0}}}]}
                }
            },
        },
    }
    response, status = ElasticWrap(f"{QUEUE_INDEX}/_search").post(data)
    if status != 200 or not isinstance(response, dict):
        return empty
    aggs = response.get("aggregations", {})
    return {
        "pending": response.get("hits", {}).get("total", {}).get("value"),
        "bumped": aggs.get("bumped", {}).get("doc_count", 0),
        "ruled": aggs.get("ruled", {}).get("doc_count", 0),
        "plain": aggs.get("plain", {}).get("doc_count", 0),
    }
