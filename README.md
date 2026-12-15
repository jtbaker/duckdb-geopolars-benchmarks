# DuckDB vs. GeoPolars

A uv-locked benchmark of spatial loading, joins, and area statistics.

<!-- benchmark:start -->

## Results

Median wall times in milliseconds. Ratio = DuckDB / GeoPolars. Above 1 favors GeoPolars.

### Synthetic: local files and preloaded geometry

| Workload | DuckDB (ms) | GeoPolars (ms) | Ratio |
| --- | ---: | ---: | ---: |
| Load CSV points | 15.192 | **1.912** | 7.95× |
| Load GeoParquet | 0.610 | **0.481** | 1.27× |
| Point-in-polygon join | **33.666** | 1,114.680 | 0.03× |
| Grouped polygon area | **0.696** | 0.697 | 1.00× |

### NYC taxi zones: direct HTTPS scans

| Workload | DuckDB (ms) | GeoPolars (ms) | Ratio |
| --- | ---: | ---: | ---: |
| Load GeoParquet | **824.856** | 1,195.573 | 0.69× |
| Centroid-in-zone join | **741.772** | 994.852 | 0.75× |
| Area by borough | **1,057.529** | 1,271.554 | 0.83× |

### NYC taxi zones: local scans after download

| Workload | DuckDB (ms) | GeoPolars (ms) | Ratio |
| --- | ---: | ---: | ---: |
| Load GeoParquet | 3.164 | **2.698** | 1.17× |
| Centroid-in-zone join | **3.149** | 6.340 | 0.50× |
| Area by borough | **1.408** | 1.599 | 0.88× |

### NYC buildings: GeoParquet 2 range scans

[New York buildings snapshot](https://parquetry.geomermaids.com/osm/2026-12-01/country=US/state=US-NY/buildings.parquet), 343,104,901 bytes. Viewport (xmin, ymin, xmax, ymax): `(-73.99, 40.75, -73.98, 40.76)`.

| Engine | Median ms | Matches | Row groups | Range GETs | GET bytes |
| --- | ---: | ---: | ---: | ---: | ---: |
| DuckDB | 578.5 | 651 | 1/88 | 3 | 3,481,366 |
| GeoPolars + PyArrow | 729.9 | 651 | 1/88 | 3 | 3,755,261 |

GET counts and payload bytes are from the last trial; HEAD requests are excluded.

### Run settings

| Setting | Value |
| --- | --- |
| Run started (UTC) | 2026-12-15T22:09:31+00:00 |
| Platform | macOS 27.2.1 (Darwin 27.2.0), arm64 |
| CPU | Apple M5 Max, 18 logical CPUs |
| Memory | 128.0 GiB |
| Input | 100,000 points, 1,024 zones, seed 42 |
| Sampling | Trials: 5, warm-ups: 1, threads: 4 |
| Engines | DuckDB 2.0.1, GeoPolars 0.1.0 |
| Runtime | Python 3.12.13, Polars 2.0.0, PyArrow 24.0.0 |
| Synthetic files | points.csv: 1,483,166 B, zones.parquet: 33,082 B |
| One-time download | 1,393,763 B in 693.6 ms |

Public input: [NYC Taxi Zones GeoParquet](https://data.source.coop/cholmes/nyc-taxi-zones/taxi_zones.parquet).

Downloaded file SHA-256: `bb518bac9c03c665d0aecd102fa929c2ca445646116832debd8458d8cc04fdfa`.

<!-- benchmark:end -->

## What runs

- **Synthetic baseline:** Load CSV points and GeoParquet triangles. Join and aggregate the preloaded geometries. Seeded fixtures supply the expected results.
- **Public GeoParquet:** Read [NYC Taxi Zones](https://source.coop/cholmes/nyc-taxi-zones) over HTTPS and from a local copy. Both paths scan the file during each workload: load polygons, join zone centroids to containing zones, and compute planar area statistics by borough. The projected data uses US survey feet. Download time is measured once, separately; the download precedes the scans and may warm CDN caches. Local reads use the normal OS file cache.
- **Join methods:** DuckDB uses `ST_Within`. GeoPolars 0.1.0 has no native spatial join, so Polars joins bounding-box candidates and GeoPolars `relate` checks strict containment. The public workload includes bounding-box calculation.

## GeoParquet 2 range scans

`make range` counts buildings fully within a Midtown Manhattan viewport using a [pinned New York OpenStreetMap snapshot](https://parquetry.geomermaids.com/osm/2026-12-01/country=US/state=US-NY/buildings.parquet) from [GeoMermaids](https://geoparquet.geomermaids.com/). The 343 MB file has 88 spatially ordered row groups, native geometry statistics, and a `bbox` covering column. Both paths returned **651 buildings** after reading **1 of 88 row groups**.

- **DuckDB** uses `geometry && ST_MakeEnvelope(xmin, ymin, xmax, ymax)` to prune on native Parquet geometry statistics. `ST_Within(geometry, ST_MakeEnvelope(xmin, ymin, xmax, ymax))` applies exact containment. The envelope uses fixed query bounds, not each feature's own `bbox`.
- **GeoPolars + PyArrow:** The pinned Polars reader does not parse the v2 logical type. PyArrow reads the footer, selects row groups using `bbox` min/max statistics, and reads only the bounding boxes and WKB through Niquests HTTP range requests. Polars filters the candidate boxes and GeoPolars `relate` applies exact containment.

The output includes median query time, row groups read, and GET payload bytes. It excludes extension setup and HEAD response bodies. Use `uv run --locked python range_benchmark.py --format json` for per-trial values. The publisher retains monthly snapshots for 12 months. Data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), ODbL.

## Run

```sh
uv sync --locked
make check                                      # Ruff lint and format checks, then ty
make smoke                                      # Quick local run with Rich tables
make report                                     # Run all workloads and refresh this README
uv run --locked python benchmark.py --storage matrix --format json > results.json
```

`make report` runs `uv run --locked python benchmark.py --update-readme`. It replaces the results section only after all workloads pass. The first run needs network access for DuckDB extensions. `--help` lists the trial, thread, and synthetic input settings.
