# 0008. Revenue lakehouse: contracts, batch ledger, business day and incremental Silver

- Status: accepted
- Date: 2026-12-15
- Project: `projects/01-revenue-lakehouse`

## Context

P1 turns two synthetic, deliberately hostile sources into daily KPIs that P2 reads:

- `pms_reservation_events` (hotel PMS): about 14,000 events in 422 daily batches, with late
  events, duplicates, cancellations and modifications, a compatible new column (`loyalty_tier`,
  from 2026-03-01) and a breaking rename (`nightly_rate` becomes the string `rate_amount`, from
  2026-06-15).
- `pos_checks` (restaurant POS): 82,974 checks in 365 daily batches, with checks closed after
  midnight, local timestamps whose UTC offset changes with daylight saving time, corrections,
  voids, duplicates, late rows and a compatible new column (`server_id`, from 2026-04-01).

The counts are printed by `uv run poe lh-generate` (seed 42).

This ADR is written after the fact. The decisions below were implemented and tested between
commits `7af8575` and `522a0c1` (2026-11-12), except two changes made on 2026-12-15 while this
ADR was written: the fix that makes rejected rows idempotent after a crash (`5dc6f78`) and the
DST tests (`7f98fb9`). This records the decisions and their limits in one place.
Every number below comes from a file or a command in this repository.

