"""Sprint 2: the ``mastery_v1`` scoring functions, pure and deterministic (docs/MASTERY_MODEL.md sections 6-7)."""

from __future__ import annotations

import math
import unittest
from datetime import UTC, datetime, timedelta
from itertools import count

from backend.app.services.mastery import (
    MASTERY_V1,
    Evidence,
    MasteryModel,
    TopicScore,
    score_course,
    score_topic,
)

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
_ids = count()


def ev(correct: bool, *, days_ago: float = 1, attempt: str = "a1", question: str | None = None,
       difficulty: str = "medium", quiz: str = "q1", topic: str = "t1") -> Evidence:
    n = next(_ids)
    return Evidence(event_id=f"e{n:05d}", topic_id=topic, question_id=question or f"question-{n}", quiz_id=quiz,
                    attempt_id=attempt, observed_at=NOW - timedelta(days=days_ago), correct=correct,
                    difficulty=difficulty, question_type="mcq")


def batch(pattern: str, *, attempt: str, days_ago: float = 1, **kw: object) -> list[Evidence]:
    """'110' -> right, right, wrong; each a different question."""
    return [ev(c == "1", attempt=attempt, days_ago=days_ago, **kw) for c in pattern]  # type: ignore[arg-type]


def all_finite(score: TopicScore) -> bool:
    values = [score.weighted_accuracy, score.recent_accuracy, score.consistency, score.freshness,
              *score.contributions.values()]
    return all(v is None or (math.isfinite(v) and 0 <= v <= 1) for v in values)


class InsufficientEvidenceTests(unittest.TestCase):
    def test_s2_score_01_no_evidence_and_below_the_threshold_give_no_percentage(self) -> None:
        for items in ([], [ev(True)], [ev(True), ev(True)]):
            with self.subTest(n=len(items)):
                result = score_topic(items, NOW)
                self.assertEqual(result.status, "insufficient_evidence")
                self.assertIsNone(result.score)
                self.assertIsNone(result.confidence)
                self.assertIsNone(result.weighted_accuracy)  # no misleading percentage either
                self.assertEqual(result.minimum_questions, 3)
                self.assertEqual(result.evidence_count, len(items))
                self.assertEqual(result.trend, "insufficient_evidence")

    def test_s2_score_02_the_threshold_counts_distinct_questions_not_repeats(self) -> None:
        same = [ev(True, question="q-same", attempt=f"a{i}", days_ago=10 - i) for i in range(5)]
        self.assertEqual(score_topic(same, NOW).status, "insufficient_evidence")  # 5 answers, 1 question
        boundary = batch("111", attempt="a1")
        self.assertEqual(score_topic(boundary, NOW).distinct_questions, 3)
        self.assertIsNotNone(score_topic(boundary, NOW).score)


