# Performance and capacity: acceptance summary

**Scope:** an evidence-based acceptance summary of the pre-Sprint-4 performance sprint, from the committed record
([`PERFORMANCE_AND_CAPACITY.md`](PERFORMANCE_AND_CAPACITY.md)), the committed tooling (`security/`), the committed
configuration, and the final run artifacts kept outside the repository (`../perf-artifacts/`).

**Validity:** every value was computed from a saved run file by a script kept with that evidence, outside the
repository (`../perf-artifacts/acceptance_tables.py`), and nothing was estimated. A value that no run collected says "not measured". All runs were on one machine, on localhost, with a
mocked provider, at configuration fingerprint `0dae6c4eecca` (limiter-off runs: `24618269e55a`). They are not
production service levels.

## Verdict

**All eight test families were executed on the final configuration, and every run passes** the rule below. The
limits of that statement:
- the soak was 30 minutes, not 4–8 hours;
- the volume family ran in process, not under concurrent HTTP load;
- queue depth was sampled only at the end of runs and in 5-minute snapshots, apart from the queue probes;
- provider call counts were not collected during load runs, so duplicate provider calls are "not measured", although
  every admitted job completed exactly once in the job counters.

**Pass rule:**
- 0 unexpected answers (5xx other than 503, and network errors);
- 0 pool timeouts and 0 database-lock errors;
- every admitted job completed;
- recovery within 10 s where the run ends in a recovery stage.

**How to read the tables:**
- p50, p95 and p99 are over 2xx answers. A protective 429 or 503 takes about 1 ms and would hide the cost of real
  work.
- "Non-2xx" includes those protective answers and deliberate negative cases (wrong passwords, anonymous uploads).
- Peak CPU and RSS are for the backend process or processes only.
- Cache hit ratio is "n/a" everywhere: no application cache exists.

## The eight families at a glance

| Family | Executed | Runs | Result | Main limitation |
|---|---|---|---|---|
| 1. Load | yes | E1 (proxy, 1→100 users), E6 (active study, 10→50) | PASS | E1/E6 job counters share snapshots with the seed, E4 and E5 |
| 2. Stress | yes | E2 (10→400, limiter on), E4 and raw-starvation (40 slow chats) | PASS | an in-process limiter cannot absorb floods (CPU) |
| 3. Spike | yes | E3, E5, and spikes for reads, login, upload, writes, admission, polling, abusive polling | PASS | uploads were mostly identical PDFs (deduplicated) |
| 4. Soak | yes | 30 min, 60 users, regenerations every 60 s | PASS | 30 min, not 4–8 h; queue depth sampled every 5 min |
| 5. Volume | yes | query_counts at three volumes; volume.py | PASS | in process; no concurrent HTTP load |
| 6. Scalability | yes | 1/2/4 workers; generation 1 vs 2 runners; login-limit bypass | PASS (as measurement) | multi-process is unsupported: limits multiply |
| 7. Capacity | yes | ramps for login, upload, writes, admission, polling | PASS | the write breakpoint was not reached |
| 8. Breakpoint | yes | raw reads 5→400 (limiter off), hot key | PASS | reads only; other classes are bounded by limits by design |

## Results by family

### 1. Load

| Run | Workload | Duration | Users | Req/s all / 2xx (run) | Peak stage: req/s 2xx, p95 | p50 / p95 / p99 ms (2xx) | Non-2xx | Unexpected | 2xx / 4xx / 5xx | 429 | 503 | Peak CPU | Peak RSS | DB-lock errors | Pool timeouts | Queue peak depth | Queue wait p95 | Jobs: admitted / completed / failed; dedup | Duplicate provider calls | Cache hit ratio | Recovery | Result |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| E1 | student read flow through the Next.js proxy, think 0.5–2 s; 1/10/25/50/100 users × 60 s | 390 s | 1→100 | 23 / 23 | u100: 80, 8 ms | 5 / 8 / 25 | 0.0% | 0 | 9035 / 0 / 0 | 0 | 0 | 25% | 691 MiB | 0 | 0 | not measured | ≤ 300 s | 180 / 180 / 0; 0 dedup (counters include the seed before E1) | not measured | n/a (no cache) | 0 s | PASS |
| E6 | active study: polling every 2 s, attempts, answers, submits, chat (stub 300 ms); 10/25/50 users | 258 s | 10→50 | 12 / 12 | u50: 23, 7 ms | 4 / 7 / 331 | 0.0% | 0 | 3165 / 0 / 0 | 0 | 0 | 70% | 1162 MiB | 0 | 0 | not measured | ≤ 30 s | 55 / 55 / 0; 0 dedup (counters span E4, E5 and E6) | not measured | n/a (no cache) | 0 s | PASS |

