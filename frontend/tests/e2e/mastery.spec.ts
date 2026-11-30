import { join } from "node:path";
import { mkdirSync, rmSync } from "node:fs";
import { expect, test, type Browser, type BrowserContext, type Page } from "@playwright/test";
import { ALICE, BOB } from "./accounts";
import { addMaterials, makeFixtures, seriousViolations, signIn } from "./support";

/**
 * Sprint 3 end to end: the mastery dashboard grows from no evidence to measured topics through real quizzes, against
 * the isolated backend and the DETERMINISTIC TEST PROVIDER (never a real model). Personalized generation stays at its
 * shipped default (off, team decision T-7 not accepted): the practice panel must explain that, show the backend's
 * preview plan and offer no generate button. Generation with the capability on is covered by the backend tests
 * (backend/tests/test_s3_practice.py). Alice owns the course; Bob must get the generic not-found state.
 */
test.describe.configure({ mode: "serial" });

const COURSE = "Mastery practice";
/** The Sprint 3 widths (phone, tablet, laptop, desktop). */
const S3_WIDTHS = [
  { width: 360, height: 780 },
  { width: 768, height: 1024 },
  { width: 1366, height: 768 },
  { width: 1920, height: 1080 },
];
const SHOTS = process.env.E2E_SCREENSHOT_DIR ?? "";
let fixtures = "";
let context: BrowserContext;
let page: Page;
let masteryUrl = "";
const requests: string[] = [];

async function overflow(p: Page): Promise<string[]> {
  const failures: string[] = [];
  for (const size of S3_WIDTHS) {
    await p.setViewportSize(size);
    await p.waitForTimeout(150);
    if (!(await p.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth))) failures.push(`${size.width}`);
    if (SHOTS) await p.screenshot({ path: join(SHOTS, `${p.url().includes("mastery") ? "mastery" : "page"}-${shot}-${size.width}.png`), fullPage: true });
  }
  await p.setViewportSize(S3_WIDTHS[2]!);
  return failures;
}
let shot = "a";

/** Generate a quiz on the preselected file, take it (first question answered, the rest left), submit, open review. */
async function takeQuiz(p: Page, count: number) {
  await expect(p.getByRole("checkbox", { name: "quiz-notes.pdf" })).toBeChecked();
  await p.getByLabel("Number of questions").fill(String(count));
  await p.getByRole("button", { name: "Create quiz from 1 file" }).click();
  await expect(p).toHaveURL(/\/quizzes\/[0-9a-f-]{36}$/);
  await expect(p.getByRole("button", { name: "Start quiz" })).toBeVisible({ timeout: 90_000 });
  await p.getByRole("button", { name: "Start quiz" }).click();
  await p.getByRole("group").first().getByRole("radio").first().check();
  await expect(p.getByText("Saved", { exact: true })).toBeVisible();
  await p.getByRole("button", { name: "Finish quiz" }).first().click();
  await p.getByRole("dialog", { name: "Submit your answers?" }).getByRole("button", { name: "Submit answers" }).click();
  await expect(p).toHaveURL(/\/attempts\/[0-9a-f-]{36}\/review$/);
}

test.beforeAll(async ({ browser }: { browser: Browser }) => {
  fixtures = makeFixtures("intellistudy-s3-fixtures-");
  if (SHOTS) mkdirSync(SHOTS, { recursive: true });
  context = await browser.newContext({ viewport: S3_WIDTHS[2], reducedMotion: "reduce" });
  page = await context.newPage();
  page.on("request", (request) => requests.push(`${request.method()} ${new URL(request.url()).pathname}`));
});

test.afterAll(async () => {
  await context?.close();
  if (fixtures) rmSync(fixtures, { recursive: true, force: true });
});

test("S3-E2E-01 state A: a course with a file and no submitted quiz has no score, only a way to start", async () => {
  test.setTimeout(240_000);
  await signIn(page, ALICE.email);
  await page.getByRole("button", { name: "New course" }).first().click();
  await page.getByLabel("Course name").fill(COURSE);
  await page.getByRole("button", { name: "Create course" }).click();
  await expect(page.getByRole("heading", { level: 1, name: COURSE })).toBeVisible();
  await page.getByRole("link", { name: "Add files" }).click();
  await addMaterials(page, [join(fixtures, "quiz-notes.pdf")], "1 indexed · 0 in progress · 0 need attention");
  await page.getByRole("navigation", { name: "Breadcrumb" }).getByRole("link", { name: COURSE }).click();
  await page.getByRole("group", { name: "Course actions" }).getByRole("link", { name: "Mastery" }).click(); // the workspace entry point
  await expect(page).toHaveURL(/\/courses\/[0-9a-f-]{36}\/mastery$/);
  masteryUrl = new URL(page.url()).pathname;
  await expect(page.getByRole("heading", { level: 1, name: "Mastery" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "No evidence yet" })).toBeVisible();
  const body = await page.locator("main").innerText();
  expect(body).not.toMatch(/\/ 100|out of 100|\d+%/);
  expect(await seriousViolations(page), "Mastery (no evidence)").toEqual([]);
  expect(await overflow(page), "Mastery (no evidence) overflow").toEqual([]);
});

