# IntelliStudy

**An AI study assistant that works only from your own lecture files, and always shows where an answer comes from.**

Graduation project, Ain Shams University (2026). Backend milestones M0-M5 are complete and approved; CI runs on every
push.

IntelliStudy helps students study from their own lecture files. Upload PDFs, slides or Word documents, then:

- **Ask questions.** Answers come only from your material, with numbered citations to pages and slides. Questions
  your lectures don't cover are refused, not guessed.
- **Summarise.** A structured summary of each document, every sentence cited.
- **Quiz yourself.** Multiple-choice and true/false quizzes whose answers are proven by quotes from your lectures. Grading
  is instant, with a cited explanation for every mistake and a retry of the questions you missed.

## Engineering highlights

- **Retrieval-Augmented Generation:** BGE embeddings (`BAAI/bge-small-en-v1.5`), ChromaDB search scoped to each user
  and course, cross-encoder re-ranking, and a relevance threshold calibrated on 87 labelled queries.
- **Grounded answers:** every sentence is checked against its cited passage; unsupported sentences are removed. On 111
  gold cases with DeepSeek: refusal recall 37/37, correct source cited 95%.
- **Secure document processing:** file type checked by content, ZIP-bomb and macro detection, parsing in a sandboxed
  process with no access to secrets and with CPU, memory and time limits.
- **Trustworthy quizzes:** answers validated deterministically against quoted evidence (no AI judge); answer keys never
  leave the server before submission; submitted attempts can never be changed.
- **Security by contract:** a written security contract, enforced by **298 release-gate tests** across milestones
  M1-M5 (approved 2026-11-25) and an OWASP Top 10 / OWASP Top 10 for LLM Applications review with no open item.
- **Tested on every push:** backend tests, AI-pipeline tests, frontend unit and end-to-end tests, ruff, mypy, gitleaks
  and pip-audit. Local run on 2026-11-28: 417 backend, 800 AI-pipeline (12 skipped, 1 expected failure), 268 Vitest
  and 46 Playwright tests, all passing.

Measured with real lectures and DeepSeek:

| Measure | Result |
|---|---|
| 44-page PDF processed | 10.4 s |
| 10-question quiz generated | 18.1 s (10 of 10) |
| Answer save / grading | 2-7 ms / 10 ms |

## Quick start