### 2. Stress

| Run | Workload | Duration | Users | Req/s all / 2xx (run) | Peak stage: req/s 2xx, p95 | p50 / p95 / p99 ms (2xx) | Non-2xx | Unexpected | 2xx / 4xx / 5xx | 429 | 503 | Peak CPU | Peak RSS | DB-lock errors | Pool timeouts | Queue peak depth | Queue wait p95 | Jobs: admitted / completed / failed; dedup | Duplicate provider calls | Cache hit ratio | Recovery | Result |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| E2 | student flow straight to the API, no think, limiter on; 10→400 users, 40 s steps, 60 s recovery | 300 s | 10→400 | 3881 / 210 | s200: 420, 645 ms | 228 / 749 / 2275 | 94.6% | 0 | 63101 / 1079316 / 22885 | 1079316 | 22885 | 123% | 708 MiB | 0 | 0 | not measured | no jobs | 0 / 0 / 0; 0 dedup | not measured | n/a (no cache) | 5 s (503s end +2.4 s) | PASS |
| E4 | 40 chats at once (provider 10 s) + 8 readers looping health and course list | 13.4 s (wave) | 40 chats + 8 readers | not measured | not measured | chat 12900 / 13400 / 13400; health during p95 49, max 679 | not measured | 0 | chats 201: 24, 503: 16; readers 200: 1112, 429: 2063 | 2063 | 16 | not measured | not measured | 0 (backend log, whole E-run stack) | 0 (backend log, whole E-run stack) | n/a | n/a | n/a | not measured | n/a (no cache) | not measured | PASS |
| raw-starvation | as E4, limiter off | 13.3 s (wave) | 40 chats + 8 readers | not measured | not measured | chat 11700 / 13300 / 13300; health during p95 76, max 303 | not measured | 0 | chats 201: 24, 503: 16; readers 200: 2581 | 0 | 16 | not measured | not measured | 0 (raw-stack metrics snapshot) | 0 (raw-stack metrics snapshot) | n/a | n/a | n/a | not measured | n/a (no cache) | not measured | PASS |

### 3. Spike

