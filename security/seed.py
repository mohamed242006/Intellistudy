"""Seed an isolated security stack (security/stack.sh) with test-only accounts and data for the load tests.

Refuses to run unless the stack's work directory is a temporary ``intellistudy-sec-*`` directory, so it can never
touch the development database. For each of N accounts it creates (directly in the isolated database, because the
per-IP registration limit would otherwise allow only 3 an hour): the account, then through the API a course, one small
generated PDF (processed by the real pipeline), its summary, a 5-question quiz and one submitted attempt. Provider
calls go to the deterministic test stub.

Access tokens are minted with the stack's throwaway JWT secret, so the load tests don't need hundreds of logins. They
are written, with the ids, to the plan file (mode 0600) and never printed. The accounts share one generated password,
stored next to the plan (mode 0600), for the login scenarios.

Usage: python security/seed.py WORK_DIR PLAN_JSON COUNT   (run with PYTHONPATH = the stack's checkout)
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

WORK, PLAN, COUNT = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), int(sys.argv[3])
if not WORK.name.startswith("intellistudy-sec-") or not (WORK / "stack.env").exists():
    sys.exit("seed: not an isolated security stack directory")
env = dict(line.split("=", 1) for line in (WORK / "stack.env").read_text().splitlines() if "=" in line)
if "/data/backend" in env["INTELLISTUDY_DATABASE_URL"] or ":8000" in env["API"]:
    sys.exit("seed: refusing a development database or port")
for key in ("INTELLISTUDY_DATABASE_URL", "INTELLISTUDY_DATA_DIR", "INTELLISTUDY_STORAGE_ROOT",
            "INTELLISTUDY_ACCESS_TOKEN_MINUTES"):
    os.environ[key] = env[key]
os.environ["INTELLISTUDY_JWT_SECRET"] = Path(env["JWT_SECRET_FILE"]).read_text().strip()
os.environ["INTELLISTUDY_LLM_PROVIDER"] = "local"
API = env["API"]

import fitz  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from backend.app.core.clock import SystemClock  # noqa: E402
from backend.app.core.config import Settings  # noqa: E402
from backend.app.core.passwords import PasswordService  # noqa: E402
from backend.app.core.tokens import TokenService  # noqa: E402
from backend.app.db.models import User  # noqa: E402
from backend.app.db.session import create_db_engine  # noqa: E402

#: distinct facts per page; the test provider writes one quiz question per sentence
FACTS = [
    "Mitochondria produce cellular energy through oxidative phosphorylation. Ribosomes assemble proteins from "
    "messenger templates. Lysosomes digest worn organelles with acidic enzymes.",
    "Photosynthesis converts sunlight into chemical energy inside chloroplasts. Stomata regulate gas exchange on leaf "
    "surfaces. Xylem vessels transport water upward from roots.",
    "Neurons transmit electrical impulses along myelinated axons. Synapses release neurotransmitters into narrow "
    "clefts. Dendrites receive incoming signals from neighbouring cells.",
    "Enzymes lower activation energy for biochemical reactions. Substrates bind enzymes at specific active sites. "
    "Temperature changes alter enzyme folding and activity.",
]


def pdf_pages(texts: list[str]) -> bytes:
    document = fitz.open()
    for number, text in enumerate(texts, start=1):
        page = document.new_page()
        page.insert_text((50, 60), f"Chapter {number}", fontsize=22, fontname="hebo")
        page.insert_textbox(fitz.Rect(50, 90, 550, 800), text, fontsize=11)
    data = bytes(document.tobytes())
    document.close()
    return data


def call(method: str, path: str, token: str, body: Any = None, files: tuple[str, bytes] | None = None) -> Any:
    headers = {"Authorization": f"Bearer {token}"}
    data = None
    if files is not None:
        boundary = secrets.token_hex(8)
        name, content = files
        data = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{name}\"\r\n"
                f"Content-Type: application/pdf\r\n\r\n").encode() + content + f"\r\n--{boundary}--\r\n".encode()
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(API + path, method=method, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"null")


def wait(check: Any, what: str, timeout: float = 600) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.5)
    sys.exit(f"seed: timed out waiting for {what}")


settings = Settings()
engine = create_db_engine(settings.database_url)
password = secrets.token_urlsafe(18)
hashed = PasswordService(settings).hash(password)  # one Argon2 hash shared by every test account
tokens = TokenService(settings, SystemClock())
plan: list[dict[str, str]] = []
with Session(engine) as session:
    users = [User(email=f"load-{n:03d}@example.org", name=f"Load {n}", password_hash=hashed) for n in range(COUNT)]
    session.add_all(users)
    session.commit()
    ids = [u.id for u in users]
for n, user_id in enumerate(ids):
    token = tokens.issue(user_id).token
    status, course = call("POST", "/api/v1/courses", token, {"name": f"Load course {n}"})
    assert status == 201, (status, course)
    pages = [FACTS[(n + i) % len(FACTS)] for i in range(4)]
    status, upload = call("POST", f"/api/v1/courses/{course['id']}/documents", token,
                          files=(f"notes-{n}.pdf", pdf_pages(pages)))
    assert status == 202, (status, upload)
    plan.append({"user": user_id, "email": f"load-{n:03d}@example.org", "token": token, "course": course["id"],
                 "document": upload["documents"][0]["id"]})
for entry in plan:
    wait(lambda e=entry: call("GET", f"/api/v1/documents/{e['document']}", e["token"])[1]["status"] == "ready",
         "processing")
def admitted(method: str, path: str, token: str, body: Any) -> tuple[int, Any]:
    """A generation request that honours backpressure: 429/503 mean wait (the queue is bounded), then send again."""
    deadline = time.time() + 900
    while True:
        status, payload = call(method, path, token, body)
        if status not in (429, 503) or time.time() > deadline:
            return status, payload
        time.sleep(5)


for entry in plan:
    status, _ = admitted("POST", f"/api/v1/documents/{entry['document']}/summary", entry["token"], {})
    assert status in (200, 202), status
    status, quiz = admitted("POST", f"/api/v1/courses/{entry['course']}/quizzes", entry["token"],
                            {"document_ids": [entry["document"]], "question_count": 5})
    assert status == 202, (status, quiz)
    entry["quiz"] = quiz["id"]
for entry in plan:
    wait(lambda e=entry: call("GET", f"/api/v1/documents/{e['document']}/summary", e["token"])[1]["status"] == "ready",
         "summary")
    wait(lambda e=entry: call("GET", f"/api/v1/quizzes/{e['quiz']}", e["token"])[1]["status"] == "ready", "quiz")
    status, attempt = call("POST", f"/api/v1/quizzes/{entry['quiz']}/attempts", entry["token"])
    assert status == 201, (status, attempt)
    for question in attempt["questions"]:
        answer = {"choice": 0} if question["type"] == "mcq" else {"value": True}
        status, _ = call("PUT", f"/api/v1/attempts/{attempt['id']}/answers/{question['id']}", entry["token"], answer)
        assert status == 200, status
    status, _ = call("POST", f"/api/v1/attempts/{attempt['id']}/submit", entry["token"])
    assert status == 200, status
    entry["attempt"] = attempt["id"]

PLAN.parent.mkdir(parents=True, exist_ok=True)
for path, content in ((PLAN, json.dumps({"api": API, "web": env["WEB"], "llm": env.get("LLM", ""), "accounts": plan})),
                      (PLAN.with_suffix(".pw"), password)):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, content.encode())
    os.close(fd)
print(f"seed: {len(plan)} accounts, each with a course, a processed document, a summary, a quiz and an attempt")
