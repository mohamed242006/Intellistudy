# Mastery Model (Sprint 2, extended in Sprint 3)

**Status:** specification and implementation record of the Sprint 2 mastery data model, 2026-11-29.
**Model:** `mastery_v1`, an explainable **initial heuristic**. It has not been validated scientifically; the weights
and thresholds need calibration against real learner data (section 9).

Mastery is **formative guidance for the student, never an official grade**. It never changes a quiz score, an attempt
score or a review. Personalized practice generation (Sprint 3, section 14) is built but switched off until team
decision T-7, still Proposed, is accepted ([`TEAM_DECISION_T-7.md`](TEAM_DECISION_T-7.md)).

## 1. What the existing data gives us (audit, 2026-11-29)

| Entity / field | Current behavior | Data quality | Usable for mastery | Change made | Migration impact | Compatibility risk |
|---|---|---|---|---|---|---|
| `quiz_questions.topic` | short label written by the model for each question (1-80 characters, validated: QAV-06) | free text; differs between quizzes ("Neural networks", "neural network") | partial: needs normalisation | kept as is; new nullable, indexed `topic_id` (not a foreign key: see section 8) | additive column, no table rebuild | none: old rows keep `topic_id` NULL until the backfill |
| `quiz_questions.difficulty` | model-assigned `easy`, `medium` or `hard`, validated against the enum | a label, not calibrated | partial: bounded weight only | none (snapshotted into evidence) | none | none |
| `quiz_questions.type` | `mcq` or `true_false` | exact | yes | snapshotted | none | none |
| `quiz_questions.cognitive_level` | model-assigned, enum | a label | stored only | snapshotted | none | none |
| `attempt_results` | written once per (attempt, question) at submission and never updated (D5-4, ISO-11); unique (attempt, question) | exact | **yes: the evidence source** | events reference it | FK target | none |
| `attempt_results.correct` | binary: correct or not; an unanswered question counts as wrong in the score | exact | yes | none | none | none |
| `quiz_attempts.submitted_at` | set when a submission is claimed | exact | yes (observation time) | none | none | none |
| Submission | atomic claim `in_progress → submitted`; resubmitting returns the stored snapshot (D5-11) | exactly once | yes | evidence written in the same transaction | none | none |
| Retry missed | a new attempt containing the missed questions of a submitted attempt, after the student saw the correct answers | new attempts and results | yes, but repeated exposure | repeat answers weighted 0.5 | none | none |
| A new attempt of the same quiz | same question ids again | new results | yes, repeated exposure | the same repeat rule | none | none |
| Per-topic attempt result (`topics[]`) | grouped by casefold and whitespace only | per attempt | not used | unchanged | none | none |
| Answer key `source_document_ids`, result `citation` | ids and the label of the cited page or slide | exact | not needed for scoring | not copied into evidence | none | none |
| Quiz deletion, document deletion (D5-5), course deletion | delete the quiz's attempts and results (bulk deletes; SQLite foreign keys on) | exact | defines deletion | events cascade with their result; orphaned topics pruned | FK `ON DELETE CASCADE` | none |
| Quiz regeneration | expires in-progress attempts, deletes the questions, keeps submitted attempts | exact | evidence of submitted attempts stays | none | none | none |
| Ownership | `owner_id` on every row; `get_owned` gives one generic 404 | exact | required | mastery queries filter by owner and course | none | none |

Answers to the audit questions:
1. **Where is the topic stored?** In `quiz_questions.topic`, snapshotted into `attempt_results.topic`.
2. **Who writes it?** The quiz-generation model, per question, validated for length only.
3. **Is it stable across quizzes?** No.
4. **Can two labels mean the same topic?** Yes: "Neural Networks", "neural network" and "Neural-Networks" are three
   strings.
5. **Can a question have several topics?** No. One topic per question, so v1 keeps one primary topic.
6. **Difficulty:** stored as a model-assigned enum; not calibrated.
7. **Scores:** binary (no partial credit exists).
8. **Can an attempt be resubmitted?** No. A second submit returns the stored snapshot.
9. **Can the same evidence be counted twice?** A result can't (one event per result, enforced by the database). The
   *same question* can be answered again in a retry or a new attempt: that is new evidence, but weighted down.
