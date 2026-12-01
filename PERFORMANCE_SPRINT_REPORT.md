# Pre-Sprint-4 performance sprint: final report

**Date:** 2026-12-01 (supersedes the 2026-11-30 audit).

**Scope:** the 38 items the completion prompt asks for, against its completion standard.

**Detailed record:** [`docs/PERFORMANCE_AND_CAPACITY.md`](docs/PERFORMANCE_AND_CAPACITY.md). Section numbers (§) below
refer to it.

**Validity:** every number comes from one machine, on localhost, with a mocked AI provider. The numbers describe the
tested envelope of this environment. They are not production service levels. Raw evidence is in `../perf-artifacts/`,
outside the repository.

## Verdict

**The engineering work is complete.** Every material item of the completion standard is closed, with valid
final-configuration measurements and tests. Exactly one item is still open, and it needs the owner's permission:

- **Git publication.** The divergence is understood, and the owner chose to keep the cleaned history. No local or
  remote work is lost (item 3). The branch still differs from GitHub (56 ahead, 54 behind). Publishing it needs one
  force-push of `post-eval-quality` and the `v1.0-backend-mvp` tag. That push was not done, because it needs explicit
  approval.

Until that push is approved and done, the strict answer to the completion standard's first line is "not complete:
publication pending".

| Completion-standard item | Status |
|---|---|
| Git history safely reconciled, no lost work | Decided and verified; **force-push pending approval** |
| Final configuration fixed and fingerprinted | Done (`0dae6c4eecca`) |
| Database, job and event-loop metrics exist and are tested | Done |
| Queue waiting has a deadline and terminal behaviour | Done (`queue_expired`) |
| Material missing correctness tests added | Done (31 new) |
| E1–E6 rerun on the final configuration | Done |
| Login, upload, write, job and polling spikes | Done |
| Capacity and breakpoint per material class | Done |
| 2-worker result valid, or classified unsupported | Valid and measured; multi-process classified unsupported |
| Generation concurrency evaluated | Done |
| Final soak without overlap | Done (30 min, alone) |
| Caching decision supported by final metrics | Done |
| All suites pass | Done (item 29) |
| Documentation labels remaining gaps | Done (§15; item 32) |

## The 38 items

**1. Git-divergence root cause.** The local history rewrite that removed the AI co-author trailer from commit
messages. Rewriting changes every commit id, so 54 commits on GitHub now have local twins with identical trees and
different ids. On top of those are the 2 local-only content commits: `a6e111d` (quiz) and `ecaed39` (back link). No
one else pushed. Every origin-only commit has a patch-equivalent local commit (`git cherry`: 54 equivalent, 0
missing).

**2. Backup artifacts and verification.**
- `../reconcile-backup-20261130/`:
  - `all-refs.bundle`: `git bundle verify` passes;
  - the tracked-changes patch, the untracked-files tar and the working-tree tar;
  - `SHA256SUMS`: all OK, rechecked on 2026-12-01 after the reboot.
- Branch `backup/pre-reconcile-20261130` at `ecaed39`.
- `../git-history-backup-20261130/`, from the rewrite.

**3. Reconciliation method and final ahead/behind state.** The owner chose **keep the cleaned history**, so nothing
was rebased, merged or reset. The state is 56 ahead and 54 behind `origin/post-eval-quality`. No work is lost on
either side (item 1). Publishing needs one force-push of the branch and the `v1.0-backend-mvp` tag. It was **not
done**, because it needs explicit approval.

**4. Final configuration and fingerprint.**
- 64 API threads; admission slots 28 general, 24 chat, 4 upload; waiting room 256 for at most 2 s.
- Pool 68, with no overflow and a 10 s timeout.
- Token buckets: 60 + 10 a second per user, and 120 + 20 a second per address.
- Generation caps: 3 per user, 50 for all. Processing cap: 100 for all.
- Deadlines: 900 s execution; queue waits of 1,800 s (generation) and 3,600 s (processing).
- Provider `Retry-After` cap 30 s; `MALLOC_ARENA_MAX=2`.
- Fingerprint **`0dae6c4eecca`**, reported by `/internal/metrics` and checked before and after every run. The
  limiter-off raw and scale runs are `24618269e55a`, which differs only in `api_rate_limit_enabled`.

**5. Database metrics implemented.** `backend/app/core/observability.py`, all tested in `test_comp_07`–`12`:
- statements by verb (count and latency);
- transaction duration by outcome;
- active transactions;
- pool wait (`TimedQueuePool`), pool timeouts, pool size and checked-out connections;
- busy/locked errors and errors by type.

Measured under every final load: query p95 ≤ 5 ms (writes ≤ 10 ms), pool wait p95 ≤ 0.1 ms, 0 pool timeouts, 0 busy
errors.

