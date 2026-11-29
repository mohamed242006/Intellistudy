import Link from "next/link";
import { Tag } from "@/design-system/components/Tag";
import type { QuizOut } from "@/lib/api/types";
import { PERSONALIZED } from "../strings";

type QuizLike = Pick<QuizOut, "course_id" | "generation_mode" | "practice_plan">;

export const isPersonalized = (quiz: QuizLike | undefined | null): boolean => quiz?.generation_mode === "personalized";

/** A personalized quiz names itself and the topics its stored plan targeted; normal quizzes show nothing. */
export function PersonalizedNote({ quiz }: { quiz: QuizLike }) {
  if (!isPersonalized(quiz)) return null;
  const topics = quiz.practice_plan?.allocations.map((a) => a.name) ?? [];
  return (
    <div data-testid="personalized-note" className="flex min-w-0 flex-col gap-1">
      <span className="flex flex-wrap items-center gap-2">
        <Tag tone="accent">{PERSONALIZED.badge}</Tag>
        <Link href={`/courses/${encodeURIComponent(quiz.course_id)}/mastery`} className="min-h-11 content-center rounded-md px-1 text-label text-fg-link hover:underline">
          {PERSONALIZED.backToMastery}
        </Link>
      </span>
      {topics.length ? (
        <p className="text-body-sm wrap-anywhere text-fg-secondary">
          {PERSONALIZED.targets}: {topics.join(", ")}
        </p>
      ) : null}
    </div>
  );
}

/** Review: every submitted attempt is new evidence; say so and link to the dashboard (no number is promised). */
export function MasteryUpdateNote({ courseId }: { courseId: string }) {
  return (
    <p data-testid="mastery-update" className="text-body-sm text-fg-secondary">
      {PERSONALIZED.updateNotice}{" "}
      <Link href={`/courses/${encodeURIComponent(courseId)}/mastery`} className="text-label text-fg-link hover:underline">
        {PERSONALIZED.seeMastery}
      </Link>
    </p>
  );
}
