"""Live smoke test for the PHY6 queue-priority tier.

Runs INSIDE the ta-v060 container (it talks to localhost:8000 and to ES on
127.0.0.1:9200 using the container's own env), so it proves the code that is
actually loaded in the running process, not a local checkout:

    base64 -w0 deploy/ops/priority_smoke.py > /tmp/p.b64
    ssh nas "sudo -n docker exec -i ta-v060 sh -c 'base64 -d > /tmp/p.py'" < /tmp/p.b64
    ssh nas "sudo -n docker exec -e TOK=<admin token> ta-v060 python /tmp/p.py"

Every check prints PASS/FAIL. Exit code is the number of failures, so a caller
can gate on it. It WRITES to the queue: it bumps two pending ids and clears them
again, and creates then deletes one rule, so run it against a queue you are
allowed to touch -- it never deletes documents and never changes `status` of
anything except the two ids it bumps back to `pending`.
"""

import base64
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

BASE = os.environ.get("TA_BASE", "http://localhost:8000")
ES = os.environ.get("ES_URL", "http://127.0.0.1:9200")
TOK = os.environ["TOK"]
ES_USER = os.environ.get("ES_USER", "elastic")
ES_PASS = os.environ["ELASTIC_PASSWORD"]

failures = []


def _req(
    method: str, url: str, body: Any = None, headers: Any = None
) -> tuple[int, Any]:
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"Content-Type": "application/json"}
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=120) as response:
            raw = response.read().decode() or "{}"
            return response.status, json.loads(raw)
    except urllib.error.HTTPError as error:
        raw = error.read().decode() or "{}"
        try:
            return error.code, json.loads(raw)
        except json.JSONDecodeError:
            return error.code, {"raw": raw[:300]}


def api(method: str, path: str, body: Any = None) -> tuple[int, Any]:
    return _req(
        method, BASE + path, body, headers={"Authorization": f"Token {TOK}"}
    )


def es(path, body=None):
    auth = base64.b64encode(f"{ES_USER}:{ES_PASS}".encode()).decode()
    return _req(
        "POST" if body is not None else "GET",
        ES + path,
        body,
        headers={"Authorization": f"Basic {auth}"},
    )


def check(name: str, condition: Any, detail: Any = "") -> None:
    if condition:
        print(f"PASS  {name}  {detail}")
    else:
        print(f"FAIL  {name}  {detail}")
        failures.append(name)


def pending_ids(count=2):
    _, body = es(
        "/ta_download/_search",
        {
            "size": count,
            "query": {
                "bool": {
                    "must": [
                        {"term": {"status": {"value": "pending"}}},
                        {"range": {"dl_priority": {"lte": 0}}},
                    ],
                    "must_not": [
                        {"exists": {"field": "message"}},
                        {"term": {"phy6_parked": True}},
                    ],
                }
            },
            "sort": [{"timestamp": {"order": "asc"}}],
            "_source": ["youtube_id", "title", "channel_name", "status"],
        },
    )
    hits = body.get("hits", {}).get("hits", [])
    return [h["_source"]["youtube_id"] for h in hits]


def doc(youtube_id):
    _, body = es(f"/ta_download/_doc/{youtube_id}")
    return body.get("_source", {})


