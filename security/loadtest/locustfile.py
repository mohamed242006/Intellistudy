"""Controlled load baseline for the isolated security stack (security/stack.sh, seeded by security/seed.py).

Never point this at the development stack: the target comes from the seed plan, and ports 8000 and 3000 are refused.
Provider calls go to the deterministic test stub; the read and control flows make no provider call at all.

LOAD_PLAN      seed plan (JSON, 0600) with tokens and ids; never logged
LOAD_FLOW      "read" (A: read-heavy) or "control" (B: sign-in, course and conversation creation, status polling)
LOAD_STAGES    "name:seconds:users,..."; default warm-up, 1, 10, 25, 50, a 100-user spike (non-AI reads only), recovery
LOAD_OUT       CSV of every request: stage, name, status, milliseconds (analysed by security/loadtest/report.py)
LOAD_TARGET    "web" (through the Next.js proxy, the default) or "api" (the backend directly)
LOAD_THINK     multiplier for think time (default 1; 0 = no think time, for stress and breakpoint runs)

Flows added by the pre-Sprint-4 performance sprint (docs/PERFORMANCE_AND_CAPACITY.md):
  "student"  B: a typical student's reads, every request named "<class>: METHOD path" (read-cheap, read-db)
  "active"   C: quiz-status polling at the frontend's 2 s, periodic attempt + answers + submit (within attempt limits),
             mastery refresh after a submit, and a chat question now and then (mocked provider)

Run: locust -f security/loadtest/locustfile.py --headless --host http://127.0.0.1:3200 (the host is checked against
the plan).
"""

from __future__ import annotations

import csv
import itertools
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from locust import HttpUser, LoadTestShape, between, constant, events, task

PLAN = json.loads(Path(os.environ["LOAD_PLAN"]).read_text())
TARGET = PLAN["web"] if os.environ.get("LOAD_TARGET", "web") == "web" else PLAN["api"]
if any(port in TARGET for port in (":8000", ":3000")) or not TARGET.startswith("http://127.0.0.1:"):
    raise SystemExit("locustfile: refusing a non-isolated target")
ACCOUNTS = PLAN["accounts"]
PASSWORD = Path(os.environ["LOAD_PLAN"]).with_suffix(".pw").read_text()
STAGES = [(name, float(seconds), int(users)) for name, seconds, users in
          (part.split(":") for part in os.environ.get(
              "LOAD_STAGES", "warmup:30:1,u1:60:1,u10:60:10,u25:60:25,u50:60:50,spike100:30:100,recovery:60:1"
          ).split(","))]
THINK = float(os.environ.get("LOAD_THINK", "1"))
_next = itertools.count()
_stage = ["warmup"]
_lock = threading.Lock()
# With --processes N every worker is its own process: each writes LOAD_OUT.<pid> (report.py merges them), and the stage
# comes from the wall clock since LOAD_START (epoch seconds, set by the launcher), because only the master runs the shape.
# Locust forks its workers after importing this file, so the output file is opened lazily, once per process.
START = float(os.environ.get("LOAD_START", "0"))
_files: dict[int, Any] = {}


def _writer_for_process() -> Any:
    pid = os.getpid()
    if pid not in _files:
        path = os.environ.get("LOAD_OUT", "load.csv") + (f".{pid}" if START else "")
        handle = open(path, "w", newline="", buffering=1)  # noqa: SIM115 - line-buffered, closed on quit
        writer = csv.writer(handle)
        writer.writerow(["t", "stage", "name", "status", "ms"])
        _files[pid] = (handle, writer)
    return _files[pid][1]


def stage_at(now: float) -> str:
    if not START:
        return _stage[0]
    elapsed = now - START
    for name, seconds, _users in STAGES:
        if elapsed < seconds:
            return name
        elapsed -= seconds
    return STAGES[-1][0]


@events.request.add_listener
def _record(request_type: str, name: str, response_time: float, response_length: int, response: Any = None,
            exception: Any = None, **_: Any) -> None:
    status = getattr(response, "status_code", 0) if response is not None else 0
    now = time.time()
    with _lock:
        _writer_for_process().writerow([f"{now:.3f}", stage_at(now), name,
                                        status if not exception else (status or "error"), f"{response_time:.1f}"])


