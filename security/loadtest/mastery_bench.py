"""Local performance baseline for mastery reads, the backfill and migration 0010 (Sprint 2; not a production SLO).

Builds a throwaway SQLite database in a temporary directory (never the development database) with real attempt and
result rows (foreign keys hold) and N mastery events spread unevenly over 20 topics, then measures through the HTTP
API (FastAPI TestClient, in process): overview and topic-detail latency (p50/p95 over repeated reads), SQL statements
per request, peak Python memory of one overview, determinism, backfill time, and the 0009 -> 0010 migration time.
No provider is configured; no network.

Usage: PYTHONPATH=. python security/loadtest/mastery_bench.py [repeats]
"""

from __future__ import annotations

import shutil
import statistics
import sys
import tempfile
import time
import tracemalloc
import uuid
import warnings
from datetime import timedelta
from typing import Any

from sqlalchemy import event, select, update

from backend.app.core.clock import FakeClock
from backend.app.db.migrate import upgrade
from backend.app.db.models import (
    AttemptResult,
    Course,
    CourseTopic,
    MasteryEvent,
    Quiz,
    QuizAttempt,
    QuizQuestion,
    TopicAlias,
    User,
)
from backend.app.main import create_app
from backend.app.services.mastery_backfill import backfill
from backend.tests.helpers import make_settings
from backend.tests.m1_base import NoLimiter

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

REPEATS = int(sys.argv[1]) if len(sys.argv) > 1 else 50
SIZES = (0, 10, 100, 1000)
TOPICS = 20


def build(app: Any, clock: FakeClock, events: int) -> tuple[str, str, str]:
    """A user, a course with 20 topics and ``events`` graded answers (with events) in 10-answer attempts."""
    with app.state.session_factory() as session:
        now = clock.now()
        user = User(email=f"bench-{uuid.uuid4().hex[:8]}@example.org", name="Bench", password_hash="x" * 20)
        session.add(user)
        session.flush()
        course = Course(owner_id=user.id, name="Bench course", archived=False)
        session.add(course)
        session.flush()
        quiz = Quiz(owner_id=user.id, course_id=course.id, title="Bench", status="ready", requested_count=10,
                    question_count=10, question_types=["mcq"], generation=0)
        session.add(quiz)
        session.flush()
        topics = []
        for n in range(TOPICS):
            topic = CourseTopic(owner_id=user.id, course_id=course.id, canonical_name=f"Topic {n}",
                                normalized_key=f"topic {n}", status="active", created_at=now, updated_at=now)
            session.add(topic)
            session.flush()
            topics.append(topic.id)
            session.add(QuizQuestion(quiz_id=quiz.id, owner_id=user.id, position=n, type="mcq", stem="s",
                                     options=["a", "b", "c", "d"], topic=f"Topic {n}", difficulty="medium",
                                     cognitive_level="remember", topic_id=topic.id))
        per_attempt = 10
        for a in range((events + per_attempt - 1) // per_attempt):
            attempt = QuizAttempt(owner_id=user.id, course_id=course.id, quiz_id=quiz.id, quiz_generation=0,
                                  status="submitted", question_ids=[], started_at=now,
                                  submitted_at=now - timedelta(hours=7 * a), score=0, max_score=per_attempt,
                                  created_at=now, updated_at=now)
            session.add(attempt)
            session.flush()
            for i in range(min(per_attempt, events - a * per_attempt)):
                t = (i * i + a) % TOPICS  # uneven coverage
                result = AttemptResult(attempt_id=attempt.id, owner_id=user.id, question_id=str(uuid.uuid4()),
                                       position=i, type="mcq", stem="s", options=None, topic=f"Topic {t}",
                                       difficulty=("easy", "medium", "hard")[i % 3], cognitive_level="remember",
                                       answered=True, correct=(i + a) % 3 != 0, evidence="e")
                session.add(result)
                session.flush()
                session.add(MasteryEvent(
                    owner_id=user.id, course_id=course.id, topic_id=topics[t], quiz_id=quiz.id, attempt_id=attempt.id,
                    attempt_result_id=result.id, question_id=result.question_id, observed_at=attempt.submitted_at,
                    correct=result.correct, answered=True, earned_points=float(result.correct), possible_points=1.0,
                    question_type="mcq", difficulty=result.difficulty, cognitive_level="remember",
                    event_type="graded_answer", evidence_version="evidence_v1", created_at=now))
        session.commit()
        return user.id, course.id, topics[0]


def timed(client: Any, path: str, headers: dict[str, str]) -> tuple[list[float], Any]:
    times, last = [], None
    for _ in range(REPEATS):
        start = time.perf_counter()
        response = client.get(path, headers=headers)
        times.append((time.perf_counter() - start) * 1000)
        assert response.status_code == 200, response.text
        last = response.json()
    return times, last


def p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, round(0.95 * (len(ordered) - 1)))]