class ScoreTests(unittest.TestCase):
    def test_s2_score_03_all_correct_all_wrong_mixed_bounds(self) -> None:
        right = score_topic(batch("1111", attempt="a1"), NOW)
        wrong = score_topic(batch("0000", attempt="a1"), NOW)
        mixed = score_topic(batch("1100", attempt="a1"), NOW)
        self.assertEqual((right.score, wrong.score, mixed.score), (100, 0, 50))
        for result in (right, wrong, mixed):
            self.assertTrue(all_finite(result))
            self.assertTrue(0 <= (result.score or 0) <= 100)
        self.assertEqual(wrong.status, "needs_review")
        self.assertEqual(right.status, "developing")  # 100, but low confidence: never "strong" on 4 questions

    def test_s2_score_04_difficulty_weights_are_bounded_and_explained(self) -> None:
        hard_right = [ev(True, difficulty="hard"), ev(False, difficulty="easy"), ev(False, difficulty="easy"),
                      ev(True, difficulty="hard")]
        result = score_topic(hard_right, NOW)
        self.assertEqual(result.weighted_possible, round(1.2 * 2 + 0.8 * 2, 4))
        self.assertEqual(result.weighted_accuracy, round(2.4 / 4.0, 4))
        self.assertEqual(MASTERY_V1.difficulty_weight("unknown-label"), 1.0)

    def test_s2_score_05_an_incorrect_recent_answer_lowers_mastery(self) -> None:
        old_right = batch("1111", attempt="a1", days_ago=60)
        recent_wrong = score_topic(old_right + batch("0", attempt="a2", days_ago=0), NOW)
        recent_right = score_topic(old_right + batch("1", attempt="a2", days_ago=0), NOW)
        self.assertLess(recent_wrong.recent_accuracy or 0, recent_wrong.weighted_accuracy or 0)
        self.assertLess(recent_wrong.score or 0, recent_right.score or 0)

    def test_s2_score_06_old_evidence_alone_is_not_treated_as_lack_of_knowledge(self) -> None:
        recent = score_topic(batch("1110", attempt="a1", days_ago=1), NOW)
        old = score_topic(batch("1110", attempt="a1", days_ago=200), NOW)
        self.assertEqual(old.score, recent.score)  # same answers, same score: age changes confidence, not mastery
        self.assertLess(old.freshness or 0, recent.freshness or 0)

    def test_s2_score_07_repeated_questions_count_half(self) -> None:
        first = [ev(False, question=f"q{i}", attempt="a1", days_ago=5) for i in range(4)]
        retry = [ev(True, question=f"q{i}", attempt="a2", days_ago=4) for i in range(4)]  # after seeing the answers
        result = score_topic(first + retry, NOW)
        self.assertEqual(result.distinct_questions, 4)
        self.assertEqual(result.weighted_possible, 4 * 1.0 + 4 * 0.5)
        self.assertAlmostEqual(result.weighted_accuracy or 0, round(2 / 6, 4))

    def test_s2_score_08_consistency_needs_enough_attempts_and_penalises_only_inconsistency(self) -> None:
        two = score_topic(batch("110", attempt="a1") + batch("101", attempt="a2"), NOW)
        self.assertIsNone(two.consistency)  # 2 attempts: not meaningful
        steady = score_topic(batch("11", attempt="a1", days_ago=3) + batch("11", attempt="a2", days_ago=2)
                             + batch("11", attempt="a3", days_ago=1), NOW)
        self.assertEqual(steady.consistency, 1.0)
        swing = score_topic(batch("11", attempt="a1", days_ago=3) + batch("00", attempt="a2", days_ago=2)
                            + batch("11", attempt="a3", days_ago=1) + batch("00", attempt="a4", days_ago=0.5), NOW)
        self.assertEqual(swing.consistency, 0.0)
        flat = score_topic(batch("10", attempt="a1", days_ago=3) + batch("10", attempt="a2", days_ago=2)
                           + batch("10", attempt="a3", days_ago=1) + batch("10", attempt="a4", days_ago=0.5), NOW)
        self.assertLess(swing.score or 0, flat.score or 0)  # same accuracy, less consistent, lower mastery
        always_wrong = score_topic(batch("00", attempt="a1", days_ago=3) + batch("00", attempt="a2", days_ago=2)
                                   + batch("00", attempt="a3", days_ago=1), NOW)
        self.assertEqual((always_wrong.consistency, always_wrong.score), (1.0, 0))  # consistent but never rewarded


