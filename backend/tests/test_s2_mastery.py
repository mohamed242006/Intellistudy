"""Sprint 2: mastery evidence, APIs, backfill and migration, end to end (docs/MASTERY_MODEL.md).

Quizzes come from the deterministic scripted model of the M4/M5 tests; topic labels are varied per question so that
spellings of one topic ("Cell biology", "cell-biology") and different topics both occur. No real provider is used.
"""

from __future__ import annotations

import itertools
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from unittest import mock

from sqlalchemy import delete, event, func, select, update

from backend.app.core.clock import SystemClock
from backend.app.db.models import (
    AttemptResult,
    CourseTopic,
    MasteryEvent,
    QuizAttempt,
    QuizQuestion,
    TopicAlias,
)
from backend.app.services.mastery_backfill import backfill
from backend.tests.m5_base import M5Case, varied
from backend.tests.test_g6_course_summaries import _migrate_to, _revision

LABELS = ["Cell biology", "cell-biology", "Neurons", "Enzymes"]


def labelled(labels: list[str]) -> Any:
    cycle = itertools.cycle(labels)
    base = varied()

    def transform(item: dict[str, Any]) -> dict[str, Any]:
        return {**base(item), "topic": next(cycle)}

    return transform


class MasteryCase(M5Case):
    def setUp(self) -> None:
        super().setUp()
        self.model.transform = labelled(LABELS)
        self.quiz = self.ready_quiz([self.doc_cells, self.doc_nerves])

    def mastery(self, client: Any = None, token: str | None = None, course: str | None = None) -> Any:
        return (client or self.a).get(f"/api/v1/courses/{course or self.a_course}/mastery",
                                      headers=self.bearer(token or self.a_token))

    def topic(self, topic_id: str, client: Any = None, token: str | None = None, course: str | None = None,
              params: dict[str, int] | None = None) -> Any:
        return (client or self.a).get(f"/api/v1/courses/{course or self.a_course}/mastery/topics/{topic_id}",
                                      headers=self.bearer(token or self.a_token), params=params or {})

    def events(self, *where: Any) -> int:
        return self.count(MasteryEvent, *where)

    def topic_ids(self) -> dict[str, str]:
        with self.db() as session:
            return {t.normalized_key: t.id for t in session.scalars(select(CourseTopic))}