| Run | Workload | Duration | Users | Req/s all / 2xx (run) | Peak stage: req/s 2xx, p95 | p50 / p95 / p99 ms (2xx) | Non-2xx | Unexpected | 2xx / 4xx / 5xx | 429 | 503 | Peak CPU | Peak RSS | DB-lock errors | Pool timeouts | Queue peak depth | Queue wait p95 | Jobs: admitted / completed / failed; dedup | Duplicate provider calls | Cache hit ratio | Recovery | Result |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| E3 | no think, limiter on: 1→100→1→400→1 users | 195 s | 1→400 | 2892 / 90 | spike100: 387, 417 ms | 234 / 2244 / 2337 | 96.9% | 0 | 17546 / 529221 / 17755 | 529221 | 17755 | 120% | 708 MiB | 0 | 0 | not measured | no jobs | 0 / 0 / 0; 0 dedup | not measured | n/a (no cache) | 5 s (503s end +2.5 s) | PASS |
| E5 | 60 quiz requests at once (20 users × 3), provider 0.5 s | drained in 29.3 s | 20 users × 3 | not measured | not measured | admission 270 ms for all | not measured | 0 | 202: 55, 503: 5 | 0 | 5 | not measured | not measured | 0 (backend log, whole E-run stack) | 0 (backend log, whole E-run stack) | **54** | slowest user's first result 11.3 s | 55 admitted, all done | not measured | n/a (no cache) | n/a | PASS |
| spike-reads | student reads, no think; 20 / 45 / 45 s | 110 s | 2→100→2 | 3047 / 171 | spike: 376, 420 ms | 235 / 419 / 460 | 94.4% | 0 | 18818 / 316212 / 0 | 316212 | 0 | 121% | 698 MiB | 0 | 0 | not measured | no jobs | 0 / 0 / 0; 0 dedup | not measured | n/a (no cache) | 2 s | PASS |
| spike-login | valid, wrong-password and unknown logins; 20 / 45 / 45 s | 110 s | 2→100→2 | 42 / 2 | spike: 5, 1081 ms | 170 / 1081 / 1328 | 94.7% | 0 | 242 / 4331 / 0 | 4169 | 0 | 1842% | 1913 MiB | 0 | 0 | not measured | no jobs | 0 / 0 / 0; 0 dedup | not measured | n/a (no cache) | 0 s | PASS |
| spike-upload | small PDF uploads, some anonymous; 20 / 45 / 45 s | 109 s | 2→100→2 | 22 / 10 | spike: 25, 119 ms | 4 / 117 / 242 | 52.3% | 0 | 1128 / 1239 / 0 | 772 | 0 | 154% | 660 MiB | 0 | 0 | not measured | ≤ 300 s | 60 / 60 / 0; 1068 dedup | not measured | n/a (no cache) | 0 s | PASS |
| spike-writes | course, conversation, attempt writes; 20 / 45 / 45 s | 110 s | 2→100→2 | 93 / 90 | spike: 215, 25 ms | 5 / 25 / 172 | 3.3% | 0 | 9863 / 336 / 0 | 317 | 0 | 106% | 674 MiB | 0 | 0 | not measured | no jobs | 0 / 0 / 0; 0 dedup | not measured | n/a (no cache) | 0 s | PASS |
| spike-admission | summary, quiz, combined, chat admissions (stub 300 ms); 20 / 45 / 45 s | 110 s | 2→100→2 | 46 / 19 | spike: 43, 506 ms | 326 / 483 / 763 | 59.3% | 0 | 2063 / 398 / 2608 | 398 | 2608 | 468% | 1095 MiB | 0 | 0 | not measured | ≤ 30 s | 232 / 232 / 0; 730 dedup | not measured | n/a (no cache) | 0 s | PASS |
| spike-poll | status polling every 2 s; 20 / 45 / 45 s | 109 s | 2→100→2 | 22 / 22 | spike: 51, 85 ms | 19 / 72 / 222 | 0.0% | 0 | 2350 / 0 / 0 | 0 | 0 | 42% | 672 MiB | 0 | 0 | not measured | no jobs | 0 / 0 / 0; 0 dedup | not measured | n/a (no cache) | 1 s | PASS |
| spike-poll-abusive | polling, no think; 20 / 45 / 45 s | 110 s | 2→60→2 | 3360 / 165 | spike: 367, 293 ms | 135 / 286 / 322 | 95.1% | 0 | 18138 / 351337 / 0 | 351337 | 0 | 127% | 670 MiB | 0 | 0 | not measured | no jobs | 0 / 0 / 0; 0 dedup | not measured | n/a (no cache) | 2 s | PASS |

### 4. Soak

