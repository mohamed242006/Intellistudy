"""Sprint 1: client identity behind the proxy (S1-01) and the new limits (S1-06, S1-07, S1-08).

docs/SPRINT1_SECURITY_REPORT.md has the findings and the rate-limit policy. Every limit is checked for: reached
(429 ``rate_limited`` with a correct ``Retry-After``), reset after the window, independence between users and between
endpoints, and ordering (a foreign id still answers 404, so a limit reveals nothing).
"""

from __future__ import annotations

import math
from typing import Any
from unittest import mock

from pydantic import ValidationError
from sqlalchemy import update

from backend.app.core.ratelimit import LIMITS, Limit, limit_key
from backend.app.db.models import Document, DocumentStatus, JobStatus, ProcessingJob
from backend.tests.helpers import make_settings
from backend.tests.m1_base import CSRF, PASSWORD, M1Case
from backend.tests.m2_base import M2Case
from backend.tests.m2_fixtures import pdf_bytes


def wrong_login(client: Any, email: str = "a@example.org", **headers: str) -> int:
    response = client.post("/api/v1/auth/login", json={"email": email, "password": "wrong-password-x"},
                           headers=headers)
    return int(response.status_code)


class ClientIdentityTests(M1Case):
    """Behind the Next.js proxy every request arrives from 127.0.0.1. Before S1-01 the per-IP login and registration
    limits therefore applied to all users together: 5 wrong logins a minute from anyone blocked everyone."""

    real_rate_limits = True

    def test_s1_ip_01_users_behind_the_trusted_proxy_are_limited_separately(self) -> None:
        proxy = self.client("127.0.0.1")
        for _ in range(5):
            self.assertEqual(wrong_login(proxy, "nobody@example.org", **{"X-Forwarded-For": "198.51.100.7"}), 401)
        with self.assertLogs("intellistudy.security", level="WARNING"):
            self.assertEqual(wrong_login(proxy, "nobody2@example.org", **{"X-Forwarded-For": "198.51.100.7"}), 429)
        # another browser user behind the same proxy can still sign in
        ok = proxy.post("/api/v1/auth/login", json={"email": "b@example.org", "password": PASSWORD},
                        headers={"X-Forwarded-For": "198.51.100.8"})
        self.assertEqual(ok.status_code, 200, ok.text)

    def test_s1_ip_02_forwarded_headers_from_an_untrusted_peer_are_ignored(self) -> None:
        direct = self.client("203.0.113.50")
        for n in range(5):
            self.assertEqual(wrong_login(direct, f"x{n}@example.org", **{"X-Forwarded-For": f"198.51.100.{n}"}), 401)
        with self.assertLogs("intellistudy.security", level="WARNING"):  # rotating the header does not help
            self.assertEqual(wrong_login(direct, "x9@example.org", **{"X-Forwarded-For": "198.51.100.99"}), 429)

    def test_s1_ip_03_only_the_last_forwarded_entry_counts_and_garbage_falls_back_to_the_peer(self) -> None:
        proxy = self.client("127.0.0.1")
        for n in range(5):  # entries before the last are client-written: varying them must not escape the limit
            self.assertEqual(wrong_login(proxy, f"y{n}@example.org",
                                         **{"X-Forwarded-For": f"10.9.9.{n}, 198.51.100.20"}), 401)
        with self.assertLogs("intellistudy.security", level="WARNING"):
            self.assertEqual(wrong_login(proxy, "y9@example.org", **{"X-Forwarded-For": "1.1.1.1, 198.51.100.20"}),
                             429)
        for value in ("not-an-ip", "", "999.1.1.1", "198.51.100.30<script>"):
            with self.subTest(value=value):
                self.assertEqual(self._ip_seen(self.client("127.0.0.1"), value), "127.0.0.1")

    def _ip_seen(self, client: Any, forwarded: str) -> str:
        with self.assertLogs("intellistudy.security", level="WARNING") as logs:
            wrong_login(client, "seen@example.org", **{"X-Forwarded-For": forwarded})
        return str(logs.records[-1].__dict__["security_event"]["ip"])

    def test_s1_ip_04_ipv6_clients_are_limited_by_their_64(self) -> None:
        self.assertEqual(limit_key("2001:db8:1:2::1"), limit_key("2001:db8:1:2:ffff::9"))
        self.assertNotEqual(limit_key("2001:db8:1:2::1"), limit_key("2001:db8:1:3::1"))
        self.assertEqual(limit_key("::ffff:198.51.100.4"), "198.51.100.4")  # IPv4-mapped is the IPv4 address
        self.assertEqual(limit_key("198.51.100.4"), "198.51.100.4")
        proxy = self.client("::1")
        for n in range(5):
            self.assertEqual(wrong_login(proxy, f"v{n}@example.org", **{"X-Forwarded-For": f"2001:db8:5:5::{n + 1}"}),
                             401)
        with self.assertLogs("intellistudy.security", level="WARNING"):
            self.assertEqual(wrong_login(proxy, "v9@example.org", **{"X-Forwarded-For": "2001:db8:5:5::ff"}), 429)

    def test_s1_ip_05_registration_has_a_global_ceiling_against_spoofed_addresses(self) -> None:
        proxy = self.client("127.0.0.1")
        # setUp registered 3 users; a ceiling of 5 leaves room for exactly 2 more
        with mock.patch.dict(LIMITS, {"register:global": Limit("register:global", 5, 3600)}):
            for n in range(2):
                response = proxy.post("/api/v1/auth/register", json={
                    "email": f"new{n}@example.org", "name": "New", "password": PASSWORD},
                    headers={"X-Forwarded-For": f"198.51.100.{100 + n}"})
                self.assertEqual(response.status_code, 201, response.text)
            with self.assertLogs("intellistudy.security", level="WARNING"):
                blocked = proxy.post("/api/v1/auth/register", json={
                    "email": "new9@example.org", "name": "New", "password": PASSWORD},
                    headers={"X-Forwarded-For": "198.51.100.199"})
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked.json()["type"], "about:blank#rate_limited")

    def test_s1_ip_06_the_trusted_proxy_setting_is_validated(self) -> None:
        for bad in ("0.0.0.0/0", "::/0", "proxy.example.org", "10.0.0.1, nonsense"):
            with self.subTest(value=bad), self.assertRaises(ValidationError):
                make_settings(self.tmp, trusted_proxies=bad)
        self.assertEqual(make_settings(self.tmp, trusted_proxies="10.1.0.0/16, ::1").trusted_proxies,
                         ("10.1.0.0/16", "::1"))
        self.assertEqual(make_settings(self.tmp, trusted_proxies="").trusted_proxies, ())

    def test_s1_ip_07_with_no_trusted_proxy_the_peer_is_always_used(self) -> None:
        self.app.state.settings = make_settings(self.tmp, trusted_proxies="")
        proxy = self.client("127.0.0.1")
        for n in range(5):
            self.assertEqual(wrong_login(proxy, f"z{n}@example.org", **{"X-Forwarded-For": f"198.51.100.{n}"}), 401)
        with self.assertLogs("intellistudy.security", level="WARNING"):
            self.assertEqual(wrong_login(proxy, "z9@example.org", **{"X-Forwarded-For": "198.51.100.77"}), 429)


