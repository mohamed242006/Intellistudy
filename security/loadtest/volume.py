"""Volume follow-up (docs/PERFORMANCE_AND_CAPACITY.md §9): many courses, a long conversation, lifecycle and cardinality.

In process, on a throwaway SQLite database (never the development database), metadata rows only:

1. 100 courses for one user, and 10 users x 10 courses: the course list paged at 50 (complete, no duplicates,
   statements per page constant).
2. One conversation of 2,000 messages: latency and response size of GET /conversations/{id} (it returns every
   message; there is no pagination).
3. Lifecycle: delete the extra-large course (1,000 documents, 200 quizzes, 50 x 400 messages, 10,000 events)
   through the API; time it; then count rows left in every table that references the course, its quizzes,
   attempts, conversations or topics (orphans must be 0).
4. Metric labels in use after all of it (the registry is process wide), and the database size.

Usage: PYTHONPATH=. python security/loadtest/volume.py
"""

from __future__ import annotations

import os
import shutil
import statistics
import tempfile
import time
import warnings
from datetime import timedelta
from typing import Any

from sqlalchemy import event, func, select, text

from backend.app.core.clock import FakeClock
from backend.app.core.metrics import REGISTRY
from backend.app.db.migrate import upgrade
from backend.app.db.models import Conversation, Course, Message, User
from backend.app.main import create_app
from backend.tests.helpers import make_settings
from backend.tests.m1_base import NoLimiter
from security.loadtest.query_counts import VOLUMES, build

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient


def timed(client: Any, method: str, path: str, headers: dict[str, str], repeats: int = 10) -> tuple[float, int, Any]:
    times, last = [], None
    for _ in range(repeats):
        start = time.perf_counter()
        last = client.request(method, path, headers=headers)
        times.append((time.perf_counter() - start) * 1000)
    assert last is not None and last.status_code < 300, (path, last.status_code if last else None)
    return statistics.median(times), len(last.content), last


def main() -> None:
    tmp = tempfile.mkdtemp(prefix="intellistudy-volume-")
    try:
        settings = make_settings(tmp)
        upgrade(settings.database_url)
        clock = FakeClock()
        app = create_app(settings, rate_limiter=NoLimiter(), clock=clock)
        ids = build(app, clock, *VOLUMES["xlarge"])
        token = app.state.auth._tokens.issue(ids["user"]).token
        headers = {"Authorization": f"Bearer {token}"}
        statements: list[str] = []
        event.listen(app.state.engine, "before_cursor_execute", lambda *a, out=statements: out.append(a[2]))
        now = clock.now()
        with app.state.session_factory() as s:
            s.add_all(Course(owner_id=ids["user"], name=f"Extra {n:03d}", archived=False) for n in range(99))
            others = [User(email=f"vol-{n}@example.org", name=f"V{n}", password_hash="x" * 20) for n in range(10)]
            s.add_all(others)
            s.flush()
            s.add_all(Course(owner_id=u.id, name=f"{u.name} {k}", archived=False) for u in others for k in range(10))
            long_chat = Conversation(owner_id=ids["user"], course_id=ids["course"], title="Long", created_at=now,
                                     updated_at=now)
            s.add(long_chat)
            s.flush()
            s.add_all(Message(conversation_id=long_chat.id, owner_id=ids["user"], question=f"Q {m}",
                              state="answered", text="An answer that cites its source [1]." * 3, citations=[],
                              missing_terms=[], nearest=[], warnings=[], model="stub",
                              created_at=now + timedelta(seconds=m), updated_at=now) for m in range(2000))
            s.commit()
        with TestClient(app, base_url="https://testserver") as client:
            print("## Course list, 100 courses for one user (10 other users hold 10 each)")
            seen: list[str] = []
            per_page: list[int] = []
            for offset in (0, 50, 100):
                statements.clear()
                ms, size, response = timed(client, "GET", f"/api/v1/courses?limit=50&offset={offset}", headers)
                per_page.append(len(statements) // 10)
                seen.extend(c["id"] for c in response.json()["items"])
                print(f"- offset {offset}: {len(response.json()['items'])} items, {ms:.1f} ms median, "
                      f"{size / 1024:.1f} KiB, {per_page[-1]} statements")
            print(f"- pages complete: {len(seen)} ids, {len(set(seen))} distinct; statements per page {set(per_page)}")
            print("\n## One conversation of 2,000 messages (no pagination)")
            ms, size, _ = timed(client, "GET", f"/api/v1/conversations/{long_chat.id}", headers, repeats=5)
            print(f"- GET /conversations/{{id}}: {ms:.0f} ms median, {size / 1024:.0f} KiB")
            print("\n## Lifecycle: delete the extra-large course")
            db_file = settings.database_url.removeprefix("sqlite:///")
            before_size = os.path.getsize(db_file)
            start = time.perf_counter()
            deleted = client.delete(f"/api/v1/courses/{ids['course']}", headers=headers)
            took = time.perf_counter() - start
            print(f"- DELETE /courses/{{id}}: HTTP {deleted.status_code} in {took:.2f} s")
            with app.state.engine.connect() as connection:
                left = {}
                for table, column in (("documents", "course_id"), ("quizzes", "course_id"),
                                      ("conversations", "course_id"), ("course_topics", "course_id"),
                                      ("course_summaries", "course_id"), ("summaries", "course_id"),
                                      ("mastery_events", "course_id"), ("quiz_attempts", "course_id"),
                                      ("generation_jobs", "course_id")):
                    left[table] = connection.execute(text(f"select count(*) from {table} where {column} = :c"),
                                                     {"c": ids["course"]}).scalar()
                orphans = {
                    "quiz_questions": "select count(*) from quiz_questions where quiz_id not in (select id from quizzes)",
                    "quiz_answer_keys": "select count(*) from quiz_answer_keys where quiz_id not in (select id from quizzes)",
                    "quiz_sources": "select count(*) from quiz_sources where quiz_id not in (select id from quizzes)",
                    "attempt_results": "select count(*) from attempt_results where attempt_id not in "
                                       "(select id from quiz_attempts)",
                    "messages": "select count(*) from messages where conversation_id not in (select id from conversations)",
                    "topic_aliases": "select count(*) from topic_aliases where topic_id not in (select id from course_topics)",
                }
                for name, query in orphans.items():
                    left[name] = connection.execute(text(query)).scalar()
                remaining = connection.execute(select(func.count()).select_from(Course)).scalar()
            print(f"- rows left for the deleted course, and orphans: {left}")
            print(f"- other courses kept: {remaining}; database {before_size / 1048576:.1f} MiB before the delete")
        labels = REGISTRY.label_values()
        routes = {v for v in labels if v.startswith("/api/")}
        print(f"\n## Metric labels after the run: {len(labels)} distinct values, {len(routes)} route templates")
        app.state.engine.dispose()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
