"""Re-issue the access tokens of an isolated stack's seeded accounts (security/seed.py) without logging in.

Access tokens live at most 30 minutes (contract JWT-04, never loosened for tests). Load runs longer than that call this
before each experiment (and soak runs periodically); the load tool reloads the plan file on a 401. Tokens are signed
with the stack's own throwaway secret, written to the plan (mode 0600) and never printed.

Usage: python security/remint.py WORK_DIR PLAN_JSON   (run with PYTHONPATH = the stack's checkout)
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

WORK, PLAN = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
if not WORK.name.startswith("intellistudy-sec-") or not (WORK / "stack.env").exists():
    sys.exit("remint: not an isolated security stack directory")
env = dict(line.split("=", 1) for line in (WORK / "stack.env").read_text().splitlines() if "=" in line)
if "/data/backend" in env["INTELLISTUDY_DATABASE_URL"] or ":8000" in env["API"]:
    sys.exit("remint: refusing a development database or port")
for key in ("INTELLISTUDY_DATABASE_URL", "INTELLISTUDY_DATA_DIR", "INTELLISTUDY_STORAGE_ROOT",
            "INTELLISTUDY_ACCESS_TOKEN_MINUTES"):
    os.environ[key] = env[key]
os.environ["INTELLISTUDY_JWT_SECRET"] = Path(env["JWT_SECRET_FILE"]).read_text().strip()
os.environ["INTELLISTUDY_LLM_PROVIDER"] = "local"

from backend.app.core.clock import SystemClock  # noqa: E402
from backend.app.core.config import Settings  # noqa: E402
from backend.app.core.tokens import TokenService  # noqa: E402

tokens = TokenService(Settings(_env_file=None), SystemClock())
plan = json.loads(PLAN.read_text())
for account in plan["accounts"]:
    account["token"] = tokens.issue(account["user"]).token
temporary = PLAN.with_suffix(".tmp")
fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, json.dumps(plan).encode())
os.close(fd)
os.replace(temporary, PLAN)  # atomic: a reader never sees half a file
print(f"remint: {len(plan['accounts'])} tokens re-issued")
