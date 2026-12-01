# Performance, capacity, rate limiting and caching (pre-Sprint-4 hardening)

**Status:** sprint record, final configuration measured 2026-11-30 and 2026-12-01. Starting point `post-eval-quality`
at `e584391`. This sprint changed no product feature: personalized practice remains disabled, T-7 remains Proposed,
`mastery_v1` is unchanged, and Sprint 4 (audio) has not started.

**Scope of the numbers.** Every number here comes from one machine (section 1), on localhost, with a mocked model
provider. The numbers describe the tested envelope of *this* environment. They are **not** production service levels,
and they do not transfer to other hardware, a network, a real provider or several instances.

**Configuration measured.** Unless a table says otherwise, every result is from the final configuration. Its
fingerprint is **`0dae6c4eecca`**: 64 API threads, admission slots 28 general / 24 chat / 4 upload, pool 68.
`GET /internal/metrics` reports the fingerprint, and every run checks it before and after. Results from the earlier
40-thread / 6-chat-slot configuration are superseded; Appendix A keeps them for history only.

**Acceptance summary:** [`PERFORMANCE_ACCEPTANCE.md`](PERFORMANCE_ACCEPTANCE.md) has one table per test family,
computed from the saved runs, and answers the rate-limit, backpressure, caching and envelope questions.

**Where the evidence is.** Raw evidence (CSV, sampler output, reports, metric snapshots and probe JSON) is kept
outside the repository, in `../perf-artifacts/`. It is not committed:

- `runs/final-before` and `runs/final-after` (E1–E6);
- `final/classes` (per-class runs);
- `final/soak`;
- `final/classes/invalid` (discarded runs, with the reason).

The tools that produce it are committed in [`security/`](../security/):

- `stack.sh`, `seed.py`, `remint.py`, `stub_provider.py`;
- `loadtest/locustfile.py`, `run_flow.sh`, `metrics_delta.py`, `probes.py`, `query_counts.py`, `volume.py`,
  `report.py`, `sample.py`, `soak.sh`.

## Summary

The baseline had one severe defect: **congestion collapse caused by a connection-pool deadlock.**

**Before.**
- 40 API threads shared SQLAlchemy's default pool of 15 connections (5 plus 10 overflow).
- Above roughly 50 concurrent clients, requests that held a connection waited for a thread, while the threads waited
  for a connection. Nothing moved until the 30 s pool timeout.
- At 100 clients with no think time, throughput fell from about 500 to 24 requests a second. The errors were 30 s
  timeouts (500).
- The service kept failing after the load stopped: every request in the recovery stage got 500, after up to 80 s.
- One baseline stress run logged 963 pool timeouts and 927 unhandled errors.

**After (final configuration).**
- Admission control runs in the event loop, before any thread is used.
- Admitted slots are never more than the threads, and threads are never more than the connections.
- Overload gets a fast 503 with `Retry-After`. The queued requests drain within about 4 s of the load dropping, and
  service is normal from the 5th second.
- About 3.4 million requests ran across every final-configuration run, with **0 unexpected errors** (no 500, no
  network error), **0 pool timeouts** and **0 database-locked errors**.

**Also added.**
- A per-client token bucket (fairness between users).
- Separate admission slots for chat (whose threads wait on the provider) and for uploads.
- Bounded generation and processing queues, with per-user caps, round-robin order across users and **queue-wait
  deadlines** (`queue_expired`).
- A per-job execution deadline (`generation_timeout`).
- The database connection is released while the provider answers.
- The provider's `Retry-After` is honoured.
- The quiz-list N+1 is removed.
- Database, job-lifecycle and event-loop metrics, with the configuration fingerprint.
- A guard against running several processes by accident.

**Not added, on purpose.**
- No Redis.
- No application cache.

The measurements do not justify either for the supported single-process deployment: database queries stay at p95
≤ 5 ms under every load, and CPU in the one Python process is the limit (sections 9 and 13).

## 1. Environment

| | |
|---|---|
| CPU | AMD Ryzen 9 9900X, 12 cores / 24 threads |
| Memory | 59 GiB |
| OS | Ubuntu 26.04.1, Linux 7.0, NVMe disk (the test database is on disk, not tmpfs) |
| Runtime | Python 3.12.16, FastAPI 0.165, Uvicorn 0.54, SQLAlchemy 2.1.9, SQLite 3.53.1 (WAL, `synchronous=NORMAL`, `busy_timeout` 30 s), Node 24.22.3, Next.js 15.5 (`next start`) |
| Process model | 1 uvicorn process; sync routes on anyio's thread pool (40 before, 64 after); 1 document-processing thread, 1 generation thread; `MALLOC_ARENA_MAX=2` |
| Provider | `security/stub_provider.py` (deterministic; latency and failure modes set by a control file); never a real model, never a cost |
| Load | Locust 2.47 (4 processes for no-think runs), from the same machine; `security/loadtest/sample.py` once a second for CPU, RSS, file descriptors, threads, database and WAL size; `/internal/metrics` before and after each run |
| Background | An unrelated, mostly idle local web application was running on the machine during every run, before and after alike |

Load generator and server share one machine, so the measured ceilings include the cost of generating the load.

## 2. Request path and endpoint cost

The request path is:

1. browser → Next.js route-handler proxy (streams bodies; no upstream timeout of its own; undici defaults);
2. uvicorn → middleware: request id → security headers → body limit → CORS → unhandled error → **capacity**;
3. the sync handler on the thread pool → SQLAlchemy session → SQLite.

Background work runs on two threads, each taking jobs from a table.

46 of the 47 API routes are synchronous. The cost classes, in process, are from `security/loadtest/query_counts.py`:

| Class | Routes | Cost (statements, p95 in process) |
|---|---|---|
| Cheap read | `/auth/me`, `/courses`, `/courses/{id}`, `/documents/{id}` | 1–2 statements, ≤ 2 ms |
| Database read | document list, summaries, quiz, attempts, results, conversations, topics, mastery, practice plan | 3–10 statements, ≤ 15 ms at the extra-large volume (section 12) |
| Polling | `GET /quizzes/{id}`, `GET /documents/{id}` while generating or processing | as a database read, every 2 s per open page |
| Write | course and conversation creation, answers, submit, retry | 1 short write transaction (SQLite: one writer at a time) |
| Upload | `POST /courses/{id}/documents` (async, streamed to disk) | disk I/O; parsing happens later on the processing thread |
| Parser job | sandboxed parse and index, 1 at a time | seconds to minutes; up to 600 s and 2 GiB per document |
| Generation admission | summary, combined summary, quiz, regenerate, personalized | checks, a claim and a cost estimate: fast; no provider call |
| Generation execution | summary, quiz and combined-summary jobs, 1 at a time | provider calls (seconds each with a real model) |
| Chat | `POST /conversations/{id}/messages` | retrieval, then **one synchronous provider call inside the request** |
| Authentication | login, register, password change | Argon2id at 64 MiB (CPU and memory) |

