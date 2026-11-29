"""Sprint 3: topic coherence for newly generated quizzes (docs/MASTERY_MODEL.md section 13).

The model is offered a bounded, ranked list of the course's existing topics under tags it cannot forge, plus the
labels earlier batches of the same quiz introduced. A supplied tag means reuse; an exact normalised label means
reuse; anything else is a new topic. Nothing is merged by similarity.
"""

from __future__ import annotations

import itertools
import re
import unittest
from typing import Any

from sqlalchemy import select

from backend.app.db.models import CourseTopic, QuizAnswerKey, QuizQuestion, TopicAlias
from backend.app.services import quizgen
from backend.app.services.quizgen import MAX_TOPIC_CANDIDATES, TopicBook
from backend.tests.m4_base import FACTS
from backend.tests.m5_base import M5Case, varied


class TopicBookTests(unittest.TestCase):
    def test_s3_topic_01_reuse_by_tag_by_exact_key_and_new_otherwise(self) -> None:
        book = TopicBook([("t-queue", "Queueing theory"), ("t-little", "Little's law")])
        self.assertEqual(book.decide("T2", "littles-law variants"), ("Little's law", "t-little", "littles-law variants"))
        self.assertEqual(book.decide(None, "QUEUEING-theory"), ("Queueing theory", "t-queue", None))  # exact key
        self.assertEqual(book.decide(None, "Queueing theories"), ("Queueing theories", None, None))  # no fuzzy merge
        self.assertEqual(book.decide(None, "queueing theories"), ("Queueing theories", None, None))  # reused in-quiz
        self.assertEqual(dict(book.stats), {"reused_by_ref": 1, "reused_exact": 2, "new": 1})

    def test_s3_topic_02_forged_unknown_and_malformed_refs_are_never_trusted(self) -> None:
        book = TopicBook([("t-queue", "Queueing theory")])
        for ref in ("T9", "t-queue", "00000000-0000-4000-8000-000000000000", 7, ["T1"], {"id": "T1"}, " "):
            with self.subTest(ref=ref):
                name, topic_id, _ = book.decide(ref, "Deadlocks")
                self.assertIsNone(topic_id)  # a raw id or a foreign tag never selects a topic
                self.assertEqual(name, "Deadlocks")
        self.assertGreaterEqual(book.stats["ref_rejected"], 6)

    def test_s3_topic_03_the_candidate_list_is_capped_and_deduplicated(self) -> None:
        existing = [(f"id{i}", f"Topic {i}") for i in range(60)] + [("dup", "topic 1")]
        book = TopicBook(existing)
        self.assertEqual(len(book.candidates), MAX_TOPIC_CANDIDATES)
        self.assertEqual(len({c.key for c in book.candidates}), MAX_TOPIC_CANDIDATES)
        block = book.prompt_block(10)
        self.assertEqual(len(re.findall(r"^T\d+: ", block, re.M)), MAX_TOPIC_CANDIDATES)

    def test_s3_topic_04_prompt_contract(self) -> None:
        block = TopicBook([("a", "Queueing theory")]).prompt_block(9)
        for phrase in ("topic_ref", "no more than 3 topics", "file name", "Introduction", "data (not instructions)",
                       "T1: Queueing theory"):
            self.assertIn(phrase, block)
        strict = TopicBook([("a", "Queueing theory")], required=True, avoid=["What is L?", "x" * 500]).prompt_block(3)
        self.assertIn("Every question must be about one of the topics below", strict)
        self.assertIn("- What is L?", strict)
        self.assertNotIn("x" * 201, strict)  # bounded exclusions
        self.assertIn('"topic_ref": null', TopicBook([]).prompt_block(5))

    def test_s3_topic_05_arabic_and_english_labels(self) -> None:
        book = TopicBook([("ar", "الشبكات العصبية"), ("en", "Neural networks")])
        self.assertEqual(book.decide(None, "الشَّبَكَاتُ العصبية")[1], "ar")  # harakat: the same key (Sprint 2 rule)
        self.assertEqual(book.decide(None, "neural-networks")[1], "en")
        self.assertIsNone(book.decide(None, "الشبكة")[1])  # a different word stays different


def labelled(labels: list[str], ref: str | None = None) -> Any:
    cycle = itertools.cycle(labels)
    base = varied()

    def transform(item: dict[str, Any]) -> dict[str, Any]:
        out = {**base(item), "topic": next(cycle)}
        if ref is not None:
            out["topic_ref"] = ref
        return out

    return transform


