"""Run the deterministic test provider (frontend/tests/e2e/fixtures/stub_llm.py) with an optional fixed latency.

Load tests need provider calls that cost time, as a real model does, without a real model: SEC_STUB_DELAY_MS adds
that many milliseconds to every reply. It counts nothing itself: the backend's usage ledger (``llm_usage``, one row per
provider call) is the authoritative count. Binds 127.0.0.1 only.
Usage: stub_provider.py PATH_TO_stub_llm.py PORT
"""

from __future__ import annotations

import os
import runpy
import sys
import time

path, port = sys.argv[1], sys.argv[2]
delay = int(os.environ.get("SEC_STUB_DELAY_MS", "0")) / 1000
stub = runpy.run_path(path)  # defines the handler without starting a server (it starts only under __main__)
handler = stub["Handler"]
if delay:
    original = handler.do_POST

    def slow_post(self: object) -> None:
        time.sleep(delay)
        original(self)

    handler.do_POST = slow_post
server = stub["ThreadingHTTPServer"](("127.0.0.1", int(port)), handler)
server.serve_forever()
