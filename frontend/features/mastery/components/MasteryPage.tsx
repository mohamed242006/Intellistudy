"use client";

import Link from "next/link";
import { useMemo, useRef, useState } from "react";
import { Button, ButtonLink } from "@/design-system/components/Button";
import { EmptyState } from "@/design-system/components/EmptyState";
import { Notice } from "@/design-system/components/Notice";
import { ProgressBar } from "@/design-system/components/ProgressBar";
import { Tag } from "@/design-system/components/Tag";
import { Breadcrumb } from "@/design-system/compositions/Breadcrumb";
import { Icon } from "@/design-system/icons/Icon";
import { useCourse } from "@/features/courses/hooks";
import { FIGMA as COURSE_FIGMA } from "@/features/courses/strings";
import { ResourceNotFound } from "@/features/shell/components/ResourceNotFound";
import { ApiError } from "@/lib/api/errors";
import type { CourseMasteryOut, TopicMasteryOut } from "@/lib/api/types";
import { relativeTime } from "@/lib/format/format";
import { useNow } from "@/lib/format/use-now";
import { useCourseMastery } from "../hooks";
import { dashboardState, orderTopics, statusTone, topicNames } from "../model";
import { MASTERY } from "../strings";
import { PracticePanel } from "./PracticePanel";
import { WhyScoreDialog } from "./WhyScoreDialog";

/**
 * Course mastery (Sprint 3): A no evidence, B evidence but nothing measured, C measured topics with score, confidence,
 * trend and "Why this score?", D the course overview (coverage beside, never inside, the score). Formative only.
 */
export function MasteryPage({ courseId }: { courseId: string }) {
  const course = useCourse(courseId);
  const mastery = useCourseMastery(courseId);
  const base = `/courses/${encodeURIComponent(courseId)}`;
  const notFound = [course.error, mastery.error].some((e) => e instanceof ApiError && e.kind === "not_found");
  if (notFound) return <ResourceNotFound />;

  return (
    <div className="mx-auto flex w-full max-w-[1280px] flex-col gap-5 px-4 pt-4 pb-16 md:px-6 xl:pt-6">
      <header className="motion-enter-fast flex flex-col gap-3">
        <Breadcrumb
          items={[{ label: COURSE_FIGMA.courses, href: "/#courses" }, { label: course.data?.name ?? "…", href: base }, { label: MASTERY.title }]}
        />
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div className="flex min-w-0 flex-col gap-1">
            <h1 className="text-h1 text-fg">{MASTERY.title}</h1>
            <p className="max-w-[70ch] text-body text-fg-secondary">{MASTERY.formative}</p>
          </div>
          <ButtonLink href={`${base}/quizzes`} variant="secondary" leadingIcon={<Icon name="quiz" size={16} />}>
            {MASTERY.takeQuiz}
          </ButtonLink>
        </div>
      </header>
      {mastery.isPending ? <MasterySkeleton /> : null}
      {mastery.isError && !mastery.data ? (
        <div role="alert" className="flex flex-col items-start gap-4">
          <Notice tone="warning" title={MASTERY.loadFailedTitle} body={MASTERY.loadFailedBody} />
          <Button variant="secondary" onClick={() => void mastery.refetch()}>
            {MASTERY.tryAgain}
          </Button>
        </div>
      ) : null}
      {mastery.data ? <Loaded data={mastery.data} courseId={courseId} base={base} /> : null}
    </div>
  );
}