**6. Job lifecycle metrics implemented.**
- Counters: admitted, deduplicated, rejected (by reason `global_cap` / `user_cap`), started, retried, and finished
  (by outcome: completed, failed, timed_out, cancelled).
- Histograms: queue wait and execution time.
- All labelled by kind from a fixed vocabulary (`test_comp_17`, `_18`, `_24`, `_31`).
- In every final run, each admitted job completed.

**7. Event-loop lag.**
- One asyncio task samples every 0.5 s and records a histogram, the last value and the maximum. It starts in the
  lifespan and stops at shutdown (`test_comp_14`, `_15`).
- Results: p95 ≤ 2 ms under realistic load; 35 ms at most over the 30-minute soak; at most 195 ms at 400 clients
  with no think time.

**8. Queue-wait deadline behaviour.**
- A generation job queued for more than 1,800 s, or a processing job for more than 3,600 s, is claimed atomically
  and failed as `queue_expired`. It never starts, it records outcome `timed_out`, and polling shows the code.
- The student can retry, and the frontend has messages for it.
- The deadline also applies after a restart. Running jobs left by a crash are requeued, not expired.
- Tests: `test_comp_20`–`23`, `test_comp_26`.
- The execution deadline now fails as `generation_timeout` (`test_comp_19`).

**9. Correctness-test traceability summary.** §17 maps each requirement to its tests:
- the 25 `test_cap_*` tests;
- the 31 new `test_comp_*` tests;
- existing Sprint 1, G1–G6 and S2–S3 tests (limits, lockout, deduplication, concurrency, recovery);
- the frontend RETRY-01 and RETRY-02.

The 31 new tests cover:
- IPv6 and mapped addresses, and trusted proxies;
- sliding-window boundaries, token-bucket clock rollback, and restart;
- database metrics, pool timeout, busy errors, concurrent writes, and pagination;
- the fingerprint, the sampler and its shutdown, and slot release after a 500;
- the job lifecycle, deadlines, queue expiry, crash recovery, deduplication and noisy-user fairness;
- unauthenticated and full uploads;
- provider timeouts and no retry on 400;
- label vocabulary.

**10. Valid final E1–E6 before/after** (§8; before = `e584391`):

| Run | Before | After |
|---|---|---|
| E1 (realistic) | 80.0 req/s, p95 8 ms | 80.1 req/s, p95 8 ms |
| E2 (stress) | collapses at 100 users (24 req/s, 30 s, 500s) | holds 377–420 OK/s at 100–200 users |
| E3 (spikes) | 74% 500 after the spike | normal within 5 s |
| E4 (slow chats) | health stalled 21 s | at most 0.68 s |
| E5 (generation queue) | slowest first result 25.2 s | 11.3 s |
| E6 (active study) | unchanged | unchanged |
| Pool timeouts / unhandled errors | 963 / 927 | 0 / 0 |

**11. Read spike results.**
- With the limiter on and no think time, 100 users got 16,898 OK (375 a second) at p95 288 ms. The rest got fast 429s.
- With the limiter off: 492 req/s at 100 users. At 300–400 users, the overflow got a fast 503.
- 0 unexpected errors.

**12. Login spike.**
- 233 successful logins in the 45 s spike, p95 150 ms.
- The per-address and per-account limits refused 4,170 attempts with 429 before any Argon2 work.
- Deliberate wrong passwords and unknown accounts got 401. 0 unexpected errors.

**13. Upload spike.**
- 1,111 × 202 at p95 39 ms.
- 741 × 429 from the per-user upload limit; 448 deliberate anonymous 401s, with no bytes stored.
- The 60 distinct documents were all parsed, in under 5 s each.
- Limitation: identical PDFs deduplicate, so parsing load was 60 documents.

**14. Write and quiz-submission spike.**
- 221 req/s at p95 25 ms.
- 314 × 429 from the course-creation limit; 19 × 409 on attempts shared by two simulated users.
- 0 busy errors. Commit p95 ≤ 25 ms.

**15. Job-admission spike.**
- 1,954 accepted; 2,608 × 503 `generation_busy` (global cap); 14 × 429 (per-user cap); 730 deduplicated.
- All 232 admitted jobs completed.

**16. Polling spike.**
- Realistic polling (every 2 s) at 100 pages: p95 85 ms, 0 errors.
- Abusive polling (no think): 367 OK a second at p95 145 ms, with 351,337 fast 429s.

**17. Capacity per class** (§9, §14):

| Class | Capacity |
|---|---|
| Reads | about 445 req/s (CPU-bound) |
| Writes | over 200 req/s at 100 users |
| Login | about 80 Argon2 verifications a second; the limits bind first |
| Uploads | 4 concurrent; parsing 12–20 small documents a minute |
| Chat | 24 concurrent |
| Generation | one job at a time per process; admission bounded by the caps |
| Polling | 50 req/s at 100 pages, using 14% CPU |

