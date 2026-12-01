"""Summarise a load run: per stage, throughput, p50/p95/p99, error rate and status codes, plus CPU and memory.

Usage: report.py LOAD_CSV_OR_GLOB [SAMPLES_CSV PID=label ...]   Prints Markdown tables. A glob (quoted) merges the
per-process files of a --processes run.
"""

from __future__ import annotations

import csv
import glob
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



rows: list[dict[str, str]] = []
for path in sorted(glob.glob(sys.argv[1]) or [sys.argv[1]]):  # LOAD_OUT, or LOAD_OUT.* from --processes runs
    with open(path, newline="") as handle:
        rows.extend(r for r in csv.DictReader(handle) if r["t"].replace(".", "", 1).isdigit())  # skip stray headers
rows.sort(key=lambda r: float(r["t"]))
stages: dict[str, list[dict[str, str]]] = defaultdict(list)
order: list[str] = []
for row in rows:
    if row["stage"] not in stages:
        order.append(row["stage"])
    stages[row["stage"]].append(row)

print("| Stage | Requests | Req/s | p50 ms | p90 ms | p95 ms | p99 ms | max ms | Errors | Status codes |")
print("|---|---|---|---|---|---|---|---|---|---|")
windows: dict[str, tuple[float, float]] = {}
for name in order:
    group = stages[name]
    times = [float(r["t"]) for r in group]
    windows[name] = (min(times), max(times))
    span = max(max(times) - min(times), 1.0)
    ms = [float(r["ms"]) for r in group]
    codes = Counter(r["status"] for r in group)
    errors = sum(n for code, n in codes.items() if not code.isdigit() or not 200 <= int(code) < 300)
    print(f"| {name} | {len(group)} | {len(group) / span:.1f} | {percentile(ms, .5):.0f} | {percentile(ms, .9):.0f} "
          f"| {percentile(ms, .95):.0f} | {percentile(ms, .99):.0f} | {max(ms):.0f} | {100 * errors / len(group):.2f}% | "
          f"{', '.join(f'{c}: {n}' for c, n in sorted(codes.items()))} |")

# per endpoint class (the "class: METHOD path" prefix the student and active flows use), so cheap reads, database
# reads, polling, writes and generation are never blended into one aggregate
classes = sorted({r["name"].split(":", 1)[0] for r in rows if ":" in r["name"]})
if classes:
    print()
    print("| Stage | Class | Requests | Req/s | p50 ms | p95 ms | p99 ms | max ms | Errors |")
    print("|---|---|---|---|---|---|---|---|---|")
    for name in order:
        start, end = windows[name]
        span = max(end - start, 1.0)
        for cls in classes:
            group = [r for r in stages[name] if r["name"].startswith(cls + ":")]
            if not group:
                continue
            ms = [float(r["ms"]) for r in group]
            bad = sum(1 for r in group if not r["status"].isdigit() or not 200 <= int(r["status"]) < 300)
            print(f"| {name} | {cls} | {len(group)} | {len(group) / span:.1f} | {percentile(ms, .5):.0f} | "
                  f"{percentile(ms, .95):.0f} | {percentile(ms, .99):.0f} | {max(ms):.0f} | {100 * bad / len(group):.2f}% |")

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
