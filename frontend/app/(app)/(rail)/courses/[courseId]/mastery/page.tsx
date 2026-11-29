"use client";

import { useParams } from "next/navigation";
import { MasteryPage } from "@/features/mastery/components/MasteryPage";

/** Course mastery dashboard and personalized practice (Sprint 3; docs/MASTERY_MODEL.md sections 13, 14). */
export default function CourseMasteryPage() {
  const { courseId } = useParams<{ courseId: string }>();
  return <MasteryPage key={courseId} courseId={courseId} />;
}
