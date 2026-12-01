"""Capacity protection (pre-Sprint-4 performance sprint; docs/PERFORMANCE_AND_CAPACITY.md).

Token buckets, admission gates, the capacity middleware, the database-pool/thread invariant (the measured collapse),
generation and processing backpressure, fair job order, the provider's Retry-After, the job deadline, the released
connection during provider calls, the single-process guard, the metrics endpoint and the quiz-list query count.
"""

from __future__ import annotations

import asyncio
import socket
import threading
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
from pydantic import SecretStr
from sqlalchemy import event, select, update

from ai.answering.llm import LLMError
from ai.answering.models import LLMResponse
from ai.answering.models import Message as LLMMessage
from backend.app.core.capacity import Admission, Gate, TokenBucketLimiter, request_class, route_template
from backend.app.core.config import ConfigurationError
from backend.app.db.models import GenerationJob, JobStatus, ProcessingJob, Quiz, QuizSource, UsageFeature
from backend.app.main import _single_process_guard, create_app
from backend.app.providers.openai_compatible import DeepSeekProvider, retry_after_seconds
from backend.app.services.queueing import fair_next
from backend.app.services.usage import MeteredLLM
from backend.tests.helpers import make_settings
from backend.tests.m1_base import M1Case
from backend.tests.m4_base import M4Case
from backend.tests.m5_base import M5Case


class FakeMonotonic:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# ------------------------------------------------------------------------------------------------ buckets
class TokenBucketTests(unittest.TestCase):
    def test_cap_01_burst_then_refill_at_the_rate(self) -> None:
        clock = FakeMonotonic()
        bucket = TokenBucketLimiter(capacity=5, rate=2, clock=clock)
        self.assertTrue(all(bucket.take("u")[0] for _ in range(5)))  # the burst
        allowed, _left, wait = bucket.take("u")
        self.assertFalse(allowed)
        self.assertAlmostEqual(wait, 0.5)  # one token at 2 a second
        clock.now += 0.5
        self.assertTrue(bucket.take("u")[0])
        self.assertFalse(bucket.take("u")[0])
        clock.now += 100  # refill never exceeds the capacity
        self.assertEqual(sum(bucket.take("u")[0] for _ in range(10)), 5)

    def test_cap_02_keys_are_independent_and_memory_is_bounded(self) -> None:
        clock = FakeMonotonic()
        bucket = TokenBucketLimiter(capacity=1, rate=1, clock=clock, max_keys=100)
        self.assertTrue(bucket.take("a")[0])
        self.assertFalse(bucket.take("a")[0])
        self.assertTrue(bucket.take("b")[0])  # another client is not affected
        for n in range(1000):
            bucket.take(f"k{n}")
        self.assertLessEqual(len(bucket), 100)  # attacker-chosen keys cannot grow memory without bound

    def test_cap_03_reset_value_is_time_to_full(self) -> None:
        bucket = TokenBucketLimiter(capacity=10, rate=5, clock=FakeMonotonic())
        self.assertAlmostEqual(bucket.full_after(0), 2.0)
        self.assertAlmostEqual(bucket.full_after(10), 0.0)
        with self.assertRaises(ValueError):
            TokenBucketLimiter(capacity=0, rate=1)


