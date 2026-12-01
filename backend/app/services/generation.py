"""Summaries and quizzes: requests, background generation and the deletion rules (M4; docs/M4_RELEASE_GATE.md).

* :class:`GenerationService` answers the API. A request is checked in this order: ownership (same 404) -> document /
  source readiness (409) -> stored summary returned as is (T-4) or an in-flight generation reused (CAC-02) -> provider
  configured (503, D-4) -> rate limit (9a) -> token budget with a cost estimate (BUD-01/02) -> job queued (202, D-2).
* :class:`GenerationRunner` runs queued jobs on its own thread (ingestion keeps its runner). Every model call goes
  through the usage ledger with a budget check before each call (BUD-03). Results are written in one transaction only
  after the sources were re-read and found still ``ready`` (DEL-04); nothing partial is ever stored (PRV-01..03).
* ``lifecycle.on_document_purged`` applies team decisions T-1..T-3 when a document row is deleted.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from ai.answering.llm import LLMError
from backend.app.core.clock import Clock
from backend.app.core.config import Settings
from backend.app.core.errors import ApiError, not_found
from backend.app.core.logging import security_event
from backend.app.core.metrics import JOB_BUCKETS_MS, REGISTRY, job_event
from backend.app.core.ratelimit import LIMITS, RateLimiter, enforce
from backend.app.db.models import (
    Course,
    CourseSummary,
    CourseSummarySource,
    CourseSummaryStatus,
    Document,
    DocumentStatus,
    GenerationJob,
    GenerationKind,
    JobStatus,
    Quiz,
    QuizAnswerKey,
    QuizQuestion,
    QuizSource,
    QuizStatus,
    Summary,
    UsageFeature,
    User,
)
from backend.app.services import quizgen, summaries
from backend.app.services.ai_container import AIContainer
from backend.app.services.chat import SafeLLM
from backend.app.services.lifecycle import clear_questions, delete_attempts, expire_attempts
from backend.app.services.ownership import get_owned
from backend.app.services.queueing import fair_next
from backend.app.services.retrieval import ScopedRetrieval, ready_document_ids
from backend.app.services.sources import Section, SourceUnavailable, load_sections
from backend.app.services.topics import (
    owned_topic,
    prune_orphan_topics,
    ranked_topic_candidates,
    record_alias,
    resolve_topic,
)
from backend.app.services.usage import BudgetExhausted, DeadlineExceeded, MeteredLLM, UsageLedger

logger = logging.getLogger(__name__)

ACTIVE = (JobStatus.QUEUED.value, JobStatus.RUNNING.value)
MAX_QUIZ_DOCUMENTS = 20
#: documents in one combined summary: the same ceiling as a quiz; the token budget estimate bounds the total text
MAX_SUMMARY_DOCUMENTS = 20
QUIZ_NOTICE = "Your materials supported {count} good questions instead of the {requested} requested."


def course_summary_key(document_ids: Sequence[str]) -> str:
    """Identity of a combined-summary request: its ordered document ids (S1-05; mirrored in migration 0009)."""
    return hashlib.sha256("|".join(document_ids).encode("ascii")).hexdigest()


def _deduplicated(session: Session, user: User, target: str, target_id: str) -> None:
    """A concurrent identical request won the partial unique index (S1-05): undo this one, keep the winner's job."""
    session.rollback()
    job_event("deduplicated", "quiz" if target.endswith("quiz") else target)
    security_event("generation_deduplicated", level=logging.INFO, user_id=user.id, target=target, target_id=target_id)


def _llm_unavailable() -> ApiError:
    return ApiError(503, "The AI service is not configured. Stored summaries and quizzes stay available.",
                    code="llm_unavailable")


