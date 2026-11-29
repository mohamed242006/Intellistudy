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
[[ -d "$CHECKOUT/frontend/.next" ]] || { echo "stack: build the frontend of $CHECKOUT first" >&2; exit 3; }

WORK="$(mktemp -d -t intellistudy-sec-XXXXXX)"
chmod 700 "$WORK"
PIDS=()
cleanup() {
  for pid in "${PIDS[@]}"; do
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 15); do kill -0 "$pid" 2>/dev/null || break; sleep 0.2; done
    kill -9 "$pid" 2>/dev/null || true
  done
  rm -rf "$WORK"
}
trap cleanup EXIT
trap 'exit 143' TERM INT

umask 077
"$PY" -c 'import secrets; print(secrets.token_urlsafe(32))' > "$WORK/jwt-secret"
export PYTHONPATH="$CHECKOUT"
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 NEXT_TELEMETRY_DISABLED=1
export INTELLISTUDY_PROFILE=demo
INTELLISTUDY_JWT_SECRET="$(cat "$WORK/jwt-secret")"
export INTELLISTUDY_JWT_SECRET
export INTELLISTUDY_ACCESS_TOKEN_MINUTES=30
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
INTELLISTUDY_ACCESS_TOKEN_MINUTES=30
JWT_SECRET_FILE=$WORK/jwt-secret
API=http://127.0.0.1:$API_PORT
WEB=http://127.0.0.1:$WEB_PORT
CHECKOUT=$CHECKOUT
EOF
[[ -n "${SEC_STATE_FILE:-}" ]] && echo "$WORK" > "$SEC_STATE_FILE"

cd "$WORK"
"$PY" -m backend.app.db.migrate >/dev/null
SEC_STUB_DELAY_MS="${SEC_STUB_DELAY_MS:-0}" "$PY" -I "$TOOLS/stub_provider.py" \
  "$CHECKOUT/frontend/tests/e2e/fixtures/stub_llm.py" "$LLM_PORT" &
PIDS+=("$!")
"$PY" -m uvicorn --factory backend.app.main:create_app --no-proxy-headers --host 127.0.0.1 --port "$API_PORT" --log-level warning \
  > "$WORK/backend.log" 2>&1 &
PIDS+=("$!")
(cd "$CHECKOUT/frontend" && exec npx next start -H 127.0.0.1 -p "$WEB_PORT") > "$WORK/frontend.log" 2>&1 &
PIDS+=("$!")
echo "stack: backend :$API_PORT, provider stub :$LLM_PORT, frontend :$WEB_PORT, work dir $WORK"
wait -n "${PIDS[@]}"
echo "stack: a process exited; stopping" >&2
