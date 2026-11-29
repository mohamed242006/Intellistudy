"""Personalized practice: eligibility and the ``personalized_practice_v1`` allocation (Sprint 3).

Normative text: docs/MASTERY_MODEL.md section 14 and docs/TEAM_DECISION_T-7.md. Practice is formative only: it never
changes a grade, a quiz score or a mastery score, and a normal quiz is always available instead.

Everything here is computed locally from the caller's own course data (mastery_v1 on read, topic mappings, ready
documents); no model is called and no other course or user is consulted. The plan is deterministic for the same data,
request and ``as_of`` time, and is persisted with the quiz it creates, so the quiz stays explainable later.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.errors import ApiError, not_found
from backend.app.db.models import (
    Course,
    CourseTopic,
    Document,
    DocumentStatus,
    QuizQuestion,
    QuizSource,
    User,
)
from backend.app.services.mastery import MASTERY_V1, TopicView, course_mastery
from backend.app.services.ownership import get_owned, is_canonical_id

MODES = ("balanced", "weakest", "focused")


@dataclass(frozen=True, slots=True)
class PracticePolicy:
    """Every parameter of one allocation strategy. Initial choices, not fitted to learning outcomes."""

    version: str = "personalized_practice_v1"
    #: balanced mode: shares of the questions by reason, in priority order (also the tie-break order)
    shares: tuple[tuple[str, float], ...] = (("needs_review", 0.5), ("developing", 0.3), ("spaced_review", 0.2))
    spaced_after_days: float = 14.0  # a measured topic not practised for this long is due for spaced review
    min_topics: int = 2  # balanced and weakest modes never target a single topic (focused mode may)
    max_topics: int = 6
    max_stems_avoided: int = 12


PRACTICE_V1 = PracticePolicy()

MESSAGES = {
    "no_evidence": "Take a quiz in this course first: personalized practice is built from your submitted answers.",
    "insufficient_evidence": "No topic has enough evidence yet. Answer at least 3 different questions on a topic to "
                             "measure it.",
    "source_unavailable": "The documents your measured topics come from are not available. Add or reprocess them.",
    "too_few_topics": "Personalized practice needs at least 2 measured topics. Choose focused practice on one topic, "
                      "or take another quiz.",
    "no_eligible_topics": "None of the selected topics can be practised yet.",
    "decision_not_enabled": "Personalized practice is not switched on yet. It waits for team decision T-7. You can "
                            "still take a normal quiz.",
    "eligible": "Ready: the plan below explains every topic.",
}


@dataclass(slots=True)
class TopicEligibility:
    topic_id: str
    name: str
    eligible: bool
    reason: str  # needs_review | developing | strong (eligible) or insufficient_evidence | source_unavailable
    score: int | None
    confidence: str | None
    distinct_questions: int
    minimum_questions: int
    evidence_count: int
    last_practiced_at: datetime | None
    document_ids: list[str]


@dataclass(slots=True)
class Allocation:
    topic_id: str
    name: str
    questions: int
    reason: str  # needs_review | developing | spaced_review | selected
    score: int | None
    confidence: str | None
    evidence_count: int
    document_ids: list[str]


@dataclass(slots=True)
class Plan:
    enabled: bool
    eligible: bool
    reason: str
    message: str
    strategy_version: str
    scoring_model_version: str
    mode: str
    question_count: int
    question_types: list[str]
    allocations: list[Allocation] = field(default_factory=list)
    topics: list[TopicEligibility] = field(default_factory=list)
    document_ids: list[str] = field(default_factory=list)

    def snapshot(self, as_of: datetime) -> dict[str, Any]:
        """What is persisted with a personalized quiz: the plan and the mastery snapshot it used, no answers."""
        return {"strategy_version": self.strategy_version, "scoring_model_version": self.scoring_model_version,
                "mode": self.mode, "question_count": self.question_count, "question_types": self.question_types,
                "planned_at": as_of.isoformat(), "allocations": [asdict(a) for a in self.allocations],
                "document_ids": self.document_ids}

    def key(self) -> str:
        """Identity of the request: equal plans are one in-flight quiz (partial unique index, migration 0011)."""
        body = {"mode": self.mode, "count": self.question_count, "types": self.question_types,
                "allocations": [(a.topic_id, a.questions) for a in self.allocations]}
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


# --------------------------------------------------------------------------------------------- allocation
def largest_remainder(total: int, weights: Sequence[float]) -> list[int]:
    """Integers summing to ``total`` proportional to ``weights``; remainders go to the largest fraction, ties to the
    earlier position. Deterministic."""
    if total <= 0 or not weights or sum(weights) <= 0:
        return [0] * len(weights)
    raw = [total * w / sum(weights) for w in weights]
    out = [math.floor(r) for r in raw]
    order = sorted(range(len(raw)), key=lambda i: (-(raw[i] - out[i]), i))
    for i in order[:total - sum(out)]:
        out[i] += 1
    return out


def _spread(count: int, topics: Sequence[TopicEligibility]) -> list[tuple[TopicEligibility, int]]:
    """Round-robin ``count`` questions over ``topics`` in order: the first topics get the extra ones."""
    if not topics or count <= 0:
        return []
    base, extra = divmod(count, len(topics))
    return [(t, base + (1 if i < extra else 0)) for i, t in enumerate(topics) if base + (1 if i < extra else 0) > 0]


def allocate(topics: Sequence[TopicEligibility], count: int, mode: str, as_of: datetime,
             selected: Sequence[str] = (), policy: PracticePolicy = PRACTICE_V1) -> list[Allocation]:
    """The per-topic plan for eligible ``topics``. Only measured topics with sources are ever targeted."""
    eligible = [t for t in topics if t.eligible]
    by_score = sorted(eligible, key=lambda t: (t.score if t.score is not None else 101, -t.distinct_questions,
                                               t.topic_id))
    if mode == "focused":
        chosen = [t for t in by_score if t.topic_id in set(selected)][:policy.max_topics]
        return [_allocation(t, n, "selected") for t, n in _spread(count, chosen)]
    review = [t for t in by_score if t.reason == "needs_review"]
    developing = [t for t in by_score if t.reason == "developing"]
    if mode == "weakest":
        pool = (review + developing)[:policy.max_topics]
        return [_allocation(t, n, t.reason) for t, n in _spread(count, pool)]
    used = {t.topic_id for t in review + developing}
    spaced = sorted((t for t in eligible if t.topic_id not in used and t.last_practiced_at is not None
                     and (as_of - t.last_practiced_at).total_seconds() >= policy.spaced_after_days * 86400),
                    key=lambda t: (t.last_practiced_at, t.topic_id))
    buckets = {"needs_review": review, "developing": developing, "spaced_review": spaced}
    shares = [(name, share) for name, share in policy.shares if buckets[name]]
    if not shares:  # only strong, recently practised topics: spread over them as spaced review
        return [_allocation(t, n, "spaced_review") for t, n in _spread(count, by_score[:policy.max_topics])]
    quotas = largest_remainder(count, [s for _, s in shares])
    out: list[Allocation] = []
    budget = policy.max_topics
    for (name, _), quota in zip(shares, quotas, strict=True):
        pool = buckets[name][:max(1, min(budget, quota))]
        budget -= len(pool)
        out.extend(_allocation(t, n, name) for t, n in _spread(quota, pool))
    return out


def _allocation(topic: TopicEligibility, questions: int, reason: str) -> Allocation:
    return Allocation(topic.topic_id, topic.name, questions, reason, topic.score, topic.confidence,
                      topic.evidence_count, list(topic.document_ids))


# ------------------------------------------------------------------------------------------- eligibility
def _topic_documents(session: Session, user: User, course: Course) -> dict[str, set[str]]:
    """The source documents of the quizzes each topic's current questions belong to, owner and course scoped.

    Quiz-level sources, not the answer-key table (which only grading and generation may read: G4-KEY-03): a topic
    from a two-document quiz gets both documents, and the topic-strict generation discards off-topic questions."""
    rows = session.execute(select(QuizQuestion.topic_id, QuizSource.document_id)
                           .join(QuizSource, QuizSource.quiz_id == QuizQuestion.quiz_id)
                           .join(CourseTopic, CourseTopic.id == QuizQuestion.topic_id)
                           .where(QuizQuestion.owner_id == user.id, QuizSource.owner_id == user.id,
                                  CourseTopic.course_id == course.id, CourseTopic.owner_id == user.id)).all()
    out: dict[str, set[str]] = defaultdict(set)
    for topic_id, document_id in rows:
        out[str(topic_id)].add(str(document_id))
    return out


def _ready_documents(session: Session, user: User, course: Course) -> set[str]:
    return set(session.scalars(select(Document.id).where(Document.owner_id == user.id, Document.course_id == course.id,
                                                         Document.status == DocumentStatus.READY.value)))


def _owned_ids(session: Session, user: User, course: Course, model: Any, ids: Sequence[str]) -> list[str]:
    """``ids`` when every one is the caller's and in this course; otherwise the generic 404 (no partial success)."""
    unique = list(dict.fromkeys(ids))
    if not all(isinstance(i, str) and is_canonical_id(i) for i in unique):
        raise not_found()
    found = set(session.scalars(select(model.id).where(model.id.in_(unique), model.owner_id == user.id,
                                                       model.course_id == course.id)))
    if found != set(unique):
        raise not_found()
    return unique


