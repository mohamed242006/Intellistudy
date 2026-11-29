"""Sprint 3: personalized practice: eligibility, ``personalized_practice_v1`` allocation, the personalized quiz and
migration 0011 (docs/MASTERY_MODEL.md section 14; docs/TEAM_DECISION_T-7.md).

Personalized generation is off by default (T-7 is Proposed). The plan preview works either way; tests that create
personalized quizzes switch the capability on for their isolated app only.
"""

from __future__ import annotations

import itertools
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest import mock

from sqlalchemy import func, select, update

from backend.app.core.ratelimit import LIMITS, Limit
from backend.app.db.models import (
    AttemptResult,
    CourseTopic,
    Document,
    Quiz,
    QuizAnswerKey,
    QuizAttempt,
    QuizQuestion,
    QuizSource,
)
from backend.app.services.practice import PRACTICE_V1, TopicEligibility, allocate, largest_remainder
from backend.tests.m5_base import M5Case, varied
from backend.tests.test_g6_course_summaries import _migrate_to, _revision

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


def topic(tid: str, reason: str, score: int | None, *, days: float = 1, eligible: bool = True,
          questions: int = 6) -> TopicEligibility:
    return TopicEligibility(tid, f"Topic {tid}", eligible, reason, score, "medium" if score is not None else None,
                            questions, 3, questions, NOW - timedelta(days=days), ["doc"])


def counts(allocations: list[Any]) -> dict[str, int]:
    return {a.topic_id: a.questions for a in allocations}


class AllocationTests(unittest.TestCase):
    def test_s3_alloc_01_ten_questions_fifty_thirty_twenty(self) -> None:
        topics = [topic("w1", "needs_review", 30), topic("w2", "needs_review", 45), topic("d1", "developing", 65),
                  topic("d2", "developing", 70), topic("s1", "strong", 90, days=40), topic("s2", "strong", 95)]
        plan = allocate(topics, 10, "balanced", NOW)
        by_reason: dict[str, int] = {}
        for a in plan:
            by_reason[a.reason] = by_reason.get(a.reason, 0) + a.questions
        self.assertEqual(by_reason, {"needs_review": 5, "developing": 3, "spaced_review": 2})
        self.assertEqual(counts(plan), {"w1": 3, "w2": 2, "d1": 2, "d2": 1, "s1": 2})  # weakest first; s2 is recent
        self.assertEqual(sum(a.questions for a in plan), 10)

    def test_s3_alloc_02_largest_remainder_rounding_and_small_counts(self) -> None:
        self.assertEqual(largest_remainder(5, [0.5, 0.3, 0.2]), [3, 1, 1])
        self.assertEqual(largest_remainder(7, [0.5, 0.3, 0.2]), [4, 2, 1])
        self.assertEqual(largest_remainder(3, [1, 1, 1]), [1, 1, 1])
        self.assertEqual(largest_remainder(2, [1, 1, 1]), [1, 1, 0])  # ties: the earlier bucket
        for total in range(5, 31):
            self.assertEqual(sum(largest_remainder(total, [0.5, 0.3, 0.2])), total)

    def test_s3_alloc_03_redistribution_when_a_bucket_is_empty(self) -> None:
        topics = [topic("w1", "needs_review", 20), topic("w2", "needs_review", 50), topic("s1", "strong", 85, days=30)]
        plan = allocate(topics, 10, "balanced", NOW)  # no developing topic: its share goes to the others, by ratio
        by_reason: dict[str, int] = {}
        for a in plan:
            by_reason[a.reason] = by_reason.get(a.reason, 0) + a.questions
        self.assertEqual(by_reason, {"needs_review": 7, "spaced_review": 3})
        only_strong = allocate([topic("s1", "strong", 85), topic("s2", "strong", 90)], 6, "balanced", NOW)
        self.assertEqual(counts(only_strong), {"s1": 3, "s2": 3})
        self.assertEqual({a.reason for a in only_strong}, {"spaced_review"})

    def test_s3_alloc_04_modes(self) -> None:
        topics = [topic("w1", "needs_review", 30), topic("d1", "developing", 70), topic("s1", "strong", 92)]
        self.assertEqual(counts(allocate(topics, 6, "weakest", NOW)), {"w1": 3, "d1": 3})
        self.assertEqual(counts(allocate(topics, 5, "focused", NOW, selected=["s1"])), {"s1": 5})
        self.assertEqual({a.reason for a in allocate(topics, 5, "focused", NOW, selected=["s1"])}, {"selected"})
        insufficient = topic("i1", "insufficient_evidence", None, eligible=False)
        self.assertEqual(allocate([insufficient], 5, "focused", NOW, selected=["i1"]), [])  # never targeted

    def test_s3_alloc_05_insufficient_topics_are_never_targeted_as_weak_and_the_topic_count_is_capped(self) -> None:
        topics = [topic(f"w{i}", "needs_review", 10 + i) for i in range(10)]
        topics.append(topic("i1", "insufficient_evidence", None, eligible=False))
        plan = allocate(topics, 30, "weakest", NOW)
        self.assertLessEqual(len(plan), PRACTICE_V1.max_topics)
        self.assertNotIn("i1", counts(plan))
        self.assertEqual(sum(a.questions for a in plan), 30)

    def test_s3_alloc_06_deterministic_and_versioned(self) -> None:
        topics = [topic("w1", "needs_review", 30), topic("d1", "developing", 65), topic("s1", "strong", 90, days=20)]
        self.assertEqual(allocate(topics, 9, "balanced", NOW), allocate(list(reversed(topics)), 9, "balanced", NOW))
        self.assertEqual(PRACTICE_V1.version, "personalized_practice_v1")


