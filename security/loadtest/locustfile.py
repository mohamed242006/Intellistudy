"""Controlled load baseline for the isolated security stack (security/stack.sh, seeded by security/seed.py).

Never point this at the development stack: the target comes from the seed plan, and ports 8000 and 3000 are refused.
Provider calls go to the deterministic test stub; the read and control flows make no provider call at all.

LOAD_PLAN      seed plan (JSON, 0600) with tokens and ids; never logged
LOAD_FLOW      "read" (A: read-heavy) or "control" (B: sign-in, course and conversation creation, status polling)
LOAD_STAGES    "name:seconds:users,..."; default warm-up, 1, 10, 25, 50, a 100-user spike (non-AI reads only), recovery
LOAD_OUT       CSV of every request: stage, name, status, milliseconds (analysed by security/loadtest/report.py)
LOAD_TARGET    "web" (through the Next.js proxy, the default) or "api" (the backend directly)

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

from locust import HttpUser, LoadTestShape, between, events, task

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
_next = itertools.count()
_stage = ["warmup"]
_lock = threading.Lock()
_out = open(os.environ.get("LOAD_OUT", "load.csv"), "w", newline="")  # noqa: SIM115 - closed on quit
_writer = csv.writer(_out)
_writer.writerow(["t", "stage", "name", "status", "ms"])


@events.request.add_listener
def _record(request_type: str, name: str, response_time: float, response_length: int, response: Any = None,
            exception: Any = None, **_: Any) -> None:
    status = getattr(response, "status_code", 0) if response is not None else 0
    with _lock:
        _writer.writerow([f"{time.time():.3f}", _stage[0], name, status if not exception else (status or "error"),
                          f"{response_time:.1f}"])


@events.quitting.add_listener
def _close(**_: Any) -> None:
    _out.close()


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
        self.number = next(_next)
        self.account = ACCOUNTS[self.number % len(ACCOUNTS)]
        self.auth = {"Authorization": f"Bearer {self.account['token']}"}

    def get(self, path: str, name: str) -> None:
        with self.client.get(path, headers=self.auth, name=name, catch_response=True) as response:
            if response.status_code == 200:
                response.success()
            else:
                response.failure(f"HTTP {response.status_code}")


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