**18. Breakpoint per class.**

| Class | Breakpoint |
|---|---|
| Reads | p95 crosses 500 ms at 150 clients; the waiting room fills near 300 |
| Writes | not reached at 100 users (p95 21 ms) |
| Chat | the 25th concurrent question gets 503 |
| Generation | the 51st queued job gets 503; the 4th per user gets 429 |
| Login | the limits (by design) |

**19. Recommended operating envelope** (60% of the breakpoint; §14):

| Class | Operating limit |
|---|---|
| Reads | ≈ 270 req/s (about 330 studying students) |
| Writes | ≈ 120 a second |
| Chat | 24 concurrent |
| Uploads | 4 concurrent, 100 queued |
| Generation | the caps |

**20. 1/2/4 workers.** Valid runs (§10), on one seeded database:

| Workers | Req/s at 10 users | p95 at 200 users | CPU |
|---|---|---|---|
| 1 | 559 | 470 ms | 122% |
| 2 | 1,330 | 209 ms | 240% |
| 4 | 2,578 | 141 ms | 479% |

The per-address login limit let through 5, 10 and 19 of 30 attempts. **Classification: multi-process is
unsupported** (limits multiply, runners duplicate, the vector store is per process). One process is enforced by
default.

**21. Generation concurrency.** 10 jobs drained in 6.1 s with one process (one runner) and in 3.1 s with two. Every
job ran exactly once (atomic claims). It is only usable once multi-process is supported.

**22. Final soak.** 30 minutes, alone on the machine, 73,945 requests:
- p95 6–7 ms in every 5-minute window; 0 unexpected errors;
- RSS level at about 800 MiB; file descriptors 153; WAL 4.0 MiB; loop lag at most 35 ms;
- 149 generations and 60 parses done; nothing left queued.

The only non-2xx answers were 60 × 401 at minute 28: one per simulated user, when the seed tokens expired. Each user
reloaded its token and continued, so these are a harness artifact. A 4–8 hour soak was not run (scripted).

**23. Volume follow-up** (§12):
- 100 courses page completely, with 2 statements a page.
- A 2,000-message conversation takes 27 ms and returns 823 KiB, with no pagination. This is a pre-production
  blocker, documented, and not done because it changes the chat contract.
- Deleting the extra-large course took 1.67 s and left 0 rows and 0 orphans in 15 tables.
- 13 metric label values in total.

**24. Caching decision and evidence.** No application cache (§13):
- query p95 ≤ 5 ms and pool wait ≤ 0.1 ms under every load;
- the hot key equals distinct accounts (459 against 452 req/s);
- the limit is the CPU of the Python process.

**25. Recovery.**
- After 400 clients, the 503s stop by +2.5 s, the queued requests drain within about 4 s, and p95 is 2 ms from the
  5th second.
- Before: every request failed for over 60 s, up to 80 s each.

**26. Residual SQLite limitations.**
- One writer at a time. No lock errors at about 200 writes a second, or at 12 × 10 concurrent writes in tests.
- Not suitable for multi-process or multi-instance write load.
- Login holds a pool connection, but no write lock, during Argon2.

**27. Requirements for real horizontal scaling.**
- A shared limiter store (PFW-01; Redis with atomic scripts and the outage policy in §4).
- PostgreSQL (PFW-04).
- A Chroma server (PFW-05).
- An edge proxy with TLS and coarse flood limiting (PFW-02).
- Job runners that are either single or coordinated. Then remove the single-process guard.

**28. Exact new tests.**
- `backend/tests/test_capacity.py`: `test_cap_01`–`25`.
- `backend/tests/test_capacity_completion.py`: `test_comp_01`–`31` (names in §17).
- `frontend/tests/unit/query-retry.test.ts`: RETRY-01, RETRY-02.
- Changed: `test_g4_bud_06`.

**29. Exact counts** (final tree, 2026-12-01): backend **581** passed; AI **800** (12 skipped, 1 expected failure); Vitest **301**; Playwright **56**; ruff and mypy clean; tsc and ESLint clean; OpenAPI identical. Two mypy typing errors in sprint code were fixed first (a reused loop name in `documents.py`; `Session.get_one` in the new tests), and the Python suites were rerun after that fix. Backend rose from 550 to 581 with the 31 new tests.

**30. Files changed and created.** 46 files outside `data/uploads/`.

30 modified:
- **backend:** `README.md`, `api/v1/generation.py`, `core/config.py`, `core/ratelimit.py`, `db/session.py`,
  `main.py`, `providers/factory.py`, `providers/openai_compatible.py`, `services/documents.py`,
  `services/generation.py`, `services/jobs.py`, `services/usage.py`, `tests/helpers.py`, `tests/test_g4_budget.py`;
