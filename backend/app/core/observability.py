"""Database, event-loop and configuration observability (docs/PERFORMANCE_AND_CAPACITY.md, "Observability").

* ``instrument_engine``: SQLAlchemy event hooks counting statements and their duration by SQL verb (SELECT, INSERT,
  UPDATE, DELETE, OTHER; never SQL text), transaction duration, active transactions, and "database is locked" /
  busy errors.
* ``TimedQueuePool``: the engine's pool. It times each wait for a connection and counts pool timeouts; event hooks
  cannot see the wait itself.
* ``LoopLagSampler``: one asyncio task that sleeps a fixed interval and records how late it wakes. Event-loop lag
  matters here because the capacity middleware (admission, token buckets) runs in the loop; sync routes run on
  threads and do not block it.
* ``capacity_config``: the capacity settings and a short fingerprint, so every measurement names its configuration.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import time
import weakref
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.pool import QueuePool

from backend.app.core.metrics import DB_BUCKETS_MS, LAG_BUCKETS_MS, REGISTRY, Metrics

_VERBS = ("SELECT", "INSERT", "UPDATE", "DELETE")
_ACTIVE_TRANSACTIONS = [0]
_INSTRUMENTED: weakref.WeakSet[Engine] = weakref.WeakSet()


def _verb(statement: str) -> str:
    head = statement.lstrip()[:6].upper()
    return next((v for v in _VERBS if head.startswith(v)), "OTHER")


class TimedQueuePool(QueuePool):
    """``QueuePool`` that records how long each checkout waited and counts timeouts (no labels)."""

    def _do_get(self) -> Any:
        started = time.perf_counter()
        try:
            connection = super()._do_get()
        except PoolTimeout:
            REGISTRY.inc("db_pool_timeouts_total")
            raise
        REGISTRY.observe("db_pool_wait_ms", (time.perf_counter() - started) * 1000, DB_BUCKETS_MS)
        return connection


def instrument_engine(engine: Engine, metrics: Metrics = REGISTRY) -> None:
    """Attach the statement, transaction, error and pool hooks to ``engine`` (idempotent per engine)."""
    if engine in _INSTRUMENTED:
        return
    _INSTRUMENTED.add(engine)

    @event.listens_for(engine, "before_cursor_execute")
    def _before(conn: Any, cursor: Any, statement: str, *_: Any) -> None:
        conn.info.setdefault("query_started", []).append(time.perf_counter())

    @event.listens_for(engine, "after_cursor_execute")
    def _after(conn: Any, cursor: Any, statement: str, *_: Any) -> None:
        stack = conn.info.get("query_started")
        if stack:
            verb = _verb(statement)
            metrics.inc("db_queries_total", verb=verb)
            metrics.observe("db_query_ms", (time.perf_counter() - stack.pop()) * 1000, DB_BUCKETS_MS, verb=verb)

    @event.listens_for(engine, "handle_error")
    def _error(context: Any) -> None:
        stack = context.connection.info.get("query_started") if context.connection is not None else None
        if stack:
            stack.pop()
        text = str(context.original_exception).lower()
        if "database is locked" in text or "database is busy" in text or "sqlite_busy" in text:
            metrics.inc("db_busy_errors_total")
        metrics.inc("db_errors_total", kind=type(context.original_exception).__name__[:40])

    @event.listens_for(engine, "begin")
    def _begin(conn: Any) -> None:
        conn.info["transaction_started"] = time.perf_counter()
        _ACTIVE_TRANSACTIONS[0] += 1

    def _end(outcome: str) -> Any:
        def handler(conn: Any) -> None:
            started = conn.info.pop("transaction_started", None)
            if started is not None:
                _ACTIVE_TRANSACTIONS[0] = max(0, _ACTIVE_TRANSACTIONS[0] - 1)
                metrics.observe("db_transaction_ms", (time.perf_counter() - started) * 1000, DB_BUCKETS_MS,
                                outcome=outcome)
        return handler

    event.listen(engine, "commit", _end("commit"))
    event.listen(engine, "rollback", _end("rollback"))

    pool = engine.pool
    metrics.gauges["db_pool_size"] = lambda: float(getattr(pool, "size", lambda: -1)())
    metrics.gauges["db_pool_checked_out"] = lambda: float(getattr(pool, "checkedout", lambda: -1)())
    metrics.gauges["db_active_transactions"] = lambda: float(_ACTIVE_TRANSACTIONS[0])


class LoopLagSampler:
    """One task: sleep ``interval``, record how late it woke (``event_loop_lag_ms``), repeat until stopped."""

    def __init__(self, interval: float = 0.5, metrics: Metrics = REGISTRY) -> None:
        self.interval = interval
        self.metrics = metrics
        self.last_ms = 0.0
        self.max_ms = 0.0
        self._task: asyncio.Task[None] | None = None
        self.metrics.gauges["event_loop_lag_ms_last"] = lambda: round(self.last_ms, 2)
        self.metrics.gauges["event_loop_lag_ms_max"] = lambda: round(self.max_ms, 2)

    def start(self) -> None:
        if self._task is None or self._task.done():  # never more than one task
            self._task = asyncio.get_running_loop().create_task(self._run(), name="intellistudy-loop-lag")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def _run(self) -> None:
        while True:
            started = time.perf_counter()
            await asyncio.sleep(self.interval)
            lag = max(0.0, (time.perf_counter() - started - self.interval) * 1000)
            self.last_ms = lag
            self.max_ms = max(self.max_ms, lag)
            self.metrics.observe("event_loop_lag_ms", lag, LAG_BUCKETS_MS)


CAPACITY_FIELDS = (
    "api_threads", "db_pool_timeout_seconds", "admission_general_slots", "admission_chat_slots",
    "admission_upload_slots", "admission_max_waiting", "admission_wait_seconds", "api_rate_limit_enabled",
    "api_rate_capacity", "api_rate_per_second", "api_rate_ip_capacity", "api_rate_ip_per_second",
    "max_queued_generation_jobs", "max_active_generation_jobs_per_user", "max_queued_processing_jobs",
    "max_queued_jobs_per_user", "generation_job_timeout_seconds", "generation_queue_max_wait_seconds",
    "processing_queue_max_wait_seconds", "llm_timeout_seconds", "llm_max_retries", "llm_retry_after_cap_seconds",
    "parse_timeout_seconds", "access_token_minutes",
)


def capacity_config(settings: Any) -> dict[str, Any]:
    """The capacity-relevant settings and a fingerprint of them (no secrets: none of these fields is one)."""
    values = {name: getattr(settings, name, None) for name in CAPACITY_FIELDS}
    values["db_pool_size"] = getattr(settings, "db_pool_size", None)
    fingerprint = hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()[:12]
    return {"fingerprint": fingerprint, "settings": values}