| Run | Workload | Duration | Users | Req/s all / 2xx (run) | Peak stage: req/s 2xx, p95 | p50 / p95 / p99 ms (2xx) | Non-2xx | Unexpected | 2xx / 4xx / 5xx | 429 | 503 | Peak CPU | Peak RSS | DB-lock errors | Pool timeouts | Queue peak depth | Queue wait p95 | Jobs: admitted / completed / failed; dedup | Duplicate provider calls | Cache hit ratio | Recovery | Result |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| soak | 40 student + 20 active users, a regeneration every 60 s, provider 300±100 ms, defaults | 1800 s | 60 | 41 / 41 | soak: 41, 6 ms | 4 / 6 / 10 | 0.1% | 0 | 73885 / 60 / 0 | 0 | 0 | 50% | 845 MiB | 0 | 0 | 0 (5-minute snapshots only) | ≤ 0.1 s | 29 / 29 / 0; 0 dedup | not measured | n/a (no cache) | not measured | PASS |

### 5. Volume (in process, HEAD d2d7dec, throwaway database; no concurrent HTTP load)

| Run | Workload | Duration | Users | Req/s all / 2xx (run) | Peak stage: req/s 2xx, p95 | p50 / p95 / p99 ms (2xx) | Non-2xx | Unexpected | 2xx / 4xx / 5xx | 429 | 503 | Peak CPU | Peak RSS | DB-lock errors | Pool timeouts | Queue peak depth | Queue wait p95 | Jobs: admitted / completed / failed; dedup | Duplicate provider calls | Cache hit ratio | Recovery | Result |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| query_counts xlarge | 1,000 documents, 200 quizzes (2,000 questions), 50 × 400 messages, 10,000 mastery events; 20 repeats per endpoint | 5.1 s | 1 (sequential) | not measured | not measured | slowest p95: conversation (400 msgs) 40.3, practice plan 12.8, mastery 10.0, quiz list 3.1; all others ≤ 3.1 | 0% | 0 | all 2xx | 0 | 0 | not measured | not measured | 0 | 0 | n/a | n/a | n/a | not measured | n/a (no cache) | n/a | PASS: statement counts constant at every volume (quiz list 5 at 3 or 200 quizzes) |
| volume.py: 100 courses | one user with 100 courses, 10 users × 10; list paged at 50 | — | 1 | not measured | not measured | 1.5–2.0 ms median per page; 9.8 KiB | 0% | 0 | all 2xx | 0 | 0 | not measured | not measured | 0 | 0 | n/a | n/a | n/a | not measured | n/a (no cache) | n/a | PASS: 100 ids, 100 distinct; 2 statements per page |
| volume.py: long conversation | one conversation of 2,000 messages | — | 1 | not measured | not measured | 30 ms median; 823 KiB | 0% | 0 | all 2xx | 0 | 0 | not measured | not measured | 0 | 0 | n/a | n/a | n/a | not measured | n/a (no cache) | n/a | PASS, with a limitation: no pagination (pre-production blocker) |
| volume.py: lifecycle | DELETE the extra-large course | 1.67 s | 1 | not measured | not measured | 1.67 s (one request) | 0% | 0 | 204 | 0 | 0 | not measured | not measured | 0 | 0 | n/a | n/a | n/a | not measured | n/a (no cache) | n/a | PASS: 0 rows left, 0 orphans in 15 tables; 199 other courses kept |
| volume.py: metric cardinality | the label values in the registry after all of the above | — | — | not measured | not measured | — | — | — | — | — | — | not measured | not measured | — | — | — | — | — | — | n/a | n/a | PASS: 13 distinct label values, 3 route templates |

### 6. Scalability (limiter off; one seeded database)

