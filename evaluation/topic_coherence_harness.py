"""Deterministic topic-coherence harness (Sprint 3; docs/MASTERY_MODEL.md section 13). Offline; no model, no database.

Replays mocked quiz outputs for representative courses through the real ``TopicBook`` (backend.app.services.quizgen)
and compares "before" (Sprint 2: every question's own label, exact-key merge only) with "after" (Sprint 3: the
bounded topic list and tags). Each mocked question has a known intended concept, a wording variant the model writes
for it, and, in "after", a reference to a supplied tag when its concept is already listed (a compliant model).
Malformed and forged references are injected to measure the fallback.

What it shows: the pipeline mechanics (reuse when a tag is supplied and used, rejection of forged tags, no
cross-course reuse). What it cannot show: whether a real model picks the right concept; that needs real outputs.

Usage: PYTHONPATH=. python evaluation/topic_coherence_harness.py
"""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass

from backend.app.services.quizgen import TopicBook
from backend.app.services.topics import normalize_topic

#: course -> concepts, each with the wording variants a question-level labeller produces
COURSES: dict[str, dict[str, list[str]]] = {
    "Software components": {
        "Component interfaces": ["Component interfaces", "Interface contracts", "Provided and required interfaces"],
        "Component composition": ["Component composition", "Composing components", "Assembly of components"],
        "Component reuse": ["Component reusability", "Reuse of components", "Reusable components"],
        "CBSE origins": ["Origins of CBSE", "History of CBSE", "CBSE background"],
    },
    "Research reporting": {
        "Reporting adherence": ["Reporting adherence", "Overall reporting adherence", "Adherence to guidelines"],
        "Abstract reporting": ["Abstract reporting", "Reporting in abstracts", "Abstract items"],
        "Sample size reporting": ["Sample size reporting", "Sample size justification", "Reporting sample size"],
    },
    "Queueing (Arabic)": {
        "نظرية الطوابير": ["نظرية الطوابير", "مفهوم الطوابير", "الطوابير"],
        "قانون ليتل": ["قانون ليتل", "قانون ليتل للطوابير", "تطبيق قانون ليتل"],
    },
}
QUIZZES_PER_COURSE = 4
QUESTIONS_PER_QUIZ = 9
MALFORMED_RATE = 0.1  # references that are not a supplied tag (typos, raw ids, another course's tag)


@dataclass
class Outcome:
    questions: int = 0
    topics: int = 0
    reused: int = 0
    new: int = 0
    fallback: int = 0
    cross_course: int = 0
    sizes: Counter[int] | None = None


def run(after: bool, seed: int = 7) -> Outcome:
    rng = random.Random(seed)
    total = Outcome(sizes=Counter())
    for course, concepts in COURSES.items():
        known: dict[str, str] = {}  # normalised key -> topic id, this course only
        per_topic: Counter[str] = Counter()
        foreign_tags = [f"T{i}" for i in range(40, 45)]  # tags that exist in no book of this course
        for _quiz in range(QUIZZES_PER_COURSE):
            book = TopicBook([(tid, key) for key, tid in sorted(known.items())]) if after else None
            for _question in range(QUESTIONS_PER_QUIZ):
                concept = rng.choice(sorted(concepts))
                label = rng.choice(concepts[concept])
                total.questions += 1
                if book is None:
                    normalized = normalize_topic(label)
                    assert normalized is not None
                    if normalized.key not in known:
                        known[normalized.key] = f"{course}:{len(known)}"
                        total.new += 1
                    else:
                        total.reused += 1
                    per_topic[known[normalized.key]] += 1
                    continue
                listed = next((c for c in book.candidates if c.name == normalize_topic(concept).display  # type: ignore[union-attr]
                               or normalize_topic(c.name).key == normalize_topic(concept).key), None)  # type: ignore[union-attr]
                ref: object = listed.tag if listed is not None else None
                if rng.random() < MALFORMED_RATE:
                    ref = rng.choice([*foreign_tags, "t-raw-id", 3, "00000000-0000-4000-8000-000000000000"])
                name, topic_id, _ = book.decide(ref, concept if listed is None else label)
                if ref is not None and (listed is None or ref != listed.tag):
                    total.fallback += 1
                if topic_id is not None and not str(topic_id).startswith(course):
                    total.cross_course += 1
                key = normalize_topic(name).key  # type: ignore[union-attr]
                if topic_id is None and key not in known:
                    known[key] = f"{course}:{len(known)}"
                    total.new += 1
                else:
                    total.reused += 1
                per_topic[known.get(key, f"{course}:?")] += 1
        total.topics += len(known)
        assert total.sizes is not None
        total.sizes.update(per_topic.values())
    return total


def main() -> None:
    before, after = run(after=False), run(after=True)
    print("| Measure | Before (Sprint 2 labels) | After (Sprint 3 topic book) |")
    print("|---|---|---|")
    for label, b, a in (
        ("Generated questions", before.questions, after.questions),
        ("Unique canonical topics", before.topics, after.topics),
        ("Questions per topic (mean)", f"{before.questions / before.topics:.1f}", f"{after.questions / after.topics:.1f}"),
        ("Topic reuse rate", f"{100 * before.reused / before.questions:.0f}%", f"{100 * after.reused / after.questions:.0f}%"),
        ("New-topic rate", f"{100 * before.new / before.questions:.0f}%", f"{100 * after.new / after.questions:.0f}%"),
        ("Malformed or forged references (fell back)", "n/a", after.fallback),
        ("Cross-course acceptance", 0, after.cross_course),
        ("Topics per intended concept (fragmentation)", f"{before.topics / sum(len(c) for c in COURSES.values()):.1f}",
         f"{after.topics / sum(len(c) for c in COURSES.values()):.1f}"),
    ):
        print(f"| {label} | {b} | {a} |")
    print(f"\nConcepts in the dataset: {sum(len(c) for c in COURSES.values())}. A compliant model is assumed in "
          "'after'; this measures the mechanics, not a real model's choices.")


if __name__ == "__main__":
    main()