- **frontend:** chat `ChatPage.tsx` and `strings.ts`; documents `messages.ts` and `strings.ts`; quiz and summary
  `strings.ts`; upload `queue.ts`; `lib/query/query-client.ts`;
- **security:** `locustfile.py`, `report.py`, `sample.py`, `seed.py`, `stack.sh`, `stub_provider.py`;
- **docs:** `README.md`, `docs/PRODUCTION_FUTURE_WORK.md`.

16 new:
- **backend:** `core/capacity.py`, `core/metrics.py`, `core/observability.py`, `services/queueing.py`,
  `tests/test_capacity.py`, `tests/test_capacity_completion.py`;
- **frontend:** `tests/unit/query-retry.test.ts`;
- **security:** `remint.py`, and in `loadtest/`: `metrics_delta.py`, `probes.py`, `query_counts.py`, `run_flow.sh`,
  `soak.sh`, `volume.py`;
- **docs:** `docs/PERFORMANCE_AND_CAPACITY.md`, this report.

**31. Documentation corrections.**
- `docs/PERFORMANCE_AND_CAPACITY.md` was rewritten. Every table is now from the final configuration, and the
  40-thread / 6-chat-slot results moved to Appendix A, marked historical.
- Added: the observability, queue-deadline, per-class, scalability, volume and traceability sections.
- "Errors" are now split into expected protective answers and unexpected answers.
- Recovery corrected from "3 s" to "within about 5 s". The deadline code is now `generation_timeout`.
- README roadmap rows were updated to match.

**32. Remaining gaps.** None blocks this sprint's completion standard, except the Git publication (Verdict). Labelled
in §15:
- conversation pagination (a pre-production blocker; a contract change);
- an edge flood limiter;
- the multi-process prerequisites;
- no 4–8 hour soak;
- parsing measured with small, mostly identical PDFs;
- the `include_archived` course filter not measured separately;
- `RateLimit-*` headers only on the token bucket, not on the hourly security limits;
- a disconnected client is not cancelled (bounded by the 2 s wait, documented).

**33. Personalized practice and T-7.** Personalized practice stays disabled (flag off), and T-7 stays Proposed. Not
touched. `mastery_v1` is unchanged.

**34. `data/uploads/`.** Untouched by this sprint. Its last modification is 2026-11-25, before the sprint. Git does
show 2 deleted tracked PDFs and 2 untracked files there; these are the owner's earlier changes, and they are excluded
from every commit below.

**35. `git diff --check`.** Clean.

**36. Is the exact final tree safe to commit?** Yes:
- all suites pass (item 29);
- ruff and mypy are clean; OpenAPI is identical to the committed schema;
- secret, personal-data, invisible-character, artifact and AI-attribution scans of all 46 files are clean (gitleaks is
  not installed; a pattern scan was used);
- no evidence files are in the tree.

Stage explicit paths only, never `data/uploads/`.

**37. Is the sprint genuinely complete?** The engineering and measurement work: yes. Strictly against the
completion standard: **not complete until the approved force-push publishes the reconciled history** (item 3).
Nothing else remains.

**38. Commit split and messages.** The owner approved committing on 2026-12-01. The six commits below were made in
this order, and each was verified before it was created. Nothing was pushed. Two small tooling fixes went into
commit 5:
- `soak.sh` now refuses a missing `CHECKOUT` and an in-repository `PERF_OUT` before creating or starting
  anything;
- type annotations were added in the probes.

The order:
1. `feat(backend): database, job-lifecycle and event-loop metrics with a configuration fingerprint`:
   `core/metrics.py`, `core/observability.py`.
2. `feat(backend): admission control, pool sizing, per-user token bucket and process guard`:
   `core/capacity.py`, `core/config.py`, `core/ratelimit.py`, `db/session.py`, `main.py`, `tests/helpers.py`.
3. `feat(generation): bounded fair queues, execution and queue-wait deadlines, provider Retry-After, quiz-list N+1`:
   `services/*`, `api/v1/generation.py`, `providers/*`, `tests/test_g4_budget.py`, `tests/test_capacity.py`,
   `tests/test_capacity_completion.py`.
4. `feat(frontend): overload-aware retries and busy, limit and expiry messages`: the frontend files and
   `query-retry.test.ts`.
5. `chore(security): load, spike, soak, volume and probe tooling`: `security/`.
6. `docs: performance and capacity record and final report`: `docs/PERFORMANCE_AND_CAPACITY.md`,
   `docs/PRODUCTION_FUTURE_WORK.md`, `README.md`, `backend/README.md`, `PERFORMANCE_SPRINT_REPORT.md`.

Commits 1–3 stayed separate because each builds and passes on its own. Before each commit, the staged index was
exported and tested:
- commits 1 and 2: the full backend suite (525);
- commit 3: the full backend suite (581) and the AI suite.