function Loaded({ data, courseId, base }: { data: CourseMasteryOut; courseId: string; base: string }) {
  const state = dashboardState(data);
  const { measured, building } = useMemo(() => orderTopics(data.topics), [data.topics]);
  const [explained, setExplained] = useState<TopicMasteryOut | null>(null);
  const trigger = useRef<HTMLElement | null>(null);
  const [documentsOf, setDocumentsOf] = useState<Record<string, string[]>>({});

  if (state === "no_evidence") {
    return (
      <section data-state="no-evidence" className="motion-enter-fast rounded-xl border border-dashed border-line-strong bg-surface shadow-sm">
        <EmptyState
          size="page"
          icon="target"
          title={MASTERY.emptyTitle}
          body={MASTERY.emptyBody}
          action={<ButtonLink href={`${base}/quizzes`}>{MASTERY.takeQuiz}</ButtonLink>}
        />
      </section>
    );
  }

  const open = (topic: TopicMasteryOut) => (event: React.MouseEvent<HTMLElement>) => {
    trigger.current = event.currentTarget;
    setExplained(topic);
  };

  return (
    <div data-state={state} className="grid min-w-0 grid-cols-1 gap-5 lg:grid-cols-[minmax(0,1fr)_380px]">
      <div className="flex min-w-0 flex-col gap-5">
        <Overview data={data} />
        <section aria-labelledby="topics-heading" className="motion-enter-fast flex min-w-0 flex-col gap-4 rounded-xl border border-line bg-surface p-4 shadow-sm sm:p-6">
          <div className="flex flex-col gap-1">
            <h2 id="topics-heading" className="text-h3 text-fg">
              {MASTERY.topics}
            </h2>
            <p className="text-body-sm text-fg-secondary">{MASTERY.topicsHint}</p>
          </div>
          {measured.length ? (
            <TopicGroup heading={MASTERY.measuredHeading}>
              {measured.map((t) => (
                <MeasuredTopic key={t.topic_id} topic={t} onWhy={open(t)} />
              ))}
            </TopicGroup>
          ) : null}
          {building.length ? (
            <TopicGroup heading={MASTERY.buildingHeading}>
              {building.map((t) => (
                <BuildingTopic key={t.topic_id} topic={t} onWhy={open(t)} href={buildHref(base, documentsOf[t.topic_id])} />
              ))}
            </TopicGroup>
          ) : null}
        </section>
      </div>
      <aside className="flex min-w-0 flex-col gap-5 lg:sticky lg:top-4 lg:self-start">
        <PracticePanel courseId={courseId} base={base} mastery={data} onTopicDocuments={setDocumentsOf} />
      </aside>
      <WhyScoreDialog
        courseId={courseId}
        topic={explained}
        onClose={() => {
          setExplained(null);
          trigger.current?.focus();
        }}
      />
    </div>
  );
}

/** "Build evidence" opens the quiz form on the topic's own file when the backend names exactly where it came from. */
export function buildHref(base: string, documentIds: string[] | undefined): string {
  return documentIds && documentIds.length ? `${base}/quizzes?document=${encodeURIComponent(documentIds[0]!)}` : `${base}/quizzes`;
}

function Overview({ data }: { data: CourseMasteryOut }) {
  const now = useNow();
  const coverage = Math.round(data.coverage * 100);
  return (
    <section aria-labelledby="overview-heading" className="motion-enter-fast flex flex-col gap-4 rounded-xl border border-line bg-surface p-4 shadow-sm sm:p-6">
      <h2 id="overview-heading" className="text-h3 text-fg">
        {MASTERY.overview}
      </h2>
      <dl className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <div data-testid="course-score" className="flex min-w-0 flex-col gap-1 rounded-lg bg-subtle p-4">
          <dt className="text-caption-strong text-fg-secondary">{MASTERY.courseScore}</dt>
          {data.score !== null ? (
            <dd className="flex flex-col gap-2">
              <span className="flex items-baseline gap-2">
                <span className="text-h1 text-fg">{data.score}</span>
                <span className="text-body-sm text-fg-secondary">{MASTERY.outOf100}</span>
              </span>
              <span>
                <Tag tone="neutral">{MASTERY.confidence[data.confidence] ?? data.confidence}</Tag>
              </span>
            </dd>
          ) : (
            <dd className="flex flex-col gap-1">
              <span className="text-title text-fg">{MASTERY.noCourseScore}</span>
              <span className="text-body-sm text-fg-secondary">{MASTERY.scoreReason[data.score_reason ?? ""] ?? ""}</span>
            </dd>
          )}
        </div>
        <div data-testid="course-coverage" className="flex min-w-0 flex-col gap-2 rounded-lg bg-subtle p-4">
          <dt className="text-caption-strong text-fg-secondary">{MASTERY.coverage}</dt>
          <dd className="flex flex-col gap-2">
            <span className="text-title text-fg">{MASTERY.coverageOf(data.measured_topics, data.total_topics)}</span>
            <ProgressBar value={coverage} label={MASTERY.coverageOf(data.measured_topics, data.total_topics)} className="w-full" />
            <span className="text-caption text-fg-secondary">{MASTERY.coverageHint}</span>
          </dd>
        </div>
        <div className="flex min-w-0 flex-col gap-1 rounded-lg bg-subtle p-4">
          <dt className="text-caption-strong text-fg-secondary">{MASTERY.latestEvidence}</dt>
          <dd className="text-title text-fg">{data.latest_evidence_at ? relativeTime(data.latest_evidence_at, now) : MASTERY.never}</dd>
        </div>
      </dl>
      {data.measured_topics > 0 ? (
        <dl className="grid grid-cols-1 gap-3 text-body-sm sm:grid-cols-2">
          <div className="min-w-0">
            <dt className="text-caption-strong text-fg-secondary">{MASTERY.needsReview}</dt>
            <dd className="wrap-anywhere text-fg">{topicNames(data.needs_review_topics, data.topics).join(", ") || MASTERY.none}</dd>
          </div>
          <div className="min-w-0">
            <dt className="text-caption-strong text-fg-secondary">{MASTERY.strongest}</dt>
            <dd className="wrap-anywhere text-fg">{topicNames(data.strongest_topics, data.topics).join(", ") || MASTERY.none}</dd>
          </div>
        </dl>
      ) : null}
      <p className="text-caption text-fg-secondary">{MASTERY.model(data.scoring_model_version)}</p>
    </section>
  );
}

