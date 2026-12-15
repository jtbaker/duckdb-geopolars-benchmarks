# DuckDB vs. GeoPolars

A uv-locked benchmark of spatial loading, joins, and area statistics.

<!-- benchmark:start -->

## Results

Median wall times in milliseconds. Ratio = DuckDB / GeoPolars. Above 1 favors GeoPolars.

### Synthetic: local files and preloaded geometry

| Workload | DuckDB (ms) | GeoPolars (ms) | Ratio |
| --- | ---: | ---: | ---: |
| Load CSV points | 15.867 | **2.007** | 7.91× |
| Load GeoParquet | 0.676 | **0.499** | 1.36× |
| Point-in-polygon join | **31.115** | 967.324 | 0.03× |
| Grouped polygon area | **0.303** | 0.400 | 0.76× |

### NYC taxi zones: direct HTTPS scans

| Workload | DuckDB (ms) | GeoPolars (ms) | Ratio |
| --- | ---: | ---: | ---: |
| Load GeoParquet | **725.979** | 846.972 | 0.86× |
| Centroid-in-zone join | 1,031.198 | **855.796** | 1.20× |
| Area by borough | 923.136 | **859.207** | 1.07× |

### NYC taxi zones: local scans after download

| Workload | DuckDB (ms) | GeoPolars (ms) | Ratio |
| --- | ---: | ---: | ---: |
| Load GeoParquet | 3.754 | **2.565** | 1.46× |
| Centroid-in-zone join | **3.154** | 6.233 | 0.51× |
| Area by borough | **1.945** | 2.207 | 0.88× |

### Run settings

| Setting | Value |
| --- | --- |
| Run started (UTC) | 2026-12-15T21:51:34+00:00 |
| Platform | macOS 27.2.1 (Darwin 27.2.0), arm64 |
| CPU | Apple M5 Max, 18 logical CPUs |
| Memory | 128.0 GiB |
| Input | 100,000 points, 1,024 zones, seed 42 |
| Sampling | Trials: 5, warm-ups: 1, threads: 4 |
| Engines | DuckDB 2.0.1, GeoPolars 0.1.0 |
| Runtime | Python 3.12.13, Polars 2.0.0, PyArrow 24.0.0 |
| Synthetic files | points.csv: 1,483,166 B, zones.parquet: 33,082 B |
| One-time download | 1,393,763 B in 1,049.2 ms |

Public input: [NYC Taxi Zones GeoParquet](https://data.source.coop/cholmes/nyc-taxi-zones/taxi_zones.parquet).

Downloaded file SHA-256: `bb518bac9c03c665d0aecd102fa929c2ca445646116832debd8458d8cc04fdfa`.

<!-- benchmark:end -->

## What runs

- **Synthetic baseline:** Load CSV points and GeoParquet triangles. Join and aggregate the preloaded geometries. Seeded fixtures supply the expected results.
- **Public GeoParquet:** Read [NYC Taxi Zones](https://source.coop/cholmes/nyc-taxi-zones) over HTTPS and from a local copy. Both paths scan the file during each workload: load polygons, join zone centroids to containing zones, and compute planar area statistics by borough. The projected data uses US survey feet. Download time is measured once, separately; the download precedes the scans and may warm CDN caches. Local reads use the normal OS file cache.
- **Join methods:** DuckDB uses `ST_Within`. GeoPolars 0.1.0 has no native spatial join, so Polars joins bounding-box candidates and GeoPolars `relate` checks strict containment. The public workload includes bounding-box calculation.

## Run

```sh
uv sync --locked
make check                                      # Ruff lint and format checks, then ty
make smoke                                      # Quick local run with Rich tables
make report                                     # Run the matrix and refresh this README
uv run --locked python benchmark.py --storage matrix --format json > results.json
```

The first run needs network access for DuckDB extensions. `--help` lists the trial, thread, and synthetic input settings.
