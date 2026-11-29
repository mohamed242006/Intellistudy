"""Sprint 1 (S1-05): atomic deduplication of generation jobs (docs/SPRINT1_SECURITY_REPORT.md).

Before the fix, the "no active job" check and the insert were separate steps, so concurrent identical requests could
both pass the check and queue two jobs: two generations and two sets of provider calls. These tests make two real
concurrent requests pass the check together (a barrier inside the check), and then require exactly one active job,
the same result for both callers, and one generation's worth of provider calls. Migration 0009 is tested against a
database that already holds duplicate active jobs.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest import mock

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError

from backend.app.db.models import (
    CourseSummary,
    CourseSummarySource,
    CourseSummaryStatus,
    GenerationJob,
    GenerationKind,
    JobStatus,
    Quiz,
)
from backend.app.services.generation import ACTIVE, GenerationService
from backend.tests.test_g6_course_summaries import CourseSummaryCase, _migrate_to, _revision


def racing(method: str, parties: int = 2) -> Any:
    """Patch ``GenerationService.<method>`` so the first ``parties`` calls all return before any caller continues:
    every concurrent request sees "nothing in flight", exactly the losing interleaving of the old check-then-insert."""
    original: Callable[..., Any] = getattr(GenerationService, method)
    barrier = threading.Barrier(parties, timeout=20)
    lock = threading.Lock()
    calls = [0]

    def wrapper(self: GenerationService, *args: Any, **kwargs: Any) -> Any:
        result = original(self, *args, **kwargs)
        with lock:
            calls[0] += 1
            wait = calls[0] <= parties
        if wait:
            barrier.wait()
        return result

    return mock.patch.object(GenerationService, method, wrapper)


def together(*requests: Callable[[], Any]) -> list[Any]:
    """Run the requests at the same time, from separate threads."""
    with ThreadPoolExecutor(max_workers=len(requests)) as pool:
        return [f.result(timeout=60) for f in [pool.submit(r) for r in requests]]


class DedupCase(CourseSummaryCase):
    def together(self, *requests: Callable[[], Any]) -> list[Any]:
        return together(*requests)

    def active(self, *where: Any) -> int:
        return self.count(GenerationJob, GenerationJob.status.in_(ACTIVE), *where)


class AtomicDeduplicationTests(DedupCase):

    def test_s1_dedup_01_concurrent_identical_summary_requests_queue_one_job(self) -> None:
        with racing("_active_job"):
            first, second = self.together(lambda: self.post_summary(self.a, self.a_token, self.deck_id),
                                          lambda: self.post_summary(self.a, self.a_token, self.deck_id))
        self.assertEqual((first.status_code, second.status_code), (202, 202), (first.text, second.text))
        self.assertEqual(self.active(GenerationJob.document_id == self.deck_id), 1)
        self.assertEqual(first.json()["status"], "generating")
        self.assertEqual(second.json()["status"], "generating")
        calls = len(self.llm.calls)
        self.assertEqual(self.generate(), 1)  # one job ran
        once = len(self.llm.calls) - calls
        self.assertGreater(once, 0)
        self.assertEqual(self.get_summary(self.a, self.a_token, self.deck_id).json()["status"], "ready")
        # the same work done serially costs the same number of provider calls: nothing ran twice
        regenerated = len(self.llm.calls)
        self.post_summary(self.a, self.a_token, self.deck_id, regenerate=True)
        self.generate()
        self.assertEqual(len(self.llm.calls) - regenerated, once)

    def test_s1_dedup_02_concurrent_identical_combined_summaries_create_one_summary(self) -> None:
        ids = [self.pdf_id, self.deck_id]
        with racing("_active_course_summary"):
            first, second = self.together(lambda: self.post(self.a, self.a_token, self.a_course, document_ids=ids),
                                          lambda: self.post(self.a, self.a_token, self.a_course, document_ids=ids))
        self.assertEqual(sorted((first.status_code, second.status_code)), [200, 202], (first.text, second.text))
        self.assertEqual(first.json()["id"], second.json()["id"])  # both callers get the same summary
        self.assertEqual(self.count(CourseSummary), 1)
        self.assertEqual(self.count(CourseSummarySource), 2)  # the losing request left no orphaned rows
        self.assertEqual(self.active(GenerationJob.kind == GenerationKind.COURSE_SUMMARY.value), 1)
        self.assertEqual(self.generate(), 1)

    def test_s1_dedup_03_concurrent_quiz_regenerations_queue_one_job(self) -> None:
        quiz = self.quiz_ok(self.a, self.a_token, self.a_course, document_ids=[self.pdf_id], question_count=5)
        url = f"/api/v1/quizzes/{quiz['id']}/regenerate"
        with racing("_active_job"):
            first, second = self.together(lambda: self.a.post(url, headers=self.bearer(self.a_token)),
                                          lambda: self.a.post(url, headers=self.bearer(self.a_token)))
        self.assertEqual((first.status_code, second.status_code), (202, 202), (first.text, second.text))
        self.assertEqual(self.active(GenerationJob.quiz_id == quiz["id"]), 1)
        with self.db() as session:
            stored = session.get(Quiz, quiz["id"])
            assert stored is not None
            self.assertEqual(stored.generation, 1)  # from 0: regenerated once, not twice
        self.assertEqual(self.generate(), 1)
        self.assertEqual(self.get_quiz(self.a, self.a_token, quiz["id"]).json()["status"], "ready")

    def test_s1_dedup_04_the_database_refuses_a_second_active_job_for_the_same_target(self) -> None:
        self.assertEqual(self.post_summary(self.a, self.a_token, self.deck_id).status_code, 202)
        with self.db() as session:
            session.add(GenerationJob(owner_id=self.a_id, course_id=self.a_course, kind=GenerationKind.SUMMARY.value,
                                      document_id=self.deck_id, status=JobStatus.QUEUED.value))
            with self.assertRaises(IntegrityError):
                session.commit()

    def test_s1_dedup_05_a_failed_or_finished_job_does_not_block_a_new_one(self) -> None:
        self.assertEqual(self.post_summary(self.a, self.a_token, self.deck_id).status_code, 202)
        with self.db() as session:
            session.execute(update(GenerationJob).values(status=JobStatus.FAILED.value, error_code="llm_unavailable"))
            session.commit()
        self.assertEqual(self.post_summary(self.a, self.a_token, self.deck_id).status_code, 202)  # safe retry
        self.assertEqual(self.active(GenerationJob.document_id == self.deck_id), 1)
        self.generate()
        self.assertEqual(self.post_summary(self.a, self.a_token, self.deck_id, regenerate=True).status_code, 202)
        self.assertEqual(self.active(GenerationJob.document_id == self.deck_id), 1)

    def test_s1_dedup_06_deleting_the_source_removes_its_active_job(self) -> None:
        self.assertEqual(self.post_summary(self.a, self.a_token, self.deck_id).status_code, 202)
        self.assertEqual(self.a.delete(f"/api/v1/documents/{self.deck_id}",
                                       headers=self.bearer(self.a_token)).status_code, 204)
        self.assertEqual(self.active(GenerationJob.document_id == self.deck_id), 0)
        self.assertEqual(self.generate(), 0)


class DuplicatesAreNotChargedTests(DedupCase):
    """Only the request that creates the job uses a rate-limit slot (claim first, charge second). Found by the
    Sprint 1 admission load test: deduplicated racers had used up summary:user and a later request got 429."""

    real_rate_limits = True

    def test_s1_dedup_09_racing_duplicates_use_one_rate_limit_slot(self) -> None:
        from backend.app.core.ratelimit import LIMITS, Limit

        ids = [self.pdf_id, self.deck_id]
        with mock.patch.dict(LIMITS, {"summary:user": Limit("summary:user", 2, 3600)}):
            with racing("_active_course_summary", parties=4):
                results = self.together(*[lambda: self.post(self.a, self.a_token, self.a_course, document_ids=ids)] * 4)
            self.assertEqual(sorted(r.status_code for r in results), [200, 200, 200, 202], [r.text for r in results])
            self.assertEqual(len({r.json()["id"] for r in results}), 1)
            # one slot used, one left: a different summary is still admitted, then the limit holds
            self.assertEqual(self.post_summary(self.a, self.a_token, self.deck_id).status_code, 202)
            with self.assertLogs("intellistudy.security", level="WARNING"):
                refused = self.post_summary(self.a, self.a_token, self.pdf_id)
        self.assertEqual(refused.status_code, 429)
        self.assertEqual(self.active(GenerationJob.document_id == self.pdf_id), 0)  # a refused admission leaves no job
        self.assertEqual(self.count(CourseSummary), 1)
        self.assertEqual(self.count(CourseSummarySource), 2)


class Migration0009Tests(CourseSummaryCase):
    def test_s1_dedup_08_the_migration_and_the_service_compute_the_same_key(self) -> None:
        import importlib

        from backend.app.services.generation import course_summary_key

        migration = importlib.import_module("backend.migrations.versions.0009_atomic_generation_dedup")
        for ids in ([self.pdf_id], [self.pdf_id, self.deck_id], [self.deck_id, self.pdf_id]):
            self.assertEqual(migration.dedupe_key(ids), course_summary_key(ids))
        self.assertNotEqual(course_summary_key([self.pdf_id, self.deck_id]), course_summary_key([self.deck_id, self.pdf_id]))

    def test_s1_dedup_07_upgrading_a_0008_database_with_duplicate_active_jobs(self) -> None:
        url = self.settings.database_url
        _migrate_to(url, "0008_course_summaries", down=True)
        ids = [self.pdf_id, self.deck_id]
        with self.db() as session:  # the state the old race could leave behind
            for offset in range(3):
                session.execute(text(
                    "INSERT INTO generation_jobs (id, owner_id, course_id, kind, document_id, status, attempts, "
                    "created_at, updated_at) VALUES (:id, :o, :c, 'summary', :d, 'queued', 0, :t, :t)"),
                    {"id": str(uuid.uuid4()), "o": self.a_id, "c": self.a_course, "d": self.deck_id,
                     "t": f"2026-11-28 10:00:0{offset}.000000"})
            summaries = []
            for offset in range(2):
                sid = str(uuid.uuid4())
                summaries.append(sid)
                session.execute(text(
                    "INSERT INTO course_summaries (id, owner_id, course_id, title, status, sections, citations, "
                    "warnings, created_at, updated_at) VALUES (:id, :o, :c, 't', 'generating', '[]', '[]', '[]', :t, :t)"),
                    {"id": sid, "o": self.a_id, "c": self.a_course, "t": f"2026-11-28 10:00:0{offset}.000000"})
                for position, document_id in enumerate(ids):
                    session.execute(text(
                        "INSERT INTO course_summary_sources (id, summary_id, owner_id, document_id, position) "
                        "VALUES (:id, :s, :o, :d, :p)"),
                        {"id": str(uuid.uuid4()), "s": sid, "o": self.a_id, "d": document_id, "p": position})
            session.commit()
        _migrate_to(url, "head")
        from backend.app.db.migrate import head_revision

        self.assertEqual(_revision(url), head_revision())  # 0009 and every later migration
        with self.db() as session:
            statuses = list(session.scalars(select(GenerationJob.status).where(
                GenerationJob.document_id == self.deck_id).order_by(GenerationJob.created_at)))
            self.assertEqual(statuses, ["queued", "cancelled", "cancelled"])  # the oldest is kept
            keys = list(session.scalars(select(CourseSummary.dedupe_key).where(
                CourseSummary.id.in_(summaries)).order_by(CourseSummary.created_at)))
            self.assertIsNotNone(keys[0])
            self.assertIsNone(keys[1])  # the newer duplicate stays readable but no longer counts as in flight
        # the upgraded database deduplicates new requests
        reused = self.post(self.a, self.a_token, self.a_course, document_ids=ids)
        self.assertEqual((reused.status_code, reused.json()["id"]), (200, summaries[0]))
        with self.db() as session:
            kept = session.get(CourseSummary, summaries[0])
            assert kept is not None
            self.assertEqual(kept.status, CourseSummaryStatus.GENERATING.value)
        _migrate_to(url, "0008_course_summaries", down=True)  # and the downgrade works
        self.assertEqual(_revision(url), "0008_course_summaries")
