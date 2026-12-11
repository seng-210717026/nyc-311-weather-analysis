# Pipeline — NYC 311 Service Requests + Open-Meteo Weather

## 1. The graph

### Pipeline execution graph

    Windows Task Scheduler
            |
            v
    scripts/run_scheduled_pipeline.sh
            |
            +--> src/run_pipeline.py
            |       |
            |       +--> src/ingest.py
            |       |       +--> Open-Meteo API --> data/raw/weather/
            |       |       +--> NYC 311 API --> data/raw/nyc311/
            |       |
            |       +--> src/load.py --> Analytical SQLite DB
            |       |
            |       +--> src/clean.py --> Clean analytical tables
            |       |
            |       +--> src/validate.py --> STOP / WARN / INFO
            |       |
            |       +--> data/pipeline_log.db
            |               (runner records each executed step)
            |
            +--> src/monitor.py
            |       (runs after the runner exits, including on failure)
            |       +--> Read pipeline_log.db
            |       +--> Read analytical DB (read-only)
            |       +--> PASS / ALARM
            |
            +--> Timestamped wrapper log and final exit code

### Pipeline steps

| Step | Input | Output | Rebuildable from |
|---|---|---|---|
| INGEST | Socrata NYC 311 API, Open-Meteo Archive API, saved watermark/checkpoint state, shared UTC run time | Timestamped raw NYC 311 JSON pages, a raw weather JSON snapshot, and updated ingestion state | API responses can be requested again, but source data may change. Retained raw files are the reproducibility boundary for downstream processing. |
| LOAD | Landed NYC 311 raw pages and the selected weather raw snapshot | Loaded analytical SQLite tables, dimensions, and quarantine records | The retained raw archive under `data/raw/` |
| CLEAN | Loaded analytical tables, version-controlled mapping CSV files, and `clean_config.py` rules | Rebuilt clean analytical tables | The loaded analytical tables and the same version-controlled cleaning configuration and mappings |
| VALIDATE | Analytical database, shared `PIPELINE_RUN_TIME`, `PIPELINE_RUN_ID`, and pipeline run-log context | STOP/WARN/INFO results and a validation exit code | The same database state and pipeline run context |

### Rebuildability boundary

Ingestion depends on live external sources and persisted incremental state. Repeating
an ingestion request later does not guarantee byte-identical source responses.

Once the raw responses have been landed and retained, the downstream analytical
build can be reconstructed without making additional API requests:

`data/raw/` → `src/load.py` → `src/clean.py` → `src/validate.py`

The loader reprocesses the retained NYC 311 raw archive and selects the newest
weather snapshot. The cleaner rebuilds its clean layer transactionally.
Validation evaluates the resulting database using the shared pipeline clock
and run context.

The independent pipeline run log is maintained separately from the analytical
database. The monitor reads both databases without modifying them and is
invoked by the shell wrapper after the runner finishes.

## 2. Design decisions

| Decision | Our choice | Why |
|---|---|---|
| Ingestion: where each run starts | For the initial run, the configured watermark `2026-10-11T12:34:09.616565Z` minus 24 hours; for later runs, the last successful pipeline run-time watermark minus 24 hours. Resume from the saved `:updated_at` and `unique_key` checkpoint when a catch-up is unfinished | Rechecks recent source updates and allows an interrupted extraction to continue without falsely advancing the watermark |
| Overlap | 24 hours | Daily runs create an approximately 48-hour query lookback. The observed run-time-to-update intervals are right-censored by this query window and do not prove that all late updates are captured |
| Loading | Full local replay of all landed NYC 311 raw pages, plus the newest weather snapshot, using guarded UPSERTs; the loader uses a separate hardcoded weather-coverage start date of `2025-10-12` | Replays retained source data deterministically and incorporates later versions through guarded UPSERTs |
| Version rule | `retrieved_at`, derived from the shared UTC pipeline `run_time` embedded in each raw filename | An incoming row replaces a stored version only when its run-time-derived timestamp is later |
| Cleaning | Transactional full rebuild; fixed thresholds derived from the M3 profiling period, 2025-10-12 through 2026-10-11 | Keeps the clean layer reproducible and independent of the pipeline clock |
| The clock | One shared timezone-aware UTC `--run-time`; the runner defaults it to the time captured at startup | Gives ingestion and validation the same time boundary and supports reproducible runs |

As measured on 2026-12-11, the retained NYC 311 raw archive contained 664 files and occupied approximately 18 GB. The loader replays all retained NYC 311 JSON pages on each run, rather than relying on a database-only incremental append. It also loads the newest weather snapshot. The file inventory is a storage measurement, not a unique-request count: retained snapshots and overlapping extraction windows can contain multiple versions of the same request.

### Full-reload volume and observed step durations

