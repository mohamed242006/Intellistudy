"""Capacity sprint completion: metrics, queue-wait deadlines and the remaining correctness tests.

Traceability (requirement -> test) is in docs/PERFORMANCE_AND_CAPACITY.md, section 13. Tests that already existed
(Sprint 1 limits and uploads, M2 job recovery, M4/M5 deduplication) are referenced there, not repeated here.
"""

from __future__ import annotations

import asyncio
import re
import threading
import time
import unittest
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select, text, update

from ai.answering.llm import LLMError
from ai.answering.models import Message as LLMMessage
from backend.app.core.capacity import TokenBucketLimiter
from backend.app.core.metrics import REGISTRY
from backend.app.core.observability import LoopLagSampler, capacity_config, instrument_engine
from backend.app.core.ratelimit import InMemoryRateLimiter, Limit, client_ip_from_scope, limit_key
from backend.app.db.models import Course, Document, GenerationJob, JobStatus, ProcessingJob, Quiz
from backend.app.db.session import create_db_engine
from backend.app.main import create_app
from backend.app.providers.openai_compatible import DeepSeekProvider
from backend.app.services.documents import QUEUE_FULL_RETRY_AFTER_SECONDS
from backend.tests import m2_fixtures as fx
from backend.tests.helpers import make_settings
from backend.tests.m1_base import M1Case
from backend.tests.m4_base import FACTS
from backend.tests.m5_base import M5Case

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-")


class Clock:
    def __init__(self) -> None:
        self.now = 500.0

    def __call__(self) -> float:
        return self.now


# ------------------------------------------------------------------------------------------- rate limits
class RateLimitCompletionTests(unittest.TestCase):
    def test_comp_01_ipv4_ipv6_and_mapped_addresses_normalise(self) -> None:
        self.assertEqual(limit_key("2001:db8:1:2:aaaa::1"), limit_key("2001:db8:1:2:bbbb::9"))  # same /64
        self.assertNotEqual(limit_key("2001:db8:1:2::1"), limit_key("2001:db8:1:3::1"))
        self.assertEqual(limit_key("2001:DB8:1:2:0:0:0:1"), limit_key("2001:db8:1:2::1"))  # formatting variants
        settings = make_settings(trusted_proxies="127.0.0.1")
        scope = {"client": ("::ffff:10.1.2.3", 1), "headers": []}
        self.assertEqual(client_ip_from_scope(scope, settings), "::ffff:10.1.2.3")
        self.assertEqual(limit_key(client_ip_from_scope(scope, settings)), "10.1.2.3")  # IPv4-mapped = the IPv4 key

    def test_comp_02_forwarded_headers_are_believed_only_from_trusted_proxies(self) -> None:
        settings = make_settings(trusted_proxies="127.0.0.1")
        forged = {"client": ("203.0.113.5", 1), "headers": [(b"x-forwarded-for", b"10.9.9.9")]}
        self.assertEqual(client_ip_from_scope(forged, settings), "203.0.113.5")
        proxied = {"client": ("127.0.0.1", 1), "headers": [(b"x-forwarded-for", b"1.1.1.1, 198.51.100.7")]}
        self.assertEqual(client_ip_from_scope(proxied, settings), "198.51.100.7")  # the last hop only
        garbage = {"client": ("127.0.0.1", 1), "headers": [(b"x-forwarded-for", b"not-an-ip")]}
        self.assertEqual(client_ip_from_scope(garbage, settings), "127.0.0.1")

    def test_comp_03_sliding_window_boundary_and_retry_after(self) -> None:
        clock = Clock()
        limiter = InMemoryRateLimiter(clock=clock)
        limit = Limit("login:ip", 5, 60)
        self.assertTrue(all(limiter.hit(limit, "k") == 0 for _ in range(5)))
        clock.now += 59.9
        self.assertAlmostEqual(limiter.hit(limit, "k"), 0.1, places=5)  # exact: until the oldest event leaves
        clock.now += 0.1
        self.assertEqual(limiter.hit(limit, "k"), 0)  # no boundary burst: one slot freed, not five

    def test_comp_04_token_bucket_refill_boundary_and_clock_rollback(self) -> None:
        clock = Clock()
        bucket = TokenBucketLimiter(capacity=2, rate=1, clock=clock)
        bucket.take("u")
        bucket.take("u")
        clock.now += 0.999
        self.assertFalse(bucket.take("u")[0])  # not yet a whole token
        clock.now += 0.001
        self.assertTrue(bucket.take("u")[0])
        clock.now -= 50  # a clock stepping back neither adds nor removes tokens
        allowed, left, _ = bucket.take("u")
        self.assertFalse(allowed)
        self.assertGreaterEqual(left, 0.0)
        clock.now += 1
        self.assertTrue(bucket.take("u")[0])

    def test_comp_05_a_restart_starts_with_empty_windows_as_documented(self) -> None:
        limit = Limit("login:ip", 1, 60)
        first = InMemoryRateLimiter(clock=Clock())
        first.hit(limit, "k")
        self.assertGreater(first.hit(limit, "k"), 0)
        self.assertEqual(InMemoryRateLimiter(clock=Clock()).hit(limit, "k"), 0)  # process-local: lost on restart

    def test_comp_06_rate_limit_rejections_are_counted_by_scope(self) -> None:
        from backend.app.core.errors import ApiError
        from backend.app.core.ratelimit import enforce

        before = REGISTRY.value("rate_limited_total", scope="login:ip")
        limiter = InMemoryRateLimiter(clock=Clock())
        limit = Limit("login:ip", 1, 60)
        enforce(limiter, limit, "k")
        with self.assertRaises(ApiError), self.assertLogs("intellistudy.security", "WARNING"):
            enforce(limiter, limit, "k")
        self.assertEqual(REGISTRY.value("rate_limited_total", scope="login:ip"), before + 1)


