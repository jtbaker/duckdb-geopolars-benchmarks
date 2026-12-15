import argparse
import io
import json
import os
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from typing import TypedDict, cast

import duckdb
import niquests
import pyarrow as pa
import pyarrow.parquet as pq
from rich.console import Console
from rich.table import Table

from measurement import Host
from profiling import (
    RESOURCE_HEADERS,
    RESOURCE_NOTE,
    ResourceUsage,
    measure_resources,
    resource_summary,
)

RELEASE = "2026-11-18.0"
CATALOG_URL = f"https://stac.overturemaps.org/{RELEASE}/collections.parquet"
type BBox = tuple[float, float, float, float]
VIEWPORTS: tuple[tuple[str, BBox, int], ...] = (
    ("New York", (-73.94, 40.72, -73.90, 40.76), 16_192),
    ("London", (-0.13, 51.49, -0.07, 51.53), 17_921),
    ("Tokyo", (139.75, 35.66, 139.78, 35.69), 10_284),
)
# Catalog file envelopes can be rounded to Float32. Widen only the file-level test.
CATALOG_PADDING = 0.00002
DUCK_QUERY = """
    SELECT count(*) FROM read_parquet(?)
    WHERE bbox.xmin <= ? AND bbox.xmax >= ?
      AND bbox.ymin <= ? AND bbox.ymax >= ?
      AND ST_Within(geometry, ST_MakeEnvelope(?, ?, ?, ?))
"""


class Bounds(TypedDict):
    xmin: float
    ymin: float
    xmax: float
    ymax: float


CatalogAsset = TypedDict("CatalogAsset", {"href": str, "file:size": int})


class CatalogRow(TypedDict):
    type: str
    collection: str
    num_rows: int
    num_row_groups: int
    bbox: Bounds
    assets: dict[str, CatalogAsset]


@dataclass(frozen=True)
class Shard:
    url: str
    size: int
    row_groups: int


@dataclass(frozen=True)
class Plan:
    name: str
    bounds: BBox
    expected_count: int
    shards: list[Shard]


@dataclass(frozen=True)
class Inventory:
    file_count: int
    file_bytes: int
    feature_count: int
    row_group_count: int
    catalog_bytes: int


def load_plans() -> tuple[Inventory, list[Plan]]:
    with niquests.get(CATALOG_URL, timeout=30) as response:
        response.raise_for_status()
        data = response.content
    columns = [
        "type",
        "collection",
        "num_rows",
        "num_row_groups",
        "bbox",
        "assets.aws.href",
        "assets.aws.file:size",
    ]
    rows = cast(
        list[CatalogRow],
        pq.ParquetFile(io.BytesIO(data)).read(columns=columns).to_pylist(),
    )
    buildings = [
        row
        for row in rows
        if row["type"] == "Feature" and row["collection"] == "building"
    ]
    inventory = Inventory(
        len(buildings),
        sum(row["assets"]["aws"]["file:size"] for row in buildings),
        sum(row["num_rows"] for row in buildings),
        sum(row["num_row_groups"] for row in buildings),
        len(data),
    )
    plans = []
    for name, bounds, count in VIEWPORTS:
        xmin, ymin, xmax, ymax = bounds
        shards = []
        for row in buildings:
            bbox = row["bbox"]
            if (
                bbox["xmin"] <= xmax + CATALOG_PADDING
                and bbox["xmax"] >= xmin - CATALOG_PADDING
                and bbox["ymin"] <= ymax + CATALOG_PADDING
                and bbox["ymax"] >= ymin - CATALOG_PADDING
            ):
                asset = row["assets"]["aws"]
                shards.append(
                    Shard(asset["href"], asset["file:size"], row["num_row_groups"])
                )
        if not shards:
            raise RuntimeError(f"No Overture building files overlap {name}")
        plans.append(Plan(name, bounds, count, shards))
    return inventory, plans


@dataclass(frozen=True)
class Sample:
    elapsed_ms: float
    resources: ResourceUsage
    matches: int
    row_groups: int
    total_groups: int
    range_gets: int
    get_bytes: int