def two_topics() -> Any:
    """Questions alternate between two topics; the scripted model never sends topic_ref."""
    cycle = itertools.cycle(["Cell biology", "Neurons"])
    base = varied()
    return lambda item: {**base(item), "topic": next(cycle)}


class PracticeCase(M5Case):
    def setUp(self) -> None:
        super().setUp()
        self.model.transform = two_topics()

    def plan(self, client: Any = None, token: str | None = None, course: str | None = None,
             **params: Any) -> Any:
        return (client or self.a).get(f"/api/v1/courses/{course or self.a_course}/practice/plan",
                                      headers=self.bearer(token or self.a_token), params=params)

    def personalized(self, client: Any = None, token: str | None = None, course: str | None = None,
                     **body: Any) -> Any:
        return (client or self.a).post(f"/api/v1/courses/{course or self.a_course}/quizzes/personalized",
                                       headers=self.bearer(token or self.a_token), json=body)

    def measured(self, wrong: set[int] = frozenset({0, 2})) -> dict[str, Any]:  # type: ignore[assignment]
        quiz = self.ready_quiz([self.doc_cells, self.doc_nerves], count=8)
        self.take(quiz["id"], wrong=wrong)
        return quiz

    def topic_ids(self) -> dict[str, str]:
        with self.db() as session:
            return {t.canonical_name: t.id for t in session.scalars(select(CourseTopic))}


class EligibilityTests(PracticeCase):
    def test_s3_elig_01_no_evidence(self) -> None:
        body = self.plan().json()
        self.assertEqual((body["eligible"], body["reason"], body["allocations"], body["enabled"]),
                         (False, "no_evidence", [], False))
        self.assertIs(body["formative_only"], True)

    def test_s3_elig_02_sparse_evidence_is_insufficient_and_never_weak(self) -> None:
        labels = itertools.cycle([f"Label {i}" for i in range(20)])  # one question per topic, like the dev data
        base = varied()
        self.model.transform = lambda item: {**base(item), "topic": next(labels)}
        quiz = self.ready_quiz([self.doc_cells, self.doc_nerves], count=6)
        self.take(quiz["id"], wrong={0, 1, 2})
        body = self.plan().json()
        self.assertEqual(body["reason"], "insufficient_evidence")
        self.assertTrue(all(t["reason"] == "insufficient_evidence" and t["score"] is None for t in body["topics"]))
        self.assertTrue(all(t["distinct_questions"] < t["minimum_questions"] for t in body["topics"]))

    def test_s3_elig_03_one_or_two_measured_topics_while_switched_off(self) -> None:
        self.measured()
        body = self.plan().json()
        self.assertEqual(body["reason"], "decision_not_enabled")  # data is ready; the decision is not
        self.assertFalse(body["eligible"])
        self.assertTrue(body["allocations"])  # the preview still explains what the plan would be
        self.assertEqual(sum(a["questions"] for a in body["allocations"]), 10)
        cell = self.topic_ids()["Cell biology"]
        single = self.plan(topic_ids=[cell]).json()
        self.assertEqual(single["reason"], "too_few_topics")  # balanced mode never targets a single topic
        focused = self.plan(mode="focused", topic_ids=[cell], question_count=5).json()
        self.assertEqual((focused["reason"], [a["topic_id"] for a in focused["allocations"]]),
                         ("decision_not_enabled", [cell]))

    def test_s3_elig_04_unavailable_sources(self) -> None:
        self.measured()
        with self.db() as session:
            session.execute(update(Document).values(status="failed"))
            session.commit()
        self.assertEqual(self.plan().json()["reason"], "source_unavailable")

    def test_s3_elig_05_creation_is_refused_while_switched_off_and_nothing_is_created(self) -> None:
        self.measured()
        before = self.count(Quiz)
        response = self.personalized(question_count=6)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["type"], "about:blank#decision_not_enabled")
        self.assertEqual(self.count(Quiz), before)  # never a normal quiz under the personalized name

    def test_s3_elig_06_ownership_mixed_and_malformed_ids(self) -> None:
        self.measured()
        cell = self.topic_ids()["Cell biology"]
        with self.assertLogs("intellistudy.security", level="WARNING"):
            self.assert_same_404(self.plan(self.b, self.b_token), self.b_token)  # B on A's course
            self.assert_same_404(self.personalized(self.b, self.b_token), self.b_token)
        b_doc = self.deck(self.b, self.b_token, self.b_course, "b.pptx", ["Bob's facts about queues and servers."])
        cases: list[dict[str, Any]] = [{"topic_ids": [cell, str(uuid.uuid4())]},
                                       {"document_ids": [self.doc_cells, b_doc]}, {"topic_ids": ["not-a-uuid"]}]
        for params in cases:
            with self.subTest(params=params):
                self.assert_same_404(self.plan(**params), self.a_token)  # no partial success
        other = self.create_course(self.a_token, "Second course")
        self.assert_same_404(self.plan(course=other, topic_ids=[cell]), self.a_token)  # A's topic, other course
        self.assertEqual(self.plan(question_count=4).status_code, 422)
        self.assertEqual(self.plan(mode="adaptive_exam").status_code, 422)
        self.assertEqual(self.a.get(f"/api/v1/courses/{self.a_course}/practice/plan").status_code, 401)


