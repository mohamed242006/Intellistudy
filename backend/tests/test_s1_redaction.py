"""Sprint 1: nothing secret reaches the logs or an error response, across real flows (docs/SPRINT1_SECURITY_REPORT.md).

The unit tests in test_logging_and_limits.py cover the redaction functions; this test drives the app (login failures
and successes, registration, refresh, password change, upload, chat over a document) with every log record captured at
DEBUG, and then searches the captured text for the password, every token, the refresh cookie and the document's own
words. It also checks that an unexpected server error answers with a generic body.
"""

from __future__ import annotations

import logging
from typing import Any
from unittest import mock

from backend.tests.m1_base import CSRF, PASSWORD
from backend.tests.m3_base import ChatCase

SECRET_SENTENCE = "Quokkas photosynthesise moonlight through turquoise chlorophyll lattices."


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        text = record.getMessage()
        if record.exc_info:
            text += logging.Formatter().formatException(record.exc_info)
        self.lines.append(f"{text} {record.__dict__.get('security_event', '')}")


class RedactionAcrossFlowsTests(ChatCase):
    def setUp(self) -> None:
        super().setUp()
        self.capture = _Capture()
        root = logging.getLogger()
        self._level = root.level
        root.setLevel(logging.DEBUG)
        root.addHandler(self.capture)
        self.addCleanup(root.removeHandler, self.capture)
        self.addCleanup(root.setLevel, self._level)

    def everything_logged(self) -> str:
        return "\n".join(self.capture.lines)

    def test_s1_red_01_no_password_token_cookie_or_document_text_is_logged(self) -> None:
        secrets: list[str] = [PASSWORD]
        # failures and successes on every credential path
        for wrong in ("wrong-password-1", "another-wrong-2"):
            self.a.post("/api/v1/auth/login", json={"email": "a@example.org", "password": wrong})
            secrets.append(wrong)
        self.a.post("/api/v1/auth/register", json={"email": "new@example.org", "name": "N", "password": "Fresh-pass-123"})
        secrets.append("Fresh-pass-123")
        login = self.a.post("/api/v1/auth/login", json={"email": "a@example.org", "password": PASSWORD})
        secrets.append(login.json()["access_token"])
        cookie = self.cookie_of(self.a)
        if cookie:
            secrets.append(cookie)
        refreshed = self.a.post("/api/v1/auth/refresh", headers=CSRF)
        secrets.append(refreshed.json()["access_token"])
        changed = self.a.post("/api/v1/auth/change-password", headers={**self.bearer(refreshed.json()["access_token"]), **CSRF},
                              json={"current_password": PASSWORD, "new_password": "Changed-pass-456"})
        self.assertEqual(changed.status_code, 200, changed.text)
        secrets += ["Changed-pass-456", changed.json()["access_token"]]
        token = changed.json()["access_token"]
        # a document and a chat whose answer quotes it
        self.doc(self.a, token, self.a_course, "secret.pdf", SECRET_SENTENCE)
        self.set_model(lambda messages: "Quokkas photosynthesise moonlight [S1].")
        conversation = self.conversation(self.a, token, self.a_course)
        self.ask(self.a, token, conversation, "What do quokkas photosynthesise?")
        logged = self.everything_logged()
        self.assertTrue(self.capture.lines)  # the flows did log (security events, requests)
        for secret in secrets:
            self.assertNotIn(secret, logged)
        for words in ("turquoise chlorophyll", "photosynthesise moonlight", "What do quokkas"):
            self.assertNotIn(words, logged)  # neither the document, the question nor the answer
        self.assertNotIn("Bearer ", logged)

    def test_s1_red_02_an_unexpected_error_answers_generically(self) -> None:
        boom = RuntimeError("SELECT secret FROM users WHERE path='/srv/data/backend/storage' -- leaked")
        with mock.patch("backend.app.services.courses.list_courses", side_effect=boom), \
                self.assertLogs("backend.app.core.errors", level="ERROR"):
            response = self.a.get("/api/v1/courses", headers=self.bearer(self.a_token))
        self.assertEqual(response.status_code, 500)
        body: dict[str, Any] = response.json()
        self.assertEqual(body["type"], "about:blank#internal_error")
        for leak in ("SELECT", "secret", "/srv", "storage", "Traceback", "RuntimeError"):
            self.assertNotIn(leak, response.text)
        self.assertTrue(body.get("request_id"))  # the correlation id is kept
