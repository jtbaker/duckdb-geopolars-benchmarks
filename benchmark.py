import argparse
import json
import os
import platform
from collections.abc import Callable, Iterable, Iterator
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

from measurement import Config, Measurement, Report, StorageMode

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


def comparison_sections(
    report: Report,
) -> Iterator[tuple[str, Iterator[ComparisonRow]]]:
    labels = {
        "local_resident": "Synthetic: local files and preloaded geometry",
        "remote_scan": "NYC taxi zones: direct HTTPS scans",
        "staged_scan": "NYC taxi zones: local scans after download",
    }
    for storage, rows in groupby(report["benchmarks"], key=lambda row: row["storage"]):
        yield labels[storage], comparison_rows(rows)


def comparison_rows(records: Iterable[Measurement]) -> Iterator[ComparisonRow]:
    workload_labels = {
        "load_csv_points": "Load CSV points",
        "load_geoparquet_polygons": "Load GeoParquet",
        "point_in_polygon_join": "Point-in-polygon join",
        "grouped_polygon_area": "Grouped polygon area",
        "load_taxi_zones": "Load GeoParquet",
        "taxi_centroid_join": "Centroid-in-zone join",
        "taxi_grouped_area": "Area by borough",
    }
    for workload, rows in groupby(records, key=lambda row: row["workload"]):
        times = {row["engine"]: row["median_ms"] for row in rows}
        duck, geo = times["duckdb"], times["geopolars"]
        yield workload_labels[workload], duck, geo, f"{duck / geo:,.2f}×"


def settings_rows(report: Report) -> Iterator[tuple[str, str]]:
    config, versions, host = report["config"], report["versions"], report["host"]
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
    yield "Host", f"{host['os']} {host['release']} ({host['arch']})"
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

    details = Table(title="Run settings", box=box.SIMPLE, show_header=False)
    details.add_column(style="bold", no_wrap=True)
    details.add_column()
    for label, value in settings_rows(report):
        details.add_row(label, value)

    console.print()
    console.print(details)


def print_markdown(report: Report) -> None:
    print("## Results\n")
    print("Median wall times in milliseconds. " + COMPARISON_NOTE[0] + "\n")
    for title, rows in comparison_sections(report):
        print(f"### {title}\n")
        print("| Workload | DuckDB (ms) | GeoPolars (ms) | Ratio |")
        print("| --- | ---: | ---: | ---: |")
        for label, duck, geo, ratio in rows:
            duck_ms, geo_ms = f"{duck:,.3f}", f"{geo:,.3f}"
            if duck < geo:
                duck_ms = f"**{duck_ms}**"
            elif geo < duck:
                geo_ms = f"**{geo_ms}**"
            print(f"| {label} | {duck_ms} | {geo_ms} | {ratio} |")
        print()
    print("### Run settings\n")
    print("| Setting | Value |")
    print("| --- | --- |")
    for label, value in settings_rows(report):
        print(f"| {label} | {value} |")
    if transfer := report["transfer"]:
        print(f"\nPublic input: [NYC Taxi Zones GeoParquet]({transfer['source']}).")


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
        help="output format (default: table); JSON includes all trial timings",
    )
    args = parser.parse_args(namespace=Arguments())
    config: Config = {
        "points": args.points,
        "zones": args.zones,
        "seed": args.seed,
        "threads": args.threads,
        "trials": args.trials,
        "warmups": args.warmups,
        "storage": args.storage,
    }

    os.environ["POLARS_MAX_THREADS"] = str(config["threads"])
    from workloads import benchmark

    with TemporaryDirectory(prefix="geo-bench-") as directory:
        result = benchmark(Path(directory), config)

    report: Report = {
        **result,
        "config": config,
        "host": {
            "os": platform.system(),
            "release": platform.release(),
            "arch": platform.machine(),
        },
    }
    if args.format == "json":
        print(json.dumps(report, indent=2))
    elif args.format == "markdown":
        print_markdown(report)
    else:
        print_tables(report)


if __name__ == "__main__":
    main()