The following measurements are calculated from successful step records in `pipeline_log.db`, using `finished_at - started_at`. They summarize both scheduled and manual successful executions; they are not scheduled-run-only statistics. P90 uses the nearest-rank method. Three successful manual runs used `--skip-ingest`, so they contribute to the load, clean, and validation samples but not to the ingestion sample.

| Pipeline step | Successful executions | Median | P90 | Maximum |
|---|---:|---:|---:|---:|
| `src/ingest.py` | 18 | 10.27 min | 67.40 min | 103.64 min |
| `src/load.py` | 21 | 16.69 min | 21.92 min | 27.04 min |
| `src/clean.py` | 21 | 24.49 min | 31.57 min | 32.82 min |
| `src/validate.py` | 21 | 1.20 min | 1.60 min | 2.15 min |

The most recent successful scheduled load took approximately 17.6 minutes on 2026-12-10 (`7fca3516`). The preceding recovery load on 2026-12-09 (`d509bd12`) took approximately 25.0 minutes. This variation is one reason not to infer a fixed capacity boundary from a simple linear fit.

The earlier four-hour timeout date projection has been withdrawn. The available observations do not support a reliable calendar-date forecast: successful runs include different execution modes and ingestion windows, while the loader replays the retained archive. Continue monitoring archive storage and actual step durations; reassess capacity using a larger and consistently classified set of measurements.

The loader derives `retrieved_at` from the shared UTC pipeline `run_time` embedded in each raw filename; it does not represent the actual wall-clock time when the file was downloaded. The source field `:updated_at` determines the NYC 311 extraction window and ordering; it is not retained as a column in `service_requests` and is not the loader's version-comparison field. The schema's `resolution_action_updated_at_utc` is a separate timestamp and must not be confused with Socrata's system `:updated_at` field. The UPSERT condition compares the incoming run-time-derived `retrieved_at` with the value already stored. A manually supplied historical `--run-time` produces an earlier filename timestamp, but the guarded UPSERT prevents it from replacing a version with a later stored `retrieved_at`.

The cleaning process rebuilds the clean layer in a transaction. Borough-specific upper IQR fences for precipitation and wind speed were derived from M3 profiling. Values above these fences are flagged as `unusual_high`; the IQR rules do not delete or replace those original values.

The cleaning rules operate row by row. Their fixed borough-specific IQR fences are defined in `clean_config.py`. The cleaning code does not use the shared pipeline `--run-time`, so cleaning outcomes do not depend on batch timing.

### Pipeline-clock interval relative to source updates

For each NYC 311 record returned in the routine sample, the interval was calculated as:

`pipeline run_time embedded in raw-page filename − record :updated_at timestamp`

The filename timestamp is generated from the shared UTC pipeline `run_time`, captured once at runner startup. It is not the wall-clock time when the raw page was received or written. The source `:updated_at` timestamp represents the record's last modification, not a separately verified first-publication time. This interval therefore describes the age of the source modification relative to the pipeline clock for records returned by the query; it is not an end-to-end retrieval-latency measurement.

The routine daily sample began with the 2026-11-25 snapshots:

| Metric | Observed result |
|---|---:|
| Raw files | 80 |
| Records | 1,567,079 |
| Missing `:updated_at` values | 0 |
| Median run-time-to-update interval | 16.947 hours |
| P90 run-time-to-update interval | 16.949 hours |
| P95 run-time-to-update interval | 16.949 hours |
| P99 run-time-to-update interval | 40.932 hours |
| P99.9 / observed maximum interval | 40.949 hours |
| Records with interval above 24 hours | 20,354 (1.299%) |
| Records with interval above 48 hours | 0 |

The maximum observed run-time-to-update interval of 40.949 hours should not be interpreted as a measured 7.1-hour safety margin. A minute-level inspection of the three routine daily raw-file groups showed a strong concentration around 02:33 UTC:

| Extraction group | Raw files | Records | Dominant `:updated_at` minute | Records at that minute |
|---|---:|---:|---|---:|
| 2026-11-25 | 26 | 516,962 | 2026-11-25 02:33 UTC | 500,923 (96.90%) |
| 2026-11-26 | 27 | 521,268 | 2026-11-26 02:33 UTC | 503,452 (96.58%) |
| 2026-11-27 | 27 | 528,849 | 2026-11-27 02:33 UTC | 511,815 (96.78%) |

The dominant minute accounts for approximately 96.75% of records across these three daily samples. Smaller groups include records from the previous day's approximately 02:33–02:34 UTC update and later updates on the extraction day, around 02:39–02:52 UTC. This pattern is consistent with a recurring daily bulk-update cycle. The 24-hour overlap therefore rechecks the previous observed daily update cycle within the approximately 48-hour routine query window. This is sample-based evidence for the overlap design, not a source guarantee or proof that every future late update will be captured.

The query restricts `:updated_at` to the extraction window, so the sample is right-censored at its approximately 48-hour lower boundary. The zero records with intervals above 48 hours is a consequence of that query boundary, not evidence that older source updates do not exist. The filename timestamp represents the runner's captured `run_time`, not the actual download time; these figures do not measure end-to-end retrieval latency.

