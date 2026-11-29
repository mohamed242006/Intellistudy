"""Personalized practice plans on quizzes (Sprint 3, docs/MASTERY_MODEL.md section 14).

Additive only, and no existing table is rebuilt (native ``ADD COLUMN`` / ``DROP COLUMN``; see migrations 0009 and 0010
for the SQLite rebuild that cascades into child tables):

* ``quizzes.generation_mode``: ``standard`` (every existing and normal quiz) or ``personalized``;
* ``quizzes.practice_plan``: the plan a personalized quiz was generated from (strategy version, mode, per-topic
  allocation with the reason and the mastery snapshot used), so the quiz stays explainable after mastery changes;
* ``quizzes.plan_key``: identity of an in-flight personalized request; the partial unique index
  ``uq_quizzes_generating_plan`` makes identical concurrent requests create one quiz.

Revision ID: 0011_practice_plans
Revises: 0010_mastery
Create Date: 2026-11-29
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_practice_plans"
down_revision: str | None = "0010_mastery"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GENERATING_PLAN = sa.text("status = 'generating' AND plan_key IS NOT NULL")


def upgrade() -> None:
    op.add_column("quizzes", sa.Column("generation_mode", sa.String(length=16), nullable=False,
                                       server_default="standard"))
    op.add_column("quizzes", sa.Column("practice_plan", sa.JSON(), nullable=True))
    op.add_column("quizzes", sa.Column("plan_key", sa.String(length=64), nullable=True))
    op.create_index("uq_quizzes_generating_plan", "quizzes", ["owner_id", "course_id", "plan_key"], unique=True,
                    sqlite_where=GENERATING_PLAN, postgresql_where=GENERATING_PLAN)


def downgrade() -> None:
    op.drop_index("uq_quizzes_generating_plan", table_name="quizzes")
    op.drop_column("quizzes", "plan_key")  # native DROP COLUMN: quiz_questions, keys and attempts stay
    op.drop_column("quizzes", "practice_plan")
    op.drop_column("quizzes", "generation_mode")
