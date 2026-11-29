"""Course-scoped topic taxonomy (Sprint 2; docs/MASTERY_MODEL.md section 4).

A question's ``topic`` is a short label written by the quiz model. ``normalize_topic`` turns it into a deterministic
key; labels merge only when their keys are equal (no fuzzy matching). ``resolve_topic`` maps a label to the course's
topic, creating it on first sight, and records the raw label as an alias. Topics never cross courses or users.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import delete, exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.core.clock import Clock
from backend.app.db.models import CourseTopic, MasteryEvent, QuizQuestion, TopicAlias

MAX_TOPIC_CHARS = 80
_REMOVED_CATEGORIES = {"Cc", "Cf", "Cs", "Co", "Cn"}
_ARABIC_MARKS = re.compile("[ـً-ٰٟ]")  # tatweel; harakat and the superscript alef
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class NormalizedTopic:
    display: str  # the label as shown: cleaned, case and punctuation kept
    key: str  # the merge key


def _clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) not in _REMOVED_CATEGORIES or ch in "\t\n\r ")
    return _SPACE.sub(" ", text).strip()


def normalize_topic(label: object) -> NormalizedTopic | None:
    """The display form and merge key of a raw label, or None when nothing usable is left (never an invented label)."""
    if not isinstance(label, str):
        return None
    display = _clean(label)[:MAX_TOPIC_CHARS].strip()
    key = _ARABIC_MARKS.sub("", display).casefold()
    key = "".join(" " if unicodedata.category(ch).startswith("P") else ch for ch in key)
    key = _SPACE.sub(" ", key).strip()[:MAX_TOPIC_CHARS].strip()
    if not key or not display:
        return None
    return NormalizedTopic(display=display, key=key)


def resolve_topic(session: Session, clock: Clock, *, owner_id: str, course_id: str, label: object) -> str | None:
    """The id of the course topic for ``label`` (created on first sight), or None for an empty label.

    Safe under concurrent callers: a losing insert (the unique key per course) rolls back to a savepoint and reads the
    winner's row.
    """
    normalized = normalize_topic(label)
    if normalized is None:
        return None
    raw = normalized.display
    alias = session.scalars(select(TopicAlias).where(TopicAlias.course_id == course_id, TopicAlias.owner_id == owner_id,
                                                     TopicAlias.raw_label == raw)).first()
    if alias is not None:
        return alias.topic_id
    topic_id = session.scalar(select(CourseTopic.id).where(CourseTopic.course_id == course_id,
                                                           CourseTopic.owner_id == owner_id,
                                                           CourseTopic.normalized_key == normalized.key))
    if topic_id is None:
        now = clock.now()
        try:
            with session.begin_nested():
                topic = CourseTopic(owner_id=owner_id, course_id=course_id, canonical_name=raw,
                                    normalized_key=normalized.key, status="active", created_at=now, updated_at=now)
                session.add(topic)
            topic_id = topic.id
        except IntegrityError:
            topic_id = session.scalar(select(CourseTopic.id).where(CourseTopic.course_id == course_id,
                                                                   CourseTopic.normalized_key == normalized.key))
            if topic_id is None:  # pragma: no cover - the winner's row is committed or visible at this point
                raise
    try:
        with session.begin_nested():
            session.add(TopicAlias(topic_id=topic_id, course_id=course_id, owner_id=owner_id, raw_label=raw,
                                   normalized_key=normalized.key, created_at=clock.now()))
    except IntegrityError:
        pass  # a concurrent caller recorded the same alias
    return topic_id


def ranked_topic_candidates(session: Session, *, owner_id: str, course_id: str, document_ids: Sequence[str],
                            cap: int) -> list[tuple[str, str]]:
    """(topic id, name) of the course topics a new quiz over ``document_ids`` may reuse (Sprint 3), best first.

    Only topics of questions from quizzes that share a source document with this quiz: a quiz restricted to some files
    is never offered topics that came only from other files. Ranked by shared documents, then by how many questions
    use the topic, then by name (deterministic); at most ``cap``.
    """
    from sqlalchemy import func

    from backend.app.db.models import QuizSource

    if not document_ids:
        return []
    overlap = func.count(func.distinct(QuizSource.document_id))
    rows = session.execute(
        select(CourseTopic.id, CourseTopic.canonical_name, overlap, func.count(func.distinct(QuizQuestion.id)))
        .join(QuizQuestion, QuizQuestion.topic_id == CourseTopic.id)
        .join(QuizSource, QuizSource.quiz_id == QuizQuestion.quiz_id)
        .where(CourseTopic.owner_id == owner_id, CourseTopic.course_id == course_id, CourseTopic.status == "active",
               QuizQuestion.owner_id == owner_id, QuizSource.owner_id == owner_id,
               QuizSource.document_id.in_(list(document_ids)))
        .group_by(CourseTopic.id, CourseTopic.canonical_name)).all()
    ranked = sorted(rows, key=lambda r: (-r[2], -r[3], r[1].casefold(), r[0]))
    return [(r[0], r[1]) for r in ranked[:cap]]


def owned_topic(session: Session, *, owner_id: str, course_id: str, topic_id: str) -> bool:
    return session.scalar(select(CourseTopic.id).where(CourseTopic.id == topic_id, CourseTopic.owner_id == owner_id,
                                                       CourseTopic.course_id == course_id)) is not None


def record_alias(session: Session, clock: Clock, *, owner_id: str, course_id: str, topic_id: str, label: object) -> None:
    """Keep the model's own label for a topic it reused by reference, unless that label already means another topic
    of the course (then it is left alone: never a silent re-mapping)."""
    normalized = normalize_topic(label)
    if normalized is None:
        return
    other = session.scalar(select(CourseTopic.id).where(CourseTopic.course_id == course_id,
                                                        CourseTopic.normalized_key == normalized.key))
    if other is not None and other != topic_id:
        return
    taken = session.scalar(select(TopicAlias.topic_id).where(TopicAlias.course_id == course_id,
                                                             TopicAlias.raw_label == normalized.display))
    if taken is not None:
        return
    try:
        with session.begin_nested():
            session.add(TopicAlias(topic_id=topic_id, course_id=course_id, owner_id=owner_id,
                                   raw_label=normalized.display, normalized_key=normalized.key, created_at=clock.now()))
    except IntegrityError:
        pass


def prune_orphan_topics(session: Session, course_id: str) -> int:
    """Delete the course's topics that no current question and no evidence refers to (after a quiz or document
    deletion), so a label cannot outlive the content it came from. Aliases go with them (cascade)."""
    result = session.execute(delete(CourseTopic).where(
        CourseTopic.course_id == course_id,
        ~exists().where(QuizQuestion.topic_id == CourseTopic.id),
        ~exists().where(MasteryEvent.topic_id == CourseTopic.id)).execution_options(synchronize_session=False))
    return int(getattr(result, "rowcount", 0) or 0)


__all__ = ["MAX_TOPIC_CHARS", "NormalizedTopic", "normalize_topic", "owned_topic", "prune_orphan_topics",
           "ranked_topic_candidates", "record_alias", "resolve_topic"]