A broader sample of 184 files and 3,616,754 records included the initial catch-up of older records. Its run-time-to-update interval distribution is not representative of routine daily retrieval and was not used to justify the 24-hour overlap.

For Open-Meteo, the six-day finalization lag is a conservative project setting, not a measured maximum publication delay. Each request ends six New York local calendar days behind the shared pipeline clock. The raw response also requests the preceding local day as a boundary buffer. The raw JSON is preserved unchanged; the loader trims the buffer before inserting analytical weather observations.

### The source's memory

The NYC 311 Socrata endpoint exposes a live historical dataset, but this project has not established a contractual retention period or a maximum delay guarantee for changes represented by `:updated_at`.

The project query has a lower creation-date boundary of `2025-10-12`. It selects records whose `:updated_at` falls between the extraction window start and the shared pipeline `run_time`. Records created before the project start date are outside the project's defined scope, even if they are later modified.

Each ingestion invocation is limited to 1,500,000 records. The three observed routine extraction runs returned 516,962, 521,268, and 528,849 records on 2026-11-25, 2026-11-26, and 2026-11-27 respectively. Their average was approximately 522,360 records per extraction. Because each normal daily query includes a 24-hour overlap, its time window is approximately 48 hours. The 1,500,000-record cap is therefore equivalent to approximately 2.87 average routine extraction batches, not 2.87 calendar days of outage capacity. Calendar-day recovery capacity cannot be inferred reliably from these three overlapping snapshots alone; actual backlog depends on the outage duration and source update volume.

If more records remain when the cap is reached, ingestion fails with exit code `1` and preserves its checkpoint. The failure is visible in the ingestion and wrapper logs; the partial query window is not treated as successful. The successful watermark is not advanced until the entire query window has been downloaded. A later invocation can resume from the saved `:updated_at` and `unique_key` position. Recovery may therefore require multiple invocations when the backlog exceeds one run's cap. After a long outage, several consecutive catch-up invocations may fail with code `1` while the remaining backlog still exceeds the per-run cap.

The raw page archive is retained locally and is not deleted by the pipeline. A long outage can still require explicit reconciliation or backfill if source history is no longer available, the backlog is unusually large, or a correction falls outside the configured overlap. The daily overlap alone is not a guarantee that every historical source change will be captured.

An unfinished catch-up is visible through the ingestion failure in the pipeline and wrapper logs and through the preserved checkpoint in `data/state/`. Operators should check the checkpoint and successful watermark before treating a later run as a normal incremental refresh.

## 3. Operations

### Run by hand

Run the complete pipeline through the shell wrapper:

    scripts/run_scheduled_pipeline.sh manual

The wrapper accepts `scheduled` or `manual`. If no argument is supplied, it defaults to `scheduled`; therefore, always pass `manual` for an interactive run. The wrapper requires `.env`, changes to the project root based on its own location, sets a restrictive file-creation mask, and writes output to a timestamped log under `logs/`.

The wrapper runs the pipeline runner first and then runs the monitor, even if a pipeline step fails. If the pipeline returns a nonzero exit code, that code takes precedence over the monitor's exit code.

For a controlled runner invocation with an explicit UTC clock, source the local environment first:

    set -a
    source .env
    set +a
    .venv/bin/python src/run_pipeline.py --run-time 2026-11-28T19:30:00Z

A direct invocation of `src/run_pipeline.py` does not invoke the shell wrapper or the monitor. Run `src/monitor.py` separately when using the runner directly.

### Rebuild and backfill

Rebuild the analytical database from already landed raw files without making new API requests:

    set -a
    source .env
    set +a
    .venv/bin/python src/run_pipeline.py --skip-ingest
    .venv/bin/python src/monitor.py

The `--skip-ingest` option runs the load, clean, and validation steps against the retained raw archive. The runner also accepts `--db` to direct those steps to an alternate database path, which is useful for isolated rebuild tests.

This operation is a downstream rebuild, not a source backfill. There is no dedicated automated historical-backfill command in the current interface. A backfill or reconciliation beyond the configured overlap requires an explicit source query and state-management procedure. Preserve the existing watermark and checkpoint before changing extraction boundaries; do not delete `data/state/` or reset the watermark simply to force a re-download.

After an intentional backfill has landed additional raw pages, run the downstream rebuild so the analytical database incorporates the retained archive.

### Query construction and parameter handling

SQLite runtime values are passed through `?` placeholders rather than interpolated into SQL text. The loader's dynamic dimension-table and key-column identifiers come from the fixed in-code `DIMENSION_CONFIG`; they are not taken directly from source-record values. The NYC 311 `$where` expression is SoQL, not SQL. Since SoQL does not use SQLite-style parameter binding in this request, string literals are escaped through `quote_soql()`, which doubles embedded single quotes before adding the surrounding quotes.

