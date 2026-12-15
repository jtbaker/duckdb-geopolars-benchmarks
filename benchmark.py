import argparse
import json
import os
import platform
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

from measurement import Config, Host, Measurement, Report, StorageMode
from profiling import RESOURCE_HEADERS, RESOURCE_NOTE, resource_summary

type ComparisonRow = tuple[str, float, float, str]


class Arguments(argparse.Namespace):
    points: int
    zones: int
    seed: int
    threads: int
    trials: int
    warmups: int
    storage: StorageMode
    format: Literal["table", "markdown", "json"]
    update_readme: bool


def at_least(minimum: int) -> Callable[[str], int]:
    def parse(value: str) -> int:
        number = int(value)
        if number < minimum:
            raise argparse.ArgumentTypeError(f"must be at least {minimum}")
        return number

    return parse


COMPARISON_NOTE = (
    "Ratio = DuckDB / GeoPolars. Above 1 favors GeoPolars.",
    "Join: DuckDB native vs. Polars bbox + GeoPolars `relate`.",
)
STORAGE_LABELS = {
    "local_resident": "Synthetic: local files and preloaded geometry",
    "remote_scan": "NYC taxi zones: direct HTTPS scans",
    "staged_scan": "NYC taxi zones: local scans after download",
}
WORKLOAD_LABELS = {
    "load_csv_points": "Load CSV points",
    "load_geoparquet_polygons": "Load GeoParquet",
    "point_in_polygon_join": "Point-in-polygon join",
    "grouped_polygon_area": "Grouped polygon area",
    "load_taxi_zones": "Load GeoParquet",
    "taxi_centroid_join": "Centroid-in-zone join",
    "taxi_grouped_area": "Area by borough",
}
PROFILE_HEADERS = ("Storage", "Workload", "Engine", *RESOURCE_HEADERS)


def comparison_sections(
    report: Report,
) -> Iterator[tuple[str, Iterator[ComparisonRow]]]:
    for storage, rows in groupby(report["benchmarks"], key=lambda row: row["storage"]):
        yield STORAGE_LABELS[storage], comparison_rows(rows)


def comparison_rows(records: Iterable[Measurement]) -> Iterator[ComparisonRow]:
    for workload, rows in groupby(records, key=lambda row: row["workload"]):
        times = {row["engine"]: row["median_ms"] for row in rows}
        duck, geo = times["duckdb"], times["geopolars"]
        yield WORKLOAD_LABELS[workload], duck, geo, f"{duck / geo:,.2f}×"


def resource_rows(report: Report) -> Iterator[tuple[str, ...]]:
    storage_labels = {
        "local_resident": "Synthetic local",
        "remote_scan": "Taxi HTTPS",
        "staged_scan": "Taxi downloaded",
    }
    engine_labels = {"duckdb": "DuckDB", "geopolars": "GeoPolars"}
    for row in report["benchmarks"]:
        yield (
            storage_labels[row["storage"]],
            WORKLOAD_LABELS[row["workload"]],
            engine_labels[row["engine"]],
            *resource_summary(row["resource_samples"]),
        )
    if transfer := report["transfer"]:
        yield (
            "Taxi HTTPS",
            "One-time download",
            "Shared",
            *resource_summary((transfer["resources"],)),
        )


