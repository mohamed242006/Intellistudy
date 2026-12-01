# Production Future Work

**Status:** canonical plan for the production hardening deferred at the close of Sprint 1, 2026-11-29. Nothing in
it is implemented. Every item is **Deferred: pre-production/production work**.

**Relation to other documents:**
- [`RELEASE_READINESS_PLAN.md`](RELEASE_READINESS_PLAN.md) stays the approved release-gate plan (groups A-D,
  milestones R1, P1 and M6). This document details the items that Sprint 1 left open. Those items belong to R1 and P1.
- The plan's other R1 items are not repeated here: secret management, cloud CORS origins, alerting, backups, and the
  SEC-10 rehearsal.
- The evidence behind each item is in [`SPRINT1_SECURITY_REPORT.md`](SPRINT1_SECURITY_REPORT.md) and
  [`THREAT_MODEL.md`](THREAT_MODEL.md).

## What Sprint 1 does and does not prove

- **Complete:** Sprint 1 (security and resilience) is complete for the local and demo scope. Its six commits were
  pushed to `post-eval-quality` and CI is green. The items below **do not block** that completion.
- **What green CI proves:** the tested repository state (unit, integration, end-to-end and audit checks on CI runners).
  It is **not** evidence of production readiness. No deployment environment, TLS edge, shared store or PostgreSQL
  database has been built or tested.
- **Not implemented:** TLS, HSTS, PostgreSQL, Redis or any shared store, distributed workers, and a production
  deployment.

## Dependency order

1. Decide the deployment topology and the hosting edge (single instance or several; which proxy or platform).
2. Choose PostgreSQL, and Redis or another shared coordination store (PFW-04, PFW-01).
3. Implement the trusted proxy and TLS controls (PFW-02, PFW-03).
4. Rehearse the database migration (PFW-08).
5. Validate distributed rate limiting (PFW-01).
6. Validate several workers (PFW-05).
7. Resolve the lockout and campus-NAT policies (PFW-06, PFW-07).
8. Run the production-readiness verification (release gates below).

## Items

### PFW-01: Shared distributed rate-limit store

| | |
|---|---|
| Status / owner / milestone | Deferred: pre-production/production work / TBD / **R1**, before horizontal backend scaling |
| Current state | Limits are counted per process (`InMemoryRateLimiter`); several backend instances would each count separately and multiply the effective limits. State is lost on restart. |
| Why deferred | The demo runs one uvicorn process, for which the in-process limiter is correct (contract 9a). A shared store only makes sense with the topology decision. |
| Dependencies | topology decision; choice of store (step 2) |
| Production target | Redis or an equivalent store with atomic increments and TTL, behind the existing `RateLimiter` interface. Keep the per-user, per-account and per-IP semantics, `Retry-After`, and the "duplicates are not charged" behavior (S1-05). Define and document fail-open or fail-closed behavior per endpoint class (for example, closed for login and registration, and an explicit choice for reads). |
| Acceptance criteria | Limits are consistent across at least two backend instances. Concurrency tests prove atomic increments and expiry. Behavior during a store outage is tested and documented. |
| Verification and evidence | multi-instance tests in CI or staging; a test of an outage injected into the store; an updated contract 9a |
| Rollback and failure modes | keep the in-process limiter as a configured fallback for single-instance runs; a store outage follows the documented open/closed policy and raises an alert |
| Evidence | Sprint 1 report §6 (rate-limit policy, multi-worker limitation), §12 item 2. Measured 2026-11-30 ([`PERFORMANCE_AND_CAPACITY.md`](PERFORMANCE_AND_CAPACITY.md) §9): with 2 and 4 uvicorn workers, 7–8 of 12 wrong logins reached the password check against a limit of 5. The new per-user token bucket and admission slots are per process too. A second process is now refused unless explicitly allowed. |

### PFW-02: Trusted edge proxy and the client-IP contract

