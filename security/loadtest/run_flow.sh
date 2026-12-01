#!/usr/bin/env bash
# Run one Locust flow against an isolated stack, with the process sampler and /internal/metrics snapshots before and
# after (each snapshot carries the capacity configuration's fingerprint). Used for every spike and capacity run.
#
# Usage: run_flow.sh OUT_DIR LABEL FLOW STAGES THINK PROCESSES
#   OUT_DIR    results directory (outside the repository)
#   LABEL      file prefix, e.g. spike-login
#   FLOW       student | active | login | upload | writes | admission | poll
#   STAGES     LOAD_STAGES, e.g. base:20:2,spike:45:100,recovery:45:2
#   THINK      LOAD_THINK (1 realistic, 0 none)
#   PROCESSES  Locust processes (1, or more for no-think runs)
# Required environment: LOAD_PLAN (seed plan), STACK_WORK (the stack's work directory), API (e.g. http://127.0.0.1:8400),
# LOCUST, PYTHON (for the sampler and report). Optional: LOAD_PDF (upload flow), LOAD_TARGET (default api).
set -uo pipefail
OUT=$1 LABEL=$2 FLOW=$3 STAGES=$4 THINK=$5 PROCS=$6
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
case "$API" in http://127.0.0.1:8000*|http://127.0.0.1:3000*) echo "run_flow: refusing the development stack" >&2; exit 2 ;; esac
mkdir -p "$OUT"
cd "$OUT"
PORT="${API##*:}"
# every process holding the listener (with --workers: the supervisor and its workers), and their children
OWNERS=$(ss -ltnp | grep "127.0.0.1:$PORT " | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -u | tr '\n' ' ' || true)
[[ -n "$OWNERS" ]] || { echo "run_flow: nothing listens on $API; is the stack up?" >&2; exit 3; }
BE=${OWNERS%% *}
CHILDREN=$(for pid in $OWNERS; do ps -o pid= --ppid "$pid" 2>/dev/null; done | tr -d ' ' | sort -u | tr '\n' ' ')
curl -s -m 5 "$API/internal/metrics" > "$LABEL-metrics-before.json" || true
SAMPLE_DB="$STACK_WORK/sec.sqlite3" "$PYTHON" "$REPO/security/loadtest/sample.py" "$LABEL-samples.csv" $OWNERS $CHILDREN &
SAMPLER=$!
if [[ "$PROCS" -gt 1 ]]; then
  LOAD_START=$(date +%s.%N) LOAD_FLOW="$FLOW" LOAD_THINK="$THINK" LOAD_TARGET="${LOAD_TARGET:-api}" LOAD_OUT="$LABEL.csv" \
    LOAD_STAGES="$STAGES" "$LOCUST" -f "$REPO/security/loadtest/locustfile.py" --headless --host "$API" --only-summary \
    --processes "$PROCS" > "$LABEL-locust.log" 2>&1
  CSV="$LABEL.csv.*"
else
  LOAD_FLOW="$FLOW" LOAD_THINK="$THINK" LOAD_TARGET="${LOAD_TARGET:-api}" LOAD_OUT="$LABEL.csv" LOAD_STAGES="$STAGES" \
    "$LOCUST" -f "$REPO/security/loadtest/locustfile.py" --headless --host "$API" --only-summary > "$LABEL-locust.log" 2>&1
  CSV="$LABEL.csv"
fi
kill "$SAMPLER" 2>/dev/null
sleep 5  # let in-flight work settle before the closing snapshot
curl -s -m 5 "$API/internal/metrics" > "$LABEL-metrics-after.json" || true
"$PYTHON" "$REPO/security/loadtest/report.py" "$CSV" "$LABEL-samples.csv" "$BE=backend" > "$LABEL-report.md"
"$PYTHON" "$REPO/security/loadtest/metrics_delta.py" "$LABEL-metrics-before.json" "$LABEL-metrics-after.json" \
  > "$LABEL-metrics-delta.md" 2>/dev/null || true
echo "$LABEL done $(date +%T)"
