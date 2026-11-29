"""Generation admission under concurrency (flow C) on the isolated security stack; the provider is the test stub.

1. Deduplication: each of K accounts sends N identical summary regenerations, then N identical combined-summary
   requests, all at once. Counts the jobs and combined summaries created (read-only from the isolated database) and,
   after the runner drains, the provider calls (the usage ledger, one row per call).
2. Limits: one account sends quiz requests past quiz:user and chat messages past chat:user; checks the 429s and that
   every Retry-After is a positive integer no larger than the window.
3. Chat wave: C accounts ask one question each at the same moment (synchronous provider calls inside the request).

Usage: admission.py PLAN_JSON WORK_DIR [K] [N] [C]   Prints a JSON summary. Never prints tokens.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

PLAN = json.loads(Path(sys.argv[1]).read_text())
WORK = Path(sys.argv[2])
K, N, C = (int(sys.argv[i]) if len(sys.argv) > i else d for i, d in ((3, 5), (4, 8), (5, 20)))
assert WORK.name.startswith("intellistudy-sec-"), "not an isolated stack"
API = PLAN["web"]  # through the frontend proxy, as a browser would
assert API.startswith("http://127.0.0.1:") and ":3000" not in API
ACCOUNTS = PLAN["accounts"]


def call(method: str, path: str, token: str, body: Any = None) -> tuple[int, dict[str, str], float]:
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": f"Bearer {token}", **({"Content-Type": "application/json"} if data else {})}
    request = urllib.request.Request(API + path, method=method, data=data, headers=headers)
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            response.read()
            return response.status, dict(response.headers), (time.perf_counter() - start) * 1000
    except urllib.error.HTTPError as error:
        error.read()
        return error.code, dict(error.headers), (time.perf_counter() - start) * 1000


def db(query: str, *args: Any) -> int:
    with sqlite3.connect(f"file:{WORK / 'sec.sqlite3'}?mode=ro", uri=True) as connection:
        return int(connection.execute(query, args).fetchone()[0])


def together(n: int, fn: Any) -> list[Any]:
    with ThreadPoolExecutor(max_workers=n) as pool:
        return list(pool.map(lambda _: fn(), range(n)))


def drain(timeout: float = 300) -> float:
    start = time.monotonic()
    while db("SELECT count(*) FROM generation_jobs WHERE status IN ('queued','running')") and \
            time.monotonic() - start < timeout:
        time.sleep(0.5)
    return time.monotonic() - start


result: dict[str, Any] = {}
drain()
# 1. deduplication ------------------------------------------------------------------------------------------------
jobs0 = db("SELECT count(*) FROM generation_jobs")
calls0 = db("SELECT count(*) FROM llm_usage")
combined0 = db("SELECT count(*) FROM course_summaries")
codes: Counter[str] = Counter()
for account in ACCOUNTS[:K]:
    for status, _, _ in together(N, lambda a=account: call("POST", f"/api/v1/documents/{a['document']}/summary",
                                                          a["token"], {"regenerate": True})):
        codes[f"summary {status}"] += 1
    for status, _, _ in together(N, lambda a=account: call("POST", f"/api/v1/courses/{a['course']}/summaries",
                                                          a["token"], {"document_ids": [a["document"]]})):
        codes[f"combined {status}"] += 1
created_jobs = db("SELECT count(*) FROM generation_jobs") - jobs0
created_combined = db("SELECT count(*) FROM course_summaries") - combined0
drain_seconds = drain()
result["dedup"] = {
    "logical_operations": 2 * K, "requests": 2 * K * N, "status_codes": dict(codes),
    "jobs_created": created_jobs, "combined_summaries_created": created_combined,
    "provider_calls": db("SELECT count(*) FROM llm_usage") - calls0, "drain_seconds": round(drain_seconds, 1),
    "stuck_jobs": db("SELECT count(*) FROM generation_jobs WHERE status IN ('queued','running')"),
}
# 2. limits -------------------------------------------------------------------------------------------------------
quiz_account, chat_account = ACCOUNTS[K], ACCOUNTS[K + 1]
quiz = [call("POST", f"/api/v1/courses/{quiz_account['course']}/quizzes", quiz_account["token"],
             {"document_ids": [quiz_account["document"]], "question_count": 5}) for _ in range(7)]
status, conversation_headers, _ = call("POST", f"/api/v1/courses/{chat_account['course']}/conversations",
                                       chat_account["token"], {})
with urllib.request.urlopen(urllib.request.Request(
        API + f"/api/v1/courses/{chat_account['course']}/conversations?limit=1",
        headers={"Authorization": f"Bearer {chat_account['token']}"})) as response:
    conversation = json.loads(response.read())["items"][0]["id"]
chat = [call("POST", f"/api/v1/conversations/{conversation}/messages", chat_account["token"],
             {"question": "What do mitochondria produce?"}) for _ in range(24)]


def retry_after_ok(rows: list[tuple[int, dict[str, str], float]], window: int) -> bool:
    limited = [h for s, h, _ in rows if s == 429]
    values = [h.get("Retry-After") or h.get("retry-after") for h in limited]
    return bool(limited) and all(v is not None and v.isdigit() and 0 < int(v) <= window for v in values)


result["limits"] = {
    "quiz_status_codes": dict(Counter(s for s, _, _ in quiz)), "quiz_retry_after_valid": retry_after_ok(quiz, 3600),
    "chat_status_codes": dict(Counter(s for s, _, _ in chat)), "chat_retry_after_valid": retry_after_ok(chat, 60),
}
drain()
# 3. chat wave ----------------------------------------------------------------------------------------------------
wave_accounts = ACCOUNTS[K + 2:K + 2 + C]
conversations = []
for account in wave_accounts:
    call("POST", f"/api/v1/courses/{account['course']}/conversations", account["token"], {})
    with urllib.request.urlopen(urllib.request.Request(
            API + f"/api/v1/courses/{account['course']}/conversations?limit=1",
            headers={"Authorization": f"Bearer {account['token']}"})) as response:
        conversations.append((account, json.loads(response.read())["items"][0]["id"]))
calls1 = db("SELECT count(*) FROM llm_usage")
with ThreadPoolExecutor(max_workers=len(conversations)) as pool:
    wave = list(pool.map(lambda pair: call("POST", f"/api/v1/conversations/{pair[1]}/messages", pair[0]["token"],
                                           {"question": "How do neurons transmit impulses?"}), conversations))
ms = sorted(m for _, _, m in wave)
result["chat_wave"] = {
    "concurrent": len(wave), "status_codes": dict(Counter(s for s, _, _ in wave)),
    "p50_ms": round(statistics.median(ms)), "p95_ms": round(ms[int(0.95 * (len(ms) - 1))]), "max_ms": round(ms[-1]),
    "provider_calls": db("SELECT count(*) FROM llm_usage") - calls1,
}
print(json.dumps(result, indent=2))