class AccountLimitTests(M1Case):
    real_rate_limits = True

    def change(self, token: str, current: str = PASSWORD, new: str = "a-brand-new-passphrase") -> Any:
        return self.a.post("/api/v1/auth/change-password", json={"current_password": current, "new_password": new},
                           headers={**self.bearer(token), **CSRF})

    def test_s1_lim_01_password_changes_are_limited_before_any_argon2_work(self) -> None:
        # wrong current passwords (each a full Argon2 verify; fewer than the 5 that would lock the account) and real
        # changes (verify plus hash) count alike
        for _ in range(2):
            self.assertEqual(self.change(self.a_token, current="not-the-password").status_code, 400)
        token, current = self.a_token, PASSWORD
        for n in range(3):
            changed = self.change(token, current=current, new=f"passphrase-number-{n}-x")
            self.assertEqual(changed.status_code, 200, changed.text)
            token, current = changed.json()["access_token"], f"passphrase-number-{n}-x"
        passwords = self.app.state.auth._passwords
        with mock.patch.object(passwords, "verify", wraps=passwords.verify) as verify:
            with self.assertLogs("intellistudy.security", level="WARNING"):
                blocked = self.change(token, current=current)
            self.assertEqual(verify.call_count, 0)  # the 6th never reached Argon2
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(int(blocked.headers["Retry-After"]), 3600)
        # another user is not affected
        other = self.b.post("/api/v1/auth/change-password", json={"current_password": PASSWORD,
                                                                  "new_password": "b-brand-new-passphrase-2"},
                            headers={**self.bearer(self.b_token), **CSRF})
        self.assertEqual(other.status_code, 200, other.text)

    def test_s1_lim_05_oversized_passwords_are_refused_before_any_argon2_work(self) -> None:
        huge = "p" * 100_000
        passwords = self.app.state.auth._passwords
        with mock.patch.object(passwords, "verify_or_dummy", wraps=passwords.verify_or_dummy) as verify, \
                mock.patch.object(passwords, "hash", wraps=passwords.hash) as hashing:
            for path, body in (("/api/v1/auth/login", {"email": "a@example.org", "password": huge}),
                               ("/api/v1/auth/register", {"email": "big@example.org", "name": "B", "password": huge})):
                response = self.client("10.7.7.7").post(path, json=body)
                self.assertIn(response.status_code, (413, 422), (path, response.text))
                self.assertNotIn(huge[:200], response.text)  # the input is not echoed back
            self.assertEqual((verify.call_count, hashing.call_count), (0, 0))

    def test_s1_lim_02_course_creation_limit_resets_and_is_per_user(self) -> None:
        for n in range(29):  # setUp created A's first course
            self.assertEqual(self.a.post("/api/v1/courses", json={"name": f"C{n}"},
                                         headers=self.bearer(self.a_token)).status_code, 201)
        self.clock.advance(600)
        with self.assertLogs("intellistudy.security", level="WARNING"):
            blocked = self.a.post("/api/v1/courses", json={"name": "C31"}, headers=self.bearer(self.a_token))
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(int(blocked.headers["Retry-After"]), 3000)  # the oldest event leaves the window in 3000 s
        self.assertEqual(self.b.post("/api/v1/courses", json={"name": "B"},
                                     headers=self.bearer(self.b_token)).status_code, 201)
        self.clock.advance(3001)
        token = self.login(self.a, "a@example.org")  # the access token expired meanwhile
        self.assertEqual(self.a.post("/api/v1/courses", json={"name": "again"},
                                     headers=self.bearer(token)).status_code, 201)


