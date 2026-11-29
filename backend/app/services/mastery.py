"""Explainable mastery, model ``mastery_v1`` (Sprint 2; normative text in docs/MASTERY_MODEL.md).

* Evidence: one immutable ``MasteryEvent`` per graded answer of a submitted attempt, written in the submission
  transaction (``record_attempt_evidence``) or by the backfill.
* Scoring: pure, deterministic functions of the evidence and an ``as_of`` time (``score_topic``, ``score_course``).
  Every weight and threshold is in ``MASTERY_V1``; changing one means a new version name.
* Reads: computed on read from the events with a fixed number of queries. No model call, no cache, no stored score.

Mastery is formative guidance only: nothing here changes a quiz score, an attempt score or a review.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.core.clock import Clock
from backend.app.core.errors import not_found
from backend.app.db.models import (
    AttemptResult,
    Course,
    CourseTopic,
    MasteryEvent,
    QuizAttempt,
    QuizQuestion,
    User,
)
from backend.app.services.ownership import get_owned
from backend.app.services.topics import resolve_topic

EVIDENCE_VERSION = "evidence_v1"
EVENT_GRADED_ANSWER = "graded_answer"


@dataclass(frozen=True, slots=True)
class MasteryModel:
    """Every parameter of one scoring model. Initial heuristic values, not fitted to data (MASTERY_MODEL.md §9)."""

    version: str = "mastery_v1"
    weight_accuracy: float = 0.6
    weight_recency: float = 0.2
    weight_stability: float = 0.2
    difficulty_weights: tuple[tuple[str, float], ...] = (("easy", 0.8), ("medium", 1.0), ("hard", 1.2))
    unknown_difficulty_weight: float = 1.0
    repeat_weight: float = 0.5  # a question answered again after seeing its correct answer
    half_life_days: float = 30.0
    min_questions: int = 3  # distinct questions for a score at all
    medium_questions: int = 6
    high_questions: int = 12
    high_min_attempts: int = 2
    stale_after_days: float = 90.0  # confidence drops one level when the latest answer is older
    consistency_min_attempts: int = 3
    consistency_min_items: int = 6
    trend_min_items_per_half: int = 3
    trend_threshold: float = 0.15
    strong_score: int = 80
    review_score: int = 60
    course_min_measured: int = 3
    course_min_coverage: float = 0.5
    course_high_coverage: float = 0.8
    course_topic_weight_cap: int = 12
    strongest_limit: int = 3
    review_limit: int = 5

    def difficulty_weight(self, difficulty: str) -> float:
        return dict(self.difficulty_weights).get(difficulty, self.unknown_difficulty_weight)


MASTERY_V1 = MasteryModel()
CONFIDENCE_LEVELS = ("low", "medium", "high")


@dataclass(frozen=True, slots=True)
class Evidence:
    event_id: str
    topic_id: str
    question_id: str
    quiz_id: str
    attempt_id: str
    observed_at: datetime
    correct: bool
    difficulty: str
    question_type: str


@dataclass(slots=True)
class TopicScore:
    status: str  # insufficient_evidence | needs_review | developing | strong
    score: int | None
    confidence: str | None  # low | medium | high; None while evidence is insufficient
    evidence_count: int
    distinct_questions: int
    minimum_questions: int
    earned_points: int
    possible_points: int
    weighted_earned: float
    weighted_possible: float
    weighted_accuracy: float | None
    recent_accuracy: float | None
    consistency: float | None
    freshness: float | None
    trend: str
    attempt_count: int
    quiz_count: int
    last_practiced_at: datetime | None
    contributions: dict[str, float | None] = field(default_factory=dict)


def _finite(value: float) -> float:
    if not math.isfinite(value):  # pragma: no cover - guarded by construction; never NaN/inf in a response
        return 0.0
    return min(1.0, max(0.0, value))


def _round(value: float | None) -> float | None:
    return None if value is None else round(_finite(value), 4)


def _age_days(as_of: datetime, observed: datetime) -> float:
    return max(0.0, (as_of - observed).total_seconds() / 86400.0)


def _accuracy(items: Iterable[tuple[float, bool]]) -> float | None:
    pairs = list(items)
    total = sum(w for w, _ in pairs)
    return None if total <= 0 else sum(w for w, c in pairs if c) / total


def score_topic(evidence: Sequence[Evidence], as_of: datetime, model: MasteryModel = MASTERY_V1) -> TopicScore:
    """The ``mastery_v1`` result for one topic's evidence (any order; sorted here, so the result is deterministic)."""
    items = sorted(evidence, key=lambda e: (e.observed_at, e.attempt_id, e.question_id, e.event_id))
    seen: set[str] = set()
    weighted: list[tuple[Evidence, float]] = []
    for item in items:
        repeat = item.question_id in seen
        seen.add(item.question_id)
        weight = model.difficulty_weight(item.difficulty) * (model.repeat_weight if repeat else 1.0)
        weighted.append((item, weight))
    attempts: dict[str, list[tuple[Evidence, float]]] = defaultdict(list)
    for item, weight in weighted:
        attempts[item.attempt_id].append((item, weight))
    distinct = len(seen)
    latest = items[-1].observed_at if items else None
    base = TopicScore(
        status="insufficient_evidence", score=None, confidence=None, evidence_count=len(items),
        distinct_questions=distinct, minimum_questions=model.min_questions,
        earned_points=sum(1 for e in items if e.correct), possible_points=len(items),
        weighted_earned=round(sum(w for e, w in weighted if e.correct), 4), weighted_possible=round(sum(w for _, w in weighted), 4),
        weighted_accuracy=None, recent_accuracy=None, consistency=None, freshness=None, trend="insufficient_evidence",
        attempt_count=len(attempts), quiz_count=len({e.quiz_id for e in items}), last_practiced_at=latest)
    if distinct < model.min_questions or latest is None:
        return base
    accuracy = _accuracy((w, e.correct) for e, w in weighted) or 0.0
    decay = [(w * 0.5 ** (_age_days(as_of, e.observed_at) / model.half_life_days), e.correct) for e, w in weighted]
    recent = _accuracy(decay)
    recent = accuracy if recent is None else recent  # all weights decayed to 0: fall back to accuracy, never 0
    consistency: float | None = None
    if len(attempts) >= model.consistency_min_attempts and len(items) >= model.consistency_min_items:
        per_attempt = [(sum(w for _, w in group), _accuracy((w, e.correct) for e, w in group) or 0.0)
                       for group in attempts.values()]
        total = sum(w for w, _ in per_attempt)
        mean = sum(w * a for w, a in per_attempt) / total
        sigma = math.sqrt(sum(w * (a - mean) ** 2 for w, a in per_attempt) / total)
        consistency = 1.0 - min(1.0, sigma / 0.5)
    stability = accuracy * consistency if consistency is not None else accuracy
    mastery = _finite(model.weight_accuracy * accuracy + model.weight_recency * recent
                      + model.weight_stability * stability)
    score = round(100 * mastery)
    freshness = 0.5 ** (_age_days(as_of, latest) / model.half_life_days)
    level = 0 if distinct < model.medium_questions else 1 if distinct < model.high_questions else 2
    if level == 2 and len(attempts) < model.high_min_attempts:
        level = 1
    if _age_days(as_of, latest) > model.stale_after_days:
        level = max(0, level - 1)
    confidence = CONFIDENCE_LEVELS[level]
    status = ("strong" if score >= model.strong_score and level >= 1
              else "needs_review" if score < model.review_score else "developing")
    base.status, base.score, base.confidence = status, score, confidence
    base.weighted_accuracy, base.recent_accuracy = _round(accuracy), _round(recent)
    base.consistency, base.freshness = _round(consistency), _round(freshness)
    base.trend = _trend(attempts, model)
    base.contributions = {"accuracy": _round(model.weight_accuracy * accuracy),
                          "recency": _round(model.weight_recency * recent),
                          "stability": _round(model.weight_stability * stability)}
    return base