# ------------------------------------------------------------------------------------------------- gates
class AdmissionTests(unittest.TestCase):
    def run_async(self, coroutine: Any) -> Any:
        return asyncio.run(coroutine)

    def test_cap_04_slots_waiting_handoff_and_timeout(self) -> None:
        async def scenario() -> list[Any]:
            admission = Admission({"general": 2}, max_waiting=1, wait_seconds=0.2)
            first, second = await admission.enter("general"), await admission.enter("general")
            third = asyncio.create_task(admission.enter("general"))  # waits for a slot
            await asyncio.sleep(0.01)
            fourth = await admission.enter("general")  # the waiting room (1) is full: refused at once
            admission.leave("general")  # hands the slot to the waiter
            handed = await third
            timed_out = await admission.enter("general")  # nobody leaves: refused after the wait
            gate = admission.gates["general"]
            return [first, second, fourth, handed, timed_out, gate.in_use, len(gate.waiters)]

        self.assertEqual(self.run_async(scenario()), [True, True, False, True, False, 2, 0])

    def test_cap_05_a_cancelled_waiter_releases_nothing_it_did_not_hold(self) -> None:
        async def scenario() -> tuple[int, int]:
            admission = Admission({"chat": 1}, max_waiting=5, wait_seconds=5)
            await admission.enter("chat")
            waiter = asyncio.create_task(admission.enter("chat"))
            await asyncio.sleep(0.01)
            waiter.cancel()  # the client went away while waiting
            with self.assertRaises(asyncio.CancelledError):
                await waiter
            admission.leave("chat")
            return admission.gates["chat"].in_use, len(admission.gates["chat"].waiters)

        self.assertEqual(self.run_async(scenario()), (0, 0))

    def test_cap_06_classes_and_low_cardinality_labels(self) -> None:
        cid, did = str(uuid.uuid4()), str(uuid.uuid4())
        self.assertIsNone(request_class("GET", "/api/v1/health"))
        self.assertIsNone(request_class("OPTIONS", f"/api/v1/courses/{cid}"))
        self.assertIsNone(request_class("GET", "/internal/metrics"))
        self.assertEqual(request_class("POST", f"/api/v1/conversations/{cid}/messages"), "chat")
        self.assertEqual(request_class("POST", f"/api/v1/courses/{cid}/documents"), "upload")
        self.assertEqual(request_class("GET", f"/api/v1/courses/{cid}/documents"), "general")
        self.assertEqual(route_template(f"/api/v1/documents/{did}/summary"), "/api/v1/documents/{id}/summary")
        self.assertEqual(route_template("/api/v1/courses/12345abc/topics"), "/api/v1/courses/{id}/topics")
        self.assertEqual(route_template("/etc/passwd"), "other")
        self.assertNotIn(cid, route_template(f"/api/v1/courses/{cid}"))
        gate = Gate("g", 1)
        self.assertTrue(gate.try_enter())
        self.assertFalse(gate.try_enter())


class ConfigurationTests(unittest.TestCase):
    def test_cap_07_admitted_slots_never_exceed_threads_and_threads_never_exceed_connections(self) -> None:
        with self.assertRaises(ConfigurationError):
            make_settings(api_threads=10, admission_general_slots=8, admission_chat_slots=2, admission_upload_slots=1)
        settings = make_settings(api_threads=12, admission_general_slots=8, admission_chat_slots=2,
                                 admission_upload_slots=2)
        self.assertGreaterEqual(settings.db_pool_size, settings.api_threads)
        app = create_app(settings)
        self.assertEqual(app.state.engine.pool.size(), settings.db_pool_size)
        app.state.engine.dispose()


