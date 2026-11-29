/** Pure view rules for the mastery dashboard: which state to show and in what order. No number is computed here. */
import type { TagTone } from "@/design-system/components/Tag";
import type { CourseMasteryOut, TopicMasteryOut } from "@/lib/api/types";

/** A: nothing graded yet; B: evidence, but no topic measured; C/D: at least one measured topic. */
export type DashboardState = "no_evidence" | "insufficient" | "measured";

export function dashboardState(m: Pick<CourseMasteryOut, "topics" | "measured_topics">): DashboardState {
  if (m.topics.every((t) => t.evidence_count === 0)) return "no_evidence";
  return m.measured_topics === 0 ? "insufficient" : "measured";
}

export const isMeasured = (t: Pick<TopicMasteryOut, "status" | "score">) => t.status !== "insufficient_evidence" && t.score !== null;

const STATUS_ORDER: Record<string, number> = { needs_review: 0, developing: 1, strong: 2 };

/** Measured topics weakest first; the rest closest to being measured first; then by name (stable). */
export function orderTopics(topics: readonly TopicMasteryOut[]): { measured: TopicMasteryOut[]; building: TopicMasteryOut[] } {
  const byName = (a: TopicMasteryOut, b: TopicMasteryOut) => a.name.localeCompare(b.name) || a.topic_id.localeCompare(b.topic_id);
  const measured = topics.filter(isMeasured).sort((a, b) =>
    (STATUS_ORDER[a.status] ?? 3) - (STATUS_ORDER[b.status] ?? 3) || (a.score ?? 0) - (b.score ?? 0) || byName(a, b));
  const building = topics.filter((t) => !isMeasured(t)).sort((a, b) => b.distinct_questions - a.distinct_questions || byName(a, b));
  return { measured, building };
}

export function statusTone(status: string): TagTone {
  return status === "needs_review" ? "warning" : status === "strong" ? "success" : status === "developing" ? "accent" : "neutral";
}

/** Points out of 100 a component adds (`contributions` are fractions of 1, already weighted by mastery_v1). */
export const points = (fraction: number | null | undefined) => (fraction === null || fraction === undefined ? null : Math.round(fraction * 100));

/** A fraction (0..1) as a whole percent, or null when the backend has none. */
export const percent = (fraction: number | null | undefined) => (fraction === null || fraction === undefined ? null : Math.round(fraction * 100));

/** `strongest_topics` and `needs_review_topics` are topic ids (backend order kept); show the topics' names. */
export function topicNames(ids: readonly string[], topics: readonly Pick<TopicMasteryOut, "topic_id" | "name">[]): string[] {
  const names = new Map(topics.map((t) => [t.topic_id, t.name]));
  return ids.map((id) => names.get(id)).filter((n): n is string => Boolean(n));
}
