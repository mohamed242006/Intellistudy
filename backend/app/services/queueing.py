"""Job selection shared by the two background runners (docs/PERFORMANCE_AND_CAPACITY.md)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select

from backend.app.db.models import JobStatus


def fair_next(model: Any) -> Any:
    """The next queued job, round robin across users: the user served least recently goes first (a user never served
    before goes before everyone), then the oldest job. A plain FIFO let one user's burst hold the single worker while
    everyone else waited behind it.

    "Served" is the latest ``started_at`` of the user's jobs of this kind (set when a runner claims a job). The
    aggregate reads the job table, which holds one row per generation or document: small next to the work a job does.
    """
    served = (select(model.owner_id.label("owner_id"), func.max(model.started_at).label("served"))
              .where(model.started_at.is_not(None)).group_by(model.owner_id).subquery())
    return (select(model.id).outerjoin(served, served.c.owner_id == model.owner_id)
            .where(model.status == JobStatus.QUEUED.value)
            .order_by(served.c.served.is_not(None), served.c.served, model.created_at, model.id).limit(1))