# ------------------------------------------------------------------------------------------- middleware
class MiddlewareTests(M1Case):
    def settings_overrides(self) -> dict[str, Any]:
        return {"api_rate_limit_enabled": True, "api_rate_capacity": 3, "api_rate_per_second": 0.5,
                "api_rate_ip_capacity": 2, "api_rate_ip_per_second": 0.5, "metrics_enabled": True}

    def test_cap_08_per_user_bucket_answers_429_with_rate_headers_and_retry_after(self) -> None:
        self.app.state.capacity.users._buckets.clear()  # setUp's own requests used tokens of these buckets
        responses = [self.a.get("/api/v1/courses", headers=self.bearer(self.a_token)) for _ in range(4)]
        self.assertEqual([r.status_code for r in responses], [200, 200, 200, 429])
        ok, limited = responses[0], responses[3]
        self.assertEqual(ok.headers["ratelimit-limit"], "3")
        self.assertEqual(ok.headers["ratelimit-remaining"], "2")
        self.assertEqual(limited.headers["retry-after"], "2")  # one token at 0.5 a second
        self.assertEqual(limited.json()["type"], "about:blank#too_many_requests")
        self.assertIn("x-request-id", limited.headers)  # outer middleware still applies
        self.assertEqual(limited.headers["cache-control"], "no-store")
        # another user is not affected, and health is never limited
        self.assertEqual(self.b.get("/api/v1/courses", headers=self.bearer(self.b_token)).status_code, 200)
        self.assertTrue(all(self.a.get("/api/v1/health").status_code == 200 for _ in range(10)))

    def test_cap_09_without_a_valid_token_the_client_address_is_the_key_and_forged_headers_change_nothing(self) -> None:
        client = self.client("10.9.9.9")
        codes = [client.get("/api/v1/courses", headers={"X-Forwarded-For": f"203.0.113.{n}",
                                                         "Authorization": "Bearer forged"}).status_code
                 for n in range(3)]
        self.assertEqual(codes, [401, 401, 429])  # the peer is no trusted proxy: one bucket, whatever the header says
        other = self.client("10.9.9.10")
        self.assertEqual(other.get("/api/v1/courses").status_code, 401)  # a different address has its own bucket

    def test_cap_10_cors_preflight_is_never_limited(self) -> None:
        for _ in range(6):
            response = self.a.options("/api/v1/courses", headers={"Origin": "http://localhost:3000",
                                                                   "Access-Control-Request-Method": "GET"})
            self.assertNotEqual(response.status_code, 429)

    def test_cap_11_metrics_are_loopback_only_never_forwarded_and_carry_no_ids(self) -> None:
        self.a.get("/api/v1/courses", headers=self.bearer(self.a_token))
        self.a.get(f"/api/v1/courses/{self.a_course}", headers=self.bearer(self.a_token))
        self.assertEqual(self.client("10.0.0.50").get("/internal/metrics").status_code, 404)
        local = self.client("127.0.0.1")
        self.assertEqual(local.get("/internal/metrics", headers={"X-Forwarded-For": "1.2.3.4"}).status_code, 404)
        response = local.get("/internal/metrics")
        self.assertEqual(response.status_code, 200)
        text = response.text
        for secret in (self.a_course, self.a_id, self.a_token, "a@example.org"):
            self.assertNotIn(secret, text)
        body = response.json()
        self.assertIn("http_active_requests", body["gauges"])
        self.assertIn("generation_jobs_queued", body["gauges"])
        self.assertTrue(any(c["name"] == "http_requests_total" for c in body["counters"]))
        self.assertEqual(self.client("10.0.0.50").get("/api/v1/internal/metrics").status_code, 404)  # not an API path

    def test_cap_12_metrics_are_off_by_default(self) -> None:
        app = create_app(make_settings())
        from fastapi.testclient import TestClient

        with TestClient(app, client=("127.0.0.1", 1)) as client:
            self.assertEqual(client.get("/internal/metrics").status_code, 404)
        app.state.engine.dispose()


class AdmissionMiddlewareTests(M1Case):
    def settings_overrides(self) -> dict[str, Any]:
        return {"admission_wait_seconds": 0}

    def test_cap_13_a_full_class_answers_503_with_retry_after_before_any_work(self) -> None:
        gate = self.app.state.capacity.admission.gates["general"]
        gate.in_use = gate.slots  # every slot taken
        try:
            response = self.a.get("/api/v1/courses", headers=self.bearer(self.a_token))
        finally:
            gate.in_use = 0
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["type"], "about:blank#server_busy")
        self.assertEqual(response.headers["retry-after"], "2")
        self.assertEqual(self.a.get("/api/v1/health").status_code, 200)  # health is exempt
        self.assertEqual(self.a.get("/api/v1/courses", headers=self.bearer(self.a_token)).status_code, 200)


