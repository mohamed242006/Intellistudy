#!/usr/bin/env bash
# Build and start the production frontend for the Playwright suite against an EXPLICIT throwaway backend.
# /api/v1 goes through the streaming proxy route, which reads the origin when the server starts; it is exported here for
# both `next build` (an end-to-end build without it fails) and `next start`. This script refuses to run without it,
# refuses the development backend's port 8000, and checks the build before start.
# Usage: INTELLISTUDY_API_ORIGIN=http://127.0.0.1:8100 E2E_FRONTEND_PORT=3100 scripts/e2e-frontend.sh
set -euo pipefail

ORIGIN="${INTELLISTUDY_API_ORIGIN:?INTELLISTUDY_API_ORIGIN must be set explicitly for E2E}"
PORT="${E2E_FRONTEND_PORT:?E2E_FRONTEND_PORT must be set explicitly}"
if [[ ! "$ORIGIN" =~ ^http://127\.0\.0\.1:[0-9]{4,5}$ || "$ORIGIN" == *":8000" ]]; then
  echo "e2e-frontend: refusing backend origin '$ORIGIN' (must be http://127.0.0.1:<port>, never :8000)" >&2
  exit 2
fi
export INTELLISTUDY_E2E=1 NEXT_TELEMETRY_DISABLED=1
cd "$(dirname "$0")/.."
npx next build
# /api/v1 is served by the streaming proxy route (lib/server/api-proxy.ts), which reads INTELLISTUDY_API_ORIGIN (checked
# above, exported for `next start`). Refuse a build that still rewrites /api/v1 or lacks the proxy route.
if ! node -e '
  const fs = require("fs");
  const m = require("./.next/routes-manifest.json");
  const all = [...(m.rewrites?.beforeFiles ?? []), ...(m.rewrites?.afterFiles ?? []), ...(m.rewrites?.fallback ?? [])];
  const rewritten = all.some((r) => r.source.startsWith("/api/"));
  const route = fs.existsSync(".next/server/app/api/v1/[...path]/route.js");
  process.exit(!rewritten && route ? 0 : 1);
'; then
  echo "e2e-frontend: the build does not serve /api/v1 through the proxy route; refusing to start" >&2
  exit 3
fi
exec npx next start --port "$PORT"