class PersonalizedGenerationTests(PracticeCase):
    def settings_overrides(self) -> dict[str, Any]:
        return {**super().settings_overrides(), "personalized_practice_enabled": True}

    def strict(self, ref: str | None = "T1", *, fresh: bool = True) -> None:
        """The scripted model answers the required topic tag (or not); ``fresh`` rewords the stems, as a model asked
        not to repeat existing questions would (the scripted model otherwise writes the same stems every time)."""
        base = varied()
        n = itertools.count()

        def transform(item: dict[str, Any]) -> dict[str, Any]:
            out = {**base(item), "topic": "anything", **({"topic_ref": ref} if ref else {})}
            if fresh:
                out["stem"] = f"Practice item {next(n)}: {out['stem']}"
            return out

        self.model.transform = transform

    def test_s3_gen_01_planned_topics_only_with_a_persisted_plan_and_citations(self) -> None:
        self.measured()
        plan = self.plan(question_count=6).json()
        self.assertEqual((plan["eligible"], plan["reason"]), (True, "eligible"))
        planned = {a["topic_id"]: a["questions"] for a in plan["allocations"]}
        calls = len(self.app.state.ai._provider.calls)
        self.strict()
        created = self.personalized(question_count=6)
        self.assertEqual(created.status_code, 202, created.text)
        quiz_id = created.json()["quiz"]["id"]
        self.assertEqual(created.json()["plan"]["strategy_version"], "personalized_practice_v1")
        self.generate()
        prompts = [m[-1].content for m in self.app.state.ai._provider.calls[calls:]]
        self.assertGreaterEqual(len(prompts), len(planned))  # at least one topic-strict call per planned topic
        for prompt in prompts:
            self.assertIn("Every question must be about one of the topics below", prompt)
            for word in ("score", "mastery", "confidence", "wrong", "correct answer"):  # no learner history
                self.assertNotIn(word, prompt.split("Topics.")[1])
        view = self.get_quiz(self.a, self.a_token, quiz_id).json()  # what a page refresh loads
        self.assertEqual((view["status"], view["generation_mode"]), ("ready", "personalized"), view)
        stored = view["practice_plan"]
        self.assertEqual({a["topic_id"]: a["questions"] for a in stored["allocations"]}, planned)  # never changed
        self.assertTrue(set(stored["generated"]) <= set(planned))
        with self.db() as session:
            ids = set(session.scalars(select(QuizQuestion.topic_id).where(QuizQuestion.quiz_id == quiz_id)))
            keys = list(session.scalars(select(QuizAnswerKey).where(QuizAnswerKey.quiz_id == quiz_id)))
        self.assertTrue(ids <= set(planned))
        self.assertTrue(keys and all(k.source_chunk_ids and k.source_document_ids for k in keys))
        for question in view["questions"]:  # answer keys never leave the server before submission
            self.assertFalse({"correct_index", "answer", "evidence", "rationales"} & set(question))
        self.assertGreater(stored["allocations"][0]["evidence_count"], 0)  # the snapshot that explains the plan

    def test_s3_gen_02_off_topic_output_is_discarded_not_relabelled(self) -> None:
        self.measured()
        self.strict(ref=None)  # the model ignores the required topic
        created = self.personalized(question_count=6)
        self.assertEqual(created.status_code, 202, created.text)
        self.generate()
        view = self.get_quiz(self.a, self.a_token, created.json()["quiz"]["id"]).json()
        self.assertEqual((view["status"], view["error_code"]), ("failed", "insufficient_material"))
        self.assertEqual(view["generation_mode"], "personalized")  # a failed personalized quiz, never a generic one

    def test_s3_gen_03_existing_questions_are_not_repeated(self) -> None:
        self.measured()
        self.strict(fresh=False)  # the model repeats the topic's existing questions word for word
        created = self.personalized(question_count=6)
        with self.assertLogs("backend.app.services.generation", level="INFO") as logs:
            self.generate()
        view = self.get_quiz(self.a, self.a_token, created.json()["quiz"]["id"]).json()
        self.assertEqual((view["status"], view["error_code"]), ("failed", "insufficient_material"))
        self.assertTrue(any("repeated_question" in line for line in logs.output))  # discarded, never re-served
        prompt = self.app.state.ai._provider.calls[-1][-1].content
        self.assertIn("These questions already exist", prompt)  # and the model was told which ones

    def test_s3_gen_04_identical_concurrent_requests_create_one_quiz(self) -> None:
        self.measured()
        self.strict()
        barrier = threading.Barrier(3, timeout=20)

        def go() -> Any:
            barrier.wait()
            return self.personalized(question_count=6)

        with ThreadPoolExecutor(max_workers=3) as pool:
            responses = list(pool.map(lambda _: go(), range(3)))
        codes = sorted(r.status_code for r in responses)
        self.assertEqual(codes, [200, 200, 202], [r.text for r in responses])
        self.assertEqual(len({r.json()["quiz"]["id"] for r in responses}), 1)
        self.assertEqual(self.count(Quiz, Quiz.generation_mode == "personalized"), 1)

    def test_s3_gen_05_selected_topics_documents_and_an_insufficient_topic_forced_in(self) -> None:
        self.measured()
        labels = itertools.cycle(["Lonely label"])
        base = varied()
        self.model.transform = lambda item: {**base(item), "topic": next(labels)}
        sparse = self.ready_quiz([self.doc_cells], count=5)
        del sparse
        ids = self.topic_ids()
        response = self.personalized(mode="focused", topic_ids=[ids["Lonely label"]], question_count=5)
        self.assertEqual(response.status_code, 409)  # insufficient evidence: never a personalized target
        self.assertEqual(response.json()["type"], "about:blank#no_eligible_topics")
        scoped = self.plan(document_ids=[self.doc_nerves]).json()
        self.assertTrue(all(set(a["document_ids"]) <= {self.doc_nerves} for a in scoped["allocations"]))


