# IntelliStudy: Threat Model

**Status:** Sprint 1, 2026-11-28 (results added 2026-11-29). Built from the code at `c980365` and from probes of an isolated local stack, not from
a generic checklist. Findings (`S1-nn`), fixes and measurements are in
[`SPRINT1_SECURITY_REPORT.md`](SPRINT1_SECURITY_REPORT.md). The rules themselves stay in
[`backend_security_contract.md`](backend_security_contract.md); this document doesn't restate them.

**Method:** STRIDE for each trust boundary. Findings are mapped to OWASP ASVS 4.0 and the OWASP API Security Top 10
(2023).

## 1. System and data flow

```mermaid
flowchart LR
    B[Browser<br/>access token in memory,<br/>refresh cookie HttpOnly] -->|HTTPS in prod; HTTP on localhost| N[Next.js server<br/>pages + /api/v1 proxy]
    N -->|HTTP, loopback| A[FastAPI backend<br/>uvicorn, one process]
    A --> D[(SQLite<br/>WAL, one file)]
    A --> S[(File storage<br/>originals)]
    A --> V[(Chroma embedded +<br/>parent store)]
    A -->|job rows| W1[Processing runner<br/>1 thread]
    W1 -->|spawn, no secrets,<br/>CPU/RSS/time limits| P[Parser sandbox<br/>child process]
    A -->|job rows| W2[Generation runner<br/>1 thread]
    A -->|chat, inline| L[LLM provider<br/>DeepSeek or local]
    W2 --> L
```

- **Upload:** browser → Next.js → backend (streaming multipart, per-file and per-request limits) → `incoming/` →
  content checks → storage → processing job → sandboxed parser → chunks → embeddings → Chroma and parent store →
  `ready`.
- **Chat:** question → owner- and course-scoped retrieval over READY documents only → prompt with fenced sources →
  provider → citation validation and sanitising → stored message. This is synchronous inside the request.
- **Summary and quiz:** request → admission (ownership, readiness, rate limit, token budget) → generation job → runner
  → provider → validation → stored result. The client polls for the result.
- **Session:** login → a 15-minute access JWT, kept in memory, plus a rotating refresh token in an HttpOnly, Secure,
  SameSite=Strict cookie scoped to `/api/v1/auth`.

## 2. Assets

| Asset | Where | Why it matters |
|---|---|---|
| Accounts, password hashes (Argon2id) | `users` | takeover; credential reuse elsewhere |
| Refresh-token families, `tokens_valid_after` | `refresh_tokens`, `users` | session hijack, revocation |
| Uploaded originals | storage root | students' material; may contain personal data |
| Extracted text, chunks, embeddings | Chroma, parent store | the same content in another form |
| Summaries, combined summaries, quizzes, answer keys, attempts | SQLite | academic integrity: answer keys stay secret before submission |
| Conversations and messages | SQLite | the questions themselves are personal |
| Citations | stored with answers and summaries | must never point at another user's content |
| Generation and processing jobs | SQLite | cost and fairness: duplicate jobs mean duplicate provider calls |
| Provider budget (daily token ledger) | `usage` ledger, provider account | money |
| Availability: worker threads, SQLite write lock, Next.js memory | processes | one user must not stop the others |
| Secrets: JWT key, provider key | environment only | full compromise or cost |
| Logs and security events | stdout (JSON) | must not leak tokens, passwords or document text |

## 3. Actors

| Actor | Can reach |
|---|---|
| Anonymous internet client | Next.js pages; `/api/v1/auth/register`, `login`, `refresh`, `logout`; `/api/v1/health` |
| Authenticated student (STUDENT) | everything they own; nothing of anyone else's |
| Admin (ADMIN) | the same routes as a student. No route grants an admin access to student data (ISO rules) |
| Malicious document author | text inside an uploaded file, read by the parser and later by the model (prompt injection) |
| LLM provider (semi-trusted) | the prompts sent to it; its replies are untrusted input to the backend |
| Local OS user or process | the loopback ports and data directory (out of scope: host compromise) |

## 4. Trust boundaries