def _trend(attempts: dict[str, list[tuple[Evidence, float]]], model: MasteryModel) -> str:
    ordered = sorted(attempts.values(), key=lambda group: (group[0][0].observed_at, group[0][0].attempt_id))
    if len(ordered) < 2:
        return "insufficient_evidence"
    middle = len(ordered) // 2
    earlier = [pair for group in ordered[:middle] for pair in group]
    later = [pair for group in ordered[middle:] for pair in group]
    if len(earlier) < model.trend_min_items_per_half or len(later) < model.trend_min_items_per_half:
        return "insufficient_evidence"
    delta = (_accuracy((w, e.correct) for e, w in later) or 0.0) - (_accuracy((w, e.correct) for e, w in earlier) or 0.0)
    return "improving" if delta >= model.trend_threshold else "declining" if delta <= -model.trend_threshold else "stable"


@dataclass(slots=True)
class CourseScore:
    score: int | None
    score_reason: str | None  # why no overall score: no_topics | not_enough_topics | low_coverage
    confidence: str
    coverage: float
    known_topics: int
    measured_topics: int
    insufficient_topics: int
    latest_evidence_at: datetime | None
    strongest: list[str]
    needs_review: list[str]


def score_course(topics: dict[str, TopicScore], model: MasteryModel = MASTERY_V1) -> CourseScore:
    """Course summary over the known topics' scores (``topics``: topic id -> score). Never a naive mean."""
    known = len(topics)
    measured = {tid: t for tid, t in topics.items() if t.score is not None}
    coverage = (len(measured) / known) if known else 0.0
    latest = max((t.last_practiced_at for t in topics.values() if t.last_practiced_at), default=None)
    score: int | None = None
    reason: str | None = None
    if not known:
        reason = "no_topics"
    elif len(measured) < model.course_min_measured:
        reason = "not_enough_topics"
    elif coverage < model.course_min_coverage:
        reason = "low_coverage"
    else:
        weights = {tid: min(t.distinct_questions, model.course_topic_weight_cap) for tid, t in measured.items()}
        total = sum(weights.values())
        score = round(sum(weights[tid] * (t.score or 0) for tid, t in measured.items()) / total)
    highs = sum(1 for t in measured.values() if t.confidence == "high")
    confidence = ("high" if coverage >= model.course_high_coverage and measured and highs * 2 >= len(measured)
                  else "medium" if coverage >= model.course_min_coverage and score is not None else "low")
    order = sorted(measured, key=lambda tid: (-(measured[tid].score or 0), tid))
    strongest = [tid for tid in order if measured[tid].status == "strong"][:model.strongest_limit]
    review = [tid for tid in reversed(order) if measured[tid].status == "needs_review"][:model.review_limit]
    return CourseScore(score=score, score_reason=reason, confidence=confidence, coverage=round(coverage, 4),
                       known_topics=known, measured_topics=len(measured), insufficient_topics=known - len(measured),
                       latest_evidence_at=latest, strongest=strongest, needs_review=review)


