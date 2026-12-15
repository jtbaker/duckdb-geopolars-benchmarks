# DuckDB vs. GeoPolars

A uv-locked benchmark of spatial loading, joins, and area statistics.

<!-- benchmark:start -->

## Results

Median wall times in milliseconds. Ratio = DuckDB / GeoPolars. Above 1 favors GeoPolars.

### Synthetic: local files and preloaded geometry

| Workload | DuckDB (ms) | GeoPolars (ms) | Ratio |
| --- | ---: | ---: | ---: |
| Load CSV points | 14.756 | **1.886** | 7.82× |
| Load GeoParquet | 0.535 | **0.458** | 1.17× |
| Point-in-polygon join | **29.209** | 1,004.032 | 0.03× |
| Grouped polygon area | **0.300** | 0.399 | 0.75× |

### NYC taxi zones: direct HTTPS scans

| Workload | DuckDB (ms) | GeoPolars (ms) | Ratio |
| --- | ---: | ---: | ---: |
| Load GeoParquet | 963.641 | **936.267** | 1.03× |
| Centroid-in-zone join | 995.651 | **776.991** | 1.28× |
| Area by borough | **758.567** | 1,053.367 | 0.72× |

### NYC taxi zones: local scans after download

| Workload | DuckDB (ms) | GeoPolars (ms) | Ratio |
| --- | ---: | ---: | ---: |
| Load GeoParquet | 4.001 | **3.331** | 1.20× |
| Centroid-in-zone join | **3.301** | 6.504 | 0.51× |
| Area by borough | **1.553** | 1.860 | 0.84× |

### Synthetic and taxi zone CPU and memory

CPU uses 100% per logical core. RSS is for the whole benchmark process, including preloaded data. Peaks are sampled about every 10 ms and at trial boundaries. Tables report the mean of trial averages and the highest observed trial peak.

| Storage | Workload | Engine | Avg / peak RSS (MiB) | Avg / peak CPU (%) |
| --- | --- | --- | ---: | ---: |
| Synthetic local | Load CSV points | DuckDB | 167.5 / 169.9 | 100.4 / 193.3 |
| Synthetic local | Load CSV points | GeoPolars | 167.2 / 169.9 | 245.0 / 252.1 |
| Synthetic local | Load GeoParquet | DuckDB | 175.4 / 175.7 | 110.5 / 112.3 |
| Synthetic local | Load GeoParquet | GeoPolars | 175.4 / 175.7 | 147.0 / 152.0 |
| Synthetic local | Point-in-polygon join | DuckDB | 541.7 / 549.5 | 100.6 / 125.2 |
| Synthetic local | Point-in-polygon join | GeoPolars | 541.3 / 567.2 | 392.8 / 534.8 |
| Synthetic local | Grouped polygon area | DuckDB | 540.8 / 540.9 | 125.2 / 129.1 |
| Synthetic local | Grouped polygon area | GeoPolars | 540.8 / 540.9 | 230.4 / 267.5 |
| Taxi HTTPS | Load GeoParquet | DuckDB | 510.2 / 560.7 | 2.6 / 116.9 |
| Taxi HTTPS | Load GeoParquet | GeoPolars | 505.2 / 560.7 | 4.1 / 286.3 |
| Taxi HTTPS | Centroid-in-zone join | DuckDB | 570.7 / 580.1 | 2.4 / 139.7 |
| Taxi HTTPS | Centroid-in-zone join | GeoPolars | 563.3 / 590.5 | 8.7 / 304.4 |
| Taxi HTTPS | Area by borough | DuckDB | 569.9 / 582.3 | 2.6 / 150.1 |
| Taxi HTTPS | Area by borough | GeoPolars | 569.2 / 582.3 | 4.4 / 280.7 |
| Taxi downloaded | Load GeoParquet | DuckDB | 557.1 / 558.4 | 102.0 / 103.2 |
| Taxi downloaded | Load GeoParquet | GeoPolars | 555.8 / 558.4 | 129.7 / 132.8 |
| Taxi downloaded | Centroid-in-zone join | DuckDB | 582.9 / 585.7 | 108.2 / 108.7 |
| Taxi downloaded | Centroid-in-zone join | GeoPolars | 582.2 / 585.7 | 249.3 / 258.6 |
| Taxi downloaded | Area by borough | DuckDB | 584.5 / 584.6 | 113.1 / 114.0 |
| Taxi downloaded | Area by borough | GeoPolars | 584.5 / 584.6 | 158.7 / 163.1 |
| Taxi HTTPS | One-time download | Shared | 548.6 / 548.8 | 2.8 / 44.7 |

