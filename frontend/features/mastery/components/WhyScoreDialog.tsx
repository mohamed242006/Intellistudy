"use client";

import { Button } from "@/design-system/components/Button";
import { Modal } from "@/design-system/components/Modal";
import { Notice } from "@/design-system/components/Notice";
import type { EvidenceOut, TopicMasteryOut } from "@/lib/api/types";
import { relativeTime } from "@/lib/format/format";
import { useNow } from "@/lib/format/use-now";
import { useTopicMastery } from "../hooks";
import { isMeasured, percent, points } from "../model";
import { MASTERY, WHY } from "../strings";

/** mastery_v1 weights (docs/MASTERY_MODEL.md section 6); shown, never used to compute anything client side. */
const WEIGHTS = { accuracy: 0.6, recency: 0.2, stability: 0.2 } as const;

/**
 * "Why this score?": the backend's own parts of the score (each already weighted), confidence and trend rules, and the
 * latest graded answers. For a topic without a score it says how much evidence is missing instead.
 */
export function WhyScoreDialog({ courseId, topic, onClose }: { courseId: string; topic: TopicMasteryOut | null; onClose: () => void }) {
  const detail = useTopicMastery(courseId, topic?.topic_id ?? null);
  const now = useNow();
  if (!topic) return <Modal open={false} title="" onClose={onClose} />;
  const measured = isMeasured(topic);
  const t = detail.data?.topic ?? topic;
  return (
    <Modal
      open
      title={measured ? MASTERY.whyTitle(topic.name) : MASTERY.whyNoScoreTitle(topic.name)}
      onClose={onClose}
      closeLabel={MASTERY.close}
      footer={
        <Button variant="secondary" onClick={onClose}>
          {MASTERY.close}
        </Button>
      }
    >
      <div className="flex flex-col gap-4 text-body-sm">
        {measured ? (
          <>
            <p className="text-fg-secondary">{WHY.formula}</p>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[300px] text-left">
                <thead className="text-caption-strong text-fg-secondary">
                  <tr>
                    <th scope="col" className="py-1 pr-2">{WHY.component}</th>
                    <th scope="col" className="py-1 pr-2">{WHY.weight}</th>
                    <th scope="col" className="py-1 pr-2">{WHY.value}</th>
                    <th scope="col" className="py-1">{WHY.points}</th>
                  </tr>
                </thead>
                <tbody>
                  <Part label={WHY.accuracy} hint={WHY.accuracyHint} weight={WEIGHTS.accuracy} value={t.weighted_accuracy} pts={t.contributions.accuracy} />
                  <Part label={WHY.recency} hint={WHY.recencyHint} weight={WEIGHTS.recency} value={t.recent_accuracy} pts={t.contributions.recency} />
                  <Part
                    label={WHY.stability}
                    hint={WHY.stabilityHint(t.consistency !== null)}
                    weight={WEIGHTS.stability}
                    value={t.contributions.stability === null ? null : t.contributions.stability / WEIGHTS.stability}
                    pts={t.contributions.stability}
                  />
                  <tr className="border-t border-line text-label">
                    <th scope="row" className="py-2 pr-2" colSpan={3}>
                      {WHY.total}
                    </th>
                    <td className="py-2">{MASTERY.score(t.score!)}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p className="text-fg-secondary">{WHY.confidence(t.distinct_questions)}</p>
            <p className="text-fg-secondary">{MASTERY.trend[t.trend]}</p>
          </>
        ) : (
          <p className="text-fg-secondary">{WHY.insufficient(t.distinct_questions, t.minimum_questions)}</p>
        )}
        <section aria-label={WHY.evidence} className="flex flex-col gap-2">
          <h3 className="text-caption-strong text-fg-secondary">{WHY.evidence.toUpperCase()}</h3>
          {detail.isPending ? <span aria-busy="true" className="motion-pulse h-20 rounded-lg bg-subtle" /> : null}
          {detail.isError ? (
            <div role="alert" className="flex flex-col items-start gap-2">
              <Notice tone="warning" title={WHY.loadFailed} />
              <Button variant="secondary" onClick={() => void detail.refetch()}>
                {MASTERY.tryAgain}
              </Button>
            </div>
          ) : null}
          {detail.data && detail.data.items.length === 0 ? <p className="text-fg-secondary">{WHY.noEvidence}</p> : null}
          {detail.data && detail.data.items.length ? (
            <>
              <ul className="flex flex-col gap-1">
                {detail.data.items.map((item, i) => (
                  <EvidenceRow key={`${item.attempt_id}-${item.question_id}-${i}`} item={item} now={now} />
                ))}
              </ul>
              {detail.data.items_total > detail.data.items.length ? (
                <p className="text-caption text-fg-secondary">{WHY.evidenceShown(detail.data.items.length, detail.data.items_total)}</p>
              ) : null}
            </>
          ) : null}
        </section>
        <p className="text-caption text-fg-secondary">{MASTERY.model(detail.data?.scoring_model_version ?? "mastery_v1")}</p>
      </div>
    </Modal>
  );
}

function Part({ label, hint, weight, value, pts }: { label: string; hint: string; weight: number; value: number | null; pts: number | null }) {
  const v = percent(value);
  const p = points(pts);
  return (
    <tr className="align-top">
      <th scope="row" className="py-1 pr-2 font-normal">
        <span className="text-label text-fg">{label}</span>
        <span className="block text-caption text-fg-secondary">{hint}</span>
      </th>
      <td className="py-1 pr-2">{Math.round(weight * 100)}%</td>
      <td className="py-1 pr-2">{v === null ? "–" : `${v}%`}</td>
      <td className="py-1">{p === null ? "–" : p}</td>
    </tr>
  );
}

function EvidenceRow({ item, now }: { item: EvidenceOut; now: Date }) {
  const correct = item.earned_points >= item.possible_points && item.possible_points > 0;
  const none = item.earned_points <= 0;
  const outcome = correct ? WHY.correct : none ? WHY.incorrect : WHY.partial(item.earned_points, item.possible_points);
  return (
    <li className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 rounded-md bg-subtle px-3 py-2">
      <span className={`text-label ${correct ? "text-success-fg" : none ? "text-danger-fg" : "text-fg"}`}>{outcome}</span>
      <span className="text-caption text-fg-secondary">
        {[WHY.type[item.question_type] ?? item.question_type, WHY.difficulty(item.difficulty), item.repeat ? WHY.repeat : null, relativeTime(item.observed_at, now)]
          .filter(Boolean)
          .join(" · ")}
      </span>
    </li>
  );
}
