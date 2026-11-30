# IntelliStudy frontend

Next.js 15 (App Router), TypeScript (strict), Tailwind CSS v4, TanStack Query, React Hook Form, Zod.
Visual source of truth: [`../docs/figma_ui_context.md`](../docs/figma_ui_context.md). Plan and gates:
[`../docs/FRONTEND_IMPLEMENTATION_PLAN.md`](../docs/FRONTEND_IMPLEMENTATION_PLAN.md), [`../docs/F0A_GATE.md`](../docs/F0A_GATE.md),
[`../docs/F0B_GATE.md`](../docs/F0B_GATE.md), [`../docs/F1_GATE.md`](../docs/F1_GATE.md), [`../docs/F2_GATE.md`](../docs/F2_GATE.md).

**Status:** F0-A (foundations, Sign in, Sign up, session, route protection) and F0-B (Dashboard, courses, Course
Workspace, uploads with processing status, retry, download and deletion), F1 (grounded summaries and chat with
cited sources) and F2 (quiz generation, attempts, results and review). Sprint 3: the mastery dashboard and the
personalized practice panel (generation switched off until team decision T-7 is accepted).

| Route | Screen |
|---|---|
| `/signin`, `/signup` | authentication |
| `/` | Dashboard ("Your courses" at `/#courses`; `/courses` redirects there) |
| `/courses/[courseId]` | Course Workspace (`?file=` selects a file) |
| `/courses/[courseId]/upload` | Upload flow |
| `/courses/[courseId]/documents/[documentId]/summary` | Summary (`?source=n` opens a citation) |
| `/courses/[courseId]/chat` | Chat (`?c=` selects a conversation) |
| `/courses/[courseId]/quizzes` | Course quizzes and the generation form (`?document=` preselects a file) |
| `/courses/[courseId]/mastery` | Mastery dashboard and personalized practice (Sprint 3) |
| `/quizzes/[quizId]` | Quiz status, Start or Continue, attempt history |
| `/quizzes/[quizId]/attempts/[attemptId]` | Taking a quiz |
| `/attempts/[attemptId]/review` | Results and review |

## Run

Requirements: Node.js 22.12 or later (CI uses 24.22.3), and the backend running on `http://127.0.0.1:8000` (see
[`../backend/README.md`](../backend/README.md)).

```bash
cd frontend
npm ci
npm run dev            # http://localhost:3000  (use "localhost", which is in the backend's CORS/CSRF allowlist)
```

`/api/v1/*` is served on the same origin by a proxy route (`app/api/v1/[...path]/route.ts`, logic in
`lib/server/api-proxy.ts`) that streams each request to the backend, so the refresh cookie and CSRF header work.
Set `INTELLISTUDY_API_ORIGIN` (server-side only, see `.env.example`) to point at another backend. The proxy reads it
when the server starts (`next dev` or `next start`); `next build` also checks it, and an end-to-end build without it
fails.

## Security: the API proxy and the Content Security Policy

Both are Sprint 1 work; reasons and measurements are in
[`../docs/SPRINT1_SECURITY_REPORT.md`](../docs/SPRINT1_SECURITY_REPORT.md).

- **Proxy** (`lib/server/api-proxy.ts`), replacing the former `next.config.ts` rewrite:
  - streams bodies in both directions with backpressure (the rewrite kept a whole copy of each upload in memory);
  - refuses an upload without a bearer token, or a declared body over the route's limit, before reading a byte;
  - forwards an allowlist of headers plus the client address Next.js recorded (`X-Forwarded-For`), which the backend
    believes only from `INTELLISTUDY_TRUSTED_PROXIES`;
  - forwards only `/api/v1/` paths; passes the backend's answer through as it is, without the `server` banner.
  Tests: `tests/unit/api-proxy.test.ts`.
- **CSP** (`middleware.ts`, `lib/server/csp.ts`): a fresh nonce per page response, `'strict-dynamic'`, no
  `'unsafe-inline'` scripts, `'unsafe-eval'` only under `next dev`. Pages are therefore rendered per request
  (`app/layout.tsx`). The middleware leaves `/api/` alone, because a middleware would make Next.js copy request
  bodies. Tests: `tests/e2e/security.spec.ts`; the rest of the E2E suite runs under the same policy.

## Checks

```bash
npm run lint && npm run typecheck && npm test && npm run build
npx playwright install chromium && npm run e2e     # isolated backend 8100, test provider 8101, frontend 3100
```

The end-to-end suite starts a throwaway backend with `scripts/e2e-backend.sh`:
- a fresh SQLite database and file storage in a temporary directory, never `data/backend/`;
- it never reads `.env`;
- no LLM provider;
- the processing worker on (since F0-B), so uploads reach real terminal states with the real embedding model (loaded
  offline from the local cache; `E2E_HF_OFFLINE=0` allows a first download);
- a **deterministic test provider** (`tests/e2e/fixtures/stub_llm.py`, F1; quizzes since F2) through the backend's
  `local` provider slot:
  no key, no real model, no network. Retrieval, grounding, citation validation and answer states are the backend's
  real code;
- the real rate limits;
- explicit ports only: `scripts/e2e-backend.sh` and `scripts/e2e-frontend.sh` refuse a missing target and port 8000,
  and the frontend script checks that the build serves `/api/v1` through the proxy route before starting. The temporary directory and processes are removed
  on exit.

Upload fixtures (PDF, PPTX, DOCX, an empty PDF and a damaged PDF) are generated into a temporary directory by
`tests/e2e/fixtures/make_fixtures.py`; `data/uploads/` is never used.

It uses the repository's `.venv` Python when present; set `E2E_PYTHON` to choose another interpreter.

