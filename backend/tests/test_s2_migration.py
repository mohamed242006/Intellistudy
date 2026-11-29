"""Sprint 2: migration 0010 on a database with real data keeps every existing row (docs/MASTERY_MODEL.md).

Found while verifying the Sprint 2 commits: the first version added ``quiz_questions.topic_id`` with a foreign key in
batch mode, which makes SQLite rebuild the table (DROP TABLE); with foreign keys on, the drop cascaded into
``quiz_answer_keys`` and deleted every answer key, so no existing quiz could be graded. These tests count every table
that refers to ``quiz_questions`` or that the migration touches, before and after upgrading and downgrading.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select

from backend.app.db.models import (
    AttemptResult,
    CourseSummary,
    CourseSummarySource,
    GenerationJob,
    MasteryEvent,
    QuizAnswerKey,
    QuizAttempt,
    QuizQuestion,
    QuizSource,
)
from backend.tests.m5_base import M5Case
from backend.tests.test_g6_course_summaries import _migrate_to, _revision

TABLES = (QuizQuestion, QuizAnswerKey, QuizSource, QuizAttempt, AttemptResult, CourseSummary, CourseSummarySource,
          GenerationJob)


class Migration0010Tests(M5Case):
    def snapshot(self) -> dict[str, int]:
        with self.db() as session:
            return {m.__tablename__: int(session.scalar(select(func.count()).select_from(m)) or 0) for m in TABLES}

    def setup_data(self) -> dict[str, Any]:
        quiz = self.ready_quiz([self.doc_cells, self.doc_nerves])
        self.take(quiz["id"], wrong={1})
        combined = self.a.post(f"/api/v1/courses/{self.a_course}/summaries", headers=self.bearer(self.a_token),
                               json={"document_ids": [self.doc_cells, self.doc_nerves]})
        self.assertEqual(combined.status_code, 202, combined.text)
        self.generate()
        return quiz

    def test_s2_mig_02_upgrade_and_downgrade_keep_answer_keys_and_every_existing_row(self) -> None:
        url = self.settings.database_url
        quiz = self.setup_data()
        _migrate_to(url, "0009_atomic_generation_dedup", down=True)
        self.assertEqual(_revision(url), "0009_atomic_generation_dedup")
        before = self.snapshot()
        self.assertGreater(before["quiz_answer_keys"], 0)
        _migrate_to(url, "head")
        from backend.app.db.migrate import head_revision

        self.assertEqual(_revision(url), head_revision())  # 0010 and every later migration
        self.assertEqual(self.snapshot(), before)  # nothing deleted by the upgrade
        second, results = self.take(quiz["id"])  # an existing quiz can still be graded: its answer keys are there
        self.assertEqual(results["max_score"], second["question_count"])
        self.assertEqual(self.count(MasteryEvent, MasteryEvent.attempt_id == second["id"]), second["question_count"])
        self.assertEqual(self.submit(second["id"]).status_code, 200)  # resubmission: no duplicate evidence
        self.assertEqual(self.count(MasteryEvent, MasteryEvent.attempt_id == second["id"]), second["question_count"])
        after_upgrade = self.snapshot()
        _migrate_to(url, "0009_atomic_generation_dedup", down=True)
        self.assertEqual(_revision(url), "0009_atomic_generation_dedup")
        self.assertEqual(self.snapshot(), after_upgrade)  # nothing deleted by the downgrade either