class PersonalizedLimitTests(PracticeCase):
    real_rate_limits = True

    def settings_overrides(self) -> dict[str, Any]:
        return {**super().settings_overrides(), "personalized_practice_enabled": True}

    def test_s3_gen_06_the_quiz_rate_limit_applies(self) -> None:
        with mock.patch.dict(LIMITS, {"quiz:user": Limit("quiz:user", 1, 3600)}):
            self.measured()  # the normal quiz uses the one slot
            with self.assertLogs("intellistudy.security", level="WARNING"):
                response = self.personalized(question_count=6)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(self.count(Quiz, Quiz.generation_mode == "personalized"), 0)  # rolled back


class Migration0011Tests(PracticeCase):
    def settings_overrides(self) -> dict[str, Any]:
        return {**super().settings_overrides(), "personalized_practice_enabled": True}

    def snapshot(self) -> dict[str, int]:
        with self.db() as session:
            return {m.__tablename__: int(session.scalar(select(func.count()).select_from(m)) or 0)
                    for m in (Quiz, QuizSource, QuizQuestion, QuizAnswerKey, QuizAttempt, AttemptResult)}

    def test_s3_mig_01_0011_upgrade_and_downgrade_keep_every_quiz_row(self) -> None:
        url = self.settings.database_url
        self.measured()
        base = varied()
        self.model.transform = lambda item: {**base(item), "topic": "x", "topic_ref": "T1"}
        self.assertEqual(self.personalized(question_count=6).status_code, 202)
        self.generate()
        before = self.snapshot()
        _migrate_to(url, "0010_mastery", down=True)
        self.assertEqual(_revision(url), "0010_mastery")
        self.assertEqual(self.snapshot(), before)  # no table rebuilt, nothing cascaded
        _migrate_to(url, "head")
        self.assertEqual(_revision(url), "0011_practice_plans")
        self.assertEqual(self.snapshot(), before)
        with self.db() as session:
            modes = set(session.scalars(select(Quiz.generation_mode)))
        self.assertEqual(modes, {"standard"})  # after a downgrade the plan columns are gone; quizzes stay standard