# -------------------------------------------------------------------------------------- database metrics
class DatabaseMetricsTests(M1Case):
    def test_comp_07_queries_transactions_pool_and_wal(self) -> None:
        queries = REGISTRY.value("db_queries_total", verb="SELECT")
        waits = REGISTRY.count("db_pool_wait_ms")
        response = self.a.get("/api/v1/courses", headers=self.bearer(self.a_token))
        self.assertEqual(response.status_code, 200)
        self.assertGreater(REGISTRY.value("db_queries_total", verb="SELECT"), queries)
        self.assertGreater(REGISTRY.count("db_pool_wait_ms"), waits)
        commits = REGISTRY.count("db_transaction_ms", outcome="commit")
        self.create_course(self.a_token, "Metrics course")
        self.assertGreater(REGISTRY.count("db_transaction_ms", outcome="commit"), commits)
        self.assertEqual(self.app.state.engine.pool.checkedout(), 0)  # every connection was returned
        with self.app.state.engine.connect() as connection:
            self.assertEqual(connection.execute(text("PRAGMA journal_mode")).scalar(), "wal")
            self.assertEqual(connection.execute(text("PRAGMA synchronous")).scalar(), 1)  # NORMAL (not lowered)
            self.assertEqual(connection.execute(text("PRAGMA busy_timeout")).scalar(), 30000)

    def test_comp_08_a_rollback_is_measured(self) -> None:
        before = REGISTRY.count("db_transaction_ms", outcome="rollback")
        with self.db() as session:
            session.execute(select(1))
            session.rollback()
        self.assertGreater(REGISTRY.count("db_transaction_ms", outcome="rollback"), before)

    def test_comp_09_pool_timeout_is_counted_and_the_connection_returns(self) -> None:
        engine = create_db_engine(self.settings.database_url, pool_size=1, pool_timeout=0.2)
        instrument_engine(engine)
        before = REGISTRY.value("db_pool_timeouts_total")
        held = engine.connect()
        try:
            from sqlalchemy.exc import TimeoutError as PoolTimeout

            with self.assertRaises(PoolTimeout):
                engine.connect()
        finally:
            held.close()
        self.assertEqual(REGISTRY.value("db_pool_timeouts_total"), before + 1)
        with engine.connect() as connection:  # returned: available again
            self.assertEqual(connection.execute(select(1)).scalar(), 1)
        engine.dispose()

    def test_comp_10_busy_errors_are_counted(self) -> None:
        engine = create_db_engine(self.settings.database_url)
        instrument_engine(engine)
        before = REGISTRY.value("db_busy_errors_total")
        writer = engine.connect()
        other = engine.connect()
        try:
            writer.exec_driver_sql("BEGIN IMMEDIATE")
            other.exec_driver_sql("PRAGMA busy_timeout=50")
            from sqlalchemy.exc import OperationalError

            with self.assertRaises(OperationalError):
                other.exec_driver_sql("BEGIN IMMEDIATE")
        finally:
            writer.exec_driver_sql("ROLLBACK")
            writer.close()
            other.close()
            engine.dispose()
        self.assertEqual(REGISTRY.value("db_busy_errors_total"), before + 1)

    def test_comp_11_concurrent_writes_all_land_without_lock_errors(self) -> None:
        busy = REGISTRY.value("db_busy_errors_total")
        errors: list[BaseException] = []

        def write(n: int) -> None:
            try:
                for i in range(10):
                    with self.db() as session:
                        session.add(Course(owner_id=self.a_id, name=f"Concurrent {n}-{i}", archived=False))
                        session.commit()
            except BaseException as exc:  # recorded, asserted below
                errors.append(exc)

        threads = [threading.Thread(target=write, args=(n,)) for n in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        with self.db() as session:
            count = session.scalar(select(func.count()).select_from(Course).where(Course.name.like("Concurrent %")))
        self.assertEqual(count, 120)
        self.assertEqual(REGISTRY.value("db_busy_errors_total"), busy)  # waited (busy_timeout), never failed

    def test_comp_12_course_pagination_is_complete_and_constant_in_queries(self) -> None:
        with self.db() as session:
            session.add_all(Course(owner_id=self.a_id, name=f"Page {n:03d}", archived=False) for n in range(120))
            session.commit()
        seen: list[str] = []
        counts = []
        for offset in range(0, 130, 50):
            before = REGISTRY.value("db_queries_total", verb="SELECT")
            page = self.a.get(f"/api/v1/courses?limit=50&offset={offset}", headers=self.bearer(self.a_token)).json()
            counts.append(REGISTRY.value("db_queries_total", verb="SELECT") - before)
            seen.extend(c["id"] for c in page["items"])
        self.assertEqual(len(seen), len(set(seen)))  # no duplicates across pages
        self.assertEqual(len(seen), 121)  # 120 + setUp's course: nothing skipped
        self.assertEqual(len(set(counts)), 1)  # the same statements per page


# --------------------------------------------------------------------------------- observability basics
class ObservabilityTests(M1Case):
    def settings_overrides(self) -> dict[str, Any]:
        return {"metrics_enabled": True}

    def test_comp_13_metrics_expose_the_configuration_fingerprint_and_no_identifiers(self) -> None:
        self.a.get(f"/api/v1/courses/{self.a_course}", headers=self.bearer(self.a_token))
        self.a.get(f"/api/v1/courses/{uuid.uuid4()}", headers=self.bearer(self.a_token))
        body = self.client("127.0.0.1").get("/internal/metrics").json()
        config = body["config"]
        self.assertEqual(config, capacity_config(self.settings))
        self.assertEqual(config["settings"]["api_threads"], 64)
        self.assertEqual(config["settings"]["admission_chat_slots"], 24)
        self.assertNotEqual(capacity_config(make_settings(admission_chat_slots=6))["fingerprint"], config["fingerprint"])
        for value in REGISTRY.label_values():
            self.assertIsNone(UUID.search(value), value)
            self.assertNotIn("@", value)
            self.assertFalse(value.startswith(("/home", "/tmp")), value)
        for gauge in ("db_pool_checked_out", "db_active_transactions", "event_loop_lag_ms_max"):
            self.assertIn(gauge, body["gauges"])

    def test_comp_14_the_loop_lag_sampler_is_one_task_records_lag_and_stops(self) -> None:
        async def scenario() -> tuple[bool, bool, int]:
            sampler = LoopLagSampler(interval=0.01)
            before = REGISTRY.count("event_loop_lag_ms")
            sampler.start()
            first = sampler._task
            sampler.start()  # a second start never creates a second task
            same = sampler._task is first
            await asyncio.sleep(0.06)
            time.sleep(0.03)  # block the loop: the next wake-up is late
            await asyncio.sleep(0.03)
            await sampler.stop()
            return same, sampler.running, REGISTRY.count("event_loop_lag_ms") - before

        same, running, observed = asyncio.run(scenario())
        self.assertTrue(same)
        self.assertFalse(running)
        self.assertGreater(observed, 2)

    def test_comp_15_shutdown_stops_the_sampler(self) -> None:
        app = create_app(make_settings(self.tmp + "/other", worker_enabled=False))
        with TestClient(app):
            self.assertTrue(app.state.loop_lag.running)
        self.assertFalse(app.state.loop_lag.running)
        app.state.engine.dispose()

    def test_comp_16_a_failing_request_releases_its_slot(self) -> None:
        @self.app.get("/api/v1/_capacity_boom")
        def boom() -> None:
            raise RuntimeError("test")

        gate = self.app.state.capacity.admission.gates["general"]
        response = self.a.get("/api/v1/_capacity_boom", headers=self.bearer(self.a_token))
        self.assertEqual(response.status_code, 500)
        self.assertEqual(gate.in_use, 0)  # released by the middleware's finally


# --------------------------------------------------------------------------------- jobs and deadlines
class JobLifecycleTests(M5Case):
    def settings_overrides(self) -> dict[str, Any]:
        return {**super().settings_overrides(), "generation_queue_max_wait_seconds": 600,
                "processing_queue_max_wait_seconds": 600}

    def queue_quiz(self) -> str:
        response = self.a.post(f"/api/v1/courses/{self.a_course}/quizzes", headers=self.bearer(self.a_token),
                               json={"question_count": 5, "document_ids": [self.doc_cells]})
        self.assertEqual(response.status_code, 202, response.text)
        return str(response.json()["id"])

    def age_jobs(self, model: Any, seconds: float) -> None:
        with self.db() as session:
            session.execute(update(model).where(model.status == JobStatus.QUEUED.value)
                            .values(created_at=self.clock.now() - timedelta(seconds=seconds)))
            session.commit()

    def test_comp_17_admitted_started_completed_with_queue_wait_and_execution(self) -> None:
        admitted = REGISTRY.value("jobs_admitted_total", kind="quiz")
        started = REGISTRY.value("jobs_started_total", kind="quiz")
        done = REGISTRY.value("jobs_finished_total", kind="quiz", outcome="completed")
        waits, runs = REGISTRY.count("job_queue_wait_ms", kind="quiz"), REGISTRY.count("job_execution_ms", kind="quiz")
        self.queue_quiz()
        self.generate()
        self.assertEqual(REGISTRY.value("jobs_admitted_total", kind="quiz"), admitted + 1)
        self.assertEqual(REGISTRY.value("jobs_started_total", kind="quiz"), started + 1)
        self.assertEqual(REGISTRY.value("jobs_finished_total", kind="quiz", outcome="completed"), done + 1)
        self.assertEqual(REGISTRY.count("job_queue_wait_ms", kind="quiz"), waits + 1)
        self.assertEqual(REGISTRY.count("job_execution_ms", kind="quiz"), runs + 1)

    def test_comp_18_a_failed_job_records_exactly_one_failed_outcome(self) -> None:
        self.use(["__error__"])  # the provider fails every call
        outcomes = {o: REGISTRY.value("jobs_finished_total", kind="quiz", outcome=o)
                    for o in ("completed", "failed", "timed_out", "cancelled")}
        self.queue_quiz()
        self.generate()
        after = {o: REGISTRY.value("jobs_finished_total", kind="quiz", outcome=o) for o in outcomes}
        self.assertEqual({o: after[o] - outcomes[o] for o in outcomes},
                         {"completed": 0, "failed": 1, "timed_out": 0, "cancelled": 0})

    def test_comp_19_a_job_past_its_deadline_times_out_and_makes_no_further_call(self) -> None:
        self.settings.generation_job_timeout_seconds = 0.0001
        timed_out = REGISTRY.value("jobs_finished_total", kind="quiz", outcome="timed_out")
        llm = self.app.state.ai._provider
        calls = len(getattr(llm, "calls", []))
        quiz_id = self.queue_quiz()
        time.sleep(0.01)
        self.generate()
        with self.db() as session:
            quiz = session.get_one(Quiz, quiz_id)
            self.assertEqual((quiz.status, quiz.error_code), ("failed", "generation_timeout"))
        self.assertEqual(REGISTRY.value("jobs_finished_total", kind="quiz", outcome="timed_out"), timed_out + 1)
        self.assertEqual(len(getattr(llm, "calls", [])), calls)  # no provider call after the deadline

    def test_comp_20_an_expired_queued_job_never_starts_and_polling_sees_queue_expired(self) -> None:
        llm = self.app.state.ai._provider
        calls = len(getattr(llm, "calls", []))
        started = REGISTRY.value("jobs_started_total", kind="quiz")
        timed_out = REGISTRY.value("jobs_finished_total", kind="quiz", outcome="timed_out")
        quiz_id = self.queue_quiz()
        self.age_jobs(GenerationJob, 601)
        self.generate()
        quiz = self.a.get(f"/api/v1/quizzes/{quiz_id}", headers=self.bearer(self.a_token)).json()
        self.assertEqual((quiz["status"], quiz["error_code"]), ("failed", "queue_expired"))
        with self.db() as session:
            job = session.scalars(select(GenerationJob).where(GenerationJob.quiz_id == quiz_id)).one()
            self.assertEqual((job.status, job.error_code, job.started_at), ("failed", "queue_expired", None))
        self.assertEqual(len(getattr(llm, "calls", [])), calls)  # never called the provider
        self.assertEqual(REGISTRY.value("jobs_started_total", kind="quiz"), started)  # never started
        self.assertEqual(REGISTRY.value("jobs_finished_total", kind="quiz", outcome="timed_out"), timed_out + 1)
        self.generate()  # a second pass changes nothing: one terminal state
        self.assertEqual(REGISTRY.value("jobs_finished_total", kind="quiz", outcome="timed_out"), timed_out + 1)
        again = self.a.post(f"/api/v1/quizzes/{quiz_id}/regenerate", headers=self.bearer(self.a_token))
        self.assertEqual(again.status_code, 202)  # a safe retry is admitted normally
        self.generate()
        self.assertEqual(self.a.get(f"/api/v1/quizzes/{quiz_id}", headers=self.bearer(self.a_token)).json()["status"],
                         "ready")

    def test_comp_21_a_job_within_its_wait_limit_runs_normally(self) -> None:
        quiz_id = self.queue_quiz()
        self.age_jobs(GenerationJob, 599)
        self.generate()
        with self.db() as session:
            self.assertEqual(session.get_one(Quiz, quiz_id).status, "ready")

    def test_comp_22_expiry_also_applies_after_a_restart(self) -> None:
        quiz_id = self.queue_quiz()
        self.age_jobs(GenerationJob, 3600)
        from backend.app.services.generation import GenerationRunner

        fresh = GenerationRunner(self.settings, self.app.state.session_factory, self.app.state.ai, self.clock,
                                 self.app.state.ledger)  # a new process's runner: only the database persists
        self.assertEqual(fresh.expire_queued(), 1)
        with self.db() as session:
            self.assertEqual(session.get_one(Quiz, quiz_id).error_code, "queue_expired")
            self.assertEqual(session.scalar(select(func.count()).select_from(GenerationJob)
                                            .where(GenerationJob.status == JobStatus.QUEUED.value)), 0)

    def test_comp_23_a_running_job_left_by_a_crash_is_requeued_not_expired(self) -> None:
        quiz_id = self.queue_quiz()
        with self.db() as session:
            session.execute(update(GenerationJob).values(status=JobStatus.RUNNING.value))
            session.commit()
        runner = self.app.state.generation_runner
        self.assertEqual(runner.recover(), 1)
        self.generate()
        with self.db() as session:
            self.assertEqual(session.get_one(Quiz, quiz_id).status, "ready")

    def test_comp_24_identical_requests_deduplicate_and_rejections_are_counted(self) -> None:
        dedup = REGISTRY.value("jobs_deduplicated_total", kind="summary")
        first = self.a.post(f"/api/v1/documents/{self.doc_cells}/summary", headers=self.bearer(self.a_token), json={})
        second = self.a.post(f"/api/v1/documents/{self.doc_cells}/summary", headers=self.bearer(self.a_token), json={})
        self.assertEqual((first.status_code, second.status_code), (202, 202))
        self.assertEqual(REGISTRY.value("jobs_deduplicated_total", kind="summary"), dedup + 1)
        with self.db() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(GenerationJob)
                                            .where(GenerationJob.document_id == self.doc_cells)), 1)
        self.settings.max_active_generation_jobs_per_user = 1
        rejected = REGISTRY.value("jobs_rejected_total", kind="quiz", reason="user_cap")
        refused = self.a.post(f"/api/v1/courses/{self.a_course}/quizzes", headers=self.bearer(self.a_token),
                              json={"question_count": 5, "document_ids": [self.doc_cells]})
        self.assertEqual(refused.status_code, 429)
        self.assertEqual(REGISTRY.value("jobs_rejected_total", kind="quiz", reason="user_cap"), rejected + 1)

    def test_comp_25_one_noisy_user_cannot_delay_another_users_first_job(self) -> None:
        self.settings.max_active_generation_jobs_per_user = 10
        noisy = [self.queue_quiz() for _ in range(4)]
        other_course = self.create_course(self.b_token, "B course")
        doc_b = self.deck(self.b, self.b_token, other_course, "b.pptx", [FACTS[1]])
        late = self.b.post(f"/api/v1/courses/{other_course}/quizzes", headers=self.bearer(self.b_token),
                           json={"question_count": 5, "document_ids": [doc_b]}).json()["id"]
        runner = self.app.state.generation_runner
        finished: list[str] = []
        for _ in range(5):
            runner.run_next()
            with self.db() as session:
                for quiz_id in [*noisy, late]:
                    if session.get_one(Quiz, quiz_id).status != "generating" and quiz_id not in finished:
                        finished.append(quiz_id)
        self.assertLessEqual(finished.index(late), 1)  # B's only job runs first or second, not fifth


