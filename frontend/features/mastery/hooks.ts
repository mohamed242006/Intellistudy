"use client";

/** Mastery and practice-plan server state. Read only, except the personalized POST (never retried). */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { queryKeys } from "@/lib/query/keys";
import { createPersonalizedQuiz, getCourseMastery, getPracticePlan, getTopicMastery, type PlanParams } from "./api";
import type { PersonalizedQuizCreate } from "@/lib/api/types";

export function useCourseMastery(courseId: string, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({ queryKey: queryKeys.courseMastery(courseId), queryFn: ({ signal }) => getCourseMastery(courseId, signal), enabled });
}

export function useTopicMastery(courseId: string, topicId: string | null) {
  return useQuery({
    queryKey: queryKeys.topicMastery(courseId, topicId ?? ""),
    queryFn: ({ signal }) => getTopicMastery(courseId, topicId!, signal),
    enabled: topicId !== null,
  });
}

/** The backend decides eligibility and the allocation; the client only shows it. Kept while new options load. */
export function usePracticePlan(courseId: string, params: PlanParams, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: queryKeys.practicePlan(courseId, params),
    queryFn: ({ signal }) => getPracticePlan(courseId, params, signal),
    enabled,
    placeholderData: keepPreviousData,
  });
}

export function useCreatePersonalizedQuiz(courseId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: PersonalizedQuizCreate) => createPersonalizedQuiz(courseId, body),
    onSuccess: ({ quiz }) => {
      client.setQueryData(queryKeys.quiz(quiz.id), { ...quiz, questions: [] });
      void client.invalidateQueries({ queryKey: queryKeys.quizzesOf(courseId) });
    },
  });
}