### Exit codes

The runner, child processes, wrapper, and monitor use the following exit codes:

| Exit code | Source and meaning |
|---|---|
| `0` | Runner: all enabled steps succeeded. Monitor: all checks passed. Wrapper: both pipeline and monitor succeeded. |
| `1` | General application failure, or monitor ALARM. |
| `2` | Runner: invalid arguments or run-time. Wrapper: invalid trigger or missing `.env`. Monitor: invalid `--now` value or command-line usage. |
| `75` | Runner: another invocation holds the pipeline lock; no pipeline step starts. |
| `124` | Runner: a child step exceeded its configured timeout. |
| `127` | Runner: a child process could not be started. |
| `128 + signal` | Runner: stopped after a handled signal. SIGINT returns `130`, SIGTERM `143`, and SIGHUP `129`. |
| Other nonzero child codes | The runner preserves the child's original exit code rather than converting every failure to `1`; for example, the step-failure drill uses code `21`. |

The wrapper gives priority to the pipeline's nonzero exit code. If the pipeline succeeds, it returns the monitor's code. A missing `.env` is detected before the runner or monitor starts, so that wrapper invocation exits with code `2` without a monitor result.

### Logs and run identity

The wrapper creates a log file named:

`logs/<trigger>_<UTC timestamp>.log`

For example:

`logs/manual_20261123T180051Z.log`

The wrapper redirects both standard output and standard error to this file. It uses `umask 077` so newly created log files are not made broadly accessible by default.

The runner maintains `data/pipeline_log.db` separately from the analytical database. The `src/db.py` `connect()` helper defaults to the analytical database and enables foreign-key enforcement and `sqlite3.Row` results. The runner uses plain `sqlite3.connect()` for this separate pipeline log database. Its `pipeline_run` table is SQLite `STRICT` and records one row for each executed step:

| Column | Meaning |
|---|---|
| `run_id` | Eight-character identifier for the pipeline invocation |
| `run_time` | Shared timezone-aware UTC pipeline clock |
| `step` | Executed child step |
| `started_at` | Actual step start time in UTC |
| `finished_at` | Actual step finish time in UTC |
| `exit_code` | Child or runner-assigned exit code |
| `rows_added` | Loader's `PIPELINE_ROWS_ADDED` metric, when available |
| `detail` | Trigger and step-result details |

The primary key is `(run_id, step)`. The runner creates the run ID once and captures the shared pipeline time once at startup. It passes `PIPELINE_RUN_ID` and `PIPELINE_RUN_TIME` to child processes; ingestion and validation also receive the explicit run-time argument.

Each completed or failed step is recorded independently. If a run is rejected because the lock is already held, no `pipeline_run` row is created because no child step was executed. The wrapper log still records that attempt and its exit code.

The following runtime files are local and excluded from Git:

- `data/pipeline_log.db` and its SQLite sidecar files
- `data/pipeline.lock`
- `data/state/`, including the NYC 311 watermark and checkpoint
- `logs/`
- Raw data and the generated analytical database

The pipeline log database and analytical database must be copied separately for submission if required by the course.

### Locking and stale-lock recovery

The runner creates `data/pipeline.lock` using exclusive file creation (`O_CREAT | O_EXCL`). If another process already owns the lock, the new invocation exits with code `75` without executing a pipeline step. During normal shutdown, the runner removes its lock in a `finally` block.

An abrupt machine shutdown, forced process termination, or SIGKILL may prevent cleanup and leave a stale lock. Do not delete a lock merely because it is old. First inspect its recorded run ID and PID:

Replace `<PID>` with the numeric PID shown in `data/pipeline.lock`; do not type the angle brackets.

    cat data/pipeline.lock
    ps -p <PID> -o pid=,stat=,args=
    pgrep -af 'src/(run_pipeline|ingest|ingest_weather|ingest_nyc311|load|clean|validate)\.py'

Confirm that the recorded runner PID is not active and that no child process from the same pipeline invocation is still operating. Also inspect the latest wrapper log and `data/pipeline_log.db`.

Only after confirming that the runner and all its child processes have stopped, remove the stale lock manually:

    rm data/pipeline.lock

Never remove a lock while a pipeline process is active. The runner does not reclaim stale locks automatically because a PID may have been reused by an unrelated process.

### Step timeouts and interruption

The runner applies these upper bounds to child steps:

| Step | Timeout |
|---|---:|
| `src/ingest.py` | 4 hours |
| `src/load.py` | 4 hours |
| `src/clean.py` | 4 hours |
| `src/validate.py` | 1 hour |

The runner starts each step with `subprocess.Popen` and `start_new_session=True`, creating a separately manageable process group. This allows it to enforce per-step timeouts and terminate the child together with descendants started by an orchestration script such as `ingest.py`. If a timeout expires, it sends SIGTERM to the complete process group, waits up to three seconds, and then sends SIGKILL to any remaining processes. The runner waits for process-group termination before recording the timeout and releasing the lock.

