#!/usr/bin/env bash
# Isolated local stack for the Sprint 1 security and load assessment (docs/SPRINT1_SECURITY_REPORT.md).
#
# - Runs the backend, the deterministic test provider and the built frontend of CHECKOUT (a directory containing
#   backend/, ai/ and a built frontend/; the repository root, or an exported older revision for "before" runs).
# - Binds 127.0.0.1 only. Ports are explicit (SEC_API_PORT, SEC_LLM_PORT, SEC_WEB_PORT; default 8200/8201/3200);
#   the development ports 8000 and 3000 are refused.
# - A fresh temporary directory holds the SQLite database, file storage and a throwaway JWT secret (mode 0600). Started
#   from that directory, so the repository's .env, data/backend/ and data/uploads/ are never read or written.
# - The provider is the deterministic test stub (frontend/tests/e2e/fixtures/stub_llm.py): never a real model, never a
#   key, no network. SEC_STUB_DELAY_MS adds a fixed latency per provider call.
# - SEC_STATE_FILE (optional) receives the temporary directory's path, so security/seed.py can find the stack.
# - SEC_WORKERS (default 1) starts that many uvicorn worker processes (scalability tests only: rate-limit state and the
#   background runners are per process; see docs/PERFORMANCE_AND_CAPACITY.md). SEC_NO_WEB=1 skips the frontend.
# - SEC_STUB_CONTROL (optional) is a JSON control file for the provider stub's failure modes (security/stub_provider.py).
# - On exit every process is stopped and the temporary directory deleted.
# Usage: security/stack.sh CHECKOUT_DIR
set -euo pipefail

CHECKOUT="$(cd "${1:?usage: security/stack.sh CHECKOUT_DIR}" && pwd)"
TOOLS="$(cd "$(dirname "$0")" && pwd)"
API_PORT="${SEC_API_PORT:-8200}"
LLM_PORT="${SEC_LLM_PORT:-8201}"
WEB_PORT="${SEC_WEB_PORT:-3200}"
for p in "$API_PORT" "$LLM_PORT" "$WEB_PORT"; do
  if [[ ! "$p" =~ ^[0-9]{4,5}$ || "$p" == "8000" || "$p" == "3000" ]]; then
    echo "stack: refusing port '$p' (8000 and 3000 are the development stack)" >&2
    exit 2
  fi
done
PY="${SEC_PYTHON:-$CHECKOUT/.venv/bin/python}"
[[ -x "$PY" ]] || PY="python3"
WORKERS="${SEC_WORKERS:-1}"
[[ "$WORKERS" =~ ^[1-8]$ ]] || { echo "stack: SEC_WORKERS must be 1-8" >&2; exit 2; }
if [[ "${SEC_NO_WEB:-0}" != "1" ]]; then
  [[ -d "$CHECKOUT/frontend/.next" ]] || { echo "stack: build the frontend of $CHECKOUT first" >&2; exit 3; }
fi

# SEC_WORK_PARENT: where the disposable work directory is created (default: the system temporary directory). Use a
# real disk for performance runs: a tmpfs /tmp makes SQLite writes and fsync unrealistically cheap.
# SEC_REUSE_WORK: start on an existing work directory of an earlier stack (same database, storage and JWT secret,
# so seeded tokens stay valid). Used to seed with one process and then measure with several (the embedded vector
# store is per process, so seeding through several processes fails). The caller owns and deletes it.
if [[ -n "${SEC_REUSE_WORK:-}" ]]; then
  WORK="$(cd "$SEC_REUSE_WORK" && pwd)"
  [[ "$(basename "$WORK")" == intellistudy-sec-* && -f "$WORK/jwt-secret" ]] || { echo "stack: not a stack work dir" >&2; exit 2; }
  KEEP_WORK=1
  REUSED=1
else
  WORK="$(mktemp -d -p "${SEC_WORK_PARENT:-${TMPDIR:-/tmp}}" intellistudy-sec-XXXXXX)"
  KEEP_WORK="${SEC_KEEP_WORK:-0}"  # 1: leave the work directory for a later SEC_REUSE_WORK start
  REUSED=0
fi
chmod 700 "$WORK"
PIDS=()
WEB_PID=""
descendants() {  # every process below $1 (npx -> node -> next-server), deepest first
  local child
  for child in $(ps -o pid= --ppid "$1" 2>/dev/null); do
    descendants "$child"
    echo "$child"
  done
}
cleanup() {
  # npx starts next-server as a grandchild: stop the whole tree, not only npx (it outlived the stack before)
  if [[ -n "$WEB_PID" ]]; then
    for pid in $(descendants "$WEB_PID"); do kill "$pid" 2>/dev/null || true; done
  fi
  for pid in "${PIDS[@]}"; do
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 15); do kill -0 "$pid" 2>/dev/null || break; sleep 0.2; done
    kill -9 "$pid" 2>/dev/null || true
  done
  [[ "$KEEP_WORK" == "1" ]] || rm -rf "$WORK"
}
trap cleanup EXIT
trap 'exit 143' TERM INT