test("S3-E2E-02 one submitted quiz: one topic measured, one still building evidence; no course score, no generate button", async () => {
  test.setTimeout(180_000);
  shot = "b";
  await page.getByRole("link", { name: "Take a quiz" }).first().click();
  await page.getByRole("checkbox", { name: "quiz-notes.pdf" }).check();
  await takeQuiz(page, 5);
  await expect(page.getByTestId("mastery-update")).toBeVisible(); // the review says the answers count
  await page.getByTestId("mastery-update").getByRole("link", { name: "See mastery" }).click();
  await expect(page).toHaveURL(masteryUrl);
  await expect(page.getByTestId("course-coverage")).toContainText("1 of 2 topics measured");
  await expect(page.getByTestId("course-score")).toContainText("No course score yet");
  const building = page.locator('[data-testid="topic-row"][data-status="insufficient_evidence"]');
  await expect(building).toHaveCount(1);
  await expect(building).toContainText(/^.*1 of 3 different questions/);
  const plan = page.getByTestId("practice-plan");
  await expect(plan).toHaveAttribute("data-reason", "too_few_topics");
  await expect(plan).toContainText("needs at least 2 measured topics");
  await expect(page.getByRole("button", { name: /Generate personalized/ })).toHaveCount(0);
  // Why this score? on the measured topic, from the keyboard
  const why = page.getByRole("button", { name: "Why this score?" });
  await why.focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("60% accuracy + 20% recent accuracy + 20% stable accuracy");
  await expect(dialog).toContainText("RECENT ANSWERS");
  expect(await seriousViolations(page), "Why this score dialog").toEqual([]);
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(why).toBeFocused();
  expect(await seriousViolations(page), "Mastery (partly measured)").toEqual([]);
  expect(await overflow(page), "Mastery (partly measured) overflow").toEqual([]);
});

test("S3-E2E-03 a second quiz reuses the same two topics; with both measured the T-7 preview plan is explained", async () => {
  test.setTimeout(180_000);
  shot = "c";
  await page.getByRole("link", { name: "Build evidence" }).click();
  await expect(page).toHaveURL(/\/quizzes\?document=[0-9a-f-]{36}$/);
  await expect(page.getByTestId("practice-choices")).toContainText("Retry missed");
  await takeQuiz(page, 8);
  await page.goto(masteryUrl);
  await expect(page.getByTestId("course-coverage")).toContainText("2 of 2 topics measured"); // no third topic: reused
  await expect(page.getByTestId("topic-row")).toHaveCount(2);
  await expect(page.getByText(/\d+ \/ 100/)).toHaveCount(2);
  const plan = page.getByTestId("practice-plan");
  await expect(plan).toHaveAttribute("data-reason", "decision_not_enabled");
  await expect(plan).toContainText("Preview only");
  await expect(plan).toContainText("team decision T-7");
  await expect(plan.getByRole("list", { name: "Plan" }).getByRole("listitem")).toHaveCount(2);
  await expect(page.getByRole("button", { name: /Generate personalized/ })).toHaveCount(0);
  expect(await page.locator("main").innerText()).not.toMatch(/[0-9a-f]{8}-[0-9a-f]{4}-/); // names, never topic ids
  // the focus control asks the backend again
  const before = requests.filter((r) => r.endsWith("/practice/plan")).length;
  await page.getByText("Weakest", { exact: true }).click();
  await expect.poll(() => requests.filter((r) => r.endsWith("/practice/plan")).length).toBeGreaterThan(before);
  expect(requests.filter((r) => r.startsWith("POST") && r.endsWith("/quizzes/personalized"))).toEqual([]);
  expect(await seriousViolations(page), "Mastery (measured)").toEqual([]);
  expect(await overflow(page), "Mastery (measured) overflow").toEqual([]);
});

test("S3-E2E-04 reduced motion turns entrance animations off", async () => {
  const name = await page.locator(".motion-enter-fast").first().evaluate((el) => getComputedStyle(el).animationName);
  expect(name).toBe("none");
});

test("S3-E2E-05 another user's mastery URL is the generic not-found state", async ({ browser }) => {
  test.setTimeout(120_000);
  const other = await browser.newContext({ viewport: S3_WIDTHS[0], reducedMotion: "reduce" });
  const bob = await other.newPage();
  try {
    await signIn(bob, BOB.email);
    for (const path of [masteryUrl, "/courses/00000000-0000-4000-8000-000000000000/mastery"]) {
      await bob.goto(path);
      await expect(bob.getByRole("heading", { level: 1, name: "Not found" })).toBeVisible();
    }
    const body = await bob.locator("body").innerText();
    for (const secret of [COURSE, "Queueing basics", "Queue behaviour", "quiz-notes"]) expect(body).not.toContain(secret);
  } finally {
    await other.close();
  }
});

test("S3-E2E-06 every page has a Back link to its parent: mastery → course → courses, also after a reload", async () => {
  await page.goto(masteryUrl);
  // reload once the page has loaded (a reload during session restore replays the rotated refresh token: see report)
  await expect(page.getByRole("heading", { level: 1, name: "Mastery" })).toBeVisible();
  await page.reload(); // no browser history needed: the target is the logical parent
  await page.getByRole("link", { name: `Back to ${COURSE}` }).click();
  await expect(page).toHaveURL(masteryUrl.replace(/\/mastery$/, ""));
  await page.getByTestId("back-link").focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/#courses$/);
});
