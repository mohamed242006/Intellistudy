"""Migration 0009 downgrade keeps every row (fix after Sprint 2; docs/SPRINT1_SECURITY_REPORT.md, S1-05).

The first version dropped ``course_summaries.dedupe_key`` inside ``batch_alter_table``, which makes SQLite rebuild the
table (copy, ``DROP TABLE course_summaries``, rename). With foreign keys on, that drop cascaded into
``course_summary_sources`` and ``generation_jobs`` (both ``ON DELETE CASCADE`` to the summary) and deleted them. The
fix drops the column natively (``ALTER TABLE ... DROP COLUMN``, SQLite 3.35+), which rebuilds nothing.

These tests build realistic 0009 data (a course, two source documents, a combined summary with two source rows and
its generation job, plus a quiz with answer keys, attempts and results) and count every table at risk through
0010 -> 0009 -> 0008 -> 0009 -> 0010, with ``PRAGMA foreign_key_check`` after each step.
"""

from __future__ import annotations

from sqlalchemy import func, select, text

from backend.app.db.models import (
    AttemptResult,
    Course,
    CourseSummary,
    CourseSummarySource,
    Document,
    GenerationJob,
    Quiz,
    QuizAnswerKey,
    QuizAttempt,
    QuizQuestion,
    QuizSource,
    Summary,
)
from backend.app.db.session import create_db_engine
from backend.tests.m5_base import M5Case
from backend.tests.test_g6_course_summaries import _migrate_to, _revision

AT_RISK = (Course, Document, CourseSummary, CourseSummarySource, GenerationJob, Summary, Quiz, QuizSource,
           QuizQuestion, QuizAnswerKey, QuizAttempt, AttemptResult)


class Migration0009DowngradeTests(M5Case):
    def snapshot(self) -> dict[str, int]:
        with self.db() as session:
            return {m.__tablename__: int(session.scalar(select(func.count()).select_from(m)) or 0) for m in AT_RISK}

    def foreign_key_violations(self) -> list[tuple[object, ...]]:
        engine = create_db_engine(self.settings.database_url)
        try:
            with engine.connect() as connection:
                return [tuple(row) for row in connection.execute(text("PRAGMA foreign_key_check"))]
        finally:
            engine.dispose()

    def realistic_0009_data(self) -> None:
        quiz = self.ready_quiz([self.doc_cells, self.doc_nerves])
        self.take(quiz["id"], wrong={1})
        self.summary_ok(self.a, self.a_token, self.doc_cells)
        combined = self.a.post(f"/api/v1/courses/{self.a_course}/summaries", headers=self.bearer(self.a_token),
                               json={"document_ids": [self.doc_cells, self.doc_nerves]})
        self.assertEqual(combined.status_code, 202, combined.text)
        self.generate()
        queued = self.a.post(f"/api/v1/courses/{self.a_course}/summaries", headers=self.bearer(self.a_token),
                             json={"document_ids": [self.doc_nerves, self.doc_cells]})  # left queued on purpose
        self.assertEqual(queued.status_code, 202, queued.text)

    def test_s1_mig_01_downgrade_to_0008_and_back_keeps_every_row(self) -> None:
        url = self.settings.database_url
        self.realistic_0009_data()
        before = self.snapshot()
        self.assertGreaterEqual(before["course_summary_sources"], 4)  # two combined summaries, two sources each
        self.assertGreaterEqual(before["generation_jobs"], 2)
        self.assertGreater(before["quiz_answer_keys"], 0)
        self.assertEqual(self.foreign_key_violations(), [])
        for revision, down in (("0009_atomic_generation_dedup", True), ("0008_course_summaries", True),
                               ("0009_atomic_generation_dedup", False), ("head", False)):
            with self.subTest(step=revision, down=down):
                _migrate_to(url, revision, down=down)
                from backend.app.db.migrate import head_revision

                self.assertEqual(_revision(url), head_revision() if revision == "head" else revision)
                self.assertEqual(self.snapshot(), before)  # nothing deleted on the way down or back up
                self.assertEqual(self.foreign_key_violations(), [])  # no orphan rows
        # the upgraded database still works: the summary reads, its generation is still deduplicated
        listed = self.a.get(f"/api/v1/courses/{self.a_course}/summaries", headers=self.bearer(self.a_token))
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.json()["items"]), 2)
        again = self.a.post(f"/api/v1/courses/{self.a_course}/summaries", headers=self.bearer(self.a_token),
                            json={"document_ids": [self.doc_nerves, self.doc_cells]})
        self.assertEqual(again.status_code, 200)  # the queued one is found again via its re-derived dedupe key