umask 077
# a reused directory keeps its secret (seeded tokens stay valid); every new directory gets a fresh one
[[ "$REUSED" == "1" ]] || "$PY" -c 'import secrets; print(secrets.token_urlsafe(32))' > "$WORK/jwt-secret"
export PYTHONPATH="$CHECKOUT"
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 NEXT_TELEMETRY_DISABLED=1
export INTELLISTUDY_PROFILE=demo
INTELLISTUDY_JWT_SECRET="$(cat "$WORK/jwt-secret")"
export INTELLISTUDY_JWT_SECRET
# Access tokens live at most 30 minutes (JWT-04); longer runs re-issue them with security/remint.py
export INTELLISTUDY_ACCESS_TOKEN_MINUTES=30
export MALLOC_ARENA_MAX="${MALLOC_ARENA_MAX:-2}"  # the recommended runtime setting (PERFORMANCE_AND_CAPACITY.md)
export INTELLISTUDY_METRICS_ENABLED=true  # GET /internal/metrics on loopback (ignored by revisions without it)
if [[ "$WORKERS" != "1" ]]; then
  export INTELLISTUDY_ALLOW_MULTIPLE_PROCESSES=true  # scalability comparison only: limits are per process
fi
export INTELLISTUDY_LLM_PROVIDER=local
export INTELLISTUDY_LLM_BASE_URL="http://127.0.0.1:$LLM_PORT/v1"
export INTELLISTUDY_LLM_MODEL=deterministic-test-stub
export INTELLISTUDY_LLM_MAX_RETRIES=0
export INTELLISTUDY_LLM_TIMEOUT_SECONDS=10
export INTELLISTUDY_DATABASE_URL="sqlite:///$WORK/sec.sqlite3"
export INTELLISTUDY_DATA_DIR="$WORK"
export INTELLISTUDY_STORAGE_ROOT="$WORK/storage"
export INTELLISTUDY_WORKER_ENABLED=true
export INTELLISTUDY_CORS_ORIGINS="http://127.0.0.1:$WEB_PORT"
export INTELLISTUDY_API_ORIGIN="http://127.0.0.1:$API_PORT"
# for security/seed.py: where the stack lives (no secret values in this file, only the path of the secret file)
cat > "$WORK/stack.env" <<EOF
INTELLISTUDY_DATABASE_URL=$INTELLISTUDY_DATABASE_URL
INTELLISTUDY_DATA_DIR=$WORK
INTELLISTUDY_STORAGE_ROOT=$WORK/storage
INTELLISTUDY_ACCESS_TOKEN_MINUTES=$INTELLISTUDY_ACCESS_TOKEN_MINUTES
JWT_SECRET_FILE=$WORK/jwt-secret
API=http://127.0.0.1:$API_PORT
WEB=http://127.0.0.1:$WEB_PORT
LLM=http://127.0.0.1:$LLM_PORT
CHECKOUT=$CHECKOUT
EOF
[[ -n "${SEC_STATE_FILE:-}" ]] && echo "$WORK" > "$SEC_STATE_FILE"

cd "$WORK"
"$PY" -m backend.app.db.migrate >/dev/null
SEC_STUB_DELAY_MS="${SEC_STUB_DELAY_MS:-0}" "$PY" -I "$TOOLS/stub_provider.py" \
  "$CHECKOUT/frontend/tests/e2e/fixtures/stub_llm.py" "$LLM_PORT" &
PIDS+=("$!")
"$PY" -m uvicorn --factory backend.app.main:create_app --no-proxy-headers --host 127.0.0.1 --port "$API_PORT" \
  --workers "$WORKERS" --log-level warning > "$WORK/backend.log" 2>&1 &
PIDS+=("$!")
if [[ "${SEC_NO_WEB:-0}" != "1" ]]; then
  (cd "$CHECKOUT/frontend" && exec npx next start -H 127.0.0.1 -p "$WEB_PORT") > "$WORK/frontend.log" 2>&1 &
  PIDS+=("$!")
  WEB_PID="$!"
fi
echo "stack: backend :$API_PORT, provider stub :$LLM_PORT, frontend :$WEB_PORT, work dir $WORK"
wait -n "${PIDS[@]}"
echo "stack: a process exited; stopping" >&2
