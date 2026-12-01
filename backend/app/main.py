"""IntelliStudy API application factory.

Run locally (demo profile; settings come from the environment or a git-ignored ``.env``):

    uvicorn --factory backend.app.main:create_app --host 127.0.0.1 --port 8000

There is deliberately no module-level ``app``: importing this module must not read the environment or fail on a
missing secret, so tests can build apps with explicit settings.
"""

from __future__ import annotations

import fcntl
import ipaddress
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anyio.to_thread
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import func, select

from backend.app.api.v1 import router as v1_router
from backend.app.api.v1.documents import UPLOAD_ROUTE
from backend.app.core.capacity import CapacityMiddleware, CapacityState
from backend.app.core.clock import Clock, SystemClock
from backend.app.core.config import ConfigurationError, Settings, get_settings
from backend.app.core.errors import UnhandledErrorMiddleware, install_error_handlers
from backend.app.core.logging import configure_logging
from backend.app.core.middleware import (
    BodySizeLimitMiddleware,
    RequestIdMiddleware,
    SecurityHeadersMiddleware,
)
from backend.app.core.observability import LoopLagSampler, capacity_config, instrument_engine
from backend.app.core.passwords import PasswordService
from backend.app.core.ratelimit import InMemoryRateLimiter, RateLimiter
from backend.app.core.tokens import InvalidToken, TokenService
from backend.app.db.migrate import current_revision, head_revision
from backend.app.db.models import GenerationJob, JobStatus, ProcessingJob
from backend.app.db.session import create_db_engine, create_session_factory
from backend.app.services.ai_container import AIContainer
from backend.app.services.attempts import AttemptService
from backend.app.services.auth import AuthService
from backend.app.services.chat import ChatService
from backend.app.services.documents import DocumentService
from backend.app.services.generation import GenerationRunner, GenerationService
from backend.app.services.jobs import JobRunner, Parser
from backend.app.services.storage import FileStorage
from backend.app.services.usage import UsageLedger

logger = logging.getLogger(__name__)


def schema_outdated(engine: Any) -> str | None:
    """"current -> head" when the database is behind this code's migrations, else None."""
    head = head_revision()
    with engine.connect() as connection:
        current = current_revision(connection)
    return None if current == head else f"{current or 'not migrated'} -> {head}"