def host_metadata() -> Host:
    system, release, arch = platform.system(), platform.release(), platform.machine()
    os_label = f"{system} {release}"
    cpu = platform.processor() or None
    memory_bytes = None
    if system == "Darwin":
        if version := platform.mac_ver()[0]:
            os_label = f"macOS {version} (Darwin {release})"
        values = subprocess.run(
            ["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string", "hw.memsize"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.splitlines()
        if len(values) == 2:
            model, memory = values
            cpu = model or cpu
            if memory.isdecimal():
                memory_bytes = int(memory)
    elif system == "Linux":
        try:
            os_label = platform.freedesktop_os_release().get("PRETTY_NAME", os_label)
        except OSError:
            pass
        try:
            with Path("/proc/cpuinfo").open() as info:
                for line in info:
                    key, _, value = line.partition(":")
                    if key.strip() == "model name":
                        cpu = value.strip() or cpu
                        break
        except OSError:
            pass
        pages, page_size = os.sysconf("SC_PHYS_PAGES"), os.sysconf("SC_PAGE_SIZE")
        if pages > 0 and page_size > 0:
            memory_bytes = pages * page_size
    return {
        "os": system,
        "os_label": os_label,
        "release": release,
        "arch": arch,
        "cpu": cpu,
        "logical_cpus": os.cpu_count(),
        "memory_bytes": memory_bytes,
    }


def settings_rows(report: Report) -> Iterator[tuple[str, str]]:
    config, versions, host = report["config"], report["versions"], report["host"]
    yield "Run started (UTC)", report["started_at_utc"]
    yield "Platform", f"{host['os_label']}, {host['arch']}"
    cpu = [host["cpu"]] if host["cpu"] else []
    if host["logical_cpus"] is not None:
        cpu.append(f"{host['logical_cpus']:,} logical CPUs")
    if cpu:
        yield "CPU", ", ".join(cpu)
    if host["memory_bytes"] is not None:
        yield "Memory", f"{host['memory_bytes'] / (1 << 30):,.1f} GiB"
    yield (
        "Input",
        f"{config['points']:,} points, {config['zones']:,} zones, seed {config['seed']}",
    )
    yield (
        "Sampling",
        (
            f"Trials: {config['trials']}, warm-ups: {config['warmups']}, threads: {config['threads']}"
        ),
    )
    yield "Engines", f"DuckDB {versions['duckdb']}, GeoPolars {versions['geopolars']}"
    yield (
        "Runtime",
        (
            f"Python {versions['python']}, Polars {versions['polars']}, PyArrow {versions['pyarrow']}"
        ),
    )
    yield (
        "Synthetic files",
        ", ".join(
            f"{name}: {size:,} B" for name, size in report["input_bytes"].items()
        ),
    )
    if transfer := report["transfer"]:
        yield (
            "One-time download",
            f"{transfer['bytes']:,} B in {transfer['download_ms']:,.1f} ms",
        )


def print_tables(report: Report) -> None:
    console = Console()
    for title, rows in comparison_sections(report):
        comparison = Table(title=f"{title} (ms)", box=box.SIMPLE_HEAVY)
        comparison.add_column("Workload", overflow="fold")
        for label in ("DuckDB", "GeoPolars", "Ratio"):
            comparison.add_column(label, justify="right", no_wrap=True)
        for label, duck, geo, ratio in rows:
            comparison.add_row(
                label,
                Text(f"{duck:,.3f}", style="bold green" if duck < geo else ""),
                Text(f"{geo:,.3f}", style="bold green" if geo < duck else ""),
                ratio,
            )
        console.print(comparison)
    console.print("\n".join(COMPARISON_NOTE).replace("`", ""))

    resources = Table(
        title="Synthetic and taxi zone CPU and memory", box=box.SIMPLE_HEAVY
    )
    for header in PROFILE_HEADERS[:3]:
        resources.add_column(header, overflow="fold")
    for header in PROFILE_HEADERS[3:]:
        resources.add_column(header, justify="right", no_wrap=True)
    for row in resource_rows(report):
        resources.add_row(*row)
    console.print(resources)
    console.print(RESOURCE_NOTE)

    details = Table(title="Run settings", box=box.SIMPLE, show_header=False)
    details.add_column(style="bold", no_wrap=True)
    details.add_column()
    for label, value in settings_rows(report):
        details.add_row(label, value)

    console.print()
    console.print(details)


def markdown_lines(report: Report, extra_sections: Iterable[str] = ()) -> Iterator[str]:
    yield "## Results\n"
    yield "Median wall times in milliseconds. " + COMPARISON_NOTE[0] + "\n"
    for title, rows in comparison_sections(report):
        yield f"### {title}\n"
        yield "| Workload | DuckDB (ms) | GeoPolars (ms) | Ratio |"
        yield "| --- | ---: | ---: | ---: |"
        for label, duck, geo, ratio in rows:
            duck_ms, geo_ms = f"{duck:,.3f}", f"{geo:,.3f}"
            if duck < geo:
                duck_ms = f"**{duck_ms}**"
            elif geo < duck:
                geo_ms = f"**{geo_ms}**"
            yield f"| {label} | {duck_ms} | {geo_ms} | {ratio} |"
        yield ""
    yield "### Synthetic and taxi zone CPU and memory\n"
    yield RESOURCE_NOTE + "\n"
    yield "| " + " | ".join(PROFILE_HEADERS) + " |"
    yield "| --- | --- | --- | ---: | ---: |"
    for row in resource_rows(report):
        yield "| " + " | ".join(row) + " |"
    yield ""
    yield from extra_sections
    yield "### Run settings\n"
    yield "| Setting | Value |"
    yield "| --- | --- |"
    for label, value in settings_rows(report):
        yield f"| {label} | {value} |"
    if transfer := report["transfer"]:
        yield f"\nPublic input: [NYC Taxi Zones GeoParquet]({transfer['source']})."
        yield f"\nDownloaded file SHA-256: `{transfer['sha256']}`."


def update_readme(path: Path, markdown: str) -> None:
    start, end = "<!-- benchmark:start -->", "<!-- benchmark:end -->"
    current = path.read_text(encoding="utf-8")
    before, _, rest = current.partition(start)
    _, closing, after = rest.partition(end)
    if not closing or current.count(start) != 1 or current.count(end) != 1:
        raise ValueError(f"{path.name} must have one ordered pair of benchmark markers")
    with TemporaryDirectory(dir=path.parent) as directory:
        replacement = Path(directory) / path.name
        replacement.write_text(
            f"{before}{start}\n\n{markdown.rstrip()}\n\n{end}{after}", encoding="utf-8"
        )
        replacement.chmod(path.stat().st_mode)
        replacement.replace(path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark DuckDB against GeoPolars.")
    parser.add_argument("--points", type=at_least(1), default=100_000)
    parser.add_argument("--zones", type=at_least(1), default=1_024)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--threads", type=at_least(1), default=4)
    parser.add_argument("--trials", type=at_least(1), default=5)
    parser.add_argument("--warmups", type=at_least(0), default=1)
    parser.add_argument(
        "--storage",
        choices=("local", "matrix"),
        default="local",
        help="local synthetic baseline, or also compare HTTPS and downloaded GeoParquet",
    )
    parser.add_argument(
        "--format",
        choices=("table", "markdown", "json"),
        default="table",
        help="output format (default: table); JSON includes per-trial timings and resource usage",
    )
    parser.add_argument(
        "--update-readme",
        action="store_true",
        help="run all workloads, including Overture range scans, and refresh README.md",
    )
    args = parser.parse_args(namespace=Arguments())
    config: Config = {
        "points": args.points,
        "zones": args.zones,
        "seed": args.seed,
        "threads": args.threads,
        "trials": args.trials,
        "warmups": args.warmups,
        "storage": "matrix" if args.update_readme else args.storage,
    }

    os.environ["POLARS_MAX_THREADS"] = str(config["threads"])
    from workloads import benchmark

    host = host_metadata()
    started_at_utc = datetime.now(UTC).isoformat(timespec="seconds")
    with TemporaryDirectory(prefix="geo-bench-") as directory:
        result = benchmark(Path(directory), config)

    report: Report = {
        **result,
        "config": config,
        "host": host,
        "started_at_utc": started_at_utc,
    }
    if args.update_readme:
        import range_benchmark

        scans = range_benchmark.run_trials(
            config["trials"], config["threads"], warmups=config["warmups"]
        )
        markdown = "\n".join(
            markdown_lines(report, range_benchmark.markdown_lines(scans))
        )
        path = Path(__file__).with_name("README.md")
        update_readme(path, markdown)
        print(f"Updated {path.name}", file=sys.stderr)

        if args.format == "json":
            print(
                json.dumps(
                    {
                        **report,
                        "range_scan": range_benchmark.json_data(scans, host),
                    },
                    indent=2,
                )
            )
        elif args.format == "markdown":
            print(markdown)
        else:
            print_tables(report)
            range_benchmark.print_table(scans)
    elif args.format == "json":
        print(json.dumps(report, indent=2))
    elif args.format == "markdown":
        print("\n".join(markdown_lines(report)))
    else:
        print_tables(report)


if __name__ == "__main__":
    main()