class PoolDeadlockRegressionTests(unittest.TestCase):
    """The measured collapse: more concurrent requests than threads, threads more than the old 15 connections.

    A real uvicorn server (not TestClient) with 8 threads and 60 concurrent clients: every request finishes with 200
    or a fast 503, none with the 30 s pool timeout (500), and the whole wave ends within seconds."""

    def test_cap_14_more_clients_than_threads_never_deadlock(self) -> None:
        import uvicorn

        settings = make_settings(api_threads=8, admission_general_slots=6, admission_chat_slots=1,
                                 admission_upload_slots=1, admission_wait_seconds=5, worker_enabled=False)
        from backend.app.db.migrate import upgrade

        upgrade(settings.database_url)
        app = create_app(settings)
        token, _ = _user_with_token(app)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.05)

            def hit(_: int) -> int:
                return httpx.get(f"http://127.0.0.1:{port}/api/v1/courses", headers={"Authorization": f"Bearer {token}"},
                                 timeout=30).status_code

            started = time.monotonic()
            with ThreadPoolExecutor(max_workers=60) as pool:
                codes = list(pool.map(hit, range(240)))
            took = time.monotonic() - started
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            app.state.engine.dispose()
        self.assertNotIn(500, codes)
        self.assertTrue(set(codes) <= {200, 503}, set(codes))
        self.assertGreater(codes.count(200), 0)
        self.assertLess(took, 20)


def _user_with_token(app: Any) -> tuple[str, str]:
    from backend.app.db.models import User

    with app.state.session_factory() as session:
        user = User(email=f"cap-{uuid.uuid4().hex[:8]}@example.org", name="Cap", password_hash="x" * 20)
        session.add(user)
        session.commit()
        return app.state.auth._tokens.issue(user.id).token, user.id


# ------------------------------------------------------------------------------------------ generation
class GenerationBackpressureTests(M5Case):
    def settings_overrides(self) -> dict[str, Any]:
        return {**super().settings_overrides(), "max_active_generation_jobs_per_user": 2,
                "max_queued_generation_jobs": 3}

    def quiz(self, count: int, client: Any = None, token: str = "", course: str = "", docs: Any = None) -> Any:
        return (client or self.a).post(f"/api/v1/courses/{course or self.a_course}/quizzes",
                                       headers=self.bearer(token or self.a_token),
                                       json={"question_count": count, "document_ids": docs or [self.doc_cells]})

    def test_cap_15_per_user_active_jobs_are_bounded_with_429_and_a_refusal_costs_no_rate_slot(self) -> None:
        self.assertEqual(self.quiz(5).status_code, 202)
        self.assertEqual(self.quiz(6).status_code, 202)
        refused = self.quiz(7)
        self.assertEqual(refused.status_code, 429)
        self.assertEqual(refused.json()["type"], "about:blank#too_many_jobs")
        self.assertEqual(refused.headers["retry-after"], "30")
        with self.db() as session:
            self.assertEqual(len(session.scalars(select(GenerationJob)).all()), 2)  # nothing created for the refusal
        self.generate()
        self.assertEqual(self.quiz(8).status_code, 202)  # finished jobs free the allowance

    def test_cap_16_a_full_global_queue_answers_503_and_reuse_of_in_flight_work_still_works(self) -> None:
        other = self.create_course(self.b_token, "B course")
        doc_b = self.deck(self.b, self.b_token, other, "b.pptx")
        self.assertEqual(self.quiz(5).status_code, 202)
        self.assertEqual(self.quiz(6).status_code, 202)
        self.assertEqual(self.quiz(5, self.b, self.b_token, other, [doc_b]).status_code, 202)  # 3 queued: full
        busy = self.quiz(6, self.b, self.b_token, other, [doc_b])
        self.assertEqual(busy.status_code, 503)
        self.assertEqual(busy.json()["type"], "about:blank#generation_busy")
        self.assertEqual(busy.headers["retry-after"], "60")
        with self.db() as session:  # the refusal created nothing
            self.assertEqual(len(session.scalars(select(GenerationJob)).all()), 3)

    def test_cap_17_jobs_run_fairly_across_users(self) -> None:
        with self.db() as session:
            now = self.clock.now()
            from datetime import timedelta

            jobs = []
            for owner, minutes in ((self.a_id, 0), (self.a_id, 1), (self.a_id, 2), (self.b_id, 3), (self.b_id, 4)):
                job = GenerationJob(owner_id=owner, course_id=self.a_course if owner == self.a_id else self.b_course,
                                    kind="quiz", status=JobStatus.QUEUED.value, created_at=now + timedelta(minutes=minutes))
                session.add(job)
                jobs.append((owner, job))
            session.commit()
            order = []
            for _ in range(5):
                job_id = session.scalar(fair_next(GenerationJob))
                owner = next(o for o, j in jobs if j.id == job_id)
                order.append("a" if owner == self.a_id else "b")
                served_at = now + timedelta(hours=len(order))  # as a runner claims it: started_at, then done
                session.execute(update(GenerationJob).where(GenerationJob.id == job_id)
                                .values(status="done", started_at=served_at))
        # FIFO would give a, a, a, b, b: B's first job now runs second, not fourth
        self.assertEqual(order, ["a", "b", "a", "b", "a"])

    def test_cap_18_the_quiz_list_uses_a_constant_number_of_queries(self) -> None:
        counts = []
        for total in (2, 12):
            with self.db() as session:
                for n in range(total - len(session.scalars(select(Quiz).where(Quiz.owner_id == self.a_id)).all())):
                    quiz = Quiz(owner_id=self.a_id, course_id=self.a_course, title=f"Q{n}", status="ready",
                                requested_count=5, question_count=5, question_types=["mcq"], generation=0)
                    session.add(quiz)
                    session.flush()
                    session.add(QuizSource(quiz_id=quiz.id, owner_id=self.a_id, document_id=self.doc_cells))
                session.commit()
            statements: list[str] = []
            listener = lambda *a: statements.append(a[2])  # noqa: E731
            event.listen(self.app.state.engine, "before_cursor_execute", listener)
            try:
                response = self.a.get(f"/api/v1/courses/{self.a_course}/quizzes", headers=self.bearer(self.a_token))
            finally:
                event.remove(self.app.state.engine, "before_cursor_execute", listener)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(response.json()["items"]), total)
            self.assertTrue(all(item["source_document_ids"] == [self.doc_cells] for item in response.json()["items"]))
            counts.append(len(statements))
        self.assertEqual(counts[0], counts[1])  # was one more query per quiz (N+1)