def build_plan(session: Session, user: User, course_id: str, as_of: datetime, *, enabled: bool, count: int = 10,
               types: Sequence[str] = ("mcq", "true_false"), mode: str = "balanced", topic_ids: Sequence[str] = (),
               document_ids: Sequence[str] = (), policy: PracticePolicy = PRACTICE_V1) -> Plan:
    """Eligibility and allocation for one request. Data reasons come first, ``decision_not_enabled`` last, so the
    student always learns what is actually missing."""
    if mode not in MODES:
        raise ApiError(422, "Unknown practice mode.", code="validation_error")
    course, _, views = course_mastery(session, user, course_id, as_of)
    selected_topics = _owned_ids(session, user, course, CourseTopic, topic_ids)
    selected_docs = _owned_ids(session, user, course, Document, document_ids)
    ready = _ready_documents(session, user, course)
    scope = ready & set(selected_docs) if selected_docs else ready
    documents = _topic_documents(session, user, course)
    topics = [_eligibility(v, sorted(documents.get(v.topic.id, set()) & scope)) for v in views]
    plan = Plan(enabled=enabled, eligible=False, reason="", message="", strategy_version=policy.version,
                scoring_model_version=MASTERY_V1.version, mode=mode, question_count=count,
                question_types=list(dict.fromkeys(types)), topics=topics)
    known = {t.topic_id for t in topics}
    if any(t not in known for t in selected_topics):
        raise not_found()  # a topic of this course with no question or evidence left: like an unknown one
    measured = [t for t in topics if t.score is not None]
    eligible = [t for t in topics if t.eligible]
    if mode != "focused" and selected_topics:
        eligible = [t for t in eligible if t.topic_id in set(selected_topics)]
    if not any(v.score.evidence_count for v in views):
        reason = "no_evidence"
    elif not measured:
        reason = "insufficient_evidence"
    elif not [t for t in measured if t.document_ids]:
        reason = "source_unavailable"
    elif mode == "focused" and not [t for t in eligible if t.topic_id in set(selected_topics)]:
        reason = "no_eligible_topics"
    elif mode != "focused" and len(eligible) < policy.min_topics:
        reason = "too_few_topics"
    elif not enabled:
        reason = "decision_not_enabled"
    else:
        reason = "eligible"
    plan.reason, plan.message = reason, MESSAGES[reason]
    if reason in ("eligible", "decision_not_enabled"):  # the preview shows the plan even while switched off
        plan.allocations = allocate(eligible, count, mode, as_of, selected_topics, policy)
        plan.document_ids = sorted({d for a in plan.allocations for d in a.document_ids})
    plan.eligible = reason == "eligible" and bool(plan.allocations)
    return plan


def _eligibility(view: TopicView, documents: list[str]) -> TopicEligibility:
    s = view.score
    if s.score is None:
        reason, ok = "insufficient_evidence", False
    elif not documents:
        reason, ok = "source_unavailable", False
    else:
        reason = "needs_review" if s.status == "needs_review" else "strong" if s.status == "strong" else "developing"
        ok = True
    return TopicEligibility(view.topic.id, view.topic.canonical_name, ok, reason, s.score, s.confidence,
                            s.distinct_questions, s.minimum_questions, s.evidence_count, s.last_practiced_at,
                            documents)


def previous_stems(session: Session, owner_id: str, topic_id: str, limit: int) -> list[str]:
    """Stems of the topic's existing questions, so a personalized quiz does not repeat them (bounded)."""
    return list(session.scalars(select(QuizQuestion.stem).where(QuizQuestion.owner_id == owner_id,
                                                                QuizQuestion.topic_id == topic_id)
                                .order_by(QuizQuestion.id).limit(limit)))


def owned_course(session: Session, user: User, course_id: str) -> Course:
    return get_owned(session, Course, course_id, user.id, resource="course")
