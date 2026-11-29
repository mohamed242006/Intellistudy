"""Summarise a load run: per stage, throughput, p50/p95/p99, error rate and status codes, plus CPU and memory.

Usage: report.py LOAD_CSV [SAMPLES_CSV PID=label ...]   Prints Markdown tables.
"""

from __future__ import annotations

import csv
import statistics
import sys
from collections import Counter, defaultdict


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * p
    low = int(k)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (k - low)


with open(sys.argv[1], newline="") as handle:
    rows = list(csv.DictReader(handle))
stages: dict[str, list[dict[str, str]]] = defaultdict(list)
order: list[str] = []
for row in rows:
    if row["stage"] not in stages:
        order.append(row["stage"])
    stages[row["stage"]].append(row)

print("| Stage | Requests | Req/s | p50 ms | p95 ms | p99 ms | Errors | Status codes |")
print("|---|---|---|---|---|---|---|---|")
windows: dict[str, tuple[float, float]] = {}
for name in order:
    group = stages[name]
    times = [float(r["t"]) for r in group]
    windows[name] = (min(times), max(times))
    span = max(max(times) - min(times), 1.0)
    ms = [float(r["ms"]) for r in group]
    codes = Counter(r["status"] for r in group)
    errors = sum(n for code, n in codes.items() if not code.isdigit() or not 200 <= int(code) < 300)
    print(f"| {name} | {len(group)} | {len(group) / span:.1f} | {percentile(ms, .5):.0f} | {percentile(ms, .95):.0f} "
          f"| {percentile(ms, .99):.0f} | {100 * errors / len(group):.2f}% | "
          f"{', '.join(f'{c}: {n}' for c, n in sorted(codes.items()))} |")

if len(sys.argv) > 2:
    labels = dict(arg.split("=", 1) for arg in sys.argv[3:])
    with open(sys.argv[2], newline="") as handle:
        samples = list(csv.DictReader(handle))
    print()
    print("| Stage | " + " | ".join(f"{label} CPU avg / max %" for label in labels.values()) + " | "
          + " | ".join(f"{label} RSS max MiB" for label in labels.values()) + " |")
    print("|---|" + "---|" * (2 * len(labels)))
    for name in order:
        start, end = windows[name]
        cpu_cells, rss_cells = [], []
        for pid in labels:
            inside = [s for s in samples if s["pid"] == pid and start <= float(s["t"]) <= end + 1]
            cpu = [float(s["cpu_percent"]) for s in inside]
            rss = [float(s["rss_mib"]) for s in inside]
            cpu_cells.append(f"{statistics.mean(cpu):.0f} / {max(cpu):.0f}" if cpu else "-")
            rss_cells.append(f"{max(rss):.0f}" if rss else "-")
        print(f"| {name} | " + " | ".join(cpu_cells) + " | " + " | ".join(rss_cells) + " |")