class ProcessingLifecycleTests(M5Case):
    def settings_overrides(self) -> dict[str, Any]:
        return {**super().settings_overrides(), "processing_queue_max_wait_seconds": 600}

    def test_comp_26_an_expired_processing_job_fails_the_document_retryably(self) -> None:
        response = self.upload(self.a, self.a_token, self.a_course, ("late.pptx", self.pptx_bytes([FACTS[2]])))
        self.assertEqual(response.status_code, 202, response.text)
        document_id = response.json()["documents"][0]["id"]
        with self.db() as session:
            session.execute(update(ProcessingJob).where(ProcessingJob.document_id == document_id)
                            .values(created_at=self.clock.now() - timedelta(seconds=601)))
            session.commit()
        timed_out = REGISTRY.value("jobs_finished_total", kind="processing", outcome="timed_out")
        self.app.state.jobs.run_pending()
        document = self.a.get(f"/api/v1/documents/{document_id}", headers=self.bearer(self.a_token)).json()
        self.assertEqual((document["status"], document["error_code"]), ("failed", "queue_expired"))
        self.assertEqual(REGISTRY.value("jobs_finished_total", kind="processing", outcome="timed_out"), timed_out + 1)
        retry = self.a.post(f"/api/v1/documents/{document_id}/retry", headers=self.bearer(self.a_token))
        self.assertEqual(retry.status_code, 202, retry.text)  # queued again
        self.app.state.jobs.run_pending()
        with self.db() as session:
            self.assertEqual(session.get_one(Document, document_id).status, "ready")

    def pptx_bytes(self, texts: list[str]) -> bytes:
        from backend.tests.m4_base import pptx_slides

        return pptx_slides(texts)