10. **Deletion:** see the table above.
11. **Retry missed:** creates new evidence on the same questions, after review.
12. **Sources:** through the answer key's source chunk and document ids, and the result's citation.

## 2. Terms

| Term | Meaning (as a student would read it) |
|---|---|
| Topic | A subject inside one course, such as "Little's law". Topics belong to one course and never mix between courses or students. |
| Topic alias | Another spelling of the same topic as written on a question ("little’s law", "Little's-Law"). |
| Topic assignment | The topic a quiz question belongs to (one per question). |
| Evidence item / mastery event | One graded answer from a submitted quiz attempt: right or wrong, the question's difficulty, when you answered. |
| Weighted accuracy | How many of your answers on this topic were right; harder questions count a little more, and repeated questions count less. |
| Recent accuracy (recency) | The same accuracy, with recent answers counting more than old ones. A wrong answer today lowers it. |
| Consistency | Whether your results on this topic are similar from one quiz to the next. Only shown after several quizzes. |
| Confidence | How sure the system is about the score, from how much evidence there is. It is separate from the score. |
| Insufficient evidence | Too few answers to give a score. You see how many there are and how many are needed. |
| Course mastery | A summary of your measured topics, shown only when enough of the course's topics are measured. |
| Strong topic | Score 80 or more, with at least medium confidence. |
| Topic needing review | A measured topic with a score below 60. |
| Trend | Improving, stable or declining, comparing your earlier and later quizzes on the topic. |

## 3. Rules

1. Mastery is formative guidance. It never changes or replaces a quiz or attempt score.
2. Only **submitted** attempts produce evidence. In-progress and expired attempts produce none.
3. Each graded answer produces at most one event (a unique constraint on `attempt_result_id`), written in the same
   transaction as the grading.
4. A topic with fewer than 3 **different questions** answered returns `insufficient_evidence`: no percentage, plus
   the evidence count and the minimum needed.
5. Every score comes with its explanation: evidence count, distinct questions, earned and possible points (raw and
   weighted), weighted accuracy, recent accuracy, consistency, confidence, the latest evidence time, and the trend.
6. The calculation is deterministic for a given evidence set and `as_of` time. It is versioned (`mastery_v1`), and
   every response states the version.
7. No model call happens when mastery is read or computed.
8. Evidence follows its attempt: when the attempt is deleted (with its quiz, a source document or the course), its
   events are deleted. Nothing derived from deleted content stays visible.
9. Changing the model means a new version name. Old events are kept as they are; scores are recomputed under the new
   version. Recomputation is on read, so there is no stored score that could silently disagree.

## 4. Topics: taxonomy and normalisation

- **Scope:** topics are per course (`course_topics`, unique on course and normalised key); there is no global
  ontology. Raw labels seen are kept in `topic_aliases` (unique on course and raw label) for audit and future merges.
- **Normalisation (`backend/app/services/topics.py`), in this order:**
  1. Unicode NFKC.
  2. Remove control, format, surrogate, private-use and unassigned characters (categories Cc, Cf, Cs, Co, Cn).
  3. Arabic: remove the tatweel (U+0640) and the harakat (U+064B-U+065F, U+0670), which are typographic or vowel
     marks.
  4. Case folding.
  5. Every punctuation character (Unicode category P*: hyphen, dash, apostrophe, quotes, brackets, dot, comma) becomes
     a space. Symbols such as `+` and `#` are kept, so "C++" and "C" stay different.
  6. Collapse whitespace, then trim.
  7. At most 80 characters.
  8. An empty result means **no topic**: the question stays unmapped and never invents a label.
- **Merging:** only exact equality of the normalised key merges labels. There is no stemming or fuzzy matching, so
  "network" and "networks" stay two topics. LLM-assisted merging is deferred (section 9).
- **Canonical name:** the first label seen for a key (deterministic: generation order, then question position),
  cleaned of control characters and runs of whitespace.

