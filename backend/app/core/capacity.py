"""Capacity protection in front of the API: per-client token buckets, admission control and metrics.

Measured reason (docs/PERFORMANCE_AND_CAPACITY.md): before this module every request went straight to anyio's thread
pool, where requests waited without bound. At 100 clients without think time the service collapsed (throughput from
about 510 to 22 requests a second, 30 s timeouts), and it kept working on abandoned requests long after the load
stopped. Everything here runs in the event loop, before a request takes a thread or a database connection:

1. **Rate (per client):** a token bucket per user (the access token's subject, verified without a database query) or,
   without a valid token, per client address. Small bursts pass (a page load fetches about ten resources); a client
   that keeps sending faster than the refill gets 429 with ``Retry-After`` and ``RateLimit-*`` headers. This is
   fairness between users, not the security limits of ``ratelimit.py`` (login, uploads, provider cost), which stay.
2. **Admission (global):** a bounded number of requests runs at once per class (general, chat, upload). A request
   that finds no free slot waits at most ``admission_wait_seconds`` in a bounded queue, then gets 503 with
   ``Retry-After``. Slots never exceed the thread pool, and the thread pool never exceeds the database pool, so an
   admitted request always finds a thread and a connection (the old pool deadlock cannot recur).
3. **Metrics:** low-cardinality counters and latency histograms (route templates, never ids, users or paths), read by
   ``GET /internal/metrics`` (loopback only; outside ``/api/v1`` so the frontend proxy never forwards it).

Process local, like every limit here: one uvicorn process is the supported deployment (``main.py`` refuses a second
process on the same data directory unless explicitly allowed).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import re
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.app.core.logging import request_id_var, security_event
from backend.app.core.metrics import REGISTRY, Metrics
from backend.app.core.ratelimit import client_ip_from_scope, limit_key

# ------------------------------------------------------------------------------------------- token bucket


@dataclass(slots=True)
class _Bucket:
    tokens: float
    updated: float


class TokenBucketLimiter:
    """Token buckets per key: ``capacity`` tokens, refilled at ``rate`` per second, one token per request.

    Thread safe (it is also used from tests and sync code). Memory is bounded: at most ``max_keys`` buckets; when full,
    the least recently used bucket is dropped (a dropped bucket restarts full, which only ever errs towards allowing).
    """

    def __init__(self, capacity: float, rate: float, *, clock: Callable[[], float] = time.monotonic,
                 max_keys: int = 50_000) -> None:
        if capacity < 1 or rate <= 0:
            raise ValueError("a token bucket needs capacity >= 1 and rate > 0")
        self.capacity = float(capacity)
        self.rate = float(rate)
        self._clock = clock
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()
        self._lock = threading.Lock()
        self._max_keys = max_keys

    def take(self, key: str) -> tuple[bool, float, float]:
        """(allowed, tokens left, seconds until one more token). Consumes one token when allowed."""
        now = self._clock()
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = _Bucket(self.capacity, now)
                self._buckets[key] = bucket
                if len(self._buckets) > self._max_keys:
                    self._buckets.popitem(last=False)
            else:
                self._buckets.move_to_end(key)
                # a clock that steps back credits no time for the step (elapsed is never negative); refill then
                # continues from the new reading, so a backward step neither adds tokens nor locks the client out
                bucket.tokens = min(self.capacity, bucket.tokens + max(0.0, now - bucket.updated) * self.rate)
                bucket.updated = now
            if bucket.tokens >= 1.0:
                bucket.tokens -= 1.0
                return True, bucket.tokens, 0.0 if bucket.tokens >= 1.0 else (1.0 - bucket.tokens) / self.rate
            return False, bucket.tokens, (1.0 - bucket.tokens) / self.rate

    def full_after(self, tokens: float) -> float:
        """Seconds until a bucket holding ``tokens`` is full again (the RateLimit-Reset value)."""
        return max(0.0, (self.capacity - tokens) / self.rate)

    def __len__(self) -> int:
        return len(self._buckets)


# ---------------------------------------------------------------------------------------------- admission


class Gate:
    """``slots`` concurrent holders; others wait in FIFO order. Event-loop only (no lock needed)."""

    def __init__(self, name: str, slots: int) -> None:
        self.name = name
        self.slots = slots
        self.in_use = 0
        self.waiters: deque[asyncio.Future[None]] = deque()

    def try_enter(self) -> bool:
        if self.in_use < self.slots and not self.waiters:
            self.in_use += 1
            return True
        return False

    def leave(self) -> None:
        while self.waiters:  # hand the slot straight to the next live waiter (FIFO)
            waiter = self.waiters.popleft()
            if not waiter.done():
                waiter.set_result(None)
                return
        self.in_use -= 1


class Admission:
    """The gates per request class and the shared bound on waiting requests."""

    def __init__(self, slots: dict[str, int], max_waiting: int, wait_seconds: float) -> None:
        self.gates = {name: Gate(name, count) for name, count in slots.items()}
        self.max_waiting = max_waiting
        self.wait_seconds = wait_seconds

    @property
    def waiting(self) -> int:
        return sum(len(g.waiters) for g in self.gates.values())

    async def enter(self, name: str) -> bool:
        gate = self.gates[name]
        if gate.try_enter():
            return True
        if self.waiting >= self.max_waiting or self.wait_seconds <= 0:
            return False
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        gate.waiters.append(waiter)
        try:
            await asyncio.wait_for(asyncio.shield(waiter), timeout=self.wait_seconds)
            return True
        except (TimeoutError, asyncio.CancelledError) as exc:
            if waiter.done() and not waiter.cancelled():
                gate.leave()  # the slot arrived as we gave up: pass it on
            else:
                waiter.cancel()
                with contextlib.suppress(ValueError):
                    gate.waiters.remove(waiter)
            if isinstance(exc, asyncio.CancelledError):
                raise
            return False

    def leave(self, name: str) -> None:
        self.gates[name].leave()


# ------------------------------------------------------------------------------------------------ metrics

_ID = re.compile(r"/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?=/|$)")
_ANY_SEGMENT = re.compile(r"/[^/]+")


def route_template(path: str) -> str:
    """A low-cardinality label: ids become ``{id}``; anything not under /api/v1 or too deep is ``other``."""
    if not path.startswith("/api/v1/"):
        return "other"
    template = _ID.sub("/{id}", path)
    if template.count("/") > 7 or len(template) > 80:
        return "other"
    # a segment that is not an id but looks user-chosen (digits, long tokens) is collapsed as well
    return _ANY_SEGMENT.sub(lambda m: "/{id}" if any(c.isdigit() for c in m.group()) and m.group() != "/v1"
                            else m.group(), template)


# ---------------------------------------------------------------------------------------------- middleware

_CHAT = re.compile(r"/api/v1/conversations/[^/]+/messages")
_UPLOAD = re.compile(r"/api/v1/courses/[^/]+/documents")
EXEMPT_PATHS = frozenset({"/api/v1/health"})


def request_class(method: str, path: str) -> str | None:
    """general | chat | upload, or None for requests that are never limited here (health, CORS preflight, non-API)."""
    if method == "OPTIONS" or path in EXEMPT_PATHS or not path.startswith("/api/v1/"):
        return None
    if method == "POST" and _CHAT.fullmatch(path):
        return "chat"
    if method == "POST" and _UPLOAD.fullmatch(path):
        return "upload"
    return "general"


class CapacityMiddleware:
    """Rate (per client) -> admission (global, per class) -> the app; metrics for every API request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        state = scope["app"].state
        capacity: CapacityState = state.capacity
        method, path = scope.get("method", "GET"), scope.get("path", "")
        cls = request_class(method, path)
        route = route_template(path)
        started = time.perf_counter()
        if cls is None:
            await self._run(scope, receive, send, capacity, route, "exempt", started)
            return

        rate_headers: list[tuple[bytes, bytes]] = []
        if capacity.rate_enabled:
            limiter, key = capacity.rate_key(scope)
            allowed, left, wait = limiter.take(key)
            rate_headers = [(b"ratelimit-limit", str(int(limiter.capacity)).encode()),
                            (b"ratelimit-remaining", str(int(left)).encode()),
                            (b"ratelimit-reset", str(math.ceil(limiter.full_after(left))).encode())]
            if not allowed:
                capacity.metrics.inc("rate_limited_total", kind="api")
                security_event("rate_limited", scope="api:client", actor="")
                await _problem(send, 429, "too_many_requests", "Too many requests. Try again shortly.",
                               [(b"retry-after", str(max(1, math.ceil(wait))).encode()), *rate_headers])
                capacity.metrics.inc("http_requests_total", route=route, status="429", cls=cls)
                return

        admitted = await capacity.admission.enter(cls)
        if not admitted:
            capacity.metrics.inc("admission_rejected_total", cls=cls)
            await _problem(send, 503, "server_busy", "The server is busy. Try again shortly.",
                           [(b"retry-after", b"2"), *rate_headers])
            capacity.metrics.inc("http_requests_total", route=route, status="503", cls=cls)
            return
        capacity.metrics.inc("admitted_total", cls=cls)
        try:
            await self._run(scope, receive, send, capacity, route, cls, started, rate_headers)
        finally:
            capacity.admission.leave(cls)

    async def _run(self, scope: Scope, receive: Receive, send: Send, capacity: CapacityState, route: str, cls: str,
                   started: float, extra: list[tuple[bytes, bytes]] | None = None) -> None:
        status = 500

        async def tracking_send(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
                if extra:
                    message = {**message, "headers": [*message.get("headers", []), *extra]}
            await send(message)

        capacity.active += 1
        try:
            await self.app(scope, receive, tracking_send)
        finally:
            capacity.active -= 1
            ms = (time.perf_counter() - started) * 1000
            capacity.metrics.inc("http_requests_total", route=route, status=str(status), cls=cls)
            capacity.metrics.observe("http_request_ms", ms, cls=cls)


async def _problem(send: Send, status: int, code: str, detail: str, headers: list[tuple[bytes, bytes]]) -> None:
    title = "Too Many Requests" if status == 429 else "Service Unavailable"
    body = json.dumps({"type": f"about:blank#{code}", "title": title, "status": status, "detail": detail,
                       "request_id": request_id_var.get()}).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/problem+json"), (b"cache-control", b"no-store"),
                            (b"content-length", str(len(body)).encode()), *headers]})
    await send({"type": "http.response.body", "body": body})


