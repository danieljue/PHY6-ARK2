#!/usr/bin/env python3
"""The caption cue map, at a glance. Run it whenever you like; it only reads.

    sudo python3 deploy/ops/cue-map-status.py

It remembers the previous reading so it can show a *measured* rate instead of a claim,
and it says when the numbers are stale -- a loop that died an hour ago should not look
healthy, and that is the failure mode worth catching.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime

CONTAINER = os.environ.get("CONTAINER", "ta-v060")
HERE = os.environ.get("CUE_MAP_HOME") or os.path.dirname(os.path.abspath(__file__))
SNAPSHOT = os.path.join(HERE, "data", "cue-map-status.json")
LOG = os.path.join(HERE, "data", "cue-map.log")


def run(cmd: list) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=300).stdout


def read_status() -> dict | None:
    out = run(
        ["docker", "exec", CONTAINER, "python", "manage.py", "precise_captions", "--status", "--json"]
    )
    for line in reversed(out.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                return None
    return None


def load_previous() -> dict:
    try:
        with open(SNAPSHOT, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}


def save(snapshot: dict) -> None:
    os.makedirs(os.path.dirname(SNAPSHOT), exist_ok=True)
    tmp = SNAPSHOT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(snapshot, handle, indent=2)
    os.replace(tmp, SNAPSHOT)  # atomic: a reader never sees half a file


def last_round() -> tuple[str, str]:
    try:
        with open(LOG, encoding="utf-8") as handle:
            lines = [line.rstrip("\n") for line in handle if "  round " in line]
    except OSError:
        return ("", "")
    if not lines:
        return ("", "")
    tail = lines[-1]
    stamp = tail.split("  round ", 1)[0].strip()
    return (stamp, tail)


def human(seconds: float) -> str:
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, _ = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m"


def main() -> int:
    quiet = "--quiet" in sys.argv
    status = read_status()
    if not status:
        print("  cannot read status: is ta-v060 up?")
        return 1

    # "Nothing left to map" is a fact about the archive, not about the last log line:
    # the loop writes round lines and a separate "done:" line, so keying off round text
    # never matched and a finished job still printed its rate and staleness.
    finished = status["remaining_videos"] <= 0

    previous = load_previous()
    # The container stamps its own numbers; this script measures elapsed time on the
    # host. Mixing the two clocks silently makes every interval negative when they
    # disagree (UTC in the container, local here), and the rate is then never measured.
    now = datetime.now()
    status["container_at"] = status.get("at")
    status["at"] = now.isoformat(timespec="seconds")

    # A rate needs a real window. The loop samples every ~30s and a manual run can land
    # seconds later, which turns a 3-document delta into "15 docs/min" and an ETA of
    # 13,771 hours. So the window is measured against a baseline that only advances when
    # a measurement actually succeeds -- comparing against the previous sample would
    # reset the window on every call and the rate would never be measurable at all.
    MIN_WINDOW_MINUTES = 3.0
    rate_per_min = float(previous.get("rate_docs_per_min") or 0.0)
    rate_at = previous.get("rate_at") or ""
    base_at = previous.get("baseline_at") or ""
    base_docs = previous.get("baseline_documents")

    if not base_at or base_docs is None:
        base_at, base_docs = status["at"], status["mapped_documents"]
    else:
        try:
            elapsed = (now - datetime.fromisoformat(base_at)).total_seconds() / 60.0
            delta = status["mapped_documents"] - int(base_docs)
            if elapsed >= MIN_WINDOW_MINUTES and delta >= 0:
                rate_per_min = delta / elapsed
                rate_at = status["at"]
                base_at, base_docs = status["at"], status["mapped_documents"]
        except (ValueError, TypeError):
            base_at, base_docs = status["at"], status["mapped_documents"]

    remaining_docs = None
    eta = ""
    if rate_per_min > 100:
        # Extrapolate on documents, not videos: video lengths differ by orders of
        # magnitude, so a videos-per-minute rate would be a guess dressed as maths.
        per_video = (
            status["mapped_documents"] / status["mapped_videos"]
            if status["mapped_videos"]
            else 0
        )
        remaining_docs = status["remaining_videos"] * per_video
        eta = human(remaining_docs / rate_per_min * 60)

    snapshot = dict(status)
    snapshot["rate_docs_per_min"] = round(rate_per_min, 1)
    snapshot["rate_at"] = rate_at
    snapshot["baseline_at"] = base_at
    snapshot["baseline_documents"] = base_docs
    save(snapshot)

    if quiet:
        print(
            f"{status['at']}  videos {status['mapped_videos']:,}/{status['captioned_videos']:,}"
            f"  docs {status['mapped_documents']:,}  rate {rate_per_min:,.0f}/min  eta {eta or '?'}"
        )
        return 0

    stamp, tail = last_round()
    freshness = ""
    if stamp:
        try:
            age = (datetime.now() - datetime.fromisoformat(stamp)).total_seconds()
            if finished:
                # A loop that ran out of work exits; that is the goal, not a fault. The
                # warning below is for a loop that *stopped*, and flattening the two
                # makes a finished job look alarming.
                freshness = f"  (finished {human(age)} ago -- nothing left to map)"
            elif age > 1800:
                freshness = f"  (last round {human(age)} ago)  ** STALE: loop looks stopped **"
            elif age >= 0:
                freshness = f"  (last round {human(age)} ago)"
        except ValueError:
            freshness = ""

    pct = status["mapped_videos"] / max(status["captioned_videos"], 1) * 100
    print("\n  PHY6 ARK2 -- caption cue map")
    print("  " + "-" * 60)
    print(f"  videos       {status['mapped_videos']:>9,} / {status['captioned_videos']:,}   ({pct:.1f}%)")
    print(f"  remaining    {status['remaining_videos']:>9,} videos")
    print(f"  documents    {status['mapped_documents']:>9,} carry a cue map")
    if finished:
        print(f"  status       complete -- every captioned video has been looked at")
    elif rate_per_min > 100:
        age = ""
        if rate_at:
            try:
                minutes = (datetime.now() - datetime.fromisoformat(rate_at)).total_seconds() / 60
                age = f"   (measured {minutes:.0f}m ago)" if minutes >= 1 else "   (just measured)"
            except ValueError:
                age = ""
        print(f"  rate         {rate_per_min:>9,.0f} docs/min{age}")
        print(f"  rough ETA    {eta:>9}   at the current rate")
    else:
        print("  rate         not enough history yet -- check again in a few minutes")
    if tail and "  round " in tail:
        print(f"  last round   round {tail.split('  round ', 1)[1][:90]}")
    print(f"  freshness    {stamp or 'no rounds logged yet'}{freshness}")
    print(f"  log          {LOG}")
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
