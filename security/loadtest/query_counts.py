"""SQL statements and latency per read endpoint at two data volumes (pre-Sprint-4 performance sprint).

Builds a throwaway SQLite database in a temporary directory (never the development database) with metadata rows only
(no files, no parser, no provider): one user and one course holding D documents with summaries, Q quizzes of 10
questions with answer keys, sources and one submitted attempt each, C conversations of M messages, and mastery events
over 20 topics. Then, through the HTTP API in process (FastAPI TestClient), it measures every major read endpoint:

* SQL statements per request (an N+1 pattern shows as a count that grows with the volume);
* median and p95 latency over ``REPEATS`` reads.

Run at a small and a large volume; the report compares the two. No provider, no network.

Usage: PYTHONPATH=. python security/loadtest/query_counts.py [repeats] [small|large|xlarge|both|all]
"""

from __future__ import annotations

import shutil
import statistics
import sys
import tempfile
import time
import uuid
import warnings
from datetime import timedelta
from typing import Any

from sqlalchemy import event

from backend.app.core.clock import FakeClock
from backend.app.db.migrate import upgrade
from backend.app.db.models import (
    AttemptResult,
    Conversation,
    Course,
    CourseTopic,
    Document,
    MasteryEvent,
    Message,
    Quiz,
    QuizAnswerKey,
    QuizAttempt,
    QuizQuestion,
    QuizSource,
    Summary,
    User,
)
from backend.app.main import create_app
from backend.tests.helpers import make_settings
from backend.tests.m1_base import NoLimiter

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

REPEATS = int(sys.argv[1]) if len(sys.argv) > 1 else 30
WHICH = sys.argv[2] if len(sys.argv) > 2 else "both"
#: (documents, quizzes, conversations, messages per conversation, mastery events)
VOLUMES = {"small": (3, 3, 2, 5, 30), "large": (100, 50, 20, 100, 1000),
           "xlarge": (1000, 200, 50, 400, 10000)}  # volume test: 2,000 questions, 20,000 messages, 10,000 events
TOPICS = 20


def build(app: Any, clock: FakeClock, documents: int, quizzes: int, conversations: int, messages: int,
          events: int) -> dict[str, str]:
    now = clock.now()
    with app.state.session_factory() as s:
        user = User(email=f"bench-{uuid.uuid4().hex[:8]}@example.org", name="Bench", password_hash="x" * 20)
        s.add(user)
        s.flush()
        course = Course(owner_id=user.id, name="Bench course", archived=False)
        s.add(course)
        s.flush()
        docs = []
        for d in range(documents):
            doc = Document(owner_id=user.id, course_id=course.id, file_name=f"lecture-{d}.pdf", file_type="pdf",
                           size_bytes=1000 + d, sha256=uuid.uuid4().hex * 2, status="ready", page_count=10,
                           created_at=now - timedelta(minutes=d), updated_at=now)
            s.add(doc)
            s.flush()
            docs.append(doc.id)
            s.add(Summary(owner_id=user.id, course_id=course.id, document_id=doc.id,
                          sections=[{"heading": "H", "text": "A statement [1].", "citations": [1], "source_range": None}],
                          citations=[], warnings=[], grounding={}, chunk_count=3, model="stub", generated_at=now))
        topics = []
        for n in range(TOPICS):
            topic = CourseTopic(owner_id=user.id, course_id=course.id, canonical_name=f"Topic {n}",
                                normalized_key=f"topic {n}", status="active", created_at=now, updated_at=now)
            s.add(topic)
            s.flush()
            topics.append(topic.id)
        first_quiz = first_attempt = ""
        event_budget = events
        for q in range(quizzes):
            quiz = Quiz(owner_id=user.id, course_id=course.id, title=f"Quiz {q}", status="ready", requested_count=10,
                        question_count=10, question_types=["mcq"], generation=0, created_at=now - timedelta(hours=q),
                        updated_at=now)
            s.add(quiz)
            s.flush()
            first_quiz = first_quiz or quiz.id
            s.add(QuizSource(quiz_id=quiz.id, owner_id=user.id, document_id=docs[q % len(docs)]))
            question_ids = []
            for i in range(10):
                question = QuizQuestion(quiz_id=quiz.id, owner_id=user.id, position=i + 1, type="mcq", stem=f"Stem {i}",
                                        options=["a", "b", "c", "d"], topic=f"Topic {i}", difficulty="medium",
                                        cognitive_level="remember", topic_id=topics[(i + q) % TOPICS])
                s.add(question)
                s.flush()
                question_ids.append(question.id)
                s.add(QuizAnswerKey(question_id=question.id, quiz_id=quiz.id, owner_id=user.id, correct_index=0,
                                    rationales=["r"] * 4, evidence="e", source_chunk_ids=["c"],
                                    source_document_ids=[docs[q % len(docs)]]))
            attempt = QuizAttempt(owner_id=user.id, course_id=course.id, quiz_id=quiz.id, quiz_generation=0,
                                  status="submitted", question_ids=question_ids, started_at=now - timedelta(hours=q),
                                  submitted_at=now - timedelta(hours=q), score=5, max_score=10, created_at=now,
                                  updated_at=now)
            s.add(attempt)
            s.flush()
            first_attempt = first_attempt or attempt.id
            for i, question_id in enumerate(question_ids):
                result = AttemptResult(attempt_id=attempt.id, owner_id=user.id, question_id=question_id, position=i + 1,
                                       type="mcq", stem=f"Stem {i}", options=["a", "b", "c", "d"], topic=f"Topic {i}",
                                       difficulty="medium", cognitive_level="remember", answered=True,
                                       correct=i % 2 == 0, evidence="e")
                s.add(result)
                s.flush()
                if event_budget > 0:
                    event_budget -= 1
                    s.add(MasteryEvent(owner_id=user.id, course_id=course.id, topic_id=topics[(i + q) % TOPICS],
                                       quiz_id=quiz.id, attempt_id=attempt.id, attempt_result_id=result.id,
                                       question_id=question_id, observed_at=attempt.submitted_at, correct=result.correct,
                                       answered=True, earned_points=float(result.correct), possible_points=1.0,
                                       question_type="mcq", difficulty="medium", cognitive_level="remember",
                                       event_type="graded_answer", evidence_version="evidence_v1", created_at=now))
        first_conversation = ""
        for c in range(conversations):
            conversation = Conversation(owner_id=user.id, course_id=course.id, title=f"Chat {c}", created_at=now,
                                        updated_at=now - timedelta(minutes=c))
            s.add(conversation)
            s.flush()
            first_conversation = first_conversation or conversation.id
            for m in range(messages):
                s.add(Message(conversation_id=conversation.id, owner_id=user.id, question=f"Q {m}", state="answered",
                              text="An answer [1].", citations=[], missing_terms=[], nearest=[], warnings=[],
                              model="stub", created_at=now + timedelta(seconds=m), updated_at=now))
        s.commit()
        return {"user": user.id, "course": course.id, "document": docs[0], "quiz": first_quiz,
                "attempt": first_attempt, "conversation": first_conversation, "topic": topics[0]}