The runner handles SIGINT, SIGTERM, and SIGHUP. If one arrives during a step, it terminates the active process group, records the interrupted step with exit code `128 + signal`, stops later steps, and releases the lock. SIGKILL and abrupt machine shutdown cannot be handled and may leave a stale lock.

### Validation rules

`src/validate.py` classifies validation results as STOP, WARN, or INFO.
All STOP checks must pass for validation to succeed.

**STOP — pipeline-blocking conditions:**
- Raw and clean service-request row counts differ.
- Raw and clean weather-observation row counts differ.
- Foreign-key integrity violations exist.
- Service-request or weather values violate required validity rules.
- No borough has service-request coverage.
- The current load cannot be identified or its volume history cannot be read.

**WARN — conditions requiring attention:**
- Missing coordinates exceed 10% in a named borough. `UNSPECIFIED` is reported separately and excluded from this threshold.
- The latest service-request date for a borough is more than seven days behind the shared `run_time`, evaluated using `America/New_York`.
- `rows_added=0`, or a positive load is at least ten times the historical median.

**INFO — reported data limitations:**
- Project-specific source limitations, including unspecified boroughs, unresolved creation timestamps, and a due-date missing share above 95%.
- Fewer than three previous successful positive loads are available for a volume baseline.

The volume check examines up to seven previous successful positive loads. It requires at least three observations before calculating the median baseline. The spike threshold is ten times that median.

`rows_added` counts newly inserted service-request and weather fact rows; it does not count updates to existing rows. Replaying an unchanged raw archive can therefore produce `rows_added=0`. This produces a run-level WARN, not a permanent data-quality failure. A WARN does not by itself fail validation: the pipeline can succeed when all STOP checks pass.

### Monitoring operation

`src/monitor.py` is invoked by the shell wrapper after the runner exits. It opens the pipeline log database and analytical database read-only. It is not a separate scheduled task or an independent dead-man's switch; when the scheduled wrapper is not invoked, no independent monitor execution occurs.

The monitor supports `--now` for reproducible time-dependent checks. Its four checks are:

| Check | Rule |
|---|---|
| Last successful scheduled run | Alarm if no complete scheduled run is recorded or the latest successful scheduled run is more than 36 hours old |
| Scheduled-run gaps | Alarm if a gap between scheduled attempts exceeds 36 hours; inspect the seven-day lookback and its preceding baseline |
| Weather completeness | Check every borough-hour pair for the latest seven finalized New York local dates |
| Weather freshness | Alarm if a borough's newest weather observation is more than eight days old or is unexpectedly in the future |

The completeness check respects New York local calendar boundaries, including 23-hour and 25-hour daylight-saving transition days. Its expected end date is calculated from the New York local date at monitor execution time, minus the six-day finalization lag. Weather is refreshed only once per day by the scheduled pipeline at 22:30 Europe/Istanbul. When New York crosses midnight (approximately 08:00 Istanbul during Eastern Standard Time and 07:00 during Eastern Daylight Time), the monitor's expected seven-date window advances before that day's weather snapshot has been ingested. A standalone monitor run between this date rollover and the daily weather refresh can therefore report a temporary completeness ALARM for the newly expected date. On a normal 24-hour date, this can appear as 120 missing borough-hour observations (five boroughs multiplied by 24 hours); daylight-saving transition dates have 23 or 25 hours per borough. Interpret such an ALARM against the latest successful weather ingestion and its raw snapshot. This timing effect was confirmed on 2026-11-23. The scheduled wrapper started at 18:02:12Z while a manual pipeline run held the lock. The pipeline attempt returned exit code `75`, but the wrapper still ran the monitor. At that time, the monitor expected weather through 2026-11-17, while the analytical database had not yet received that day's refreshed snapshot. It reported exactly 120 missing borough-hour observations, equal to five boroughs multiplied by 24 hours. The overlapping manual run later completed its weather refresh, and its subsequent monitor check passed for the same 2026-11-11 through 2026-11-17 period. This also demonstrates that a lock-rejected pipeline attempt can still execute the wrapper's monitor. A separately scheduled monitor should run after the pipeline's expected completion window, not concurrently with its SQLite write steps.

Monitor exit codes are:

- `0`: all four checks pass.
- `1`: at least one check is `ALARM`.
- `2`: invalid `--now` value or command-line usage error.

The wrapper runs the monitor after a pipeline failure as long as it passed the initial `.env` check. If the pipeline itself failed, its nonzero code takes precedence over the monitor's result.

## 4. Evidence

### The schedule

The pipeline runs on the development machine through Windows Task Scheduler.

