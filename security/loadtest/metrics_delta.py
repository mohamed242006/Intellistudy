"""What changed in /internal/metrics during a run: counters and histogram counts (with p50/p95 from the buckets),
plus the configuration fingerprint of both snapshots (they must match: a run under two configurations is invalid).

Usage: metrics_delta.py BEFORE_JSON AFTER_JSON   Prints Markdown.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def key(item: dict[str, Any]) -> tuple[str, tuple[tuple[str, str], ...]]:
    return item["name"], tuple(sorted(item["labels"].items()))


def quantile(edges: list[float], counts: list[int], q: float) -> str:
    total = sum(counts)
    if not total:
        return "-"
    target, seen = q * total, 0
    for i, n in enumerate(counts):
        seen += n
        if seen >= target:
            return f"≤ {edges[i]:g}" if i < len(edges) else f"> {edges[-1]:g}"
    return "-"


before, after = (json.loads(Path(path).read_text()) for path in sys.argv[1:3])
fingerprints = {before.get("config", {}).get("fingerprint"), after.get("config", {}).get("fingerprint")}
print(f"Configuration fingerprint: {', '.join(sorted(str(f) for f in fingerprints))}"
      + ("" if len(fingerprints) == 1 else "  **MISMATCH: invalid run**"))
old = {key(c): c["value"] for c in before.get("counters", [])}
print("\n| Counter | Labels | Change |\n|---|---|---|")
for counter in after.get("counters", []):
    change = counter["value"] - old.get(key(counter), 0)
    if change:
        labels = ", ".join(f"{k}={v}" for k, v in sorted(counter["labels"].items()))
        print(f"| {counter['name']} | {labels} | {change:g} |")
old_h = {key(h): h["counts"] for h in before.get("histograms", [])}
print("\n| Histogram | Labels | Observations | p50 ms | p95 ms |\n|---|---|---|---|---|")
for histogram in after.get("histograms", []):
    previous = old_h.get(key(histogram), [0] * len(histogram["counts"]))
    counts = [a - b for a, b in zip(histogram["counts"], previous, strict=True)]
    if sum(counts):
        labels = ", ".join(f"{k}={v}" for k, v in sorted(histogram["labels"].items()))
        print(f"| {histogram['name']} | {labels} | {sum(counts)} | {quantile(histogram['buckets_ms'], counts, .5)} "
              f"| {quantile(histogram['buckets_ms'], counts, .95)} |")
print("\n| Gauge (after) | Value |\n|---|---|")
for name, value in sorted(after.get("gauges", {}).items()):
    print(f"| {name} | {value} |")