## 3. Rate-limiting algorithms

| Algorithm | Bursts | Memory per key | Boundary or fairness issue | Retry-After | Fits |
|---|---|---|---|---|---|
| Fixed window | 2× the limit across a boundary | 1 counter | boundary burst | until the window ends | nowhere here: the boundary burst is not harmless for login or cost |
| Sliding-window log | none beyond the limit | one timestamp per allowed event (≤ limit) | exact | exact (oldest event) | **small limits that guard security or cost**: login 5/min, register, password, generation 5–10/h, uploads, retries |
| Sliding-window counter | approximation | 2 counters | approximate at the edges | approximate | large limits where exactness matters little; not needed here |
| Token bucket | a burst of `capacity`, then the refill rate | 2 floats | fair, smooth | exact (time to the next token) | **high-volume authenticated traffic**: page loads burst, then a steady rate |
| Leaky bucket (queue) | none; smooths output | a queue | adds latency instead of refusing | n/a | background jobs, where it is the queue itself |
| GCRA | as a token bucket | 1 timestamp | same as a token bucket | exact | equivalent to the token bucket chosen; no gain in one process |

**Decision.**
- The existing **sliding-window log** (`core/ratelimit.py`) stays for every security and cost limit. Its counts are
  small (memory is bounded by the limit) and it is exact. The boundary behaviour is tested (`test_comp_03`).
- A new **token bucket** (`core/capacity.py`) protects ordinary traffic per client. A clock that moves backwards
  never adds tokens and never locks a client out (`test_comp_04`).
- **Admission slots** bound long-running work.
- The **job queues**, with caps, fair order and wait deadlines, act as the leaky bucket for background work.

## 4. Rate-limit and admission policy

| Class | Algorithm | Capacity / refill | Key | Response |
|---|---|---|---|---|
| Every API request, valid token | token bucket | 60 burst, 10 a second | user (token subject, verified without a database query) | 429 `too_many_requests`, `Retry-After`, `RateLimit-*` |
| Every API request, no valid token | token bucket | 120 burst, 20 a second | client address (IPv6 by /64, IPv4-mapped IPv6 as IPv4, trusted-proxy rules) | same |
| Health, CORS preflight, `/internal/metrics` | none | | | |
| Login | sliding log | 5 a minute | address (/64) and account | 429 `rate_limited`, `Retry-After`, plus lockout |
| Registration | sliding log | 3 an hour; 200 an hour site-wide | address; global | same |
| Password change | sliding log | 5 an hour | user | same |
| Refresh | sliding log | 30 an hour | user | same |
| Course / conversation creation | sliding log | 30 / 60 an hour | user | same |
| Upload | sliding log + caps | 20 files an hour; 5 active per user; 100 queued for all | user; global | 429 `queue_full` (`Retry-After` 30 s); 503 `processing_busy` |
| Failed-document retry | sliding log + caps | 10 an hour; same caps (checked first, so a refusal costs no slot) | user | same |
| Chat | sliding log + budget + slots | 20 a minute; daily tokens; 24 concurrent for all | user; global | 429; 503 `server_busy` |
| Summary, combined summary | sliding log + budget + caps | 10 an hour; 3 active per user; 50 queued for all | user; global | 429; 429 `too_many_jobs`; 503 `generation_busy` |
| Quiz, regenerate, personalized | sliding log + budget + caps | 5 an hour; the same caps | user; global | same |
| Attempts | sliding log | start 30, answer 600, submit 30 an hour | user | 429 |
| Ordinary requests | admission | 28 general, 24 chat, 4 upload slots; up to 256 wait ≤ 2 s | global | 503 `server_busy`, `Retry-After: 2` |
| Queued generation job | wait deadline | 1,800 s in the queue | job | job fails `queue_expired` (retryable) |
| Queued processing job | wait deadline | 3,600 s in the queue | job | document fails `queue_expired` (retryable) |

**Ordering.**
- Bucket → admission → route.
- Inside a route: ownership → queue caps → rate limit → budget.
- A refusal never confirms that another user's object exists (Sprint 1, `test_s1_lim_03`/`04`).
- A queue-cap refusal costs no rate slot (`test_cap_15`).
- Reused in-flight work (deduplication, S1-05) never reaches the caps.

**Keys and bypasses.**
- A token's subject is its user, so new tokens (logout and login) share the bucket.
- Without a valid token, the key is the peer address. `X-Forwarded-For` is believed only from configured trusted
  proxies (S1-01; `test_cap_09`, `test_comp_02`).
- IPv6 is grouped by /64 (`test_s1_ip_04`, `test_comp_01`).
- Query strings and route spellings do not matter: the key is the client, not the path.
- A restart empties every bucket and window. That is documented, it errs towards allowing, and it is tested
  (`test_comp_05`).
- Bucket memory is bounded: at most 50,000 keys, with the least recently used dropped (`test_cap_02`).

**Shared store.**
- All of this is per process. One uvicorn process is the supported deployment.
- `main.py` refuses a second process on the same data directory unless `INTELLISTUDY_ALLOW_MULTIPLE_PROCESSES` is set
  (`test_cap_25`). Several processes multiply every limit and run several job loops (section 10).
- Redis was not added. Nothing in the intended deployment runs several processes. A shared store is required before
  any multi-process or multi-instance deployment (PFW-01).

**Redis outage policy, for that future store.**
- Generation and upload admission: fail closed.
- Login: keep a strict local emergency limit.
- Ordinary reads: may fall back to the local bucket.

## 5. Concurrency, backpressure, timeouts

**Threads and connections.**

