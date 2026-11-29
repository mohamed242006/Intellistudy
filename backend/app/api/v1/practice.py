"""Personalized practice: the plan preview and the personalized quiz (Sprint 3; docs/MASTERY_MODEL.md §14).

The plan is computed by the backend (``backend.app.services.practice``), never guessed by the client. While team
decision T-7 is not accepted, ``personalized_practice_enabled`` is off: the preview still explains what is needed
and what the plan would be, and creation answers 409 ``decision_not_enabled``. A normal quiz is always available.
Owner only: the course, every topic and every document must be the caller's (otherwise the generic 404).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request, Response, status
from pydantic import BaseModel, Field, StringConstraints

from backend.app.api.deps import CurrentUser, DbSession
from backend.app.api.v1.generation import (
    Generation,
    Id,
    PlannedTopic,
    QuestionType,
    QuizOut,
    _quiz,
)
from backend.app.api.v1.schemas import RequestModel
from backend.app.services.generation import MAX_QUIZ_DOCUMENTS
from backend.app.services.practice import MODES, Plan, build_plan
from backend.app.services.quizgen import MAX_QUESTIONS, MIN_QUESTIONS

router = APIRouter(tags=["practice"])

Mode = Literal["balanced", "weakest", "focused"]
Reason = Literal["no_evidence", "insufficient_evidence", "source_unavailable", "too_few_topics",
                 "no_eligible_topics", "decision_not_enabled", "eligible"]
MAX_SELECTED_TOPICS = 20


class TopicEligibilityOut(BaseModel):
    topic_id: str
    name: str
    eligible: bool
    reason: Literal["needs_review", "developing", "strong", "insufficient_evidence", "source_unavailable"]
    score: int | None
    confidence: Literal["low", "medium", "high"] | None
    distinct_questions: int
    minimum_questions: int
    evidence_count: int
    last_practiced_at: datetime | None
    document_ids: list[str]


class PracticePlanOut(BaseModel):
    course_id: str
    enabled: bool
    eligible: bool
    reason: Reason
    message: str
    strategy_version: str
    scoring_model_version: str
    formative_only: Literal[True] = True
    mode: Mode
    question_count: int
    question_types: list[QuestionType]
    allocations: list[PlannedTopic]
    topics: list[TopicEligibilityOut]
    document_ids: list[str]


class PersonalizedQuizCreate(RequestModel):
    question_count: Annotated[int, Field(ge=MIN_QUESTIONS, le=MAX_QUESTIONS)] = 10
    question_types: Annotated[list[QuestionType], Field(min_length=1, max_length=2,
                                                        default_factory=lambda: ["mcq", "true_false"])]
    mode: Mode = "balanced"
    topic_ids: Annotated[list[str], Field(max_length=MAX_SELECTED_TOPICS)] = Field(default_factory=list)
    document_ids: Annotated[list[str], Field(max_length=MAX_QUIZ_DOCUMENTS)] = Field(default_factory=list)
    title: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None


class PersonalizedQuizOut(BaseModel):
    quiz: QuizOut
    plan: PracticePlanOut


def _plan_out(course_id: str, plan: Plan) -> PracticePlanOut:
    from dataclasses import asdict

    return PracticePlanOut(course_id=course_id, enabled=plan.enabled, eligible=plan.eligible, reason=plan.reason,
                           message=plan.message, strategy_version=plan.strategy_version,
                           scoring_model_version=plan.scoring_model_version, mode=plan.mode,
                           question_count=plan.question_count, question_types=plan.question_types,
                           allocations=[PlannedTopic(**asdict(a)) for a in plan.allocations],
                           topics=[TopicEligibilityOut(**asdict(t)) for t in plan.topics],
                           document_ids=plan.document_ids)


@router.get("/courses/{course_id}/practice/plan", response_model=PracticePlanOut)
def get_practice_plan(course_id: Id, request: Request, user: CurrentUser, session: DbSession,
                      question_count: Annotated[int, Query(ge=MIN_QUESTIONS, le=MAX_QUESTIONS)] = 10,
                      mode: Annotated[Mode, Query()] = "balanced",
                      question_types: Annotated[list[QuestionType] | None, Query(max_length=2)] = None,
                      topic_ids: Annotated[list[str] | None, Query(max_length=MAX_SELECTED_TOPICS)] = None,
                      document_ids: Annotated[list[str] | None, Query(max_length=MAX_QUIZ_DOCUMENTS)] = None,
                      ) -> PracticePlanOut:
    """Eligibility and the deterministic plan for this course; no model call, nothing written."""
    settings = request.app.state.settings
    plan = build_plan(session, user, course_id, request.app.state.clock.now(),
                      enabled=settings.personalized_practice_enabled, count=question_count,
                      types=question_types or ["mcq", "true_false"], mode=mode if mode in MODES else "balanced",
                      topic_ids=topic_ids or [], document_ids=document_ids or [])
    return _plan_out(course_id, plan)


@router.post("/courses/{course_id}/quizzes/personalized", status_code=status.HTTP_202_ACCEPTED,
             response_model=PersonalizedQuizOut)
def create_personalized_quiz(course_id: Id, body: PersonalizedQuizCreate, response: Response, user: CurrentUser,
                             session: DbSession, service: Generation) -> PersonalizedQuizOut:
    code, quiz, plan = service.create_personalized_quiz(
        session, user, course_id, count=body.question_count, types=body.question_types, mode=body.mode,
        topic_ids=body.topic_ids, document_ids=body.document_ids, title=body.title)
    response.status_code = code  # 200: an identical request already in flight (the same quiz)
    return PersonalizedQuizOut(quiz=QuizOut(**_quiz(quiz, service.source_ids(session, quiz))),
                               plan=_plan_out(course_id, plan))
