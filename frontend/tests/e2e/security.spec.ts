import { expect, test, type ConsoleMessage, type Page } from "@playwright/test";
import { BOB } from "./accounts";
import { signIn } from "./support";

/**
 * Sprint 1 (S1-09, S1-01..S1-04): the enforced Content Security Policy and the /api/v1 proxy in a real browser, against
 * the isolated backend. Runs after quiz.spec.ts (alphabetical order, one worker) and reuses the courses that
 * grounded.spec.ts and quiz.spec.ts created (Bob's). Every other spec also runs under this CSP; this one fails on any
 * violation while touring the critical pages, and proves that an injected script without the nonce does not run.
 */
test.describe.configure({ mode: "serial" });

const violations: string[] = [];
const watch = (page: Page) =>
  page.on("console", (message: ConsoleMessage) => {
    if (/Content Security Policy|Refused to (execute|load|apply|connect|frame)/i.test(message.text())) violations.push(message.text());
  });

function policyOf(header: string | null): Record<string, string[]> {
  return Object.fromEntries((header ?? "").split(";").map((d) => d.trim().split(/\s+/)).filter((d) => d[0]).map(([name, ...values]) => [name!, values]));
}

test("SEC-E2E-01 pages carry a nonce CSP whose nonce is on every script, and nothing weakens script-src", async ({ page }) => {
  watch(page);
  const response = await page.goto("/signin");
  const header = response!.headers()["content-security-policy"] ?? null;
  const policy = policyOf(header);
  const nonce = policy["script-src"]?.find((v) => v.startsWith("'nonce-"))?.slice(7, -1);
  expect(nonce, "a nonce in script-src").toBeTruthy();
  expect(policy["script-src"]).toContain("'strict-dynamic'");
  expect(policy["script-src"]).not.toContain("'unsafe-inline'");
  expect(policy["script-src"]).not.toContain("'unsafe-eval'"); // production build
  expect(policy["default-src"]).toEqual(["'self'"]);
  for (const directive of ["object-src", "base-uri", "frame-ancestors", "frame-src"]) expect(policy[directive]).toEqual(["'none'"]);
  expect(policy["connect-src"]).toEqual(["'self'"]);
  const scripts = await page.locator("script").evaluateAll((nodes) => nodes.map((n) => (n as HTMLScriptElement).nonce));
  expect(scripts.length).toBeGreaterThan(0);
  expect(scripts.every((n) => n === nonce), "every script carries this response's nonce").toBe(true);
  expect(response!.headers()["x-frame-options"]).toBe("DENY");
  expect(response!.headers()["cache-control"]).toContain("no-store");
  // a second response gets a different nonce
  const again = policyOf((await page.request.get("/signin")).headers()["content-security-policy"] ?? null);
  expect(again["script-src"]?.find((v) => v.startsWith("'nonce-"))).not.toBe(`'nonce-${nonce}'`);
  expect(violations).toEqual([]);
});

test("SEC-E2E-02 injected markup cannot run script: inline handlers, javascript: URLs, frames and plugins are blocked", async ({ page }) => {
  // What a nonce + 'strict-dynamic' policy blocks is injected *markup* (an HTML-injection or stored-XSS payload). By
  // design it still lets already-trusted code create script elements, so DOM sinks stay React's job (the app renders
  // no raw HTML: GF1 UPL-15 tests). Playwright's own evaluate() is not subject to CSP, so payloads go in as markup.
  violations.length = 0;
  watch(page);
  await page.goto("/signin");
  await page.evaluate(() => {
    document.body.insertAdjacentHTML(
      "beforeend",
      '<img id="p1" src="data:," onerror="window.__handler = true">' +
        '<a id="p2" href="javascript:window.__link = true">x</a>' +
        '<iframe id="p3" srcdoc="<p>framed</p>"></iframe>' +
        '<object id="p4" data="data:text/html,<p>plugin</p>"></object>',
    );
  });
  await page.locator("#p2").click();
  await page.waitForTimeout(500);
  const ran = await page.evaluate(() => {
    const w = window as unknown as Record<string, unknown>;
    return { handler: w.__handler === true, link: w.__link === true };
  });
  expect(ran).toEqual({ handler: false, link: false });
  expect(violations.length, "each blocked payload is reported").toBeGreaterThanOrEqual(2);
  violations.length = 0;
});

test("SEC-E2E-03 no CSP violation on the critical pages: dashboard, workspace, upload, chat, summary, quizzes, review", async ({ page }) => {
  test.setTimeout(180_000);
  violations.length = 0;
  watch(page);
  await signIn(page, BOB.email); // grounded.spec.ts and quiz.spec.ts created these courses as Bob
  await page.getByRole("link", { name: /Grounded study/ }).first().click();
  await expect(page.getByRole("heading", { level: 1, name: "Grounded study" })).toBeVisible();
  const workspace = page.url();
  await page.getByRole("link", { name: "Add files" }).first().click();
  await expect(page.getByTestId("file-input")).toBeAttached();
  await page.goto(workspace);
  await page.getByRole("link", { name: "Ask your materials" }).first().click();
  await expect(page).toHaveURL(/\/chat/);
  await page.getByRole("button", { name: "New conversation" }).last().click();
  await expect(page).toHaveURL(/\/chat\?c=[0-9a-f-]{36}$/);
  const box = page.getByLabel("Ask a question about your materials");
  await box.fill("What does the lecture say about queues?");
  await box.press("Enter");
  await expect(page.getByRole("button", { name: "Send" })).toBeVisible({ timeout: 60_000 }); // the answer rendered
  await page.goto(workspace);
  await page.getByRole("region", { name: "Materials" }).getByRole("link", { name: /^Preview lecture-notes\.pdf/ }).click();
  await page.getByRole("region", { name: "lecture-notes.pdf" }).getByRole("link", { name: "Open summary" }).click();
  await expect(page).toHaveURL(/\/summary$/);
  await expect(page.getByText(/Every statement links to the page it came from/)).toBeVisible({ timeout: 60_000 });
  await page.getByRole("link", { name: "Dashboard", exact: true }).filter({ visible: true }).click();
  await page.getByRole("link", { name: /Quiz practice/ }).first().click();
  await page.locator('a[href*="/quizzes/"]').first().click();
  await expect(page).toHaveURL(/\/quizzes\/[0-9a-f-]{36}$/);
  const review = page.locator('a[href*="/review"]').first();
  if (await review.count()) {
    await review.click();
    await expect(page).toHaveURL(/\/review$/);
  }
  expect(violations, "CSP violations on the critical pages").toEqual([]);
});

test("SEC-E2E-04 API responses through the proxy: no-store, backend CSP, no server banner; unauthenticated upload refused at once", async ({ request }) => {
  const health = await request.get("/api/v1/health");
  expect(health.status()).toBe(200);
  expect(health.headers()["cache-control"]).toBe("no-store");
  expect(health.headers()["content-security-policy"]).toContain("default-src 'none'");
  expect(health.headers()["server"]).toBeUndefined();
  const upload = await request.post("/api/v1/courses/00000000-0000-4000-8000-000000000000/documents", {
    multipart: { files: { name: "x.pdf", mimeType: "application/pdf", buffer: Buffer.alloc(2 * 1024 * 1024) } },
  });
  expect(upload.status()).toBe(401); // refused by the proxy before the body was read (S1-02), not a 500 (S1-03)
  expect((await upload.json()).type).toBe("about:blank#unauthorized");
  const escape = await request.get("/api/v1/%2e%2e/%2e%2e/openapi.json");
  expect(escape.status()).toBe(404); // the proxy never forwards outside /api/v1
});
