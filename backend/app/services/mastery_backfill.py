"""Backfill topics and mastery evidence for data that existed before migration 0010 (Sprint 2).

    python -m backend.app.services.mastery_backfill [DATABASE_URL] [--dry-run] [--batch-size N]

Without an argument the URL comes from ``INTELLISTUDY_DATABASE_URL`` (or the demo default), as for the migration
command. Run it only against a database you intend to change, after a backup; ``--dry-run`` writes nothing and reports
what a real run would do.

1. Questions without ``topic_id``: their label is normalised and mapped to the course topic (created on first sight).
   An empty or unusable label stays unmapped: no topic is invented.
2. Submitted attempts with graded answers that have no event: one event per answer, the same as at submission time.

Idempotent and resumable: each batch commits on its own, and a rerun only picks up what is still missing (the unique
constraint on ``attempt_result_id`` guarantees exactly-once evidence). Prints counts only: never answers, question
text, topic labels or user data.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from backend.app.core.clock import Clock, SystemClock
from backend.app.db.migrate import DEFAULT_URL
from backend.app.db.models import AttemptResult, AttemptStatus, MasteryEvent, Quiz, QuizAttempt, QuizQuestion
from backend.app.db.session import create_db_engine
from backend.app.services.mastery import record_attempt_evidence
from backend.app.services.topics import normalize_topic, resolve_topic


@dataclass(slots=True)
class BackfillReport:
    dry_run: bool
    questions_scanned: int = 0
    questions_mapped: int = 0
    questions_unmappable: int = 0
    attempts_scanned: int = 0
    answers_eligible: int = 0
    events_created: int = 0
    events_already_present: int = 0
    answers_unmapped_topic: int = 0
    malformed: int = 0
    failures: int = 0
    seconds: float = 0.0


SessionFactory = Callable[[], Session]


def backfill(make: SessionFactory, clock: Clock, *, dry_run: bool = False, batch_size: int = 200) -> BackfillReport:
    """Run the backfill; ``make`` returns a new Session (for example ``app.state.session_factory``)."""
    started = time.monotonic()
    report = BackfillReport(dry_run=dry_run)
    with make() as session:
        report.answers_eligible = int(session.scalar(select(func.count()).select_from(AttemptResult).join(
            QuizAttempt, QuizAttempt.id == AttemptResult.attempt_id).where(
            QuizAttempt.status == AttemptStatus.SUBMITTED.value)) or 0)
        report.events_already_present = int(session.scalar(select(func.count()).select_from(MasteryEvent)) or 0)
    _map_questions(make, clock, report, dry_run=dry_run, batch_size=batch_size)
    _record_events(make, clock, report, dry_run=dry_run, batch_size=batch_size)
    report.seconds = round(time.monotonic() - started, 3)
    return report


def _map_questions(make: SessionFactory, clock: Clock, report: BackfillReport, *, dry_run: bool, batch_size: int) -> None:
    last = ""  # keyset pagination over (id): resumable and bounded per batch
    while True:
        with make() as session:
            rows = list(session.execute(select(QuizQuestion, Quiz.course_id).join(Quiz, Quiz.id == QuizQuestion.quiz_id)
                                        .where(QuizQuestion.topic_id.is_(None), QuizQuestion.id > last)
                                        .order_by(QuizQuestion.id).limit(batch_size)).tuples())
            if not rows:
                return
            for question, course_id in rows:
                report.questions_scanned += 1
                if normalize_topic(question.topic) is None:
                    report.questions_unmappable += 1
                    continue
                if not dry_run:
                    question.topic_id = resolve_topic(session, clock, owner_id=question.owner_id, course_id=course_id,
                                                      label=question.topic)
                report.questions_mapped += 1
            last = rows[-1][0].id
            if dry_run:
                session.rollback()
            else:
                session.commit()


def _record_events(make: SessionFactory, clock: Clock, report: BackfillReport, *, dry_run: bool, batch_size: int) -> None:
    last = ""
    while True:
        with make() as session:
            missing = exists().where(MasteryEvent.attempt_result_id == AttemptResult.id)
            attempts = list(session.scalars(select(QuizAttempt).where(
                QuizAttempt.status == AttemptStatus.SUBMITTED.value, QuizAttempt.id > last,
                exists().where(AttemptResult.attempt_id == QuizAttempt.id, ~missing))
                .order_by(QuizAttempt.id).limit(batch_size)))
            if not attempts:
                return
            for attempt in attempts:
                report.attempts_scanned += 1
                results = list(session.scalars(select(AttemptResult).where(
                    AttemptResult.attempt_id == attempt.id, AttemptResult.owner_id == attempt.owner_id)
                    .order_by(AttemptResult.position)))
                if attempt.submitted_at is None or any(r.owner_id != attempt.owner_id for r in results):
                    report.malformed += 1
                    continue
                try:
                    with session.begin_nested():
                        created, unmapped = record_attempt_evidence(session, clock, attempt, results)
                        if dry_run:
                            raise _DryRun(created, unmapped)
                except _DryRun as preview:
                    created, unmapped = preview.created, preview.unmapped
                except Exception:  # one bad attempt must not stop the backfill; counted, not logged
                    report.failures += 1
                    continue
                report.events_created += created
                report.answers_unmapped_topic += unmapped
            last = attempts[-1].id
            if dry_run:
                session.rollback()
            else:
                session.commit()


class _DryRun(Exception):
    def __init__(self, created: int, unmapped: int) -> None:
        super().__init__("dry run")
        self.created, self.unmapped = created, unmapped


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.app.services.mastery_backfill")
    parser.add_argument("database_url", nargs="?", default=os.environ.get("INTELLISTUDY_DATABASE_URL", DEFAULT_URL))
    parser.add_argument("--dry-run", action="store_true", help="report what would change; write nothing")
    parser.add_argument("--batch-size", type=int, default=200)
    args = parser.parse_args(argv)
    engine = create_db_engine(args.database_url)
    try:
        report = backfill(lambda: Session(engine), SystemClock(), dry_run=args.dry_run,
                          batch_size=max(1, args.batch_size))
    finally:
        engine.dispose()
    for name, value in asdict(report).items():
        print(f"{name}: {value}")
    return 1 if report.failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