# ============================================================================================ API service
class GenerationService:
    def __init__(self, settings: Settings, ai: AIContainer, limiter: RateLimiter, clock: Clock, ledger: UsageLedger,
                 runner: GenerationRunner) -> None:
        self._settings = settings
        self._ai = ai
        self._limiter = limiter
        self._clock = clock
        self._ledger = ledger
        self._runner = runner
        self._scoped = ScopedRetrieval(ai)

    # ------------------------------------------------------------------------------------------ summaries
    def _document(self, session: Session, user: User, document_id: str) -> Document:
        document = get_owned(session, Document, document_id, user.id, resource="document")
        if document.status == DocumentStatus.DELETING.value:
            raise not_found()
        return document

    def get_summary(self, session: Session, user: User, document_id: str) -> dict[str, Any]:
        document = self._document(session, user, document_id)
        view = self._summary_view(session, user, document)
        if view is None:
            raise not_found()
        return view

    def request_summary(self, session: Session, user: User, document_id: str, *, regenerate: bool
                        ) -> tuple[int, dict[str, Any]]:
        document = self._document(session, user, document_id)
        if document.status != DocumentStatus.READY.value:
            raise ApiError(409, "This document is not ready yet.", code="document_not_ready")
        stored = self._stored_summary(session, user, document.id)
        if stored is not None and not regenerate:
            return 200, self._view_or_fail(session, user, document)  # T-4: no job, no model call, no budget use
        if self._active_job(session, user, document_id=document.id) is not None:
            job_event("deduplicated", "summary")  # an identical generation is already queued or running
        else:
            self._require_provider()
            document_id, course_id = document.id, document.course_id
            # Claim first, charge second (S1-05): the partial unique index decides which concurrent identical request
            # creates the job; only that one then uses a rate-limit slot and passes the budget check.
            session.add(GenerationJob(owner_id=user.id, course_id=course_id, kind=GenerationKind.SUMMARY.value,
                                      document_id=document_id, status=JobStatus.QUEUED.value))
            try:
                session.flush()
            except IntegrityError:
                _deduplicated(session, user, "summary", document_id)
                return 202, self._view_or_fail(session, user, document)
            try:
                self._check_queue(session, user, "summary", pending=1)  # before the rate limit: costs no slot
                enforce(self._limiter, LIMITS["summary:user"], user.id, actor=user.id)
                sections = load_sections(session, self._ai, user.id, course_id, document_id)
                self._ledger.check(session, user.id, estimated=summaries.estimate_tokens(
                    sections, self._settings.summary_batch_tokens, self._settings.summary_max_tokens))
            except BaseException:
                session.rollback()  # no job without admission
                raise
            session.commit()
            job_event("admitted", "summary")
            self._runner.notify()
        return 202, self._view_or_fail(session, user, document)

    def _view_or_fail(self, session: Session, user: User, document: Document) -> dict[str, Any]:
        view = self._summary_view(session, user, document)
        if view is None:  # pragma: no cover - a job or a summary exists at this point
            raise not_found()
        return view

    def _stored_summary(self, session: Session, user: User, document_id: str) -> Summary | None:
        return session.scalars(select(Summary).where(Summary.document_id == document_id,
                                                     Summary.owner_id == user.id)).one_or_none()

    def _active_job(self, session: Session, user: User, *, document_id: str | None = None,
                    quiz_id: str | None = None) -> GenerationJob | None:
        query = select(GenerationJob).where(GenerationJob.owner_id == user.id, GenerationJob.status.in_(ACTIVE))
        query = query.where(GenerationJob.document_id == document_id) if document_id else \
            query.where(GenerationJob.quiz_id == quiz_id)
        return session.scalars(query.limit(1)).first()

    def _summary_view(self, session: Session, user: User, document: Document) -> dict[str, Any] | None:
        stored = self._stored_summary(session, user, document.id)
        jobs = list(session.scalars(select(GenerationJob).where(
            GenerationJob.owner_id == user.id, GenerationJob.document_id == document.id,
            GenerationJob.kind == GenerationKind.SUMMARY.value).order_by(GenerationJob.created_at.desc(),
                                                                         GenerationJob.id).limit(5)))
        pending = any(j.status in ACTIVE for j in jobs)
        failed = next((j for j in jobs if j.status == JobStatus.FAILED.value), None)
        latest = jobs[0] if jobs else None
        error = failed.error_code if failed is not None and latest is failed else None
        if stored is None and not pending and error is None:
            return None
        status = "ready" if stored is not None else "generating" if pending else "failed"
        view: dict[str, Any] = {"document_id": document.id, "status": status, "pending": pending, "error_code": error,
                                "sections": [], "citations": [], "warnings": [], "grounding": None, "chunk_count": None,
                                "model": None, "generated_at": None}
        if stored is not None:
            view.update(sections=stored.sections, citations=stored.citations, warnings=stored.warnings,
                        grounding=stored.grounding, chunk_count=stored.chunk_count, model=stored.model,
                        generated_at=stored.generated_at)
        return view

    # ------------------------------------------------------------------------------- combined summaries
    def request_course_summary(self, session: Session, user: User, course_id: str, document_ids: Sequence[str],
                               title: str | None) -> tuple[int, CourseSummary]:
        """One summary grounded in several documents. Checked in order: ownership of the course (404) -> every id
        canonical, owned, in this course and not being deleted (one generic 404, no hint which) -> no duplicates
        (422) -> at most MAX_SUMMARY_DOCUMENTS (422) -> every document ready (409) -> an identical generation in
        flight is reused (200) -> provider, rate limit, token budget (as a single summary) -> job queued (202)."""
        course, _ = self._scoped.resolve_scope(session, user, course_id, None)
        requested = list(document_ids)
        if len(set(requested)) != len(requested):
            raise ApiError(422, "Each document can be selected only once.", code="duplicate_documents")
        if not requested:
            raise ApiError(422, "Select at least one document.", code="validation_error")
        if len(requested) > MAX_SUMMARY_DOCUMENTS:
            raise ApiError(422, f"Select at most {MAX_SUMMARY_DOCUMENTS} documents for one summary.",
                           code="too_many_documents")
        owned = {d.id: d for d in session.scalars(select(Document).where(
            Document.owner_id == user.id, Document.course_id == course.id, Document.id.in_(requested),
            Document.status != DocumentStatus.DELETING.value))}
        if any(d not in owned for d in requested):
            raise not_found()
        if any(owned[d].status != DocumentStatus.READY.value for d in requested):
            raise ApiError(409, "A selected document is not ready.", code="document_not_ready")
        existing = self._active_course_summary(session, user, course.id, requested)
        if existing is not None:
            job_event("deduplicated", "course_summary")
            return 200, existing  # a repeated request does not start a second generation (CAC-02)
        self._require_provider()
        names = [owned[d].file_name for d in requested]
        default_title = f"Summary of {len(requested)} files" if len(requested) > 1 else f"Summary of {names[0]}"
        course_id = course.id
        summary = CourseSummary(owner_id=user.id, course_id=course_id, title=((title or "").strip() or default_title)[:200],
                                status=CourseSummaryStatus.GENERATING.value, sections=[], citations=[], warnings=[],
                                dedupe_key=course_summary_key(requested))
        try:  # claim first, charge second (S1-05), as for a single summary
            session.add(summary)
            session.flush()
        except IntegrityError:
            _deduplicated(session, user, "course_summary", course_id)
            winner = self._active_course_summary(session, user, course_id, requested)
            if winner is None:  # pragma: no cover - the winner finished between our insert and this read
                raise
            return 200, winner
        try:
            self._check_queue(session, user, "course_summary")  # the claimed summary row has no job yet
            enforce(self._limiter, LIMITS["summary:user"], user.id, actor=user.id)
            sections = [s for d in requested for s in load_sections(session, self._ai, user.id, course_id, d)]
            self._ledger.check(session, user.id, estimated=summaries.estimate_tokens(
                sections, self._settings.summary_batch_tokens, self._settings.summary_max_tokens))
            session.add_all(CourseSummarySource(summary_id=summary.id, owner_id=user.id, document_id=d, position=i)
                            for i, d in enumerate(requested))
            session.add(GenerationJob(owner_id=user.id, course_id=course_id, kind=GenerationKind.COURSE_SUMMARY.value,
                                      course_summary_id=summary.id, status=JobStatus.QUEUED.value))
            session.commit()
        except BaseException:
            session.rollback()  # no summary row, sources or job without admission
            raise
        job_event("admitted", "course_summary")
        self._runner.notify()
        return 202, summary

    def _active_course_summary(self, session: Session, user: User, course_id: str, document_ids: Sequence[str]
                               ) -> CourseSummary | None:
        return session.scalars(select(CourseSummary).where(
            CourseSummary.owner_id == user.id, CourseSummary.course_id == course_id,
            CourseSummary.status == CourseSummaryStatus.GENERATING.value,
            CourseSummary.dedupe_key == course_summary_key(list(document_ids)))).first()

    def course_summary_sources(self, session: Session, summary: CourseSummary) -> list[str]:
        return list(session.scalars(select(CourseSummarySource.document_id).where(
            CourseSummarySource.summary_id == summary.id).order_by(CourseSummarySource.position)))

    def get_course_summary(self, session: Session, user: User, summary_id: str) -> CourseSummary:
        return get_owned(session, CourseSummary, summary_id, user.id, resource="summary")

    def list_course_summaries(self, session: Session, user: User, course_id: str, *, limit: int, offset: int
                              ) -> list[CourseSummary]:
        course = get_owned(session, Course, course_id, user.id, resource="course")
        return list(session.scalars(select(CourseSummary).where(
            CourseSummary.owner_id == user.id, CourseSummary.course_id == course.id)
            .order_by(CourseSummary.created_at.desc(), CourseSummary.id).limit(limit).offset(offset)))

    def delete_course_summary(self, session: Session, user: User, summary_id: str) -> None:
        summary = get_owned(session, CourseSummary, summary_id, user.id, resource="summary")
        session.delete(summary)  # sources and its job cascade
        session.commit()

    def source_files(self, session: Session, user: User, document_ids: Sequence[str]) -> dict[str, str]:
        """Current file names of owned documents (for the summary's source list)."""
        if not document_ids:
            return {}
        rows = session.execute(select(Document.id, Document.file_name).where(
            Document.owner_id == user.id, Document.id.in_(list(document_ids))))
        return {row[0]: row[1] for row in rows}

    # -------------------------------------------------------------------------------------------- quizzes
    def create_quiz(self, session: Session, user: User, course_id: str, *, document_ids: Sequence[str] | None,
                    count: int, types: Sequence[str], title: str | None) -> Quiz:
        course, scope = self._scoped.resolve_scope(session, user, course_id, document_ids)
        if not scope:
            raise ApiError(409, "This course has no ready documents yet.", code="document_not_ready")
        if len(scope) > MAX_QUIZ_DOCUMENTS:
            raise ApiError(422, f"Select at most {MAX_QUIZ_DOCUMENTS} documents for one quiz.",
                           code="too_many_documents")
        ordered = sorted(scope)
        self._admit_quiz(session, user, course.id, ordered, count)
        quiz = Quiz(owner_id=user.id, course_id=course.id, title=(title or "Practice quiz").strip()[:200] or
                    "Practice quiz", status=QuizStatus.GENERATING.value, requested_count=count,
                    question_types=list(dict.fromkeys(types)), created_at=self._clock.now(),
                    updated_at=self._clock.now())
        session.add(quiz)
        session.flush()
        session.add_all(QuizSource(quiz_id=quiz.id, owner_id=user.id, document_id=d) for d in ordered)
        session.add(GenerationJob(owner_id=user.id, course_id=course.id, kind=GenerationKind.QUIZ.value,
                                  quiz_id=quiz.id, status=JobStatus.QUEUED.value))
        session.commit()
        job_event("admitted", "quiz")
        self._runner.notify()
        return quiz

    # ------------------------------------------------------------------------- personalized practice (Sprint 3)
    def create_personalized_quiz(self, session: Session, user: User, course_id: str, *, count: int,
                                 types: Sequence[str], mode: str, topic_ids: Sequence[str],
                                 document_ids: Sequence[str], title: str | None) -> tuple[int, Quiz, Any]:
        """A practice quiz from the caller's ``personalized_practice_v1`` plan (docs/MASTERY_MODEL.md §14).

        Checked in order: ownership of the course, topics and documents (one generic 404) -> the plan's eligibility
        (409 with its reason code, including ``decision_not_enabled`` while T-7 is not accepted) -> an identical
        in-flight request (200, the same quiz) -> provider, rate limit, token budget -> queued (202). Never falls back
        to a normal quiz under the personalized name.
        """
        from backend.app.services.practice import build_plan

        now = self._clock.now()
        plan = build_plan(session, user, course_id, now, enabled=self._settings.personalized_practice_enabled,
                          count=count, types=types, mode=mode, topic_ids=topic_ids, document_ids=document_ids)
        if not plan.eligible:
            raise ApiError(409, plan.message, code=plan.reason)
        self._require_provider()
        key = plan.key()
        in_flight = session.scalars(select(Quiz).where(
            Quiz.owner_id == user.id, Quiz.course_id == course_id, Quiz.plan_key == key,
            Quiz.status == QuizStatus.GENERATING.value)).first()
        if in_flight is not None:  # a replayed or repeated request: the same quiz, no second generation
            job_event("deduplicated", "quiz")
            return 200, in_flight, plan
        quiz = Quiz(owner_id=user.id, course_id=course_id,
                    title=(title or "Personalized practice").strip()[:200] or "Personalized practice",
                    status=QuizStatus.GENERATING.value, requested_count=count, question_types=plan.question_types,
                    generation_mode="personalized", practice_plan=plan.snapshot(now), plan_key=key,
                    created_at=now, updated_at=now)
        try:  # claim first, charge second (as S1-05): the partial unique index picks one of identical requests
            session.add(quiz)
            session.flush()
        except IntegrityError:
            _deduplicated(session, user, "personalized_quiz", course_id)
            winner = session.scalars(select(Quiz).where(Quiz.owner_id == user.id, Quiz.course_id == course_id,
                                                        Quiz.plan_key == key,
                                                        Quiz.status == QuizStatus.GENERATING.value)).first()
            if winner is None:  # pragma: no cover - the winner finished between our insert and this read
                raise
            return 200, winner, plan
        try:
            self._check_queue(session, user, "quiz")  # the claimed quiz row has no job yet
            enforce(self._limiter, LIMITS["quiz:user"], user.id, actor=user.id)
            self._ledger.check(session, user.id, estimated=sum(
                quizgen.estimate_tokens([], a.questions, batch_questions=self._settings.quiz_batch_questions,
                                        context_tokens=self._settings.quiz_context_tokens,
                                        max_tokens=self._settings.quiz_max_tokens) for a in plan.allocations))
            session.add_all(QuizSource(quiz_id=quiz.id, owner_id=user.id, document_id=d) for d in plan.document_ids)
            session.add(GenerationJob(owner_id=user.id, course_id=course_id, kind=GenerationKind.QUIZ.value,
                                      quiz_id=quiz.id, status=JobStatus.QUEUED.value))
            session.commit()
        except BaseException:
            session.rollback()  # no quiz, sources or job without admission
            raise
        job_event("admitted", "quiz")
        self._runner.notify()
        return 202, quiz, plan

    def regenerate_quiz(self, session: Session, user: User, quiz_id: str) -> Quiz:
        quiz = get_owned(session, Quiz, quiz_id, user.id, resource="quiz")
        if self._active_job(session, user, quiz_id=quiz.id) is not None:
            return quiz
        sources = self._source_ids(session, quiz)
        if not sources or ready_document_ids(session, user.id, quiz.course_id, within=set(sources)) != set(sources):
            raise ApiError(409, "A source document of this quiz is not ready.", code="document_not_ready")
        self._admit_quiz(session, user, quiz.course_id, sources, quiz.requested_count)
        expire_attempts(session, quiz.id, "quiz_regenerated")  # M5 D5-3; submitted attempts untouched (D5-11)
        quiz.generation += 1
        clear_questions(session, quiz.id)
        quiz.status, quiz.invalid_reason, quiz.error_code, quiz.notice = QuizStatus.GENERATING.value, None, None, None
        quiz.question_count = 0
        quiz_key = quiz.id
        session.add(GenerationJob(owner_id=user.id, course_id=quiz.course_id, kind=GenerationKind.QUIZ.value,
                                  quiz_id=quiz_key, status=JobStatus.QUEUED.value))
        try:
            session.commit()
        except IntegrityError:  # the questions cleared above are restored by the rollback
            _deduplicated(session, user, "quiz", quiz_key)
            return get_owned(session, Quiz, quiz_key, user.id, resource="quiz")
        job_event("admitted", "quiz")
        self._runner.notify()
        return quiz

    def _admit_quiz(self, session: Session, user: User, course_id: str, document_ids: Sequence[str], count: int
                    ) -> None:
        self._admit(session, user, LIMITS["quiz:user"])
        sections = quizgen.interleave([load_sections(session, self._ai, user.id, course_id, d) for d in document_ids])
        settings = self._settings
        self._ledger.check(session, user.id, estimated=quizgen.estimate_tokens(
            sections, count, batch_questions=settings.quiz_batch_questions, context_tokens=settings.quiz_context_tokens,
            max_tokens=settings.quiz_max_tokens))

    def _require_provider(self) -> None:
        if self._ai.provider is None:
            raise _llm_unavailable()

    def _admit(self, session: Session, user: User, limit: Any) -> None:
        self._require_provider()
        self._check_queue(session, user, "quiz")
        enforce(self._limiter, limit, user.id, actor=user.id)

    def _check_queue(self, session: Session, user: User, kind: str, *, pending: int = 0) -> None:
        """Backpressure before a new generation is charged (docs/PERFORMANCE_AND_CAPACITY.md).

        One generation worker serves every user. Without these bounds the queue grew without limit and one user could
        queue every job ahead of everyone else (B4: 59 queued, up to 27 s for a first result at 0.5 s per provider
        call). ``pending``: jobs of this very request already flushed (and so counted). Reused in-flight work never
        gets here. The counts are read, not locked, so concurrent admissions can pass a bound by at most the number
        of requests admitted at the same moment (admission slots); the bound stays finite.
        """
        settings = self._settings
        queued = session.scalar(select(func.count()).select_from(GenerationJob)
                                .where(GenerationJob.status == JobStatus.QUEUED.value)) or 0
        if queued - pending >= settings.max_queued_generation_jobs:
            job_event("rejected", kind, reason="global_cap")
            logger.warning("generation queue full (%d queued); new generation refused", queued)
            raise ApiError(503, "Generation is busy right now. Try again in a few minutes.", code="generation_busy",
                           headers={"Retry-After": "60"})
        active = session.scalar(select(func.count()).select_from(GenerationJob).where(
            GenerationJob.owner_id == user.id,
            GenerationJob.status.in_((JobStatus.QUEUED.value, JobStatus.RUNNING.value)))) or 0
        if active - pending >= settings.max_active_generation_jobs_per_user:
            job_event("rejected", kind, reason="user_cap")
            raise ApiError(429, "You already have several generations in progress. Try again when one finishes.",
                           code="too_many_jobs", headers={"Retry-After": "30"})

    def list_quizzes(self, session: Session, user: User, course_id: str, *, limit: int, offset: int) -> list[Quiz]:
        course, _ = self._scoped.resolve_scope(session, user, course_id)
        return list(session.scalars(select(Quiz).where(Quiz.owner_id == user.id, Quiz.course_id == course.id)
                                    .order_by(Quiz.created_at.desc(), Quiz.id).limit(limit).offset(offset)))

    def get_quiz(self, session: Session, user: User, quiz_id: str) -> tuple[Quiz, list[QuizQuestion], list[str]]:
        quiz = get_owned(session, Quiz, quiz_id, user.id, resource="quiz")
        questions: list[QuizQuestion] = []
        if quiz.status == QuizStatus.READY.value:  # an invalid quiz shows no questions (KEY-06)
            questions = list(session.scalars(select(QuizQuestion).where(
                QuizQuestion.quiz_id == quiz.id, QuizQuestion.owner_id == user.id).order_by(QuizQuestion.position)))
        return quiz, questions, self._source_ids(session, quiz)

    def source_ids(self, session: Session, quiz: Quiz) -> list[str]:
        return self._source_ids(session, quiz)

    def source_ids_many(self, session: Session, quizzes: Sequence[Quiz]) -> dict[str, list[str]]:
        """Source documents of a page of quizzes in one query (the list used one query per quiz: N+1)."""
        out: dict[str, list[str]] = {q.id: [] for q in quizzes}
        if not quizzes:
            return out
        owner = quizzes[0].owner_id
        rows = session.execute(select(QuizSource.quiz_id, QuizSource.document_id).where(
            QuizSource.quiz_id.in_(list(out)), QuizSource.owner_id == owner).order_by(QuizSource.document_id))
        for quiz_id, document_id in rows:
            out[quiz_id].append(document_id)
        return out

    def _source_ids(self, session: Session, quiz: Quiz) -> list[str]:
        return list(session.scalars(select(QuizSource.document_id).where(
            QuizSource.quiz_id == quiz.id, QuizSource.owner_id == quiz.owner_id).order_by(QuizSource.document_id)))

    def delete_quiz(self, session: Session, user: User, quiz_id: str) -> None:
        quiz = get_owned(session, Quiz, quiz_id, user.id, resource="quiz")
        delete_attempts(session, quiz.id)  # M5 D5-5; their mastery events cascade with the results (Sprint 2)
        course_id = quiz.course_id
        session.delete(quiz)  # questions, answer keys, sources and jobs cascade
        session.flush()
        prune_orphan_topics(session, course_id)  # no topic outlives the questions and evidence it came from
        session.commit()