class WorkLimitTests(M2Case):
    real_rate_limits = True

    def failed_document(self) -> str:
        document_id = str(self.upload_ok(self.a, self.a_token, self.a_course, ("notes.pdf", pdf_bytes(1, text="Notes on retries.")))[0]["id"])
        self.fail_again(document_id)
        return document_id

    def fail_again(self, document_id: str) -> None:
        with self.db() as session:
            session.execute(update(ProcessingJob).where(ProcessingJob.document_id == document_id)
                            .values(status=JobStatus.FAILED.value))
            session.execute(update(Document).where(Document.id == document_id)
                            .values(status=DocumentStatus.FAILED.value, error_code="timeout"))
            session.commit()

    def retry(self, document_id: str, token: str | None = None) -> Any:
        return self.a.post(f"/api/v1/documents/{document_id}/retry", headers=self.bearer(token or self.a_token))

    def test_s1_lim_03_document_retry_is_limited(self) -> None:
        document_id = self.failed_document()
        for _ in range(10):
            self.assertEqual(self.retry(document_id).status_code, 202)
            self.fail_again(document_id)
        with self.assertLogs("intellistudy.security", level="WARNING"):
            blocked = self.retry(document_id)
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked.json()["type"], "about:blank#rate_limited")
        self.assertTrue(math.isclose(int(blocked.headers["Retry-After"]), 3600, abs_tol=1))
        # ordering: a document that is not failed still answers 409, and another user's document still 404
        ready = self.upload_ok(self.a, self.a_token, self.a_course, ("ok.pdf", pdf_bytes(1, text="A different, ready document.")))[0]["id"]
        self.assertEqual(self.retry(ready).status_code, 409)
        with self.assertLogs("intellistudy.security", level="WARNING"):
            foreign = self.b.post(f"/api/v1/documents/{document_id}/retry", headers=self.bearer(self.b_token))
        self.assert_same_404(foreign, self.b_token)

    def test_s1_lim_04_conversation_creation_is_limited_independently_of_other_limits(self) -> None:
        url = f"/api/v1/courses/{self.a_course}/conversations"
        for _ in range(60):
            self.assertEqual(self.a.post(url, json={}, headers=self.bearer(self.a_token)).status_code, 201)
        with self.assertLogs("intellistudy.security", level="WARNING"):
            self.assertEqual(self.a.post(url, json={}, headers=self.bearer(self.a_token)).status_code, 429)
        # a different endpoint and a different user are unaffected
        self.assertEqual(self.a.post("/api/v1/courses", json={"name": "Still fine"},
                                     headers=self.bearer(self.a_token)).status_code, 201)
        self.assertEqual(self.b.post(f"/api/v1/courses/{self.b_course}/conversations", json={},
                                     headers=self.bearer(self.b_token)).status_code, 201)
        # a foreign course is a 404, never a 429 that would confirm it exists
        with self.assertLogs("intellistudy.security", level="WARNING"):
            self.assert_same_404(self.a.post(f"/api/v1/courses/{self.b_course}/conversations", json={},
                                             headers=self.bearer(self.a_token)), self.a_token)
