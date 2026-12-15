import argparse
import io
import json
import os
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from typing import cast

import duckdb
import niquests
import pyarrow as pa
import pyarrow.parquet as pq
from rich.console import Console
from rich.table import Table

from measurement import Host

URL = (
    "https://parquetry.geomermaids.com/osm/2026-12-01/"
    "country=US/state=US-NY/buildings.parquet"
)
VIEWPORT = (-73.99, 40.75, -73.98, 40.76)
FILE_BYTES = 343_104_901
EXPECTED_COUNT = 651
# The covering uses Float32. Widen the coarse test by more than half an ULP at ±180°.
PADDING = 0.00002
DUCK_QUERY = """
    SELECT count(*) FROM read_parquet(?)
    WHERE geometry && ST_MakeEnvelope(?, ?, ?, ?)
      AND ST_Within(geometry, ST_MakeEnvelope(?, ?, ?, ?))
"""


@dataclass(frozen=True)
class Sample:
    elapsed_ms: float
    matches: int
    row_groups: int
    total_groups: int
    range_gets: int
    get_bytes: int


def check_sample(sample: Sample) -> None:
    if sample.matches != EXPECTED_COUNT:
        raise RuntimeError(
            f"Expected {EXPECTED_COUNT:,} buildings, got {sample.matches:,}"
        )
    if not 0 < sample.row_groups < sample.total_groups:
        raise RuntimeError("The viewport did not prune Parquet row groups")
    if not 0 < sample.get_bytes < FILE_BYTES or not sample.range_gets:
        raise RuntimeError("Expected partial HTTP reads of the pinned file")


def scan_stats(operators: list[dict[str, object]]) -> tuple[int, int]:
    for operator in operators:
        if operator["type"] == "TABLE_SCAN":
            return cast(int, operator["row_groups_scanned"]), cast(
                int, operator["total_row_groups_to_scan"]
            )
        if children := operator.get("children"):
            return scan_stats(cast(list[dict[str, object]], children))
    raise RuntimeError("DuckDB profile did not record a Parquet table scan")


def duck_sample(con: duckdb.DuckDBPyConnection, profile: Path) -> Sample:
    con.execute("CALL truncate_duckdb_logs()")
    con.execute("SET enable_profiling = 'json'")
    start = perf_counter_ns()
    count = con.execute(DUCK_QUERY, [URL, *VIEWPORT, *VIEWPORT]).fetchone()
    elapsed = (perf_counter_ns() - start) / 1_000_000
    con.execute("PRAGMA disable_profiling")
    assert count is not None
    scanned, total = scan_stats(json.loads(profile.read_text())["operator"])
    response = con.execute(
        """
        SELECT count(*) FILTER (WHERE response.status = 'PartialContent_206'),
               count(*), sum(CAST(response.headers['Content-Length'] AS BIGINT))
        FROM duckdb_logs_parsed('HTTP')
        WHERE request.type = 'GET' AND request.url = ?
    """,
        [URL],
    ).fetchone()
    assert response is not None
    ranges, gets, body_bytes = response
    if ranges != gets:
        raise RuntimeError("DuckDB received a non-range GET response")
    return Sample(elapsed, count[0], scanned, total, ranges, body_bytes or 0)