| Setting | Configuration |
|---|---|
| Machine | `Aerith` |
| Environment | WSL 2, Ubuntu 26.04.1 LTS |
| Task name | `NYC311-M5-Daily` |
| Trigger | Daily at 22:30, Europe/Istanbul |
| Exported start boundary | `2026-11-23T22:30:00+03:00` |
| WSL distribution | `Ubuntu` |
| Executable | `C:\WINDOWS\System32\wsl.exe` |
| Script | `scripts/run_scheduled_pipeline.sh` |
| Start when available | Enabled |
| Wake to run | Enabled |
| Multiple instances | `IgnoreNew` |
| Execution time limit | 16 hours |
| Battery restrictions | Disabled |

The task was initially configured to run daily at 20:30 Europe/Istanbul. After the lock conflict observed on 2026-11-23, the trigger was moved to 22:30. The exported task definition records the resulting daily trigger and start boundary `2026-11-23T22:30:00+03:00`. The successful run at 2026-11-22T17:30:04Z (20:30:04 Europe/Istanbul) is consistent with the earlier schedule. The lock-rejected wrapper invocation on 2026-11-23 occurred at 18:02:12Z (21:02 Europe/Istanbul), before the new 22:30 boundary. Its `scheduled` label records the wrapper's trigger context; it does not independently establish which Task Scheduler event launched that invocation.

The sanitized Task Scheduler export is stored at `ops/task_scheduler.xml`.
The XML uses `REPLACE_WITH_WINDOWS_USER_SID` and
`/home/your-linux-user/` as placeholders. It is a repository template,
not a directly runnable task definition. The existing scheduled task was
not changed by sanitizing the exported copy.

The XML has no working-directory setting. The wrapper locates the project
root relative to its own script path, so it does not depend on Task
Scheduler's working directory.


### Run history and missed runs

The following query summarizes the run IDs and step outcomes recorded in `pipeline_log.db`. Lock-rejected invocations that start no child step appear only in the wrapper logs.


```sql
WITH runs AS (
    SELECT
        run_id,
        run_time,
        COUNT(*) AS steps,
        SUM(exit_code <> 0) AS failures,
        MAX(detail LIKE '%trigger=scheduled%') AS scheduled
    FROM pipeline_run
    GROUP BY run_id, run_time
)
SELECT
    MIN(run_time) AS first_run,
    MAX(run_time) AS last_run,
    COUNT(*) AS run_ids,
    COUNT(DISTINCT substr(run_time, 1, 10)) AS run_days,
    SUM(scheduled = 1 AND steps = 4 AND failures = 0)
        AS successful_scheduled,
    SUM(scheduled = 0 AND steps IN (3, 4) AND failures = 0)
        AS successful_manual,
    SUM(failures > 0) AS failed_runs
FROM runs;

```

**Observed query result (2026-12-10 snapshot):**

| Metric | Result |
|---|---|
| First run (UTC) | `2026-11-22T13:52:35.215640Z` |
| Last run (UTC) | `2026-12-10T19:30:02.540217Z` |
| Run IDs | 23 |
| UTC calendar days covered | 17 |
| Successful scheduled runs | 15 |
| Successful manual runs | 6 |
| Failed runs | 2 |

The two failed runs both stopped during `src/ingest.py`. The 2026-11-22 manual attempt `a27506e0` exited with code `1` after approximately 1.5 seconds. A separate manual run, `b3813565`, subsequently completed all four steps successfully and its loader reported `rows_added=477,995`. Both run IDs carry the same recorded `run_time` (`2026-11-22T13:52:35.215640Z`), but their step timestamps show separate attempts. The retained evidence does not establish why the first attempt failed. The other failed run was the 2026-11-28 scheduled attempt, interrupted by SIGHUP (exit code `129`).

At the 2026-11-29 snapshot, scheduled successes had been recorded on 2026-11-22, 2026-11-24 through 2026-11-27, and 2026-11-29. On 2026-11-23 at `18:02:12Z` (21:02 Europe/Istanbul), a scheduled wrapper attempt was rejected with exit code `75` because a manual pipeline invocation (started at about `18:00:51Z`) already held the lock. The wrapper still ran the monitor after the rejected attempt; the resulting weather-completeness ALARM is explained in Section 3. No child step started, so this attempt appears only in the wrapper log, not in `pipeline_run`. The manual run that day succeeded. The next successful scheduled run occurred on 2026-11-24 at `19:30:05Z`; the gap from the previous scheduled success at `2026-11-22T17:30:04Z` was approximately 50 hours, exceeding the monitor's 36-hour threshold.