# ------------------------------------------------------------------------------------------------ evidence
def record_attempt_evidence(session: Session, clock: Clock, attempt: QuizAttempt, results: Sequence[AttemptResult],
                            questions: dict[str, QuizQuestion] | None = None) -> tuple[int, int]:
    """One event per graded answer of a submitted attempt, in the caller's transaction (MASTERY_MODEL.md §5).

    Returns (created, unmapped). An answer whose topic label normalises to nothing gets no event (never an invented
    topic). Results that already have an event are skipped, so this is safe to call again (the unique constraint on
    ``attempt_result_id`` is the guarantee). Unmapped questions are mapped on the way.
    """
    if not results:
        return 0, 0
    existing = set(session.scalars(select(MasteryEvent.attempt_result_id).where(
        MasteryEvent.attempt_id == attempt.id)))
    if questions is None:  # the attempt's questions that still exist (regeneration deletes them; results stay)
        questions = {q.id: q for q in session.scalars(select(QuizQuestion).where(
            QuizQuestion.id.in_([r.question_id for r in results]), QuizQuestion.owner_id == attempt.owner_id))}
    now = clock.now()
    created = unmapped = 0
    for result in results:
        if result.id in existing:
            continue
        question = questions.get(result.question_id)
        topic_id = question.topic_id if question is not None else None
        if topic_id is None:
            topic_id = resolve_topic(session, clock, owner_id=attempt.owner_id, course_id=attempt.course_id,
                                     label=result.topic)
            if question is not None and topic_id is not None:
                question.topic_id = topic_id
        if topic_id is None:
            unmapped += 1
            continue
        session.add(MasteryEvent(
            owner_id=attempt.owner_id, course_id=attempt.course_id, topic_id=topic_id, quiz_id=attempt.quiz_id,
            attempt_id=attempt.id, attempt_result_id=result.id, question_id=result.question_id,
            observed_at=attempt.submitted_at or now, correct=result.correct, answered=result.answered,
            earned_points=1.0 if result.correct else 0.0, possible_points=1.0, question_type=result.type,
            difficulty=result.difficulty, cognitive_level=result.cognitive_level, event_type=EVENT_GRADED_ANSWER,
            evidence_version=EVIDENCE_VERSION, created_at=now))
        created += 1
    session.flush()
    return created, unmapped