class ProcessingBackpressureTests(M4Case):
    def settings_overrides(self) -> dict[str, Any]:
        return {**super().settings_overrides(), "max_queued_processing_jobs": 1}

    def test_cap_19_a_full_processing_queue_answers_503_before_any_byte_is_stored(self) -> None:
        with self.db() as session:
            from backend.app.db.models import Document

            document = Document(owner_id=self.b_id, course_id=self.b_course, file_name="x.pdf", file_type="pdf",
                                size_bytes=1, sha256="0" * 64, status="queued")
            session.add(document)
            session.flush()
            session.add(ProcessingJob(owner_id=self.b_id, document_id=document.id, status=JobStatus.QUEUED.value))
            session.commit()
        response = self.a.post(f"/api/v1/courses/{self.a_course}/documents", headers=self.bearer(self.a_token),
                               files={"files": ("n.pptx", b"PK\x03\x04" + b"0" * 100)})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["type"], "about:blank#processing_busy")


# --------------------------------------------------------------------------------------- provider calls
class _Inner:
    model_name = "stub"

    def __init__(self, session: Any) -> None:
        self.session = session
        self.in_transaction: list[bool] = []

    def generate(self, messages: Any, *, temperature: float = 0.0, max_tokens: int = 700) -> LLMResponse:
        self.in_transaction.append(self.session.in_transaction())
        return LLMResponse(text="ok", model="stub", prompt_tokens=1, completion_tokens=1)


