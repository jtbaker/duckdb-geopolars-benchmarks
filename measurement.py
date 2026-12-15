from collections.abc import Callable, Sequence
from dataclasses import dataclass
from statistics import median
from typing import Literal, Protocol, TypedDict

from profiling import ResourceUsage, measure_resources

type Engine = Literal["duckdb", "geopolars"]
type Storage = Literal["local_resident", "remote_scan", "staged_scan"]
type Workload = Literal[
    "load_csv_points",
    "load_geoparquet_polygons",
    "point_in_polygon_join",
    "grouped_polygon_area",
    "load_taxi_zones",
    "taxi_centroid_join",
    "taxi_grouped_area",
]
type CheckResult = int | Sequence[tuple[object, ...]]
type StorageMode = Literal["local", "matrix"]


class Config(TypedDict):
    points: int
    zones: int
    seed: int
    threads: int
    trials: int
    warmups: int
    storage: StorageMode


class Measurement(TypedDict):
    workload: Workload
    engine: Engine
    method: str
    median_ms: float
    samples_ms: list[float]
    resource_samples: list[ResourceUsage]
    storage: Storage


class Transfer(TypedDict):
    source: str
    download_ms: float
    resources: ResourceUsage
    bytes: int
    sha256: str


class Host(TypedDict):
    os: str
    os_label: str
    release: str
    arch: str
    cpu: str | None
    logical_cpus: int | None
    memory_bytes: int | None


class BenchmarkResult(TypedDict):
    versions: dict[str, str]
    input_bytes: dict[str, int]
    benchmarks: list[Measurement]
    transfer: Transfer | None


class Report(BenchmarkResult):
    config: Config
    host: Host
    started_at_utc: str


@dataclass(frozen=True)
class Job[T]:
    engine: Engine
    method: str
    run: Callable[[], T]
    check: Callable[[T], CheckResult]
    prepare: Callable[[], object] | None = None


class Measure(Protocol):
    def __call__[DuckResult, PolarsResult](
        self,
        name: Workload,
        jobs: tuple[Job[DuckResult], Job[PolarsResult]],
        expected: CheckResult,
        /,
    ) -> PolarsResult: ...


def run_case[DuckResult, PolarsResult](
    name: Workload,
    jobs: tuple[Job[DuckResult], Job[PolarsResult]],
    expected: CheckResult,
    *,
    storage: Storage,
    trials: int,
    warmups: int,
) -> tuple[list[Measurement], PolarsResult]:
    duck, polars = jobs
    samples: dict[str, list[float]] = {job.method: [] for job in jobs}
    resources: dict[str, list[ResourceUsage]] = {job.method: [] for job in jobs}
    duck_output: list[DuckResult] = []
    polars_output: list[PolarsResult] = []

    def sample[T](job: Job[T], output: list[T], trial: int) -> None:
        output.clear()
        if job.prepare is not None:
            job.prepare()
        if trial >= warmups:
            result, elapsed_ms, usage = measure_resources(job.run)
            samples[job.method].append(elapsed_ms)
            resources[job.method].append(usage)
        else:
            result = job.run()
        if job.check(result) != expected:
            raise RuntimeError(
                f"{name} ({job.method}): result differs from fixture oracle"
            )
        output.append(result)

    for i in range(warmups + trials):
        if i % 2 == 0:
            sample(duck, duck_output, i)
            sample(polars, polars_output, i)
        else:
            sample(polars, polars_output, i)
            sample(duck, duck_output, i)

    records: list[Measurement] = [
        {
            "workload": name,
            "engine": job.engine,
            "method": job.method,
            "median_ms": median(samples[job.method]),
            "samples_ms": samples[job.method],
            "resource_samples": resources[job.method],
            "storage": storage,
        }
        for job in jobs
    ]
    return records, polars_output[0]
