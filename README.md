# DuckDB vs. GeoPolars

A uv-locked benchmark of spatial loading, joins, and area statistics.

<!-- benchmark:start -->

## Results

Median wall times in milliseconds. Ratio = DuckDB / GeoPolars. Above 1 favors GeoPolars.

### Synthetic: local files and preloaded geometry

| Workload | DuckDB (ms) | GeoPolars (ms) | Ratio |
| --- | ---: | ---: | ---: |
| Load CSV points | 17.082 | **2.135** | 8.00× |
| Load GeoParquet | **0.809** | 1.001 | 0.81× |
| Point-in-polygon join | **32.812** | 1,023.699 | 0.03× |
| Grouped polygon area | **0.513** | 0.734 | 0.70× |

### NYC taxi zones: direct HTTPS scans

| Workload | DuckDB (ms) | GeoPolars (ms) | Ratio |
| --- | ---: | ---: | ---: |
| Load GeoParquet | **845.338** | 955.603 | 0.88× |
| Centroid-in-zone join | **951.102** | 1,142.594 | 0.83× |
| Area by borough | **866.657** | 895.547 | 0.97× |

### NYC taxi zones: local scans after download

| Workload | DuckDB (ms) | GeoPolars (ms) | Ratio |
| --- | ---: | ---: | ---: |
| Load GeoParquet | 2.022 | **1.580** | 1.28× |
| Centroid-in-zone join | **3.213** | 7.046 | 0.46× |
| Area by borough | **1.516** | 1.800 | 0.84× |

### Run settings

| Setting | Value |
| --- | --- |
| Input | 100,000 points, 1,024 zones, seed 42 |
| Sampling | Trials: 5, warm-ups: 1, threads: 4 |
| Engines | DuckDB 2.0.1, GeoPolars 0.1.0 |
| Runtime | Python 3.12.13, Polars 2.0.0, PyArrow 24.0.0 |
| Host | Darwin 27.2.0 (arm64) |
| Synthetic files | points.csv: 1,483,166 B, zones.parquet: 33,082 B |
| One-time download | 1,393,763 B in 607.3 ms |

Public input: [NYC Taxi Zones GeoParquet](https://data.source.coop/cholmes/nyc-taxi-zones/taxi_zones.parquet).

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
