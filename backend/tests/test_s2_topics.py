"""Sprint 2: topic normalisation and course-scoped resolution (docs/MASTERY_MODEL.md section 4)."""

from __future__ import annotations

import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import func, select

from backend.app.db.models import CourseTopic, TopicAlias
from backend.app.services.topics import MAX_TOPIC_CHARS, normalize_topic, resolve_topic
from backend.tests.m1_base import M1Case


def key(label: object) -> str | None:
    result = normalize_topic(label)
    return None if result is None else result.key


class NormalisationTests(unittest.TestCase):
    def test_s2_topic_01_case_whitespace_and_punctuation(self) -> None:
        for label in ("Neural Networks", "neural networks", "  NEURAL   networks ", "Neural-Networks", "neural_networks",
                      "Neural—Networks", "(Neural networks)", "Neural, networks.", "Neural\tnetworks"):
            with self.subTest(label=label):
                self.assertEqual(key(label), "neural networks")
        self.assertNotEqual(key("Neural network"), key("Neural networks"))  # no stemming: not merged
        self.assertNotEqual(key("C++"), key("C"))  # symbols are kept
        self.assertEqual(key("Little’s law"), key("Little's law"))  # curly and straight apostrophes

    def test_s2_topic_02_unicode_forms_and_control_characters(self) -> None:
        self.assertEqual(key("ﬁle systems"), key("file systems"))  # NFKC ligature
        self.assertEqual(key("Ｑｕｅｕｅｓ"), key("queues"))  # full-width
        self.assertEqual(key("Straße"), key("STRASSE"))  # case folding, not lower()
        self.assertEqual(key("Que" + chr(0x200B) + "ues" + chr(0x07)), key("Queues"))  # zero-width and control characters removed
        overridden = normalize_topic("Que" + chr(0x202E) + "ues")
        assert overridden is not None
        self.assertEqual(overridden.display, "Queues")  # bidi override removed from the display

    def test_s2_topic_03_arabic_and_mixed_text(self) -> None:
        self.assertEqual(key("الشبكات العصبية"), key("الشَّبَكَاتُ الْعَصَبِيَّة"))  # harakat
        self.assertEqual(key("الشبكات"), key("الشبـــكات"))  # tatweel
        self.assertEqual(key("Queueing نظرية"), key("queueing   نظرية"))
        self.assertNotEqual(key("الشبكات"), key("الشبكة"))  # different words stay different

    def test_s2_topic_04_empty_long_and_non_text_labels(self) -> None:
        for label in ("", "   ", "\x00\x01", "...", "—", None, 42, ["x"]):
            with self.subTest(label=label):
                self.assertIsNone(normalize_topic(label))  # never an invented topic
        long = normalize_topic("x" * 500)
        self.assertIsNotNone(long)
        self.assertEqual(len(long.key), MAX_TOPIC_CHARS)  # type: ignore[union-attr]
        self.assertEqual(len(long.display), MAX_TOPIC_CHARS)  # type: ignore[union-attr]

    def test_s2_topic_05_deterministic(self) -> None:
        labels = ["Queueing theory", "queueing-theory", "M/M/1 queues", "الطوابير"]
        self.assertEqual([key(x) for x in labels], [key(x) for x in labels])


class ResolutionTests(M1Case):
    def resolve(self, course: str, label: object, owner: str | None = None) -> str | None:
        with self.db() as session:
            topic_id = resolve_topic(session, self.clock, owner_id=owner or self.a_id, course_id=course, label=label)
            session.commit()
            return topic_id

    def count(self, model: object) -> int:
        with self.db() as session:
            return int(session.scalar(select(func.count()).select_from(model)) or 0)  # type: ignore[arg-type]

    def test_s2_topic_06_equal_keys_merge_with_aliases_and_the_first_name_wins(self) -> None:
        first = self.resolve(self.a_course, "Neural networks")
        self.assertEqual(self.resolve(self.a_course, "neural-networks"), first)
        self.assertEqual(self.resolve(self.a_course, "NEURAL NETWORKS"), first)
        self.assertEqual(self.resolve(self.a_course, "neural-networks"), first)  # an existing alias: no new row
        with self.db() as session:
            topic = session.get(CourseTopic, first)
            self.assertEqual(topic.canonical_name, "Neural networks")  # type: ignore[union-attr]
            aliases = sorted(session.scalars(select(TopicAlias.raw_label).where(TopicAlias.topic_id == first)))
        self.assertEqual(aliases, ["NEURAL NETWORKS", "Neural networks", "neural-networks"])
        self.assertEqual(self.count(CourseTopic), 1)
        self.assertNotEqual(self.resolve(self.a_course, "Neural network"), first)  # no fuzzy merge
        self.assertIsNone(self.resolve(self.a_course, "  "))

    def test_s2_topic_07_topics_never_cross_courses_or_users(self) -> None:
        other_course = self.create_course(self.a_token, "Second course")
        a1 = self.resolve(self.a_course, "Queues")
        a2 = self.resolve(other_course, "Queues")
        b = self.resolve(self.b_course, "Queues", owner=self.b_id)
        self.assertEqual(len({a1, a2, b}), 3)
        assert a1 is not None and a2 is not None and b is not None
        with self.db() as session:
            owners = dict(session.execute(select(CourseTopic.id, CourseTopic.owner_id)).tuples().all())
        self.assertEqual((owners[a1], owners[a2], owners[b]), (self.a_id, self.a_id, self.b_id))

    def test_s2_topic_08_concurrent_first_sight_creates_one_topic(self) -> None:
        barrier = threading.Barrier(4, timeout=20)

        def go(label: str) -> str | None:
            barrier.wait()
            return self.resolve(self.a_course, label)

        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(go, ["Deadlocks", "deadlocks", "DEADLOCKS", "Dead-locks"]))
        self.assertEqual(len(set(ids[:3])), 1)  # three spellings of one key: one topic
        self.assertNotEqual(ids[3], ids[0])  # "dead locks" is a different key
        self.assertEqual(self.count(CourseTopic), 2)