def endpoints(ids: dict[str, str]) -> list[tuple[str, str]]:
    c = ids["course"]
    return [
        ("auth me", "/api/v1/auth/me"),
        ("course list", "/api/v1/courses"),
        ("course", f"/api/v1/courses/{c}"),
        ("document list", f"/api/v1/courses/{c}/documents?limit=100"),
        ("document", f"/api/v1/documents/{ids['document']}"),
        ("summary", f"/api/v1/documents/{ids['document']}/summary"),
        ("combined summaries", f"/api/v1/courses/{c}/summaries?limit=50"),
        ("quiz list", f"/api/v1/courses/{c}/quizzes?limit=50"),
        ("quiz", f"/api/v1/quizzes/{ids['quiz']}"),
        ("attempt list", f"/api/v1/quizzes/{ids['quiz']}/attempts?limit=50"),
        ("attempt", f"/api/v1/attempts/{ids['attempt']}"),
        ("results", f"/api/v1/attempts/{ids['attempt']}/results"),
        ("conversation list", f"/api/v1/courses/{c}/conversations?limit=50"),
        ("conversation", f"/api/v1/conversations/{ids['conversation']}"),
        ("topics", f"/api/v1/courses/{c}/topics"),
        ("mastery", f"/api/v1/courses/{c}/mastery"),
        ("topic detail", f"/api/v1/courses/{c}/mastery/topics/{ids['topic']}"),
        ("practice plan", f"/api/v1/courses/{c}/practice/plan"),
    ]


def measure(volume: str) -> dict[str, tuple[int, float, float, int]]:
    tmp = tempfile.mkdtemp(prefix="intellistudy-bench-")
    try:
        settings = make_settings(tmp)
        upgrade(settings.database_url)
        clock = FakeClock()
        app = create_app(settings, rate_limiter=NoLimiter(), clock=clock)
        ids = build(app, clock, *VOLUMES[volume])
        token = app.state.auth._tokens.issue(ids["user"]).token
        headers = {"Authorization": f"Bearer {token}"}
        statements: list[str] = []
        event.listen(app.state.engine, "before_cursor_execute", lambda *a, out=statements: out.append(a[2]))
        out: dict[str, tuple[int, float, float, int]] = {}
        with TestClient(app, base_url="https://testserver") as client:
            for name, path in endpoints(ids):
                statements.clear()
                first = client.get(path, headers=headers)
                assert first.status_code == 200, (name, first.status_code, first.text[:200])
                count = len(statements)
                times = []
                for _ in range(REPEATS):
                    start = time.perf_counter()
                    client.get(path, headers=headers)
                    times.append((time.perf_counter() - start) * 1000)
                times.sort()
                out[name] = (count, statistics.median(times), times[max(0, round(0.95 * (len(times) - 1)))],
                             len(first.content))
        app.state.engine.dispose()
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> None:
    volumes = {"both": ["small", "large"], "all": ["small", "large", "xlarge"]}.get(WHICH, [WHICH])
    results = {v: measure(v) for v in volumes}
    print("Volumes (documents, quizzes x10 questions, conversations x messages, mastery events): "
          + "; ".join(f"{v} = {VOLUMES[v]}" for v in volumes))
    head = " | ".join(f"{v}: SQL, p50 / p95 ms, KiB" for v in volumes)
    print(f"| Endpoint | {head} |")
    print("|---|" + "---|" * len(volumes))
    for name in results[volumes[0]]:
        cells = []
        for v in volumes:
            count, p50, p95, size = results[v][name]
            cells.append(f"{count}, {p50:.1f} / {p95:.1f}, {size / 1024:.1f}")
        print(f"| {name} | " + " | ".join(cells) + " |")


if __name__ == "__main__":
    main()