@events.quitting.add_listener
def _close(**_: Any) -> None:
    handle = _files.pop(os.getpid(), (None, None))[0]
    if handle is not None:
        handle.close()


class StagedShape(LoadTestShape):
    """Fixed stages; the stage name is recorded with each request so percentiles are computed per stage."""

    def tick(self) -> tuple[int, float] | None:
        elapsed = self.get_run_time()
        for name, seconds, users in STAGES:
            if elapsed < seconds:
                _stage[0] = name
                return users, 100  # start or stop the whole stage at once (also when scaling down)
            elapsed -= seconds
        return None


class Account(HttpUser):
    abstract = True
    host = TARGET

    def on_start(self) -> None:
        # with --processes, every worker numbers its users from 0: offset by the worker index, so users of different
        # workers get different accounts (and so different per-user buckets)
        runner = getattr(self.environment, "runner", None)
        offset = 1000 * int(getattr(runner, "worker_index", 0) or 0)
        self.number = offset + next(_next)
        self.account = ACCOUNTS[self.number % len(ACCOUNTS)]
        self.auth = {"Authorization": f"Bearer {self.account['token']}"}

    def get(self, path: str, name: str) -> None:
        with self.client.get(path, headers=self.auth, name=name, catch_response=True) as response:
            if response.status_code == 200:
                response.success()
            else:
                response.failure(f"HTTP {response.status_code}")
                if response.status_code == 401:
                    self.reload_token()

    def reload_token(self) -> None:
        """Access tokens live 30 minutes (JWT-04): security/remint.py re-issues them into the plan; pick them up."""
        try:
            accounts = json.loads(Path(os.environ["LOAD_PLAN"]).read_text())["accounts"]
        except (OSError, ValueError, KeyError):
            return
        fresh = next((a for a in accounts if a["user"] == self.account["user"]), None)
        if fresh:
            self.account = fresh
            self.auth = {"Authorization": f"Bearer {fresh['token']}"}


class ReadUser(Account):
    """A: what a student's browser fetches while studying. No provider call."""

    wait_time = between(0.2, 0.6)
    weight = 1 if os.environ.get("LOAD_FLOW", "read") == "read" else 0

    @task(1)
    def health(self) -> None:
        self.get("/api/v1/health", "GET /health")

    @task(2)
    def courses(self) -> None:
        self.get("/api/v1/courses", "GET /courses")

    @task(2)
    def documents(self) -> None:
        self.get(f"/api/v1/courses/{self.account['course']}/documents", "GET /courses/{id}/documents")

    @task(2)
    def document(self) -> None:
        self.get(f"/api/v1/documents/{self.account['document']}", "GET /documents/{id}")

    @task(2)
    def summary(self) -> None:
        self.get(f"/api/v1/documents/{self.account['document']}/summary", "GET /documents/{id}/summary")

    @task(2)
    def quiz(self) -> None:
        self.get(f"/api/v1/quizzes/{self.account['quiz']}", "GET /quizzes/{id}")

    @task(2)
    def review(self) -> None:
        self.get(f"/api/v1/attempts/{self.account['attempt']}/results", "GET /attempts/{id}/results")

    @task(1)
    def me(self) -> None:
        self.get("/api/v1/auth/me", "GET /auth/me")