# ---------------------------------------------------------------------------------------------------- reads
@dataclass(slots=True)
class TopicView:
    topic: CourseTopic
    score: TopicScore
    question_count: int


def _owned_course(session: Session, user: User, course_id: str) -> Course:
    return get_owned(session, Course, course_id, user.id, resource="course")


def known_topics(session: Session, user: User, course: Course) -> list[tuple[CourseTopic, int, int]]:
    """(topic, current mapped questions, events) for every known topic of the course: 2 queries."""
    questions = dict(session.execute(select(QuizQuestion.topic_id, func.count()).where(
        QuizQuestion.owner_id == user.id, QuizQuestion.topic_id.is_not(None),
        QuizQuestion.topic_id.in_(select(CourseTopic.id).where(CourseTopic.course_id == course.id)))
        .group_by(QuizQuestion.topic_id)).tuples().all())
    events = dict(session.execute(select(MasteryEvent.topic_id, func.count()).where(
        MasteryEvent.owner_id == user.id, MasteryEvent.course_id == course.id)
        .group_by(MasteryEvent.topic_id)).tuples().all())
    topics = session.scalars(select(CourseTopic).where(
        CourseTopic.owner_id == user.id, CourseTopic.course_id == course.id, CourseTopic.status == "active")
        .order_by(CourseTopic.canonical_name, CourseTopic.id))
    return [(t, int(questions.get(t.id, 0)), int(events.get(t.id, 0))) for t in topics
            if questions.get(t.id) or events.get(t.id)]


def _evidence(session: Session, user: User, course: Course, topic_id: str | None = None) -> list[Evidence]:
    query = select(MasteryEvent.id, MasteryEvent.topic_id, MasteryEvent.question_id, MasteryEvent.quiz_id,
                   MasteryEvent.attempt_id, MasteryEvent.observed_at, MasteryEvent.correct, MasteryEvent.difficulty,
                   MasteryEvent.question_type).where(MasteryEvent.owner_id == user.id,
                                                     MasteryEvent.course_id == course.id)
    if topic_id is not None:
        query = query.where(MasteryEvent.topic_id == topic_id)
    return [Evidence(*row) for row in session.execute(query)]


def course_mastery(session: Session, user: User, course_id: str, as_of: datetime,
                   model: MasteryModel = MASTERY_V1) -> tuple[Course, CourseScore, list[TopicView]]:
    course = _owned_course(session, user, course_id)
    topics = known_topics(session, user, course)
    by_topic: dict[str, list[Evidence]] = defaultdict(list)
    for item in _evidence(session, user, course):
        by_topic[item.topic_id].append(item)
    views = [TopicView(topic, score_topic(by_topic.get(topic.id, []), as_of, model), count)
             for topic, count, _ in topics]
    return course, score_course({v.topic.id: v.score for v in views}, model), views


def topic_mastery(session: Session, user: User, course_id: str, topic_id: str, as_of: datetime,
                  model: MasteryModel = MASTERY_V1) -> tuple[TopicView, list[Evidence]]:
    course = _owned_course(session, user, course_id)
    owned = get_owned(session, CourseTopic, topic_id, user.id, resource="topic")  # another user's: logged 404 (OWN-05)
    known = {t.id: (t, count) for t, count, _ in known_topics(session, user, course)}
    if owned.course_id != course.id or owned.id not in known:
        raise not_found()  # another course's topic, or one with no question or evidence left: the same 404
    topic, count = known[topic_id]
    evidence = _evidence(session, user, course, topic_id)
    return TopicView(topic, score_topic(evidence, as_of, model), count), sorted(
        evidence, key=lambda e: (e.observed_at, e.attempt_id, e.question_id), reverse=True)


def evidence_weights(evidence: Sequence[Evidence], model: MasteryModel = MASTERY_V1) -> dict[str, dict[str, Any]]:
    """Per event: difficulty and repeat weight, as used by ``score_topic`` (for the explanation)."""
    seen: set[str] = set()
    out: dict[str, dict[str, Any]] = {}
    for item in sorted(evidence, key=lambda e: (e.observed_at, e.attempt_id, e.question_id, e.event_id)):
        repeat = item.question_id in seen
        seen.add(item.question_id)
        out[item.event_id] = {"difficulty_weight": model.difficulty_weight(item.difficulty),
                              "repeat": repeat, "repeat_weight": model.repeat_weight if repeat else 1.0}
    return out