### Overture global buildings: HTTPS predicate pushdown

[Overture 2026-11-18.0 STAC index](https://stac.overturemaps.org/2026-11-18.0/collections.parquet). 2,544,125,628 buildings in 512 files (277.6 GB, 80,384 row groups). Shared STAC index: 152,222 bytes.

| Viewport | Engine | Median ms | Matches | Files | Row groups | Range GETs | GET bytes |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| New York | DuckDB | 2,165.1 | 16,192 | 2/512 | 5/512 | 17 | 12,328,680 |
| New York | GeoPolars + PyArrow | 1,612.6 | 16,192 | 2/512 | 5/512 | 9 | 10,125,953 |
| London | DuckDB | 1,766.4 | 17,921 | 1/512 | 5/256 | 16 | 12,148,190 |
| London | GeoPolars + PyArrow | 1,352.9 | 17,921 | 1/512 | 5/256 | 7 | 11,452,643 |
| Tokyo | DuckDB | 1,485.4 | 10,284 | 1/512 | 2/128 | 8 | 5,589,570 |
| Tokyo | GeoPolars + PyArrow | 1,291.8 | 10,284 | 1/512 | 2/128 | 4 | 6,973,132 |

Files: STAC candidates / global files. Row groups: scanned / groups in candidate files. GET counts and bytes are from the last trial and exclude the catalog download.

Viewport bounds (xmin, ymin, xmax, ymax): 
New York `(-73.94, 40.72, -73.9, 40.76)`; London `(-0.13, 51.49, -0.07, 51.53)`; Tokyo `(139.75, 35.66, 139.78, 35.69)`.

#### Overture CPU and memory

| Viewport | Engine | Avg / peak RSS (MiB) | Avg / peak CPU (%) |
| --- | --- | ---: | ---: |
| New York | DuckDB | 721.9 / 746.2 | 9.4 / 260.9 |
| New York | GeoPolars + PyArrow | 713.4 / 744.9 | 10.5 / 137.4 |
| London | DuckDB | 807.5 / 822.2 | 11.5 / 283.9 |
| London | GeoPolars + PyArrow | 799.1 / 823.2 | 11.4 / 157.4 |
| Tokyo | DuckDB | 830.4 / 831.0 | 7.3 / 218.9 |
| Tokyo | GeoPolars + PyArrow | 829.4 / 831.5 | 7.8 / 184.8 |

### Run settings

| Setting | Value |
| --- | --- |
| Run started (UTC) | 2026-12-15T23:55:21+00:00 |
| Platform | macOS 27.2.1 (Darwin 27.2.0), arm64 |
| CPU | Apple M5 Max, 18 logical CPUs |
| Memory | 128.0 GiB |
| Input | 100,000 points, 1,024 zones, seed 42 |
| Sampling | Trials: 5, warm-ups: 1, threads: 4 |
| Engines | DuckDB 2.0.1, GeoPolars 0.1.0 |
| Runtime | Python 3.12.13, Polars 2.0.0, PyArrow 24.0.0 |
| Synthetic files | points.csv: 1,483,166 B, zones.parquet: 33,082 B |
| One-time download | 1,393,763 B in 998.6 ms |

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

## Resource profiling

JSON includes each timed trial's average and peak CPU, average and peak resident memory (RSS), starting RSS, and sample count. The tables summarize the measured trials; warm-ups are excluded. RSS includes all memory resident in the benchmark process, including existing inputs and allocations retained between trials. Short operations may have only start and end samples, so sampled peaks can miss brief spikes.

## Run

```sh
uv sync --locked
make check                                      # Ruff lint and format checks, then ty
make smoke                                      # Quick local run with Rich tables
make report                                     # Run all workloads and refresh this README
uv run --locked python benchmark.py --storage matrix --format json > results.json
```

`make report` runs `uv run --locked python benchmark.py --update-readme`. It replaces the results section only after all workloads pass. The first run needs network access for DuckDB extensions. `--help` lists the trial, thread, and synthetic input settings.
