/** Mastery and personalized-practice endpoints (backend/app/api/v1/mastery.py, practice.py). Ids are encoded. */
import { apiRequest, query } from "@/lib/api/client";
import type { CourseMasteryOut, PersonalizedQuizCreate, PersonalizedQuizOut, PracticePlanOut, TopicDetailOut } from "@/lib/api/types";

const e = encodeURIComponent;

export type PracticeMode = "balanced" | "weakest" | "focused";
export type QuestionType = "mcq" | "true_false";
export type PlanParams = { question_count: number; mode: PracticeMode; question_types: QuestionType[]; topic_ids: string[] };

export const EVIDENCE_PAGE = 10;

/** Repeated query parameters (`?topic_ids=a&topic_ids=b`), the FastAPI list form; empty lists are left out. */
export function planQuery(params: PlanParams): string {
  const search = new URLSearchParams({ question_count: String(params.question_count), mode: params.mode });
  for (const t of params.question_types) search.append("question_types", t);
  for (const t of params.topic_ids) search.append("topic_ids", t);
  return `?${search.toString()}`;
}

export const getCourseMastery = (courseId: string, signal?: AbortSignal) =>
  apiRequest<CourseMasteryOut>(`/courses/${e(courseId)}/mastery`, { signal });
export const getTopicMastery = (courseId: string, topicId: string, signal?: AbortSignal) =>
  apiRequest<TopicDetailOut>(`/courses/${e(courseId)}/mastery/topics/${e(topicId)}${query({ limit: EVIDENCE_PAGE, offset: 0 })}`, { signal });
export const getPracticePlan = (courseId: string, params: PlanParams, signal?: AbortSignal) =>
  apiRequest<PracticePlanOut>(`/courses/${e(courseId)}/practice/plan${planQuery(params)}`, { signal });
export const createPersonalizedQuiz = (courseId: string, body: PersonalizedQuizCreate) =>
  apiRequest<PersonalizedQuizOut>(`/courses/${e(courseId)}/quizzes/personalized`, { method: "POST", body });