| # | Boundary | Crossing data | Main threats (STRIDE) | Existing control | Sprint 1 result |
|---|---|---|---|---|---|
| TB1 | Browser → Next.js | pages, `/api/v1/*` requests, uploads up to 101 MiB | D: memory exhaustion via request bodies; T: injected headers (`X-Forwarded-For`); I: XSS | React escaping; no `dangerouslySetInnerHTML`; nosniff, XFO, Referrer-Policy | no CSP (S1-09); upload memory amplification (S1-02) |
| TB2 | Next.js → backend (proxy) | every API request | S: client identity lost (one IP for everyone) or forged; D: 30 s proxy timeout; I: error mapping | rewrite to the loopback backend | shared IP (S1-01, fixed); forged `X-Forwarded-For` (S1-01b, mitigated, R1); 401 turned into 500 (S1-03, fixed); 30 s cut (S1-04, fixed) |
| TB3 | Backend API (authN/authZ) | JWT, cookie, ids | S/E: token forgery, IDOR, mass assignment | contract JWT-*, OWN-*, ISO-*; route-wide IDOR test against the OpenAPI list | no new IDOR found (section 7) |
| TB4 | Backend → storage and incoming | file bytes, file names | T: path traversal; D: disk filling | server-generated names; quota 1 GiB per user; sweep of partial uploads | holds |
| TB5 | Backend → parser sandbox | untrusted files | E: parser exploits; D: ZIP bombs, CPU, memory | child process without secrets; rlimits, RSS watchdog, timeout; ZIP ratio, size and entry limits | holds; tests added (section 6) |
| TB6 | Backend → SQLite | all state | D: write-lock contention; T: SQL injection | ORM parameters only; WAL; 30 s busy timeout | duplicate-job race (S1-05) |
| TB7 | Backend → LLM provider | document text, questions | I: data sent to a third party (P1 consent); D/$: cost | token ledger per user per day; rate limits; deterministic validation | no limit gap found on generation routes |
| TB8 | Provider reply → backend → browser | generated text | T: prompt-injection output, exfiltration links | citation validation; sanitiser; plain-text rendering (UPL-15) | holds |
| TB9 | Background runners | job rows | D: one user monopolising the single worker | queue cap of 5 active processing jobs per user | unlimited retry (S1-06) |

## 5. Attack surface

| Entry point | Auth | Cost driver | Limit before Sprint 1 |
|---|---|---|---|
| `POST /auth/register` | none | Argon2 hash (64 MiB, 3 passes) | 3/h per IP (one shared IP behind Next.js: S1-01) |
| `POST /auth/login` | none | Argon2 verify | 5/min per IP and per account; lockout after 5 failures |
| `POST /auth/refresh`, `/logout` | cookie + CSRF header | DB write | 30/h per user |
| `POST /auth/change-password` | bearer | Argon2 verify + hash | none (S1-08) |
| `POST /auth/logout-all` | bearer | DB write | none (cheap) |
| `POST /courses`, `PATCH /courses/{id}` | bearer | DB write | none (S1-07) |
| `POST /courses/{id}/documents` | bearer | network, disk, a processing job | 20 files/h per user; 5 active jobs per user; 1 GiB quota |
| `POST /documents/{id}/retry` | bearer | a full sandboxed parse | 5 active jobs only (S1-06) |
| `GET /documents/{id}/file` | bearer | disk read | owner check |
| `POST /courses/{id}/conversations` | bearer | DB write | none (S1-07) |
| `POST /conversations/{id}/messages` | bearer | retrieval + provider call, inline | 20/min per user + token budget |
| `POST /documents/{id}/summary`, `/courses/{id}/summaries` | bearer | provider calls (job) | 10/h per user + budget; deduplication not atomic (S1-05) |
| `POST /courses/{id}/quizzes`, `/quizzes/{id}/regenerate` | bearer | provider calls (job) | 5/h per user + budget |
| attempt start, answer, submit, retry-missed | bearer | DB writes | 30/h, 600/h, 30/h per user |
| list endpoints | bearer | DB reads | `limit` ≤ 100, `offset` ≤ 100 000 |
| `GET /health` | none | schema check (a DB read) | none (cheap) |
| Next.js pages | none | server render | none |

## 6. Abuse cases