function TopicGroup({ heading, children }: { heading: string; children: React.ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-2">
      <h3 className="text-caption-strong text-fg-secondary">{heading.toUpperCase()}</h3>
      <ul className="motion-stagger flex min-w-0 flex-col gap-2">{children}</ul>
    </div>
  );
}

function MeasuredTopic({ topic, onWhy }: { topic: TopicMasteryOut; onWhy: (e: React.MouseEvent<HTMLElement>) => void }) {
  return (
    <li data-testid="topic-row" data-status={topic.status} className="flex min-w-0 flex-col gap-3 rounded-lg border border-line p-3 sm:flex-row sm:items-center">
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <span className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="min-w-0 text-label wrap-anywhere text-fg">{topic.name}</span>
          <Tag tone={statusTone(topic.status)}>{MASTERY.status[topic.status] ?? topic.status}</Tag>
        </span>
        <span className="text-caption text-fg-secondary">
          {[MASTERY.confidence[topic.confidence ?? ""], MASTERY.questionsAnswered(topic.distinct_questions), MASTERY.trend[topic.trend]].filter(Boolean).join(" · ")}
        </span>
      </div>
      <div className="flex shrink-0 items-center justify-between gap-3 sm:justify-end">
        <span className="text-title text-fg">{MASTERY.score(topic.score!)}</span>
        <Button variant="ghost" onClick={onWhy}>
          {MASTERY.why}
        </Button>
      </div>
    </li>
  );
}

function BuildingTopic({ topic, onWhy, href }: { topic: TopicMasteryOut; onWhy: (e: React.MouseEvent<HTMLElement>) => void; href: string }) {
  const need = topic.minimum_questions;
  const have = Math.min(topic.distinct_questions, need);
  return (
    <li data-testid="topic-row" data-status="insufficient_evidence" className="flex min-w-0 flex-col gap-3 rounded-lg border border-dashed border-line-strong p-3 sm:flex-row sm:items-center">
      <div className="flex min-w-0 flex-1 flex-col gap-2">
        <span className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="min-w-0 text-label wrap-anywhere text-fg">{topic.name}</span>
          <Tag tone="neutral">{MASTERY.status.insufficient_evidence!}</Tag>
        </span>
        <span className="flex items-center gap-2">
          <span aria-hidden="true" className="flex gap-1">
            {Array.from({ length: need }, (_, i) => (
              <span key={i} className={`h-2 w-6 rounded-full ${i < have ? "bg-accent" : "border border-line-strong bg-surface"}`} />
            ))}
          </span>
          <span className="text-caption text-fg-secondary">{MASTERY.progress(topic.distinct_questions, need)}</span>
        </span>
      </div>
      <div className="flex shrink-0 flex-wrap items-center gap-2">
        <Button variant="ghost" onClick={onWhy}>
          {MASTERY.whyNoScore}
        </Button>
        <Link href={href} className="min-h-11 content-center rounded-md px-2 text-label text-fg-link hover:underline">
          {MASTERY.buildEvidence}
        </Link>
      </div>
    </li>
  );
}

function MasterySkeleton() {
  return (
    <div aria-busy="true" role="status" aria-label={MASTERY.loading} className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_380px]">
      <div className="flex flex-col gap-5">
        <span className="motion-pulse h-40 rounded-xl bg-subtle" />
        <span className="motion-pulse h-72 rounded-xl bg-subtle" />
      </div>
      <span className="motion-pulse h-64 rounded-xl bg-subtle" />
    </div>
  );
}