# ------------------------------------------------------------------------------------------- uploads
class UploadAdmissionTests(M5Case):
    def test_comp_27_unauthenticated_uploads_are_refused_before_any_byte_is_stored(self) -> None:
        response = self.client("10.0.0.77").post(f"/api/v1/courses/{self.a_course}/documents",
                                                 files={"files": ("x.pdf", b"%PDF-1.4" + b"0" * 1000)})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.incoming_files(), [])

    def test_comp_28_a_full_upload_class_answers_503_and_a_failed_upload_releases_its_slot(self) -> None:
        gate = self.app.state.capacity.admission.gates["upload"]
        self.app.state.capacity.admission.wait_seconds = 0
        gate.in_use = gate.slots
        try:
            busy = self.upload(self.a, self.a_token, self.a_course, ("n.pdf", b"%PDF-1.4 x"))
        finally:
            gate.in_use = 0
        self.assertEqual(busy.status_code, 503)
        self.assertEqual(busy.json()["type"], "about:blank#server_busy")
        rejected = self.upload(self.a, self.a_token, self.a_course, ("bad.pdf", b"not a pdf at all"))
        self.assertEqual(rejected.status_code, 422)
        self.assertEqual(gate.in_use, 0)
        self.assertEqual(self.incoming_files(), [])  # no temporary file left behind


