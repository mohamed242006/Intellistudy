"""Black-box authorization sweep of a running isolated stack (security/stack.sh, seeded by security/seed.py).

Every route in the backend's live OpenAPI document is called, through the frontend proxy, three ways:
  * as user B against user A's objects: must be the generic 404 (or 401/403/405/409/422), never 2xx, and never a body
    that differs from B's 404 for a random id;
  * without a token: must be 401 for every route except the public ones (register, login, refresh, logout, health);
  * as user A with a malformed id and a random id: must be the same 404 for both.
A's own objects are never called with A's token, so the sweep changes and deletes nothing of A's.
Usage: authz_sweep.py PLAN_JSON   Prints a Markdown table and exits non-zero on any violation. Never prints tokens.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

PLAN = json.loads(Path(sys.argv[1]).read_text())
WEB, API = PLAN["web"], PLAN["api"]
assert WEB.startswith("http://127.0.0.1:") and ":3000" not in WEB and ":8000" not in API
A, B = PLAN["accounts"][0], PLAN["accounts"][1]
PUBLIC = {"/api/v1/auth/register", "/api/v1/auth/login", "/api/v1/auth/refresh", "/api/v1/auth/logout",
          "/api/v1/health"}
BODIES: dict[tuple[str, str], Any] = {
    ("PATCH", "/api/v1/courses/{course_id}"): {"name": "x"},
    ("POST", "/api/v1/courses/{course_id}/conversations"): {},
    ("POST", "/api/v1/conversations/{conversation_id}/messages"): {"question": "What do mitochondria produce?"},
    ("POST", "/api/v1/documents/{document_id}/summary"): {"regenerate": True},
    ("POST", "/api/v1/courses/{course_id}/summaries"): {"document_ids": [A["document"]]},
    ("POST", "/api/v1/courses/{course_id}/quizzes"): {"document_ids": [A["document"]], "question_count": 5},
    ("PUT", "/api/v1/attempts/{attempt_id}/answers/{question_id}"): {"choice": 0},
    ("POST", "/api/v1/courses"): {"name": "x"},
    ("POST", "/api/v1/auth/change-password"): {"current_password": "x" * 12, "new_password": "y" * 12 + "1"},
}


def call(method: str, url: str, token: str | None, body: Any = None) -> tuple[int, str]:
    data = None if body is None and method in ("GET", "DELETE") else json.dumps(body if body is not None else {}).encode()
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})}
    if method == "POST" and url.endswith(("/submit", "/retry-missed", "/attempts", "/regenerate", "/retry")):
        data = None  # these routes take no body
    request = urllib.request.Request(url, method=method, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def fill(path: str, ids: dict[str, str]) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: ids[m.group(1)], path)


def strip_request_id(text: str) -> str:
    return re.sub(r'"request_id":"[^"]*"', "", text)


def get(path: str, token: str) -> Any:
    return json.loads(call("GET", WEB + path, token)[1])


spec = json.loads(urllib.request.urlopen(API + "/openapi.json").read())
a_ids = {"course_id": A["course"], "document_id": A["document"], "quiz_id": A["quiz"], "attempt_id": A["attempt"]}
a_ids["summary_id"] = (get(f"/api/v1/courses/{A['course']}/summaries", A["token"])["items"] or [{"id": str(uuid.uuid4())}])[0]["id"]
conversations = get(f"/api/v1/courses/{A['course']}/conversations", A["token"])["items"]
a_ids["conversation_id"] = conversations[0]["id"] if conversations else str(uuid.uuid4())
questions = get(f"/api/v1/quizzes/{A['quiz']}", A["token"]).get("questions") or [{"id": str(uuid.uuid4())}]
a_ids["question_id"] = questions[0]["id"]
random_404 = strip_request_id(call("GET", WEB + f"/api/v1/courses/{uuid.uuid4()}", B["token"])[1])

rows, violations = [], 0
for path, operations in sorted(spec["paths"].items()):
    for method in sorted(m.upper() for m in operations):
        names = re.findall(r"\{(\w+)\}", path)
        body = BODIES.get((method, path))
        cells = []
        # anonymous
        status, _ = call(method, WEB + fill(path, a_ids), None, body)
        anon_ok = path in PUBLIC or status == 401
        cells.append(f"{status}{'' if anon_ok else ' ✗'}")
        violations += not anon_ok
        if names and path not in PUBLIC:
            # B against A's objects
            status, text = call(method, WEB + fill(path, a_ids), B["token"], body)
            same = status != 404 or strip_request_id(text) == random_404
            b_ok = status in (401, 403, 404, 405, 409, 422) and same
            cells.append(f"{status}{'' if b_ok else ' ✗'}")
            violations += not b_ok
            # A with malformed and random ids (one id at a time: the first)
            first = names[0]
            bad = {**a_ids, first: "not-an-id'--"}
            rnd = {**a_ids, first: str(uuid.uuid4())}
            s1, t1 = call(method, WEB + fill(path, bad), A["token"], body)
            s2, t2 = call(method, WEB + fill(path, rnd), A["token"], body)
            ids_ok = s1 == s2 == 404 and strip_request_id(t1) == strip_request_id(t2)
            cells.append(f"{s1}/{s2}{'' if ids_ok else ' ✗'}")
            violations += not ids_ok
        else:
            cells += ["n/a", "n/a"]
        rows.append(f"| `{method} {path}` | " + " | ".join(cells) + " |")

# mixed id arrays: B's own course and document plus one of A's documents must fail as a whole, creating nothing
for path, body in ((f"/api/v1/courses/{B['course']}/summaries", {"document_ids": [B["document"], A["document"]]}),
                   (f"/api/v1/courses/{B['course']}/quizzes", {"document_ids": [B["document"], A["document"]],
                                                              "question_count": 5})):
    before = len(get(path, B["token"])["items"])
    status, text = call("POST", WEB + path, B["token"], body)
    after = len(get(path, B["token"])["items"])
    ok = status == 404 and strip_request_id(text) == random_404 and before == after
    violations += not ok
    rows.append(f"| `POST {path.replace(B['course'], '{B course}')}` mixed [B doc, A doc] | n/a | {status}"
                f"{'' if ok else ' ✗'} (created {after - before}) | n/a |")

print("| Route | anonymous | B on A's object | A, malformed / random id |")
print("|---|---|---|---|")
print("\n".join(rows))
print(f"\n{len(rows)} operations, {violations} violations")
sys.exit(1 if violations else 0)
