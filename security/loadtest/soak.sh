#!/usr/bin/env bash
# Soak / endurance run on an isolated stack (docs/PERFORMANCE_AND_CAPACITY.md, section 9).
#
# Starts security/stack.sh (API only, one process, the service's defaults), seeds 60 test accounts, then runs for
# SOAK_SECONDS (default 1800; 4-8 hours: 14400-28800):
#   - the Locust student flow (40 users) and active flow (20 users), realistic think time;
#   - the provider stub at 300 +- 100 ms;
#   - a quiz regeneration every 60 s, on accounts 40-59 (never the active flow's), 3 an hour each, within quiz:user;
#   - access tokens re-issued every 20 minutes (JWT-04 keeps them at 30);
#   - /internal/metrics every 5 minutes, and the sampler once a second (RSS, fds, threads, DB and WAL size).
# Afterwards: job states, pool-timeout / unhandled-error / lock counts. Everything goes to PERF_OUT (outside the repo).
#
# Required: PERF_OUT (output directory), CHECKOUT (the code under test: backend/ and ai/). Optional: LOCUST (the
# locust executable; default: locust on PATH), PYTHON (with the backend's dependencies; default: .venv/bin/python),
# SOAK_API_PORT / SOAK_LLM_PORT (default 8400 / 8401; never 8000).
# Example: PERF_OUT=../perf-artifacts/soak CHECKOUT=. SOAK_SECONDS=14400 security/loadtest/soak.sh
set -uo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
OUT="${PERF_OUT:?PERF_OUT must be set (outside the repository)}"
CHECKOUT="$(cd "${CHECKOUT:?CHECKOUT must be set}" && pwd)" || { echo "soak: CHECKOUT is not a directory" >&2; exit 2; }
[[ -d "$CHECKOUT/backend" ]] || { echo "soak: CHECKOUT has no backend/" >&2; exit 2; }
PY="${PYTHON:-$REPO/.venv/bin/python}"
LOCUST="${LOCUST:-locust}"
SECONDS_TOTAL="${SOAK_SECONDS:-1800}"
API_PORT="${SOAK_API_PORT:-8400}"
LLM_PORT="${SOAK_LLM_PORT:-8401}"
OUT="$(realpath -m "$OUT")"  # resolved without creating it, so a refused path leaves nothing behind
case "$OUT/" in "$REPO"/*) echo "soak: PERF_OUT must be outside the repository" >&2; exit 2 ;; esac
mkdir -p "$OUT"
cd "$OUT"
CONTROL="$OUT/stub-control.json"
echo '{"mode":"ok","delay_ms":300,"jitter_ms":200}' > "$CONTROL"
mkdir -p "$OUT/work"
SEC_WORK_PARENT="$OUT/work" SEC_API_PORT="$API_PORT" SEC_LLM_PORT="$LLM_PORT" SEC_WEB_PORT=3999 SEC_NO_WEB=1 \
  SEC_PYTHON="$PY" SEC_STUB_CONTROL="$CONTROL" SEC_STATE_FILE="$OUT/state" \
  bash "$REPO/security/stack.sh" "$CHECKOUT" > stack.log 2>&1 &
STACK=$!
for _ in $(seq 1 90); do curl -sf -o /dev/null "http://127.0.0.1:$API_PORT/api/v1/health" && break; sleep 1; done
sleep 3
W=$(cat "$OUT/state")
PLAN="$OUT/plan.json"
PYTHONPATH="$CHECKOUT" "$PY" "$REPO/security/seed.py" "$W" "$PLAN" 60 > seed.log 2>&1 || { echo "soak: seed failed (seed.log)"; kill $STACK; exit 1; }
BE=$(ss -ltnp | grep "127.0.0.1:$API_PORT " | sed -E 's/.*pid=([0-9]+).*/\1/' | head -1)
echo "backend=$BE start=$(date +%T) seconds=$SECONDS_TOTAL" | tee info.txt
remint() { PYTHONPATH="$CHECKOUT" "$PY" "$REPO/security/remint.py" "$W" "$PLAN" >/dev/null; }
SAMPLE_DB="$W/sec.sqlite3" "$PY" "$REPO/security/loadtest/sample.py" samples.csv "$BE" & SAMPLER=$!
( while true; do sleep 1200; remint; done ) > /dev/null 2>&1 & REMINT=$!
( n=0; while true; do sleep 60; n=$((n+1))
    "$PY" - "$PLAN" "$n" <<'PY' >> regenerate.log 2>&1
import json, sys, urllib.error, urllib.request
plan = json.load(open(sys.argv[1]))
account = plan["accounts"][40 + int(sys.argv[2]) % 20]
request = urllib.request.Request(f"{plan['api']}/api/v1/quizzes/{account['quiz']}/regenerate", method="POST",
                                 headers={"Authorization": f"Bearer {account['token']}"})
try:
    print(urllib.request.urlopen(request, timeout=60).status)
except urllib.error.HTTPError as error:
    print(error.code)
PY
  done ) > /dev/null 2>&1 & REGEN=$!
( while true; do curl -s -m 5 "http://127.0.0.1:$API_PORT/internal/metrics" > "metrics-$(date +%s).json"; sleep 300; done ) > /dev/null 2>&1 & METRICS=$!
LOAD_PLAN="$PLAN" LOAD_FLOW=student LOAD_TARGET=api LOAD_OUT=soak-student.csv LOAD_STAGES="soak:$SECONDS_TOTAL:40" \
  "$LOCUST" -f "$REPO/security/loadtest/locustfile.py" --headless --host "http://127.0.0.1:$API_PORT" --only-summary > student.log 2>&1 &
L1=$!
LOAD_PLAN="$PLAN" LOAD_FLOW=active LOAD_TARGET=api LOAD_OUT=soak-active.csv LOAD_STAGES="soak:$SECONDS_TOTAL:20" \
  "$LOCUST" -f "$REPO/security/loadtest/locustfile.py" --headless --host "http://127.0.0.1:$API_PORT" --only-summary > active.log 2>&1 &
L2=$!
wait $L1 $L2
for loop in $REMINT $REGEN $METRICS; do pkill -P "$loop" 2>/dev/null; kill "$loop" 2>/dev/null; done  # and their sleeps
sleep 30  # let the queue drain
curl -s -m 5 "http://127.0.0.1:$API_PORT/internal/metrics" > metrics-final.json
"$PY" -c "import sqlite3;c=sqlite3.connect('file:$W/sec.sqlite3?mode=ro',uri=True);print('generation',c.execute('select status,count(*) from generation_jobs group by status').fetchall());print('processing',c.execute('select status,count(*) from processing_jobs group by status').fetchall())" > jobs-final.txt
grep -c "QueuePool limit" "$W/backend.log" > pool-timeouts.txt || true
grep -c '"unhandled error' "$W/backend.log" > unhandled.txt || true
grep -ciE "database is locked" "$W/backend.log" > locked.txt || true
kill $SAMPLER
kill $STACK; wait $STACK 2>/dev/null
echo "soak done $(date +%T); results in $OUT"