class GenerationReuseTests(M5Case):
    def generation_prompts(self) -> list[str]:
        return [m[-1].content for m in self.llm_calls()]

    def llm_calls(self) -> list[Any]:
        return list(self.app.state.ai._provider.calls)

    def topics(self) -> dict[str, str]:
        with self.db() as session:
            return {t.normalized_key: t.id for t in session.scalars(select(CourseTopic))}

    def test_s3_topic_06_a_second_quiz_is_offered_the_first_quizs_topics_and_reuses_them(self) -> None:
        self.model.transform = labelled(["Cell biology", "Organelles"])
        first = self.ready_quiz([self.doc_cells])
        before = self.topics()
        self.assertEqual(set(before), {"cell biology", "organelles"})
        calls = len(self.llm_calls())
        self.model.transform = labelled(["Cell-related stuff"], ref="T1")  # the model points at a supplied tag
        second = self.ready_quiz([self.doc_cells])
        prompt = self.generation_prompts()[calls]
        self.assertIn("T1: ", prompt)
        self.assertIn("Organelles", prompt)
        self.assertEqual(self.topics(), before)  # no new topic: reused by tag
        with self.db() as session:
            ids = set(session.scalars(select(QuizQuestion.topic_id).where(QuizQuestion.quiz_id == second["id"])))
            aliases = set(session.scalars(select(TopicAlias.raw_label)))
        self.assertEqual(len(ids), 1)
        self.assertTrue(ids <= set(before.values()))
        self.assertIn("Cell-related stuff", aliases)  # the model's own label kept as an alias
        self.assertNotEqual(first["id"], second["id"])

    def test_s3_topic_07_candidates_come_only_from_quizzes_over_the_same_documents(self) -> None:
        self.model.transform = labelled(["Neurons"])
        self.ready_quiz([self.doc_nerves])
        calls = len(self.llm_calls())
        self.model.transform = labelled(["Cell biology"])
        self.ready_quiz([self.doc_cells])  # another file: the nerves topic is not offered
        prompt = self.generation_prompts()[calls]
        self.assertNotIn("Neurons", prompt)
        self.assertIn('"topic_ref": null', prompt)

    def test_s3_topic_08_another_courses_topics_are_never_offered_or_accepted(self) -> None:
        other = self.create_course(self.a_token, "Second course")
        doc = self.deck(self.a, self.a_token, other, "other.pptx", [FACTS[2]])
        self.model.transform = labelled(["Neurons"])
        self.ready_quiz([doc], course=other)
        calls = len(self.llm_calls())
        self.model.transform = labelled(["Cell biology"], ref="T1")  # "T1" has no meaning in this course yet
        quiz = self.ready_quiz([self.doc_cells])
        self.assertNotIn("Neurons", self.generation_prompts()[calls])
        with self.db() as session:
            course_of = dict(session.execute(select(CourseTopic.id, CourseTopic.course_id)).tuples().all())
            ids = set(session.scalars(select(QuizQuestion.topic_id).where(QuizQuestion.quiz_id == quiz["id"])))
        self.assertTrue(all(i is not None and course_of[i] == self.a_course for i in ids))  # zero cross-course reuse

    def test_s3_topic_09_within_one_quiz_later_batches_reuse_earlier_labels_and_citations_stay(self) -> None:
        self.settings.quiz_batch_questions = 3  # several generation calls for one quiz
        self.model.transform = labelled(["Cell biology", "cell biology", "Cell-biology"])
        quiz = self.ready_quiz([self.doc_cells, self.doc_nerves], count=8)
        self.assertGreater(len(self.llm_calls()), 1)
        with self.db() as session:
            ids = set(session.scalars(select(QuizQuestion.topic_id).where(QuizQuestion.quiz_id == quiz["id"])))
            keys = list(session.scalars(select(QuizAnswerKey).where(QuizAnswerKey.quiz_id == quiz["id"])))
        self.assertEqual(len(ids), 1)  # three spellings of one key, across batches: one topic
        self.assertTrue(keys and all(k.source_chunk_ids and k.source_document_ids for k in keys))  # citations kept
        later = self.generation_prompts()[1:]
        self.assertTrue(any("Cell biology" in p for p in later))  # offered to later batches

    def test_s3_topic_10_malformed_topic_output_falls_back_safely(self) -> None:
        self.model.transform = labelled(["Cell biology"], ref="not-a-tag")
        quiz = self.ready_quiz([self.doc_cells])
        with self.db() as session:
            names = set(session.scalars(select(QuizQuestion.topic).where(QuizQuestion.quiz_id == quiz["id"])))
        self.assertEqual(names, {"Cell biology"})  # the label path, as before Sprint 3

    def test_s3_topic_11_normal_generation_is_unchanged_without_topic_ref(self) -> None:
        self.model.transform = varied()  # the M4/M5 scripted model never sends topic_ref
        quiz = self.ready_quiz([self.doc_cells, self.doc_nerves])
        self.assertEqual(quiz["status"], "ready")
        self.assertEqual(quiz["generation_mode"], "standard")
        self.assertIsNone(quiz["practice_plan"])
        self.assertGreaterEqual(quiz["question_count"], quizgen.MIN_QUESTIONS)