def check_sample(sample: Sample, plan: Plan) -> None:
    if sample.matches != plan.expected_count:
        raise RuntimeError(
            f"{plan.name}: expected {plan.expected_count:,} buildings, got {sample.matches:,}"
        )
    if not 0 < sample.row_groups < sample.total_groups:
        raise RuntimeError("The viewport did not prune Parquet row groups")
    if (
        not 0 < sample.get_bytes < sum(shard.size for shard in plan.shards)
        or not sample.range_gets
    ):
        raise RuntimeError(
            f"{plan.name}: expected partial HTTP reads of the selected files"
        )


def scanned_groups(operators: list[dict[str, object]]) -> int:
    for operator in operators:
        if operator["type"] == "TABLE_SCAN":
            return cast(int, operator["row_groups_scanned"])
        if children := operator.get("children"):
            return scanned_groups(cast(list[dict[str, object]], children))
    raise RuntimeError("DuckDB profile did not record a Parquet table scan")


def duck_sample(plan: Plan, threads: int, profile: Path) -> Sample:
    xmin, ymin, xmax, ymax = plan.bounds
    urls = [shard.url for shard in plan.shards]
    with duckdb.connect(
        config={
            "threads": threads,
            "enable_external_file_cache": False,
            "parquet_metadata_cache": False,
        }
    ) as con:
        con.load_extension("spatial")
        con.load_extension("httpfs")
        con.execute("SET enable_http_metadata_cache = false")
        con.execute("CALL enable_logging('HTTP')")
        con.execute(
            "SET tracked_metrics = ['operator.type', 'operator.row_groups_scanned']"
        )
        con.execute("SET enable_profiling = 'json'")
        con.execute("SET profiling_output = ?", [str(profile)])
        count, elapsed, resources = measure_resources(
            lambda: con.execute(
                DUCK_QUERY, [urls, xmax, xmin, ymax, ymin, *plan.bounds]
            ).fetchone()
        )
        con.execute("PRAGMA disable_profiling")
        response = con.execute(
            """
            SELECT count(*) FILTER (WHERE response.status = 'PartialContent_206'),
                   count(*), sum(CAST(response.headers['Content-Length'] AS BIGINT))
            FROM duckdb_logs_parsed('HTTP')
            WHERE request.type = 'GET' AND list_contains(?, request.url)
            """,
            [urls],
        ).fetchone()
    assert count is not None
    scanned = scanned_groups(json.loads(profile.read_text())["operator"])
    total = sum(shard.row_groups for shard in plan.shards)
    assert response is not None
    ranges, gets, body_bytes = response
    if ranges != gets:
        raise RuntimeError("DuckDB received a non-range GET response")
    return Sample(elapsed, resources, count[0], scanned, total, ranges, body_bytes or 0)


def overlapping_groups(file: pq.ParquetFile, bounds: BBox) -> list[int]:
    xmin, ymin, xmax, ymax = bounds
    column_indices = {
        file.schema.column(i).path: i for i in range(file.metadata.num_columns)
    }
    tests = (
        (column_indices["bbox.xmin"], True, xmax),
        (column_indices["bbox.ymin"], True, ymax),
        (column_indices["bbox.xmax"], False, xmin),
        (column_indices["bbox.ymax"], False, ymin),
    )
    selected = []
    for i in range(file.num_row_groups):
        group = file.metadata.row_group(i)
        for column_index, use_min, limit in tests:
            stats = group.column(column_index).statistics
            if stats is None or not stats.has_min_max:
                continue
            value = stats.min if use_min else stats.max
            if value is not None and (value > limit if use_min else value < limit):
                break
        else:
            selected.append(i)
    return selected


