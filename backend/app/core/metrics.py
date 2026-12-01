"""Process metrics registry (docs/PERFORMANCE_AND_CAPACITY.md, "Observability").

One registry per process, because everything it measures is per process: the rate limits, the admission slots, the
two job runners and the database engine. Read by ``GET /internal/metrics`` (loopback only, off by default).

Labels are fixed vocabularies only: request classes, route templates with ids replaced, job kinds, outcomes, SQL verbs.
Never user, course or document ids, paths, file names, tokens, queries or SQL text (high cardinality and private).
Tests read deltas (``value`` / ``count`` before and after), because the registry outlives any one app.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

#: request latency (ms)
LATENCY_BUCKETS_MS: tuple[float, ...] = (5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 30000)
#: database statements, transactions and pool waits (ms)
DB_BUCKETS_MS: tuple[float, ...] = (0.1, 0.25, 0.5, 1, 2.5, 5, 10, 25, 50, 100, 250, 1000, 5000)
#: job queue waits and execution (ms): up to an hour
JOB_BUCKETS_MS: tuple[float, ...] = (100, 500, 1000, 5000, 10000, 30000, 60000, 300000, 900000, 1800000, 3600000)
#: event-loop lag (ms)
LAG_BUCKETS_MS: tuple[float, ...] = (1, 2, 5, 10, 25, 50, 100, 250, 1000)

Key = tuple[str, tuple[tuple[str, str], ...]]


@dataclass
class Metrics:
    """Process-local counters, histograms and on-demand gauges. Thread safe."""

    counters: dict[Key, float] = field(default_factory=dict)
    histograms: dict[Key, list[int]] = field(default_factory=dict)
    edges: dict[Key, tuple[float, ...]] = field(default_factory=dict)
    sums: dict[Key, float] = field(default_factory=dict)
    gauges: dict[str, Callable[[], float]] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)
    started: float = field(default_factory=time.time)

    def inc(self, name: str, value: float = 1, /, **labels: str) -> None:
        key = (name, tuple(sorted(labels.items())))
        with self.lock:
            self.counters[key] = self.counters.get(key, 0.0) + value

    def observe(self, name: str, ms: float, buckets: Sequence[float] = LATENCY_BUCKETS_MS, **labels: str) -> None:
        key = (name, tuple(sorted(labels.items())))
        with self.lock:
            edges = self.edges.setdefault(key, tuple(buckets))
            counts = self.histograms.setdefault(key, [0] * (len(edges) + 1))
            index = next((i for i, edge in enumerate(edges) if ms <= edge), len(edges))
            counts[index] += 1
            self.sums[key] = self.sums.get(key, 0.0) + ms

    # ------------------------------------------------------------------------------------------ readers
    def value(self, name: str, **labels: str) -> float:
        """A counter's value (0 when never incremented)."""
        with self.lock:
            return self.counters.get((name, tuple(sorted(labels.items()))), 0.0)

    def count(self, name: str, **labels: str) -> int:
        """How many observations a histogram holds (0 when none)."""
        with self.lock:
            return sum(self.histograms.get((name, tuple(sorted(labels.items()))), []))

    def label_values(self) -> set[str]:
        """Every label value in use (tests check that none is an id, a path or a token)."""
        with self.lock:
            keys = list(self.counters) + list(self.histograms)
        return {value for _, labels in keys for _, value in labels}

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            counters = [{"name": n, "labels": dict(lbl), "value": v} for (n, lbl), v in sorted(self.counters.items())]
            histograms = [{"name": n, "labels": dict(lbl), "buckets_ms": list(self.edges[(n, lbl)]),
                           "counts": list(c), "count": sum(c), "sum_ms": round(self.sums.get((n, lbl), 0.0), 3)}
                          for (n, lbl), c in sorted(self.histograms.items())]
            readers = dict(self.gauges)
        gauges: dict[str, float] = {}
        for name, read in readers.items():
            try:
                gauges[name] = read()
            except Exception:  # a gauge must never break the endpoint
                gauges[name] = -1
        return {"uptime_seconds": round(time.time() - self.started, 1), "counters": counters,
                "histograms": histograms, "gauges": gauges}


REGISTRY = Metrics()

#: bounded vocabulary of job kinds (generation kinds plus document processing)
JOB_KINDS = frozenset({"summary", "course_summary", "quiz", "processing"})
#: terminal outcomes: each job records exactly one of these
JOB_OUTCOMES = frozenset({"completed", "failed", "timed_out", "cancelled"})


def job_event(event: str, kind: str, *, outcome: str = "", reason: str = "") -> None:
    """Count a job lifecycle event. ``kind`` outside the vocabulary becomes ``other`` (never free text)."""
    labels = {"kind": kind if kind in JOB_KINDS else "other"}
    if outcome:
        labels["outcome"] = outcome if outcome in JOB_OUTCOMES else "failed"
    if reason:
        labels["reason"] = reason
    REGISTRY.inc(f"jobs_{event}_total", 1, **labels)
