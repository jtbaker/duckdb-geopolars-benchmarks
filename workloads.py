import csv
import json
import platform
import struct
from collections import defaultdict
from collections.abc import Sequence
from hashlib import file_digest
from importlib.metadata import version
from pathlib import Path
from random import Random
from shutil import copyfileobj
from typing import Literal, cast
from urllib.request import urlopen

import duckdb
import geopolars as geo
import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

from measurement import (
    BenchmarkResult,
    CheckResult,
    Config,
    Job,
    Measure,
    Measurement,
    Storage,
    Transfer,
    Workload,
    run_case,
)
from profiling import measure_resources

TAXI_ZONES_URL = "https://data.source.coop/cholmes/nyc-taxi-zones/taxi_zones.parquet"


type Zone = tuple[int, int, int, int, int, int, bytes]
type JoinRow[Group] = tuple[Group, int, int]
type AreaRow[Group] = tuple[Group, int, float, float, float]
type SyntheticInputs = tuple[Path, Path, list[JoinRow[int]], list[AreaRow[int]]]


def identity[T](result: T) -> T:
    return result


def make_inputs(
    directory: Path, point_count: int, zone_count: int, seed: int
) -> SyntheticInputs:
    points_path = directory / "points.csv"
    zones_path = directory / "zones.parquet"
    zones: list[Zone] = []
    areas: defaultdict[int, list[float]] = defaultdict(list)
    for zone_id in range(zone_count):
        x = 24 * (zone_id % 64)
        y = 24 * (zone_id // 64)
        side = 10 + 2 * (zone_id % 5)
        category = zone_id % 3
        # Little-endian WKB polygon with one ring and four positions, including closure.
        polygon = struct.pack(
            "<BIII8d", 1, 3, 1, 4, x, y, x + side, y, x, y + side, x, y
        )
        zones.append((zone_id, category, x, y, x + side, y + side, polygon))
        areas[category].append(side * side / 2)

    schema = pa.schema(
        [
            ("zone_id", pa.int64()),
            ("category", pa.int64()),
            ("xmin", pa.float64()),
            ("ymin", pa.float64()),
            ("xmax", pa.float64()),
            ("ymax", pa.float64()),
            ("geometry", pa.binary()),
        ]
    )
    metadata = {
        "version": "1.1.0",
        "primary_column": "geometry",
        "columns": {
            "geometry": {"encoding": "WKB", "geometry_types": ["Polygon"], "crs": None}
        },
    }
    table = pa.table(dict(zip(schema.names, zip(*zones))), schema=schema)
    pq.write_table(
        table.replace_schema_metadata({b"geo": json.dumps(metadata).encode()}),
        zones_path,
    )

    rng = Random(seed)
    matches: defaultdict[int, list[int]] = defaultdict(lambda: [0, 0])
    with points_path.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("point_id", "x", "y"))
        for point_id in range(point_count):
            zone_id = rng.randrange(zone_count)
            _, _, x, y, xmax, _, _ = zones[zone_id]
            side = xmax - x
            kind = point_id % 4
            # Interior, diagonal boundary, in the bounding box but outside, and in the gap.
            offset_x, offset_y = (
                (2, 2),
                (side // 2, side // 2),
                (side - 2, side - 2),
                (22, 2),
            )[kind]
            writer.writerow((point_id, x + offset_x, y + offset_y))
            if kind == 0:
                matches[zone_id][0] += 1
                matches[zone_id][1] += point_id

    join_expected = [
        (zone_id, count, total) for zone_id, (count, total) in sorted(matches.items())
    ]
    stats_expected = [
        (category, len(values), min(values), max(values), sum(values))
        for category, values in sorted(areas.items())
    ]
    return points_path, zones_path, join_expected, stats_expected


DUCK_POINTS = """
    SELECT point_id, x, y, ST_Point(x, y) AS point
    FROM read_csv(?, columns = {'point_id': 'BIGINT', 'x': 'DOUBLE', 'y': 'DOUBLE'})
"""
DUCK_ZONES = "SELECT * FROM read_parquet(?)"
type TableName = Literal["points", "zones", "taxi_zones"]


def table_count(con: duckdb.DuckDBPyConnection, table: TableName) -> int:
    row = con.execute(f"SELECT count(*) FROM {table}").fetchone()
    assert row is not None
    return cast(int, row[0])


def run_synthetic(
    con: duckdb.DuckDBPyConnection,
    inputs: SyntheticInputs,
    config: Config,
    measure: Measure,
) -> None:
    points_file, zones_file, join_expected, stats_expected = inputs
    points_path, zones_path = str(points_file), str(zones_file)

    def scan_points() -> pl.LazyFrame:
        return pl.scan_csv(
            points_path, schema={"point_id": pl.Int64, "x": pl.Float64, "y": pl.Float64}
        ).with_columns(point=geo.point("x", "y"))

    def scan_zones() -> pl.LazyFrame:
        return pl.scan_parquet(zones_path, cache=False).with_columns(
            geometry=geo.from_wkb("geometry", geo.PolygonXY)
        )

    points = measure(
        "load_csv_points",
        (
            Job(
                "duckdb",
                "csv_to_duckdb_table",
                lambda: con.execute(
                    f"CREATE TEMP TABLE points AS {DUCK_POINTS}", [points_path]
                ),
                lambda result: table_count(result, "points"),
                lambda: con.execute("DROP TABLE IF EXISTS points"),
            ),
            Job(
                "geopolars",
                "csv_to_geopolars_frame",
                lambda: scan_points().collect(),
                lambda frame: frame.height,
            ),
        ),
        config["points"],
    )

    zones = measure(
        "load_geoparquet_polygons",
        (
            Job(
                "duckdb",
                "geoparquet_to_duckdb_table",
                lambda: con.execute(
                    f"CREATE TEMP TABLE zones AS {DUCK_ZONES}", [zones_path]
                ),
                lambda result: table_count(result, "zones"),
                lambda: con.execute("DROP TABLE IF EXISTS zones"),
            ),
            Job(
                "geopolars",
                "geoparquet_wkb_to_geopolars_frame",
                lambda: scan_zones().collect(),
                lambda frame: frame.height,
            ),
        ),
        config["zones"],
    )

    def duck_join() -> list[JoinRow[int]]:
        return con.execute("""
            SELECT zone_id, count(*), sum(point_id)
            FROM points JOIN zones ON ST_Within(point, geometry)
            GROUP BY zone_id ORDER BY zone_id
        """).fetchall()

    def polars_join() -> list[JoinRow[int]]:
        return (
            spatial_join(points.lazy(), zones.lazy())
            .group_by("zone_id")
            .agg(pl.len(), pl.col("point_id").sum())
            .sort("zone_id")
            .collect()
            .rows()
        )

    measure(
        "point_in_polygon_join",
        (
            Job("duckdb", "native_st_within_join", duck_join, identity),
            Job("geopolars", "bbox_join_then_geopolars_relate", polars_join, identity),
        ),
        join_expected,
    )

    def duck_stats() -> list[AreaRow[int]]:
        return con.execute("""
            SELECT category, count(*), min(area), max(area), sum(area)
            FROM (SELECT category, ST_Area(geometry) AS area FROM zones)
            GROUP BY category ORDER BY category
        """).fetchall()

    measure(
        "grouped_polygon_area",
        (
            Job("duckdb", "st_area_group_by", duck_stats, identity),
            Job(
                "geopolars",
                "geopolars_area_group_by",
                lambda: grouped_area(zones.lazy(), "category"),
                identity,
            ),
        ),
        stats_expected,
    )


def spatial_join(points: pl.LazyFrame, zones: pl.LazyFrame) -> pl.LazyFrame:
    return (
        points.join_where(
            zones,
            pl.col("x") >= pl.col("xmin"),
            pl.col("x") <= pl.col("xmax"),
            pl.col("y") >= pl.col("ymin"),
            pl.col("y") <= pl.col("ymax"),
        )
        # DE-9IM starts with 0 when the point intersects the polygon interior.
        .filter(geo.relate("point", "geometry").str.starts_with("0"))
    )


def grouped_area(
    zones: pl.LazyFrame,
    group: Literal["category", "borough"],
) -> list[AreaRow[int | str]]:
    area = pl.col("area")
    return (
        zones.with_columns(area=geo.area("geometry", distance_method="planar"))
        .group_by(group)
        .agg(pl.len(), area.min().alias("min"), area.max().alias("max"), area.sum())
        .sort(group)
        .collect()
        .rows()
    )


def run_public(
    con: duckdb.DuckDBPyConnection,
    location: str,
    local_path: Path,
    measure: Measure,
) -> None:
    def scan_zones() -> pl.LazyFrame:
        return pl.scan_parquet(location, cache=False).with_columns(
            geometry=geo.from_wkb("geometry", geo.MultiPolygonXY)
        )

    measure(
        "load_taxi_zones",
        (
            Job(
                "duckdb",
                "geoparquet_to_duckdb_table",
                lambda: con.execute(
                    f"CREATE TEMP TABLE taxi_zones AS {DUCK_ZONES}", [location]
                ),
                lambda result: table_count(result, "taxi_zones"),
                lambda: con.execute("DROP TABLE IF EXISTS taxi_zones"),
            ),
            Job(
                "geopolars",
                "geoparquet_wkb_to_geopolars_frame",
                lambda: scan_zones().collect(),
                lambda frame: frame.height,
            ),
        ),
        pq.read_metadata(local_path).num_rows,
    )

    def duck_join(path: str) -> list[JoinRow[str]]:
        return con.execute(
            """
            WITH zones AS (SELECT LocationID, borough, geometry FROM read_parquet(?))
            SELECT z.borough, count(*), sum(p.LocationID)
            FROM (SELECT LocationID, ST_Centroid(geometry) AS point FROM zones) p
            JOIN zones z ON ST_Within(p.point, z.geometry)
            GROUP BY z.borough ORDER BY z.borough
        """,
            [path],
        ).fetchall()

    def polars_join() -> list[JoinRow[str]]:
        scan = scan_zones().select("LocationID", "borough", "geometry")
        points = scan.select("LocationID", point=geo.centroid("geometry")).with_columns(
            x=geo.x("point"), y=geo.y("point")
        )
        bounds = geo.bounds("geometry").ext.storage()
        zones = scan.select(
            "borough",
            "geometry",
            *(bounds.struct.field(field) for field in ("xmin", "ymin", "xmax", "ymax")),
        )
        return (
            spatial_join(points, zones)
            .group_by("borough")
            .agg(pl.len(), pl.col("LocationID").sum())
            .sort("borough")
            .collect()
            .rows()
        )

    measure(
        "taxi_centroid_join",
        (
            Job(
                "duckdb", "native_st_within_join", lambda: duck_join(location), identity
            ),
            Job("geopolars", "bbox_join_then_geopolars_relate", polars_join, identity),
        ),
        duck_join(str(local_path)),
    )

    def duck_stats(path: str) -> list[AreaRow[str]]:
        return con.execute(
            """
            SELECT borough, count(*), min(area), max(area), sum(area)
            FROM (SELECT borough, ST_Area(geometry) AS area FROM read_parquet(?))
            GROUP BY borough ORDER BY borough
        """,
            [path],
        ).fetchall()

    def round_areas(rows: Sequence[AreaRow[int | str]]) -> list[AreaRow[int | str]]:
        # DuckDB and GeoPolars sum floating-point areas in different orders.
        return [
            (name, count, round(low, 2), round(high, 2), round(total, 2))
            for name, count, low, high, total in rows
        ]

    measure(
        "taxi_grouped_area",
        (
            Job(
                "duckdb", "st_area_group_by", lambda: duck_stats(location), round_areas
            ),
            Job(
                "geopolars",
                "geopolars_area_group_by",
                lambda: grouped_area(scan_zones(), "borough"),
                round_areas,
            ),
        ),
        round_areas(duck_stats(str(local_path))),
    )


def benchmark(directory: Path, config: Config) -> BenchmarkResult:
    inputs = make_inputs(directory, config["points"], config["zones"], config["seed"])
    file_bytes = {path.name: path.stat().st_size for path in inputs[:2]}
    records: list[Measurement] = []
    transfer: Transfer | None = None

    def measure(storage: Storage) -> Measure:
        def run[DuckResult, PolarsResult](
            name: Workload,
            jobs: tuple[Job[DuckResult], Job[PolarsResult]],
            expected: CheckResult,
            /,
        ) -> PolarsResult:
            measurements, polars_result = run_case(
                name,
                jobs,
                expected,
                storage=storage,
                trials=config["trials"],
                warmups=config["warmups"],
            )
            records.extend(measurements)
            return polars_result

        return run

    with duckdb.connect(config={"threads": config["threads"]}) as con:
        con.install_extension("spatial")
        con.load_extension("spatial")
        run_synthetic(con, inputs, config, measure("local_resident"))

        if config["storage"] == "matrix":
            con.install_extension("httpfs")
            con.load_extension("httpfs")
            con.execute("SET enable_external_file_cache = false")
            local_path = directory / "taxi_zones.parquet"

            def download() -> None:
                with (
                    urlopen(TAXI_ZONES_URL, timeout=30) as source,
                    local_path.open("wb") as output,
                ):
                    copyfileobj(source, output)

            _, download_ms, download_resources = measure_resources(download)
            run_public(con, TAXI_ZONES_URL, local_path, measure("remote_scan"))
            run_public(con, str(local_path), local_path, measure("staged_scan"))
            with local_path.open("rb") as source:
                transfer = {
                    "source": TAXI_ZONES_URL,
                    "download_ms": download_ms,
                    "resources": download_resources,
                    "bytes": local_path.stat().st_size,
                    "sha256": file_digest(source, "sha256").hexdigest(),
                }

    return {
        "versions": {
            "python": platform.python_version(),
            "duckdb": duckdb.__version__,
            "geopolars": version("geopolars"),
            "polars": pl.__version__,
            "pyarrow": pa.__version__,
        },
        "input_bytes": file_bytes,
        "benchmarks": records,
        "transfer": transfer,
    }