| # | Abuse case | Boundary | Result |
|---|---|---|---|
| AC-1 | An anonymous client sends 5 wrong logins per minute through the frontend and locks sign-in for every user (the backend sees one IP) | TB2 | **reproduced**: S1-01, High; fixed (the student's sign-in goes from 429 to 200) |
| AC-1b | A client forges `X-Forwarded-For` to escape the per-IP limits | TB2 | **reproduced**: S1-01b; the per-account limit, the lockout and a global registration ceiling hold; the edge proxy must overwrite the header (R1) |
| AC-2 | An anonymous client streams 100 MiB bodies to the upload route to exhaust Next.js memory before authentication | TB1/TB2 | measured: with a healthy backend Next.js closes the connection after the 401 (+8 MiB at peak); with a slow backend the old rewrite took the whole body (S1-02). The new proxy refuses without reading a byte |
| AC-3 | A student opens many concurrent 100 MiB uploads; Next.js keeps an unread copy of each body | TB1 | **reproduced**: about 60 MiB retained per 90 MiB upload (S1-02) |
| AC-4 | A student double-clicks or scripts identical summary requests; each passes the "no active job" check | TB6/TB7 | **reproduced in a test**: two jobs, two provider runs (S1-05) |
| AC-5 | A student uploads files that fail slowly and retries them in a loop, occupying the single processing worker | TB9 | **by code**: no limit on retry (S1-06) |
| AC-6 | A student with a stolen access token calls `change-password` in parallel to burn Argon2 memory and CPU | TB3 | **by code**: no rate limit (S1-08); each wrong guess counts toward the victim's lockout |
| AC-7 | Anyone who knows a student's email locks the account (5 wrong passwords per 15 minutes) and so ends the student's active sessions (JWT-05) | TB3 | **by design** (contract JWT-05, JWT-13): S1-10, deferred |
| AC-8 | A crafted DOCX or PPTX with a huge expansion ratio, too many entries, `../` names or macros | TB5 | blocked in M2; regression tests extended |
| AC-9 | A document that tells the model to leak another user's data | TB7/TB8 | the model only ever sees one user's sources (ISO-07); sanitiser |
| AC-10 | IDOR: user A uses user B's ids on every route, including mixed id arrays | TB3 | blocked: same 404 for missing, foreign and malformed ids |
| AC-11 | Injected HTML or Markdown in names, file names or model output | TB8 | rendered as text; no HTML sink; CSP added as defence in depth (S1-09) |

## 7. Authorization matrix

Live sweep of the isolated stack (`security/authz_sweep.py`): 44 operations, 0 violations
([`SPRINT1_SECURITY_REPORT.md`](SPRINT1_SECURITY_REPORT.md) section 5).

Callers: **A** (owner), **B** (another student), **anon** (no token), **bad** (a malformed or random id). "404" is the
single generic not-found answer (OWN-02): it never reveals whether the object exists.

| Resource and operations | A | B | anon | bad id |
|---|---|---|---|---|
| Account: `me`, `change-password`, `logout-all` | allowed (own account only; no id in the path) | n/a | 401 | n/a |
| Course: get, list, patch, delete | allowed | 404 (list shows only B's own) | 401 | 404 (malformed: 404, not 422) |
| Document: upload, list, get, file, retry, delete | allowed | 404 | 401 | 404 |
| Document summary: get, create | allowed | 404 | 401 | 404 |
| Combined summary: create, list, get, delete | allowed | 404; an id array mixing A's and B's documents → 404 for the whole request, nothing created | 401 | 404 |
| Quiz: create, list, get, regenerate, delete | allowed | 404; a mixed `document_ids` array → 404 | 401 | 404 |
| Attempt: start, list, get, answer, submit, results, retry-missed | allowed | 404 | 401 | 404 |
| Conversation: create, list, get, delete; message: ask | allowed; retrieval only over A's READY documents | 404; `document_ids` of B → 404 | 401 | 404 |
| Citations inside answers and summaries | only A's chunks can be cited (scoped retrieval) | never | n/a | n/a |
| Admin role | the same as a student; no cross-user route exists | | | |

Evidence:
- `backend/tests/test_g5_security.py` calls every route in the OpenAPI document as B against A's objects, and fails
  when a route is missing from its table.
- `test_g6_course_summaries.py` covers mixed id arrays for combined summaries; `test_g4_quizzes.py` covers them for
  quizzes.
- Sprint 1 adds a black-box sweep of the running isolated stack (`security/authz_sweep.py`).

## 8. Prioritised test plan

1. Probes of the client identity and the proxy body (AC-1, AC-2, AC-3) on the isolated stack: before and after.
2. Concurrency: identical summary and combined-summary requests, and quiz regeneration (AC-4); an atomic database
   guarantee, then tests.
3. Rate-limit gaps (AC-5, AC-6, course and conversation creation); limits, then tests for: limit reached,
   `Retry-After`, reset, independence between users and between endpoints.
4. CSP (AC-11): build it from what the app actually loads, enforce it, and run the whole E2E suite under it with a
   violation listener.
5. Authorization sweep of the running stack (AC-10).
6. Upload and parser defenses (AC-8): confirm the existing tests; add the missing cases with small, generated
   fixtures.
7. Error and log redaction: no tokens, passwords, paths or document text.
8. Dependency audit with the repository's tools.
9. Controlled load baseline (1/10/25/50 users, a 100-user spike of non-AI requests, recovery), with the provider
   mocked.

## 9. Out of scope

Host or OS compromise; physical access; the provider's own security; TLS, which is terminated by the deployment proxy
(R1); denial of service by network flooding.

Residual risks that need a deployment (the edge proxy, TLS, a shared rate-limit store, PostgreSQL, several workers)
and the open lockout and campus-NAT policies are tracked as PFW-01..PFW-08 in
[`PRODUCTION_FUTURE_WORK.md`](PRODUCTION_FUTURE_WORK.md).