`api_threads` (64; anyio's default was 40) is set on anyio's limiter at startup. The database pool is
`api_threads + 4` (68), with no overflow and a 10 s timeout (`TimedQueuePool`). A configuration check enforces:

    admission slots (28 + 24 + 4 = 56)  ≤  api_threads (64)  ≤  pool (68)

An admitted request therefore always finds a thread, and a thread always finds a connection (`test_cap_07`,
`test_cap_14`). Under every final-configuration load, the measured pool wait was p95 ≤ 0.1 ms, with 0 timeouts.

**Waiting and cancellation.**
- A request waits at most 2 s for a slot, in a bounded waiting room (256), then gets 503.
- If the waiting task is cancelled, its place is released (`test_cap_05`).
- A request that fails with an unhandled error releases its slot (`test_comp_16`). So does a failed upload
  (`test_comp_28`).
- Uvicorn does not cancel a request when its client disconnects (HTTP/1.1). An abandoned request therefore keeps its
  waiting place for at most 2 s. If it is admitted in that time, it runs to completion. The waste is bounded by the
  wait and the slots.
- Health is never gated.

**Chat.**
- 24 slots, because each holds a thread for the provider's whole answer.
- The connection is released during the provider call (`MeteredLLM`), but only when nothing is pending
  (`test_cap_20`).

**Generation.**
- One worker thread.
- A global queue cap (50 → 503) and a per-user cap on queued and running jobs (3 → 429).
- Round robin across users: the least recently served user goes first (`test_cap_17`, `test_comp_25`).
- **Execution deadline, 900 s:** no provider call starts after it. The job fails as `generation_timeout`, which can be
  retried (`test_cap_21`, `test_comp_19`).
- **Queue-wait deadline, 1,800 s:** a job that waited longer is claimed atomically and failed as `queue_expired`. It
  never starts, and polling shows the code (`test_comp_20`–`22`).
- `recover()` requeues jobs left running by a crash. They are not expired (`test_comp_23`).

**Processing.**
- One worker thread.
- Per user 5; global 100 → 503 before any byte is stored (`test_cap_19`).
- The same round robin.
- Parse timeout 600 s (sandbox).
- **Queue-wait deadline, 3,600 s → `queue_expired`.** The document can be retried (`test_comp_26`).

Why these deadlines? At the measured single-worker rate (a small PDF parses in under 5 s; a stub generation takes
about 0.4 s), a full queue drains in minutes. A job still queued after 30 or 60 minutes means a stuck or failing
provider or parser. The student is better served by a retryable failure than by an indefinite spinner.

**Provider client.**
- Timeout 60 s per call, with 2 retries (3 attempts at most) on connect and read timeouts (`test_comp_29`).
- Exponential backoff with jitter: 1 s × 2ⁿ × 0.5–1.5.
- The provider's `Retry-After` is honoured. Above the 30 s cap, the call fails at once instead of holding a worker
  (`test_cap_22`, `_23`).
- Retries only on 408/409/429/5xx and network errors. A permanent error (400) is never retried (`test_comp_30`).

**Frontend.**
- Queries retry at most twice, never after a 429 or an authentication failure.
- The delay is at least `Retry-After` (≤ 30 s), with jitter (`query-retry.test.ts`).
- Mutations never retry.
- Polling: every 2 s, doubling to 30 s after failures, stopping after 5.
- `queue_expired` and `generation_timeout` have their own messages.

**Proxy.** The Next.js proxy forwards the browser's abort signal, so the proxy stops waiting. The backend still
finishes, or is refused within 2 s (see the waiting rule above).

## 6. Observability

`GET /internal/metrics` (JSON) is:
- off by default;
- for loopback peers only;
- refused if `X-Forwarded-For` is present;
- outside `/api/v1`, so the frontend proxy never forwards it (`test_cap_11`, `_12`).

It starts with `config`: the capacity settings and their fingerprint (`test_comp_13`).

| Area | Counters | Histograms | Gauges |
|---|---|---|---|
| HTTP | `http_requests_total` (route template, status); `admitted_total`, `admission_rejected_total` (class); `rate_limited_total` (scope) | `http_request_ms` (class) | active and waiting requests; slots in use per class; bucket counts |
| Database | `db_queries_total` (verb: SELECT, INSERT, UPDATE, DELETE, OTHER); `db_pool_timeouts_total`; `db_busy_errors_total`; `db_errors_total` (exception type) | `db_query_ms` (verb); `db_pool_wait_ms`; `db_transaction_ms` (commit, rollback) | `db_pool_size`, `db_pool_checked_out`, `db_active_transactions` |
| Jobs | `jobs_admitted_total`, `jobs_deduplicated_total`, `jobs_started_total`, `jobs_retried_total` (kind); `jobs_rejected_total` (kind, reason: `global_cap`, `user_cap`); `jobs_finished_total` (kind, outcome: completed, failed, timed_out, cancelled) | `job_queue_wait_ms`, `job_execution_ms` (kind) | queued and running jobs per queue |
| Process | | `event_loop_lag_ms` (one sampler task, every 0.5 s) | `event_loop_lag_ms_last`, `_max`; RSS, open file descriptors, threads |

Labels come from fixed vocabularies. Job kinds are `summary`, `course_summary`, `quiz` and `processing`, and anything
else becomes `other`. An unknown outcome becomes `failed` (`test_comp_31`). There is no SQL text, and there are no
user, course or document ids, paths, files or tokens in any label (`test_cap_11`, `test_comp_13`). After the whole
volume run, the registry held a bounded set of label values (section 12).

Event-loop lag matters because the capacity middleware runs in the loop. Sync routes run on threads and do not block
it. The sampler is one task, and shutdown stops it (`test_comp_14`, `_15`).

## 7. Method

Before and after ran on the same machine, with the same seed and the same workloads, one stack at a time:
- **before:** a pristine export of `e584391`;
- **after:** the working tree, at fingerprint `0dae6c4eecca`.

The isolated stack:
- binds only to 127.0.0.1;
- uses a disposable database and storage on NVMe;
- uses the stub provider;
- uses test-only accounts.

The development database and `data/uploads/` were never used.

The seed is 60 test-only accounts. Each has a course, a processed PDF, a summary, a 5-question quiz and a submitted
attempt. Access tokens are re-issued before each run (`security/remint.py`; JWT-04 keeps them at 30 minutes).

Each run records:
- the stage and class of every request;
- the process, once a second;
- the metrics snapshot before and after (`run_flow.sh`, `metrics_delta.py`; a fingerprint mismatch marks the run
  invalid).

**Expected and unexpected answers.** The reports' "Errors" column counts every non-2xx answer, including the answers
the protection is designed to give:
- 429 from a limiter;
- 503 from admission or a queue cap;
- deliberate 401s (wrong passwords, unknown accounts, anonymous uploads);
- 409s (a conflict on an attempt shared by two simulated users).

**Unexpected** answers are 500s and network errors. The tables below give both.

**Invalid runs.** Three runs were discarded and kept in `final/classes/invalid/` with the reason: the first hot-key
run and the first scale runs. A missing seed password file broke the hot-key run. In the scale runs, a stack option
skipped secret generation, so the stack never started, and the sampler missed multi-worker PIDs. The tooling was
fixed, and the runs were redone.

| Run | Workload |
|---|---|
| E1 | student read flow through the Next.js proxy, think 0.5–2 s; 1/10/25/50/100 users, 60 s each |
| E2 | student flow straight to the API, no think time; 10 → 400 users, 40 s steps, then 60 s recovery (stress; limiter on) |
| E3 | spikes, no think time: 1 → 100 → 1 → 400 → 1 users (limiter on) |
| E4 | 40 chat questions at once, provider 10 s, while 8 readers loop health and course list (starvation) |
| E5 | 20 users × 3 quizzes at once, provider 0.5 s (generation queue) |
| E6 | active flow: polling every 2 s, attempts, answers, submits, mastery refresh, chat at 300 ms; 10/25/50 users |
| Classes | spike (2 → 100 → 2 users) and capacity steps (5 → 100 users, 30 s each) for login, upload, writes, job admission and polling, defaults on, provider 300 ms; abusive polling and read spikes with no think time |
| Raw | limiter **off**: read breakpoint 5 → 400 users, a hot key (every user on one account), starvation |
| Scale | 1, 2 and 4 uvicorn workers on one seeded database: limiter probe, read breakpoint, generation concurrency |
| Soak | 30 min, defaults: 40 student + 20 active users, a regeneration every 60 s, provider 300 ± 100 ms; alone on the machine |
| Volume | in process: `query_counts.py` at three data volumes, and `volume.py` (100 courses, a 2,000-message conversation, deleting an extra-large course, label cardinality) |

## 8. Results: before and after (E1–E6, final configuration)

| Run | Before (`e584391`) | After (final) |
|---|---|---|
| E1, 100 users through the proxy | 80.0 req/s; p50 / p95 / p99 6 / 8 / 118 ms; 0 errors | 80.1 req/s; 7 / 8 / 135 ms; 0 errors |
| E2, 50 users, no think | 502 req/s, p95 207 ms | limiter answers each account at its rate: 358 OK/s, p95 110 ms; the rest 429 in ≤ 2 ms |
| E2, 100 users | **24 req/s, p95 30.2 s, 5% 500** | 377 OK/s, p95 276 ms; 0 unexpected |
| E2, 200 users | **51 requests in 40 s, p95 60 s, 78% 500** | 420 OK/s, p95 642 ms; 0 unexpected |
| E2, 400 users | **43 requests, p95 90 s, 91% 500** | 90 OK/s; 21,542 fast 503 (p95 29 ms) and 429s; 0 unexpected |
| E2, recovery (1 user) | **28 requests, all 500, after 80 s** | queued requests drain in about 4 s; from the 5th second p95 2 ms |
| E3, spike to 100 | the service stalled (989 requests in the stage) | 11,597 OK, p95 351 ms, 0 unexpected |
| E3, after the 400 spike | 74% 500, p95 30 s | 503s stop at +2.5 s; normal from the 5th second |
| E4, 40 slow chats + readers | 40 admitted (about 15 at a time); chat p50 / p95 21 / 31 s; health and course reads stalled up to **21 s** | 24 admitted, 16 got 503 after 2 s; chat 13.4 s at most (10 s provider); health at most 0.68 s, course reads at most 0.23 s |
| E5, 60 quiz requests at once | 60 admitted, queue 59, drained in 31 s; slowest user's first result 25.2 s | 55 admitted + 5 × 503 (global cap); queue 54, drained in 29 s; slowest user's first result **11.3 s** (round robin) |
| E6, 50 active users | 23.0 req/s; p95 6 ms, p99 344 ms (chat); 0 errors | 23.2 req/s; p95 7 ms, p99 352 ms; 0 errors |
| Pool timeouts / unhandled errors in the logs | **963 / 927** | **0 / 0** |

Reading E2 and E3 after: the limiter is on, as in production. With no think time, each simulated user exceeds its
10 requests a second at once, so most answers are fast 429s. The OK rate is set by the buckets at low user counts and
by CPU above 100 users. In E4, the eight readers loop with no think time, so 2,063 of their course reads got 429 from
their own bucket. Health is never limited.

E1 and E6 are the same before and after: the protection costs nothing at realistic load.

In E5, the global cap of 50 is soft by the number of concurrent admissions, which is documented in
`GenerationService._check_queue`. No user had more than 3 active jobs.

## 9. Results per class (final configuration, defaults on)

Each class ran a spike (2 → 100 → 2 users, 20/45/45 s) and a capacity ramp (5/10/25/50/100 users, 30 s each), with
think time, on a freshly seeded stack. The provider stub answered in 300 ms. "Unexpected" means 500s or network
errors.

| Class | Spike: OK answers, p95, max | At 100 users | Protective answers (expected) | Unexpected | Database and loop |
|---|---|---|---|---|---|
| Login (1 in 5 wrong password, unknown accounts; one address per user) | 233 OK in 45 s; p95 150 ms; max 1.3 s | p95 100 ms, 99.8 req/s offered | `login:ip` 4,054 and `login:account` 116 × 429, before any Argon2 work | 0 | query p95 ≤ 10 ms; commit transaction p95 ≤ 1 s (Argon2 runs inside the login transaction; see below) |
| Upload (identical small PDF; some anonymous) | 1,111 × 202; p95 39 ms; max 262 ms | 287 × 202 in 30 s, p95 17 ms | 741 × 429 `upload:user` (20 an hour); 448 deliberate 401s | 0 | 60 documents parsed (identical files deduplicate: 1,068); parse ≤ 5 s each; queue wait p95 ≤ 300 s in the spike |
| Writes (courses, conversations, attempt answers and submit) | 221 req/s; p95 25 ms; max 0.84 s | 204 req/s (178 successful writes a second), p95 21 ms | spike / ramp: `course:create` (30 an hour) 314 / 776 × 429; 19 × 409 on a shared attempt | 0 | 0 busy errors; commit p95 ≤ 10–25 ms; pool wait ≤ 0.1 ms |
| Job admission (summary, quiz, combined summary, chat; user 0 is noisy) | 1,954 accepted (201/202), 2,608 × 503 `generation_busy` | 1,195 accepted in 30 s, p95 367 ms (chat dominates) | spike / ramp: `global_cap` 2,608 / 2,400 (503); `user_cap` 14 / 93 (429); deduplicated 730 / 951 | 0 | **every admitted job completed** (232 and 480); execution ≤ 0.5 s; queue wait p95 ≤ 30–60 s |
| Polling (every 2 s, realistic) | 2,200 OK; p95 85 ms | 50 req/s, p95 58 ms; CPU 14% | none | 0 | query p95 ≤ 2.5 ms |
| Polling, abusive (no think, 60 users) | 16,535 OK in 45 s (367/s); p95 145 ms | | 351,337 × 429 from the bucket | 0 | loop lag p95 ≤ 10 ms, max 175 ms |
| Reads, no think (100 users) | 16,898 OK (375/s); p95 288 ms | | 316,212 × 429 from the bucket | 0 | query p95 ≤ 5 ms; loop lag max 175 ms |

**Raw capacity, limiter off** (the cost of the work itself; `raw-breakpoint`):

| Users | Req/s | p95 | Errors |
|---|---|---|---|
| 5 | 609 | 13 ms | 0 |
| 25 | 471 | 88 ms | 0 |
| 50 | 453 | 175 ms | 0 |
| 100 | 445 | 399 ms | 0 |
| **150** | 444 | **514 ms** (first breach of the 500 ms budget) | 0 |
| 200 | 441 | 629 ms | 0 |
| 300 | 425 OK/s; the waiting room fills, so the rest get 503 at once | 620 ms | 503 only |
| 400 | 317 OK/s; 96.5% fast 503 (p95 20 ms) | | 503 only |
| recovery | last 503 at +2.4 s, then p95 2.2 ms | | |

Backend CPU stays at about 120% (one core plus native work) from 5 users up. Database query p95 stays ≤ 5 ms, pool
wait ≤ 0.1 ms, and loop lag p95 ≤ 25 ms (max 195 ms at 400 users). **The limit is the CPU of the one Python
process.** It is not the database, the pool or the event loop.

**Hot key** (limiter off, every simulated user on one account): 459 req/s at 25 and 50 users, the same as 60
distinct accounts (452). There is no hot-row or per-user contention.

**Starvation** (limiter off, 40 slow chats at once): 24 admitted, 16 × 503 after 2 s. Health reads stayed at p95
76 ms (max 0.3 s) and course reads at p95 23 ms (max 0.6 s) throughout.

**Login and Argon2.**
- Each address and account gets 5 attempts a minute. Excess attempts get 429 in microseconds, before any Argon2 work.
  At 100 users, the protective limit, not the CPU, set the successful-login rate (about 5 a second for 60 addresses).
- Raw Argon2 throughput on this machine (production parameters: 64 MiB, time cost 3, parallelism 1; in process,
  `final/classes/argon2.txt`): 75 ms per verification. Throughput is 13 a second on 1 thread and 69 on 8, then
  levels at **about 80 a second from 12 threads** (12 cores; memory bandwidth). Argon2 releases the GIL, so this is
  the login ceiling if the limits are not the binding constraint. It also bounds memory: 64 concurrent verifications
  would hold 4 GiB. The login spike peaked at 1.9 GiB RSS.
- Login verifies the password inside the transaction that reads the user. That holds a pool connection for one
  Argon2 verification (about 100–250 ms). It does not hold a write lock: the write that follows (refresh token)
  begins after the verification. With the pool at threads + 4, this cannot starve other requests (pool wait stayed
  ≤ 0.1 ms).

**Uploads.**
- Most of the spike's uploads were the same small PDF, so content deduplication answered most of them without a
  parse.
- Parsing load was therefore 60 documents (one per account), all parsed, each in under 5 s, on the single processing
  worker. That is about 12–20 small documents a minute.
- Larger or distinct documents parse more slowly. This is a limitation of the measurement, stated in section 14.

## 10. Scalability

One seeded database (seeded with one worker, so the per-process vector store holds every document), then 1, 2 and
4 uvicorn workers on it in turn (`SEC_REUSE_WORK`, `INTELLISTUDY_ALLOW_MULTIPLE_PROCESSES`). Each run had the limiter
off, so every number measures the work itself. Fingerprint `24618269e55a`: the final configuration with
`api_rate_limit_enabled=false`, the same as the raw runs of section 9. The sampler followed every worker process.

| Workers | Req/s at 10 users | Req/s at 200 users | p95 at 200 users | Total CPU | RSS (all processes) |
|---|---|---|---|---|---|
| 1 | 559 | 484 | 470 ms | 122% | 157 MiB |
| 2 | 1,330 | 1,233 | 209 ms | 240% | 656 MiB |
| 4 | 2,578 | 2,160 | 141 ms | 479% | 1,234 MiB |

- Throughput scales with processes: about 2.4× and 4.6×. Each process adds about 120% CPU. One process with 64
  threads loses some of its CPU to GIL contention, so two processes do slightly better than double.
- 0 pool timeouts, 0 busy errors and 0 lock errors at every worker count.
- About 1.2% 401s from 100 users on. The limiter probe that runs first locks the last seeded account. A locked
  account's tokens are refused (`services/auth.py`, correct behaviour), so the simulated users mapped to it got 401.
  The table counts throughput over all answers. The 200-only rates are 1–2% lower.

**Generation concurrency** (10 users × 1 quiz at once, provider 0.5 s; one generation runner per process):

| Workers | Admitted | Drained in | Outcome |
|---|---|---|---|
| 1 | 10 | 6.1 s (one job at a time) | all done, none failed |
| 2 | 10 | 3.1 s (two runners) | all done, none failed; the atomic claim ran each job exactly once |

**Per-address login limit across processes** (`final/classes/bypass-w*.json`). Fresh stacks, 30 attempts with unique
unknown e-mails, so only the in-memory per-address limit (5 a minute) applies:

| Workers | Passed the limit | Refused (429) |
|---|---|---|
| 1 | 5 | 25 |
| 2 | **10** | 20 |
| 4 | **19** | 11 |

The limit multiplies by the number of processes. The account lockout lives in the database, so it stays shared.

**Verdict.** More workers raise read throughput and generation concurrency, but **correctness breaks**:
- every in-memory limit multiplies (shown above);
- every process runs its own job runners;
- the embedded vector store is per process. In the first scale attempt, with 2 workers, a summary request answered
  404 because another process had indexed the document.

One process is therefore the supported configuration, and `main.py` refuses a second one by default. A multi-process
or multi-instance deployment needs a shared limiter (PFW-01), PostgreSQL (PFW-04) and a Chroma server (PFW-05) first.

## 11. Soak (30 minutes, final configuration, alone on the machine)

Defaults, limiter on: 40 student and 20 active users, a quiz regeneration every 60 s, provider 300 ± 100 ms,
`MALLOC_ARENA_MAX=2`. 73,945 requests. Nothing else ran during the soak; the volume test ran separately.

| Measure | Result |
|---|---|
| Latency | p95 6–7 ms in every 5-minute window (student and active), no drift |
| Unexpected errors | 0 |
| Other non-2xx | 60 × 401 at minute 28, exactly one per simulated user: the tokens issued at seeding expired (JWT-04), and each user reloaded the re-issued token and continued. All 4,202 requests after them succeeded. This is a harness artifact. |
| Jobs | 149 generations and 60 parses done; none queued or running at the end; 29 regenerations accepted (202) |
| Database | 0 pool timeouts, 0 locked errors, 0 unhandled errors; pool checked out 0–1 at each snapshot |
| Event-loop lag | max 35 ms over the whole run |
| RSS | 806 → 802 MiB: about 800 MiB throughout (slope −4.1, 0.3, 0.6 MiB a minute by third, within sampling noise) |
| File descriptors, threads | flat (153; 169–196) |
| WAL | flat at 4.0 MiB (checkpoints complete) |
| Database file | 1.65 → 4.33 MiB, linear in the data written |
| CPU | about 15% on average, the same in every third |

An earlier soak used default glibc arenas. Its RSS grew 761 → 1,017 MiB and was still growing (Appendix A). With
`MALLOC_ARENA_MAX=2`, which is now the documented runtime setting (backend README, `security/stack.sh`), RSS is level.
A `tracemalloc` check showed no Python-heap leak.

The run was 30 minutes. A 4–8 hour soak was not run. The command:

    PERF_OUT=<dir outside the repo> CHECKOUT=. LOCUST=<locust> SOAK_SECONDS=14400 security/loadtest/soak.sh

## 12. Volume

**Data volumes (`query_counts.py`, in process).** The extra-large set holds:
- 1,000 documents;
- 200 quizzes (2,000 questions);
- 50 conversations of 400 messages (20,000);
- 10,000 mastery events.

Results:
- **Statement counts** are constant at every volume for every endpoint. The quiz list needs 5 statements at 3 or 200
  quizzes; before, it grew from 7 to 54 between 3 and 50 quizzes.
- **Slowest reads at that volume (p95):** practice plan 14 ms (113 KiB), mastery 10 ms, topic detail 3 ms, quiz list
  4 ms.

**Courses, conversations, lifecycle and labels (`volume.py`).**

In process, on a throwaway database built from the extra-large set (`final/volume.md`):

| Check | Result |
|---|---|
| 100 courses for one user (10 other users with 10 each), paged at 50 | pages complete: 100 ids, 100 distinct, no other user's course; **2 statements per page**; about 1.5 ms and 9.8 KiB per page |
| One conversation of 2,000 messages | `GET /conversations/{id}` 27 ms, **823 KiB**: every message, no pagination (about 0.4 KiB a message) |
| Delete the extra-large course (1,000 documents, 200 quizzes, 50 × 400 messages, 10,000 events) | 204 in 1.67 s; **0 rows left** in documents, quizzes, conversations, topics, summaries, course summaries, mastery events, attempts and jobs; **0 orphans** in questions, answer keys, quiz sources, attempt results, messages and topic aliases; the other 199 courses were kept |
| Metric labels after the whole run | 13 distinct label values, 3 route templates: bounded |

**Conversation pagination: a documented pre-production blocker, not done here.** The response grows linearly with
the messages. At 2,000 messages it is still fast on localhost (27 ms), but 823 KiB is too much for a phone on a slow
network. Pagination changes the chat contract (API, frontend and tests), so it does not belong in a performance
sprint that must not change features. It must be done before production use with long conversations (section 15).

Course search and filter: the course list has no search. Its only filter is `include_archived` (one more predicate
on the same indexed owner query), and the volume run did not measure it separately. `limit` is capped at 100.

## 13. Caching (revalidated with the final metrics)

Every API response is `Cache-Control: no-store` (HTTP-03), so nothing private reaches a browser or shared cache.

| Endpoint | Cacheable? | Why |
|---|---|---|
| Health | no need | trivial |
| Course list, course, document metadata | no | 1–2 statements, ≤ 2 ms; private; mutable (status, rename) |
| Document list, quiz list, attempts, conversation list | no | ≤ 6 ms at every tested volume; private; change on every upload, quiz and submit |
| One conversation | no | grows with its messages (section 12); the fix is pagination, not a cache |
| Completed summary, completed quiz | possible (immutable until regenerated) | ≤ 3 ms; the saving does not justify the invalidation risk |
| Mastery overview, topic detail, practice plan | no | change on every submit; p95 ≤ 15 ms at 10,000 events; stale values would mislead (formative) |
| Answer keys, attempts in progress, sessions, eligibility | **never** | secret or correctness-critical |
| Polling (status) | no | the point is freshness; bounded by the client backoff instead |

**Decision: no application cache.** The final metrics confirm it:
- under every load, database query p95 stayed ≤ 5 ms (≤ 10 ms for writes), and pool wait stayed ≤ 0.1 ms;
- the hot-key run equalled the distinct-account run;
- the read breakpoint is the CPU of the Python process (about 120%), which spends its time on HTTP, validation and
  serialisation, not on queries.

A cache would save a few milliseconds of database time per request and still pay all of that CPU, while adding
invalidation, stampede and cross-user-leak risks.

If a later measurement justifies one:
- cache-aside;
- keys that include the owner, the resource and a version;
- invalidation on the write paths named above;
- single-flight on a miss;
- TTL jitter;
- no negative caching before the ownership check.

## 14. Capacity envelope (this machine, one process; not a service level)

Recommended operating point: **at most 60% of the measured breakpoint.** That margin keeps p95 well under the 500 ms
budget, leaves the single process headroom for chat retrieval and the background runners, and allows for measurement
variance.

| Class | Breakpoint (first budget breach) | Recommended operating limit | Limiting component |
|---|---|---|---|
| Reads (cheap and database), no think time | about 445 req/s; p95 crosses 500 ms at 150 concurrent clients | **≈ 270 req/s** (about 330 concurrently studying students of the E1 profile, 0.8 req/s each) | CPU of the one Python process |
| Polling | as reads | included in the read budget: 100 open generating pages = 50 req/s (p95 58 ms measured) | as reads |
| Writes | not reached at 100 users: 204 req/s (178 successful writes a second), p95 21 ms, 0 busy errors | ≈ 120 writes a second (60% of the highest measured; the true breakpoint is above it) | SQLite's single writer, then CPU |
| Login | the per-address and per-account limits, by design (5 a minute each) | the limits; Argon2 throughput in section 9 | Argon2 CPU and memory |
| Uploads | 4 received at once; 20 an hour per user | 4 concurrent uploads; 100 queued documents | the single processing worker (12–20 small documents a minute) |
| Chat | 24 at once; beyond that 503 after 2 s | 24 concurrent questions | provider latency, chat slots |
| Generation admission | answered in milliseconds; caps at 50 queued and 3 per user | the caps | the caps |
| Generation execution | one job at a time: about 0.4 s per stub job | with a real provider (several seconds a call), a few jobs a minute; queue wait limited to 30 min | the single generation worker and the provider |

**Breakpoint behaviour.**
- Reads: p95 rises with the queue up to the waiting-room bound. Beyond it, fast 503 with `Retry-After`. No 500, no
  pool timeouts.
- Chat: 503 after 2 s.
- Generation: 429 or 503 before any cost.

Every case recovers within about 5 s of the load dropping.

**Flood.** Rejections cost CPU too in one Python process. At 7,000–9,000 rejections a second, the process is busy
rejecting, and the OK rate falls (E2 at 400 users: 90 OK/s). An in-process limiter protects fairness, not against a
flood. An edge limiter (PFW-02) must take that role in production.

## 15. Remaining limits, gaps and blockers

**Multi-process.** One process is the tested and supported configuration. Section 10 measured the failures with more.

**SQLite.**
- One writer at a time. WAL lets readers proceed, and `busy_timeout` is 30 s.
- No lock error occurred in any run, including 12 threads × 10 concurrent writes in a test (`test_comp_11`) and
  about 200 writes a second under load.
- SQLite is not suitable for multi-process or multi-instance write load.

**Pre-production blockers (not done in this sprint).**
1. **Conversation pagination.** `GET /conversations/{id}` returns every message (section 12). This is a chat
   contract change (API, frontend and tests). It must be done before long conversations are expected in production.
2. **Edge limiter** (PFW-02) for floods; see section 14.
3. **Shared limiter store, PostgreSQL and a Chroma server** (PFW-01, -04, -05) before more than one process.

**Measurement limits.**
- No network latency and no TLS. Load generator and service share the CPU.
- The provider is a stub: real providers add seconds per call and their own limits.
- The parsing load used small, mostly identical PDFs (section 9).
- The soak was 30 minutes, not 4–8 hours.

**Production-like deployment** (PFW-01..05): an edge proxy with TLS and coarse rate limiting, PostgreSQL, a Chroma
server, a shared limiter store (Redis, with atomic scripts, TTLs, timeouts and the outage policy in section 4), and
then several processes. Only then do the scalability numbers of section 10 apply.

## 16. Before Sprint 4 (audio)

Audio will add long-running, memory- and CPU-heavy transcription. Requirements before it starts:
1. **Its own job class and worker,** never the document-processing or generation thread. It needs the same caps
   (per-user active; global queued, with 503), the round-robin `fair_next`, a queue-wait deadline, and the job
   metrics (add `transcription` to `JOB_KINDS`).
2. **An upload class with its own admission slots and a size or duration limit.** Audio files are far larger than
   slides. Stream them to disk as today; never buffer them.
3. **A per-job deadline and a sandbox with RSS limits,** as for parsing, and cancellation that releases the slot.
4. **Measure transcription cost first** (seconds of CPU per audio minute, RSS), and size the queue from it, as this
   sprint did for reads.
5. **Remain one process** until PFW-01, PFW-04 and PFW-05, or move the transcription worker out of the API process.

## 17. Tests and traceability

| Requirement | Tests |
|---|---|
| Token bucket: burst, refill, `Retry-After`, `RateLimit-*`, bounded memory | `test_cap_01`–`03`, `test_cap_08` |
| Token bucket: refill boundary, clock rollback | `test_comp_04` |
| Sliding window: boundary and `Retry-After` | `test_comp_03`, `test_allows_up_to_the_limit_then_reports_the_wait` |
| Keys: IPv4, IPv6 /64, mapped IPv4 | `test_comp_01`, `test_s1_ip_04` |
| Trusted proxies only; forged headers ignored | `test_comp_02`, `test_cap_09`, `test_s1_ip_01` |
| Restart empties windows (documented) | `test_comp_05` |
| Rejections counted by scope | `test_comp_06` |
| CORS preflight and health never limited | `test_cap_10` |
| Login, registration and password limits; lockout | `test_g1_lock_07`–`09`, `test_g1_pwd_06`, `test_s1_lim_01`, `_05` |
| Creation, retry, attempt, chat and generation limits | `test_s1_lim_02`–`04`, `test_g5_abu_01`, `test_g3_prv_09`, `test_g4_bud_06`, `test_s3_gen_06`, `test_contract_limits_exist_for_every_protected_action` |
| Budget | `test_g4_bud_01`–`03`, `test_g3_prv_08`, `test_budget_is_per_user_and_resets_at_the_next_utc_day` |
| Admission: slots, waiting room, handoff, timeout, cancellation | `test_cap_04`, `test_cap_05` |
| Slot released after a failure | `test_comp_16`, `test_comp_28` |
| 503 with `Retry-After` before any work | `test_cap_13` |
| Slots ≤ threads ≤ pool; no deadlock | `test_cap_07`, `test_cap_14` (real uvicorn, 60 clients, 8 threads) |
| Request classes; low-cardinality labels | `test_cap_06`, `test_comp_31` |
| Metrics: loopback only, never forwarded, no ids, off by default, fingerprint | `test_cap_11`, `test_cap_12`, `test_comp_13` |
| Database metrics: queries, transactions, pool, WAL pragmas | `test_comp_07`, `test_comp_08` |
| Pool timeout counted, connection returned | `test_comp_09` |
| Busy errors counted | `test_comp_10` |
| Concurrent writes, no lock errors | `test_comp_11`, `test_g1_rt_06`, `test_s2_ev_02`, `test_s2_topic_08` |
| Pagination complete with constant queries | `test_comp_12` |
| Query counts constant (quiz-list N+1) | `test_cap_18` |
| Loop-lag sampler: one task; stops at shutdown | `test_comp_14`, `test_comp_15` |
| Generation caps: per user 429, global 503; refusal costs no rate slot | `test_cap_15`, `test_cap_16` |
| Deduplication of in-flight work | `test_s1_dedup_01`–`09`, `test_g4_cac_02`, `test_g6_cs_08`, `test_s3_gen_04`, `test_comp_24` |
| Fair order; a noisy user cannot delay another | `test_cap_17`, `test_comp_25` |
| Job lifecycle metrics: admitted, started, completed, failed, queue wait, execution | `test_comp_17`, `test_comp_18` |
| Execution deadline → `generation_timeout`, no further provider call | `test_cap_21`, `test_comp_19` |
| Queue-wait deadline → `queue_expired`; never starts; retry works; after a restart | `test_comp_20`–`22`, `test_comp_26` |
| Crash recovery requeues, does not expire | `test_comp_23`, `test_g2_job_05`, `test_g4_prv_07`, `test_g5_e2e_04` |
| Processing caps: global 503 before bytes; upload limits | `test_cap_19`, `test_g2_upl_17`, `test_s1_upl_03` |
| Unauthenticated upload stores nothing | `test_comp_27` |
| Connection released during the provider call | `test_cap_20` |
| Provider: `Retry-After` honoured and capped; bounded retries with jitter; no retry on 400 | `test_cap_22`–`24`, `test_comp_29`, `test_comp_30` |
| Single-process guard | `test_cap_25` |
| Every 429 carries `Retry-After`; the per-user document cap (`queue_full`, 30 s) at upload, multi-file upload and retry; nothing stored; other users unaffected; through the proxy; no automatic re-send | `test_comp_32`–`35`, `api-proxy.test.ts` S1-PROXY-10, `query-retry.test.ts` RETRY-03, `f0b-workspace-upload.test.tsx` GF0B-16 |
| Frontend retry policy | `query-retry.test.ts` RETRY-01, RETRY-02 |

New in this sprint:
- `backend/tests/test_capacity.py` (25 tests);
- `backend/tests/test_capacity_completion.py` (35 tests);
- `frontend/tests/unit/query-retry.test.ts` (3 tests).

`test_g4_bud_06` was changed to let each quiz finish, because the per-user cap is not what it tests.

## 18. Commands

```bash
# isolated stack: 127.0.0.1 only; disposable database on a real disk; stub provider
SEC_WORK_PARENT=<dir on disk> SEC_API_PORT=8400 SEC_LLM_PORT=8401 SEC_WEB_PORT=3400 \
  SEC_STUB_CONTROL=<control.json> security/stack.sh <checkout>
#   SEC_NO_WEB=1 (API only), SEC_WORKERS=N, SEC_KEEP_WORK=1 / SEC_REUSE_WORK=<dir> (one database for several stacks)
PYTHONPATH=<checkout> python security/seed.py <work dir> <plan.json> 60
PYTHONPATH=<checkout> python security/remint.py <work dir> <plan.json>      # before runs longer than 30 min

# one flow with sampler and metrics deltas (FLOW: student|active|login|upload|writes|admission|poll)
LOAD_PLAN=<plan.json> STACK_WORK=<work dir> API=http://127.0.0.1:8400 LOCUST=<locust> PYTHON=<python> \
  security/loadtest/run_flow.sh <out dir> <label> <flow> base:20:2,spike:45:100,recovery:45:2 1 1

# probes: starvation, generation queue, login limiter across processes, provider failure modes
python security/loadtest/probes.py starvation|queue|limiter|provider ...

# query counts and volume (in process, throwaway database)
PYTHONPATH=. python security/loadtest/query_counts.py 20 all
PYTHONPATH=. python security/loadtest/volume.py
```

Provider modes are set in the control file (`security/stub_provider.py`): `ok`, `slow`, `timeout`, `transient`,
`permanent`, `malformed` and `rate_limited`. `GET /stats` on the stub counts calls, so a test can prove there is no
retry storm.

## Runbook

| Symptom | Look at | Likely cause | Action |
|---|---|---|---|
| Many 429 `too_many_requests` | `rate_limited_total` by scope; logs (`rate_limited`) | a client polling or scripting too fast | if legitimate, raise `INTELLISTUDY_API_RATE_PER_SECOND`; else nothing: the bucket is working |
| Many 503 `server_busy` | `admission_rejected_total`, `admission_in_use_*`, `http_request_ms`, `event_loop_lag_ms` | more concurrent work than slots: slow handlers or a slow provider (chat) | find the slow class first; raise slots only with `api_threads` (the startup check enforces the order) |
| 503 `generation_busy` / `processing_busy` | `jobs_rejected_total{reason=global_cap}`, `*_jobs_queued`, `job_execution_ms` | the single worker is behind (a slow or failing provider or parser) | check the provider; jobs drain in order; users retry after `Retry-After` |
| Jobs fail `queue_expired` | `jobs_finished_total{outcome=timed_out}`, `job_queue_wait_ms` | the worker was stalled or far behind for 30 min (generation) or 60 min (processing) | check the worker and the provider; users can retry |
| Jobs fail `generation_timeout` | `job_execution_ms` near 900 s | a provider slow for a whole job | check provider latency and `Retry-After` |
| Pool timeouts or lock errors | `db_pool_timeouts_total`, `db_busy_errors_total`, `db_pool_wait_ms`, `db_transaction_ms` | long write transactions, or a pool smaller than the threads | the startup check prevents the latter; look for a new long transaction |
| Event-loop lag | `event_loop_lag_ms` p95 above 50 ms | middleware work at very high rejection rates, or a blocking call in async code | look for a flood (edge limiter) or a new blocking call |
| RSS keeps growing | `process_rss_mib` over an hour | `MALLOC_ARENA_MAX` not set, or a leak (the soak showed none) | set `MALLOC_ARENA_MAX=2`; restart; capture `tracemalloc` on a copy |
| Worker stopped | `*_jobs_running` stuck; log `generation loop error` | an exception in the loop | the loop continues after errors; on restart `recover()` requeues running jobs |
| After an incident | `http_request_ms` p95 back to baseline; queues drained | | recovery is within about 5 s after the load drops (section 14) |

Warning thresholds for this environment:
- general p95 above 250 ms for 5 minutes;
- any `admission_rejected_total` growth outside known peaks;
- `generation_jobs_queued` above 25;
- any `queue_expired` or `generation_timeout` outcome;
- RSS 25% above the post-warm-up level;
- any `db_pool_timeouts_total` or `db_busy_errors_total`.

## Appendix A. Historical results (superseded configuration)

These were measured during the sprint with **40 API threads and 6 chat slots** (and an earlier soak without
`MALLOC_ARENA_MAX`). They are kept for history only. The final-configuration results above replace them.

| Run | Result (superseded) |
|---|---|
| E1, 100 users | after 80.4 req/s, p95 8 ms (before 80.6, 7 ms) |
| E6, 50 users | writes p95 9 ms, polls 5 ms, chat 335 ms, 0 errors |
| E4 | 6 chats admitted, 34 × 503 after 2 s; reads at most 0.3 s |
| E5 | 56 admitted, 4 × 503; slowest user's first result 11.3 s |
| Scale (first attempt) | 4 workers 2,883 req/s at 10 users; the 2-worker run was invalid (seed failed: vector store per process) |
| Soak, default glibc | RSS 761 → 1,017 MiB, slowing (9.8 → 6.5 MiB a minute) but not level; the 15-minute `MALLOC_ARENA_MAX=2` check levelled at 790 MiB |
