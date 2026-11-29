"""ORM models. Importing this module registers every table on ``Base.metadata`` (used by Alembic).

Every model holding user data follows contract OWN-01: a non-nullable path to ``users.id``, and an ``owner_id`` on
tables addressed directly by id. Ids are server-generated UUIDv4 strings (OWN-02).
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base, Timestamps, UTCDateTime, UUIDPrimaryKey

__all__ = [
    "AttemptAnswer",
    "AttemptResult",
    "AttemptStatus",
    "Base",
    "ChatState",
    "Conversation",
    "Course",
    "Document",
    "DocumentStatus",
    "GenerationJob",
    "GenerationKind",
    "JobStatus",
    "LlmUsage",
    "Message",
    "ProcessingJob",
    "Quiz",
    "QuizAnswerKey",
    "QuizAttempt",
    "QuizQuestion",
    "QuizSource",
    "QuizStatus",
    "RefreshToken",
    "Role",
    "Summary",
    "UsageFeature",
    "User",
]


class Role(StrEnum):
    STUDENT = "STUDENT"
    ADMIN = "ADMIN"


class User(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "users"

    #: normalised (trimmed, lower-case) e-mail; unique, so e-mails are unique case-insensitively (G1-PWD-04)
    email: Mapped[str] = mapped_column(String(254), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default=Role.STUDENT.value)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    failed_logins: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    #: access tokens with ``iat`` before this instant are rejected (logout-all, password change; JWT-05)
    tokens_valid_after: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class RefreshToken(UUIDPrimaryKey, Base):
    """One refresh token. Only the SHA-256 of the token is stored (RT-01)."""

    __tablename__ = "refresh_tokens"
    __table_args__ = (Index("ix_refresh_tokens_family_id", "family_id"), Index("ix_refresh_tokens_user_id", "user_id"))

    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    family_id: Mapped[str] = mapped_column(String(36), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)  # idle lifetime
    family_expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)  # absolute lifetime
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    rotated_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    replaced_by_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    revoke_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)


class Course(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "courses"
    __table_args__ = (Index("ix_courses_owner_id", "owner_id"),)

    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class DocumentStatus(StrEnum):
    """Processing lifecycle (FR-UPL-05). Only ``ready`` documents are retrievable (contract RET-05)."""

    QUEUED = "queued"
    VALIDATING = "validating"
    EXTRACTING = "extracting"
    CHUNKING = "chunking"
    EMBEDDING = "embedding"
    INDEXING = "indexing"
    READY = "ready"
    FAILED = "failed"
    DELETING = "deleting"


class Document(UUIDPrimaryKey, Timestamps, Base):
    """An uploaded file. ``id`` is the ``document_uid`` used in the vector and parent stores (contract VEC-02)."""

    __tablename__ = "documents"
    __table_args__ = (
        Index("ix_documents_owner_id", "owner_id"),
        Index("ix_documents_course_id", "course_id"),
        Index("ix_documents_course_sha", "course_id", "sha256"),
    )

    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    course_id: Mapped[str] = mapped_column(String(36), ForeignKey("courses.id", ondelete="CASCADE"), nullable=False)
    #: display name only (FILE-02, FILE-08); never part of a path
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    file_type: Mapped[str] = mapped_column(String(8), nullable=False)  # pdf | docx | pptx (verified from content)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=DocumentStatus.QUEUED.value)
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chunk_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    warnings: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    ready_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ProcessingJob(UUIDPrimaryKey, Timestamps, Base):
    """A unit of background work. Carries ids only; the runner re-loads the document with its owner (OWN-10)."""

    __tablename__ = "processing_jobs"
    __table_args__ = (Index("ix_processing_jobs_status", "status"), Index("ix_processing_jobs_owner_id", "owner_id"))

    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    document_id: Mapped[str] = mapped_column(String(36), ForeignKey("documents.id", ondelete="CASCADE"),
                                             nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="ingest")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=JobStatus.QUEUED.value)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class Conversation(UUIDPrimaryKey, Timestamps, Base):
    """A chat thread bound to one course (a message can never switch course; contract RET-02)."""

    __tablename__ = "conversations"
    __table_args__ = (Index("ix_conversations_owner_id", "owner_id"), Index("ix_conversations_course_id", "course_id"))

    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    course_id: Mapped[str] = mapped_column(String(36), ForeignKey("courses.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)


class ChatState(StrEnum):
    """M3 gate state rule; precedence refused > partial > low_confidence > answered (confirmed 2026-11-24)."""

    REFUSED = "refused"
    PARTIAL = "partial"
    LOW_CONFIDENCE = "low_confidence"
    ANSWERED = "answered"


class Message(UUIDPrimaryKey, Timestamps, Base):
    """One question and its answer, stored with its citations (FR-CIT-05)."""

    __tablename__ = "messages"
    __table_args__ = (Index("ix_messages_conversation_id", "conversation_id"), Index("ix_messages_owner_id", "owner_id"))

    conversation_id: Mapped[str] = mapped_column(String(36), ForeignKey("conversations.id", ondelete="CASCADE"),
                                                 nullable=False)
    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    citations: Mapped[list[dict[str, object]]] = mapped_column(JSON, nullable=False)
    refusal_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    notice: Mapped[str | None] = mapped_column(Text, nullable=True)
    missing_terms: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    nearest: Mapped[list[dict[str, object]]] = mapped_column(JSON, nullable=False)
    warnings: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)


class UsageFeature(StrEnum):
    CHAT = "chat"
    SUMMARY = "summary"
    QUIZ = "quiz"


class LlmUsage(UUIDPrimaryKey, Base):
    """The daily token budget's single source of truth (contract UPL-16, finding F-M3-05): one row per provider call.

    Deliberately linked to nothing but the user: deleting conversations, messages, summaries, quizzes, documents or
    courses never removes usage. Holds no content (no question, answer or document text)."""

    __tablename__ = "llm_usage"
    __table_args__ = (Index("ix_llm_usage_owner_id_created_at", "owner_id", "created_at"),)

    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    feature: Mapped[str] = mapped_column(String(16), nullable=False)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


# --------------------------------------------------------------------------------------------- M4: generation
class GenerationKind(StrEnum):
    SUMMARY = "summary"
    QUIZ = "quiz"
    #: one summary grounded in several documents of a course (CourseSummary)
    COURSE_SUMMARY = "course_summary"


ACTIVE_SUMMARY_JOB = text("kind = 'summary' AND status IN ('queued', 'running')")
ACTIVE_QUIZ_JOB = text("quiz_id IS NOT NULL AND status IN ('queued', 'running')")
GENERATING_KEYED = text("status = 'generating' AND dedupe_key IS NOT NULL")


class GenerationJob(UUIDPrimaryKey, Timestamps, Base):
    """Background summary / quiz generation (M4 gate D-2). Carries ids only; the runner re-loads everything with its
    owner. A summary job belongs to its document, a quiz job to its quiz: deleting either deletes the job (T-1..T-3)."""

    __tablename__ = "generation_jobs"
    __table_args__ = (
        Index("ix_generation_jobs_status", "status"),
        Index("ix_generation_jobs_owner_id", "owner_id"),
        # Sprint 1, S1-05 (migration 0009): the database, not a check-then-insert, guarantees one job in flight
        Index("uq_generation_jobs_active_summary", "document_id", unique=True, sqlite_where=ACTIVE_SUMMARY_JOB,
              postgresql_where=ACTIVE_SUMMARY_JOB),
        Index("uq_generation_jobs_active_quiz", "quiz_id", unique=True, sqlite_where=ACTIVE_QUIZ_JOB,
              postgresql_where=ACTIVE_QUIZ_JOB),
    )

    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    course_id: Mapped[str] = mapped_column(String(36), ForeignKey("courses.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    document_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("documents.id", ondelete="CASCADE"),
                                                    nullable=True)
    quiz_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("quizzes.id", ondelete="CASCADE"), nullable=True)
    course_summary_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("course_summaries.id",
                                                                                ondelete="CASCADE"), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=JobStatus.QUEUED.value)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class Summary(UUIDPrimaryKey, Timestamps, Base):
    """The stored summary of one document (T-4, D-1). Exists only once a generation succeeded; replaced atomically
    by a successful regeneration (G4-CAC-03); deleted with its document (T-1)."""

    __tablename__ = "summaries"
    __table_args__ = (Index("ix_summaries_owner_id", "owner_id"),)

    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    course_id: Mapped[str] = mapped_column(String(36), ForeignKey("courses.id", ondelete="CASCADE"), nullable=False)
    document_id: Mapped[str] = mapped_column(String(36), ForeignKey("documents.id", ondelete="CASCADE"),
                                             nullable=False, unique=True)
    sections: Mapped[list[dict[str, object]]] = mapped_column(JSON, nullable=False)
    citations: Mapped[list[dict[str, object]]] = mapped_column(JSON, nullable=False)
    warnings: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    grounding: Mapped[dict[str, int]] = mapped_column(JSON, nullable=False)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    generated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class CourseSummaryStatus(StrEnum):
    GENERATING = "generating"
    READY = "ready"
    FAILED = "failed"


class CourseSummary(UUIDPrimaryKey, Timestamps, Base):
    """One summary grounded in several ready documents of one course (migration 0008). Every section and citation
    keeps the document it came from. Deleted with any of its source documents, as a single-document summary is (T-1):
    it contains that document's text."""

    __tablename__ = "course_summaries"
    __table_args__ = (
        Index("ix_course_summaries_owner_id", "owner_id"),
        Index("ix_course_summaries_course_id", "course_id"),
        Index("uq_course_summaries_generating", "owner_id", "course_id", "dedupe_key", unique=True,
              sqlite_where=GENERATING_KEYED, postgresql_where=GENERATING_KEYED),
    )

    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    course_id: Mapped[str] = mapped_column(String(36), ForeignKey("courses.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=CourseSummaryStatus.GENERATING.value)
    error_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    sections: Mapped[list[dict[str, object]]] = mapped_column(JSON, nullable=False, default=list)
    citations: Mapped[list[dict[str, object]]] = mapped_column(JSON, nullable=False, default=list)
    warnings: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    grounding: Mapped[dict[str, int] | None] = mapped_column(JSON, nullable=True)
    chunk_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    generated_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    #: SHA-256 of the ordered document ids while generating (S1-05); NULL for a duplicate left by the pre-0009 race
    dedupe_key: Mapped[str | None] = mapped_column(String(64), nullable=True)


class CourseSummarySource(UUIDPrimaryKey, Base):
    """A source document of a combined summary, in the order the reader chose. ``document_id`` is not a foreign key,
    like :class:`QuizSource`: deleting the document runs the deletion rule (delete the combined summary)."""

    __tablename__ = "course_summary_sources"
    __table_args__ = (Index("ix_course_summary_sources_summary_id", "summary_id"),
                      Index("ix_course_summary_sources_document_id", "document_id"))

    summary_id: Mapped[str] = mapped_column(String(36), ForeignKey("course_summaries.id", ondelete="CASCADE"),
                                            nullable=False)
    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    document_id: Mapped[str] = mapped_column(String(36), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)


class QuizStatus(StrEnum):
    GENERATING = "generating"
    READY = "ready"
    FAILED = "failed"
    INVALID = "invalid"


GENERATING_PLAN = text("status = 'generating' AND plan_key IS NOT NULL")


class Quiz(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "quizzes"
    __table_args__ = (
        Index("ix_quizzes_owner_id", "owner_id"),
        Index("ix_quizzes_course_id", "course_id"),
        Index("uq_quizzes_generating_plan", "owner_id", "course_id", "plan_key", unique=True,
              sqlite_where=GENERATING_PLAN, postgresql_where=GENERATING_PLAN),
    )

    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    course_id: Mapped[str] = mapped_column(String(36), ForeignKey("courses.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=QuizStatus.GENERATING.value)
    invalid_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    notice: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_count: Mapped[int] = mapped_column(Integer, nullable=False)
    question_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    question_types: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    generated_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    #: incremented by every regeneration; an attempt belongs to one generation (M5 gate D5-3)
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    #: Sprint 3 (migration 0011): "standard" or "personalized"; the plan a personalized quiz came from (strategy,
    #: allocation, reasons and the mastery snapshot used); the identity of an in-flight personalized request
    generation_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="standard",
                                                 server_default="standard")
    practice_plan: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    plan_key: Mapped[str | None] = mapped_column(String(64), nullable=True)


class QuizSource(UUIDPrimaryKey, Base):
    """A source document of a quiz. ``document_id`` is deliberately not a foreign key: deleting the document runs the
    T-2 / T-3 rules (delete or invalidate the quiz) instead of a silent cascade."""

    __tablename__ = "quiz_sources"
    __table_args__ = (Index("ix_quiz_sources_quiz_id", "quiz_id"), Index("ix_quiz_sources_document_id", "document_id"))

    quiz_id: Mapped[str] = mapped_column(String(36), ForeignKey("quizzes.id", ondelete="CASCADE"), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    document_id: Mapped[str] = mapped_column(String(36), nullable=False)


class QuizQuestion(UUIDPrimaryKey, Base):
    """The public part of a question. The answer lives only in :class:`QuizAnswerKey` (contract ISO-04)."""

    __tablename__ = "quiz_questions"
    __table_args__ = (Index("ix_quiz_questions_quiz_id", "quiz_id"),)

    quiz_id: Mapped[str] = mapped_column(String(36), ForeignKey("quizzes.id", ondelete="CASCADE"), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    stem: Mapped[str] = mapped_column(Text, nullable=False)
    options: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    topic: Mapped[str] = mapped_column(String(80), nullable=False)
    difficulty: Mapped[str] = mapped_column(String(8), nullable=False)
    cognitive_level: Mapped[str] = mapped_column(String(16), nullable=False)
    #: canonical course topic of ``topic`` (Sprint 2, migration 0010); NULL until mapped, or for an empty label.
    #: Deliberately not a foreign key: adding one would rebuild this table in SQLite and cascade into the answer keys
    #: (see the migration); topics are pruned only when no question refers to them.
    topic_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)


class QuizAnswerKey(UUIDPrimaryKey, Base):
    """Correct answer, rationales, evidence and sources of one question. Never serialised by the API in M4 (ISO-04);
    M5 grading reads it."""

    __tablename__ = "quiz_answer_keys"
    __table_args__ = (Index("ix_quiz_answer_keys_quiz_id", "quiz_id"),)

    question_id: Mapped[str] = mapped_column(String(36), ForeignKey("quiz_questions.id", ondelete="CASCADE"),
                                             nullable=False, unique=True)
    quiz_id: Mapped[str] = mapped_column(String(36), ForeignKey("quizzes.id", ondelete="CASCADE"), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    correct_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    correct_bool: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    rationales: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    evidence: Mapped[str] = mapped_column(Text, nullable=False)
    source_chunk_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    source_document_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)


# ------------------------------------------------------------------------------------------------ M5: attempts
class AttemptStatus(StrEnum):
    IN_PROGRESS = "in_progress"
    SUBMITTED = "submitted"
    EXPIRED = "expired"


IN_PROGRESS_ONLY = text("status = 'in_progress'")


class QuizAttempt(UUIDPrimaryKey, Timestamps, Base):
    """One attempt at one generation of a quiz (M5 gate D5-2, D5-3). Deleted with its quiz or course (ISO-03, D5-5);
    once ``submitted`` it is never modified (ISO-11, D5-11). At most one ``in_progress`` attempt per user and quiz."""

    __tablename__ = "quiz_attempts"
    __table_args__ = (
        Index("ix_quiz_attempts_owner_id_quiz_id", "owner_id", "quiz_id"),
        Index("uq_quiz_attempts_in_progress", "owner_id", "quiz_id", unique=True, sqlite_where=IN_PROGRESS_ONLY,
              postgresql_where=IN_PROGRESS_ONLY),
    )

    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    course_id: Mapped[str] = mapped_column(String(36), ForeignKey("courses.id", ondelete="CASCADE"), nullable=False)
    quiz_id: Mapped[str] = mapped_column(String(36), ForeignKey("quizzes.id", ondelete="CASCADE"), nullable=False)
    quiz_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_attempt_id: Mapped[str | None] = mapped_column(String(36), nullable=True)  # retry-missed source
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=AttemptStatus.IN_PROGRESS.value)
    expired_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    question_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)  # in position order
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    submitted_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_score: Mapped[int] = mapped_column(Integer, nullable=False)


class AttemptAnswer(UUIDPrimaryKey, Base):
    """A saved answer. ``question_id`` is deliberately not a foreign key: regeneration deletes the questions but an
    expired attempt keeps its answers (G5-LIF-01); the attempt's ``question_ids`` bound which ids are accepted."""

    __tablename__ = "attempt_answers"
    __table_args__ = (UniqueConstraint("attempt_id", "question_id", name="uq_attempt_answers_attempt_question"),)

    attempt_id: Mapped[str] = mapped_column(String(36), ForeignKey("quiz_attempts.id", ondelete="CASCADE"),
                                            nullable=False)
    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    question_id: Mapped[str] = mapped_column(String(36), nullable=False)
    choice: Mapped[int | None] = mapped_column(Integer, nullable=True)
    value: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    saved_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class AttemptResult(UUIDPrimaryKey, Base):
    """The graded snapshot of one question, written once at submission and never updated (D5-4, ISO-11). The only
    place outside the answer-key table where a correct answer, rationale or evidence is stored (ISO-04)."""

    __tablename__ = "attempt_results"
    __table_args__ = (UniqueConstraint("attempt_id", "question_id", name="uq_attempt_results_attempt_question"),)

    attempt_id: Mapped[str] = mapped_column(String(36), ForeignKey("quiz_attempts.id", ondelete="CASCADE"),
                                            nullable=False)
    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    question_id: Mapped[str] = mapped_column(String(36), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    stem: Mapped[str] = mapped_column(Text, nullable=False)
    options: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    topic: Mapped[str] = mapped_column(String(80), nullable=False)
    difficulty: Mapped[str] = mapped_column(String(8), nullable=False)
    cognitive_level: Mapped[str] = mapped_column(String(16), nullable=False)
    answer_choice: Mapped[int | None] = mapped_column(Integer, nullable=True)
    answer_value: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    answered: Mapped[bool] = mapped_column(Boolean, nullable=False)
    correct_choice: Mapped[int | None] = mapped_column(Integer, nullable=True)
    correct_value: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    correct: Mapped[bool] = mapped_column(Boolean, nullable=False)
    evidence: Mapped[str] = mapped_column(Text, nullable=False)
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)  # model text, shown as "generated" (D5-6)
    rationale_chosen: Mapped[str | None] = mapped_column(Text, nullable=True)
    citation: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)


# ------------------------------------------------------------------------------------------- Sprint 2: mastery
class CourseTopic(UUIDPrimaryKey, Timestamps, Base):
    """A topic inside one course (docs/MASTERY_MODEL.md section 4). Never shared between courses or users; deleted with
    the course, or pruned when no question or evidence refers to it any more."""

    __tablename__ = "course_topics"
    __table_args__ = (
        UniqueConstraint("course_id", "normalized_key", name="uq_course_topics_course_key"),
        Index("ix_course_topics_owner_course", "owner_id", "course_id"),
    )

    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    course_id: Mapped[str] = mapped_column(String(36), ForeignKey("courses.id", ondelete="CASCADE"), nullable=False)
    canonical_name: Mapped[str] = mapped_column(String(80), nullable=False)
    normalized_key: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", server_default="active")


class TopicAlias(UUIDPrimaryKey, Base):
    """A raw topic label seen on a question, and the topic it maps to (audit; future reviewed merges)."""

    __tablename__ = "topic_aliases"
    __table_args__ = (
        UniqueConstraint("course_id", "raw_label", name="uq_topic_aliases_course_label"),
        Index("ix_topic_aliases_topic_id", "topic_id"),
    )

    topic_id: Mapped[str] = mapped_column(String(36), ForeignKey("course_topics.id", ondelete="CASCADE"),
                                          nullable=False)
    course_id: Mapped[str] = mapped_column(String(36), ForeignKey("courses.id", ondelete="CASCADE"), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    raw_label: Mapped[str] = mapped_column(String(80), nullable=False)
    normalized_key: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class MasteryEvent(UUIDPrimaryKey, Base):
    """One graded answer of a submitted attempt, as mastery evidence (docs/MASTERY_MODEL.md section 5). Written in the
    submission transaction (or by the backfill), never updated; exactly one per attempt result (unique constraint).
    Holds ids and the grading facts only: no question text, answer or evidence text."""

    __tablename__ = "mastery_events"
    __table_args__ = (
        UniqueConstraint("attempt_result_id", name="uq_mastery_events_attempt_result"),
        Index("ix_mastery_events_owner_course_topic", "owner_id", "course_id", "topic_id", "observed_at"),
        Index("ix_mastery_events_attempt_id", "attempt_id"),
    )

    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    course_id: Mapped[str] = mapped_column(String(36), ForeignKey("courses.id", ondelete="CASCADE"), nullable=False)
    topic_id: Mapped[str] = mapped_column(String(36), ForeignKey("course_topics.id", ondelete="CASCADE"), nullable=False)
    quiz_id: Mapped[str] = mapped_column(String(36), ForeignKey("quizzes.id", ondelete="CASCADE"), nullable=False)
    attempt_id: Mapped[str] = mapped_column(String(36), ForeignKey("quiz_attempts.id", ondelete="CASCADE"),
                                            nullable=False)
    attempt_result_id: Mapped[str] = mapped_column(String(36), ForeignKey("attempt_results.id", ondelete="CASCADE"),
                                                   nullable=False)
    question_id: Mapped[str] = mapped_column(String(36), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    correct: Mapped[bool] = mapped_column(Boolean, nullable=False)
    answered: Mapped[bool] = mapped_column(Boolean, nullable=False)
    earned_points: Mapped[float] = mapped_column(Float, nullable=False)
    possible_points: Mapped[float] = mapped_column(Float, nullable=False)
    question_type: Mapped[str] = mapped_column(String(16), nullable=False)
    difficulty: Mapped[str] = mapped_column(String(8), nullable=False)
    cognitive_level: Mapped[str] = mapped_column(String(16), nullable=False)
    event_type: Mapped[str] = mapped_column(String(24), nullable=False)
    evidence_version: Mapped[str] = mapped_column(String(24), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