def overlapping_groups(file: pq.ParquetFile) -> list[int]:
    xmin, ymin, xmax, ymax = VIEWPORT
    column_indices = {
        file.schema.column(i).path: i for i in range(file.metadata.num_columns)
    }
    tests = (
        (column_indices["bbox.xmin"], True, xmax + PADDING),
        (column_indices["bbox.ymin"], True, ymax + PADDING),
        (column_indices["bbox.xmax"], False, xmin - PADDING),
        (column_indices["bbox.ymax"], False, ymin - PADDING),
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


def arrow_sample() -> Sample:
    import geopolars as geo
    import polars as pl

    start = perf_counter_ns()
    with niquests.Session() as session, RangeFile(session, URL, FILE_BYTES) as source:
        # PyArrow 24 supports this keyword; the installed stubs target version 20.
        file = pq.ParquetFile(
            pa.PythonFile(source, mode="r"),
            arrow_extensions_enabled=False,  # ty: ignore[unknown-argument]
            pre_buffer=True,
        )
        groups = overlapping_groups(file)
        total = file.num_row_groups
        features = file.read_row_groups(groups, columns=["bbox", "geometry"])
    xmin, ymin, xmax, ymax = VIEWPORT
    bbox = pl.col("bbox").struct.field
    frame = cast(pl.DataFrame, pl.from_arrow(features, rechunk=False))
    candidates = frame.filter(
        (bbox("xmin") <= xmax + PADDING)
        & (bbox("ymin") <= ymax + PADDING)
        & (bbox("xmax") >= xmin - PADDING)
        & (bbox("ymax") >= ymin - PADDING)
    )
    corners = ((xmin, ymin), (xmin, ymax), (xmax, ymax), (xmax, ymin), (xmin, ymin))
    polygon = "POLYGON((" + ",".join(f"{x} {y}" for x, y in corners) + "))"
    viewport = geo.from_wkt(pl.lit(polygon), geo.PolygonXY)
    geometry = geo.from_wkb("geometry", geo.MultiPolygonXY)
    # DE-9IM Within: interiors intersect, and neither interior nor boundary meets the exterior.
    matches = candidates.filter(
        geo.relate(geometry, viewport).str.contains(r"^[012].F..F...$")
    ).height
    elapsed = (perf_counter_ns() - start) / 1_000_000
    return Sample(elapsed, matches, len(groups), total, source.gets, source.body_bytes)


type RangeSamples = dict[str, list[Sample]]
HEADERS = ("Engine", "Median ms", "Matches", "Row groups", "Range GETs", "GET bytes")
TRANSFER_NOTE = (
    "GET counts and payload bytes are from the last trial; HEAD requests are excluded."
)


def run_trials(trials: int, threads: int, *, warmups: int = 0) -> RangeSamples:
    duck_samples: list[Sample] = []
    arrow_samples: list[Sample] = []
    with (
        TemporaryDirectory(prefix="geo-range-") as folder,
        duckdb.connect(
            config={"threads": threads, "enable_external_file_cache": False}
        ) as con,
    ):
        for extension in ("spatial", "httpfs"):
            con.install_extension(extension)
            con.load_extension(extension)
        con.execute("CALL enable_logging('HTTP')")
        profile = Path(folder) / "profile.json"
        con.execute("SET enable_profiling = 'json'")
        con.execute("SET profiling_output = ?", [str(profile)])
        con.execute("PRAGMA disable_profiling")
        con.execute(
            "SET tracked_metrics = ['operator.type', 'operator.row_groups_scanned', 'operator.total_row_groups_to_scan']"
        )
        for trial in range(warmups + trials):
            if trial % 2 == 0:
                duck, arrow = duck_sample(con, profile), arrow_sample()
            else:
                arrow, duck = arrow_sample(), duck_sample(con, profile)
            check_sample(duck)
            check_sample(arrow)
            if trial >= warmups:
                duck_samples.append(duck)
                arrow_samples.append(arrow)
    return {"DuckDB": duck_samples, "GeoPolars + PyArrow": arrow_samples}


def summary_rows(samples: RangeSamples) -> Iterator[tuple[str, ...]]:
    for name, scans in samples.items():
        last = scans[-1]
        yield (
            name,
            f"{median(scan.elapsed_ms for scan in scans):,.1f}",
            f"{last.matches:,}",
            f"{last.row_groups}/{last.total_groups}",
            str(last.range_gets),
            f"{last.get_bytes:,}",
        )


def print_table(samples: RangeSamples) -> None:
    table = Table(title="Midtown Manhattan buildings over HTTPS", caption=TRANSFER_NOTE)
    table.add_column(HEADERS[0])
    for header in HEADERS[1:]:
        table.add_column(header, justify="right")
    for row in summary_rows(samples):
        table.add_row(*row)
    Console().print(table)


def markdown_lines(samples: RangeSamples) -> Iterator[str]:
    yield "### NYC buildings: GeoParquet 2 range scans\n"
    yield f"[New York buildings snapshot]({URL}), {FILE_BYTES:,} bytes. Viewport (xmin, ymin, xmax, ymax): `{VIEWPORT}`.\n"
    yield "| " + " | ".join(HEADERS) + " |"
    yield "| --- | ---: | ---: | ---: | ---: | ---: |"
    for row in summary_rows(samples):
        yield "| " + " | ".join(row) + " |"
    yield f"\n{TRANSFER_NOTE}\n"


def json_data(
    samples: RangeSamples,
    threads: int,
    warmups: int,
    host: Host,
) -> dict[str, object]:
    return {
        "url": URL,
        "viewport": VIEWPORT,
        "file_bytes": FILE_BYTES,
        "trials": len(samples["DuckDB"]),
        "threads": threads,
        "warmups": warmups,
        "host": host,
        "samples": {
            name: [asdict(sample) for sample in scans]
            for name, scans in samples.items()
        },
    }


def main() -> None:
    from benchmark import at_least, host_metadata

    parser = argparse.ArgumentParser(
        description="Benchmark a selective HTTPS GeoParquet 2 viewport query."
    )
    parser.add_argument("--trials", type=at_least(1), default=3)
    parser.add_argument("--threads", type=at_least(1), default=4)
    parser.add_argument("--format", choices=("table", "json"), default="table")
    args = parser.parse_args()
    os.environ["POLARS_MAX_THREADS"] = str(args.threads)
    samples = run_trials(args.trials, args.threads)
    if args.format == "json":
        print(
            json.dumps(json_data(samples, args.threads, 0, host_metadata()), indent=2)
        )
    else:
        print_table(samples)


if __name__ == "__main__":
    main()