## Uploads, brand assets and motion

- **Upload size.** One file per request, up to the backend's `max_upload_bytes` (100 MB). The `/api/v1` proxy route
  accepts an upload of up to the per-file limit plus 1 MiB of multipart framing and streams it without a copy (until
  Sprint 1 a rewrite did this, and Next.js 15 cut its bodies at 10 MB unless `middlewareClientMaxBodySize` was raised).
  Both numbers live in `features/upload/limits.ts`. Before sending, the browser checks the extension, the size and the file signature
  (`%PDF-` or a ZIP container for DOCX/PPTX); the backend repeats every check and stays authoritative.
- **Brand assets.** `public/brand/intellistudy-logo.svg` and `public/images/intellistudy-background.webp` are
  **placeholders** (no final logo or background exists yet). Replace the files at the same paths. The paths are set in
  `design-system/brand.ts`; see `public/brand/README.md`.
- **Design source.** `docs/DESIGN_SPEC_NEW.md` (v2.0) is the design source. Tokens are generated from
  `design-system/tokens/tokens.ts` (`npm run tokens`) and tested against the spec's tables.
- **Motion.** Utilities in `app/globals.css` (`motion-enter`, `motion-enter-fast`, `motion-stagger`, `motion-pulse`,
  `motion-dots`, `motion-progress`) use the spec's motion tokens (120/200/300 ms). They animate only opacity and
  transform, so they cause no layout shift. Under `prefers-reduced-motion: reduce`, entrances and pulses are off and
  only the status spinner keeps turning. Playwright runs with reduced motion so the accessibility checks see final
  frames.

## Adding materials, summaries and quizzes from several files

- **Add materials.** Choosing or dropping files only stages them; every check (type, size, signature) runs right
  away. "Add this file" / "Add these files" submits the staged files, which upload one at a time. When the backend has
  accepted every file, the page shows a short success state, fades out (220 ms after 300 ms; no animation under reduced
  motion) and opens the course workspace with `router.push`, where processing continues visibly. If some files fail,
  the page shows how many were added and how many failed, keeps the failed rows (Retry, Remove) and offers "Continue
  with uploaded files". Leaving with staged or uploading files asks first: a dialog for links inside the app, the
  browser prompt for reloads. The browser's Back button is not intercepted.
- **File selection.** `features/documents/components/DocumentPicker.tsx` (logic in `features/documents/selection.ts`)
  is the one selector for Summary and Quiz. Only ready files can be selected, at most 20.
- **Summaries.** `/courses/{id}/summaries` creates a summary: one file uses that file's own summary
  (`POST /documents/{id}/summary`, unchanged); two or more create one combined summary
  (`POST /courses/{id}/summaries` with `{"document_ids": [...]}`), shown at `/summaries/{id}` with sections grouped
  by file.
- **Quizzes.** `POST /courses/{id}/quizzes` always sends the explicit `document_ids`. `?document=<id>` still
  preselects a file on both pages.

## Mastery and personalized practice (Sprint 3)

The code is in `features/mastery/`. The specification is in
[`../docs/MASTERY_MODEL.md`](../docs/MASTERY_MODEL.md), sections 6, 7, 13 and 14.

**Numbers on screen.** Every number comes from `GET /courses/{id}/mastery`, `GET /courses/{id}/mastery/topics/{id}`
or `GET /courses/{id}/practice/plan`.
- The client picks the state and the order of topics (`model.ts`), but computes no score, confidence or allocation.
- A topic without enough evidence shows "n of 3 different questions" and no score.
- With one data point there is no chart or percentage.
- Coverage ("2 of 9 topics measured") is a separate tile from the course score.

**Generate button.** Personalized practice shows a generate button only when the plan says `enabled` and
`eligible`. While `personalized_practice_enabled` is off (T-7 Proposed), the page shows the backend's preview plan,
"Preview only", and a link to a normal quiz.

**Freshness.** Mastery queries share the key family `["mastery"]`, invalidated by every submit.

**Tests:**
- `tests/unit/s3-mastery.test.tsx`;
- `tests/e2e/mastery.spec.ts`: E2E runs with the switch off, at 360, 768, 1366 and 1920 px, with reduced motion and
  an ownership check. Set `E2E_SCREENSHOT_DIR` to save screenshots.

## Generated files

| File | Source | Regenerate |
|---|---|---|
| `design-system/tokens/tokens.css` | `design-system/tokens/tokens.ts` (Figma values, UI §4) | `npm run tokens` |
| `lib/api/openapi.json`, `lib/api/schema.d.ts` | the backend's OpenAPI schema, exported in-process | `npm run api:schema` (backend Python environment active) |

Tests fail when either drifts from its source.

## Rules

- **Back navigation:** every page with a `Breadcrumb` shows "Back to <parent>" above it. The target is the last
  linked crumb (the logical parent), never browser history, so it works after a reload or from a bookmark.
  `back={false}` leaves it out. The quiz-taking and review screens keep their own "Exit quiz".
- **Tokens:** access tokens live in memory only; never in web storage or URLs.
- **Model output:** server and model text is rendered as text, never as HTML (`dangerouslySetInnerHTML` is banned
  by lint and a test; F-M4-03 — Frontend Rendering Safety).
- **Colours:** components use semantic tokens only; there are no hex literals outside the generated token
  stylesheet.
- **Icons:** the 30 Figma icons are placeholders until they are exported
  (`design-system/icons/placeholders.ts`).
- **Server state:** TanStack Query only, with the keys in `lib/query/keys.ts`; no other global store. Uploads use one
  `XMLHttpRequest` per file (`lib/api/upload.ts`) for progress; everything else goes through `lib/api/client.ts`.
