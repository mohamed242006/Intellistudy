# Sprint 1: Security and Resilience Report

**Closeout (2026-11-29):** Sprint 1 is complete for the local and demo scope: six commits on `post-eval-quality`,
CI green. This report is the historical record of the assessment; its findings and measurements are unchanged. The
production hardening it leaves open (sections 3 and 12) is tracked as PFW-01..PFW-08 in
[`PRODUCTION_FUTURE_WORK.md`](PRODUCTION_FUTURE_WORK.md).

**Scope:** an authorized, defensive assessment of this repository and of the application running locally, from
2026-11-28 to 2026-11-29. The starting point was commit `c980365` on branch `post-eval-quality` (0 commits ahead of or
behind `origin`).

**Rules followed:**
- Every adversarial test and load test ran on an isolated stack on 127.0.0.1, with a disposable database and the
  deterministic test provider.
- The development stack, its database and `data/uploads/` were never touched.
- No external service was tested, and no real AI request was made.
- No secret, token or password appears in this report.

**Threat model:** [`THREAT_MODEL.md`](THREAT_MODEL.md). The rules stay in
[`backend_security_contract.md`](backend_security_contract.md). The roadmap status is in
[`../README.md`](../README.md#roadmap).

**Verdict:**
- **Critical:** none.
- **High:** one finding, fixed (S1-01). Anyone could block sign-in for every user of the frontend.
- **Medium:** six fixed. Two remain:
  - S1-01b is partly mitigated; the rest needs the deployment proxy (R1).
  - S1-10 is a contract trade-off, documented here.
- **Low and informational:** all are fixed, or documented with a reason.
- **Load:** every load target was met on this machine, before and after the fixes.

None of this is a claim of production readiness: TLS, a shared rate-limit store, PostgreSQL and the deployment proxy
remain R1 work (section 12).

## 1. Starting state

| Check | Result |
|---|---|
| `git rev-parse HEAD` = `origin/post-eval-quality` | `c980365`; ahead/behind 0/0; roadmap commit present; `git diff --check` clean |
| Git identity | the repository-local GitHub noreply address |
| Unrelated working-tree state | only the pre-existing `data/uploads/` changes, left untouched throughout |
| ruff / mypy | clean / 161 files, no issues |
| Backend `python -m unittest discover -s backend/tests -t .` | 417 OK (includes the migration tests and the M1-M5 gate traceability tests) |
| AI pipeline `python -m unittest discover -s tests -t .` | 800 OK (12 skipped, 1 expected failure) |
| Frontend `tsc --noEmit -p .` / `eslint .` / `vitest run` | clean / clean / 268 passed |
| Playwright (isolated stack) | 46 passed |

## 2. Isolated test environment

| Item | Value |
|---|---|
| Launcher | [`security/stack.sh`](../security/stack.sh) `CHECKOUT_DIR` (the working tree, or an export of `c980365` for "before" runs) |
| Ports | backend 8200, test provider 8201, frontend 3200; all bound to **127.0.0.1**; 8000 and 3000 refused. Playwright uses its own stack on 8100, 8101 and 3100 |
| Database | SQLite in a fresh `mktemp -d` directory `/tmp/intellistudy-sec-*` (mode 0700), migrated to head |
| Storage | `<work dir>/storage`; the repository's `data/` is never opened (the processes start inside the work directory, so `.env` is not read either) |
| Provider | the deterministic test stub ([`security/stub_provider.py`](../security/stub_provider.py), wrapping `frontend/tests/e2e/fixtures/stub_llm.py`), with a fixed 300 ms delay per call; no key, no network, no cost |
| Overrides | `INTELLISTUDY_PROFILE=demo`, throwaway `JWT_SECRET`, `ACCESS_TOKEN_MINUTES=30`, `LLM_PROVIDER=local`, `LLM_MAX_RETRIES=0`, `CORS_ORIGINS=http://127.0.0.1:3200`, `HF_HUB_OFFLINE=1` |
| Accounts | [`security/seed.py`](../security/seed.py) creates `load-NNN@example.org` test accounts (one generated password for all, never printed), each with a course, a processed PDF, a summary, a quiz and a submitted attempt |
| Secrets | the JWT secret is generated per run into a 0600 file in the work directory; the seed plan holding tokens is 0600 and outside the repository; scripts never print tokens or passwords; log scans print counts only |
| Cleanup | stopping the launcher stops every process (escalating to SIGKILL) and deletes the work directory |

## 3. Findings

Severity follows the sprint policy (Critical and High: fix; Medium: fix when low-risk). OWASP references: API Security
Top 10 2023 (API1-API10) and ASVS 4.0 chapters (V1-V14).

| ID | Severity | Title | Status |
|---|---|---|---|
| S1-01 | **High** | One client address for every browser user: per-IP login and registration limits became global | Fixed |
| S1-01b | Medium | Per-IP limits could be bypassed with a forged `X-Forwarded-For` | Mitigated; residual R1 |
| S1-02 | Medium | Next.js rewrite proxy read whole request bodies into memory without backpressure | Fixed |
| S1-05 | Medium | Generation deduplication not atomic: duplicate jobs and provider calls | Fixed |
| S1-06 | Medium | Unlimited retry of failed documents occupies the single processing worker | Fixed |
| S1-08 | Medium | Unlimited `change-password`: Argon2id (64 MiB) on demand | Fixed |
| S1-09 | Medium | No Content Security Policy on frontend pages | Fixed |
| S1-10 | Medium | Targeted lockout also ends the victim's active sessions | Deferred (contract trade-off) |
| S1-03 | Low | An early backend 401 or 413 on a large upload reached the browser as 500 | Fixed |
| S1-04 | Low | The rewrite proxy cut every request at 30 s | Fixed |
| S1-07 | Low | Unlimited course and conversation creation | Fixed |
| S1-11 | Low | Archive member names with a NUL byte were invisible to the preflight | Fixed |
| S1-12 | Low | Symbolic-link archive entries were not rejected | Fixed |
| S1-13 | Info | Backend `server: uvicorn` banner passed through the proxy | Fixed |
| S1-14 | Info | E2E harness `next start` binds every interface | Documented |
| S1-15 | Info | Per-IP registration limit (3 per hour) blocks a class behind one NAT address | Documented |
| S1-16 | Info | `torch` (local `+cpu` build) cannot be checked by pip-audit | Documented |

### S1-01 (High): one client address for every browser user

- **Component:** Next.js `/api/v1` rewrite (`frontend/next.config.ts`) → `POST /auth/login`, `POST /auth/register`.
  OWASP API4 (unrestricted resource consumption), ASVS V11.1.
- **Confidence:** confirmed. **Preconditions:** none (anonymous).
- **Cause:** the rewrite proxy (`http-proxy` inside Next.js 15.5) sends no `X-Forwarded-For`, so the backend saw every
  browser user as 127.0.0.1. `login:ip` (5 a minute) and `register:ip` (3 an hour) then applied to everyone at once.
- **Reproduction:** `probe_shared_ip2.py` sends 6 wrong logins from 127.0.0.66 (an anonymous client), then one correct
  login from 127.0.0.77 (a student). Both are real, distinct loopback source addresses.
- **Evidence:**
  - Before: the student got **429**.
  - After: the attacker is limited on its own (429 from the 6th attempt), and the student gets **200**.
- **Impact:**
  - Anyone could keep sign-in closed for all users with 5 requests a minute.
  - Registration was limited to 3 accounts an hour for the whole site.
- **Fix:**
  1. A streaming route handler replaces the rewrite (`frontend/app/api/v1/[...path]/route.ts`,
     `lib/server/api-proxy.ts`). It forwards only the last `X-Forwarded-For` entry. Next.js sets that entry to the
     socket address when the client sent none.
  2. The backend believes it only from a configured proxy (`INTELLISTUDY_TRUSTED_PROXIES`, default `127.0.0.1,::1`),
     and only its last entry (`backend/app/core/ratelimit.py: client_ip`).
  3. IPv6 clients are keyed by their /64 (`limit_key`).
  4. uvicorn now starts with `--no-proxy-headers`, so this setting is the only place a forwarded address is believed.
- **Regression tests:**
  - `backend/tests/test_s1_limits.py` `test_s1_ip_01..07`: separate limits behind the proxy; untrusted peers ignored;
    only the last entry counts; garbage falls back to the peer; IPv6 /64; validation; no trusted proxy.
  - `frontend/tests/unit/api-proxy.test.ts` `S1-PROXY-01`.
- **Residual risk:** S1-01b.

### S1-01b (Medium): forged `X-Forwarded-For`

- **Cause, before Sprint 1:**
  - the rewrite passed a client's own `X-Forwarded-For` through unchanged;
  - uvicorn trusts that header from 127.0.0.1 by default.
  So any client could choose its address. During the "before" control load run, every login was attributed to the
  address Locust sent.
- **After Sprint 1:**
  - Next.js still keeps a client-sent header (it sets one only when none is present), so the proxy cannot tell a real
    address from a forged one when Next.js is reached directly.
  - Measured: 8 wrong logins, each with a different forged address, all reached the password check (401). The
    per-account limit still held: the 6th wrong password for one account got **429**.
- **Mitigations in place:**
  - `login:account` (5 a minute) and the account lockout (JWT-13);
  - a new global registration ceiling, `register:global` (200 an hour), so forged addresses cannot create accounts
    without bound.
- **Remaining work (R1):** the deployment's edge proxy must **overwrite** `X-Forwarded-For` with the real client
  address. Next.js then forwards that one value.

### S1-02 (Medium): proxy buffering without backpressure

- **Component:** the Next.js rewrite. OWASP API4, ASVS V12.1.
- **Cause:** Next.js 15.5 copies every proxied body through `getCloneableBody()`
  (`node_modules/next/dist/server/body-streams.js`). It reads the socket in flowing mode and keeps an unread second
  copy, up to `middlewareClientMaxBodySize`, which was raised to 101 MiB for uploads.
- **Reproduction:** `probe_stalled.py` freezes the isolated backend with SIGSTOP, sends one authenticated 90 MiB
  upload, and resumes the backend afterwards.

| Measurement | Before (rewrite) | After (streaming route handler) |
|---|---|---|
| Body accepted by Next.js while the backend was frozen | **90.0 of 90 MiB** in under 15 s | **4.3 MiB** (socket buffers; then backpressure) |
| Next.js RSS during that | +73 MiB | +1 MiB |
| 8 unauthenticated 100 MiB uploads, the client continuing to send | 500 (`ECONNRESET`); +8 MiB | 401 at once, without reading the body; +3 MiB |

- **Unauthenticated callers:** the original concern ("101 MiB buffered before authentication") did **not** reproduce
  while the backend was healthy. The backend answers 401 within about 20 ms, and Next.js then closes the connection.
  It does reproduce whenever the backend is slow or stalled, for any caller.
- **Fix:** the route handler streams the body to the backend with `duplex: "half"`, using Next.js's raw request stream
  (backpressured), with no clone. Before reading a byte it rejects:
  - an upload without a bearer token (401);
  - a declared length over the route's limit (413);
  - a body without a declared length, cut off at the limit while streaming.
- **Not weakened:** the 100 MB per-file limit (UPL-02) is unchanged. The upload route allows one file plus 1 MiB of
  multipart framing. Every other route allows the backend's 64 KiB JSON limit plus 1 MiB.
- **Regression tests:** `api-proxy.test.ts` `S1-PROXY-02..06` (a counting body proves that no byte is read before a
  rejection); E2E `SEC-E2E-04`. The existing E2E upload of a file over 10 MB still passes.

### S1-05 (Medium): duplicate generation jobs

- **Component:** `POST /documents/{id}/summary`, `POST /courses/{id}/summaries`, `POST /quizzes/{id}/regenerate`.
  OWASP API4 and API6 (unrestricted access to sensitive business flows: provider cost).
- **Cause:** "is a job in flight?" and "insert the job" were separate steps, so concurrent identical requests all
  passed the check.
- **Reproduction:** `security/loadtest/admission.py`. Five accounts each send 8 identical summary regenerations, then
  8 identical combined-summary requests, all at once.

| Measurement | Before | After |
|---|---|---|
| Jobs created for 10 logical operations | **45** | **10** |
| Provider calls (usage ledger rows) | **45** | **10** |
| Spurious 429 (duplicates had used up `summary:user`) | 23 | 0 |
| Stuck jobs after draining / database lock errors | 0 / 0 | 0 / 0 |

- **Fix:**
  - Migration `0009_atomic_generation_dedup` adds partial unique indexes:
    - one queued or running summary job per document;
    - one queued or running job per quiz;
    - one generating combined summary per owner, course and ordered document list, through the new
      `course_summaries.dedupe_key` column (SHA-256 of the ordered ids).
  - The services insert first, and the database decides the winner. A losing request rolls back and gets the
    winner's result: 202 with the same summary view, or 200 with the same combined summary.
  - Only the winner is then charged a rate-limit slot and passes the budget check. A refusal rolls everything back,
    so no row is left behind.
  - Each deduplication writes a `generation_deduplicated` security event.
  - Existing duplicates are made consistent by the migration first: the oldest active job is kept and the others are
    cancelled.
- **Regression tests:** `backend/tests/test_s1_concurrency.py`, 9 tests:
  - a barrier makes concurrent requests pass the old check together;
  - the database itself refuses a second active job;
  - failed jobs can be retried;
  - deleting the source removes its job;
  - racing duplicates use one rate-limit slot;
  - migration from 0008 with duplicate data, then a downgrade;
  - the migration and the service compute the same key.

### S1-06, S1-07, S1-08: rate-limit gaps

The limits now exist and are tested in `test_s1_limits.py`: limit reached, an exact `Retry-After`, reset after the
window, independence between users and between endpoints, a foreign id still answering 404, and no Argon2 work after
the limit. The policy and its reasons are in section 6.

### S1-09 (Medium): no Content Security Policy

- **Fix:** `frontend/middleware.ts` and `lib/server/csp.ts`. Every page gets a fresh 128-bit nonce. Next.js puts it on
  its own scripts, and pages are rendered per request (`app/layout.tsx` calls `connection()`). The policy is in
  section 8.
- **Not report-only:** the policy is enforced directly, because the whole E2E suite (50 tests) runs against a
  production build under it with no violation. That is the compatibility evidence the sprint required before
  enforcement.
- **Tests:**
  - `SEC-E2E-01`: the header is present, the nonce is on every script, and there is no `unsafe-inline` or
    `unsafe-eval`.
  - `SEC-E2E-02`: injected inline handlers, `javascript:` URLs, frames and plugins are blocked and reported.
  - `SEC-E2E-03`: no violation on the dashboard, workspace, upload, chat, summary, quizzes or review pages.
- **Trade-off:** `'strict-dynamic'` lets already-trusted code create script elements. So the CSP stops injected
  *markup*, and DOM sinks remain React's job. The app renders no raw HTML (UPL-15 tests in F1).

### S1-10 (Medium, deferred): targeted lockout ends active sessions

Contract JWT-13 locks an account for 15 minutes after 5 wrong passwords. JWT-05 also rejects access tokens of a locked
account. So anyone who knows a student's email can sign them out and keep them out, with 5 requests every 15 minutes.
Changing this changes two contract rules. A **proposal for the team:**
- a lock blocks new password sign-ins only, and existing sessions keep working;
- optionally, the lock is keyed by account and client address.

It is deferred rather than fixed silently.

### S1-03, S1-04, S1-11..S1-16 (Low, Info)

- **S1-03:** the old proxy answered 500 when the backend closed after an early 401 or 413. The browser then couldn't
  refresh its session and retry. Now the backend's own answer passes through (`S1-PROXY-05`, probe).
- **S1-04:** the rewrite's 30 s `proxyTimeout` is gone. The proxy aborts when the browser disconnects, and Node's own
  limit of 300 s to the first response header applies.
- **S1-11:** Python's `zipfile` cuts a member name at a NUL byte, so `_bad_name` never saw one. Both the stored name
  (`orig_filename`) and the parsed name are now checked (`test_s1_upl_01`).
- **S1-12:** a symlink entry has no place in a DOCX or PPTX. The parsers read members by name and never extract them,
  so this is defense in depth (`test_s1_upl_02`).
- **Found and fixed during the sprint:** encoded dot segments (`/api/v1/%2e%2e/...`) are resolved by URL parsing.
  The new proxy therefore refuses any path outside `/api/v1/` (`S1-PROXY-07`, `SEC-E2E-04`).
- **S1-13:** the `server` banner is dropped by the proxy.
- **S1-14:** `frontend/scripts/e2e-frontend.sh` runs `next start` on every interface. It is a test harness, and
  binding it to one address risks the `localhost`/`::1` resolution that Playwright relies on in CI. Change it together
  with the CI configuration.
- **S1-15:** a product and operations decision before any classroom roll-out. Options: a higher per-IP registration
  limit, or invitation codes.
- **S1-16:** `torch` was installed from the CPU wheel index; check it against its release notes.

## 4. Authentication and session audit

| Property | Result | Evidence |
|---|---|---|
| Password hashing | Argon2id, 64 MiB, 3 passes, parallelism 1 (contract floor: 19 MiB, 2 passes); rehash on login when parameters rise | `core/passwords.py`, G1-PWD tests |
| Plaintext or logged passwords | none; the redaction test drives every credential path and finds no password, token or cookie in any log record | `test_s1_red_01`; log scan of the load stack (0 hits) |
| Length policy | 10-128 for new passwords; every password field is capped at 1,024 characters by schema, so 100,000 characters are refused with 422 before any Argon2 work and are not echoed back | `test_s1_lim_05` |
| Comparison | `argon2.verify`; unknown accounts are verified against a dummy hash (the same work, no timing oracle) | `verify_or_dummy` |
| Enumeration | login: one message for an unknown email, a wrong password, or a locked or disabled account; registration: a generic 409 | G1 tests |
| Brute force | 5 a minute per IP and per account, 15-minute lockout; IP correct behind the proxy since S1-01 | G1-LOCK, `test_s1_ip_*` |
| Access tokens | HS256, 15 minutes, `Authorization` header only, rejected when expired, malformed, before `tokens_valid_after`, or for a locked or disabled account | G1-JWT |
| Refresh | rotating, hashed at rest, reuse revokes the whole family, 7 days idle and 30 absolute | G1-RT |
| Cookie | `__Secure-is_refresh`: HttpOnly, Secure, SameSite=Strict, Path=`/api/v1/auth` | `api/v1/auth.py` |
| CSRF (cookie routes) | `X-Requested-With` plus an allowed `Origin`; the new proxy forwards `Origin` unchanged | `require_csrf_guard`; `S1-PROXY-01` |
| Sign-out and password change | sign out of all sessions and password change revoke every family and set `tokens_valid_after`; password change now limited to 5 an hour | G1-RT-12, `test_s1_lim_01` |
| Frontend token storage | the access token is in memory only (a lint rule forbids web storage); no token in any URL | GF0A-07 |

## 5. Authorization and IDOR

Matrix: [`THREAT_MODEL.md`](THREAT_MODEL.md) section 7.

- **Route-wide unit test:** `test_g5_security.py` checks every route in the OpenAPI document, as another user. It
  fails when a new route is missing from its table.
- **Black-box sweep:** [`security/authz_sweep.py`](../security/authz_sweep.py), run against the live isolated stack
  and through the proxy, gave **44 operations and 0 violations**:
  - every protected route answers 401 without a token;
  - every route on user A's objects answers user B with a 404 byte-identical to a random id's (ignoring the request
    id);
  - malformed and random ids give the same 404;
  - mixed id arrays (B's document plus A's) for combined summaries and quizzes answer 404 as a whole, and create
    nothing.
- **Other ownership rules:** downloads re-check ownership (G2-ISO-03). Citations come only from the requester's
  scoped retrieval (ISO-07, G3-ISO). Attempts belong only to their owner (G5).

## 6. Rate-limit policy

In-process sliding windows (`backend/app/core/ratelimit.py`). Exceeding a limit returns 429
`about:blank#rate_limited` with `Retry-After` (whole seconds until the oldest event leaves the window) and writes a
`rate_limited` security event.

| Endpoint class | Limit | Key | Why this value |
|---|---|---|---|
| Login | 5 a minute | client IP (/64 for IPv6) and account | contract 9a; plus lockout |
| Registration | 3 an hour; **200 an hour site-wide (new)** | client IP; global | the global ceiling bounds forged addresses (S1-01b) |
| Password change (new) | 5 an hour | user | each call runs Argon2id at 64 MiB; nobody changes a password more often legitimately |
| Refresh | 30 an hour | user | contract 9a |
| Course creation (new) | 30 an hour | user | a student has a handful of courses a term; cheap rows, but unlimited growth otherwise |
| Conversation creation (new) | 60 an hour | user | below the chat limit (20 a minute), above any study session |
| Document retry (new) | 10 an hour | user | each retry is a full sandboxed parse (up to 600 s and 2 GiB) on the single shared worker |
| Upload | 20 files an hour; at most 5 active processing jobs | user | contract 9a |
| Chat | 20 a minute, plus the daily token budget | user | provider cost |
| Summary and combined summary | 10 an hour, plus the budget; duplicates not charged (S1-05) | user | provider cost |
| Quiz generation and regeneration | 5 an hour, plus the budget | user | provider cost |
| Attempts | start and retry 30 an hour; answers 600 an hour; submit 30 an hour | user | M5 D5-9 |
| Not limited on purpose | reads; course rename; sign out of all sessions; deletes | | cheap, owner-scoped, or they lower load |

- **State:** limiter state is in memory. A restart empties it.
- **Several workers or instances:** each process would count separately, so the effective limits would multiply.
  The demo runs one uvicorn process. A shared store (Redis) stays in R1 and was not added here.
- **Ordering:** a limit is checked after the ownership check, so a 429 never confirms that another user's object
  exists (`test_s1_lim_03`, `_04`).

## 7. Upload and parser limits

| Defense | Limit | Tests |
|---|---|---|
| Proxy, before reading the body | upload: bearer token required, declared length ≤ 101 MiB; JSON routes ≤ 64 KiB + 1 MiB; streaming cut-off for bodies without a length | `S1-PROXY-02..04` |
| Backend body | one file ≤ 100 MB, ≤ 10 files per request, 1 GiB quota per user, 64 KiB JSON | G2-UPL-01, -10 |
| Type | extension allowlist (pdf, docx, pptx); magic bytes must match; the declared MIME type is ignored; download type from the verified type, `nosniff`, attachment | G2-UPL-02, -12, `test_s1_upl_06` |
| Archive (before any parser) | ≤ 10,000 entries, ≤ 500 MiB uncompressed, ratio ≤ 100 per entry; no overlapping entries; no absolute, drive-letter, backslash, NUL-byte or `..` names; no duplicates; **no symlinks**; ZIP encryption → `password_protected`; macros rejected | G2-UPL-03/-04, `test_s1_upl_01..05` |
| Embedded objects, nested archives | stored opaque; never parsed or expanded | `test_s1_upl_07` |
| Pages and slides | ≤ 300 | G2-UPL-06 |
| Sandbox | separate process with no secrets; RSS ≤ 2 GiB (watchdog), 8 GiB address-space ceiling, 600 s wall clock; output ≤ 256 MiB and validated | G2-UPL-08, -11, `test_s1_upl_08` |
| File names | display-only, cleaned of control characters, bidi marks and paths (255 characters); storage paths are server-generated and stay under the root | G2-UPL-09, G2-FILE-02 |
| Duplicates | same user and same course only | G2-UPL-16 |

## 8. CSP and security headers

| Header | Pages (Next.js) | API (backend, through the proxy) |
|---|---|---|
| Content-Security-Policy | `default-src 'self'; script-src 'self' 'nonce-…' 'strict-dynamic'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; frame-src 'none'; worker-src 'self'; manifest-src 'self'` (`next dev` adds `'unsafe-eval'` and `ws:`) | `default-src 'none'; frame-ancestors 'none'` |
| X-Frame-Options / X-Content-Type-Options / Referrer-Policy | DENY / nosniff / no-referrer | the same |
| Permissions-Policy | camera, microphone and geolocation disabled | n/a |
| Cache-Control | pages `private, no-cache, no-store` (rendered per request) | `no-store` on every API response |
| CORS | same origin (no CORS needed) | allowlist, no wildcard (HTTP-02); credentials only for the listed origins |
| HSTS | not set: localhost is HTTP; required at the TLS proxy in R1 | |
| Version banners | `x-powered-by` off | `server` dropped by the proxy |
| Source maps | none in the production build | |

`style-src 'unsafe-inline'` is a deliberate exception. React `style` attributes and next/font need it, and style
injection cannot run script.

## 9. Errors, logs and secrets

- **Redaction across real flows:** `test_s1_red_01` records every log record at DEBUG level during these flows:
  - failed and successful logins, registration, refresh, password change;
  - an upload, and a chat answer quoting the document.

  No password, token, cookie, `Bearer` value, document sentence, question or answer appears.
- **Unexpected errors:** `test_s1_red_02` forces an exception whose message contains SQL and a path. The client gets
  a generic `internal_error` with a `request_id`, and no SQL, path, exception type or trace.
- **Live log scan:** the load stack's logs, scanned for the plan's tokens, the shared password, cookies, document
  text, SQL, tracebacks and storage paths, gave 0 hits in every category.
- **Security events present:** `login_failed`, `account_locked`, `rate_limited`, ownership 404s, `csrf_rejected`,
  `upload_rejected`, `parse_memory_limit`, `generation_deduplicated` (new), and the outdated-schema error with
  `database_outdated` (503).
- **Structure:** events are structured JSON, and attacker-controlled values are fields, never format strings.

## 10. Dependencies and configuration

| Check | Result |
|---|---|
| `pip-audit -r requirements.lock.txt --no-deps --disable-pip`, with CI's recorded exceptions | no known vulnerabilities (5 records ignored: the 4 `chromadb 1.5.9` PYSEC-2026-311/-3813/-3814/-3815 ids and an alias) |
| The same, without the exceptions | only those `chromadb` advisories. They affect the Chroma **server** and its auth providers; the app uses the embedded `PersistentClient` (contract Appendix C), so they are not reachable. Action: none until a fixed release; re-check every milestone |
| `torch 2.15.0+cpu` | not on PyPI, so it cannot be audited (S1-16) |
| `npm audit` (all levels, including production-only) | 0 vulnerabilities |
| Configuration | `prod` refuses placeholder secrets and turns the API docs off; demo docs are reachable only on the loopback backend, not through the proxy; no wildcard CORS; Secure and HttpOnly cookies; no debug mode; production frontend build without source maps |

Advisories were refreshed online by pip-audit and npm on 2026-11-29.

## 11. Load and resilience baseline

**Tooling:** [`security/loadtest/`](../security/loadtest/) (Locust 2.47). The provider is the stub, with 300 ms per
call. Requests go through the Next.js frontend, as a browser's do.

**Commands:**

```bash
security/stack.sh <checkout>                                     # isolated stack (section 2)
python security/seed.py <work dir> <plan.json> 60                # accounts and data
LOAD_PLAN=<plan.json> LOAD_FLOW=read  LOAD_OUT=read.csv  locust -f security/loadtest/locustfile.py --headless --host http://127.0.0.1:3200
LOAD_PLAN=<plan.json> LOAD_FLOW=control LOAD_STAGES=warmup:20:1,u1:40:1,u10:60:10,u25:60:25,u50:60:50,recovery:40:1 LOAD_OUT=control.csv locust -f security/loadtest/locustfile.py --headless --host http://127.0.0.1:3200
python security/loadtest/admission.py <plan.json> <work dir> 5 8 20
python security/loadtest/sample.py samples.csv <backend pid> <frontend pid>   # alongside, CPU and RSS
python security/loadtest/report.py read.csv samples.csv <pid>=backend <pid>=frontend
```

**Read flow (A):** health, course list, document list, document, summary, quiz, review, `me`. Stages are 30 s of
warm-up, then 60 s each at 1, 10, 25 and 50 users, then a 30 s spike at 100 users (reads only, no provider call), then
60 s of recovery at 1 user.

| Stage | Before: req/s, p50 / p95 / p99 ms, errors | After: req/s, p50 / p95 / p99 ms, errors |
|---|---|---|
| warm-up (1) | 2.4, 4 / 5 / 5, 0% | 2.5, 5 / 7 / 11, 0% |
| 1 user | 2.5, 4 / 5 / 5, 0% | 2.4, 5 / 6 / 6, 0% |
| 10 users | 24.8, 3 / 4 / 6, 0% | 24.6, 4 / 5 / 7, 0% |
| 25 users | 62.0, 2 / 4 / 7, 0% | 62.3, 3 / 5 / 7, 0% |
| 50 users | 124.4, 2 / 4 / 6, 0% | 124.4, 3 / 5 / 8, 0% |
| 100-user spike | 249.4, 2 / 6 / 14, 0% | 246.9, 3 / 9 / 109, 0% |
| recovery (1) | 2.5, 4 / 5 / 5, 0% | 2.4, 4 / 5 / 6, 0% |

| Stage | Before: CPU avg/max %, RSS max MiB (backend; frontend) | After |
|---|---|---|
| 1 user | 1/2, 693; 0/1, 299 | 1/2, 658; 1/2, 193 |
| 50 users | 18/40, 698; 6/14, 300 | 19/41, 676; 13/39, 500 |
| 100-user spike | 34/40, 702; 10/15, 311 | 37/61, 690; 19/27, 526 |
| recovery | 1/9, 702; 0/3, 311 | 1/10, 690; 1/8, 526 |

**Control flow (B):** sign-in every 30 s per account, course and conversation creation within their limits, and
document-status polling.

| Measurement | Before | After |
|---|---|---|
| Errors | 0% | 0% |
| Logins | 157 OK (the stage tool's forged addresses passed through, S1-01b) | 159 OK (forwarded by the trusted proxy) |
| p95 / p99 at 50 users | 81 / 198 ms | 97 / 219 ms |
| Backend CPU peak | n/a | 418% of one core: concurrent Argon2id sign-ins |

**Generation admission (C):** section 3, S1-05. Also, in both runs:
- quizzes past `quiz:user` got 202×4, then 429×3;
- chat past `chat:user` got 201×20, then 429×4;
- every `Retry-After` was a positive integer within the window;
- 20 simultaneous chat questions all succeeded, p50 about 595 ms and p95 about 960 ms (the provider adds 300 ms each).

**Assessment against the targets (this machine, localhost, not a production SLO):**

| Target | Result |
|---|---|
| No crash, no database corruption | met |
| No lost jobs, no stuck jobs | met (0 stuck) |
| No duplicate provider jobs | met after S1-05 (before: 45 for 10) |
| Read error rate < 1% | met (0%) |
| Read p95 < 1 s | met (≤ 9 ms; p99 ≤ 109 ms in the spike) |
| Graceful 429 under overload | met; no 503 appeared (no overload reached the 503 paths: provider unavailable, outdated schema) |
| Recovery after load | met: immediate (the first recovery seconds equal the 1-user baseline) |

**Cost of the fix:** the streaming proxy (Node `fetch` and web streams) uses about twice the frontend CPU of the
rewrite. Its RSS peaked at 526 MiB under the spike. That memory was reclaimed, dropping to 236 MiB in the next run, so
it is not a leak. It is the price of backpressure. A production deployment can put the edge proxy in front for TLS and
`X-Forwarded-For` (R1).

**SQLite concurrency:** one writer at a time (WAL mode, 30 s busy timeout). Readers don't block writers.
- No `database is locked` error occurred in any run.
- The partial unique indexes make deduplication atomic *on SQLite*, because a second writer waits and then sees the
  first commit.
- None of this is a claim about multiple instances. Those need PostgreSQL (the same indexes exist as
  `postgresql_where`) and a shared limiter: R1.

## 12. Remaining production risks (deferred, with owners in RELEASE_READINESS_PLAN)

Now tracked, with acceptance criteria and release gates, in [`PRODUCTION_FUTURE_WORK.md`](PRODUCTION_FUTURE_WORK.md)
(items 1-6 and S1-10/S1-15 map to PFW-01..PFW-08). The list below is kept as written at the end of the sprint.

1. **Edge proxy:** TLS, HSTS, and overwriting `X-Forwarded-For` (S1-01b). R1.
2. **Shared rate-limit store** before more than one process or instance. R1.
3. **PostgreSQL and a Chroma server** for more than one instance. R1 topology decision.
4. **S1-10:** a lockout policy decision (contract JWT-05/JWT-13).
5. **S1-15:** a registration policy for shared campus networks.
6. **Single workers:** one processing worker and one generation worker. Fairness between users rests on the queue cap
   of 5 jobs and the limits; there is no per-user scheduling.
7. **Demo docs:** API docs are on in the demo profile, on loopback only.

## 13. New regression tests

| File | Tests | Covers |
|---|---|---|
| `backend/tests/test_s1_concurrency.py` | 9 | S1-05 (atomic deduplication, charging, migration 0009) |
| `backend/tests/test_s1_limits.py` | 12 | S1-01, S1-06, S1-07, S1-08; oversized passwords |
| `backend/tests/test_s1_uploads.py` | 8 | S1-11, S1-12; archive limits at low thresholds; MIME; embedded and nested; output limit |
| `backend/tests/test_s1_redaction.py` | 2 | logs and error bodies |
| `frontend/tests/unit/api-proxy.test.ts` | 9 | S1-01..S1-04, S1-13, the path confinement |
| `frontend/tests/e2e/security.spec.ts` | 4 | S1-09 (CSP), proxy headers and early refusal |

**Final counts** are in section 14.

## 14. Final verification (exact final working tree, 2026-11-29)

| Check | Command | Result |
|---|---|---|
| ruff | `python -m ruff check ai backend tests evaluation security` | all checks passed |
| mypy | `python -m mypy ai backend` | no issues (166 files) |
| Backend, including the security gates, `test_s1_*` and the migration tests | `python -m unittest discover -s backend/tests -t .` | **448 OK** (417 before Sprint 1, plus 31) |
| AI pipeline | `python -m unittest discover -s tests -t .` | **800 OK** (12 skipped, 1 expected failure) |
| Fresh migration | `python -m backend.app.db.migrate sqlite:///<tmp>/fresh.sqlite3` | head `0009_atomic_generation_dedup`; the three new partial unique indexes present |
| Migration with data | `test_s1_dedup_07` (0008 with duplicate active jobs → 0009 → 0008), `test_g6_cs_14` (0007 with data → head) | OK. A dry run against a copy of the development database was not done: the assessment did not read the development database |
| Type check / ESLint | `npx tsc --noEmit -p .` / `npx eslint .` | clean / clean |
| Vitest | `npx vitest run` | **277 passed** (23 files; 268 before, plus 9) |
| Playwright (isolated stack, production build under the CSP) | `npx playwright test` | **50 passed** (46 before, plus 4) |
| Authorization sweep | `security/authz_sweep.py` on a fresh isolated stack | 44 operations, 0 violations |
| Load suite (A, B, C) | section 11 | every local target met |
| Dependency audit | section 10 | no unaccepted advisory; npm 0 |
| Secrets and log redaction | `test_s1_red_*`; scan of the load stack's logs | 0 hits |

To check the migration against your own development data, back it up first, then migrate the copy:
`sqlite3 data/backend/intellistudy.sqlite3 ".backup /tmp/copy.sqlite3"` and then
`python -m backend.app.db.migrate sqlite:////tmp/copy.sqlite3`. Migration 0009 cancels duplicate active jobs, if any;
it changes no finished data.