class ConfidenceAndTrendTests(unittest.TestCase):
    def test_s2_score_09_confidence_levels_and_staleness(self) -> None:
        def conf(n: int, attempts: int = 2, days: float = 1) -> str | None:
            items = [ev(True, attempt=f"a{i % attempts}", days_ago=days + i % attempts) for i in range(n)]
            return score_topic(items, NOW).confidence
        self.assertEqual([conf(3), conf(5), conf(6), conf(11), conf(12)], ["low", "low", "medium", "medium", "high"])
        self.assertEqual(conf(12, attempts=1), "medium")  # high needs at least 2 attempts
        self.assertEqual(conf(12, days=120), "medium")  # stale: one level down
        self.assertEqual(conf(3, days=120), "low")  # never below low once scored

    def test_s2_score_10_trend(self) -> None:
        improving = batch("000", attempt="a1", days_ago=10) + batch("111", attempt="a2", days_ago=1)
        declining = batch("111", attempt="a1", days_ago=10) + batch("000", attempt="a2", days_ago=1)
        stable = batch("110", attempt="a1", days_ago=10) + batch("101", attempt="a2", days_ago=1)
        small = batch("00", attempt="a1", days_ago=10) + batch("111", attempt="a2", days_ago=1)
        one_attempt = batch("000111", attempt="a1")
        self.assertEqual(score_topic(improving, NOW).trend, "improving")
        self.assertEqual(score_topic(declining, NOW).trend, "declining")
        self.assertEqual(score_topic(stable, NOW).trend, "stable")
        self.assertEqual(score_topic(small, NOW).trend, "insufficient_evidence")  # a half with 2 items
        self.assertEqual(score_topic(one_attempt, NOW).trend, "insufficient_evidence")

    def test_s2_score_11_deterministic_whatever_the_input_order_and_versioned(self) -> None:
        items = batch("1011001", attempt="a1", days_ago=8) + batch("1101", attempt="a2", days_ago=2)
        a = score_topic(items, NOW)
        b = score_topic(list(reversed(items)), NOW)
        self.assertEqual(a, b)
        self.assertEqual(MASTERY_V1.version, "mastery_v1")
        other = MasteryModel(version="mastery_test", weight_accuracy=1.0, weight_recency=0.0, weight_stability=0.0)
        self.assertEqual(score_topic(items, NOW, other).score, round(100 * (a.weighted_accuracy or 0)))

    def test_s2_score_12_strong_needs_medium_confidence(self) -> None:
        items = [ev(True, attempt=f"a{i % 2}") for i in range(6)]
        self.assertEqual(score_topic(items, NOW).status, "strong")


class CourseTests(unittest.TestCase):
    def topic(self, pattern: str, attempt: str = "a1") -> TopicScore:
        return score_topic(batch(pattern, attempt=attempt), NOW)

    def test_s2_course_01_no_topics_and_known_topics_without_evidence(self) -> None:
        empty = score_course({})
        self.assertEqual((empty.score, empty.score_reason, empty.known_topics, empty.coverage), (None, "no_topics", 0, 0))
        unmeasured = score_course({"t1": score_topic([], NOW), "t2": score_topic([ev(True)], NOW)})
        self.assertEqual((unmeasured.score, unmeasured.score_reason, unmeasured.measured_topics), (None, "not_enough_topics", 0))
        self.assertEqual(unmeasured.insufficient_topics, 2)

    def test_s2_course_02_one_measured_topic_of_ten_never_shows_a_course_score(self) -> None:
        topics = {"t0": self.topic("111111111")} | {f"t{i}": score_topic([], NOW) for i in range(1, 10)}
        result = score_course(topics)
        self.assertIsNone(result.score)
        self.assertEqual(result.coverage, 0.1)
        self.assertEqual(result.confidence, "low")

    def test_s2_course_03_low_coverage_with_three_measured(self) -> None:
        topics = {f"m{i}": self.topic("1111") for i in range(3)} | {f"u{i}": score_topic([], NOW) for i in range(4)}
        self.assertEqual(score_course(topics).score_reason, "low_coverage")  # 3 of 7

    def test_s2_course_04_score_is_evidence_weighted_not_a_naive_mean(self) -> None:
        topics = {"big": self.topic("1" * 12), "s1": self.topic("000"), "s2": self.topic("000")}
        result = score_course(topics)
        naive = round((100 + 0 + 0) / 3)
        self.assertEqual(result.score, round(12 * 100 / (12 + 3 + 3)))
        self.assertNotEqual(result.score, naive)
        self.assertEqual(result.coverage, 1.0)
        self.assertEqual(result.needs_review, ["s2", "s1"])  # worst first; ties ordered by id, deterministically
        self.assertEqual(result.strongest, ["big"])  # 12 questions in 1 attempt: medium confidence, enough for strong
        self.assertIn(result.confidence, ("medium", "high"))
