#!/usr/bin/env bash
# Fill the caption cue map, in bounded batches, until nothing is left.
#
#   ./cue-map.sh              # runs until the archive is done
#   BATCH=500 ./cue-map.sh    # bigger batches (more per run, same result)
#   ./cue-map.sh --status     # progress only
#
# Each batch marks the videos it finished, and selection skips marked videos, so this
# loop advances and a kill -9 at any point simply resumes. Nothing is deleted; the only
# writes are two integer arrays per caption document.
#
# Expected pace: ~120k documents/hour, ~10.4M documents to map.
set -uo pipefail

CONTAINER=${CONTAINER:-ta-v060}
BATCH=${BATCH:-200}
# Resolved from the environment when the script runs from a copy: bash reads a script
# incrementally, so a git pull that rewrites the file mid-run can make it execute garbage.
# Running a copy removes that whole failure mode.
HERE=${CUE_MAP_HOME:-$(cd "$(dirname "$0")" && pwd)}
LOG=${LOG:-$HERE/data/cue-map.log}
STATUS="python manage.py precise_captions --status --json"

mkdir -p "$(dirname "$LOG")"

if [[ "${1:-}" == "--status" ]]; then
    python3 "$HERE/cue-map-status.py"
    exit $?
fi

stamp() { date "+%Y-%m-%dT%H:%M:%S"; }

remaining() {
    docker exec "$CONTAINER" $STATUS 2>/dev/null \
        | python3 -c 'import json,sys
for line in sys.stdin:
    line = line.strip()
    if line.startswith("{"):
        print(json.loads(line)["remaining_videos"]); break' 2>/dev/null
}

echo "$(stamp)  start  batch=$BATCH  log=$LOG" | tee -a "$LOG"

round=0
fails=0
while :; do
    round=$((round + 1))
    before=$(remaining)
    if [[ -z "${before:-}" ]]; then
        echo "$(stamp)  cannot read status -- stopping rather than looping blind" | tee -a "$LOG"
        exit 1
    fi
    if [[ "$before" -le 0 ]]; then
        echo "$(stamp)  done: nothing left to map" | tee -a "$LOG"
        exit 0
    fi

    out=$(docker exec "$CONTAINER" python manage.py precise_captions --limit "$BATCH" --apply 2>&1)
    echo "$out" >> "$LOG"
    summary=$(echo "$out" | grep -E "APPLIED|DRY RUN" | tail -1)

    # A deploy restarts the web container and kills the batch mid-round. That is an
    # expected event, not a failure: wait for the container to come back and try again.
    if [[ -z "$summary" ]]; then
        fails=$((fails + 1))
        echo "$(stamp)  round $round produced no summary (container restart?) -- retry $fails/5" | tee -a "$LOG"
        if [[ "$fails" -ge 5 ]]; then
            echo "$(stamp)  five rounds without a result -- stopping for a human" | tee -a "$LOG"
            exit 3
        fi
        sleep 30
        continue
    fi
    fails=0

    after=$(remaining)
    echo "$(stamp)  round $round  remaining $before -> ${after:-?}  ${summary}" | tee -a "$LOG"
    # Keep a snapshot with a measured rate, so checking in later shows a real number.
    python3 "$HERE/cue-map-status.py" --quiet >> "$LOG" 2>&1

    # No progress means the next round would repeat the same work forever.
    if [[ -n "${after:-}" && "$after" -ge "$before" ]]; then
        echo "$(stamp)  no progress in this round -- stopping for a human to look" | tee -a "$LOG"
        exit 2
    fi
done
