from collections.abc import Callable, Sequence
from itertools import chain
from statistics import fmean
from threading import Event, Thread
from time import perf_counter_ns, process_time_ns
from typing import NamedTuple, TypedDict

import psutil

SAMPLE_INTERVAL_S = 0.01
RESOURCE_HEADERS = ("Avg / peak RSS (MiB)", "Avg / peak CPU (%)")
RESOURCE_NOTE = (
    "CPU uses 100% per logical core. RSS is for the whole benchmark process, including preloaded data. "
    "Peaks are sampled about every 10 ms and at trial boundaries. "
    "Tables report the mean of trial averages and the highest observed trial peak."
)


class ResourceUsage(TypedDict):
    baseline_rss_bytes: int
    avg_rss_bytes: int
    max_rss_bytes: int
    avg_cpu_pct: float
    max_cpu_pct: float
    sample_count: int


class Snapshot(NamedTuple):
    wall_ns: int
    cpu_ns: int
    rss_bytes: int


def measure_resources[T](operation: Callable[[], T]) -> tuple[T, float, ResourceUsage]:
    process = psutil.Process()
    stopped = Event()
    interior: list[Snapshot] = []

    def sample() -> None:
        while not stopped.wait(SAMPLE_INTERVAL_S):
            wall = perf_counter_ns()
            cpu = process_time_ns()
            interior.append(Snapshot(wall, cpu, process.memory_info().rss))

    monitor = Thread(target=sample)
    monitor.start()
    try:
        baseline = process.memory_info().rss
        first = Snapshot(perf_counter_ns(), process_time_ns(), baseline)
        result = operation()
        end_wall, end_cpu = perf_counter_ns(), process_time_ns()
        last = Snapshot(end_wall, end_cpu, process.memory_info().rss)
    finally:
        stopped.set()
        monitor.join()

    elapsed = last.wall_ns - first.wall_ns
    avg_cpu = (last.cpu_ns - first.cpu_ns) * 100 / elapsed
    peak_cpu = avg_cpu
    peak_rss = first.rss_bytes
    weighted_rss = 0
    count = 1
    previous = first
    for point in chain(interior, (last,)):
        if not previous.wall_ns < point.wall_ns <= last.wall_ns:
            continue
        interval = point.wall_ns - previous.wall_ns
        weighted_rss += (previous.rss_bytes + point.rss_bytes) * interval
        peak_rss = max(peak_rss, point.rss_bytes)
        peak_cpu = max(peak_cpu, (point.cpu_ns - previous.cpu_ns) * 100 / interval)
        previous = point
        count += 1

    return (
        result,
        elapsed / 1_000_000,
        {
            "baseline_rss_bytes": first.rss_bytes,
            "avg_rss_bytes": weighted_rss // (2 * elapsed),
            "max_rss_bytes": peak_rss,
            "avg_cpu_pct": avg_cpu,
            "max_cpu_pct": peak_cpu,
            "sample_count": count,
        },
    )


def resource_summary(samples: Sequence[ResourceUsage]) -> tuple[str, str]:
    avg_rss = fmean(sample["avg_rss_bytes"] for sample in samples) / (1 << 20)
    max_rss = max(sample["max_rss_bytes"] for sample in samples) / (1 << 20)
    avg_cpu = fmean(sample["avg_cpu_pct"] for sample in samples)
    max_cpu = max(sample["max_cpu_pct"] for sample in samples)
    return f"{avg_rss:,.1f} / {max_rss:,.1f}", f"{avg_cpu:,.1f} / {max_cpu:,.1f}"