On 2026-11-28, scheduled run `8a867124` was interrupted by SIGHUP during `src/ingest.py`. Weather ingestion had completed and saved `data/raw/weather/20261128T193002Z_weather_unix.json`, but NYC 311 ingestion had not completed. The wrapper log ends after the NYC 311 ingestion header, within about a minute of the start, and contains no "Page 1" line; that line is printed only after a page has been saved and the checkpoint written. No raw NYC 311 page with this run's timestamp exists. The runner terminated the process group, logged exit code `129`, and released the lock (the later manual run acquired it without conflict). The successful watermark was unchanged. The cause of the SIGHUP has not been established. Because no page was saved, and the checkpoint is written only after a page is saved, this attempt is not expected to have left a checkpoint (not independently verified). Load, clean, and validation did not run. The successful NYC 311 watermark remained `2026-11-27T19:30:05.380056Z`.

Manual recovery run `304c0e43` started on 2026-11-28 at `22:33:59Z` (2026-11-29 at 01:33:59 Europe/Istanbul). All four pipeline steps completed successfully with pipeline exit code `0`. The wrapper's monitor returned `1` because the historical 50-hour scheduled-run gap was still inside its seven-day lookback. The manual recovery did not convert the interrupted scheduled run into a scheduled success.

On 2026-11-29, scheduled run `fbf6ba0e` completed all four pipeline steps successfully with pipeline exit code `0`. Validation passed all STOP checks with zero WARN checks. The load-volume measurement reported `rows_added=10,699`. The wrapper monitor returned exit code `1` because the historical 50-hour gap between the 2026-11-22 and 2026-11-24 scheduled successes remained in its lookback; the other three monitor checks passed. This is a successful pipeline run with a historical monitor ALARM, not a pipeline failure. The 2026-11-29 run is the first successful day in the current consecutive scheduled-run sequence.

Seven consecutive successful scheduled pipeline runs were recorded from 2026-11-29 through 2026-12-05, completing the seven-day pipeline-step success requirement. The corresponding run IDs are `fbf6ba0e` (Nov 29), `6b3a1c87` (Nov 30), `c9339009` (Dec 1), `4268e11e` (Dec 2), `94685ad6` (Dec 3), `3f9c006e` (Dec 4), and `d7e28570` (Dec 5). Each run completed all four pipeline steps with exit code 0. The requirement concerns pipeline-step success and does not require the wrapper monitor to be ALARM-free. The 2026-11-29 monitor still reported the historical 50-hour scheduled-run gap.

#### Deliberate missed-schedule and recovery drill (2026-12-07 to 2026-12-09)

The daily task was deliberately disabled for the 2026-12-07 and 2026-12-08 scheduled windows, then resumed for the 2026-12-09 run. The pre-drill monitor snapshot (2026-12-06 21:37:30Z) showed all four checks passing. No scheduled wrapper logs were present for the two deliberately missed dates.

Scheduled recovery run `d509bd12` started at `2026-12-09T19:30:02.237396Z`. It advanced the source watermark from `2026-12-06T19:30:02.768295Z`, added 55,581 service requests and 360 weather observations, and quarantined zero records. Load, clean, and validation completed successfully; all STOP checks passed with zero WARN checks. The pipeline exited `0`.

The post-recovery monitor (2026-12-09 21:34:54Z) passed last-success, weather-completeness, and weather-freshness checks, but raised the scheduled-gap ALARM for the 72-hour interval between scheduled attempts (threshold: 36 hours). The monitor exited `1`. This is the expected detection of the missed schedule; it does not indicate that the recovery pipeline failed. The before/after monitor output and recovery counts are retained in `docs/evidence/m5_missed_run_recovery.txt`.

### Rebuild, reproducibility, and notebook compatibility evidence

The following isolated tests provide supporting evidence for rebuilding and
reproducing the analytical database:

- `docs/evidence/m5_reproducibility.txt` records two `--skip-ingest` runs
  using the same landed raw files and identical `run_time` values. The
  resulting row counts and SHA-256 hashes matched across all nine tables.
- `docs/evidence/m5_cold_rebuild.txt` records a cold build into a new,
  empty database. Its nine table row counts and SHA-256 hashes matched the
  reproducibility baseline.
- `docs/evidence/m5_m4_fresh_build.txt` records successful execution of all
  15 M4 notebook code cells against an isolated copy of the cold-build
  database, with zero execution errors and eight generated figures.
- `docs/evidence/m5_missed_run_recovery.txt` records the deliberate
  two-day missed-schedule drill, the subsequent successful recovery run,
  and before/after monitor results.

These tests used temporary databases and directories; they did not modify
the production analytical database, raw archive, or saved watermark.

### Drills

The following evidence files are stored under `docs/evidence/`. See [Evidence Index and Reproduction Notes](evidence/README.md) for automated test commands, historical drill descriptions, and evidence classifications.

