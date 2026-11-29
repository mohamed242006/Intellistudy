"use client";

import { useRouter } from "next/navigation";
import { useEffect, useId, useMemo, useState } from "react";
import { Button, ButtonLink } from "@/design-system/components/Button";
import { Notice } from "@/design-system/components/Notice";
import { Tag } from "@/design-system/components/Tag";
import { quizError } from "@/features/quiz/messages";
import { ApiError } from "@/lib/api/errors";
import type { CourseMasteryOut, PracticePlanOut } from "@/lib/api/types";
import type { PlanParams, PracticeMode } from "../api";
import { useCreatePersonalizedQuiz, usePracticePlan } from "../hooks";
import { orderTopics, topicNames } from "../model";
import { MASTERY, PRACTICE } from "../strings";

const COUNTS = [5, 10, 15, 20] as const;
const MODES: PracticeMode[] = ["balanced", "weakest", "focused"];

/**
 * Practice: generic recommendations from the mastery read model, then the backend's personalized_practice_v1 plan.
 * Eligibility, topics and question counts all come from GET /practice/plan; the generate button exists only when the
 * backend says the plan is enabled and eligible (no dead button while T-7 keeps the capability off).
 */
export function PracticePanel({ courseId, base, mastery, onTopicDocuments }: {
  courseId: string;
  base: string;
  mastery: CourseMasteryOut;
  onTopicDocuments: (map: Record<string, string[]>) => void;
}) {
  const router = useRouter();
  const ids = { mode: useId(), count: useId(), topic: useId() };
  const { measured, building } = useMemo(() => orderTopics(mastery.topics), [mastery.topics]);
  const review = topicNames(mastery.needs_review_topics, mastery.topics);
  const [mode, setMode] = useState<PracticeMode>("balanced");
  const [count, setCount] = useState<number>(10);
  const [focus, setFocus] = useState<string>("");
  const focusId = mode === "focused" ? focus || measured[0]?.topic_id || "" : "";
  const params: PlanParams = { question_count: count, mode, question_types: ["mcq", "true_false"], topic_ids: focusId ? [focusId] : [] };
  const plan = usePracticePlan(courseId, params);
  const create = useCreatePersonalizedQuiz(courseId);
  const [failure, setFailure] = useState<string | null>(null);

  useEffect(() => {
    if (plan.data) onTopicDocuments(Object.fromEntries(plan.data.topics.map((t) => [t.topic_id, t.document_ids])));
  }, [plan.data, onTopicDocuments]);

  const generate = () => {
    if (create.isPending) return;
    setFailure(null);
    create.mutate(
      { question_count: count, question_types: ["mcq", "true_false"], mode, topic_ids: params.topic_ids, document_ids: [] },
      {
        onSuccess: ({ quiz }) => router.push(`/quizzes/${encodeURIComponent(quiz.id)}`),
        onError: (error) =>
          setFailure(error instanceof ApiError && PRACTICE.reason[error.code] ? PRACTICE.reason[error.code]! : quizError(error)),
      },
    );
  };

  const data = plan.data;
  const canGenerate = Boolean(data && data.enabled && data.eligible && data.allocations.length);
  return (
    <section aria-labelledby="practice-heading" className="motion-enter-fast flex min-w-0 flex-col gap-4 rounded-xl border border-line bg-surface p-4 shadow-sm sm:p-6">
      <div className="flex flex-col gap-1">
        <h2 id="practice-heading" className="text-h3 text-fg">
          {PRACTICE.title}
        </h2>
        <p className="text-body-sm text-fg-secondary">{PRACTICE.subtitle}</p>
      </div>

      <div className="flex flex-col gap-1">
        <h3 className="text-caption-strong text-fg-secondary">{PRACTICE.recommendations.toUpperCase()}</h3>
        <ul data-testid="recommendations" className="flex list-disc flex-col gap-1 pl-5 text-body-sm text-fg">
          {review.length ? <li className="wrap-anywhere">{PRACTICE.recommendReview(review.join(", "))}</li> : null}
          {building.slice(0, 2).map((t) => (
            <li key={t.topic_id} className="wrap-anywhere">
              {PRACTICE.recommendBuild(t.name, t.distinct_questions, t.minimum_questions)}
            </li>
          ))}
          {!review.length && !building.length ? <li>{PRACTICE.recommendNone}</li> : null}
        </ul>
      </div>

      {measured.length ? (
        <fieldset className="flex flex-col gap-3" disabled={create.isPending}>
          <legend className="sr-only">{PRACTICE.plan}</legend>
          <div role="radiogroup" aria-labelledby={ids.mode} className="flex flex-col gap-2">
            <span id={ids.mode} className="text-label text-fg">
              {PRACTICE.mode}
            </span>
            <div className="grid grid-cols-3 gap-1 rounded-lg bg-subtle p-1">
              {MODES.map((m) => (
                <label key={m} className="flex min-h-11 cursor-pointer items-center justify-center rounded-md px-2 text-label text-fg-secondary has-[:checked]:bg-surface has-[:checked]:text-fg has-[:checked]:shadow-sm has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-[var(--color-focus-ring)] has-[:focus-visible]:outline-solid">
                  <input type="radio" name={ids.mode} value={m} checked={mode === m} onChange={() => setMode(m)} className="sr-only" />
                  {PRACTICE.modes[m]!.label}
                </label>
              ))}
            </div>
            <p className="text-caption text-fg-secondary">{PRACTICE.modes[mode]!.hint}</p>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-1 xl:grid-cols-2">
            <label htmlFor={ids.count} className="flex flex-col gap-1 text-label text-fg">
              {PRACTICE.count}
              <select id={ids.count} value={count} onChange={(e) => setCount(Number(e.target.value))} className="min-h-11 rounded-md border border-line-strong bg-surface px-3 text-body text-fg">
                {COUNTS.map((n) => (
                  <option key={n} value={n}>
                    {n}
                  </option>
                ))}
              </select>
            </label>
            {mode === "focused" ? (
              <label htmlFor={ids.topic} className="flex min-w-0 flex-col gap-1 text-label text-fg">
                {PRACTICE.topic}
                <select id={ids.topic} value={focusId} onChange={(e) => setFocus(e.target.value)} className="min-h-11 w-full min-w-0 rounded-md border border-line-strong bg-surface px-3 text-body text-fg">
                  {measured.map((t) => (
                    <option key={t.topic_id} value={t.topic_id}>
                      {t.name}
                    </option>
                  ))}
                </select>
              </label>
            ) : null}
          </div>
        </fieldset>
      ) : null}

      <PlanView plan={data} loading={plan.isPending} failed={plan.isError && !data} onRetry={() => void plan.refetch()} />

      {failure ? <Notice tone="warning" title={failure} /> : null}
      {canGenerate ? (
        <Button onClick={generate} loading={create.isPending} fullWidth>
          {create.isPending ? PRACTICE.generating : PRACTICE.generate}
        </Button>
      ) : null}
      <p className="text-caption text-fg-secondary">{PRACTICE.separate}</p>
      <ButtonLink href={`${base}/quizzes`} variant={canGenerate ? "ghost" : "secondary"} fullWidth>
        {PRACTICE.normalQuiz}
      </ButtonLink>
    </section>
  );
}

