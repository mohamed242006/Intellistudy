"""Mastery data model (Sprint 2, docs/MASTERY_MODEL.md): course topics, topic aliases, question topics and evidence.

Additive only. Existing quizzes, questions, attempts, results and reviews are untouched:

* ``course_topics``: one row per (course, normalised topic key); deleted with the course;
* ``topic_aliases``: raw labels seen for a topic (unique per course and raw label), for audit and future merges;
* ``quiz_questions.topic_id``: nullable and indexed; old rows stay NULL until ``backend.app.services.mastery_backfill``
  maps them. Deliberately **not** a foreign key, like ``quiz_sources.document_id``: adding a foreign key to an existing
  SQLite table rebuilds it (DROP TABLE), and with foreign keys on, that drop cascades into ``quiz_answer_keys`` and
  deletes every answer key. A plain ``ADD COLUMN`` / ``DROP COLUMN`` rebuilds nothing. Topics are only pruned when no
  question refers to them, and a course deletion removes both, so no dangling reference arises;
* ``mastery_events``: one immutable row per graded answer, unique on ``attempt_result_id`` (exactly-once evidence),
  deleted with its attempt result, attempt, quiz, course or user.

The data backfill is deliberately not part of this migration: it is an explicit, idempotent command.

Revision ID: 0010_mastery
Revises: 0009_atomic_generation_dedup
Create Date: 2026-11-29
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from backend.app.db.base import UTCDateTime

revision: str = "0010_mastery"
down_revision: str | None = "0009_atomic_generation_dedup"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "course_topics",
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("course_id", sa.String(length=36), nullable=False),
        sa.Column("canonical_name", sa.String(length=80), nullable=False),
        sa.Column("normalized_key", sa.String(length=80), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["course_id"], ["courses.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("course_id", "normalized_key", name="uq_course_topics_course_key"),
    )
    op.create_index("ix_course_topics_owner_course", "course_topics", ["owner_id", "course_id"])
    op.create_table(
        "topic_aliases",
        sa.Column("topic_id", sa.String(length=36), nullable=False),
        sa.Column("course_id", sa.String(length=36), nullable=False),
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("raw_label", sa.String(length=80), nullable=False),
        sa.Column("normalized_key", sa.String(length=80), nullable=False),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["topic_id"], ["course_topics.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["course_id"], ["courses.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("course_id", "raw_label", name="uq_topic_aliases_course_label"),
    )
    op.create_index("ix_topic_aliases_topic_id", "topic_aliases", ["topic_id"])
    op.add_column("quiz_questions", sa.Column("topic_id", sa.String(length=36), nullable=True))  # no table rebuild
    op.create_index("ix_quiz_questions_topic_id", "quiz_questions", ["topic_id"])
    op.create_table(
        "mastery_events",
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("course_id", sa.String(length=36), nullable=False),
        sa.Column("topic_id", sa.String(length=36), nullable=False),
        sa.Column("quiz_id", sa.String(length=36), nullable=False),
        sa.Column("attempt_id", sa.String(length=36), nullable=False),
        sa.Column("attempt_result_id", sa.String(length=36), nullable=False),
        sa.Column("question_id", sa.String(length=36), nullable=False),
        sa.Column("observed_at", UTCDateTime(), nullable=False),
        sa.Column("correct", sa.Boolean(), nullable=False),
        sa.Column("answered", sa.Boolean(), nullable=False),
        sa.Column("earned_points", sa.Float(), nullable=False),
        sa.Column("possible_points", sa.Float(), nullable=False),
        sa.Column("question_type", sa.String(length=16), nullable=False),
        sa.Column("difficulty", sa.String(length=8), nullable=False),
        sa.Column("cognitive_level", sa.String(length=16), nullable=False),
        sa.Column("event_type", sa.String(length=24), nullable=False),
        sa.Column("evidence_version", sa.String(length=24), nullable=False),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["course_id"], ["courses.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["topic_id"], ["course_topics.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["quiz_id"], ["quizzes.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["attempt_id"], ["quiz_attempts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["attempt_result_id"], ["attempt_results.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("attempt_result_id", name="uq_mastery_events_attempt_result"),
    )
    op.create_index("ix_mastery_events_owner_course_topic", "mastery_events",
                    ["owner_id", "course_id", "topic_id", "observed_at"])
    op.create_index("ix_mastery_events_attempt_id", "mastery_events", ["attempt_id"])


def downgrade() -> None:
    op.drop_index("ix_mastery_events_attempt_id", table_name="mastery_events")
    op.drop_index("ix_mastery_events_owner_course_topic", table_name="mastery_events")
    op.drop_table("mastery_events")
    op.drop_index("ix_quiz_questions_topic_id", table_name="quiz_questions")
    op.drop_column("quiz_questions", "topic_id")  # native DROP COLUMN (SQLite 3.35+): no table rebuild
    op.drop_index("ix_topic_aliases_topic_id", table_name="topic_aliases")
    op.drop_table("topic_aliases")
    op.drop_index("ix_course_topics_owner_course", table_name="course_topics")
    op.drop_table("course_topics")