Requirements: Python 3.12, Tesseract OCR, Linux or macOS.

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install uv && uv pip install -r requirements.lock.txt
cp .env.example .env        # never commit .env
python -c "import secrets; print(secrets.token_urlsafe(32))"   # put into INTELLISTUDY_JWT_SECRET
# optional: INTELLISTUDY_DEEPSEEK_API_KEY=... (without it, AI features answer "llm_unavailable")
python -m backend.app.db.migrate
uvicorn --factory backend.app.main:create_app --no-proxy-headers --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/docs` for the interactive API. Run the tests with:

```bash
python -m unittest discover -s backend/tests -t .   # backend
python -m unittest discover -s tests -t .           # AI pipeline
```

## Repository layout

| Path | Contents |
|---|---|
| `ai/` | AI pipeline: ingestion, chunking, embeddings, vector store, retrieval, answering |
| `backend/` | FastAPI application, migrations and backend tests ([`backend/README.md`](backend/README.md) lists every endpoint) |
| `tests/` | AI-pipeline tests |
| `evaluation/` | offline retrieval and answer evaluation harnesses |
| `docs/` | architecture, security contract, release gates, plans |

## Documentation

| Start here | |
|---|---|
| [`docs/SYSTEM_OVERVIEW.md`](docs/SYSTEM_OVERVIEW.md) | one-page summary |
| [`docs/BACKEND_ARCHITECTURE_FINAL.md`](docs/BACKEND_ARCHITECTURE_FINAL.md) | architecture, flows, data model, security, CI history |
| [`docs/SECURITY_EXECUTIVE_SUMMARY.md`](docs/SECURITY_EXECUTIVE_SUMMARY.md) | security verdict in plain language |
| [`docs/PROJECT_TIMELINE.md`](docs/PROJECT_TIMELINE.md) | how the project progressed |
| [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md) | the live demo |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | engineering process and rules |

Capacity, limits and overload behaviour (measured, this machine only):
[`docs/PERFORMANCE_AND_CAPACITY.md`](docs/PERFORMANCE_AND_CAPACITY.md).

Detailed records: [`docs/backend_security_contract.md`](docs/backend_security_contract.md),
[`docs/SECURITY_VERIFICATION.md`](docs/SECURITY_VERIFICATION.md), the release gates in `docs/`, and
[`docs/RELEASE_READINESS_PLAN.md`](docs/RELEASE_READINESS_PLAN.md).

## Status

- **Done:** backend vertical slice: accounts, courses, upload and processing, grounded chat, summaries, quiz generation,
  quiz taking (M0-M5). Since then: combined summaries of several documents (migration 0008) and a database-schema
  check at startup (`/health` reports an outdated schema).
- **Frontend** (`frontend/`, Next.js): milestones F0 (accounts, dashboard, courses, uploads) and F1 (grounded
  summaries and chat) are complete with green CI. F2 (quizzes, attempts and review) is implemented; its gate
  ([`docs/F2_GATE.md`](docs/F2_GATE.md)) still records the CI item GF2-29 as open and has no sign-off. Also built:
  uploading several files at once, and summaries and quizzes from files selected in the Course Workspace
  ([`frontend/README.md`](frontend/README.md), gates `docs/F0A_GATE.md` … `docs/F2_GATE.md`).
- **Before production or public use:** HTTPS and deployment hardening, a privacy notice and consent for the external AI
  provider, account deletion ([`docs/RELEASE_READINESS_PLAN.md`](docs/RELEASE_READINESS_PLAN.md)). The production
  hardening Sprint 1 left open (edge proxy and TLS, shared rate-limit store, PostgreSQL, several workers, lockout and
  campus-NAT policies, a migration rehearsal) is in
  [`docs/PRODUCTION_FUTURE_WORK.md`](docs/PRODUCTION_FUTURE_WORK.md). These gates apply whatever the feature roadmap
  below delivers; green CI is not evidence of production readiness.

## Roadmap

This section is the single roadmap reference. Other documents link here and don't repeat it. The four sprints run in
this order, with a performance and capacity hardening sprint between Sprints 3 and 4. Nothing in them is approved work beyond what the status says: estimates, models and limits are listed only
where they are decided, and none are decided yet.

Status key: **Exists** means built and tested today. **Partial** means some of it exists, and the note says what.
**Not started** means nothing exists yet.

### Sprint 1: Security and resilience

Scope: an authorized, defensive assessment of the local system only. All tests are non-destructive and run on an
isolated local stack with its own test database; no external system or third-party service is tested.
**Complete** (2026-11-28/29; six commits, CI green): findings, fixes and measurements are in
[`docs/SPRINT1_SECURITY_REPORT.md`](docs/SPRINT1_SECURITY_REPORT.md). "Exists" here means built and tested on
localhost; it is not a claim of production readiness. The deferred production items are PFW-01..PFW-08 in
[`docs/PRODUCTION_FUTURE_WORK.md`](docs/PRODUCTION_FUTURE_WORK.md).

| Item | Status | What exists now, and what is left |
|---|---|---|
| Threat model | Exists | [`docs/THREAT_MODEL.md`](docs/THREAT_MODEL.md): data flow, assets, trust boundaries (including the Next.js proxy), attack surface, abuse cases, test plan. |
| Authorization matrix | Exists | In the threat model (section 7). Evidence: the route-wide unit test (`test_g5_security.py`) and a live sweep of the isolated stack (`security/authz_sweep.py`: 44 operations, 0 violations, mixed id arrays included). |
| Upload and proxy authentication order | Exists | `/api/v1` goes through a streaming route handler instead of the rewrite: unauthenticated or oversized uploads are refused before a byte is read, bodies are backpressured (with a stalled backend, 4.3 MiB accepted instead of 90 MiB), and the client address reaches the backend. The 100 MB per-file limit is unchanged. |
| Course, conversation and retry limits | Exists | New per-user limits: course creation 30/h, conversation creation 60/h, document retry 10/h, password change 5/h; registration also 200/h site-wide. |
| Rate limiting | Exists (single process) | Per-IP limits now see each browser user's address (they were global behind the proxy: finding S1-01). A forged `X-Forwarded-For` can still escape them while Next.js is reached directly; the deployment's edge proxy must overwrite it (R1). A shared store for several processes is also R1. |
| Atomic generation deduplication | Exists | Migration 0009: partial unique indexes decide which concurrent identical request creates the job; only that one is charged. Measured: 10 logical operations created 45 jobs before, 10 after. One background runner, so no per-user concurrency cap was needed. |
| CSP and security headers | Exists | A nonce-based CSP on every page (`frontend/middleware.ts`), enforced; the whole E2E suite runs under it with no violation. HSTS belongs to the TLS proxy (R1). |
| ZIP-bomb and parser defenses | Exists | M2 defenses plus Sprint 1: symlink entries and NUL-byte member names rejected, low-threshold tests for every archive limit, an output-size test, embedded and nested objects. |
| Security regression tests | Exists | M1-M5 gate tests plus 31 new backend tests (`test_s1_*`), 9 proxy unit tests and 4 browser tests (`security.spec.ts`). |
| Controlled load baseline | Exists | `security/loadtest/` (Locust): read, control and generation-admission flows at 1/10/25/50 users, a 100-user read spike and recovery, with the provider mocked. Every local target met: 0% read errors, read p95 ≤ 9 ms. |
| Before/after report | Exists | [`docs/SPRINT1_SECURITY_REPORT.md`](docs/SPRINT1_SECURITY_REPORT.md). Open decisions: the lockout trade-off (S1-10) and registration behind a shared campus network (S1-15). |

### Sprint 2: Mastery data model

Scope: a backend model of what each student knows per topic, built from submitted quiz attempts, that says how sure it
is. Implemented 2026-11-29; specification and measurements in
[`docs/MASTERY_MODEL.md`](docs/MASTERY_MODEL.md). Mastery is formative guidance, never an official grade, and
`mastery_v1` is an explainable initial heuristic that still needs calibration on real learner data.

| Item | Status | What exists now, and what is left |
|---|---|---|
| Topic taxonomy strategy | Exists | Course-scoped topics (`course_topics`, `topic_aliases`): the model's label, normalised (Unicode, case, punctuation, Arabic marks) and merged only on an exact key. No fuzzy or LLM merging (deferred); no topics extracted from documents. |
| Question-to-topic mapping | Exists | `quiz_questions.topic_id`, set when a question is generated; a backfill command maps older questions. Empty labels stay unmapped: no topic is invented. One topic per question. |
| Mastery events | Exists | `mastery_events`: one immutable row per graded answer, written in the submission transaction; unique per attempt result (exactly once), deleted with its attempt. |
| Evidence count | Exists | Answers, distinct questions, attempts and quizzes per topic; at least 3 distinct questions before any score. |
| Confidence | Exists | low / medium / high from distinct questions (3, 6, 12), at least 2 attempts for high, lower when stale (> 90 days). |
| Recency and consistency | Exists | Recency-weighted accuracy (a wrong recent answer lowers it); consistency only with ≥ 3 attempts and ≥ 6 items; trend over earlier and later attempts. |
| Explainable scoring | Exists | `mastery_v1` = 0.6 accuracy + 0.2 recent accuracy + 0.2 stable accuracy, every term returned; course score only with ≥ 3 measured topics and ≥ 50% coverage. |
| API endpoints | Exists | `GET /courses/{id}/topics`, `GET /courses/{id}/mastery`, `GET /courses/{id}/mastery/topics/{topic_id}`; owner-only, generic 404, no model call. |
| Migration and tests | Exists | Migration 0010 (additive) and `python -m backend.app.services.mastery_backfill`; tests `test_s2_*`. Not yet calibrated on real learner data. |

### Sprint 3: Adaptive learning UX

Scope: show students their mastery and let them practise weak topics. Implemented 2026-11-29, except that
personalized quiz **generation is switched off**: team decision [T-7](docs/TEAM_DECISION_T-7.md) is still
**Proposed**, so `personalized_practice_enabled` defaults to `False`. Under T-7, personalized quizzes are formative
practice only:
- they never change an official grade or an existing result;
- a normal quiz stays available;
- adaptive high-stakes exams stay out of scope.

Turning generation on needs:
- the team's acceptance of T-7;
- the P1 privacy precondition;
- one bounded real-provider check.

See [T-7, "Open approval"](docs/TEAM_DECISION_T-7.md#open-approval-2026-11-29).

Topic coherence applies to newly generated quizzes only. Courses with sparse evidence, including today's development
data (9 known topics, none measured), stay "insufficient evidence", and no score is shown, until more different
questions are answered.

No learning-outcome improvement is claimed. The weights and thresholds are initial heuristics, not yet calibrated.

Specification: [`docs/MASTERY_MODEL.md`](docs/MASTERY_MODEL.md) sections 13 and 14.

| Item | Status | What exists now, and what is left |
|---|---|---|
| Mastery dashboard | Exists | `/courses/{id}/mastery`, linked from the course workspace. It has four states: no evidence; building evidence ("n of 3 different questions"); measured topics with score, confidence, trend and "Why this score?"; and the course overview, where coverage is shown separately from the score. A topic without enough evidence shows no score. The main Dashboard's course-independent "weakest topics" row is still hidden. |
| Weak-topic review | Exists | Measured topics are listed weakest first. "What to practise next" names the topics to review and the topics closest to being measured. "Build evidence" opens the quiz form on that topic's file. |
| Topic coherence | Exists | New quizzes are offered the course's existing topics (bounded, tagged, same source documents) and asked for broad concepts. Matching is by tag or exact normalised label only, never fuzzy. Old topics are not merged. Offline harness: `evaluation/topic_coherence_harness.py`. |
| Normal quiz remains available | Exists | The quiz from selected files and "Retry wrong answers" are unchanged. The quizzes page names all three kinds of practice separately. |
| Personalized practice quiz | Built, switched off (T-7 Proposed) | `POST /courses/{id}/quizzes/personalized` answers 409 `decision_not_enabled` until the team accepts T-7. The dashboard shows a preview and no generate button. Tested with the switch on, using mocked provider responses only. |
| New question allocation | Exists | `personalized_practice_v1`: 50/30/20 (needs review / developing / spaced review), largest-remainder rounding, 2–6 topics, balanced, weakest and focused modes. `GET /courses/{id}/practice/plan` computes it deterministically, with no model call. |
| Explanation for topic selection | Exists | Each planned topic shows its reason and score. The plan names its strategy and scoring versions. A personalized quiz shows its targeted topics. |
| Source citations | Exists | Personalized questions use the normal grounding and validation pipeline, with the same citations in the review. |
| Progress after each attempt | Exists | The review says that answers count as mastery evidence and links to the dashboard. The dashboard shows each topic's trend across attempts once there is enough evidence. |

### Pre-Sprint-4: Performance, capacity and overload hardening

Scope: measured operating limits and graceful overload before audio adds heavier work. Done 2026-11-30 to 2026-12-01, on localhost
only, measured on the final configuration (64 threads, 24 chat slots). The numbers describe the tested envelope of one machine, not a production service level. Record:
[`docs/PERFORMANCE_AND_CAPACITY.md`](docs/PERFORMANCE_AND_CAPACITY.md).

| Item | Status | What exists now, and what is left |
|---|---|---|
| Overload behaviour | Exists | A connection-pool deadlock collapsed the service at about 100 clients without think time (25 requests a second, 30 s timeouts, no recovery within 60 s). Now: admission control before any thread, with threads and connections sized in order. Overload gets a fast 503 with `Retry-After`; normal service within about 5 s of the load dropping. 0 unexpected errors in about 3.4 million requests across the final runs. |
| Rate limiting | Exists | The existing sliding-window security and cost limits are kept. New: a per-user token bucket (burst 60, 10 a second), with `RateLimit-*` headers. Per process. |
| Concurrency and queues | Exists | Separate slots for ordinary requests, chat and uploads. Generation: 3 active jobs per user (429) and 50 queued for all (503). Processing: 100 queued for all (503). Round-robin order across users; a per-job execution deadline (`generation_timeout`) and queue-wait deadlines (`queue_expired`); the provider's `Retry-After` honoured. Spike, capacity and breakpoint measured per class (reads, login, upload, writes, job admission, polling). |
| Database | Exists | Quiz-list N+1 removed; constant query counts at 10,000 events. The connection is released while the provider answers. Query p95 ≤ 5 ms and pool wait ≤ 0.1 ms under every load; 0 lock errors. SQLite stays single-writer. |
| Caching | Not added, on purpose | No read costs more than about 15 ms at the tested volumes, and the limit is the CPU of the Python process, not the database. Every API response stays `no-store`. |
| Observability | Exists | `/internal/metrics`: loopback only, off by default, low-cardinality labels. HTTP, database (queries, transactions, pool wait, busy errors), job lifecycle (admitted, deduplicated, rejected, started, finished by outcome, queue wait, execution) and event-loop lag, with a configuration fingerprint. |
| Multi-process / shared store | Not started (PFW-01, PFW-04, PFW-05) | Measured: 2 and 4 processes give about 2.4× and 4.6× read throughput, but multiply in-memory limits (5 → 10 → 19 logins passing a limit of 5) and break the embedded vector store. One process is enforced by default. |
| Endurance | Exists (30 min) | Stable latency (p95 6–7 ms), no stuck jobs, flat file descriptors and WAL; RSS level at about 800 MiB with `MALLOC_ARENA_MAX=2` (now documented). A 4–8 hour run is scripted, not run. |
| Conversation messages | Not started (pre-production blocker) | One conversation returns every message (823 KiB at 2,000). Pagination changes the chat contract and is a follow-up. |

### Sprint 4: Audio MVP

Scope: study from recorded lectures as well as documents. Nothing audio-related exists; uploads accept PDF, PPTX and
DOCX only.

| Item | Status | Notes |
|---|---|---|
| Audio upload and validation (MP3, WAV, M4A) | Not started | Would extend the content-checked upload path. Duration and size limits are not set; they are to be decided from measurement. |
| Asynchronous transcription | Not started | A background job, like document processing. The transcription model and its runtime (local or hosted) are an open decision. If audio is sent to an external provider, the P1 privacy consent is required before any non-team user. |
| Timestamped transcript | Not started | |
| Indexing into summary, chat and quiz flows | Not started | Would reuse chunking, embeddings and the course-scoped vector store. |
| Timestamp citations and audio player | Not started | Citations today point to pages and slides. |

Built by the IntelliStudy team; backend and AI pipeline led by Mohamed Amir Kamal; supervised by Prof. Gamal Ebrahim.
