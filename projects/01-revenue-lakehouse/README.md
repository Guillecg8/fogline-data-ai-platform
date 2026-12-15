# Revenue Lakehouse

Work in progress. Medallion lakehouse that turns hotel reservation events into trusted revenue KPIs
(`contracts/gold_kpis.yaml` at the repo root is what it must deliver to the Ops Knowledge Copilot).

> All data is synthetic.

## Step 1: source contract and a realistic, hostile source

`uv run poe lh-generate` writes about 14,000 PMS reservation events as daily batches, plus the
*truth* (the real daily KPIs), so every later stage can be tested against the right answer:

| Problem injected | How much | What the pipeline must do |
|---|---|---|
| Late events | ~3% arrive 1 to 5 days late | Resolve by event time, not arrival time |
| Duplicates | ~1.5% delivered twice | Deduplicate by `event_id` |
| Cancellations and modifications | 12% / 8% of reservations | Keep the latest state per reservation |
| New column (`loyalty_tier`), from 2026-03-01 | compatible | Report it, ignore it until the contract adopts it |
| `nightly_rate` renamed to `rate_amount` (string), from 2026-06-15 | breaking | Quarantine the batch before silver |

`uv run poe lh-contracts` checks every batch against `contracts/pms_reservation_events.yaml`.

## Step 2: bronze, with a ledger and a quarantine you can replay

`uv run poe lh-ingest` loads the batches into Delta tables:

- `bronze/pms_reservation_events`: every accepted line, untouched (`_payload`), plus load metadata
  (file, hash, line number, load time, contract version, row-level errors). Because the raw line is
  kept, a schema change at the source cannot break this layer.
- `ops/batch_ledger_<source>`: one entry per decision about a batch (loaded, or quarantined and why).
- It is idempotent (a second run loads nothing), a loaded file that changes is an error, and if a
  run stops between the two writes the next run repairs the ledger.

The demo of what a data contract is for:

```powershell
uv run poe lh-ingest --contract 1   # 283 batches loaded, 139 quarantined (nightly_rate is gone)
uv run poe lh-ingest                # contract 2 published: the 139 are replayed and loaded
```

## Step 3: silver, gold, and a proof that the numbers are right

```powershell
uv run poe lh-all   # generate, ingest, silver, gold, verify
```

- **Silver** (`lh-silver`): parses the raw lines, removes duplicates, converts both spellings of the
  rate to one decimal, and keeps the latest state of each reservation *by event time*, so a late
  event never overwrites something newer. Invalid lines go to `silver/rejected_rows` with the reason.
- **Gold** (`lh-gold`): `hotel_daily`, one row per hotel per day, checked against
  `contracts/gold_kpis.yaml` (columns, types and every row check) before it is published. If the
  check fails, nothing is written.
- **Verify** (`lh-verify`): because the data is synthetic, the generator also writes what the KPIs
  really were. Gold must match on every hotel-day:

```
gold matches the truth on all 730 hotel-days
```

The same check shows what a quarantined batch costs: with contract v1 only, gold has a visible
hole from mid-June and `lh-verify` fails.

The code avoids `pyarrow.parquet` and `pyarrow.dataset`, which some locked-down Windows machines
block (a test runs the whole pipeline with both disabled).

## Step 4: a second source (restaurant POS) through the same framework

`pos_checks` is the restaurant point-of-sale export. Bronze, the batch ledger, the contract check and
the quarantine are the same code as for the PMS: a source is an entry in `sources.py` plus a contract
file. What is new is in silver and gold, because restaurant data has its own traps:

| Trap injected | What goes wrong if ignored | How it is handled |
|---|---|---|
| ~1,100 checks close after midnight | They land on the wrong day | The service day ends at 04:00 local time |
| Timestamps in local time, with a UTC offset that changes with daylight saving | Cutting days at UTC midnight misplaces every evening check (over 10,000 here) | The day is computed in `America/Los_Angeles` |
| ~5,000 corrected and ~1,600 voided checks | Revenue is overstated | The highest revision of each check wins; voids count for nothing |
| ~1.5% duplicated, ~3% late rows | Double counting | Deduplicated by `(check_id, revision)`; order comes from the revision, not the arrival |
| A day with no sales | The day disappears from the table | Gold has a row of zeros |