class ControlUser(Account):
    """B: sign-in, course and conversation creation within their limits, and document-status polling.

    Each simulated user sends its own X-Forwarded-For, the way distinct browsers reach the backend through a trusted
    edge proxy; the backend uses it only because the Next.js server (127.0.0.1) is a trusted proxy (S1-01)."""

    wait_time = between(1.0, 2.0)
    weight = 1 if os.environ.get("LOAD_FLOW") == "control" else 0

    def on_start(self) -> None:
        super().on_start()
        self.forwarded = {"X-Forwarded-For": f"198.18.{self.number // 250}.{self.number % 250 + 1}"}
        self.created = 0
        self.login()

    def login(self) -> None:
        self.signed_in = time.monotonic()
        with self.client.post("/api/v1/auth/login", json={"email": self.account["email"], "password": PASSWORD},
                              headers={**self.forwarded, "Origin": PLAN["web"]}, name="POST /auth/login",
                              catch_response=True) as response:
            if response.status_code == 200:
                self.auth = {"Authorization": f"Bearer {response.json()['access_token']}"}
                response.success()
            else:
                response.failure(f"HTTP {response.status_code}")

    @task(1)
    def sign_in_again(self) -> None:
        if time.monotonic() - self.signed_in >= 30:  # stay under login:account (5 a minute)
            self.login()

    @task(1)
    def create_course(self) -> None:
        if self.created >= 20:  # stay under course:create (30 an hour) whatever the run length
            return
        self.created += 1
        with self.client.post("/api/v1/courses", json={"name": f"Load {self.number}-{self.created}"},
                              headers=self.auth, name="POST /courses", catch_response=True) as response:
            response.success() if response.status_code == 201 else response.failure(f"HTTP {response.status_code}")

    @task(1)
    def create_conversation(self) -> None:
        with self.client.post(f"/api/v1/courses/{self.account['course']}/conversations", json={},
                              headers=self.auth, name="POST /courses/{id}/conversations",
                              catch_response=True) as response:
            response.success() if response.status_code == 201 else response.failure(f"HTTP {response.status_code}")

    @task(4)
    def poll_status(self) -> None:
        self.get(f"/api/v1/documents/{self.account['document']}", "GET /documents/{id} (poll)")


def think(low: float, high: float) -> Any:
    return between(low * THINK, high * THINK) if THINK > 0 else constant(0)


class StudentUser(Account):
    """B: what a student's browser reads across the workspace, quizzes, mastery and chat history. No provider call."""

    wait_time = think(0.5, 2.0)
    weight = 1 if os.environ.get("LOAD_FLOW") == "student" else 0

    @task(3)
    def courses(self) -> None:
        self.get("/api/v1/courses", "read-cheap: GET /courses")

    @task(1)
    def me(self) -> None:
        self.get("/api/v1/auth/me", "read-cheap: GET /auth/me")

    @task(3)
    def documents(self) -> None:
        self.get(f"/api/v1/courses/{self.account['course']}/documents?limit=100", "read-db: GET /courses/{id}/documents")

    @task(2)
    def summary(self) -> None:
        self.get(f"/api/v1/documents/{self.account['document']}/summary", "read-db: GET /documents/{id}/summary")

    @task(2)
    def quizzes(self) -> None:
        self.get(f"/api/v1/courses/{self.account['course']}/quizzes?limit=50", "read-db: GET /courses/{id}/quizzes")

    @task(2)
    def quiz(self) -> None:
        self.get(f"/api/v1/quizzes/{self.account['quiz']}", "read-db: GET /quizzes/{id}")

    @task(1)
    def review(self) -> None:
        self.get(f"/api/v1/attempts/{self.account['attempt']}/results", "read-db: GET /attempts/{id}/results")

    @task(2)
    def mastery(self) -> None:
        self.get(f"/api/v1/courses/{self.account['course']}/mastery", "read-db: GET /courses/{id}/mastery")

    @task(1)
    def topics(self) -> None:
        self.get(f"/api/v1/courses/{self.account['course']}/topics", "read-db: GET /courses/{id}/topics")

    @task(1)
    def plan(self) -> None:
        self.get(f"/api/v1/courses/{self.account['course']}/practice/plan", "read-db: GET /practice/plan")

    @task(1)
    def conversations(self) -> None:
        self.get(f"/api/v1/courses/{self.account['course']}/conversations?limit=50",
                 "read-db: GET /courses/{id}/conversations")