class CapacityState:
    """Everything the middleware needs, built once per app from the settings."""

    def __init__(self, settings: Any, verify_subject: Callable[[str], str | None],
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.rate_enabled = bool(settings.api_rate_limit_enabled)
        self.users = TokenBucketLimiter(settings.api_rate_capacity, settings.api_rate_per_second, clock=clock)
        self.addresses = TokenBucketLimiter(settings.api_rate_ip_capacity, settings.api_rate_ip_per_second,
                                            clock=clock)
        self.admission = Admission({"general": settings.admission_general_slots, "chat": settings.admission_chat_slots,
                                    "upload": settings.admission_upload_slots},
                                   settings.admission_max_waiting, settings.admission_wait_seconds)
        self.metrics: Metrics = REGISTRY  # one registry per process (core/metrics.py)
        self.active = 0
        self._verify = verify_subject
        self._settings = settings

    def rate_key(self, scope: Scope) -> tuple[TokenBucketLimiter, str]:
        """The user's bucket for a valid bearer token, else the client address's (IPv6 by /64, trusted proxies)."""
        values = [v for k, v in scope.get("headers", []) if k == b"authorization"]
        if len(values) == 1:
            scheme, _, token = values[0].decode("latin-1").strip().partition(" ")
            if scheme.lower() == "bearer" and token:
                subject = self._verify(token.strip())
                if subject:
                    return self.users, "u:" + subject
        return self.addresses, "a:" + limit_key(client_ip_from_scope(scope, self._settings))