```
hotel_daily: gold matches the truth on all 730 venue-days
restaurant_daily: gold matches the truth on all 730 venue-days
```

Both gold tables are exported to `data/exports/`, which is exactly what the Ops Knowledge Copilot
reads (`uv run poe mcp-lakehouse`), so the copilot no longer needs its synthetic KPI sample.

## Step 5: incremental Silver, measured

`silver` now processes only the Bronze files it has not seen (tracked in `ops/silver_state_<source>`),
MERGEs the new events by key, and recomputes only the reservations/checks they touch with the same SQL
as the full rebuild. `--full` rebuilds from scratch. Tests assert that incremental and full rebuild
produce identical tables across five waves, including late events, duplicates and a rebuild in the middle.

```powershell
uv run poe lh-benchmark   # writes BENCHMARK.md for your machine
```

`BENCHMARK.md` holds two measurements, both with both sources, one new daily batch added to N days
of history, median of 3 runs. They are separate runs in different environments; compare the
speed-ups within each one, not the times across them.

| History | Windows AMD64, 22 CPUs (2026-11-12): full / incremental | Speed-up | WSL2 Linux x86_64, 22 CPUs (2026-12-15): full / incremental | Speed-up |
|---|---|---|---|---|
| 30 days | 0.19 s / 0.24 s | 0.8x | 0.32 s / 0.38 s | 0.8x |
| 90 days | 0.24 s / 0.27 s | 0.9x | 0.40 s / 0.41 s | 1.0x |
| 180 days | 0.35 s / 0.30 s | 1.1x | 0.52 s / 0.37 s | 1.4x |
| 360 days | 0.54 s / 0.33 s | 1.6x | 0.76 s / 0.41 s | 1.8x |

With little history the incremental run is slightly slower, which is consistent with a fixed
MERGE cost (not profiled). In both environments it becomes faster somewhere between 90 and
180 days of history (on WSL2 the two are level at 90 days), and the gap widens from there.
Our working hypothesis is that most of the remaining incremental time is the Delta MERGE itself,
so partitioning Bronze would not help yet; no profile backs this in the repository.
Your own numbers will differ. `lh-benchmark` rewrites `BENCHMARK.md` with one table for the
current machine; pass `--output <file>` to keep the committed measurements.

## Step 6: demand forecasting, evaluated honestly

**Finding: LightGBM does not beat a 4-week same-weekday mean on this data.** On hotel occupancy it
is worse; on restaurant covers it ties.

| Target | Best baseline WAPE | Model WAPE | Lift vs best baseline [95% CI] | Origins model wins |
|---|---|---|---|---|
| Hotel occupancy (pooled) | 11.54% | 12.54% | -8.7% [-17.0%, -1.7%] | 33% |
| Restaurant covers (pooled) | 8.86% | 8.80% | +0.6% [-3.7%, +5.1%] | 48% |

- Hotels: the model is also worse on both hotels in both horizon buckets (days 1-7 and 8-14).
  On Marina alone the interval, [-17.2%, +1.2%], contains zero.
- Restaurants: the best baseline is already close to the floor. The generator's own mean
  (a reference no forecast could use) scores 7.43% WAPE pooled: about 1.4 points of apparent
  headroom; the reference is not a strict bound (its measured bias is -2.55 and +2.11
  covers/day). The model takes none of it measurably.
- The design and the expected outcome ("the model may tie or lose") were written in
  [ADR 0002](../../docs/decisions/0002-demand-forecast-backtest.md) before any backtest ran.
  The bootstrap block sizes were changed before running but recorded only afterwards (see the ADR).
  Hyperparameters were not tuned after seeing the results. The next experiment is new information
  (rooms on the books), not tuning.
- Caveat: the data is synthetic and simple, so a same-weekday mean is near-optimal by construction.
  33 overlapping weekly origins over one year.

Full tables, per-venue numbers and the two pre-declared slices: [BACKTEST.md](BACKTEST.md).

```bash
uv run poe lh-all        # build Gold first
uv run poe lh-backtest   # writes BACKTEST.md and backtest_results.json
```