class EvidenceTests(MasteryCase):
    def test_s2_ev_01_a_submission_records_one_event_per_graded_answer(self) -> None:
        attempt, results = self.take(self.quiz["id"], wrong={1})
        n = attempt["question_count"]
        self.assertEqual(self.events(), n)
        with self.db() as session:
            rows = list(session.scalars(select(MasteryEvent)))
            graded = {r.id: r for r in session.scalars(select(AttemptResult))}
            score = session.get(QuizAttempt, attempt["id"]).score  # type: ignore[union-attr]
        self.assertEqual({e.attempt_result_id for e in rows}, set(graded))
        for e in rows:
            result = graded[e.attempt_result_id]
            self.assertEqual((e.correct, e.question_id, e.difficulty, e.question_type),
                             (result.correct, result.question_id, result.difficulty, result.type))
            self.assertEqual((e.earned_points, e.possible_points), (1.0 if result.correct else 0.0, 1.0))
            self.assertEqual((e.owner_id, e.course_id, e.attempt_id), (self.a_id, self.a_course, attempt["id"]))
        self.assertEqual(results["score"], score)  # the attempt's own score is unchanged
        self.assertEqual(score, sum(1 for r in graded.values() if r.correct))
        self.assertNotIn("stem", MasteryEvent.__table__.columns)  # no question text is copied
        keys = self.topic_ids()
        self.assertEqual(set(keys), {"cell biology", "neurons", "enzymes"})  # two spellings, one topic
        with self.db() as session:
            unmapped = session.scalar(select(func.count()).select_from(QuizQuestion).where(QuizQuestion.topic_id.is_(None)))
        self.assertEqual(unmapped, 0)  # new questions are mapped when generated

    def test_s2_ev_02_resubmission_and_concurrent_submission_never_double_count(self) -> None:
        attempt, _ = self.take(self.quiz["id"])
        n = self.events()
        self.assertEqual(self.submit(attempt["id"]).status_code, 200)  # the stored snapshot again
        self.assertEqual(self.events(), n)
        second = self.start_ok(self.quiz["id"])
        self.answer_all(second, self.quiz["id"])
        barrier = threading.Barrier(3, timeout=20)

        def go() -> int:
            barrier.wait()
            return int(self.submit(second["id"]).status_code)

        with ThreadPoolExecutor(max_workers=3) as pool:
            codes = list(pool.map(lambda _: go(), range(3)))
        self.assertEqual(codes, [200, 200, 200])
        self.assertEqual(self.events(MasteryEvent.attempt_id == second["id"]), second["question_count"])

    def test_s2_ev_03_a_failing_evidence_write_fails_the_whole_submission(self) -> None:
        attempt = self.start_ok(self.quiz["id"])
        self.answer_all(attempt, self.quiz["id"])
        with mock.patch("backend.app.services.attempts.record_attempt_evidence", side_effect=RuntimeError("boom")), \
                self.assertLogs("backend.app.core.errors", level="ERROR"):
            self.assertEqual(self.submit(attempt["id"]).status_code, 500)
        state = self.stored_state(attempt["id"])
        self.assertEqual((state["status"], state["score"], state["results"]), ("in_progress", None, []))
        self.assertEqual(self.events(), 0)  # graded and recorded together, or neither
        self.assertEqual(self.submit(attempt["id"]).status_code, 200)
        self.assertEqual(self.events(), attempt["question_count"])

    def test_s2_ev_04_expired_and_unsubmitted_attempts_record_nothing(self) -> None:
        attempt = self.start_ok(self.quiz["id"])
        self.answer_all(attempt, self.quiz["id"])
        self.regenerate(self.quiz["id"])
        self.generate()
        self.assertEqual(self.submit(attempt["id"]).status_code, 409)
        self.start_ok(self.quiz["id"])  # in progress, never submitted
        self.assertEqual(self.events(), 0)

    def test_s2_ev_05_retry_missed_adds_evidence_marked_as_a_repeat(self) -> None:
        first, _ = self.take(self.quiz["id"], wrong={0, 1})
        self.clock.advance(60)  # real time moves on: a retry can only start after its parent was submitted
        retry = self.retry(first["id"])
        self.assertEqual(retry.status_code, 201, retry.text)
        retried = retry.json()
        self.answer_all(retried, self.quiz["id"])
        self.submit_ok(retried["id"])
        self.assertGreaterEqual(retried["question_count"], 1)
        self.assertEqual(self.events(MasteryEvent.attempt_id == retried["id"]), retried["question_count"])
        topic_id = self.topic_ids()["cell biology"]
        detail = self.topic(topic_id).json()
        repeats = [i for i in detail["items"] if i["attempt_id"] == retried["id"]]
        self.assertTrue(repeats)
        for item in repeats:
            self.assertEqual((item["repeat"], item["repeat_weight"]), (True, 0.5))

    def test_s2_ev_06_deleting_the_quiz_or_a_source_removes_its_evidence_and_orphaned_topics(self) -> None:
        self.take(self.quiz["id"])
        other = self.ready_quiz([self.doc_cells])
        self.take(other["id"])
        self.assertGreater(self.events(), 0)
        self.assertEqual(self.a.delete(f"/api/v1/quizzes/{self.quiz['id']}", headers=self.bearer(self.a_token)).status_code, 204)
        self.assertEqual(self.events(MasteryEvent.quiz_id == self.quiz["id"]), 0)
        self.assertGreater(self.events(), 0)  # the other quiz's evidence stays
        self.assertEqual(self.a.delete(f"/api/v1/documents/{self.doc_cells}", headers=self.bearer(self.a_token)).status_code, 204)
        self.assertEqual(self.events(), 0)  # D5-5: attempts of quizzes built on the document go, with their evidence
        self.assertEqual(self.count(CourseTopic), 0)  # no label outlives its content
        self.assertEqual(self.count(TopicAlias), 0)
        self.assertEqual(self.a.get(f"/api/v1/courses/{self.a_course}/topics", headers=self.bearer(self.a_token)).json()["items"], [])