| | |
|---|---|
| Status / owner / milestone | Deferred: pre-production/production work / TBD / **R1**, required during deployment and before public exposure |
| Current state | The backend believes `X-Forwarded-For` only from `INTELLISTUDY_TRUSTED_PROXIES` (last entry; IPv6 by /64), and the Next.js proxy forwards the address it recorded. While Next.js is reachable directly, a client can send its own `X-Forwarded-For` and escape the per-IP limits (S1-01b). The per-account limits, the lockout and the global registration ceiling still hold. |
| Why deferred | Only a deployment edge can overwrite the header; there is none locally. |
| Dependencies | topology and edge decision (step 1) |
| Production target | A trusted edge (for example Nginx, Caddy, Traefik, Cloudflare, or the platform's proxy; **not chosen yet**) that removes every inbound forwarding header from untrusted clients and writes the canonical client address. Neither the backend nor the Next.js server is reachable publicly except through it. |
| Acceptance criteria | Spoofing tests cannot change the client address the application sees. The backend cannot be reached from outside directly. The trusted proxy addresses or CIDRs, and the hop count, are configured explicitly. |
| Verification and evidence | external spoofing probes against the deployed edge; network-policy or firewall checks; the configured `INTELLISTUDY_TRUSTED_PROXIES` recorded |
| Rollback and failure modes | a misconfigured trust list makes every user share one address (the S1-01 symptom: sign-in 429s); keep the S1-01 probe as a deployment smoke test |
| Evidence | Sprint 1 report §3 (S1-01, S1-01b); threat model §4 (TB2), AC-1b |

### PFW-03: TLS, HTTPS redirect, HSTS and secure-cookie verification

| | |
|---|---|
| Status / owner / milestone | Deferred: pre-production/production work / TBD / **R1**, mandatory before public production traffic |
| Current state | Everything runs over HTTP on localhost. The refresh cookie is already `Secure; HttpOnly; SameSite=Strict; Path=/api/v1/auth`, and HSTS is deliberately not sent (Sprint 1 report §8). |
| Why deferred | TLS termination belongs to the chosen edge or platform. |
| Dependencies | PFW-02 (the edge) |
| Production target | Certificate management at the edge; HTTP redirected to HTTPS; HSTS only after HTTPS is proven on every intended hostname, starting with a short `max-age`, with `includeSubDomains` and preload considered separately; cookie attributes (Secure, HttpOnly, SameSite, Domain, Path) verified on the real hostnames. |
| Acceptance criteria | External HTTPS checks pass. HTTP redirects to HTTPS. Secure cookies are never sent over HTTP. HSTS rollout and rollback are documented. |
| Verification and evidence | an external TLS scan; a redirect test; a cookie inspection in a real browser against the deployed hostnames |
| Rollback and failure modes | HSTS cannot be withdrawn quickly from browsers that cached it, hence the short `max-age` first; certificate expiry needs monitoring |
| Evidence | Sprint 1 report §8 (headers), §12 item 1; contract HTTP-01 |

### PFW-04: PostgreSQL migration

| | |
|---|---|
| Status / owner / milestone | Deferred: pre-production/production work / TBD / **R1**, before a multi-instance production deployment |
| Current state | SQLite (WAL, one writer at a time) is right for development and the demo but not for several instances. The Sprint 1 partial unique indexes are declared for PostgreSQL too (`postgresql_where`), but that has not been tested on PostgreSQL. |
| Why deferred | It is part of the topology decision; a single-instance demo does not need it. |
| Dependencies | topology decision; PFW-08 (rehearsal) |
| Production target | PostgreSQL with explicit connection pooling, defined transaction behavior, backups, restore tests and a migration procedure. |
| Acceptance criteria | The full test suite passes against PostgreSQL. The migration path is rehearsed on a database copy. A backup and restore drill succeeds. Concurrency and locking tests pass (including the S1-05 deduplication). The rollback procedure is documented. |
| Verification and evidence | a CI job against PostgreSQL; drill records (duration, row counts, integrity) |
| Rollback and failure modes | keep the SQLite path for local runs; define a cut-over and fall-back window for data written after cut-over |
| Evidence | Sprint 1 report §11 (SQLite concurrency), §12 item 3; `RELEASE_READINESS_PLAN.md` §4 (topology decision) |

### PFW-05: Several processing and generation workers

| | |
|---|---|
| Status / owner / milestone | Deferred: pre-production/production work / TBD / **R1**, after the PostgreSQL and shared-coordination decisions |
| Current state | One processing worker and one generation worker per backend: a throughput limit and a single point of failure. Jobs are claimed atomically, running jobs are re-queued on start, and summary and quiz deduplication is atomic (S1-05). |
| Why deferred | Safe multi-worker coordination depends on PFW-04 and PFW-01. |
| Dependencies | PFW-04, PFW-01 |
| Production target | Several workers with idempotent jobs, coordination through the database or a shared store, bounded retries with exponential backoff, leases or visibility timeouts with recovery of stuck jobs, and a workflow for failed (dead-letter) jobs. Keep the Sprint 1 deduplication guarantees. |
| Acceptance criteria | Two or more workers process concurrent work without duplicate provider calls. Terminating and restarting a worker recovers safely. Retry storms are bounded. Queue depth, job age, failure rate and worker health are observable. |
| Verification and evidence | multi-worker tests (the provider-call count from the usage ledger, as in `security/loadtest/admission.py`); kill and restart tests; dashboards or metrics |
| Rollback and failure modes | the worker count can return to one; leases must expire so that a killed worker's job runs again exactly once |
| Evidence | Sprint 1 report §3 (S1-05), §12 item 6. 2026-11-30 ([`PERFORMANCE_AND_CAPACITY.md`](PERFORMANCE_AND_CAPACITY.md)): the single worker is now behind bounded queues (per-user and global caps, round-robin across users, a per-job deadline). With 2 uvicorn processes the embedded vector store answered 404 for a document indexed by the other process, so a Chroma server is also a prerequisite. |

### PFW-06: Account-lockout and session-invalidation policy

| | |
|---|---|
| Status / owner / milestone | Deferred: pre-production/production work / TBD / **P1**: decide before implementation; implement and test before public launch |
| Current state | 5 wrong passwords lock an account for 15 minutes (JWT-13), and a locked account's access tokens are rejected (JWT-05). Anyone who knows an email can therefore keep the student signed out (S1-10). |
| Why deferred | It changes two contract rules: a product and security decision, not a bug fix. |
| Dependencies | a team decision (recorded as a proposed team decision `T-n`, the repository's decision convention) |
| Required decision | Does a lock block only new password sign-ins, or also revoke existing sessions? Lock duration; the unlock and recovery flow; audit events; user notification; abuse protections (for example, a lock keyed by account and client address). |
| Acceptance criteria | The product and security contract change is approved. Tests cover an attacker-triggered lockout, existing sessions, recovery and audit events. |
| Verification and evidence | contract update; G1 lockout tests extended |
| Rollback and failure modes | a looser lock gives a guessing attacker more room; keep the per-account rate limit regardless |
| Evidence | Sprint 1 report §3 (S1-10); threat model AC-7 |

### PFW-07: Campus NAT and registration-abuse policy

| | |
|---|---|
| Status / owner / milestone | Deferred: pre-production/production work / TBD / **P1**: decide and validate before a campus or public rollout |
| Current state | Registration is limited to 3 an hour per IP and 200 an hour site-wide. A class signing up behind one campus NAT address would be refused after the third account (S1-15). |
| Why deferred | The right thresholds depend on the rollout plan and on the edge (PFW-02). |
| Dependencies | PFW-02; the rollout plan |
| Required decision | Layered controls: per-IP limits sized for shared networks, the global emergency ceiling, email verification, progressive challenges (a CAPTCHA only where justified) and edge or WAF signals. A CAPTCHA alone does not solve automated abuse. |
| Acceptance criteria | Load tests with a shared NAT cover realistic legitimate bursts. The abuse controls constrain automated registration without locking out a realistic campus cohort. Thresholds and the operational override procedure are documented. |
| Verification and evidence | a registration burst test from one address; an abuse simulation; a written runbook for overrides |
| Rollback and failure modes | an emergency override can raise the per-IP limit for a known event; the global ceiling stays |
| Evidence | Sprint 1 report §3 (S1-15), §6 (registration limits) |

### PFW-08: Production-like migration rehearsal

| | |
|---|---|
| Status / owner / milestone | Deferred: pre-production/production work / TBD / **R1**, before the first production database migration, and again for high-risk migrations |
| Current state | Fresh migrations and migrations of older-schema fixtures with data pass (Sprint 1 report §14). No dry run on a copy of a real database was done in Sprint 1: the assessment did not read the development database. |
| Why deferred | It needs a real data copy handled under access control, outside an automated assessment. |
| Dependencies | PFW-04 for the production engine; access-controlled storage for the copy |
| Production target | An encrypted, access-controlled copy (sanitised where required). Record the schema version before and after, row counts, duration, integrity checks, the backup, the rollback, and post-migration smoke tests. |
| Acceptance criteria | The rehearsal reaches migration 0009 or the head at that time. Data integrity checks pass. Rollback or restore succeeds. No production database is changed during the rehearsal. |
| Verification and evidence | a rehearsal record kept with the release |
| Rollback and failure modes | 0009 cancels duplicate active jobs, if any, and changes no finished data; its downgrade removes the indexes and the `dedupe_key` column |
| Evidence | Sprint 1 report §14 |

## Release gates

| Gate | Required items |
|---|---|
| Before public production | PFW-02, PFW-03, PFW-06 (decided and implemented), PFW-08 (rehearsed); plus the `RELEASE_READINESS_PLAN.md` R1 and P1 items not listed here (secrets, CORS, alerting, backups, privacy consent, account deletion) |
| Before horizontal scaling (more than one backend instance or worker) | PFW-01, PFW-04, PFW-05 |
| Before a campus rollout | PFW-07; PFW-02 in place so that per-IP signals are real |
| Deployment-environment validation | the S1-01 probe (distinct users are not merged) and spoofing probes at the edge; external TLS, redirect and cookie checks; direct backend access blocked; the backup and restore drill; the authorization sweep (`security/authz_sweep.py`) against staging |

## Do not claim production-ready until

- every "Before public production" gate above is met, with its recorded evidence;
- the deployment-environment validation has passed on the real hostnames;
- for more than one instance or worker, every "Before horizontal scaling" gate is met;
- the readiness plan's remaining R1 and P1 items are closed or explicitly accepted by the owners and the supervisor.

Until then, the accurate description is: *verified on localhost and in CI; production hardening deferred*
(this document).