def create_app(
    settings: Settings | None = None,
    *,
    rate_limiter: RateLimiter | None = None,
    clock: Clock | None = None,
    ai: AIContainer | None = None,
    parser: Parser | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.secret_values())

    clock = clock or SystemClock()
    limiter = rate_limiter or InMemoryRateLimiter(clock=clock.monotonic)
    engine = create_db_engine(settings.database_url, pool_size=settings.db_pool_size,
                              pool_timeout=settings.db_pool_timeout_seconds)
    instrument_engine(engine)  # query, transaction, pool and busy-error metrics (core/observability.py)
    lag = LoopLagSampler()
    ai = ai or AIContainer(settings)
    passwords = PasswordService(settings)
    tokens = TokenService(settings, clock)
    auth = AuthService(settings, clock, passwords, tokens, limiter)

    def token_subject(token: str) -> str | None:  # rate-limit key only; authentication still happens in the route
        try:
            return tokens.verify(token).sub
        except InvalidToken:
            return None

    capacity = CapacityState(settings, token_subject, clock=clock.monotonic)
    session_factory = create_session_factory(engine)
    storage = FileStorage(settings.storage_root)
    documents = DocumentService(settings, storage, ai, limiter, clock)
    ledger = UsageLedger(settings, clock)
    chat = ChatService(settings, ai, limiter, clock, ledger)
    jobs = JobRunner(settings, session_factory, ai, storage, clock, **({"parser": parser} if parser else {}))
    generation_runner = GenerationRunner(settings, session_factory, ai, clock, ledger)
    generation = GenerationService(settings, ai, limiter, clock, ledger, generation_runner)
    attempts = AttemptService(settings, ai, limiter, clock)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # every sync route runs on anyio's thread pool: its size is the configured one, so admission slots, threads
        # and database connections keep their order (Settings._check_capacity)
        anyio.to_thread.current_default_thread_limiter().total_tokens = settings.api_threads
        lag.start()  # one task; stopped below
        guard = _single_process_guard(settings) if settings.worker_enabled else None
        storage.sweep_incoming()  # FILE-07: partial uploads left by a crash
        # The service does not migrate on startup (db/migrate.py). A database behind the code would fail on every
        # query touching a new column, so it is detected here, logged with the fix, and reported by /health.
        outdated = schema_outdated(engine)
        app.state.schema_outdated = outdated
        if outdated:
            logger.error("database schema is behind the code (%s); run: python -m backend.app.db.migrate", outdated)
        if settings.worker_enabled and not outdated:
            jobs.start()
            generation_runner.start()
        yield
        generation_runner.stop()
        jobs.stop()
        ai.close()
        engine.dispose()
        await lag.stop()
        if guard is not None:
            guard.close()

    docs = settings.api_docs_enabled
    app = FastAPI(
        title="IntelliStudy API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = settings
    app.state.schema_outdated = None
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.storage = storage
    app.state.documents = documents
    app.state.chat = chat
    app.state.ledger = ledger
    app.state.jobs = jobs
    app.state.generation = generation
    app.state.generation_runner = generation_runner
    app.state.attempts = attempts
    app.state.ai = ai
    app.state.clock = clock
    app.state.rate_limiter = limiter
    app.state.auth = auth
    app.state.capacity = capacity
    app.state.loop_lag = lag
    _register_gauges(capacity, session_factory)

    install_error_handlers(app)
    app.include_router(v1_router)

    @app.get("/internal/metrics", include_in_schema=False)
    async def metrics(request: Request) -> JSONResponse:
        """Process metrics for operators: off by default, loopback peers only, and outside /api/v1, so the frontend
        proxy (which forwards /api/v1 only) never exposes it. Low-cardinality labels; no ids, users or paths."""
        peer = request.client.host if request.client else ""
        try:
            loopback = ipaddress.ip_address(peer).is_loopback
        except ValueError:
            loopback = False
        if not settings.metrics_enabled or not loopback or request.headers.get("x-forwarded-for"):
            return JSONResponse({"type": "about:blank#not_found", "title": "Not Found", "status": 404}, 404,
                                media_type="application/problem+json")
        return JSONResponse({"config": capacity_config(settings), **capacity.metrics.snapshot()},
                            headers={"Cache-Control": "no-store"})

    # Starlette runs the last-added middleware first:
    #   request id -> security headers -> body limit -> CORS -> unhandled-error -> capacity -> app
    # so a 500 produced by UnhandledErrorMiddleware, and a 429 or 503 from the capacity middleware, still get CORS,
    # security headers and the request id. Capacity is innermost: it is the last step before a thread is used.
    app.add_middleware(CapacityMiddleware)
    app.add_middleware(UnhandledErrorMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Requested-With", "X-Request-ID", "Idempotency-Key"],
        expose_headers=["X-Request-ID", "Retry-After", "RateLimit-Limit", "RateLimit-Remaining", "RateLimit-Reset"],
        max_age=600,
    )
    app.add_middleware(
        BodySizeLimitMiddleware,
        max_bytes=settings.max_json_body_bytes,
        exempt=[UPLOAD_ROUTE],  # the streaming upload enforces its own per-file limit (UPL-02)
    )
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(RequestIdMiddleware)
    return app


def _single_process_guard(settings: Settings) -> Any:
    """Refuse a second process on the same data directory (unless ``allow_multiple_processes``).

    Rate limits, admission slots and the background runners are per process; several uvicorn workers would multiply
    every limit and run several job loops. An exclusive lock on a file in the data directory makes that an explicit
    choice (scalability tests set INTELLISTUDY_ALLOW_MULTIPLE_PROCESSES=true) instead of a silent weakening.
    """
    if settings.allow_multiple_processes:
        return None
    path = settings.data_dir / "intellistudy.process.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+")  # noqa: SIM115 - held for the process lifetime, closed at shutdown
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise ConfigurationError(
            "another IntelliStudy process already serves this data directory; limits and job runners are per process. "
            "Run one uvicorn process (no --workers), or set INTELLISTUDY_ALLOW_MULTIPLE_PROCESSES=true knowingly."
        ) from None
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


def _register_gauges(capacity: CapacityState, session_factory: Any) -> None:
    """Gauges read on demand by /internal/metrics (cheap counts; never per user)."""

    def queued(model: Any) -> Any:
        def read() -> float:
            with session_factory() as session:
                return float(session.scalar(select(func.count()).select_from(model)
                                            .where(model.status == JobStatus.QUEUED.value)) or 0)
        return read

    def running(model: Any) -> Any:
        def read() -> float:
            with session_factory() as session:
                return float(session.scalar(select(func.count()).select_from(model)
                                            .where(model.status == JobStatus.RUNNING.value)) or 0)
        return read

    capacity.metrics.gauges.update({
        "http_active_requests": lambda: float(capacity.active),
        "admission_waiting": lambda: float(capacity.admission.waiting),
        **{f"admission_in_use_{name}": _in_use(gate) for name, gate in capacity.admission.gates.items()},
        "rate_buckets_users": lambda: float(len(capacity.users)),
        "rate_buckets_addresses": lambda: float(len(capacity.addresses)),
        "generation_jobs_queued": queued(GenerationJob),
        "generation_jobs_running": running(GenerationJob),
        "processing_jobs_queued": queued(ProcessingJob),
        "processing_jobs_running": running(ProcessingJob),
        "process_rss_mib": _rss_mib,
        "process_open_fds": lambda: float(len(os.listdir("/proc/self/fd"))) if os.path.isdir("/proc/self/fd") else -1.0,
        "process_threads": lambda: float(len(os.listdir("/proc/self/task"))) if os.path.isdir("/proc/self/task") else -1.0,
    })


def _in_use(gate: Any) -> Any:
    return lambda: float(gate.in_use)


def _rss_mib() -> float:
    try:
        with open("/proc/self/statm") as handle:
            return int(handle.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1048576
    except OSError:
        return -1.0