class ActiveUser(Account):
    """C: polling, a quiz taken and submitted now and then, mastery refresh, and an occasional chat question."""

    wait_time = think(1.0, 3.0)
    weight = 1 if os.environ.get("LOAD_FLOW") == "active" else 0

    def on_start(self) -> None:
        super().on_start()
        self.last_attempt = time.monotonic() - 60 * (self.number % 5)  # stagger the first attempts
        self.last_chat = time.monotonic() - 30 * (self.number % 4)
        self.conversation = ""

    def send(self, method: str, path: str, name: str, ok: tuple[int, ...], body: Any = None) -> Any:
        with self.client.request(method, path, json=body, headers=self.auth, name=name,
                                 catch_response=True) as response:
            if response.status_code in ok:
                response.success()
                return response.json() if response.content else None
            response.failure(f"HTTP {response.status_code}")
            if response.status_code == 401:
                self.reload_token()
            return None

    @task(6)
    def poll(self) -> None:  # the frontend polls a generating quiz every 2 s; here: the ready quiz's status
        self.get(f"/api/v1/quizzes/{self.account['quiz']}", "poll: GET /quizzes/{id}")

    @task(2)
    def poll_document(self) -> None:
        self.get(f"/api/v1/documents/{self.account['document']}", "poll: GET /documents/{id}")

    @task(1)
    def take_quiz(self) -> None:
        if time.monotonic() - self.last_attempt < 150:  # attempt:start and attempt:submit are 30 an hour per user
            return
        self.last_attempt = time.monotonic()
        attempt = self.send("POST", f"/api/v1/quizzes/{self.account['quiz']}/attempts", "write: POST /attempts",
                            (200, 201))
        if not attempt:
            return
        for question in attempt["questions"]:
            answer = {"choice": 0} if question["type"] == "mcq" else {"value": True}
            self.send("PUT", f"/api/v1/attempts/{attempt['id']}/answers/{question['id']}", "write: PUT /answers",
                      (200,), answer)
        self.send("POST", f"/api/v1/attempts/{attempt['id']}/submit", "write: POST /submit", (200,))
        self.get(f"/api/v1/courses/{self.account['course']}/mastery", "read-db: GET /courses/{id}/mastery")

    @task(1)
    def chat(self) -> None:
        if time.monotonic() - self.last_chat < 60:  # well under chat:user (20 a minute) and the daily token budget
            return
        self.last_chat = time.monotonic()
        if not self.conversation:
            created = self.send("POST", f"/api/v1/courses/{self.account['course']}/conversations",
                                "write: POST /conversations", (201,), {})
            self.conversation = created["id"] if created else ""
        if self.conversation:
            self.send("POST", f"/api/v1/conversations/{self.conversation}/messages", "chat: POST /messages",
                      (200, 201), {"question": "What do mitochondria produce?"})


# ------------------------------------------------------------------------------- per-class spike flows
# Each flow exercises one workload class for the spike and capacity runs (docs/PERFORMANCE_AND_CAPACITY.md §9).
# Expected limiter answers (429 rate_limited / too_many_requests / too_many_jobs / queue_full, 503 *_busy) are
# recorded as their status codes; report.py separates them from unexpected errors.

EXPECTED = (200, 201, 202, 204, 401, 409, 422, 429, 503)


class FlowUser(Account):
    abstract = True

    def on_start(self) -> None:
        super().on_start()
        # one client address per simulated user, believed only because the load reaches the backend through a
        # trusted loopback proxy (S1-01); the backend's per-address limits then apply per user, as for real browsers
        self.forwarded = {"X-Forwarded-For": f"198.18.{self.number // 250 % 250}.{self.number % 250 + 1}"}

    def call(self, method: str, path: str, name: str, body: Any = None, files: Any = None, auth: bool = True) -> Any:
        headers = {**self.forwarded, **(self.auth if auth else {}), "Origin": PLAN["web"]}
        with self.client.request(method, path, json=body, files=files, headers=headers, name=name,
                                 catch_response=True) as response:
            if response.status_code in EXPECTED:
                response.success()
            else:
                response.failure(f"HTTP {response.status_code}")
            if response.status_code == 401 and auth:
                self.reload_token()
            try:
                return response.json() if response.content else None
            except ValueError:
                return None


class LoginUser(FlowUser):
    """Valid logins, and wrong passwords on one account in five (lockout and the account limit apply)."""

    wait_time = think(0.5, 1.5)
    weight = 1 if os.environ.get("LOAD_FLOW") == "login" else 0

    @task(4)
    def valid(self) -> None:
        self.call("POST", "/api/v1/auth/login", "login: valid", {"email": self.account["email"], "password": PASSWORD},
                  auth=False)

    @task(1)
    def invalid(self) -> None:
        self.call("POST", "/api/v1/auth/login", "login: invalid", {"email": self.account["email"], "password": "wrong"},
                  auth=False)

    @task(1)
    def unknown(self) -> None:  # same answer as a wrong password: no account enumeration
        self.call("POST", "/api/v1/auth/login", "login: unknown",
                  {"email": f"nobody-{self.number}@example.org", "password": "wrong"}, auth=False)


_SMALL_PDF: list[bytes] = []