| Run | Workload | Duration | Users | Req/s all / 2xx (run) | Peak stage: req/s 2xx, p95 | p50 / p95 / p99 ms (2xx) | Non-2xx | Unexpected | 2xx / 4xx / 5xx | 429 | 503 | Peak CPU | Peak RSS | DB-lock errors | Pool timeouts | Queue peak depth | Queue wait p95 | Jobs: admitted / completed / failed; dedup | Duplicate provider calls | Cache hit ratio | Recovery | Result |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| scale-w1 | 1 uvicorn worker(s); student reads, no think, 10/25/50/100/200 users × 30 s | 180 s | 10→200 | 539 / 537 | s10: 559, 30 ms | 58 / 426 / 466 | 0.3% | 0 | 96655 / 337 / 0 | 0 | 0 | 123% | 157 MiB | 0 | 0 | not measured | no jobs | 0 / 0 / 0; 0 dedup | not measured | n/a (no cache) | 0 s | PASS |
| scale-w2 | 2 uvicorn worker(s); student reads, no think, 10/25/50/100/200 users × 30 s | 180 s | 10→200 | 1168 / 1163 | s10: 1330, 21 ms | 28 / 174 / 209 | 0.4% | 0 | 209489 / 872 / 0 | 0 | 0 | 245% | 348 MiB | 0 | 0 | not measured | no jobs | 0 / 0 / 0; 0 dedup | not measured | n/a (no cache) | 2 s | PASS |
| scale-w4 | 4 uvicorn worker(s); student reads, no think, 10/25/50/100/200 users × 30 s | 180 s | 10→200 | 2081 / 2069 | s10: 2578, 10 ms | 16 / 103 / 139 | 0.6% | 0 | 372644 / 2134 / 0 | 0 | 0 | 484% | 638 MiB | 0 | 0 | not measured | no jobs | 0 / 0 / 0; 0 dedup | not measured | n/a (no cache) | 2 s | PASS |

### 7. Capacity (ramps, defaults on)

| Run | Workload | Duration | Users | Req/s all / 2xx (run) | Peak stage: req/s 2xx, p95 | p50 / p95 / p99 ms (2xx) | Non-2xx | Unexpected | 2xx / 4xx / 5xx | 429 | 503 | Peak CPU | Peak RSS | DB-lock errors | Pool timeouts | Queue peak depth | Queue wait p95 | Jobs: admitted / completed / failed; dedup | Duplicate provider calls | Cache hit ratio | Recovery | Result |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| capacity-login | 5/10/25/50/100 users × 30 s, then recovery | 180 s | 5→100 | 32 / 2 | s100: 5, 595 ms | 98 / 397 / 635 | 94.0% | 0 | 342 / 5371 / 0 | 5185 | 0 | 1293% | 861 MiB | 0 | 0 | not measured | no jobs | 0 / 0 / 0; 0 dedup | not measured | n/a (no cache) | n/a: only limiter answers in the recovery stage (window still full, by design); no 5xx | PASS |
| capacity-upload | 5/10/25/50/100 users × 30 s, then recovery | 179 s | 5→100 | 16 / 6 | s100: 10, 60 ms | 4 / 27 / 74 | 63.6% | 0 | 1070 / 1873 / 0 | 1292 | 0 | 154% | 665 MiB | 0 | 0 | not measured | ≤ 30 s | 60 / 60 / 0; 1010 dedup | not measured | n/a (no cache) | n/a: only limiter answers in the recovery stage (window still full, by design); no 5xx | PASS |
| capacity-writes | 5/10/25/50/100 users × 30 s, then recovery | 180 s | 5→100 | 68 / 63 | s100: 178, 22 ms | 4 / 16 / 70 | 7.5% | 0 | 11347 / 921 / 0 | 921 | 0 | 98% | 674 MiB | 0 | 0 | not measured | no jobs | 0 / 0 / 0; 0 dedup | not measured | n/a (no cache) | 0 s | PASS |
| capacity-admission | 5/10/25/50/100 users × 30 s, then recovery | 180 s | 5→100 | 37 / 16 | s100: 42, 461 ms | 22 / 378 / 666 | 57.2% | 0 | 2858 / 1419 / 2399 | 1419 | 2399 | 454% | 1097 MiB | 0 | 0 | not measured | ≤ 60 s | 480 / 480 / 0; 951 dedup | not measured | n/a (no cache) | 0 s | PASS |
| capacity-poll | 5/10/25/50/100 users × 30 s, then recovery | 179 s | 5→100 | 16 / 16 | s100: 50, 58 ms | 14 / 49 / 274 | 0.0% | 0 | 2880 / 0 / 0 | 0 | 0 | 47% | 671 MiB | 0 | 0 | not measured | no jobs | 0 / 0 / 0; 0 dedup | not measured | n/a (no cache) | 1 s | PASS |