Constraints: cost zero, local execution, development in WSL2 with CI on Ubuntu and Windows, and
no `pyarrow.parquet` or `pyarrow.dataset` (blocked on the owner's Windows machine).

## Decision

### 1. One YAML data contract per source, checked per batch

- Each source is a `Source` entry in `sources.py` that maps contract versions to files in
  `projects/01-revenue-lakehouse/contracts/` (`pms_reservation_events.yaml` v1 and `_v2.yaml`,
  `pos_checks.yaml` v1). A contract declares columns, a type per column (`string`, `integer`,
  `number`, `decimal_string`, `date`, `timestamp`), whether each is required, optional allowed
  values, the primary key, and `one_of` groups (at least one column of the group must be present).
- `contract.compare_batch` compares a whole batch with the contract and returns one of three
  statuses:
  - `ok`: the batch matches.
  - `compatible`: the batch has columns the contract does not know. They are reported and stay in
    the raw payload; Silver ignores them until a contract adopts them (v2 adopts `loyalty_tier`).
  - `breaking`: a required column (or every column of a `one_of` group) is missing from the whole
    batch, or at least half of a column's non-null values have the wrong type
    (`RETYPED_SHARE = 0.5`). An empty batch is breaking, because every required column is missing.
- A breaking batch is **quarantined**: none of its lines reach Bronze, and the ledger records why.
  Under contract v1, the 139 PMS batches from 2026-06-15 on are quarantined with
  `missing nightly_rate; new loyalty_tier, rate_amount`.
- Below the batch threshold, problems are row-level: a line that is not a JSON object, or a row
  that breaks a column rule, is loaded into Bronze with its reasons in `_row_errors`, and Silver
  routes it to `rejected_rows` / `pos_rejected_rows` instead of the main tables.

### 2. A batch ledger per source, with replay, idempotency and repair

- Bronze keeps every accepted line untouched in `_payload`, plus `_batch_date`, `_source_file`,
  `_file_sha256`, `_line_no`, `_ingested_at`, `_contract_version` and `_row_errors`.
- `ops/batch_ledger_<source>` is an append-only Delta table with one entry per decision about a
  file (`seq`, file name, SHA-256, rows, bad rows, `status`, `action` = `loaded` or `quarantined`,
  contract version, reasons). The newest entry for a file is its current state.
- **Quarantine is a ledger state, not a copy of the data.** The file stays in the landing zone.
- **Replay.** A quarantined file is skipped while its SHA is unchanged and its ledger entry's
  contract version is at least the current one. When a newer contract is published, the file is
  evaluated again. `lh-ingest --contract 1` loads 283 PMS batches and quarantines 139; a second
  `lh-ingest` (contract 2) loads those 139 and skips the 283 already loaded, which stay in Bronze
  under contract version 1.
- **Idempotency.** A file already in Bronze is skipped. The list of loaded files comes from
  Bronze itself (`loaded_batches`), not from the ledger. A loaded file that reappears with a
  different SHA raises `ChangedFileError`: Bronze is immutable.
- **Repair.** Each run writes Bronze first and the ledger second (each write is one Delta commit).
  If the process stops between the two, the next run finds files in Bronze without a `loaded`
  ledger entry and appends entries with `status = repaired`, rebuilt from Bronze, without loading
  anything twice. `test_if_the_ledger_write_was_lost_the_next_run_repairs_it` deletes the ledger
  and checks exactly that.

### 3. Restaurant business day starts at 04:00 America/Los_Angeles

- POS timestamps carry the local UTC offset (`-08:00` in winter, `-07:00` in summer; both appear
  in the generated data, checked by `test_timestamps_follow_daylight_saving_time`).
- Silver computes `business_date` as the local wall-clock time of `closed_at` in
  `America/Los_Angeles`, minus four hours, cast to a date (`POS_CHECKS` in `silver.py`). Every
  DuckDB connection sets `TimeZone = 'UTC'`, so results do not depend on the machine's zone.
- **Why 04:00:** a restaurant's service day does not end at midnight. 1,126 checks close after
  midnight and belong to the previous service day. **Why local time and not UTC:** cutting at UTC
  midnight would put every check after 16:00 local (17:00 in summer) on the wrong day; the test
  asserts more than 10,000 such checks. `test_the_day_ends_at_four_in_the_morning_local_time`
  pins the boundary: 03:59:59 belongs to the previous day, 04:00:00 to the new one.
- **DST.** The offset in the timestamp fixes the instant; converting the instant to Los Angeles
  wall time uses the time-zone database. The cut is on wall-clock time, and the clocks change at
  02:00, before the 04:00 cut, so the skipped or repeated hour falls in the business day that
  started the evening before: in 2026 the business day of 2026-03-07 lasts 23 hours and the one
  of 2026-10-31 lasts 25 hours.
  `test_a_dst_night_puts_every_check_in_exactly_one_business_day` places one check every
  15 minutes over the two business days around each change, computes the expected day
  independently (the interval from 04:00 local to 04:00 local the next day, with `zoneinfo`), and
  checks every assignment and the daily covers: 92 and 96 checks around the spring change, 100
  and 96 around the autumn one, with no check lost or counted twice. Replacing the zone with a
  fixed UTC-8 offset makes both cases fail.
- **Revisions and voids.** Each POS row is one revision of a check. Silver keeps the highest
  revision (`row_number() over (partition by check_id order by revision desc)`), whatever order
  the rows arrive in. A void is a revision with `status = 'void'`; Gold counts only
  `status = 'closed'`, so a voided check contributes nothing. Duplicate deliveries are removed by
  `(check_id, revision)`, keeping the first delivery. The business day is taken from the
  `closed_at` of the winning revision.
- Gold has a row for every venue and day, with zeros on a day without sales.
- Hotels have no business-day cut: a room-night belongs to a date `d` with
  `check_in <= d < check_out`. Event order uses the instant, not the wall clock:
  `test_dst_changes_neither_event_order_nor_room_nights` sends events in the repeated hour of
  2026-11-01, where the later event has the earlier wall-clock time, and in the spring change of
  2026-03-08, and checks the winning state and the room-nights in Gold.

### 4. Incremental Silver with MERGE

- `lh-silver` is incremental by default; `--full` rebuilds from Bronze. Both paths use the same
  SQL constants (`PARSED`, `EVENTS`, `RESERVATIONS`, `POS_PARSED`, `POS_REVISIONS`, `POS_CHECKS`).
- **State.** `ops/silver_state_<source>` records the `(file, sha)` pairs Silver has processed.
  Pending work is the set of Bronze files not in that table. A full rebuild overwrites it with
  everything in Bronze, so the next incremental run continues from there.
- **Steps for one source.** (1) Read only the pending Bronze files and deduplicate within them.
  (2) MERGE the events (or POS revisions) by key, insert-only: the first delivery wins, as in the
  full rebuild. (3) Take the reservations (or checks) those rows touch, re-read all their events
  from Silver, recompute their state with the same SQL, and MERGE the result as an upsert.
  (4) MERGE the rejected rows by Bronze line (`_source_file`, `_line_no`), insert-only.
  (5) Record the processed files in the state table.
- **A crash before step (5) is repaired by the retry.** Every write before it is idempotent: the
  event MERGE and the rejected-row MERGE are insert-only by key, and the state upsert recomputes
  from all events. If the process stops before the state is recorded, the next run processes the
  same files again and ends with the same tables.
  `test_a_crash_before_the_state_is_recorded_is_repaired_by_the_retry` makes the state write
  fail for each source, reruns, and compares every Silver table of that source, including the
  rejected rows, with a run that did not fail.
- A late event for an old reservation makes that reservation "touched", so it is recomputed from
  all its events and the latest state by event time wins, as in the full rebuild.
- **Chunked `in (...)` queries.** Steps (1) and (3) select rows by a list of keys.
  `delta_io.read_where_in` sends the keys in chunks of 100 (`IN_CHUNK`). The recorded cause is
  that a single query with a huge `in (...)` list crashed the Delta query engine (DataFusion,
  used through `deltalake.QueryBuilder`) with a stack overflow on Windows CI, because Windows
  threads have a 1 MB stack, while the same query passed on Linux. That cause is recorded only in
  a comment in `delta_io.py` and in `CLAUDE.md`; no CI log of the failure is kept. Keys are
  escaped as SQL literals; a test passes an id containing a quote.
- **Equivalence is tested, not assumed.** `test_incremental_silver_equals_a_full_rebuild` loads
  the same generated files in five waves, updates Silver after each one, and compares
  `reservation_events`, `reservations`, `rejected_rows`, `pos_check_revisions`, `pos_checks` and
  `pos_rejected_rows` with a full rebuild (ignoring `_ingested_at`). The generator writes no
  invalid lines, so the test adds two (one not JSON, one with an unknown venue) to each of three
  files per source, in different waves: six rejected rows per source. Other tests cover a late
  older event, an event delivered twice in different waves, a second run that does nothing, and
  continuing after a full rebuild.

### 5. The benchmark, as measured

`uv run poe lh-benchmark` builds N days of history, lands one more daily batch for both sources,
and times a full rebuild against the incremental MERGE (median of 3 runs), after checking that
both give identical tables. `BENCHMARK.md` holds two separate measurements. They ran in
different environments and at different code versions (the second includes the rejected-row
MERGE, which the generated data never triggers), so each table is read on its own.

**First: 2026-11-12, Windows AMD64, 22 CPUs, Python 3.12.15, DuckDB 2.0.0, deltalake 1.6.6.**

| History | Bronze rows | Full rebuild | Incremental MERGE | Speed-up |
|---|---|---|---|---|
| 30 days | 7,842 | 0.19 s | 0.24 s | 0.8x |
| 90 days | 25,251 | 0.24 s | 0.27 s | 0.9x |
| 180 days | 50,525 | 0.35 s | 0.30 s | 1.1x |
| 360 days | 102,150 | 0.54 s | 0.33 s | 1.6x |

**Second: 2026-12-15, WSL2 (Linux x86_64), 22 CPUs, Python 3.12.16, DuckDB 2.0.0,
deltalake 1.6.6.**

| History | Bronze rows | Full rebuild | Incremental MERGE | Speed-up |
|---|---|---|---|---|
| 30 days | 7,842 | 0.32 s | 0.38 s | 0.8x |
| 90 days | 25,251 | 0.40 s | 0.41 s | 1.0x |
| 180 days | 50,525 | 0.52 s | 0.37 s | 1.4x |
| 360 days | 102,150 | 0.76 s | 0.41 s | 1.8x |

In both, the incremental path is slower with little history, which is consistent with a fixed
MERGE cost; this has not been profiled. In both it becomes faster somewhere between 90 and
180 days of history (on WSL2 the two are level at 90 days), and the gap grows with history.
Absolute times differ between the two environments, and another machine can give other
numbers; rerun the command to measure your own.

### 6. Verification against the generator's truth

The generator writes the true daily KPIs (`data/truth/hotel_daily.csv`,
`data/truth/restaurant_daily.csv`). `lh-verify` full-outer-joins Gold with the truth on
`(date, venue)` and fails on any missing row or any measure that differs by more than 0.005:

```
hotel_daily: gold matches the truth on all 730 venue-days
restaurant_daily: gold matches the truth on all 730 venue-days
```

730 is 2 venues × 365 days (2025-11-01 to 2026-10-31) per table. The tests assert the same
(`test_gold_matches_the_truth_on_every_hotel_day`,
`test_gold_matches_the_truth_on_every_restaurant_day`). With contract v1 only, verification
fails from mid-June onwards (`test_quarantined_batches_leave_a_visible_hole_in_gold`), so the
check does detect missing data. Before publishing, Gold is also checked against
`contracts/gold_kpis.yaml` (exact columns and types, row checks); if that fails, nothing is
written.

### 7. DuckDB + `deltalake` locally, not PySpark

- **Locally:** DuckDB runs the SQL in-process; `deltalake` (delta-rs) writes, reads and MERGEs
  Delta tables. Both are pip-installable wheels with no JVM, which keeps cost at zero, setup at
  `uv sync`, and CI identical on Ubuntu and Windows. The data is small (102,150 Bronze rows at
  360 days in the benchmark), so a distributed engine would add start-up time and operational
  weight without a benefit we can measure here.
- **Delta, not plain files:** Delta gives atomic commits per write (which the ledger repair
  relies on), MERGE, and a table format that Spark and Databricks read natively.
- **What changes on Databricks (planned, not done; nothing here has been run there):**
  - The Delta tables, the contract YAML files and the ledger/state design carry over as concepts.
  - The SQL is DuckDB dialect (`json_extract_string`, `at time zone`, `interval 4 hour`) and
    would need to be ported to Spark SQL and retested against the same truth files.
  - `read_where_in` is a workaround for a local engine limit. On Spark the natural form is a join
    against a table of keys; whether chunking is still needed would have to be checked.
  - Reading Delta through `QueryBuilder` and the pyarrow restrictions are specific to the owner's
    Windows machine and do not apply on a cluster.
  - File discovery, concurrency between writers, small-file compaction and scheduling are not
    designed here and would need their own decisions.

## Alternatives considered

- **Quarantine individual rows instead of whole batches.** Used for row-level problems. Rejected
  for schema changes: a renamed column affects every row, and loading half-understood batches
  would produce plausible but wrong revenue.
- **Copy quarantined files to a quarantine folder.** Rejected: the ledger state is enough, the
  landing file stays the single copy, and replay needs no move back.
- **Ledger as the source of truth for what is loaded.** Rejected: the ledger and Bronze are two
  Delta commits, so they can disagree after a crash. Bronze is what Silver reads, so it decides
  what is loaded, and the ledger is repaired from it.
- **Write the rejected rows and the Silver state in one step.** Not possible as one atomic
  operation: each Delta table commits on its own. Making every write before the state idempotent
  gives the same result after a retry with no new mechanism.
- **Business day cut at UTC midnight or at local midnight.** Rejected for the reasons in
  section 3; both misplace checks that the truth assigns to the service day.
- **Full rebuild only.** Kept as `--full` and as the reference the incremental path is tested
  against. At 30 days it is faster than the MERGE; at 360 days it is slower.
- **Partitioning Bronze to speed up the incremental reads.** Not done. The working hypothesis,
  stated as such in the README, is that most incremental time is the Delta MERGE itself, which
  partitioning would not reduce. It has not been profiled; no profile is kept in the repository.
- **PySpark locally.** Rejected for the reasons in section 7.

## Consequences

- Adding a source means a `Source` entry, a contract, a generator, Silver SQL and tests. Bronze,
  the ledger, quarantine and replay need no change (the POS source was added this way).
- A breaking change at the source stops that source's data at Bronze until a person publishes a
  new contract version. The KPI hole is visible in `lh-verify`, not silent.
- Bronze rows keep the contract version they were loaded with; replay does not reload batches that
  were already accepted under an older contract.
- Any change to Silver SQL must keep the incremental and full paths equal; the five-wave test
  enforces it.
- Every run appends small Delta commits to Bronze, the ledger and the state tables. There is no
  compaction or vacuum step.
- **Fixed gap (rejected rows after a crash):** rejected rows used to be appended before the
  processed files were recorded, so a run that stopped between the two writes duplicated them on
  the retry. They are now written with an insert-only MERGE by Bronze line, the crash test above
  reproduces the failure (it failed before the fix) and passes after it, and the rejected-row
  tables are part of the equivalence test. The cost is one more MERGE per run that has rejected
  rows; the generated data has none, so the benchmark does not measure it.
- The pipeline is single-writer. Two concurrent `lh-ingest` or `lh-silver` runs on one data
  directory are not supported.

## What this does not prove

- **The data is synthetic, and the hostile source was written by the same author as the
  pipeline.** Every defect the pipeline handles is one the author chose to inject. Matching the
  truth on 730 venue-days proves the pipeline handles those defects; it says nothing about
  defects a real PMS or POS would produce that are not in the generator.
- **The truth and the pipeline share assumptions.** Both use the 04:00 cut, America/Los_Angeles,
  "highest revision wins" and "a void counts for nothing". If those rules were wrong for a real
  restaurant, both sides would be wrong in the same way and `lh-verify` would still pass.
- **DST is tested on the two 2026 changes only, with hand-made rows.** The expected business day
  in that test is computed independently, but it encodes the same 04:00 rule; it shows the rule
  is applied correctly across a change, not that the rule is right for a real restaurant.
- **The PMS DST test has not been seen to fail.** The POS DST test was run against a wrong
  implementation (a fixed UTC-8 offset) and failed; the PMS one
  (`test_dst_changes_neither_event_order_nor_room_nights`) was never run against an
  implementation that orders events by wall-clock time, so its power to detect that error is
  argued, not shown.
- **A revision never moves a check to another day in the generated data.** Revision 2 keeps the
  original `closed_at`, so the rule "the business day comes from the winning revision" is not
  exercised against a real-world case where a correction changes the closing time.
- **The benchmark is two environments, sub-second timings, median of 3 runs, at most 102,150
  Bronze rows.** It shows where the incremental path starts to win in those environments; it
  does not show how either strategy scales to production volumes.
- **Incremental equals full rebuild for the waves tested,** with one seed and one wave size. The
  test is strong evidence for the logic, not a proof for every arrival order.
- **Nothing has run on Databricks.**