class QueueFullTests(M5Case):
    """The per-user processing cap (5 active documents) answers 429 queue_full with one valid Retry-After (contract
    section 9a: exceeding a limit returns 429 with Retry-After), at all three places it is checked."""

    def fill_queue(self, count: int = 5) -> list[dict[str, Any]]:
        return [self.upload_ok(self.a, self.a_token, self.a_course, (f"q{i}.pdf", fx.pdf_bytes(text=f"queue {i} " * 30)))[0]
                for i in range(count)]

    def a_documents(self) -> int:
        with self.app.state.session_factory() as session:
            return int(session.scalar(select(func.count()).select_from(Document).where(Document.course_id == self.a_course)) or 0)

    def assert_queue_full(self, response: Any) -> None:
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["type"], "about:blank#queue_full")  # the body is unchanged
        values = response.headers.get_list("retry-after")
        self.assertEqual(len(values), 1, values)  # one value, never two conflicting ones
        self.assertRegex(values[0], r"^\d+$")  # RFC 9110 delay-seconds
        self.assertEqual(int(values[0]), QUEUE_FULL_RETRY_AFTER_SECONDS)

    def test_comp_32_a_full_user_queue_answers_429_with_retry_after_and_stores_nothing(self) -> None:
        self.fill_queue()
        before = self.a_documents()
        response = self.upload(self.a, self.a_token, self.a_course, ("six.pdf", fx.pdf_bytes(text="six " * 30)))
        self.assert_queue_full(response)
        self.assertEqual(self.a_documents(), before)  # nothing admitted
        self.assertEqual(self.incoming_files(), [])  # and no byte stored
        other = self.upload(self.b, self.b_token, self.b_course, ("b.pdf", fx.pdf_bytes(text="bee " * 30)))
        self.assertEqual(other.status_code, 202)  # another user is counted independently

    def test_comp_33_a_multi_file_upload_over_the_cap_is_refused_whole_with_retry_after(self) -> None:
        self.fill_queue(4)
        before = self.a_documents()
        response = self.upload(self.a, self.a_token, self.a_course, ("m1.pdf", fx.pdf_bytes(text="m one " * 30)),
                                ("m2.pdf", fx.pdf_bytes(text="m two " * 30)))
        self.assert_queue_full(response)  # 4 active + 2 new > 5, checked after the bytes arrive
        self.assertEqual(self.a_documents(), before)
        self.assertEqual(self.incoming_files(), [])

    def test_comp_34_a_retry_over_the_cap_answers_429_with_retry_after_and_leaves_the_document_failed(self) -> None:
        documents = self.fill_queue()
        failed_id = documents[0]["id"]
        with self.app.state.session_factory() as session:
            session.execute(update(Document).where(Document.id == failed_id).values(status="failed"))
            session.execute(update(ProcessingJob).where(ProcessingJob.document_id == failed_id).values(status="failed"))
            session.commit()
        self.upload_ok(self.a, self.a_token, self.a_course, ("q5.pdf", fx.pdf_bytes(text="queue 5 " * 30)))  # 5 active again
        response = self.a.post(f"/api/v1/documents/{failed_id}/retry", headers=self.bearer(self.a_token))
        self.assert_queue_full(response)
        with self.app.state.session_factory() as session:
            self.assertEqual(session.get_one(Document, failed_id).status, "failed")  # not requeued

    def test_comp_35_every_429_in_the_backend_sets_retry_after(self) -> None:
        """Static check: each `ApiError(429, ...)` in the application passes a Retry-After header (or is built by a
        helper that does), so a new limit cannot silently drop it."""
        root = Path(__file__).resolve().parents[1] / "app"
        offenders = []
        for path in root.rglob("*.py"):
            source = path.read_text()
            for match in re.finditer(r"ApiError\(\s*429\b", source):
                call = source[match.start():source.find(")\n", match.start()) + 1]
                if "Retry-After" not in call:
                    offenders.append(f"{path.relative_to(root)}:{source.count(chr(10), 0, match.start()) + 1}")
        self.assertEqual(offenders, [])


