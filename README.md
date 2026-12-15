# DuckDB vs. GeoPolars

A uv-locked benchmark of spatial loading, joins, and area statistics.

<!-- benchmark:start -->

## Results

Median wall times in milliseconds. Ratio = DuckDB / GeoPolars. Above 1 favors GeoPolars.

### Synthetic: local files and preloaded geometry

| Workload | DuckDB (ms) | GeoPolars (ms) | Ratio |
| --- | ---: | ---: | ---: |
| Load CSV points | 15.484 | **1.986** | 7.80× |
| Load GeoParquet | 0.544 | **0.444** | 1.22× |
| Point-in-polygon join | **30.385** | 968.480 | 0.03× |
| Grouped polygon area | **0.392** | 0.422 | 0.93× |

### NYC taxi zones: direct HTTPS scans

| Workload | DuckDB (ms) | GeoPolars (ms) | Ratio |
| --- | ---: | ---: | ---: |
| Load GeoParquet | **904.513** | 1,217.983 | 0.74× |
| Centroid-in-zone join | **907.031** | 1,234.814 | 0.73× |
| Area by borough | **947.827** | 1,141.991 | 0.83× |

### NYC taxi zones: local scans after download

| Workload | DuckDB (ms) | GeoPolars (ms) | Ratio |
| --- | ---: | ---: | ---: |
| Load GeoParquet | 4.095 | **2.913** | 1.41× |
| Centroid-in-zone join | **3.228** | 6.287 | 0.51× |
| Area by borough | **1.436** | 1.739 | 0.83× |

### Overture global buildings: HTTPS predicate pushdown

[Overture 2026-11-18.0 STAC index](https://stac.overturemaps.org/2026-11-18.0/collections.parquet). 2,544,125,628 buildings in 512 files (277.6 GB, 80,384 row groups). Shared STAC index: 152,222 bytes.

| Viewport | Engine | Median ms | Matches | Files | Row groups | Range GETs | GET bytes |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| New York | DuckDB | 2,259.4 | 16,192 | 2/512 | 5/512 | 17 | 12,328,680 |
| New York | GeoPolars + PyArrow | 1,720.8 | 16,192 | 2/512 | 5/512 | 9 | 10,125,953 |
| London | DuckDB | 1,803.8 | 17,921 | 1/512 | 5/256 | 16 | 12,148,190 |
| London | GeoPolars + PyArrow | 1,364.6 | 17,921 | 1/512 | 5/256 | 7 | 11,452,643 |
| Tokyo | DuckDB | 1,403.1 | 10,284 | 1/512 | 2/128 | 8 | 5,589,570 |
| Tokyo | GeoPolars + PyArrow | 1,104.9 | 10,284 | 1/512 | 2/128 | 4 | 6,973,132 |

Files: STAC candidates / global files. Row groups: scanned / groups in candidate files. GET counts and bytes are from the last trial and exclude the catalog download.

Viewport bounds (xmin, ymin, xmax, ymax): 
New York `(-73.94, 40.72, -73.9, 40.76)`; London `(-0.13, 51.49, -0.07, 51.53)`; Tokyo `(139.75, 35.66, 139.78, 35.69)`.

### Run settings

| Setting | Value |
| --- | --- |
| Run started (UTC) | 2026-12-15T22:22:43+00:00 |
| Platform | macOS 27.2.1 (Darwin 27.2.0), arm64 |
| CPU | Apple M5 Max, 18 logical CPUs |
| Memory | 128.0 GiB |
| Input | 100,000 points, 1,024 zones, seed 42 |
| Sampling | Trials: 5, warm-ups: 1, threads: 4 |
| Engines | DuckDB 2.0.1, GeoPolars 0.1.0 |
| Runtime | Python 3.12.13, Polars 2.0.0, PyArrow 24.0.0 |
| Synthetic files | points.csv: 1,483,166 B, zones.parquet: 33,082 B |
| One-time download | 1,393,763 B in 779.0 ms |

Public input: [NYC Taxi Zones GeoParquet](https://data.source.coop/cholmes/nyc-taxi-zones/taxi_zones.parquet).

Downloaded file SHA-256: `bb518bac9c03c665d0aecd102fa929c2ca445646116832debd8458d8cc04fdfa`.

<!-- benchmark:end -->

## What runs

- **Synthetic baseline:** Load CSV points and GeoParquet triangles. Join and aggregate the preloaded geometries. Seeded fixtures supply the expected results.
- **Public GeoParquet:** Read [NYC Taxi Zones](https://source.coop/cholmes/nyc-taxi-zones) over HTTPS and from a local copy. Both paths scan the file during each workload: load polygons, join zone centroids to containing zones, and compute planar area statistics by borough. The projected data uses US survey feet. Download time is measured once, separately; the download precedes the scans and may warm CDN caches. Local reads use the normal OS file cache.
- **Join methods:** DuckDB uses `ST_Within`. GeoPolars 0.1.0 has no native spatial join, so Polars joins bounding-box candidates and GeoPolars `relate` checks strict containment. The public workload includes bounding-box calculation.

## Overture global buildings

`make range` queries the [Overture Maps Buildings release](https://docs.overturemaps.org/blog/2026/11/18/release-notes) over HTTPS for New York, London, and Tokyo. The release uses GeoParquet **1.1**. A shared [STAC index](https://docs.overturemaps.org/getting-data/cloud-sources/) selects overlapping files from the global inventory before timing, so neither engine opens unrelated files or their footers.

- **DuckDB:** The four `bbox` overlap comparisons push down to the Parquet reader. `ST_Within(geometry, ST_MakeEnvelope(xmin, ymin, xmax, ymax))` applies exact containment.
- **GeoPolars + PyArrow:** PyArrow prunes row groups using `bbox` min/max statistics. Niquests range-reads the needed columns; Polars filters candidate boxes and GeoPolars applies the same containment test.

Each trial starts from a fresh DuckDB connection with external-file, Parquet metadata, and HTTP metadata caches disabled, or a fresh Niquests session with no saved data or footers. This does not control upstream CDN caches. Timings exclude extension setup and the shared catalog download. Use `uv run --locked python range_benchmark.py --format json` for per-trial values. See [Overture attribution and licensing](https://docs.overturemaps.org/attribution/).

## Run

```sh
uv sync --locked
make check                                      # Ruff lint and format checks, then ty
make smoke                                      # Quick local run with Rich tables
make report                                     # Run all workloads and refresh this README
uv run --locked python benchmark.py --storage matrix --format json > results.json
```

`make report` runs `uv run --locked python benchmark.py --update-readme`. It replaces the results section only after all workloads pass. The first run needs network access for DuckDB extensions. `--help` lists the trial, thread, and synthetic input settings.
