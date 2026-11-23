#!/usr/bin/env python3
"""backfill ``dur_seconds`` on ta_download rows that predate the field

Why this exists: ``duration`` is a *display* label ("1h 05m 41s"), so sorting
the queue by it orders lexicographically -- "9m 12s" lands after "1h 02m 03s".
The queue therefore keeps a numeric twin, ``dur_seconds``, written by
``PendingList._extract_dur_seconds`` at add time. Rows added before that writer
existed (and anything added by a container still on the old image) have the
label but not the number, so the length sorts would push them to the end.

This walks every doc with ``duration`` but no ``dur_seconds``, parses the label
back into seconds, and bulk-updates it. Idempotent: updated docs stop matching
the filter, so re-running is a no-op.

Run inside the app container (it already has ES_URL and the password in env):

    sudo docker cp deploy/ops/backfill_dur_seconds.py ta-v060:/tmp/bd.py
    sudo docker exec -i ta-v060 python /tmp/bd.py            # dry run
    sudo docker exec -i ta-v060 python /tmp/bd.py --apply    # writes
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request

ES_URL = os.environ.get("ES_URL", "http://127.0.0.1:9200").rstrip("/")
ES_USER = os.environ.get("ES_USER", "elastic")
ES_PASS = os.environ.get("ES_PASS") or os.environ.get("ELASTIC_PASSWORD") or ""
INDEX = os.environ.get("TA_DOWNLOAD_INDEX", "ta_download")
BATCH = 500

TOKEN_RE = re.compile(r"(\d+)\s*([dhms])")


def request(method: str, path: str, body: dict | list | str | None = None) -> dict:
    """minimal ES call, no client library needed inside the slim image

    ``body`` may be a pre-serialised NDJSON string (bulk endpoints reject a
    JSON-encoded payload).
    """
    if isinstance(body, str):
        data = body.encode()
    elif body is not None:
        data = json.dumps(body).encode()
    else:
        data = None
    req = urllib.request.Request(f"{ES_URL}/{path.lstrip('/')}", data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if ES_PASS:
        import base64

        token = base64.b64encode(f"{ES_USER}:{ES_PASS}".encode()).decode()
        req.add_header("Authorization", f"Basic {token}")
    with urllib.request.urlopen(req, timeout=120) as response:
        payload = response.read()
    return json.loads(payload) if payload else {}


def parse_label(label: str | None) -> int | None:
    """'1h 02m 03s' -> 3723, '34s' -> 34, 'NA'/'' -> None"""
    if not label:
        return None
    label = label.strip()
    if not label or label.upper() in {"NA", "N/A", "UNKNOWN"}:
        return None
    parts = TOKEN_RE.findall(label)
    if not parts:
        return None
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    return sum(int(value) * units[unit] for value, unit in parts)


def main() -> int:
    apply = "--apply" in sys.argv
    seen: set[str] = set()
    updated = skipped = 0
    rounds = 0

    while True:
        rounds += 1
        if rounds > 50:
            print("aborting: filter did not converge after 50 rounds")
            return 2
        result = request(
            "POST",
            f"{INDEX}/_search",
            {
                "size": BATCH,
                "_source": ["youtube_id", "duration"],
                "query": {
                    "bool": {
                        "filter": [{"exists": {"field": "duration"}}],
                        "must_not": [{"exists": {"field": "dur_seconds"}}],
                    }
                },
                "sort": [{"youtube_id": {"order": "asc"}}],
            },
        )
        hits = result.get("hits", {}).get("hits", [])
        rows = [h for h in hits if h["_id"] not in seen]
        if not rows:
            break

        actions: list[str] = []
        for hit in rows:
            seen.add(hit["_id"])
            source = hit.get("_source", {})
            seconds = parse_label(source.get("duration"))
            if seconds is None:
                skipped += 1
                # explicit null keeps the doc out of every length sort but is
                # already the state it was in, so it must not be re-sent.
                print(f"  skip {hit['_id']}: unparseable duration {source.get('duration')!r}")
                continue
            actions.append(json.dumps({"update": {"_index": INDEX, "_id": hit["_id"]}}))
            actions.append(json.dumps({"doc": {"dur_seconds": seconds}}))
            updated += 1

        if actions and apply:
            bulk = request("POST", "_bulk", "\n".join(actions) + "\n")
            if bulk.get("errors"):
                bad = [i for i in bulk.get("items", []) if i.get("update", {}).get("error")]
                print(f"bulk errors: {len(bad)}; first: {json.dumps(bad[0])[:400]}")
                return 1

        if not apply:
            # dry run: the filter does not shrink, so stop after the first batch
            break

    print(f"{'applied' if apply else 'dry run'}: would set {updated}, skipped {skipped} unparseable")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
