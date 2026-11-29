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
this order. Nothing in them is approved work beyond what the status says: estimates, models and limits are listed only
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

Scope: a backend model of what each student knows per topic, built from quiz attempts, that can say how sure it is.

| Item | Status | What exists today, and what is missing |
|---|---|---|
| Topic taxonomy strategy | Not started | Each generated question carries a short topic name written by the model (1-80 characters). No topics are extracted from documents and there is no course taxonomy. The strategy (extracted, model-proposed, or fixed per course) is undecided. |
| Question-to-topic mapping | Partial | One topic string is stored per question and grouped case- and space-insensitively. Missing: mapping to taxonomy topics, so a topic is recognised across quizzes. |
| Mastery events | Not started | Attempts, answers and grading results are stored and could feed events. No event record exists. |
| Evidence count | Not started | |
| Confidence | Not started | |
| Recency and consistency | Not started | |
| Explainable scoring | Partial | Attempt results include a score per topic for that attempt (`topics` in the results response). No score combines attempts, and no explanation of a score exists. |
| API endpoints | Not started | No mastery routes exist. |
| Migration and tests | Not started | The latest migration is 0008 (combined summaries). |

### Sprint 3: Adaptive learning UX

Scope: show students their mastery and let them practise weak topics. **Blocked** until Sprint 2 is complete and the
T-6 successor decision, [T-7](docs/TEAM_DECISION_T-7.md) (status: Proposed), is accepted. Under T-7, personalized
quizzes are formative practice only: they never change an official grade, a normal quiz stays available, and adaptive
high-stakes exams stay out of scope. This is frontend milestone F5 in
[`docs/FRONTEND_IMPLEMENTATION_PLAN.md`](docs/FRONTEND_IMPLEMENTATION_PLAN.md).

| Item | Status | What exists today, and what is missing |
|---|---|---|
| Mastery dashboard | Not started | The Dashboard deliberately hides the "weakest topics" and recommendation rows, because there is no data for them. A topic with too little evidence must show "not enough evidence yet", never a score (T-7). |
| Weak-topic review | Not started | |
| Normal quiz remains available | Exists | Today's quiz from selected files, and "Retry wrong answers", stay as they are. |
| Personalized practice quiz | Not started | Needs T-7 accepted and Sprint 2 done. |
| New question allocation | Not started | Quiz generation takes a question count and source documents only. |
| Explanation for topic selection | Not started | Required by T-7: the student sees why each topic was chosen. |
| Source citations | Exists for today's quizzes | Every question is validated against quoted evidence; the review shows the explanation, the evidence and its cited source. Practice quizzes must keep this. |
| Progress after each attempt | Partial | Results show the score, the per-topic score for that attempt and the quiz's attempt history. Missing: progress across attempts and quizzes. |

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