## 5. Evidence

- **`mastery_events`:** one row per graded answer. It holds:
  - the owner, course, topic, quiz, attempt, attempt result and question ids;
  - `observed_at` (the attempt's `submitted_at`);
  - `correct`, `answered`, `earned_points` (0 or 1) and `possible_points` (1);
  - snapshots of the question type, difficulty and cognitive level;
  - `event_type` (`graded_answer`) and `evidence_version` (`evidence_v1`).
- **Not stored:** question text, answers or evidence text.
- **Immutable:** grading never changes after submission (ISO-11), so events are never updated. Answer correction does
  not exist; it would need compensating events.
- **Unanswered questions** count as wrong, exactly as in the attempt score.
- **Repeats:** the first answer to a question has weight 1; later answers to the same question (a retry of missed
  questions, or a new attempt) have weight 0.5, because the student has seen the correct answer. This is computed on
  read, in observation order (`observed_at`; equal times, which a real clock cannot produce for a retry and its parent,
  are ordered by attempt id, so the result stays deterministic).

## 6. `mastery_v1`

All parameters are in `MASTERY_V1` (`backend/app/services/mastery.py`). For the evidence items *i* of one topic:

- difficulty weight *dᵢ*: easy 0.8, medium 1.0, hard 1.2, unknown 1.0;
- repeat weight *rᵢ*: 1.0 for the first answer to a question, 0.5 after that;
- age weight *τᵢ* = 0.5^(age in days / 30), where age is counted from the computation time `as_of`;
- *wᵢ* = *dᵢ* · *rᵢ*; *cᵢ* = 1 if correct, else 0.

| Term | Definition |
|---|---|
| Weighted accuracy *A* | Σ *wᵢ cᵢ* / Σ *wᵢ* |
| Recent accuracy *R* | Σ *wᵢ τᵢ cᵢ* / Σ *wᵢ τᵢ*. It is accuracy weighted towards recent answers, not a reward for recent activity: a wrong recent answer lowers it, and old-only evidence gives *R* ≈ *A* |
| Consistency *K* | Only with at least 3 attempts containing the topic and at least 6 items: *K* = 1 − min(1, σ / 0.5), where σ is the weight-weighted standard deviation of the per-attempt accuracies. Otherwise not defined |
| Stable accuracy *S* | *A* · *K* when *K* is defined, else *A* (inconsistency can lower the score; consistently wrong answers never raise it) |
| Mastery | **0.6 *A* + 0.2 *R* + 0.2 *S***, clamped to [0, 1]; shown as an integer from 0 to 100, only when the evidence is sufficient |
| Freshness | 0.5^(days since the latest answer / 30), reported for explanation and used by confidence |

**Confidence** is based on the number of **distinct questions** *q* answered on the topic:

| Distinct questions *q* | Result |
|---|---|
| fewer than 3 | `insufficient_evidence` (no score) |
| 3-5 | low |
| 6-11 | medium |
| 12 or more | high, if the items come from at least 2 attempts; otherwise medium |

If the latest answer is more than 90 days old, the confidence drops one level (but stays at least low).

**Trend:** the topic's attempts are ordered by time and split into an earlier half and a later half (the later half
takes the middle attempt). Each half needs at least 3 items and there must be at least 2 attempts; otherwise the trend
is `insufficient_evidence`. With Δ = weighted accuracy (later) − weighted accuracy (earlier), the trend is improving
if Δ ≥ +0.15, declining if Δ ≤ −0.15, and stable otherwise.

**Status of a topic:** `insufficient_evidence`; otherwise `strong` (score ≥ 80 with confidence at least medium),
`needs_review` (score < 60), or `developing`.

## 7. Course mastery

- **Known topics:** the course's topics that have at least one mapped current question or at least one event.
- **Measured topics:** known topics with sufficient evidence.
- **Coverage:** measured divided by known.
- **Overall score:** only when at least 3 topics are measured and coverage ≥ 50%. It is the mean of the measured
  topics' mastery, each weighted by min(distinct questions, 12). Otherwise it is `null`, with the reason
  (`not_enough_topics` or `low_coverage`).