# ------------------------------------------------------------------------------------ provider timeouts
class ProviderTimeoutTests(unittest.TestCase):
    MESSAGES = [LLMMessage("user", "q")]

    def provider(self, error: Exception) -> tuple[DeepSeekProvider, list[Any], list[float]]:
        seen: list[Any] = []
        sleeps: list[float] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            raise error

        provider = DeepSeekProvider(api_key=SecretStr("sk-test-0000000000"), transport=httpx.MockTransport(handler),
                                    sleep=sleeps.append, max_retries=2)
        return provider, seen, sleeps

    def test_comp_29_connect_and_read_timeouts_retry_a_bounded_number_of_times(self) -> None:
        for error in (httpx.ConnectTimeout("connect"), httpx.ReadTimeout("read")):
            with self.subTest(error=type(error).__name__):
                provider, seen, sleeps = self.provider(error)
                with self.assertRaises(LLMError) as raised, self.assertLogs("backend.app.providers", "WARNING"):
                    provider.generate(self.MESSAGES)
                self.assertTrue(raised.exception.retryable)
                self.assertEqual(len(seen), 3)  # 1 + max_retries, never more (no retry storm)
                self.assertEqual(len(sleeps), 2)
                self.assertTrue(all(0.5 * 2 ** i <= s <= 1.5 * 2 ** i for i, s in enumerate(sleeps)))  # jitter

    def test_comp_30_a_permanent_error_is_never_retried(self) -> None:
        seen: list[Any] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(400, json={"error": "bad"})

        provider = DeepSeekProvider(api_key=SecretStr("sk-test-0000000000"), transport=httpx.MockTransport(handler),
                                    sleep=lambda _: None, max_retries=2)
        with self.assertRaises(LLMError), self.assertLogs("backend.app.providers", "WARNING"):
            provider.generate(self.MESSAGES)
        self.assertEqual(len(seen), 1)


class MetricsVocabularyTests(unittest.TestCase):
    def test_comp_31_unknown_job_kinds_and_outcomes_collapse_to_fixed_labels(self) -> None:
        from backend.app.core.metrics import job_event

        job_event("finished", "user-supplied-kind", outcome="weird")
        self.assertGreaterEqual(REGISTRY.value("jobs_finished_total", kind="other", outcome="failed"), 1)
        self.assertNotIn("user-supplied-kind", REGISTRY.label_values())


if __name__ == "__main__":
    unittest.main()