### 8. Breakpoint (limiter off)

| Run | Workload | Duration | Users | Req/s all / 2xx (run) | Peak stage: req/s 2xx, p95 | p50 / p95 / p99 ms (2xx) | Non-2xx | Unexpected | 2xx / 4xx / 5xx | 429 | 503 | Peak CPU | Peak RSS | DB-lock errors | Pool timeouts | Queue peak depth | Queue wait p95 | Jobs: admitted / completed / failed; dedup | Duplicate provider calls | Cache hit ratio | Recovery | Result |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| raw-breakpoint | student reads, no think, 5→400 users × 30 s, 60 s recovery | 360 s | 5→400 | 1595 / 499 | s150: 444, 514 ms | 78 / 810 / 1022 | 68.7% | 0 | 179905 / 0 / 394712 | 0 | 394712 | 124% | 707 MiB | 0 | 0 | not measured | no jobs | 0 / 0 / 0; 0 dedup | not measured | n/a (no cache) | 2 s (503s end +2.4 s) | PASS |
| raw-hotkey | every user on one account, 25 / 50 users × 40 s | 100 s | 25→50 | 518 / 518 | recovery: 737, 2 ms | 53 / 135 / 287 | 0.0% | 0 | 51771 / 0 / 0 | 0 | 0 | 124% | 678 MiB | 0 | 0 | not measured | no jobs | 0 / 0 / 0; 0 dedup | not measured | n/a (no cache) | 0 s | PASS |

## Rate limiting

**Algorithms by endpoint class:**

| Class | Algorithm | Limit | Key | Answer |
|---|---|---|---|---|
| Every API request with a valid token | token bucket | 60 burst, 10 a second | user | 429 `too_many_requests`, `Retry-After`, `RateLimit-*` |
| Every API request without one | token bucket | 120 burst, 20 a second | address (IPv6 /64) | same |
| Login | sliding-window log | 5 a minute | address and account (+ lockout after 5 failures, 15 min, in the database) | 429 `rate_limited`, `Retry-After` |
| Registration, password change, refresh | sliding-window log | 3/h (200/h site-wide), 5/h, 30/h | address; user | same |
| Course / conversation creation, uploads, retries, chat, generation, attempts | sliding-window log | 30/h, 60/h, 20 files/h, 10/h, 20/min, 5–10/h, 30–600/h | user | same |
| Concurrency | admission slots | 28 general, 24 chat, 4 upload; 256 waiting ≤ 2 s | global | 503 `server_busy`, `Retry-After: 2` |
| Background work | bounded queues | see the next section | user; global | 429 / 503 |

Health, CORS preflight and `/internal/metrics` are never limited.

**Is any rate-limit state still process-local?** Yes: every sliding window, every token bucket and the admission
slots live in process memory. What is shared, because it lives in the database, is the account lockout and the job
caps (they count queued and running rows).

**Can limits be bypassed with several uvicorn workers?** Yes, the in-memory ones. Measured on fresh stacks, with 30
login attempts from one address against a limit of 5: **5, 10 and 19 passed** with 1, 2 and 4 workers. The account
lockout stays shared. `main.py` therefore refuses a second process on the same data directory (a lock file) unless
`INTELLISTUDY_ALLOW_MULTIPLE_PROCESSES=true` is set.

**Was Redis introduced?** No. The supported deployment is one process, and a second one is refused. In that
deployment an in-process limiter is exact and needs no network hop, and no measurement showed a need for shared
state. A shared store is a prerequisite for any multi-process or multi-instance deployment (PFW-01).

**What happens when limiter state fails?**
- There is no separate store to fail. The state disappears with the process, and a restart starts with empty
  windows: it errs towards allowing (documented; `test_comp_05`).