def main():
    ids = pending_ids()
    if len(ids) < 2:
        print(f"FAIL  need two bumpable pending ids, got {ids}")
        return 1
    first, second = ids
    print(f"targets: {first}, {second}")

    # 1. rules list works before any rule exists
    status, body = api("GET", "/api/download/priority/rules/")
    check("rules list", status == 200 and isinstance(body.get("rules"), list), status)

    # 2. the whole-queue guard
    status, body = api("POST", "/api/download/priority/", {"action": "top"})
    check(
        "unscoped top refused",
        status == 400 and "refusing" in json.dumps(body),
        f"{status} {body}",
    )

    # 3. set needs a value, and a value may not impersonate a bump
    status, _ = api("POST", "/api/download/priority/", {"action": "set", "ids": [first]})
    check("set without value refused", status == 400, status)
    status, _ = api(
        "POST",
        "/api/download/priority/",
        {"action": "set", "ids": [first], "value": 5_000_000_000},
    )
    check("set above BUMP_FLOOR refused", status == 400, status)

    # 4. create a rule; it must match on the live mapping
    status, body = api(
        "POST",
        "/api/download/priority/rules/",
        {
            "label": "smoke-welding",
            "field": "title",
            "match": "phrase",
            "value": "welding",
            "priority": 300,
        },
    )
    rule_id = body.get("id")
    applied = body.get("applied", {})
    check(
        "rule created",
        status == 200 and bool(rule_id),
        f"{status} matched={applied.get('total_matched')} cleared={applied.get('cleared')}",
    )

    # 5. a rule must actually raise a priority somewhere in the queue
    _, body = es(
        "/ta_download/_search",
        {
            "size": 0,
            "query": {"range": {"dl_priority": {"gt": 0, "lt": 1_000_000_000}}},
        },
    )
    ruled = body.get("hits", {}).get("total", {}).get("value", 0)
    check("rule tier populated", ruled > 0, f"{ruled} docs at rule priority")

    # 6. bump two ids, in order
    status, body = api(
        "POST",
        "/api/download/priority/",
        {"action": "top", "ids": ids},
    )
    check(
        "bump by ids",
        status == 200 and body.get("updated") == 2,
        f"{status} updated={body.get('updated')} queue={body.get('queue')}",
    )
    d1, d2 = doc(first), doc(second)
    p1 = d1.get("dl_priority") or 0
    p2 = d2.get("dl_priority") or 0
    check(
        "bump stamps above BUMP_FLOOR, first id wins",
        p1 >= 1_000_000_000 and p1 > p2 >= 1_000_000_000,
        f"{p1} > {p2}",
    )
    check(
        "bump makes it an auto download",
        d1.get("auto_start") is True and d1.get("status") == "pending",
        f"auto_start={d1.get('auto_start')} status={d1.get('status')}",
    )

    # 7. the queue list offers the same order the loop uses
    status, body = api("GET", "/api/download/?filter=pending&sort=priority&page=1")
    # ta_download list responses are {"data": [...], "paginate": {...}}
    results = body.get("data", []) if isinstance(body, dict) else []
    top = [i.get("youtube_id") for i in results[:2]]
    check(
        "sort=priority puts the bump first",
        status == 200 and top and top[0] == first,
        f"{status} top={top}",
    )
    check(
        "list exposes dl_priority so the order is explainable",
        bool(results) and results[0].get("dl_priority") == p1,
        f"{results[0].get('dl_priority') if results else None} vs {p1}",
    )

    # 8. clear
    status, body = api(
        "POST", "/api/download/priority/", {"action": "clear", "ids": ids}
    )
    check("clear by ids", status == 200 and body.get("updated") == 2, status)
    check(
        "clear zeroes the priority",
        (doc(first).get("dl_priority") or 0) == 0
        and (doc(second).get("dl_priority") or 0) == 0,
    )

    # 8b. bump by query -- the "move the filtered set to the top" path. Scoped
    # with a bare term, which queue_search_clause resolves to a youtube_id term.
    status, body = api(
        "POST", "/api/download/priority/", {"action": "top", "q": first}
    )
    check(
        "bump by query hits only the match",
        status == 200 and body.get("updated") == 1,
        f"{status} updated={body.get('updated')}",
    )
    check(
        "query bump stamped a bump value",
        (doc(first).get("dl_priority") or 0) >= 1_000_000_000,
    )
    status, body = api(
        "POST", "/api/download/priority/", {"action": "clear", "q": first}
    )
    check(
        "clear by query hits only the match",
        status == 200 and body.get("updated") == 1,
        f"{status} updated={body.get('updated')}",
    )

    # 9. put the queue back exactly as it was found: a bump sets auto_start so
    # the item downloads on the next run, and clearing the priority does not
    # undo that. Leave it set and the test quietly queues its own test rows.
    unset_auto = {
        "script": {
            "source": "ctx._source.auto_start = false;",
            "lang": "painless",
        },
        "query": {
            "bool": {
                "must": [
                    {"terms": {"youtube_id": ids}},
                    {"term": {"status": {"value": "pending"}}},
                    {"range": {"dl_priority": {"lte": 0}}},
                ]
            }
        },
        "conflicts": "proceed",
    }
    _, status = es("/ta_download/_update_by_query?refresh=true", unset_auto)
    check(
        "test rows no longer flagged auto_start",
        all(doc(i).get("auto_start") is not True for i in ids),
        [doc(i).get("auto_start") for i in ids],
    )

    # 10. deleting a rule must remove the priority it handed out
    if rule_id:
        status, body = api(
            "DELETE", "/api/download/priority/rules/", {"id": rule_id}
        )
        check("rule deleted", status == 200, status)
        _, body = es(
            "/ta_download/_search",
            {
                "size": 0,
                "query": {
                    "range": {"dl_priority": {"gt": 0, "lt": 1_000_000_000}}
                },
            },
        )
        left = body.get("hits", {}).get("total", {}).get("value", 0)
        check("rule tier cleared with the rule", left == 0, f"{left} docs left")

    # 11. page-scoped move-to-top. The operator asked for "move the page I am
    # looking at", so the contract is: the rows promoted are EXACTLY the rows
    # the list endpoint served for that page, no more and no fewer.
    status, body = api("GET", "/api/download/?filter=pending&sort=queue&page=1")
    page_rows = body.get("data", []) if isinstance(body, dict) else []
    page_ids = [i.get("youtube_id") for i in page_rows]
    reported_size = (body.get("paginate") or {}).get("page_size")
    # Which rows on this page were ALREADY flagged auto_start before the test
    # touches anything? A bump sets auto_start, so the restore step below must
    # not blindly clear it or it will silently un-queue a download the operator
    # had already ordered. Nothing in this file used to ask this question.
    pre_auto = {i.get("youtube_id") for i in page_rows if i.get("auto_start") is True}
    check(
        "list serves a first page",
        status == 200 and bool(page_ids),
        f"{status} rows={len(page_ids)} page_size={reported_size}",
    )

    status, body = api(
        "POST",
        "/api/download/priority/",
        {"action": "top", "page": 1, "sort": "queue", "filter": "pending"},
    )
    page_info = body.get("page") or {}
    check(
        "page bump touches exactly one page",
        status == 200 and body.get("updated") == len(page_ids),
        f"{status} updated={body.get('updated')} of {len(page_ids)} {body.get('target')}",
    )
    check(
        "page bump slices at the viewer's page size",
        page_info.get("page_size") == len(page_ids) == reported_size,
        f"resolver={page_info.get('page_size')} list={reported_size}",
    )

    status, body = api("GET", "/api/download/?filter=pending&sort=priority&page=1")
    promoted = [
        i.get("youtube_id") for i in (body.get("data") or [])[: len(page_ids)]
    ]
    check(
        "promoted set == the page that was on screen",
        promoted == page_ids,
        f"first mismatch: "
        f"{next((i for i, (a, b) in enumerate(zip(promoted, page_ids)) if a != b), None)}",
    )

    _, body = es(
        "/ta_download/_search",
        {
            "size": 0,
            "query": {"range": {"dl_priority": {"gte": 1_000_000_000}}},
        },
    )
    bumped_total = body.get("hits", {}).get("total", {}).get("value", 0)
    check(
        "nothing outside that page was promoted",
        bumped_total == len(page_ids),
        f"{bumped_total} bumped, expected {len(page_ids)}",
    )

    status, body = api(
        "POST",
        "/api/download/priority/",
        {"action": "top", "page": 10000, "sort": "queue", "filter": "pending"},
    )
    check(
        "page past the ES window refused",
        status == 400 and "window" in json.dumps(body),
        f"{status} {body}",
    )

    # clear the page again, then undo the auto_start the bump set, so the test
    # leaves the queue exactly as it found it
    status, body = api(
        "POST",
        "/api/download/priority/",
        {"action": "clear", "page": 1, "sort": "priority", "filter": "pending"},
    )
    check(
        "page clear zeroes the same page",
        status == 200 and body.get("updated") == len(page_ids),
        f"{status} updated={body.get('updated')}",
    )
    auto_undo = {
        "script": {
            "source": "ctx._source.auto_start = false;",
            "lang": "painless",
        },
        "query": {
            "bool": {
                "must": [
                    {"terms": {"youtube_id": page_ids}},
                    {"term": {"status": {"value": "pending"}}},
                    {"range": {"dl_priority": {"lte": 0}}},
                    # rows that were already auto_start BEFORE the test keep it
                    {"bool": {"must_not": [{"terms": {"youtube_id": sorted(pre_auto)}}]}},
                ]
            }
        },
        "conflicts": "proceed",
    }
    es("/ta_download/_update_by_query?refresh=true", auto_undo)
    left_auto = [
        i for i in page_ids if i not in pre_auto and doc(i).get("auto_start") is True
    ]
    check("page rows no longer flagged auto_start", not left_auto, left_auto)
    dropped_auto = [i for i in sorted(pre_auto) if doc(i).get("auto_start") is not True]
    check("rows that were already queued keep auto_start", not dropped_auto, dropped_auto)

    print(f"\n{len(failures)} failure(s)")
    return len(failures)


if __name__ == "__main__":
    sys.exit(main())