class RangeFile(io.RawIOBase):
    def __init__(self, session: niquests.Session, url: str, size: int) -> None:
        super().__init__()
        self.session = session
        self.url = url
        self.size = size
        self.position = 0
        self.gets = 0
        self.body_bytes = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_CUR:
            offset += self.position
        elif whence == io.SEEK_END:
            offset += self.size
        elif whence != io.SEEK_SET:
            raise ValueError(f"Invalid seek mode: {whence}")
        if offset < 0:
            raise ValueError(f"Negative seek position: {offset}")
        self.position = offset
        return offset

    def read(self, size: int = -1, /) -> bytes:
        first = self.position
        end = self.size if size < 0 else min(first + size, self.size)
        if first >= end:
            return b""
        last = end - 1
        with self.session.get(
            self.url,
            headers={"Range": f"bytes={first}-{last}", "Accept-Encoding": "identity"},
            stream=True,
            timeout=30,
        ) as response:
            if (
                response.status_code != 206
                or response.headers.get("Content-Range")
                != f"bytes {first}-{last}/{self.size}"
            ):
                raise OSError(
                    f"Expected HTTP range {first}-{last}; got status {response.status_code}"
                )
            data = response.content
        if len(data) != end - first:
            raise OSError(f"Short HTTP range read at byte {first}")
        self.position = end
        self.gets += 1
        self.body_bytes += len(data)
        return data


def arrow_sample(plan: Plan) -> Sample:
    import geopolars as geo
    import polars as pl

    xmin, ymin, xmax, ymax = plan.bounds
    bbox = pl.col("bbox").struct.field
    coarse = (
        (bbox("xmin") <= xmax)
        & (bbox("ymin") <= ymax)
        & (bbox("xmax") >= xmin)
        & (bbox("ymax") >= ymin)
    )
    corners = ((xmin, ymin), (xmin, ymax), (xmax, ymax), (xmax, ymin), (xmin, ymin))
    polygon = "POLYGON((" + ",".join(f"{x} {y}" for x, y in corners) + "))"
    viewport = geo.from_wkt(pl.lit(polygon), geo.PolygonXY)
    geometry = geo.from_wkb("geometry", geo.MultiPolygonXY)
    # DE-9IM Within: interiors intersect, and neither interior nor boundary meets the exterior.
    within = geo.relate(geometry, viewport).str.contains(r"^[012].F..F...$")

    def query() -> tuple[int, int, int, int, int]:
        matches = scanned = total = gets = body_bytes = 0
        with niquests.Session() as session:
            for shard in plan.shards:
                with RangeFile(session, shard.url, shard.size) as source:
                    file = pq.ParquetFile(
                        pa.PythonFile(source, mode="r"), pre_buffer=True
                    )
                    groups = overlapping_groups(file, plan.bounds)
                    scanned += len(groups)
                    total += file.num_row_groups
                    if groups:
                        features = file.read_row_groups(
                            groups, columns=["bbox", "geometry"]
                        )
                        frame = cast(
                            pl.DataFrame, pl.from_arrow(features, rechunk=False)
                        )
                        matches += frame.filter(coarse).filter(within).height
                    gets += source.gets
                    body_bytes += source.body_bytes
        return matches, scanned, total, gets, body_bytes

    result, elapsed, resources = measure_resources(query)
    return Sample(elapsed, resources, *result)


@dataclass(frozen=True)
class QueryResults:
    plan: Plan
    samples: dict[str, list[Sample]]


@dataclass(frozen=True)
class RangeRun:
    inventory: Inventory
    queries: list[QueryResults]
    trials: int
    threads: int
    warmups: int


HEADERS = (
    "Viewport",
    "Engine",
    "Median ms",
    "Matches",
    "Files",
    "Row groups",
    "Range GETs",
    "GET bytes",
)
TRANSFER_NOTE = (
    "Files: STAC candidates / global files. Row groups: scanned / groups in candidate files. "
    "GET counts and bytes are from the last trial and exclude the catalog download."
)


def run_trials(trials: int, threads: int, *, warmups: int = 0) -> RangeRun:
    inventory, plans = load_plans()
    with duckdb.connect() as con:
        for extension in ("spatial", "httpfs"):
            con.install_extension(extension)

    queries = []
    with TemporaryDirectory(prefix="geo-range-") as folder:
        profile = Path(folder) / "profile.json"
        for plan in plans:
            duck_samples: list[Sample] = []
            arrow_samples: list[Sample] = []
            for trial in range(warmups + trials):
                if trial % 2 == 0:
                    duck, arrow = (
                        duck_sample(plan, threads, profile),
                        arrow_sample(plan),
                    )
                else:
                    arrow, duck = (
                        arrow_sample(plan),
                        duck_sample(plan, threads, profile),
                    )
                check_sample(duck, plan)
                check_sample(arrow, plan)
                if trial >= warmups:
                    duck_samples.append(duck)
                    arrow_samples.append(arrow)
            queries.append(
                QueryResults(
                    plan, {"DuckDB": duck_samples, "GeoPolars + PyArrow": arrow_samples}
                )
            )
    return RangeRun(inventory, queries, trials, threads, warmups)


