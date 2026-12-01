"""Run the deterministic test provider (frontend/tests/e2e/fixtures/stub_llm.py) with latency and failure modes.

Load tests need provider calls that cost time and sometimes fail, as a real model does, without a real model (never a
key, never a network call, never a cost). Binds 127.0.0.1 only.

Configuration (both optional):

* ``SEC_STUB_DELAY_MS``: fixed latency added to every call (Sprint 1 behaviour, kept).
* ``SEC_STUB_CONTROL``: path of a JSON file re-read on every call, so a test changes the mode without a restart::

      {"mode": "ok", "delay_ms": 300, "jitter_ms": 0, "fail_every": 0, "retry_after": 2, "hang_seconds": 90}

  Modes:

  - ``ok``: the deterministic reply after ``delay_ms`` (plus up to ``jitter_ms``, from a seeded generator);
  - ``slow``: the same reply after ``delay_ms`` (meant to be large, e.g. 20000);
  - ``timeout``: no reply for ``hang_seconds`` (longer than the backend's provider timeout), then the connection closes;
  - ``transient``: HTTP 503 on every ``fail_every``-th call (every call if 0 or 1), the normal reply otherwise;
  - ``permanent``: HTTP 400 on every call (not retryable);
  - ``malformed``: HTTP 200 whose body is not JSON;
  - ``rate_limited``: HTTP 429 with ``Retry-After: <retry_after>`` on every call.

``GET /stats`` returns JSON counters: calls, replies by status, the in-flight peak, and the current mode. ``POST
/stats/reset`` zeroes them. The backend's usage ledger (one ``llm_usage`` row per successful call) stays the
authoritative cost count; these counters also see the failed calls, so a test can prove there is no retry storm.

Usage: stub_provider.py PATH_TO_stub_llm.py PORT
"""

from __future__ import annotations

import json
import os
import random
import runpy
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

path, port = sys.argv[1], sys.argv[2]
DELAY = int(os.environ.get("SEC_STUB_DELAY_MS", "0")) / 1000
CONTROL = os.environ.get("SEC_STUB_CONTROL", "")
stub = runpy.run_path(path)  # defines the handler without starting a server (it starts only under __main__)
handler = stub["Handler"]
original_post = handler.do_POST

_lock = threading.Lock()
_rng = random.Random(20261130)
_stats: dict[str, Any] = {"calls": 0, "status": Counter(), "in_flight": 0, "in_flight_peak": 0}


def _control() -> dict[str, Any]:
    if not CONTROL:
        return {"mode": "ok", "delay_ms": DELAY * 1000}
    try:
        value = json.loads(Path(CONTROL).read_text())
    except (OSError, ValueError):
        return {"mode": "ok", "delay_ms": DELAY * 1000}
    return value if isinstance(value, dict) else {"mode": "ok"}


def _reply(self: Any, status: int, body: bytes = b"", headers: dict[str, str] | None = None) -> None:
    self.send_response(status)
    for name, value in (headers or {}).items():
        self.send_header(name, value)
    self.send_header("Content-Length", str(len(body)))
    self.end_headers()
    if body:
        self.wfile.write(body)
    with _lock:
        _stats["status"][str(status)] += 1


def do_post(self: Any) -> None:
    if self.path == "/stats/reset":
        with _lock:
            _stats.update(calls=0, status=Counter(), in_flight_peak=_stats["in_flight"])
        _reply(self, 204)
        return
    control = _control()
    mode = str(control.get("mode", "ok"))
    with _lock:
        _stats["calls"] += 1
        call = _stats["calls"]
        _stats["in_flight"] += 1
        _stats["in_flight_peak"] = max(_stats["in_flight_peak"], _stats["in_flight"])
        jitter = _rng.random() * float(control.get("jitter_ms", 0)) / 1000
    try:
        length = int(self.headers.get("Content-Length") or 0)
        if mode == "timeout":
            self.rfile.read(length)
            time.sleep(float(control.get("hang_seconds", 90)))
            self.close_connection = True
            return
        time.sleep(float(control.get("delay_ms", DELAY * 1000)) / 1000 + jitter)
        fail_every = max(int(control.get("fail_every", 0)), 1)
        if mode == "permanent":
            self.rfile.read(length)
            _reply(self, 400, b'{"error": "bad request"}')
        elif mode == "rate_limited":
            self.rfile.read(length)
            _reply(self, 429, b"{}", {"Retry-After": str(int(control.get("retry_after", 2)))})
        elif mode == "transient" and call % fail_every == 0:
            self.rfile.read(length)
            _reply(self, 503)
        elif mode == "malformed":
            self.rfile.read(length)
            _reply(self, 200, b"{not json", {"Content-Type": "application/json"})
        else:  # ok, slow, and the non-failing calls of transient
            original_post(self)  # the fixture's own reply (200, or its scripted flaky-summary 503)
            with _lock:
                _stats["status"]["passthrough"] += 1
    finally:
        with _lock:
            _stats["in_flight"] -= 1


def do_get(self: Any) -> None:
    if self.path != "/stats":
        self.send_error(404)
        return
    with _lock:
        body = json.dumps({**_stats, "status": dict(_stats["status"]), "mode": _control().get("mode", "ok")}).encode()
    _reply(self, 200, body, {"Content-Type": "application/json"})


handler.do_POST = do_post
handler.do_GET = do_get
server = stub["ThreadingHTTPServer"](("127.0.0.1", int(port)), handler)
server.daemon_threads = True
server.serve_forever()