- The account lockout survives restarts.
- Memory is bounded as follows. Token buckets: 50,000 keys, least recently used evicted. Sliding windows: a **soft**
  bound of 100,000 keys, which evicts only windows that are empty or idle for over an hour. See the risks.
- For a future Redis store, the documented policy is: generation and upload admission fail closed; login keeps a
  strict local emergency limit; reads may fall back to the local bucket.

**429 or 503?** 429 means *this client* exceeded its own allowance:
- `too_many_requests` (token bucket);
- `rate_limited` (sliding window);
- `too_many_jobs` (3 active generations per user);
- `queue_full` (5 active documents per user).

503 means *the server as a whole* is saturated:
- `server_busy` (admission);
- `generation_busy` (50 queued);
- `processing_busy` (100 queued).

**Is `Retry-After` always present where intended?**

| Answer | `Retry-After` |
|---|---|
| Token bucket 429 | the time to the next token; 1 s in the HEAD smoke test, with `RateLimit-Remaining: 0` |
| Sliding-window 429 | yes |
| Admission 503 | 2 s |
| `generation_busy` | 60 s |
| `processing_busy` | 60 s |
| `too_many_jobs` | 30 s |
| `token_budget` | the time to the next UTC day |
| `queue_full` (per-user document cap) | 30 s |

Yes, on every backend 429 and 503. `queue_full` had none until the acceptance review found the gap. It was code that
predates this sprint, against contract section 9a. It now sends 30 s: a slot frees only when one of the user's
own documents finishes, which has no exact time, so 30 s is a conservative hint, the same as `too_many_jobs`.
A static test fails if any `ApiError(429, ...)` in the backend lacks the header (`test_comp_35`). The frontend
never retries a 429 on its own, and never re-sends an upload automatically (`RETRY-03`, GF0B-16).

## Concurrency and backpressure

| Question | Answer |
|---|---|
| Generation concurrency | **Per user: 3** active jobs (queued + running) → 429 `too_many_jobs`. **Global: 50** queued → 503 `generation_busy`. **Execution: 1 job at a time** per process (one runner thread). The cap is soft by the number of concurrent admissions: E5 peaked at 54, and the maximum overshoot is bounded by the 28 general admission slots. |
| Chat concurrency | 24 slots; the 25th concurrent question waits ≤ 2 s, then gets 503 (E4: 24 admitted, 16 × 503). |
| Queue maximum | Generation 50 for all and 3 per user. Processing 100 for all and 5 per user. |
| When a queue is full | A fast 429 or 503 with `Retry-After`, **before any cost**: no provider call; for uploads, no byte stored (`test_cap_19`, `test_comp_27`). |
| Parser deadline | 600 s wall clock per document, in a sandbox with a 2 GiB limit. |
| Generation deadline | 900 s of execution → `generation_timeout`, and no provider call starts after it. |
| Queue-wait deadlines | 1,800 s (generation) and 3,600 s (processing) → `queue_expired`. The job never starts, and polling shows the code. |
| Provider calls | 60 s timeout, at most 3 attempts with jittered backoff, `Retry-After` honoured up to 30 s, and no retry on 400. |
| Waiting and pool | Admission waits at most 2 s; the pool timeout is 10 s. |
| Are timed-out jobs recoverable? | Yes. `generation_timeout` and `queue_expired` are retryable by the student (regenerate, retry the document), and a retry after expiry works (`test_comp_20`, `_26`). A job left running by a crash is requeued at startup, not expired (`test_comp_23`). |
| Anything unbounded left? | Request work, job queues, limiter buckets, threads (64 + 2 runners) and background tasks (one loop-lag sampler) are all bounded. Three soft spots remain: (1) uvicorn connections are not limited (no `--limit-concurrency`), so overflow gets a fast 503, but the connection count is bounded only by the OS; (2) the sliding-window store's soft bound (above); (3) the generation cap's overshoot, bounded by the admission slots. |

## Caching