def small_pdf() -> bytes:
    """A small valid PDF (LOAD_PDF: made once with the backend environment, e.g. by security/loadtest/spike.sh)."""
    if not _SMALL_PDF:
        _SMALL_PDF.append(Path(os.environ["LOAD_PDF"]).read_bytes())
    return _SMALL_PDF[0]


class UploadUser(FlowUser):
    """Small valid PDFs (a few KiB, never 100 MiB), and uploads without a token."""

    wait_time = think(1.0, 3.0)
    weight = 1 if os.environ.get("LOAD_FLOW") == "upload" else 0

    @task(4)
    def upload(self) -> None:
        self.call("POST", f"/api/v1/courses/{self.account['course']}/documents", "upload: small pdf",
                  files={"files": (f"s-{self.number}-{time.time():.3f}.pdf", small_pdf(), "application/pdf")})

    @task(1)
    def anonymous(self) -> None:
        self.call("POST", f"/api/v1/courses/{self.account['course']}/documents", "upload: no token",
                  files={"files": ("x.pdf", small_pdf(), "application/pdf")}, auth=False)


class WriteUser(FlowUser):
    """Course and conversation creation, and a quiz attempt answered and submitted."""

    wait_time = think(0.5, 1.5)
    weight = 1 if os.environ.get("LOAD_FLOW") == "writes" else 0

    @task(2)
    def course(self) -> None:
        self.call("POST", "/api/v1/courses", "write: course", {"name": f"Spike {self.number} {time.time():.3f}"})

    @task(2)
    def conversation(self) -> None:
        self.call("POST", f"/api/v1/courses/{self.account['course']}/conversations", "write: conversation", {})

    @task(1)
    def submit(self) -> None:
        attempt = self.call("POST", f"/api/v1/quizzes/{self.account['quiz']}/attempts", "write: attempt")
        if not attempt or "questions" not in attempt:
            return
        for question in attempt["questions"]:
            answer = {"choice": 0} if question["type"] == "mcq" else {"value": True}
            self.call("PUT", f"/api/v1/attempts/{attempt['id']}/answers/{question['id']}", "write: answer", answer)
        self.call("POST", f"/api/v1/attempts/{attempt['id']}/submit", "write: submit")


class AdmissionUser(FlowUser):
    """Generation admission: summaries (identical duplicates), quizzes, combined summaries and chat questions.
    User 0 is the noisy one: it sends four times as often as the others."""

    weight = 1 if os.environ.get("LOAD_FLOW") == "admission" else 0

    def wait_time(self) -> float:  # type: ignore[override]
        base = (0.5 + (self.number * 7919 % 100) / 100) * THINK
        return base / 4 if self.number == 0 else base

    @task(3)
    def summary(self) -> None:  # a regeneration: identical while in flight, deduplicated
        self.call("POST", f"/api/v1/documents/{self.account['document']}/summary", "admit: summary",
                  {"regenerate": True})

    @task(2)
    def quiz(self) -> None:
        self.call("POST", f"/api/v1/courses/{self.account['course']}/quizzes", "admit: quiz",
                  {"document_ids": [self.account["document"]], "question_count": 5})

    @task(1)
    def combined(self) -> None:
        self.call("POST", f"/api/v1/courses/{self.account['course']}/summaries", "admit: combined summary",
                  {"document_ids": [self.account["document"]]})

    @task(2)
    def chat(self) -> None:
        if not getattr(self, "conversation", ""):
            created = self.call("POST", f"/api/v1/courses/{self.account['course']}/conversations",
                                "admit: conversation", {})
            self.conversation = (created or {}).get("id", "")
        if self.conversation:
            self.call("POST", f"/api/v1/conversations/{self.conversation}/messages", "admit: chat",
                      {"question": "What do mitochondria produce?"})


class PollUser(FlowUser):
    """Status polling: the frontend's 2 s interval (LOAD_THINK=1) or abusive no-think polling (LOAD_THINK=0)."""

    weight = 1 if os.environ.get("LOAD_FLOW") == "poll" else 0

    def wait_time(self) -> float:  # type: ignore[override]
        return 2.0 * THINK

    @task
    def poll(self) -> None:
        self.call("GET", f"/api/v1/quizzes/{self.account['quiz']}", "poll: quiz status")