# ============================================================================================ runner
class _Discard(Exception):
    """The target was deleted or changed while the job ran: drop the result silently."""


class GenerationRunner:
    def __init__(self, settings: Settings, session_factory: sessionmaker[Session], ai: AIContainer, clock: Clock,
                 ledger: UsageLedger) -> None:
        self._settings = settings
        self._sessions = session_factory
        self._ai = ai
        self._clock = clock
        self._ledger = ledger
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._deadline: float | None = None

    def start(self) -> None:
        self.recover()
        self._thread = threading.Thread(target=self._loop, name="intellistudy-generation", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=30)

    def notify(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                while not self._stop.is_set() and self.run_next():
                    pass
            except Exception:
                logger.exception("generation loop error")
            self._wake.wait(timeout=2.0)
            self._wake.clear()

    def recover(self) -> int:
        """Requeue jobs left ``running`` by a crash or restart (PRV-07); their targets were never half-written."""
        with self._sessions() as session:
            count = session.execute(update(GenerationJob).where(GenerationJob.status == JobStatus.RUNNING.value)
                                    .values(status=JobStatus.QUEUED.value)
                                    .execution_options(synchronize_session=False)).rowcount  # type: ignore[attr-defined]
            session.commit()
            return int(count or 0)

    def run_pending(self) -> int:
        count = 0
        while self.run_next():
            count += 1
        return count

    def expire_queued(self) -> int:
        """End every job that waited longer than ``generation_queue_max_wait_seconds`` as ``queue_expired``.

        Its target (quiz, course summary) fails with the same code, so polling sees an explicit state and the user
        can ask again (a new request is admitted normally: the expired job is no longer active). The claim is
        atomic, so a job that a concurrent runner just started is never expired, and none starts after it expired.
        Uses the persisted ``created_at``, so it also applies to jobs that waited across a restart."""
        limit = self._clock.now() - timedelta(seconds=self._settings.generation_queue_max_wait_seconds)
        with self._sessions() as session:
            stale = session.execute(select(GenerationJob.id, GenerationJob.kind, GenerationJob.quiz_id,
                                           GenerationJob.course_summary_id)
                                    .where(GenerationJob.status == JobStatus.QUEUED.value,
                                           GenerationJob.created_at < limit)).all()
        expired = 0
        for job_id, kind, quiz_id, course_summary_id in stale:
            with self._sessions() as session:
                claimed: Any = session.execute(
                    update(GenerationJob).where(GenerationJob.id == job_id,
                                                GenerationJob.status == JobStatus.QUEUED.value)
                    .values(status=JobStatus.RUNNING.value).execution_options(synchronize_session=False))
                session.commit()
            if claimed.rowcount != 1:
                continue
            self._fail(job_id, quiz_id, "queue_expired", course_summary_id)
            job_event("finished", kind, outcome="timed_out")
            logger.warning("generation job %s expired in the queue", job_id)
            expired += 1
        return expired

    def run_next(self) -> bool:
        self.expire_queued()
        with self._sessions() as session:
            job_id = session.scalar(fair_next(GenerationJob))
            if job_id is None:
                return False
            claimed: Any = session.execute(
                update(GenerationJob).where(GenerationJob.id == job_id, GenerationJob.status == JobStatus.QUEUED.value)
                .values(status=JobStatus.RUNNING.value, attempts=GenerationJob.attempts + 1,
                        started_at=self._clock.now()).execution_options(synchronize_session=False))
            session.commit()
            if claimed.rowcount != 1:
                return True
            kind, created_at = session.execute(select(GenerationJob.kind, GenerationJob.created_at)
                                               .where(GenerationJob.id == job_id)).one()
        job_event("started", kind)
        waited = max(0.0, (self._clock.now() - _aware(created_at)).total_seconds() * 1000)
        REGISTRY.observe("job_queue_wait_ms", waited, JOB_BUCKETS_MS, kind=kind)
        self._run(job_id)
        return True

    def _run(self, job_id: str) -> None:
        # one job at a time on this thread: no provider call starts after the job's deadline (it fails, retryable)
        self._deadline = time.monotonic() + self._settings.generation_job_timeout_seconds
        with self._sessions() as session:
            job = session.scalars(select(GenerationJob).where(GenerationJob.id == job_id)).one_or_none()
            if job is None:
                return
            owner_id, course_id, kind = job.owner_id, job.course_id, job.kind
            document_id, quiz_id, course_summary_id = job.document_id, job.quiz_id, job.course_summary_id
        code = ""
        try:
            if kind == GenerationKind.SUMMARY.value and document_id:
                self._summary(job_id, owner_id, course_id, document_id)
            elif kind == GenerationKind.QUIZ.value and quiz_id:
                code = self._quiz(job_id, owner_id, course_id, quiz_id)
            elif kind == GenerationKind.COURSE_SUMMARY.value and course_summary_id:
                code = self._course_summary(job_id, owner_id, course_id, course_summary_id)
            else:
                raise _Discard
        except _Discard:
            self._finish(job_id, JobStatus.CANCELLED)
            self._record(kind, "cancelled")
            return
        except BudgetExhausted:
            code = "token_budget"
        except DeadlineExceeded:
            logger.warning("generation job %s: deadline passed", job_id)
            code = "generation_timeout"
        except LLMError as exc:
            logger.warning("generation job %s: model unavailable (%s)", job_id, type(exc).__name__)
            code = "llm_unavailable"
        except summaries.GenerationFailed as exc:
            code = exc.code
        except Exception as exc:
            logger.error("generation job %s failed: %s", job_id, type(exc).__name__)
            code = "internal_error"
        if code:
            self._fail(job_id, quiz_id, code, course_summary_id)
            self._record(kind, "timed_out" if code == "generation_timeout" else "failed")
        else:
            self._finish(job_id, JobStatus.DONE)
            self._record(kind, "completed")

    def _record(self, kind: str, outcome: str) -> None:
        """Exactly one outcome per started job, with its execution time (the job's own deadline clock)."""
        job_event("finished", kind, outcome=outcome)
        if self._deadline is not None:
            started = self._deadline - self._settings.generation_job_timeout_seconds
            REGISTRY.observe("job_execution_ms", (time.monotonic() - started) * 1000, JOB_BUCKETS_MS, kind=kind)

    def _llm(self, session: Session, owner_id: str, feature: UsageFeature) -> MeteredLLM:
        provider = self._ai.provider
        if provider is None:
            raise LLMError("no model provider is configured")
        return MeteredLLM(SafeLLM(provider), self._ledger, session, owner_id, feature, check_each_call=True,
                          deadline=self._deadline)

    # ---------------------------------------------------------------------------------------- summary job
    def _summary(self, job_id: str, owner_id: str, course_id: str, document_id: str) -> None:
        settings = self._settings
        with self._sessions() as session:
            try:
                sections = load_sections(session, self._ai, owner_id, course_id, document_id)
            except SourceUnavailable:
                raise _Discard from None
            result = summaries.summarize(sections, self._llm(session, owner_id, UsageFeature.SUMMARY),
                                         batch_tokens=settings.summary_batch_tokens,
                                         max_tokens=settings.summary_max_tokens)
            session.expire_all()
            if not _still_ready(session, owner_id, course_id, [document_id]):
                raise _Discard  # deleted or no longer ready meanwhile (DEL-04): nothing is stored
            stored = session.scalars(select(Summary).where(Summary.document_id == document_id,
                                                           Summary.owner_id == owner_id)).one_or_none()
            if stored is None:
                stored = Summary(owner_id=owner_id, course_id=course_id, document_id=document_id)
                session.add(stored)
            stored.sections, stored.citations, stored.warnings = result.sections, result.citations, result.warnings
            stored.grounding, stored.chunk_count, stored.model = result.grounding, result.chunk_count, result.model
            stored.generated_at = self._clock.now()
            session.execute(update(GenerationJob).where(GenerationJob.id == job_id).values(
                status=JobStatus.DONE.value, finished_at=self._clock.now()))
            session.commit()  # the old summary is replaced in this one transaction (CAC-03)

    # ---------------------------------------------------------------------------- combined summary job
    def _course_summary(self, job_id: str, owner_id: str, course_id: str, summary_id: str) -> str:
        """Every section of every selected document, in the chosen order, through the same grounded map step as a
        single summary (batches never mix documents). Returns a failure code, or "" once the result is stored."""
        settings = self._settings
        with self._sessions() as session:
            document_ids = list(session.scalars(select(CourseSummarySource.document_id).where(
                CourseSummarySource.summary_id == summary_id, CourseSummarySource.owner_id == owner_id)
                .order_by(CourseSummarySource.position)))
            if not document_ids:
                raise _Discard  # the summary was deleted meanwhile
            try:
                sections = [s for d in document_ids for s in load_sections(session, self._ai, owner_id, course_id, d)]
            except SourceUnavailable:
                return "document_not_ready"
            result = summaries.summarize(sections, self._llm(session, owner_id, UsageFeature.SUMMARY),
                                         batch_tokens=settings.summary_batch_tokens,
                                         max_tokens=settings.summary_max_tokens)
            session.expire_all()
            if not _still_ready(session, owner_id, course_id, document_ids):
                return "document_not_ready"  # a source changed meanwhile: nothing partial is stored (DEL-04)
            stored = session.scalars(select(CourseSummary).where(CourseSummary.id == summary_id,
                                                                 CourseSummary.owner_id == owner_id)).one_or_none()
            if stored is None:
                raise _Discard
            stored.sections, stored.citations, stored.warnings = result.sections, result.citations, result.warnings
            stored.grounding, stored.chunk_count, stored.model = result.grounding, result.chunk_count, result.model
            stored.generated_at = self._clock.now()
            stored.status, stored.error_code = CourseSummaryStatus.READY.value, None
            session.execute(update(GenerationJob).where(GenerationJob.id == job_id).values(
                status=JobStatus.DONE.value, finished_at=self._clock.now()))
            session.commit()
        return ""

    # ------------------------------------------------------------------------------------------- quiz job
    def _quiz(self, job_id: str, owner_id: str, course_id: str, quiz_id: str) -> str:
        settings = self._settings
        with self._sessions() as session:
            quiz = session.scalars(select(Quiz).where(Quiz.id == quiz_id, Quiz.owner_id == owner_id)).one_or_none()
            if quiz is None or quiz.status != QuizStatus.GENERATING.value:
                raise _Discard
            sources = list(session.scalars(select(QuizSource.document_id).where(
                QuizSource.quiz_id == quiz_id, QuizSource.owner_id == owner_id).order_by(QuizSource.document_id)))
            requested, types = quiz.requested_count, list(quiz.question_types)
            try:
                per_document: list[list[Section]] = [load_sections(session, self._ai, owner_id, course_id, d)
                                                     for d in sources]
            except SourceUnavailable:
                raise _Discard from None  # the deletion rules (T-2 / T-3) own the quiz's state
            if quiz.generation_mode == "personalized" and quiz.practice_plan:
                result = self._personalized(session, owner_id, quiz.practice_plan, sources, per_document, types)
            else:
                # Sprint 3: existing topics of quizzes over the same documents, offered for reuse (bounded, ranked)
                book = quizgen.TopicBook(ranked_topic_candidates(session, owner_id=owner_id, course_id=course_id,
                                                                 document_ids=sources,
                                                                 cap=quizgen.MAX_TOPIC_CANDIDATES))
                result = quizgen.generate(quizgen.interleave(per_document),
                                          self._llm(session, owner_id, UsageFeature.QUIZ), requested=requested,
                                          types=types, batch_questions=settings.quiz_batch_questions,
                                          context_tokens=settings.quiz_context_tokens,
                                          max_tokens=settings.quiz_max_tokens, topics=book)
            if result.dropped or result.discarded_batches:
                logger.info("quiz job %s: %d questions kept, dropped %s, %d batches discarded", job_id,
                            len(result.questions), dict(result.dropped), result.discarded_batches)
            if result.topic_stats:  # counts only, no labels
                logger.info("quiz job %s: topics %s", job_id, dict(result.topic_stats))
            session.expire_all()
            quiz = session.scalars(select(Quiz).where(Quiz.id == quiz_id, Quiz.owner_id == owner_id)).one_or_none()
            if quiz is None or quiz.status != QuizStatus.GENERATING.value:
                raise _Discard
            current = set(session.scalars(select(QuizSource.document_id).where(QuizSource.quiz_id == quiz_id)))
            if current != set(sources) or not _still_ready(session, owner_id, course_id, sources):
                raise _Discard
            if len(result.questions) < quizgen.MIN_QUESTIONS:
                return "insufficient_material"
            for position, candidate in enumerate(result.questions, start=1):
                if not set(candidate.document_ids) <= set(sources):  # by construction; kept as a tripwire
                    raise _Discard
                topic_id = candidate.topic_id
                if topic_id is not None and not owned_topic(session, owner_id=owner_id, course_id=course_id,
                                                            topic_id=topic_id):
                    topic_id = None  # pruned meanwhile, or (by construction impossible) not this course's
                if topic_id is None:
                    topic_id = resolve_topic(session, self._clock, owner_id=owner_id, course_id=course_id,
                                             label=candidate.topic)  # Sprint 2: the course topic of this question
                elif candidate.raw_topic:
                    record_alias(session, self._clock, owner_id=owner_id, course_id=course_id, topic_id=topic_id,
                                 label=candidate.raw_topic)
                question = QuizQuestion(quiz_id=quiz_id, owner_id=owner_id, position=position, type=candidate.type,
                                        stem=candidate.stem, options=candidate.options, topic=candidate.topic,
                                        difficulty=candidate.difficulty, cognitive_level=candidate.cognitive_level,
                                        topic_id=topic_id)
                session.add(question)
                session.flush()
                session.add(QuizAnswerKey(question_id=question.id, quiz_id=quiz_id, owner_id=owner_id,
                                          correct_index=candidate.correct_index, correct_bool=candidate.correct_bool,
                                          rationales=candidate.rationales, evidence=candidate.evidence,
                                          source_chunk_ids=candidate.source_keys,
                                          source_document_ids=candidate.document_ids))
            count = len(result.questions)
            if quiz.generation_mode == "personalized" and quiz.practice_plan:
                generated: dict[str, int] = {}
                for candidate in result.questions:
                    if candidate.topic_id:
                        generated[candidate.topic_id] = generated.get(candidate.topic_id, 0) + 1
                quiz.practice_plan = {**quiz.practice_plan, "generated": generated}  # planned vs actual, no change
            quiz.status, quiz.question_count, quiz.model = QuizStatus.READY.value, count, result.model
            quiz.generated_at, quiz.error_code = self._clock.now(), None
            quiz.notice = QUIZ_NOTICE.format(count=count, requested=requested) if count < requested else None
            session.execute(update(GenerationJob).where(GenerationJob.id == job_id).values(
                status=JobStatus.DONE.value, finished_at=self._clock.now()))
            session.commit()
            return ""

    def _personalized(self, session: Session, owner_id: str, plan: dict[str, Any], sources: list[str],
                      per_document: list[list[Section]], types: list[str]) -> quizgen.QuizResult:
        """One topic-strict generation per planned topic, over that topic's own ready documents only. Questions on
        another topic, or repeating an existing question of the topic, are discarded; the plan is never changed."""
        from backend.app.services.practice import PRACTICE_V1, previous_stems

        settings = self._settings
        sections_of = dict(zip(sources, per_document, strict=True))
        llm = self._llm(session, owner_id, UsageFeature.QUIZ)
        total = quizgen.QuizResult(questions=[], requested=int(plan.get("question_count", 0)), calls=0,
                                   model=str(getattr(llm, "model_name", "unknown")))
        for allocation in plan.get("allocations", []):
            topic_id, wanted = str(allocation["topic_id"]), int(allocation["questions"])
            documents = [d for d in allocation.get("document_ids", []) if d in sections_of]
            if not documents or wanted <= 0:
                total.dropped["topic_without_source"] += 1
                continue
            stems = previous_stems(session, owner_id, topic_id, PRACTICE_V1.max_stems_avoided)
            book = quizgen.TopicBook([(topic_id, str(allocation["name"]))], required=True, avoid=stems)
            part = quizgen.generate(quizgen.interleave([sections_of[d] for d in documents]), llm, requested=wanted,
                                    types=types, batch_questions=settings.quiz_batch_questions,
                                    context_tokens=settings.quiz_context_tokens, max_tokens=settings.quiz_max_tokens,
                                    topics=book)
            total.calls += part.calls
            total.model = part.model
            total.dropped.update(part.dropped)
            total.topic_stats.update(part.topic_stats)
            seen = {" ".join(s.split()).casefold() for s in stems}
            kept = 0
            for candidate in part.questions:
                if candidate.topic_id != topic_id:
                    total.dropped["off_topic"] += 1
                elif " ".join(candidate.stem.split()).casefold() in seen:
                    total.dropped["repeated_question"] += 1
                elif kept < wanted:
                    total.questions.append(candidate)
                    kept += 1
        return total

    # ------------------------------------------------------------------------------------------- helpers
    def _fail(self, job_id: str, quiz_id: str | None, code: str, course_summary_id: str | None = None) -> None:
        with self._sessions() as session:
            session.execute(update(GenerationJob).where(GenerationJob.id == job_id).values(
                status=JobStatus.FAILED.value, error_code=code, finished_at=self._clock.now()))
            if course_summary_id:
                session.execute(update(CourseSummary).where(
                    CourseSummary.id == course_summary_id, CourseSummary.status == CourseSummaryStatus.GENERATING.value)
                    .values(status=CourseSummaryStatus.FAILED.value, error_code=code))
            if quiz_id:
                session.execute(update(Quiz).where(Quiz.id == quiz_id, Quiz.status == QuizStatus.GENERATING.value)
                                .values(status=QuizStatus.FAILED.value, error_code=code))
            session.commit()

    def _finish(self, job_id: str, status: JobStatus) -> None:
        with self._sessions() as session:
            session.execute(update(GenerationJob).where(GenerationJob.id == job_id, GenerationJob.status.in_(ACTIVE))
                            .values(status=status.value, finished_at=self._clock.now()))
            session.commit()


def _aware(moment: datetime) -> datetime:
    """SQLite returns naive datetimes for some columns; job timestamps are UTC."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _still_ready(session: Session, owner_id: str, course_id: str, document_ids: Sequence[str]) -> bool:
    return ready_document_ids(session, owner_id, course_id, within=set(document_ids)) == set(document_ids)
