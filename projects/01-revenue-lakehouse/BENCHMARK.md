# Silver: full rebuild vs incremental MERGE

Measured 2026-11-12 on Windows AMD64, 22 CPUs, Python 3.12.15, DuckDB 2.0.0, deltalake 1.6.6.

Time for silver to absorb one more daily batch (both sources), median of 3 runs. Both strategies were checked to produce identical tables.

| History | Bronze rows | Full rebuild | Incremental MERGE | Speed-up |
|---|---|---|---|---|
| 30 days | 7,842 | 0.19 s | 0.24 s | 0.8x |
| 90 days | 25,251 | 0.24 s | 0.27 s | 0.9x |
| 180 days | 50,525 | 0.35 s | 0.30 s | 1.1x |
| 360 days | 102,150 | 0.54 s | 0.33 s | 1.6x |

## Second measurement: WSL2

Measured 2026-12-15 on Linux x86_64 (WSL2 on the owner's Windows machine), 22 CPUs, Python 3.12.16, DuckDB 2.0.0, deltalake 1.6.6. Same method: median of 3 runs, both strategies checked to produce identical tables. This table was written with `--output` to a separate file and copied here, so the Windows table above was not regenerated.

| History | Bronze rows | Full rebuild | Incremental MERGE | Speed-up |
|---|---|---|---|---|
| 30 days | 7,842 | 0.32 s | 0.38 s | 0.8x |
| 90 days | 25,251 | 0.40 s | 0.41 s | 1.0x |
| 180 days | 50,525 | 0.52 s | 0.37 s | 1.4x |
| 360 days | 102,150 | 0.76 s | 0.41 s | 1.8x |

Run it again with `uv run poe lh-generate` then `uv run poe lh-benchmark`. That command rewrites this file with a single table for the current machine; use `uv run poe lh-benchmark --output <file>` to keep both tables.