def main() -> None:
    print("| Events | Overview p50 / p95 ms | Detail p50 / p95 ms | SQL per overview | SQL per detail | Peak memory "
          "per overview KiB | Deterministic |")
    print("|---|---|---|---|---|---|---|")
    for size in SIZES:
        tmp = tempfile.mkdtemp(prefix="intellistudy-bench-")
        try:
            settings = make_settings(tmp)
            upgrade(settings.database_url)
            clock = FakeClock()
            app = create_app(settings, rate_limiter=NoLimiter(), clock=clock)
            user_id, course_id, topic_id = build(app, clock, size)
            token = app.state.auth._tokens.issue(user_id).token
            headers = {"Authorization": f"Bearer {token}"}
            statements: list[str] = []
            event.listen(app.state.engine, "before_cursor_execute", lambda *a, out=statements: out.append(a[2]))
            with TestClient(app, base_url="https://testserver") as client:
                overview_path = f"/api/v1/courses/{course_id}/mastery"
                detail_path = f"/api/v1/courses/{course_id}/mastery/topics/{topic_id}"
                if size == 0:  # no evidence: topics exist through their questions; the topic route still answers
                    detail_path = overview_path
                statements.clear()
                client.get(overview_path, headers=headers)
                sql_overview = len(statements)
                statements.clear()
                client.get(detail_path, headers=headers)
                sql_detail = len(statements)
                tracemalloc.start()
                client.get(overview_path, headers=headers)
                peak = tracemalloc.get_traced_memory()[1] // 1024
                tracemalloc.stop()
                o_times, first = timed(client, overview_path, headers)
                d_times, _ = timed(client, detail_path, headers)
                _, again = timed(client, overview_path, headers)
                deterministic = {**first, "computed_at": None} == {**again, "computed_at": None}
            print(f"| {size} | {statistics.median(o_times):.1f} / {p95(o_times):.1f} | {statistics.median(d_times):.1f} / "
                  f"{p95(d_times):.1f} | {sql_overview} | {sql_detail} | {peak} | {deterministic} |")
            if size == 1000:
                with app.state.session_factory() as session:  # the state before a backfill
                    session.execute(MasteryEvent.__table__.delete())
                    session.execute(update(QuizQuestion).values(topic_id=None))
                    session.commit()
                start = time.perf_counter()
                report = backfill(app.state.session_factory, clock)
                backfill_s = time.perf_counter() - start
                start = time.perf_counter()
                again_report = backfill(app.state.session_factory, clock)
                rerun_s = time.perf_counter() - start
                from backend.tests.test_g6_course_summaries import _migrate_to
                start = time.perf_counter()
                _migrate_to(settings.database_url, "0009_atomic_generation_dedup", down=True)
                down_s = time.perf_counter() - start
                start = time.perf_counter()
                _migrate_to(settings.database_url, "head")
                up_s = time.perf_counter() - start
                with app.state.session_factory() as session:
                    left = session.scalar(select(QuizQuestion.id).limit(1))
                print(f"\nBackfill, 1000 answers: {backfill_s:.2f} s, {report.events_created} events, "
                      f"{report.questions_mapped} questions mapped; idempotent rerun: {rerun_s:.2f} s, "
                      f"{again_report.events_created} created")
                print(f"Migration with that data: 0010 -> 0009 {down_s:.2f} s, 0009 -> 0010 {up_s:.2f} s "
                      f"(data kept: {left is not None}; aliases {TopicAlias.__tablename__} recreated empty)")
            app.state.engine.dispose()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
