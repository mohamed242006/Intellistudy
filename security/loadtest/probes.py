"""Targeted overload probes for the isolated stack (pre-Sprint-4 performance sprint). Prints JSON; never tokens.

All targets come from the seed plan (security/seed.py) and must be 127.0.0.1 ports other than 8000/3000. The provider
is the stub (security/stub_provider.py) whose mode is switched through its control file.

Subcommands:

  starvation PLAN CONTROL CHATS READERS SECONDS DELAY_MS
      CHATS accounts each ask one question at once while the provider takes DELAY_MS per call; READERS threads keep
      reading GET /health and GET /courses meanwhile. Reports the reads' latency and errors during the chat wave: the
      thread pool (sync routes) is shared, so slow chats can starve unrelated reads.

  queue PLAN WORK USERS JOBS_PER_USER DELAY_MS CONTROL
      USERS accounts each request JOBS_PER_USER summary regenerations of their (different) documents' combined
      summaries at once, with the provider at DELAY_MS per call. Reports admissions (202/200/429/503), the queue
      depth seen in the database, and per-user completion order (fairness).

  limiter PLAN WEB_OR_API ATTEMPTS
      ATTEMPTS wrong-password logins for one account from one address, as fast as possible. With N worker processes
      and a process-local limiter, more than 5 a minute get through.

  provider PLAN WORK CONTROL MODE [DELAY_MS]
      Sets the stub MODE, asks one chat question and queues one summary, then reports the outcome, the latency, the
      provider calls the stub saw (retries) and the job's final state.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any


def load_plan(path: str) -> dict[str, Any]:
    plan = json.loads(Path(path).read_text())
    for url in (plan["api"], plan.get("web", "")):
        if url and (not url.startswith("http://127.0.0.1:") or url.endswith((":8000", ":3000"))):
            sys.exit("probes: refusing a non-isolated target")
    return plan


def call(base: str, method: str, path: str, token: str = "", body: Any = None, headers: dict[str, str] | None = None,
         timeout: float = 120) -> tuple[int, Any, float, dict[str, str]]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(base + path, data=data, method=method)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            return response.status, (json.loads(raw) if raw else None), time.perf_counter() - start, dict(response.headers)
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            payload = json.loads(raw) if raw else None
        except ValueError:
            payload = None
        return error.code, payload, time.perf_counter() - start, dict(error.headers)
    except Exception as error:  # timeouts, resets: recorded, never raised
        return 0, type(error).__name__, time.perf_counter() - start, {}


def set_mode(control: str, **values: Any) -> None:
    Path(control).write_text(json.dumps(values))


def stub_stats(plan: dict[str, Any], reset: bool = False) -> dict[str, Any]:
    base = plan["llm"]
    if reset:
        call(base, "POST", "/stats/reset", body={})
        return {}
    return call(base, "GET", "/stats")[1] or {}


def pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(p * (len(ordered) - 1)))]


def summary(ms: list[float]) -> dict[str, float]:
    return {"n": len(ms), "p50": round(pct(ms, .5), 1), "p95": round(pct(ms, .95), 1), "p99": round(pct(ms, .99), 1),
            "max": round(max(ms), 1) if ms else 0.0}


# ----------------------------------------------------------------------------------------------- starvation
def starvation(plan: dict[str, Any], control: str, chats: int, readers: int, seconds: float, delay_ms: int) -> None:
    api, accounts = plan["api"], plan["accounts"]
    set_mode(control, mode="ok", delay_ms=delay_ms)
    conversations = []
    for account in accounts[:chats]:
        status, body, _, _ = call(api, "POST", f"/api/v1/courses/{account['course']}/conversations", account["token"], {})
        conversations.append((account, body["id"] if status == 201 else ""))
    stop = threading.Event()
    reads: dict[str, list[tuple[float, float, int]]] = {"health": [], "courses": []}

    def reader(n: int) -> None:
        account = accounts[(chats + n) % len(accounts)]
        while not stop.is_set():
            for name, path in (("health", "/api/v1/health"), ("courses", "/api/v1/courses")):
                status, _, took, _ = call(api, "GET", path, account["token"], timeout=60)
                reads[name].append((time.time(), took * 1000, status))

    def ask(entry: tuple[dict[str, Any], str]) -> tuple[int, float]:
        account, conversation = entry
        status, _, took, _ = call(api, "POST", f"/api/v1/conversations/{conversation}/messages", account["token"],
                                  {"question": "What do mitochondria produce?"}, timeout=180)
        return status, took

    threads = [threading.Thread(target=reader, args=(n,), daemon=True) for n in range(readers)]
    for t in threads:
        t.start()
    time.sleep(3)  # baseline reads before the wave
    wave_start = time.time()
    with ThreadPoolExecutor(max_workers=chats) as pool:
        chat_results = list(pool.map(ask, conversations))
    wave_end = time.time()
    time.sleep(max(0.0, seconds - (wave_end - wave_start)))
    stop.set()
    for t in threads:
        t.join(timeout=70)
    out: dict[str, Any] = {"chats": chats, "readers": readers, "provider_delay_ms": delay_ms,
                           "chat_wave_seconds": round(wave_end - wave_start, 1),
                           "chat_status": dict(Counter(s for s, _ in chat_results)),
                           "chat_latency_s": summary([t for _, t in chat_results])}
    for name, rows in reads.items():
        before = [ms for t, ms, _ in rows if t < wave_start]
        during = [ms for t, ms, _ in rows if wave_start <= t <= wave_end]
        out[f"{name}_before_ms"] = summary(before)
        out[f"{name}_during_ms"] = summary(during)
        out[f"{name}_during_status"] = dict(Counter(s for t, _, s in rows if wave_start <= t <= wave_end))
    set_mode(control, mode="ok", delay_ms=0)
    print(json.dumps(out, indent=1))


# ---------------------------------------------------------------------------------------------------- queue
def queue(plan: dict[str, Any], work: Path, users: int, per_user: int, delay_ms: int, control: str) -> None:
    api, accounts = plan["api"], plan["accounts"][:users]
    db = work / "sec.sqlite3"
    set_mode(control, mode="ok", delay_ms=delay_ms)
    started = time.time()

    def submit(account: dict[str, Any]) -> list[tuple[int, str, str]]:
        results = []
        for n in range(per_user):  # distinct requests (different titles are not part of the key: vary the count)
            status, body, _, headers = call(api, "POST", f"/api/v1/courses/{account['course']}/quizzes",
                                            account["token"], {"document_ids": [account["document"]],
                                                               "question_count": 5 + n})
            results.append((status, (body or {}).get("id", "") if isinstance(body, dict) else "",
                            headers.get("Retry-After", "")))
        return results

    with ThreadPoolExecutor(max_workers=users) as pool:
        admitted = list(pool.map(submit, accounts))
    admission_s = time.time() - started
    statuses = Counter(s for rows in admitted for s, _, _ in rows)
    depth_samples = []
    finished: dict[str, float] = {}
    quiz_owner = {qid: n for n, rows in enumerate(admitted) for s, qid, _ in rows if qid and s == 202}
    deadline = time.time() + 900
    while time.time() < deadline:
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as connection:
            queued, running = connection.execute(
                "select sum(status='queued'), sum(status='running') from generation_jobs").fetchone()
            for qid, status in connection.execute("select id, status from quizzes"):
                if qid in quiz_owner and status != "generating" and qid not in finished:
                    finished[qid] = time.time() - started
        depth_samples.append((round(time.time() - started, 1), int(queued or 0), int(running or 0)))
        if not (queued or running):
            break
        time.sleep(1)
    order = sorted(finished.items(), key=lambda kv: kv[1])
    first_done: dict[int, float] = {}
    for qid, t in order:
        first_done.setdefault(quiz_owner[qid], round(t, 1))
    out = {"users": users, "per_user": per_user, "provider_delay_ms": delay_ms, "admission_seconds": round(admission_s, 2),
           "admission_status": dict(statuses), "max_queue_depth": max((q for _, q, _ in depth_samples), default=0),
           "drain_seconds": depth_samples[-1][0] if depth_samples else 0,
           "first_completion_by_user_s": [first_done.get(n) for n in range(users)],
           "completion_order_users": [quiz_owner[q] for q, _ in order][:40]}
    set_mode(control, mode="ok", delay_ms=0)
    print(json.dumps(out, indent=1))


# -------------------------------------------------------------------------------------------------- limiter
def limiter(plan: dict[str, Any], target: str, attempts: int) -> None:
    base = plan[target]
    account = plan["accounts"][-1]
    statuses: Counter[int] = Counter()
    for _ in range(attempts):
        status, _, _, _ = call(base, "POST", "/api/v1/auth/login", body={"email": account["email"], "password": "wrong"},
                               headers={"Origin": plan["web"]})
        statuses[status] += 1
    print(json.dumps({"target": target, "attempts": attempts, "status": dict(statuses),
                      "rejected_by_limit": statuses.get(429, 0), "reached_password_check": statuses.get(401, 0)}))


# ------------------------------------------------------------------------------------------------- provider
def provider(plan: dict[str, Any], work: Path, control: str, mode: str, delay_ms: int) -> None:
    api, account = plan["api"], plan["accounts"][0]
    stub_stats(plan, reset=True)
    set_mode(control, mode=mode, delay_ms=delay_ms, fail_every=2, retry_after=3, hang_seconds=90)
    status, body, _, _ = call(api, "POST", f"/api/v1/courses/{account['course']}/conversations", account["token"], {})
    conversation = body["id"] if status == 201 else ""
    status, body, took, headers = call(api, "POST", f"/api/v1/conversations/{conversation}/messages", account["token"],
                                       {"question": "What do mitochondria produce?"}, timeout=400)
    chat = {"status": status, "seconds": round(took, 1), "state": (body or {}).get("state") if isinstance(body, dict)
            else body, "problem": (body or {}).get("type") if isinstance(body, dict) else None,
            "retry_after": headers.get("Retry-After")}
    chat_calls = stub_stats(plan)
    stub_stats(plan, reset=True)
    status, body, _, _ = call(api, "POST", f"/api/v1/documents/{account['document']}/summary", account["token"], {})
    queued_at = time.time()
    job: dict[str, Any] = {"admission": status}
    db = work / "sec.sqlite3"
    while time.time() - queued_at < 600:
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as connection:
            row = connection.execute("select status, error_code, attempts from generation_jobs where document_id=? "
                                     "order by created_at desc limit 1", (account["document"],)).fetchone()
        if row and row[0] in ("done", "failed", "cancelled"):
            job.update(status=row[0], error_code=row[1], attempts=row[2], seconds=round(time.time() - queued_at, 1))
            break
        time.sleep(0.5)
    job["provider"] = stub_stats(plan)
    set_mode(control, mode="ok", delay_ms=0)
    print(json.dumps({"mode": mode, "chat": chat, "chat_provider": chat_calls, "summary_job": job}, indent=1))


def main() -> None:
    command, args = sys.argv[1], sys.argv[2:]
    if command == "starvation":
        starvation(load_plan(args[0]), args[1], int(args[2]), int(args[3]), float(args[4]), int(args[5]))
    elif command == "queue":
        queue(load_plan(args[0]), Path(args[1]), int(args[2]), int(args[3]), int(args[4]), args[5])
    elif command == "limiter":
        limiter(load_plan(args[0]), args[1], int(args[2]))
    elif command == "provider":
        provider(load_plan(args[0]), Path(args[1]), args[2], args[3], int(args[4]) if len(args) > 4 else 0)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