**No application-data cache was implemented.** The final metrics show it would not help:
- database query p95 ≤ 5 ms (writes ≤ 10 ms) and pool wait p95 ≤ 0.1 ms under every load;
- the hot-key run (every user on one account) reached 459 req/s against 452 for 60 distinct accounts;
- the read breakpoint is set by the CPU of the one Python process (about 120%) spending its time on HTTP,
  validation and serialisation;
- the slowest read at the extra-large volume is the practice plan at about 14 ms.

Every API response stays `Cache-Control: no-store`. There are therefore no cache keys, TTLs, invalidation rules or
stampede protection to list, and the cache hit ratio is "n/a" in every table.

## SQLite

- One writer at a time. WAL lets readers proceed alongside it, and `busy_timeout` is 30 s.
- No lock error occurred at about 200 writes a second (capacity-writes at 100 users: 178 successful writes a second)
  or at 12 threads × 10 concurrent writes (`test_comp_11`).
- It is not suitable for multi-process or multi-instance write load (PostgreSQL, PFW-04).
- Login holds a pool connection, but no write lock, during Argon2.

## Conservative operating envelope (60–70% of the measured breakpoint)

| Class | Measured | 60–70% envelope |
|---|---|---|
| Reads, no think | breakpoint ≈ 445 req/s; p95 crosses 500 ms at 150 clients | **≈ 265–310 req/s**; about 330–390 concurrently studying students (E1 profile: 0.8 req/s each) |
| Writes | breakpoint not reached: 178 successful writes a second at 100 users, p95 22 ms | **≈ 107–125 writes a second** (a lower bound, because the breakpoint is above the measured maximum) |
| Chat | 24 concurrent (hard) | **≈ 15–17 concurrent questions** |
| Generation | 50 queued, 1 executing per process | **≈ 30–35 queued**; with a real provider, a few jobs a minute |
| Uploads and parsing | 4 concurrent uploads; 12–20 small documents parsed a minute | **≈ 3 concurrent uploads; 7–14 small documents a minute** |
| Login | about 80 Argon2 verifications a second (machine limit) | **≈ 48–56 a second**; the per-address and per-account limits bind first by design |
| Polling | inside the read budget: 100 open pages = 50 req/s at p95 58 ms | included in the reads |

These numbers are for this machine, one process, localhost and a stub provider.

## Prerequisites before audio transcription

1. **Its own job kind and worker**, never the processing or generation thread. It needs per-user and global caps
   (429/503 with `Retry-After`), round-robin order, a queue-wait deadline, crash requeue, and `transcription` in
   the metric vocabulary (`JOB_KINDS`).
2. **Its own upload class**, with admission slots and a size and duration limit. Files stream to disk and are never
   buffered.
3. **A per-job execution deadline and a sandbox with CPU-time and RSS limits**, as for parsing. Cancellation must
   release the slot.
4. **Measure transcription cost first** (CPU seconds and peak RSS per audio minute), then size the caps and the
   queue from it, as this sprint did for reads.
5. **Stay one process**, or move the transcription worker out of the API process, until PFW-01 (a shared limiter),
   PFW-04 (PostgreSQL) and PFW-05 (a Chroma server) exist.
6. **Before production: an edge proxy (PFW-02)** for TLS, coarse flood limiting and a connection limit. Large
   uploads make the unbounded-connection soft spot matter more.

## Remaining risks

- **In-memory limits are per process.** They are safe only because a second process is refused.
- **Flood protection:** at 7,000–9,000 rejections a second, the one process spends its CPU rejecting (E2 at 400
  users: 90 OK/s). An edge limiter must absorb floods.
- **No connection limit in uvicorn**, and the sliding-window store's soft memory bound under a distributed flood.
- **Conversation pagination:** a 2,000-message conversation returns everything at once (a pre-production blocker; a
  chat contract change).
- **Coverage limits:**
  - the soak was 30 minutes, not 4–8 hours;
  - parsing used small, mostly identical PDFs;
  - the provider is a stub, so real providers add seconds per call and their own limits;
  - queue depth and duplicate provider calls were not sampled during load runs.
