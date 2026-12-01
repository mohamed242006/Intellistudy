"""Sample CPU and resident memory of the isolated stack's processes once a second (Linux /proc).

Usage: sample.py OUT_CSV PID [PID...]   Stops when every PID has exited or on SIGTERM. CPU is percent of one core,
including the process's descendants that have exited (the parser sandboxes). Also records open file descriptors and
threads (leak trends in soak runs) and, when SAMPLE_DB is set, the size of that SQLite file and its -wal file.
"""

from __future__ import annotations

import csv
import os
import signal
import sys
import threading
import time

out, pids = sys.argv[1], [int(p) for p in sys.argv[2:]]
ticks = os.sysconf("SC_CLK_TCK")
stopped = threading.Event()
signal.signal(signal.SIGTERM, lambda *_: stopped.set())


def stat(pid: int) -> tuple[float, int] | None:
    try:
        with open(f"/proc/{pid}/stat") as handle:
            fields = handle.read().rsplit(")", 1)[1].split()
        cpu = sum(int(x) for x in fields[11:15]) / ticks  # utime, stime, cutime, cstime
        rss = int(fields[21]) * os.sysconf("SC_PAGE_SIZE")
        return cpu, rss
    except (FileNotFoundError, ProcessLookupError, IndexError):
        return None


DB = os.environ.get("SAMPLE_DB", "")


def _count(path: str) -> int:
    try:
        return len(os.listdir(path))
    except OSError:
        return -1


def _size(path: str) -> str:
    try:
        return f"{os.path.getsize(path) / 1048576:.2f}" if path else ""
    except OSError:
        return "0"


previous: dict[int, float] = {}
with open(out, "w", newline="") as handle:
    writer = csv.writer(handle)
    writer.writerow(["t", "pid", "cpu_percent", "rss_mib", "fds", "threads", "db_mib", "wal_mib"])
    last = time.monotonic()
    while not stopped.is_set():
        time.sleep(1)
        now = time.monotonic()
        alive = 0
        for pid in pids:
            sample = stat(pid)
            if sample is None:
                continue
            alive += 1
            cpu, rss = sample
            if pid in previous:
                writer.writerow([f"{time.time():.1f}", pid, f"{100 * (cpu - previous[pid]) / (now - last):.1f}",
                                 f"{rss / 1048576:.1f}", _count(f"/proc/{pid}/fd"), _count(f"/proc/{pid}/task"),
                                 _size(DB), _size(DB + "-wal")])
            previous[pid] = cpu
        handle.flush()
        last = now
        if not alive:
            break
