"""Atomic deduplication of generation jobs (Sprint 1, finding S1-05).

The services checked "is a job already in flight?" and then inserted one, as two separate steps, so concurrent
identical requests could both pass the check and queue two generations (two sets of provider calls). This migration
lets the database make the guarantee instead, with partial unique indexes:

* ``uq_generation_jobs_active_summary``: at most one queued or running summary job per document;
* ``uq_generation_jobs_active_quiz``: at most one queued or running job per quiz (regeneration);
* ``uq_course_summaries_generating``: at most one generating combined summary per owner, course and ordered document
  list. The list is identified by the new column ``course_summaries.dedupe_key`` (SHA-256 of the ordered ids).

Existing data is made consistent first, because an index cannot be built over duplicates: for every target the oldest
active job is kept and the others are marked ``cancelled``; among generating combined summaries with the same key the
oldest gets the key and the others keep ``NULL`` (still readable, no longer reused). Finished, failed and cancelled
rows are untouched.

Revision ID: 0009_atomic_generation_dedup
Revises: 0008_course_summaries
Create Date: 2026-11-28
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_atomic_generation_dedup"
down_revision: str | None = "0008_course_summaries"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ACTIVE_SUMMARY = sa.text("kind = 'summary' AND status IN ('queued', 'running')")
ACTIVE_QUIZ = sa.text("quiz_id IS NOT NULL AND status IN ('queued', 'running')")
GENERATING = sa.text("status = 'generating' AND dedupe_key IS NOT NULL")


def dedupe_key(document_ids: Sequence[str]) -> str:
    """Kept identical to ``backend.app.services.generation.course_summary_key`` (asserted by a test)."""
    return hashlib.sha256("|".join(document_ids).encode("ascii")).hexdigest()


def _cancel_duplicate_jobs(connection: sa.Connection, target: str, condition: str) -> None:
    rows = connection.execute(sa.text(
        f"SELECT id, {target} FROM generation_jobs WHERE {condition} ORDER BY created_at, id")).all()
    kept: set[str] = set()
    for job_id, key in rows:
        if key in kept:
            connection.execute(sa.text("UPDATE generation_jobs SET status = 'cancelled', error_code = 'duplicate' "
                                       "WHERE id = :id"), {"id": job_id})
        else:
            kept.add(key)


def upgrade() -> None:
    connection = op.get_bind()
    _cancel_duplicate_jobs(connection, "document_id", "kind = 'summary' AND status IN ('queued', 'running')")
    _cancel_duplicate_jobs(connection, "quiz_id", "quiz_id IS NOT NULL AND status IN ('queued', 'running')")

    with op.batch_alter_table("course_summaries") as batch:
        batch.add_column(sa.Column("dedupe_key", sa.String(length=64), nullable=True))
    generating = connection.execute(sa.text(
        "SELECT id, owner_id, course_id FROM course_summaries WHERE status = 'generating' ORDER BY created_at, id")).all()
    taken: set[tuple[str, str, str]] = set()
    for summary_id, owner_id, course_id in generating:
        ids = [row[0] for row in connection.execute(sa.text(
            "SELECT document_id FROM course_summary_sources WHERE summary_id = :s ORDER BY position"), {"s": summary_id})]
        key = dedupe_key(ids)
        if (owner_id, course_id, key) in taken:
            continue  # a duplicate from the old race: readable, but not the one new requests reuse
        taken.add((owner_id, course_id, key))
        connection.execute(sa.text("UPDATE course_summaries SET dedupe_key = :k WHERE id = :id"),
                           {"k": key, "id": summary_id})

    op.create_index("uq_generation_jobs_active_summary", "generation_jobs", ["document_id"], unique=True,
                    sqlite_where=ACTIVE_SUMMARY, postgresql_where=ACTIVE_SUMMARY)
    op.create_index("uq_generation_jobs_active_quiz", "generation_jobs", ["quiz_id"], unique=True,
                    sqlite_where=ACTIVE_QUIZ, postgresql_where=ACTIVE_QUIZ)
    op.create_index("uq_course_summaries_generating", "course_summaries", ["owner_id", "course_id", "dedupe_key"],
                    unique=True, sqlite_where=GENERATING, postgresql_where=GENERATING)


def downgrade() -> None:
    op.drop_index("uq_course_summaries_generating", table_name="course_summaries")
    op.drop_index("uq_generation_jobs_active_quiz", table_name="generation_jobs")
    op.drop_index("uq_generation_jobs_active_summary", table_name="generation_jobs")
    # Native DROP COLUMN (SQLite 3.35+): no table rebuild. Batch mode rebuilt course_summaries (DROP TABLE), and with
    # foreign keys on, that drop cascaded into course_summary_sources and generation_jobs and deleted them. The only
    # index on the column (uq_course_summaries_generating) is dropped above, as DROP COLUMN requires.
    op.drop_column("course_summaries", "dedupe_key")
