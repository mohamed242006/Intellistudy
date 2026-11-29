"""Course topics and explainable mastery (Sprint 2; docs/MASTERY_MODEL.md).

Read-only. Computed on read from the caller's own mastery events: no model call, no stored score. The course and the
topic must be the caller's; anything else (another user's, another course's, malformed, random) is the generic 404.
Responses carry ids, counts and scores only; never question text, answers or evidence text.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query, Request
from pydantic import BaseModel

from backend.app.api.deps import CurrentUser, DbSession
from backend.app.db.models import Course
from backend.app.services.mastery import (
    MASTERY_V1,
    Evidence,
    TopicScore,
    TopicView,
    course_mastery,
    evidence_weights,
    known_topics,
    topic_mastery,
)
from backend.app.services.ownership import get_owned

router = APIRouter(tags=["mastery"])

Id = Annotated[str, Path()]  # malformed ids become the generic 404 in the service, never a 422
Status = Literal["insufficient_evidence", "needs_review", "developing", "strong"]
Confidence = Literal["low", "medium", "high"]
Trend = Literal["improving", "stable", "declining", "insufficient_evidence"]


class TopicOut(BaseModel):
    id: str
    name: str
    question_count: int
    evidence_count: int


class TopicList(BaseModel):
    items: list[TopicOut]
    limit: int
    offset: int


class Contributions(BaseModel):
    accuracy: float | None
    recency: float | None
    stability: float | None


class TopicMasteryOut(BaseModel):
    topic_id: str
    name: str
    status: Status
    score: int | None  # 0-100, only when the evidence is sufficient
    confidence: Confidence | None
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
    trend: Trend
    attempt_count: int
    quiz_count: int
    question_count: int
    last_practiced_at: datetime | None
    contributions: Contributions


class CourseMasteryOut(BaseModel):
    course_id: str
    scoring_model_version: str
    computed_at: datetime
    formative_only: Literal[True] = True
    score: int | None
    score_reason: Literal["no_topics", "not_enough_topics", "low_coverage"] | None
    confidence: Confidence
    coverage: float
    total_topics: int
    measured_topics: int
    insufficient_evidence_topics: int
    latest_evidence_at: datetime | None
    strongest_topics: list[str]
    needs_review_topics: list[str]
    topics: list[TopicMasteryOut]


class EvidenceOut(BaseModel):
    observed_at: datetime
    quiz_id: str
    attempt_id: str
    question_id: str
    earned_points: float  # 1 for a right answer, 0 otherwise (the attempt was already submitted and graded)
    possible_points: float
    question_type: str
    difficulty: str
    difficulty_weight: float
    repeat: bool
    repeat_weight: float


class TopicDetailOut(BaseModel):
    course_id: str
    scoring_model_version: str
    computed_at: datetime
    formative_only: Literal[True] = True
    topic: TopicMasteryOut
    items: list[EvidenceOut]  # the topic's graded answers, newest first
    items_total: int
    limit: int
    offset: int


def _topic_out(view: TopicView) -> TopicMasteryOut:
    s: TopicScore = view.score
    return TopicMasteryOut(
        topic_id=view.topic.id, name=view.topic.canonical_name, status=s.status, score=s.score,
        confidence=s.confidence, evidence_count=s.evidence_count, distinct_questions=s.distinct_questions,
        minimum_questions=s.minimum_questions, earned_points=s.earned_points, possible_points=s.possible_points,
        weighted_earned=s.weighted_earned, weighted_possible=s.weighted_possible,
        weighted_accuracy=s.weighted_accuracy, recent_accuracy=s.recent_accuracy, consistency=s.consistency,
        freshness=s.freshness, trend=s.trend, attempt_count=s.attempt_count, quiz_count=s.quiz_count,
        question_count=view.question_count, last_practiced_at=s.last_practiced_at,
        contributions=Contributions(**{k: s.contributions.get(k) for k in ("accuracy", "recency", "stability")}))


@router.get("/courses/{course_id}/topics", response_model=TopicList)
def list_topics(course_id: Id, user: CurrentUser, session: DbSession,
                limit: Annotated[int, Query(ge=1, le=100)] = 50,
                offset: Annotated[int, Query(ge=0, le=100_000)] = 0) -> TopicList:
    course = get_owned(session, Course, course_id, user.id, resource="course")
    rows = known_topics(session, user, course)
    page = rows[offset:offset + limit]
    return TopicList(items=[TopicOut(id=t.id, name=t.canonical_name, question_count=q, evidence_count=e)
                            for t, q, e in page], limit=limit, offset=offset)


@router.get("/courses/{course_id}/mastery", response_model=CourseMasteryOut)
def get_course_mastery(course_id: Id, request: Request, user: CurrentUser, session: DbSession) -> CourseMasteryOut:
    now = request.app.state.clock.now()
    course, summary, views = course_mastery(session, user, course_id, now)
    return CourseMasteryOut(
        course_id=course.id, scoring_model_version=MASTERY_V1.version, computed_at=now, score=summary.score,
        score_reason=summary.score_reason, confidence=summary.confidence, coverage=summary.coverage,
        total_topics=summary.known_topics, measured_topics=summary.measured_topics,
        insufficient_evidence_topics=summary.insufficient_topics, latest_evidence_at=summary.latest_evidence_at,
        strongest_topics=summary.strongest, needs_review_topics=summary.needs_review,
        topics=[_topic_out(v) for v in views])


@router.get("/courses/{course_id}/mastery/topics/{topic_id}", response_model=TopicDetailOut)
def get_topic_mastery(course_id: Id, topic_id: Id, request: Request, user: CurrentUser, session: DbSession,
                      limit: Annotated[int, Query(ge=1, le=100)] = 50,
                      offset: Annotated[int, Query(ge=0, le=100_000)] = 0) -> TopicDetailOut:
    now = request.app.state.clock.now()
    view, evidence = topic_mastery(session, user, course_id, topic_id, now)
    weights = evidence_weights(evidence)
    page: list[Evidence] = evidence[offset:offset + limit]
    return TopicDetailOut(
        course_id=view.topic.course_id, scoring_model_version=MASTERY_V1.version, computed_at=now,
        topic=_topic_out(view), items_total=len(evidence), limit=limit, offset=offset,
        items=[EvidenceOut(observed_at=e.observed_at, quiz_id=e.quiz_id, attempt_id=e.attempt_id,
                           question_id=e.question_id, earned_points=1.0 if e.correct else 0.0, possible_points=1.0,
                           question_type=e.question_type,
                              difficulty=e.difficulty, **weights[e.event_id]) for e in page])