- **Overall confidence:** high if coverage ≥ 80% and at least half of the measured topics are high; medium if
  coverage ≥ 50%; else low.
- **Lists:** strongest topics (status `strong`, best first, at most 3) and topics needing review (worst first, at
  most 5). Both come only from measured topics.

## 8. Storage, APIs, backfill, privacy

- **Migration 0010:** additive, with no rebuild of an existing table. `quiz_questions.topic_id` is a plain indexed
  column, not a foreign key: adding a foreign key to an existing SQLite table rebuilds it, and with foreign keys on, the
  rebuild's `DROP TABLE` cascades into `quiz_answer_keys` and deletes every answer key. The first draft did exactly
  that; `test_s2_migration.py` now checks that every related table keeps its rows through the upgrade and the
  downgrade.
- **Computation:** on read, from immutable events, with a bounded number of queries per request (topics, events,
  mapped-question counts) and no cache, so nothing can be stale after a submission.
- **APIs** (authenticated; the course and topic must be the caller's; otherwise the generic 404):
  - `GET /api/v1/courses/{course_id}/topics`: the course's known topics, with question and evidence counts; paginated.
  - `GET /api/v1/courses/{course_id}/mastery`: the overview.
  - `GET /api/v1/courses/{course_id}/mastery/topics/{topic_id}`: one topic's explanation plus a paginated evidence
    list (time, quiz and attempt ids, right or wrong, difficulty, type, weights; no question text or answers).
- **Backfill:** `python -m backend.app.services.mastery_backfill [DATABASE_URL] [--dry-run] [--batch-size N]`. It maps
  unmapped questions to topics and creates the missing events for submitted attempts. It is idempotent and
  resumable, and it prints counts only.
- **Privacy:** queries are owner-scoped; there is no `user_id` parameter; no mastery data or answer content goes into
  logs. Deletion follows section 3, rule 8. A topic left with no question and no event (after a document or quiz
  deletion) is removed, so its label can't outlive the content it came from.

## 9. Known limitations and calibration needs

- The weights (0.6/0.2/0.2), the thresholds (3, 6, 12), the half-life (30 days), the repeat weight (0.5) and the
  difficulty weights are **initial choices**, not fitted to data. They need calibration on real attempts before they
  are trusted for decisions.
- Topic labels come from the model and are only merged on exact normalised equality. Near-duplicates stay separate
  until a reviewed merge, which could be LLM-assisted or manual, is added (deferred; it would re-point aliases, keep
  the events, and use a new version name).
- Difficulty is the model's label, not measured item difficulty.
- One topic per question.
- Questions of different quizzes are independent observations even when they test the same idea.
- Mastery is shown per course only; nothing is aggregated across courses or students.

## 10. Measured baseline (local, 2026-11-29; not a production SLO)

Run with `PYTHONPATH=. python security/loadtest/mastery_bench.py 50`. It uses a throwaway SQLite database with real
attempt and result rows, 20 topics with uneven coverage, and in-process HTTP calls through the FastAPI TestClient.

| Events | Overview p50 / p95 ms | Topic detail p50 / p95 ms | SQL statements (overview / detail) | Peak memory per overview |
|---|---|---|---|---|
| 0 | 1.8 / 2.2 | 1.7 / 2.0 | 6 / 6 | 169 KiB |
| 10 | 1.8 / 2.6 | 1.8 / 2.2 | 6 / 7 | 170 KiB |
| 100 | 2.3 / 2.6 | 1.9 / 2.5 | 6 / 7 | 182 KiB |
| 1000 | 5.5 / 5.8 | 2.1 / 2.5 | 6 / 7 | 736 KiB |

- **Query count:** constant (no N+1). `test_s2_api_05` asserts that it doesn't grow from one topic to 20 topics and
  1,000 events.
- **Determinism:** repeated reads are identical, apart from `computed_at`.
- **Backfill:** 1,000 answers in 0.19 s; an idempotent rerun took 0.00 s and created 0 events.
- **Migration with that data:** 0010 → 0009 in 0.01 s, and 0009 → 0010 in 0.01 s.

## 11. Tests

| File | Covers |
|---|---|
| `backend/tests/test_s2_scoring.py` | `mastery_v1`: insufficient evidence, the threshold, bounds, difficulty, recency, repeats, consistency, confidence, staleness, trend, determinism, versioning; course coverage and non-naive aggregation |
| `backend/tests/test_s2_topics.py` | normalisation (case, whitespace, punctuation, NFKC, controls, Arabic, mixed text, empty, long), aliases, no fuzzy merge, course and user isolation, concurrent creation |
| `backend/tests/test_s2_mastery.py` | events at submission; resubmission and concurrent submission; a failed evidence write fails the submission; expired attempts; retry missed; deletion cascades and topic pruning; the APIs (insufficient and explained scores, pagination, ownership, malformed ids, no model call, bounded queries, a read during a submission); the backfill (empty, dry run, first, idempotent, partial, unusable labels, malformed rows); migration 0009 → 0010 with data, then a downgrade |
| `backend/tests/test_s2_migration.py` | 0009 with real data (quizzes, answer keys, attempts, results, combined summaries, jobs) → 0010 → 0009: every row kept, existing quizzes still gradable, evidence exactly once |
| `backend/tests/test_s3_topics.py` | the topic book: reuse by tag and by exact key, forged and malformed references, the cap, the prompt contract, Arabic; candidates from the same documents only, no cross-course reuse, reuse across batches, citations kept |
| `backend/tests/test_s3_practice.py` | `personalized_practice_v1` allocation and rounding; every eligibility reason; ownership and validation; generation with the switch on (strict topics, repeats dropped, deduplication, rate limit rolled back); migration 0011 round trip |
| `frontend/tests/unit/s3-mastery.test.tsx`, `frontend/tests/e2e/mastery.spec.ts` | the dashboard states, "Why this score?", the practice panel and the T-7 preview, the personalized quiz markers, ownership, overflow at 360/768/1366/1920, reduced motion |
| `backend/tests/test_g5_security.py` | the route-wide checks now include the three mastery routes (token required, the same 404 for another student, malformed ids, no answer-key fields in their schemas) |

## 12. Sprint 3 and beyond

- **Sprint 3 (2026-11-29):**
  - the mastery dashboard (`/courses/{id}/mastery`) reads the Sprint 2 APIs;
  - topic coherence for new quizzes (section 13);
  - the personalized practice plan and quiz (section 14).

  `mastery_v1` is **unchanged**: same weights, thresholds and API fields.
- **Personalized generation is built but switched off.** `personalized_practice_enabled` is `False` because team
  decision T-7 is still Proposed. The plan preview works; creation answers 409 `decision_not_enabled`.
- **Still open:**
  - calibration of `mastery_v1` on real attempts;
  - reviewed topic merges for topics created before Sprint 3 (never automatic);
  - the T-7 decision.

## 13. Topic coherence for new quizzes (Sprint 3)

**Problem (measured on the development data, 2026-11-29):** the model labels every question on its own, so one
concept gets several topics and none reaches 3 distinct questions. One real course had 9 known topics and 0 measured.

**What changed** (`TopicBook` in `backend/app/services/quizgen.py`; `ranked_topic_candidates` in
`backend/app/services/topics.py`):

1. **Existing topics are offered.** The generation prompt lists the course's existing topics under backend tags
   `T1..Tn`, with at most 25 (`MAX_TOPIC_CANDIDATES`). Only topics of earlier quizzes that share a source document
   are offered. They are ranked by document overlap, then question count, then name, then id.
2. **Ask for broad concepts.** The prompt asks for no more than ⌈count / 3⌉ topics per quiz. It forbids file names,
   page numbers and catch-alls ("Introduction", "Other").
3. **References are checked.** The model may answer `topic_ref`, which must be one of the supplied tags. A raw id, an
   unknown tag, a tag from another course and any non-string value are rejected. The question then falls back to its
   label.
4. **Fallback by exact match only.** The label is matched by exact normalised key, as in Sprint 2. Otherwise it
   becomes a new topic. Labels that are new within a quiz are offered to its later batches.
5. **Reuse is re-checked and recorded.** At insertion, ownership and course of the chosen topic are checked again
   (`owned_topic`). When the model's own wording differs from the topic name, it is kept as an alias, unless that
   alias already belongs to another topic.

**Not done, on purpose:**
- no fuzzy, embedding or LLM merging;
- no rewriting of old topics or questions;
- no change to grading, citations or validation.

**Offline harness** (`evaluation/topic_coherence_harness.py`; deterministic, mocked outputs, a compliant model
assumed): 108 questions over 9 concepts in 3 courses (English and Arabic).

| Measure | Before | After |
|---|---|---|
| Unique topics | 26 | 16 |
| Mean questions per topic | 4.2 | 6.8 |
| New-topic rate | 24% | 15% |
| Topics per concept | 2.9 | 1.8 |
| Cross-course acceptance | 0 | 0 |

14 malformed or forged references fell back safely. The harness measures the mechanics only; whether a real model
uses the tags well needs real outputs. It is not a learning-outcome claim.

**Tests:** `backend/tests/test_s3_topics.py`.

## 14. Personalized practice (Sprint 3; generation gated by T-7)

**Strategy** `personalized_practice_v1` (`backend/app/services/practice.py`; deterministic, no model call for the
plan).

**Eligible topics:** measured topics (Sprint 2 rules) whose source documents still exist and are ready.

**Modes:**
- **balanced:** shares of the question count are 50% `needs_review` (score < 60), 30% `developing` and 20%
  `spaced_review` (measured and not practised for ≥ 14 days).
  - Shares are rounded by largest remainder.
  - An empty bucket's share is redistributed over the non-empty buckets.
  - Ties go in priority order.
- **weakest:** the lowest-scoring measured topics only.
- **focused:** one chosen measured topic.

**Bounds:** 2 to 6 topics, except focused (1). The plan lists every chosen topic with its reason, score, confidence,
evidence count and documents.

**Eligibility.** The first matching reason applies:
1. `no_evidence`
2. `insufficient_evidence`
3. `source_unavailable`
4. `no_eligible_topics` (focused) or `too_few_topics`
5. `decision_not_enabled`
6. `eligible`

Data reasons come first, so a student is told what is missing before being told the feature is off. While the
capability is off, the plan is still shown as a preview.

**Generation (when enabled):**
- Each allocation is generated with a strict topic book that holds only its topic.
- Questions already asked on that topic are excluded: at most 12 stems in the prompt, and exact repeats are
  dropped.
- Off-topic questions are dropped and counted.
- Grounding, validation and citations are the normal quiz pipeline.

**Storage and limits:**
- The quiz stores `generation_mode = "personalized"` and a `practice_plan` snapshot: versions, allocations and
  counts generated per topic.
- Migration 0011 is additive.
- Creation claims first (a partial unique index on `quizzes(owner_id, course_id, plan_key)` while generating), then
  charges the rate limit and the generation ledger, so an identical request in flight returns the same quiz (200).

**Formative only:** answers count as mastery evidence like any quiz, and never change an existing result or grade.
Normal quizzes and Retry missed are unchanged.

**APIs:**
- `GET /courses/{id}/practice/plan` takes `question_count`, `mode`, `question_types`, `topic_ids` and
  `document_ids`.
- `POST /courses/{id}/quizzes/personalized` answers:
  - 202 when created;
  - 200 when the identical request is already in flight;
  - 409 with the reason code when not eligible.
- Both are owner only and use the generic 404.

**Switch:** `personalized_practice_enabled` (default `False`). It may be turned on only after the team accepts T-7
(see [`TEAM_DECISION_T-7.md`](TEAM_DECISION_T-7.md)). The E2E suite runs with the default (off). Generation with the
switch on is tested in `backend/tests/test_s3_practice.py` with mocked provider responses.