function PlanView({ plan, loading, failed, onRetry }: { plan: PracticePlanOut | undefined; loading: boolean; failed: boolean; onRetry: () => void }) {
  if (loading) return <span aria-busy="true" role="status" aria-label={PRACTICE.loading} className="motion-pulse h-24 rounded-lg bg-subtle" />;
  if (failed || !plan) {
    return (
      <div role="alert" className="flex flex-col items-start gap-2">
        <Notice tone="warning" title={PRACTICE.loadFailed} />
        <Button variant="secondary" onClick={onRetry}>
          {MASTERY.tryAgain}
        </Button>
      </div>
    );
  }
  const preview = plan.reason === "decision_not_enabled";
  return (
    <div data-testid="practice-plan" data-reason={plan.reason} className="flex flex-col gap-3">
      <Notice tone="info" title={preview ? PRACTICE.notEnabledTitle : PRACTICE.plan} body={PRACTICE.reason[plan.reason] ?? plan.message} />
      {plan.allocations.length ? (
        <ul aria-label={PRACTICE.plan} className="flex flex-col gap-2">
          {plan.allocations.map((a) => (
            <li key={a.topic_id} className="flex min-w-0 items-start justify-between gap-3 rounded-lg border border-line px-3 py-2">
              <span className="flex min-w-0 flex-col gap-0.5">
                <span className="text-label wrap-anywhere text-fg">{a.name}</span>
                <span className="text-caption text-fg-secondary">{(PRACTICE.why[a.reason] ?? (() => a.reason))(a.score)}</span>
              </span>
              <Tag tone="neutral">{PRACTICE.questions(a.questions)}</Tag>
            </li>
          ))}
        </ul>
      ) : null}
      <p className="text-caption text-fg-secondary">
        {PRACTICE.strategy(plan.strategy_version)} · {MASTERY.model(plan.scoring_model_version)}
      </p>
    </div>
  );
}