class ApiTests(MasteryCase):
    def test_s2_api_01_before_any_attempt_topics_are_known_but_unmeasured(self) -> None:
        listed = self.a.get(f"/api/v1/courses/{self.a_course}/topics", headers=self.bearer(self.a_token))
        self.assertEqual(listed.status_code, 200)
        names = {t["name"]: t for t in listed.json()["items"]}
        self.assertEqual(set(names), {"Cell biology", "Neurons", "Enzymes"})
        self.assertTrue(all(t["question_count"] > 0 and t["evidence_count"] == 0 for t in names.values()))
        overview = self.mastery().json()
        self.assertEqual((overview["score"], overview["score_reason"], overview["measured_topics"]),
                         (None, "not_enough_topics", 0))
        self.assertEqual(overview["scoring_model_version"], "mastery_v1")
        self.assertIs(overview["formative_only"], True)
        for topic in overview["topics"]:
            self.assertEqual((topic["status"], topic["score"], topic["minimum_questions"]), ("insufficient_evidence", None, 3))

    def test_s2_api_02_enough_evidence_gives_an_explained_score(self) -> None:
        for wrong in ({0}, {1, 2}, set()):
            self.take(self.quiz["id"], wrong=wrong)
            self.clock.advance(days=1)
            self.a_token = self.login(self.a, "a@example.org")  # the access token expired meanwhile
        overview = self.mastery().json()
        scored = [t for t in overview["topics"] if t["score"] is not None]
        self.assertTrue(scored, overview)
        topic = scored[0]
        for name in ("weighted_accuracy", "recent_accuracy", "freshness", "confidence", "last_practiced_at"):
            self.assertIsNotNone(topic[name], name)
        self.assertEqual(topic["earned_points"] <= topic["possible_points"], True)
        self.assertAlmostEqual(sum(v for v in topic["contributions"].values() if v is not None),
                               topic["score"] / 100, delta=0.006)
        detail = self.topic(topic["topic_id"], params={"limit": 2, "offset": 1}).json()
        self.assertEqual(detail["topic"]["score"], topic["score"])
        self.assertEqual((detail["limit"], detail["offset"], len(detail["items"])), (2, 1, 2))
        self.assertEqual(detail["items_total"], topic["evidence_count"])
        item = detail["items"][0]
        self.assertEqual(set(item), {"observed_at", "quiz_id", "attempt_id", "question_id", "earned_points",
                                     "possible_points", "question_type", "difficulty", "difficulty_weight", "repeat",
                                     "repeat_weight"})  # no question text, answer or evidence text
        self.assertEqual(self.mastery().json(), {**overview, "computed_at": self.mastery().json()["computed_at"]})

    def test_s2_api_03_ownership_and_ids(self) -> None:
        self.take(self.quiz["id"])
        topic_id = self.topic_ids()["cell biology"]
        other_course = self.create_course(self.a_token, "Second course")
        with self.assertLogs("intellistudy.security", level="WARNING"):  # ownership mismatches are logged (OWN-05)
            for response in (self.mastery(self.b, self.b_token),  # B on A's course
                             self.topic(topic_id, self.b, self.b_token, course=self.b_course)):  # A's topic under B's
                self.assert_same_404(response, self.b_token)
        for response in (self.topic(topic_id, course=other_course),  # A's topic under A's other course
                         self.topic("not-a-uuid"), self.topic(str(uuid.uuid4())),
                         self.a.get("/api/v1/courses/not-a-uuid/mastery", headers=self.bearer(self.a_token))):
            self.assert_same_404(response, self.a_token)
        self.assertEqual(self.a.get(f"/api/v1/courses/{self.a_course}/mastery").status_code, 401)
        for bad in ({"limit": 101}, {"limit": 0}, {"offset": -1}, {"offset": 100_001}):
            self.assertEqual(self.topic(topic_id, params=bad).status_code, 422, bad)

    def test_s2_api_04_reads_never_call_the_model(self) -> None:
        self.take(self.quiz["id"])
        provider = self.app.state.ai._provider
        calls = len(provider.calls)
        with mock.patch.object(self.app.state.ai, "_provider", None):
            for path in ("topics", "mastery"):
                self.assertEqual(self.a.get(f"/api/v1/courses/{self.a_course}/{path}",
                                            headers=self.bearer(self.a_token)).status_code, 200)
            self.assertEqual(self.topic(self.topic_ids()["neurons"]).status_code, 200)
        self.assertEqual(len(provider.calls), calls)

    def test_s2_api_05_query_count_does_not_grow_with_topics_or_events(self) -> None:
        self.take(self.quiz["id"])
        small = self.queries(lambda: self.mastery())
        self.synthetic_history(topics=20, events=1000)
        large = self.queries(lambda: self.mastery())
        self.assertEqual(small, large)  # no N+1
        self.assertLessEqual(large, 12)
        overview = self.mastery().json()
        self.assertGreaterEqual(overview["total_topics"], 20)

    def queries(self, call: Any) -> int:
        statements: list[str] = []
        engine = self.app.state.engine

        def count(*args: Any) -> None:
            statements.append(str(args[2]))

        event.listen(engine, "before_cursor_execute", count)
        try:
            self.assertEqual(call().status_code, 200)
        finally:
            event.remove(engine, "before_cursor_execute", count)
        return len(statements)

    def synthetic_history(self, *, topics: int, events: int) -> None:
        """Real attempt and result rows (foreign keys hold) with events spread unevenly over ``topics`` topics."""
        clock = SystemClock()
        with self.db() as session:
            now = clock.now()
            topic_ids = []
            for n in range(topics):
                t = CourseTopic(owner_id=self.a_id, course_id=self.a_course, canonical_name=f"Synthetic {n}",
                                normalized_key=f"synthetic {n}", status="active", created_at=now, updated_at=now)
                session.add(t)
                session.flush()
                topic_ids.append(t.id)
            per_attempt = 50
            for a in range(events // per_attempt):
                attempt = QuizAttempt(owner_id=self.a_id, course_id=self.a_course, quiz_id=self.quiz["id"],
                                      quiz_generation=0, status="submitted", question_ids=[], started_at=now,
                                      submitted_at=now - timedelta(days=a), score=0, max_score=per_attempt,
                                      created_at=now, updated_at=now)
                session.add(attempt)
                session.flush()
                for i in range(per_attempt):
                    qid = str(uuid.uuid4())
                    result = AttemptResult(attempt_id=attempt.id, owner_id=self.a_id, question_id=qid, position=i,
                                           type="mcq", stem="s", options=["a", "b", "c", "d"], topic="t",
                                           difficulty="medium", cognitive_level="remember", answered=True,
                                           correct=(i + a) % 3 != 0, evidence="e")
                    session.add(result)
                    session.flush()
                    session.add(MasteryEvent(
                        owner_id=self.a_id, course_id=self.a_course, topic_id=topic_ids[(i * i + a) % topics],
                        quiz_id=self.quiz["id"], attempt_id=attempt.id, attempt_result_id=result.id, question_id=qid,
                        observed_at=attempt.submitted_at, correct=result.correct, answered=True,
                        earned_points=1.0 if result.correct else 0.0, possible_points=1.0, question_type="mcq",
                        difficulty="medium", cognitive_level="remember", event_type="graded_answer",
                        evidence_version="evidence_v1", created_at=now))
            session.commit()

    def test_s2_api_06_reading_while_submitting_is_consistent(self) -> None:
        attempt = self.start_ok(self.quiz["id"])
        self.answer_all(attempt, self.quiz["id"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            submit = pool.submit(lambda: self.submit(attempt["id"]).status_code)
            reads = pool.submit(lambda: [self.mastery().status_code for _ in range(5)])
            self.assertEqual(submit.result(timeout=60), 200)
            self.assertEqual(reads.result(timeout=60), [200] * 5)
        evidence = sum(t["evidence_count"] for t in self.mastery().json()["topics"])
        self.assertEqual(evidence, attempt["question_count"])  # nothing stale after the submission


class BackfillTests(MasteryCase):
    def pre_mastery_state(self) -> None:
        """What a database upgraded to 0010 looks like before the backfill: no topics, no mapping, no events."""
        with self.db() as session:
            session.execute(delete(MasteryEvent))
            session.execute(update(QuizQuestion).values(topic_id=None))
            session.execute(delete(TopicAlias))
            session.execute(delete(CourseTopic))
            session.commit()

    def run_backfill(self, **kw: Any) -> Any:
        return backfill(self.app.state.session_factory, self.clock, **kw)

    def test_s2_bf_01_empty_database(self) -> None:
        self.pre_mastery_state()
        report = self.run_backfill()
        self.assertEqual((report.events_created, report.attempts_scanned, report.failures), (0, 0, 0))

    def test_s2_bf_02_dry_run_first_run_second_run_and_partial_run(self) -> None:
        self.take(self.quiz["id"], wrong={2})
        self.take(self.quiz["id"], wrong={0, 3})
        expected = self.events()
        self.pre_mastery_state()
        dry = self.run_backfill(dry_run=True, batch_size=1)
        self.assertEqual((dry.events_created, dry.questions_mapped, dry.answers_eligible), (expected, dry.questions_scanned, expected))
        self.assertEqual((self.events(), self.count(CourseTopic)), (0, 0))  # the dry run wrote nothing
        first = self.run_backfill(batch_size=1)
        self.assertEqual((first.events_created, first.failures, first.malformed), (expected, 0, 0))
        self.assertEqual(self.events(), expected)
        self.assertEqual(set(self.topic_ids()), {"cell biology", "neurons", "enzymes"})
        second = self.run_backfill()
        self.assertEqual((second.events_created, second.questions_mapped, second.events_already_present),
                         (0, 0, expected))
        with self.db() as session:  # an interrupted run: some events missing
            ids = list(session.scalars(select(MasteryEvent.id).limit(3)))
            session.execute(delete(MasteryEvent).where(MasteryEvent.id.in_(ids)))
            session.commit()
        third = self.run_backfill()
        self.assertEqual(third.events_created, 3)
        self.assertEqual(self.events(), expected)

    def test_s2_bf_03_unusable_labels_and_malformed_rows_are_counted_not_invented(self) -> None:
        self.take(self.quiz["id"])
        self.pre_mastery_state()
        with self.db() as session:
            first_question = session.scalars(select(QuizQuestion).order_by(QuizQuestion.position)).first()
            assert first_question is not None
            question_id = first_question.id
            session.execute(update(QuizQuestion).where(QuizQuestion.id == question_id).values(topic="  ...  "))
            session.execute(update(AttemptResult).where(AttemptResult.question_id == question_id).values(topic="  ...  "))
            broken = QuizAttempt(owner_id=self.a_id, course_id=self.a_course, quiz_id=self.quiz["id"], quiz_generation=0,
                                 status="submitted", question_ids=[], started_at=self.clock.now(), submitted_at=None,
                                 score=0, max_score=1, created_at=self.clock.now(), updated_at=self.clock.now())
            session.add(broken)
            session.flush()
            session.add(AttemptResult(attempt_id=broken.id, owner_id=self.a_id, question_id=str(uuid.uuid4()), position=0,
                                      type="mcq", stem="s", options=None, topic="Neurons", difficulty="easy",
                                      cognitive_level="remember", answered=False, correct=False, evidence="e"))
            session.commit()
        report = self.run_backfill()
        self.assertEqual((report.questions_unmappable, report.answers_unmapped_topic, report.malformed), (1, 1, 1))
        with self.db() as session:
            unmapped = session.get(QuizQuestion, question_id)
            assert unmapped is not None
            self.assertIsNone(unmapped.topic_id)
        self.assertEqual(self.events(MasteryEvent.attempt_id == broken.id), 0)


class MigrationTests(MasteryCase):
    def test_s2_mig_01_upgrading_a_0009_database_with_data_then_backfilling(self) -> None:
        url = self.settings.database_url
        self.take(self.quiz["id"], wrong={1})
        self.take(self.quiz["id"])
        expected = self.events()
        with self.db() as session:
            attempts = session.scalar(select(func.count()).select_from(QuizAttempt))
            results = session.scalar(select(func.count()).select_from(AttemptResult))
        _migrate_to(url, "0009_atomic_generation_dedup", down=True)  # the schema before Sprint 2: tables and column gone
        self.assertEqual(_revision(url), "0009_atomic_generation_dedup")
        _migrate_to(url, "head")
        from backend.app.db.migrate import head_revision

        self.assertEqual(_revision(url), head_revision())  # 0010 and every later migration
        with self.db() as session:  # nothing lost, nothing invented
            self.assertEqual(session.scalar(select(func.count()).select_from(QuizAttempt)), attempts)
            self.assertEqual(session.scalar(select(func.count()).select_from(AttemptResult)), results)
        self.assertEqual((self.events(), self.count(CourseTopic)), (0, 0))
        self.assertEqual(self.get_quiz(self.a, self.a_token, self.quiz["id"]).status_code, 200)  # old reads work
        report = backfill(self.app.state.session_factory, self.clock)
        self.assertEqual(report.events_created, expected)
        self.assertGreater(self.mastery().json()["total_topics"], 0)
        _migrate_to(url, "0009_atomic_generation_dedup", down=True)
        self.assertEqual(_revision(url), "0009_atomic_generation_dedup")