| Drill | Evidence | Result and scope |
|---|---|---|
| Access denied | `m5_credential_failure_drill.txt` | PASS. HTTP 403 was simulated with mocked responses for both public clients. Each client failed immediately; the isolated runner stopped at ingestion. Neither public API requires an API key, so this is not a real wrong-key test. |
| Step failure and database unchanged | `m5_step_failure_rollback_drill.txt` | PASS. A synthetic child loader changed a value in a temporary SQLite transaction, then exited before commit with code 21. This verifies runner failure propagation and rollback of uncommitted work; it does not exercise src/load.py. The real loader transaction rollback is tested separately by src/checks.py using temporary raw fixtures and a temporary database. All nine table states remained unchanged after an injected LoadError, as recorded in docs/evidence/checks.txt. |
| Step timeout | `m5_step_timeout_drill.txt` | PASS. A temporary copy of the runner used a one-second load timeout against a synthetic ten-second sleep. The runner returned and logged code 124. |
| Process-group timeout | `m5_process_group_timeout_drill.txt` | PASS. A synthetic loader spawned a grandchild that ignored SIGTERM; the runner terminated the complete process group and returned 124. |
| Process-group interruption | `m5_process_group_interrupt_drill.txt` | PASS. SIGTERM was sent while a loader and grandchild were active. Both were terminated, the interrupted step was logged with exit code 143, later steps did not run, and the lock was removed. |
| Concurrent runs | `m5_concurrent_run_lock_drill.txt` | PASS. Two isolated runner processes overlapped. The first completed; the second was rejected with code 75. |
| Older raw file reloaded after newer version | `m5_old_raw_reload_protection_drill.txt` | PASS. The real `src/load.py` loaded a newer synthetic request and then an older version in a second run. The request remained `CLOSED` with the newer `retrieved_at`. |

The seven completed failure drills use isolated temporary directories and databases except for the old-raw-file drill, which deliberately executes the real loader against a temporary database and synthetic raw fixtures. None of these drills uses or changes the production analytical database, raw archive, or saved watermark.

### Monitor test evidence

The isolated monitor test suite exercises all four health checks in passing and alarming conditions and verifies the monitor's expected exit codes. The test output is retained in `docs/evidence/m5_monitor_tests.txt`; reproduce it from the repository root with:

```bash
.venv/bin/python src/test_m5_monitor.py
```

### Tag-day monitor evidence

The tag-day standalone monitor was executed on 2026-12-11 at 00:43:52 Europe/Istanbul (`2026-12-10T21:43:52Z`). It returned exit code `1`. The last successful scheduled run check passed (age 2.2 hours). Weather completeness passed for five boroughs and 168 UTC hours per borough from 2026-11-28 through 2026-12-04. Weather freshness passed with a maximum borough age of 5.74 days. The only ALARM was the 72-hour scheduled-run gap between 2026-12-06 and 2026-12-09 (36-hour threshold), caused by the deliberate missed-schedule drill documented above. This historical gap alarm does not indicate a failure of the 2026-12-10 pipeline run.

The 2026-12-10 scheduled run `7fca3516` completed all four pipeline steps successfully with exit code `0`. It added 12,040 service requests and 120 weather observations, quarantined zero records, and passed all validation STOP checks with zero WARN checks. Its wrapper monitor also reported only the scheduled-gap ALARM; last-success, weather-completeness, and weather-freshness checks passed.

The pre-schedule monitor snapshot from 2026-12-10 (`docs/evidence/m5_monitor_pre_schedule_20261210.txt`) had reported 120 missing borough-hour observations after the New York completeness window advanced but before the daily weather refresh. After the scheduled ingestion, the completeness check passed for the full seven-day window. The complete tag-day monitor output and exit code are retained in `docs/evidence/m5_monitor_tag_day.txt`.

## 5. What can still go wrong

- The monitor runs only after the shell wrapper. There is no
  independent dead-man's switch or separate monitoring schedule.
- Monitor ALARM results have no configured email, SMS, or other
  notification channel. Someone must inspect the wrapper logs.
- The Windows task uses `InteractiveToken`; it depends on the
  configured user having an active Windows session.
- Late NYC 311 changes outside the 24-hour overlap can be missed.
  The source has no verified retention or maximum-delay guarantee.
- The 1,500,000-record catch-up cap can require multiple runs
  after a long outage. Recovery depends on source availability.
- Open-Meteo observations are intentionally delayed by six
  New York local calendar days; recent weather is not represented.
- The daily weather snapshot may still be incomplete or unavailable
  despite retries and the configured finalization lag.
- A long-running SQLite write transaction may prevent a concurrent
  monitor from reading the analytical database.
- The full local raw-archive replay grows with the retained archive.
  Disk capacity and loader runtime may eventually become limiting.
- Abrupt shutdown or SIGKILL can leave a stale pipeline lock.
- On 2026-11-28, the runner received SIGHUP while `src/ingest.py` was active and exited with code `129`. The cause of the signal has not been established from the available logs. The Windows session, Task Scheduler execution history, and WSL lifecycle around the interruption remain investigation points; this failure mode may recur.
- If `.env` is missing, the wrapper exits before running the monitor.
- The pipeline cannot guarantee recovery of source history that is
  no longer accessible or changes that fall outside its query window.
