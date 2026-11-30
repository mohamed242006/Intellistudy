/**
 * "Back to <parent>" on every page with a breadcrumb (2026-11-30). The target is the page's logical parent (the last
 * linked crumb), never browser history, so it is the same after a reload, from a bookmark or in a new tab.
 */
import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { BackLink, Breadcrumb, parentOf } from "@/design-system/compositions/Breadcrumb";
import { MasteryPage } from "@/features/mastery/components/MasteryPage";
import { QuizListPage } from "@/features/quiz/components/QuizListPage";
import { QuizPage } from "@/features/quiz/components/QuizPage";
import { tokenStore } from "@/lib/auth/token-store";
import { renderPage, signedInBackend } from "../helpers/app";
import { COURSE_ID, HOSTILE, course, doc, page } from "../helpers/data";
import { QUIZ_ID, quiz } from "../helpers/f2-data";
import { json } from "../helpers/fake-backend";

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

const back = () => screen.findByTestId("back-link");

describe("BACK-01 the back link follows the breadcrumb's parent", () => {
  it("BACK-01a points at the last linked crumb and names it; it sits outside the breadcrumb trail", () => {
    render(<Breadcrumb items={[{ label: "Courses", href: "/#courses" }, { label: "HPC2", href: "/courses/c1" }, { label: "Quizzes" }]} />);
    const link = screen.getByRole("link", { name: "Back to HPC2" });
    expect(link).toHaveAttribute("href", "/courses/c1");
    expect(within(screen.getByRole("navigation", { name: "Breadcrumb" })).queryByRole("link", { name: /Back to/ })).toBeNull();
  });

  it("BACK-01b no parent, or back={false}: no back link", () => {
    const { unmount } = render(<Breadcrumb items={[{ label: "Home" }]} />);
    expect(screen.queryByTestId("back-link")).toBeNull();
    unmount();
    render(<Breadcrumb back={false} items={[{ label: "Courses", href: "/#courses" }, { label: "HPC2" }]} />);
    expect(screen.queryByTestId("back-link")).toBeNull();
    expect(parentOf([{ label: "a", href: "/a" }, { label: "b" }, { label: "c" }])).toEqual({ label: "a", href: "/a" });
    expect(parentOf([])).toBeNull();
  });

  it("BACK-01c hostile labels stay text", () => {
    for (const label of HOSTILE) {
      const { container, unmount } = render(<BackLink href="/courses/c1" label={label} />);
      expect(screen.getByTestId("back-link")).toHaveTextContent(`Back to ${label}`);
      expect(container.querySelector("script, img, iframe")).toBeNull();
      unmount();
    }
  });
});

describe("BACK-02 pages without a back button before", () => {
  const base = () =>
    signedInBackend()
      .on(`GET /courses/${COURSE_ID}`, () => json(200, course({ name: "HPC2" })))
      .on(`GET /courses/${COURSE_ID}/documents`, () => json(200, page([doc()], 100)))
      .on(`GET /courses/${COURSE_ID}/quizzes`, () => json(200, page([])))
      .on(`GET /quizzes/${QUIZ_ID}`, () => json(200, quiz({ title: "test1" })))
      .on(`GET /quizzes/${QUIZ_ID}/attempts`, () => json(200, page([])));

  it("BACK-02a a quiz goes back to the course's quizzes", async () => {
    base();
    renderPage(<QuizPage quizId={QUIZ_ID} />, { shell: "rail", path: `/quizzes/${QUIZ_ID}` });
    const link = await back();
    expect(link).toHaveAttribute("href", `/courses/${COURSE_ID}/quizzes`);
    expect(link).toHaveTextContent("Back to Quizzes");
  });

  it("BACK-02b the quizzes page goes back to the course", async () => {
    base();
    renderPage(<QuizListPage courseId={COURSE_ID} />, { shell: "rail", path: `/courses/${COURSE_ID}/quizzes` });
    const link = await back();
    expect(link).toHaveAttribute("href", `/courses/${COURSE_ID}`);
    expect(link).toHaveTextContent("Back to HPC2");
  });

  it("BACK-02c mastery goes back to the course", async () => {
    base().on(`GET /courses/${COURSE_ID}/mastery`, () => json(200, {
      course_id: COURSE_ID, scoring_model_version: "mastery_v1", computed_at: "2026-11-30T10:00:00Z", formative_only: true,
      score: null, score_reason: "no_topics", confidence: "low", coverage: 0, total_topics: 0, measured_topics: 0,
      insufficient_evidence_topics: 0, latest_evidence_at: null, strongest_topics: [], needs_review_topics: [], topics: [],
    }));
    renderPage(<MasteryPage courseId={COURSE_ID} />, { shell: "rail", path: `/courses/${COURSE_ID}/mastery` });
    expect(await screen.findByRole("link", { name: "Back to HPC2" })).toHaveAttribute("href", `/courses/${COURSE_ID}`);
  });
});