def summary_rows(run: RangeRun) -> Iterator[tuple[str, ...]]:
    for query in run.queries:
        for name, scans in query.samples.items():
            last = scans[-1]
            yield (
                query.plan.name,
                name,
                f"{median(scan.elapsed_ms for scan in scans):,.1f}",
                f"{last.matches:,}",
                f"{len(query.plan.shards)}/{run.inventory.file_count}",
                f"{last.row_groups}/{last.total_groups}",
                str(last.range_gets),
                f"{last.get_bytes:,}",
            )


def resource_rows(run: RangeRun) -> Iterator[tuple[str, str, str, str]]:
    for query in run.queries:
        for engine, scans in query.samples.items():
            rss, cpu = resource_summary([scan.resources for scan in scans])
            yield query.plan.name, engine, rss, cpu


def inventory_summary(inventory: Inventory) -> str:
    return (
        f"{inventory.feature_count:,} buildings in {inventory.file_count:,} files "
        f"({inventory.file_bytes / 1e9:,.1f} GB, {inventory.row_group_count:,} row groups). "
        f"Shared STAC index: {inventory.catalog_bytes:,} bytes."
    )


def print_table(run: RangeRun) -> None:
    console = Console()
    console.print(inventory_summary(run.inventory))
    table = Table(
        title=f"Overture {RELEASE} global buildings over HTTPS", caption=TRANSFER_NOTE
    )
    for header in HEADERS[:2]:
        table.add_column(header)
    for header in HEADERS[2:]:
        table.add_column(header, justify="right")
    for row in summary_rows(run):
        table.add_row(*row)
    console.print(table)
    resource_table = Table(title="Overture CPU and memory", caption=RESOURCE_NOTE)
    resource_table.add_column("Viewport")
    resource_table.add_column("Engine")
    for header in RESOURCE_HEADERS:
        resource_table.add_column(header, justify="right")
    for row in resource_rows(run):
        resource_table.add_row(*row)
    console.print(resource_table)


def markdown_lines(run: RangeRun) -> Iterator[str]:
    yield "### Overture global buildings: HTTPS predicate pushdown\n"
    yield f"[Overture {RELEASE} STAC index]({CATALOG_URL}). {inventory_summary(run.inventory)}\n"
    yield "| " + " | ".join(HEADERS) + " |"
    yield "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"
    for row in summary_rows(run):
        yield "| " + " | ".join(row) + " |"
    yield f"\n{TRANSFER_NOTE}\n"
    yield "Viewport bounds (xmin, ymin, xmax, ymax): "
    yield (
        "; ".join(f"{query.plan.name} `{query.plan.bounds}`" for query in run.queries)
        + ".\n"
    )
    yield "#### Overture CPU and memory\n"
    yield "| " + " | ".join(("Viewport", "Engine", *RESOURCE_HEADERS)) + " |"
    yield "| --- | --- | ---: | ---: |"
    for row in resource_rows(run):
        yield "| " + " | ".join(row) + " |"
    yield ""


def json_data(run: RangeRun, host: Host) -> dict[str, object]:
    return {
        "release": RELEASE,
        "catalog_url": CATALOG_URL,
        "host": host,
        **asdict(run),
    }


def main() -> None:
    from benchmark import at_least, host_metadata

    parser = argparse.ArgumentParser(
        description="Benchmark HTTPS predicate pushdown over Overture's global buildings."
    )
    parser.add_argument("--trials", type=at_least(1), default=3)
    parser.add_argument("--threads", type=at_least(1), default=4)
    parser.add_argument("--format", choices=("table", "json"), default="table")
    args = parser.parse_args()
    os.environ["POLARS_MAX_THREADS"] = str(args.threads)
    samples = run_trials(args.trials, args.threads)
    if args.format == "json":
        print(json.dumps(json_data(samples, host_metadata()), indent=2))
    else:
        print_table(samples)


if __name__ == "__main__":
    main()
