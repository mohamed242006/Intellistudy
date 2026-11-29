/**
 * Sprint 3: the mastery dashboard (states A-D), "Why this score?", the practice panel over the backend plan, and the
 * personalized-quiz markers. Every number on screen must come from the scripted backend; nothing is invented.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { planQuery } from "@/features/mastery/api";
import { MasteryPage, buildHref } from "@/features/mastery/components/MasteryPage";
import { dashboardState, orderTopics, points } from "@/features/mastery/model";
import { QuizPage } from "@/features/quiz/components/QuizPage";
import type { CourseMasteryOut, PracticePlanOut, TopicMasteryOut } from "@/lib/api/types";
import { tokenStore } from "@/lib/auth/token-store";
import { renderPage, signedInBackend } from "../helpers/app";
import { COURSE_ID, course, doc, page } from "../helpers/data";
import { QUIZ_ID, quiz } from "../helpers/f2-data";
import { json, problem } from "../helpers/fake-backend";
import { nav } from "../helpers/navigation";

vi.mock("next/navigation", async () => (await import("../helpers/navigation")).navigationMock());
vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode; scroll?: boolean }) => {
    const attributes: Record<string, unknown> = { ...rest };
    delete attributes.scroll;
    return (
      <a href={href} {...attributes}>
        {children}
      </a>
    );
  },
}));

beforeEach(() => tokenStore.clear());

const DOC = "33333333-3333-4333-8333-000000000001";
const tid = (n: number) => `44444444-4444-4444-8444-${String(n).padStart(12, "0")}`;

function topic(n: number, overrides: Partial<TopicMasteryOut> = {}): TopicMasteryOut {
  return {
    topic_id: tid(n), name: `Topic ${n}`, status: "insufficient_evidence", score: null, confidence: null, evidence_count: 1,
    distinct_questions: 1, minimum_questions: 3, earned_points: 1, possible_points: 1, weighted_earned: 1, weighted_possible: 1,
    weighted_accuracy: null, recent_accuracy: null, consistency: null, freshness: null, trend: "insufficient_evidence",
    attempt_count: 1, quiz_count: 1, question_count: 2, last_practiced_at: "2026-11-28T10:00:00Z",
    contributions: { accuracy: null, recency: null, stability: null }, ...overrides,
  };
}

function measured(n: number, score: number, status: TopicMasteryOut["status"], overrides: Partial<TopicMasteryOut> = {}) {
  const a = score / 100;
  return topic(n, {
    status, score, confidence: "low", distinct_questions: 4, evidence_count: 4, weighted_accuracy: a, recent_accuracy: a,
    contributions: { accuracy: 0.6 * a, recency: 0.2 * a, stability: 0.2 * a }, trend: "stable", ...overrides,
  });
}

function mastery(topics: TopicMasteryOut[], overrides: Partial<CourseMasteryOut> = {}): CourseMasteryOut {
  const m = topics.filter((t) => t.score !== null).length;
  return {
    course_id: COURSE_ID, scoring_model_version: "mastery_v1", computed_at: "2026-11-29T10:00:00Z", formative_only: true,
    score: null, score_reason: topics.length ? "not_enough_topics" : "no_topics", confidence: "low",
    coverage: topics.length ? m / topics.length : 0, total_topics: topics.length, measured_topics: m,
    insufficient_evidence_topics: topics.length - m, latest_evidence_at: topics.length ? "2026-11-28T10:00:00Z" : null,
    strongest_topics: [], needs_review_topics: topics.filter((t) => t.status === "needs_review").map((t) => t.topic_id), topics, ...overrides,
  };
}

function plan(overrides: Partial<PracticePlanOut> = {}): PracticePlanOut {
  return {
    course_id: COURSE_ID, enabled: false, eligible: false, reason: "insufficient_evidence", message: "server sentence",
    strategy_version: "personalized_practice_v1", scoring_model_version: "mastery_v1", formative_only: true, mode: "balanced",
    question_count: 10, question_types: ["mcq", "true_false"], allocations: [], topics: [], document_ids: [], ...overrides,
  };
}

const SPARSE = Array.from({ length: 9 }, (_, i) => topic(i + 1, { distinct_questions: i % 3 === 0 ? 2 : 1 }));
const MEASURED = [measured(1, 45, "needs_review"), measured(2, 72, "developing"), topic(3, { distinct_questions: 2 })];
const PREVIEW = plan({
  reason: "decision_not_enabled", allocations: [
    { topic_id: tid(1), name: "Topic 1", questions: 6, reason: "needs_review", score: 45, confidence: "low", evidence_count: 4, document_ids: [DOC] },
    { topic_id: tid(2), name: "Topic 2", questions: 4, reason: "developing", score: 72, confidence: "low", evidence_count: 4, document_ids: [DOC] },
  ],
  topics: [{ topic_id: tid(3), name: "Topic 3", eligible: false, reason: "insufficient_evidence", score: null, confidence: null, distinct_questions: 2, minimum_questions: 3, evidence_count: 2, last_practiced_at: null, document_ids: [DOC] }],
});

function backend(m: CourseMasteryOut | (() => Response), p: PracticePlanOut = plan()) {
  return signedInBackend()
    .on(`GET /courses/${COURSE_ID}`, () => json(200, course()))
    .on(`GET /courses/${COURSE_ID}/mastery`, typeof m === "function" ? m : () => json(200, m))
    .on(`GET /courses/${COURSE_ID}/practice/plan`, () => json(200, p));
}

const open = () => renderPage(<MasteryPage courseId={COURSE_ID} />, { shell: "rail", path: `/courses/${COURSE_ID}/mastery` });

describe("S3 mastery view rules", () => {
  it("S3-FE-01 picks state A, B or C from the backend counts only", () => {
    expect(dashboardState(mastery([]))).toBe("no_evidence");
    expect(dashboardState(mastery([topic(1, { evidence_count: 0, distinct_questions: 0 })]))).toBe("no_evidence");
    expect(dashboardState(mastery(SPARSE))).toBe("insufficient");
    expect(dashboardState(mastery(MEASURED))).toBe("measured");
  });

  it("S3-FE-02 orders measured topics weakest first and the rest closest to measurement first", () => {
    const { measured: m, building } = orderTopics([measured(5, 90, "strong"), measured(6, 30, "needs_review"), measured(7, 70, "developing"), topic(8, { distinct_questions: 1 }), topic(9, { distinct_questions: 2 })]);
    expect(m.map((t) => t.score)).toEqual([30, 70, 90]);
    expect(building.map((t) => t.distinct_questions)).toEqual([2, 1]);
    expect(points(0.27)).toBe(27);
    expect(points(null)).toBeNull();
  });

  it("S3-FE-03 sends lists as repeated query parameters and links Build evidence to the topic's file", () => {
    expect(planQuery({ question_count: 5, mode: "focused", question_types: ["mcq"], topic_ids: ["a", "b"] })).toBe("?question_count=5&mode=focused&question_types=mcq&topic_ids=a&topic_ids=b");
    expect(buildHref("/courses/c", [DOC])).toBe(`/courses/c/quizzes?document=${DOC}`);
    expect(buildHref("/courses/c", [])).toBe("/courses/c/quizzes");
  });
});

describe("S3 mastery dashboard", () => {
  it("S3-FE-04 state A: no evidence shows how to start and no score, chart or percentage", async () => {
    backend(mastery([]), plan({ reason: "no_evidence" }));
    open();
    expect(await screen.findByRole("heading", { name: "No evidence yet" })).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: "Take a quiz" })[0]).toHaveAttribute("href", `/courses/${COURSE_ID}/quizzes`);
    expect(document.body.textContent).not.toMatch(/\/ 100|\d+%|out of 100/);
    expect(screen.queryByRole("button", { name: /Generate personalized/ })).toBeNull();
  });

  it("S3-FE-05 state B: the sparse course shows 9 known topics, 0 measured, no course score and honest progress", async () => {
    backend(mastery(SPARSE), plan({ reason: "insufficient_evidence" }));
    open();
    const coverage = await screen.findByTestId("course-coverage");
    expect(coverage).toHaveTextContent("0 of 9 topics measured");
    expect(screen.getByTestId("course-score")).toHaveTextContent("No course score yet");
    expect(screen.getByTestId("course-score")).toHaveTextContent("at least 3 measured topics");
    expect(screen.getAllByTestId("topic-row")).toHaveLength(9);
    expect(screen.getAllByText("2 of 3 different questions")).toHaveLength(3);
    expect(screen.getAllByText("1 of 3 different questions")).toHaveLength(6);
    expect(document.body.textContent).not.toMatch(/\/ 100|out of 100/); // no score anywhere
    const practice = await screen.findByTestId("practice-plan");
    expect(practice).toHaveAttribute("data-reason", "insufficient_evidence");
    expect(practice).toHaveTextContent("Answer at least 3 different questions");
    expect(screen.queryByRole("button", { name: /Generate personalized/ })).toBeNull(); // no dead button
    expect(screen.getByRole("link", { name: "Take a normal quiz" })).toHaveAttribute("href", `/courses/${COURSE_ID}/quizzes`);
  });

  it("S3-FE-06 state C/D: measured topics show score, confidence and trend; coverage stays separate from the score", async () => {
    backend(mastery(MEASURED), PREVIEW);
    open();
    const rows = await screen.findAllByTestId("topic-row");
    expect(rows[0]).toHaveTextContent("Topic 1");
    expect(rows[0]).toHaveTextContent("Needs review"); // status in text, not colour only
    expect(rows[0]).toHaveTextContent("45 / 100");
    expect(rows[0]).toHaveTextContent("Low confidence");
    expect(rows[0]).toHaveTextContent("Stable");
    expect(rows[2]).toHaveTextContent("2 of 3 different questions");
    expect(screen.getByTestId("course-coverage")).toHaveTextContent("2 of 3 topics measured");
    expect(screen.getByTestId("course-score")).toHaveTextContent("No course score yet"); // 2 measured < 3
  });

  it("S3-FE-07 shows the course score only when the backend gives one", async () => {
    const topics = [measured(1, 45, "needs_review"), measured(2, 72, "developing"), measured(3, 85, "strong")];
    backend(mastery(topics, { score: 67, score_reason: null, confidence: "medium", strongest_topics: [tid(3)] }), PREVIEW);
    open();
    const score = await screen.findByTestId("course-score");
    expect(score).toHaveTextContent("67");
    expect(score).toHaveTextContent("Medium confidence");
    expect(screen.getByTestId("course-coverage")).toHaveTextContent("3 of 3 topics measured");
    expect(screen.getByText("Topic 3", { selector: "dd" })).toBeInTheDocument(); // strongest: the name, never the id
    expect(document.body.textContent).not.toMatch(/[0-9a-f]{8}-[0-9a-f]{4}-/);
  });

  it("S3-FE-08 Why this score? shows the backend's parts and evidence, and returns focus", async () => {
    const b = backend(mastery(MEASURED), PREVIEW).on(`GET /courses/${COURSE_ID}/mastery/topics/${tid(1)}`, () =>
      json(200, {
        course_id: COURSE_ID, scoring_model_version: "mastery_v1", computed_at: "2026-11-29T10:00:00Z", formative_only: true,
        topic: MEASURED[0], limit: 10, offset: 0, items_total: 12,
        items: [{ attempt_id: "a1", quiz_id: QUIZ_ID, question_id: "q1", question_type: "mcq", difficulty: "hard", observed_at: "2026-11-28T10:00:00Z", earned_points: 0, possible_points: 1, difficulty_weight: 1.2, repeat: true, repeat_weight: 0.5 }],
      }),
    );
    open();
    const user = userEvent.setup();
    const why = (await screen.findAllByRole("button", { name: "Why this score?" }))[0]!;
    await user.click(why);
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("60% accuracy + 20% recent accuracy + 20% stable accuracy");
    expect(within(dialog).getAllByRole("row").map((r) => r.textContent)).toEqual(expect.arrayContaining([expect.stringMatching(/^Accuracy.*60%45%27$/)]));
    expect(await within(dialog).findByText("Incorrect")).toBeInTheDocument();
    expect(dialog).toHaveTextContent("Repeat (half weight)");
    expect(dialog).toHaveTextContent("Showing the latest 1 of 12.");
    expect(b.calls.find((c) => c.path.endsWith(`/topics/${tid(1)}`))!.search).toBe("?limit=10&offset=0");
    await user.click(within(dialog).getAllByRole("button", { name: "Close" }).at(-1)!);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(why).toHaveFocus();
  });

  it("S3-FE-09 while T-7 is not accepted: a preview with reasons, no generate button, Build evidence on the topic's file", async () => {
    backend(mastery(MEASURED), PREVIEW);
    open();
    const preview = await screen.findByTestId("practice-plan");
    expect(preview).toHaveAttribute("data-reason", "decision_not_enabled");
    expect(preview).toHaveTextContent("Preview only");
    expect(preview).toHaveTextContent("team decision T-7");
    expect(preview).toHaveTextContent("Needs review: score 45");
    expect(preview).toHaveTextContent("6 questions");
    expect(screen.queryByRole("button", { name: /Generate personalized/ })).toBeNull();
    await waitFor(() => expect(screen.getByRole("link", { name: "Build evidence" })).toHaveAttribute("href", `/courses/${COURSE_ID}/quizzes?document=${DOC}`));
    expect(screen.getByTestId("recommendations")).toHaveTextContent("Review: Topic 1.");
    expect(document.body.textContent).not.toMatch(/[0-9a-f]{8}-[0-9a-f]{4}-/); // ids never reach the screen
    expect(screen.getByTestId("recommendations")).toHaveTextContent("Topic 3: 1 more different question to measure it.");
  });

  it("S3-FE-10 the focus control asks the backend again; the client never computes the plan", async () => {
    const b = backend(mastery(MEASURED), PREVIEW);
    open();
    const user = userEvent.setup();
    await screen.findByTestId("practice-plan");
    await user.click(screen.getByRole("radio", { name: "Focused" }));
    await waitFor(() => expect(b.calls.some((c) => c.path.endsWith("/practice/plan") && c.search?.includes("mode=focused") && c.search.includes(`topic_ids=${tid(1)}`))).toBe(true));
    await user.selectOptions(screen.getByLabelText("Questions"), "5");
    await waitFor(() => expect(b.calls.some((c) => c.search?.includes("question_count=5"))).toBe(true));
  });

  it("S3-FE-11 enabled and eligible: one POST with the chosen options, then the new quiz opens", async () => {
    const created = quiz({ status: "generating", generation_mode: "personalized" });
    const b = backend(mastery(MEASURED), { ...PREVIEW, enabled: true, eligible: true, reason: "eligible" })
      .on(`POST /courses/${COURSE_ID}/quizzes/personalized`, () => json(202, { quiz: created, plan: { ...PREVIEW, enabled: true, eligible: true, reason: "eligible" } }));
    open();
    const user = userEvent.setup();
    const button = await screen.findByRole("button", { name: "Generate personalized practice" });
    await user.click(button);
    await waitFor(() => expect(nav.push).toHaveBeenCalledWith(`/quizzes/${QUIZ_ID}`));
    const posts = b.calls.filter((c) => c.method === "POST" && c.path.endsWith("/quizzes/personalized"));
    expect(posts).toHaveLength(1);
    expect(posts[0]!.body).toEqual({ question_count: 10, question_types: ["mcq", "true_false"], mode: "balanced", topic_ids: [], document_ids: [] });
  });

  it("S3-FE-12 a refused POST shows the reason in the app's own words, never the problem body", async () => {
    backend(mastery(MEASURED), { ...PREVIEW, enabled: true, eligible: true, reason: "eligible" })
      .on(`POST /courses/${COURSE_ID}/quizzes/personalized`, () => problem(409, "too_few_topics", "<b>server detail</b>"));
    open();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Generate personalized practice" }));
    expect(await screen.findByText(/needs at least 2 measured topics/)).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("server detail");
  });

  it("S3-FE-13 a failed load offers Try again; a foreign or missing course is the generic not found", async () => {
    let fail = true;
    backend(() => (fail ? problem(500, "internal_error") : json(200, mastery(SPARSE))));
    open();
    const user = userEvent.setup();
    expect(await screen.findByText("Mastery could not be loaded")).toBeInTheDocument();
    fail = false;
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByTestId("course-coverage")).toHaveTextContent("0 of 9 topics measured");
  });

  it("S3-FE-14 not found never names the resource", async () => {
    signedInBackend()
      .on(`GET /courses/${COURSE_ID}`, () => problem(404, "not_found"))
      .on(`GET /courses/${COURSE_ID}/mastery`, () => problem(404, "not_found"))
      .on(`GET /courses/${COURSE_ID}/practice/plan`, () => problem(404, "not_found"));
    open();
    expect(await screen.findByRole("heading", { name: "Not found" })).toBeInTheDocument();
  });

  it("S3-FE-15 a loading skeleton is announced as busy", async () => {
    backend(() => new Promise<Response>(() => {}) as unknown as Response);
    open();
    expect(await screen.findByRole("status", { name: "Loading mastery" })).toHaveAttribute("aria-busy", "true");
  });
});

describe("S3 personalized quiz markers", () => {
  const quizBackend = (q: ReturnType<typeof quiz>) =>
    signedInBackend()
      .on(`GET /quizzes/${QUIZ_ID}`, () => json(200, q))
      .on(`GET /courses/${COURSE_ID}`, () => json(200, course()))
      .on(`GET /courses/${COURSE_ID}/documents`, () => json(200, page([doc({ id: DOC })], 100)))
      .on(`GET /quizzes/${QUIZ_ID}/attempts`, () => json(200, page([])));

  it("S3-FE-16 a personalized quiz names itself, its targeted topics and links back; a normal quiz does not", async () => {
    quizBackend(quiz({ generation_mode: "personalized", practice_plan: { strategy_version: "personalized_practice_v1", scoring_model_version: "mastery_v1", mode: "balanced", question_count: 10, question_types: ["mcq"], planned_at: "2026-11-29T10:00:00Z", document_ids: [DOC], generated: null, allocations: PREVIEW.allocations } }));
    const view = renderPage(<QuizPage quizId={QUIZ_ID} />, { shell: "rail", path: `/quizzes/${QUIZ_ID}` });
    const note = await screen.findByTestId("personalized-note");
    expect(note).toHaveTextContent("Personalized practice");
    expect(note).toHaveTextContent("Targeted topics: Topic 1, Topic 2");
    expect(within(note).getByRole("link", { name: "Back to mastery" })).toHaveAttribute("href", `/courses/${COURSE_ID}/mastery`);
    view.unmount();
    quizBackend(quiz());
    renderPage(<QuizPage quizId={QUIZ_ID} />, { shell: "rail", path: `/quizzes/${QUIZ_ID}` });
    expect(await screen.findByRole("heading", { level: 1 })).toBeInTheDocument();
    expect(screen.queryByTestId("personalized-note")).toBeNull();
  });
});