class MeteredLLMTests(M1Case):
    def test_cap_20_the_connection_is_released_during_the_provider_call_only_when_nothing_is_pending(self) -> None:
        ledger = self.app.state.ledger
        with self.db() as session:
            session.execute(select(1))  # a read transaction is open, as in a request
            inner = _Inner(session)
            llm = MeteredLLM(inner, ledger, session, self.a_id, UsageFeature.CHAT)
            llm.generate([LLMMessage("user", "q")])
            self.assertEqual(inner.in_transaction, [False])  # released while the provider answers
            from backend.app.db.models import Course

            session.add(Course(owner_id=self.a_id, name="pending", archived=False))
            llm.generate([LLMMessage("user", "q")])
            self.assertEqual(inner.in_transaction[-1], True)  # a pending change is never committed early
            session.rollback()

    def test_cap_21_no_provider_call_starts_after_the_job_deadline(self) -> None:
        with self.db() as session:
            inner = _Inner(session)
            llm = MeteredLLM(inner, self.app.state.ledger, session, self.a_id, UsageFeature.QUIZ,
                             deadline=time.monotonic() - 1)
            with self.assertRaises(LLMError):
                llm.generate([LLMMessage("user", "q")])
            self.assertEqual(inner.in_transaction, [])


class RetryAfterTests(unittest.TestCase):
    MESSAGES = [LLMMessage("user", "q")]
    OK = {"choices": [{"message": {"content": "fine"}, "finish_reason": "stop"}],
          "usage": {"prompt_tokens": 1, "completion_tokens": 1}}

    def provider(self, responses: list[httpx.Response], **kw: Any) -> tuple[DeepSeekProvider, list[float], list[Any]]:
        sleeps: list[float] = []
        seen: list[Any] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return responses.pop(0) if len(responses) > 1 else responses[0]

        provider = DeepSeekProvider(api_key=SecretStr("sk-test-0000000000"), transport=httpx.MockTransport(handler),
                                    sleep=sleeps.append, **kw)
        return provider, sleeps, seen

    def test_cap_22_a_429_retry_waits_at_least_the_providers_retry_after(self) -> None:
        provider, sleeps, seen = self.provider([httpx.Response(429, headers={"Retry-After": "7"}),
                                                httpx.Response(200, json=self.OK)], max_retries=2)
        self.assertEqual(provider.generate(self.MESSAGES).text, "fine")
        self.assertEqual(len(seen), 2)
        self.assertGreaterEqual(sleeps[0], 7)

    def test_cap_23_a_retry_after_beyond_the_cap_is_not_waited_for_and_retries_stay_bounded(self) -> None:
        provider, sleeps, seen = self.provider([httpx.Response(429, headers={"Retry-After": "120"})],
                                               max_retries=2, retry_after_cap=30)
        with self.assertRaises(LLMError):
            provider.generate(self.MESSAGES)
        self.assertEqual((len(seen), sleeps), (1, []))
        provider, sleeps, seen = self.provider([httpx.Response(503)], max_retries=2)
        with self.assertRaises(LLMError):
            provider.generate(self.MESSAGES)
        self.assertEqual(len(seen), 3)  # 1 + max_retries, never more
        self.assertTrue(all(0 < s <= 1.5 * 2 ** i for i, s in enumerate(sleeps)))  # backoff with jitter

    def test_cap_24_retry_after_parsing(self) -> None:
        self.assertEqual(retry_after_seconds("5"), 5.0)
        self.assertIsNone(retry_after_seconds(None))
        self.assertIsNone(retry_after_seconds("soon"))
        self.assertEqual(retry_after_seconds("Wed, 21 Oct 2015 07:28:00 GMT"), 0.0)  # in the past


# --------------------------------------------------------------------------------------- process guard
class ProcessGuardTests(unittest.TestCase):
    def test_cap_25_a_second_process_on_the_same_data_directory_is_refused_unless_allowed(self) -> None:
        settings = make_settings()
        first = _single_process_guard(settings)
        try:
            with self.assertRaises(ConfigurationError):
                _single_process_guard(settings)
            self.assertIsNone(_single_process_guard(make_settings(settings.data_dir.parent,
                                                                  allow_multiple_processes=True)))
        finally:
            first.close()
        again = _single_process_guard(settings)  # released at shutdown: a restart works
        again.close()


if __name__ == "__main__":
    unittest.main()
