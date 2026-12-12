# NYC 311 Service Requests and Weather Analysis

## At a glance

| Milestone | Stage | Status | Where |
|---|---|---|---|
| M1 | INGEST | Complete | §3–4, [`docs/M1-Report.md`](docs/M1-Report.md) |
| M2 | STORE | Complete | §10, [`docs/M2-Report.md`](docs/M2-Report.md) |
| M3 | CLEAN | Complete | §13, [`docs/M3-Report.md`](docs/M3-Report.md) |
| M4 | EXPLORE | Complete | §14, [`docs/eda_report.md`](docs/eda_report.md) |
| M5 | OPERATE | Complete | §15, [`docs/pipeline.md`](docs/pipeline.md) |
| M6 | SERVE | Complete | §16, [`docs/design.md`](docs/design.md) |

**Contents:** 1 Project Overview · 2 Date Range and Variables · 3 Data Sources · 4 Historical M1 Snapshot Status · 5 Repository Structure · 6 Requirements · 7 Setup and Execution · 8 Historical Validation and Join Strategy (M1–M4) · 9 Historical M1 Snapshot Limitations · 10 M2 Schema and Database Load · 11 Current Status · 12 Team · 13 Data Quality (M3) · 14 Exploration (M4) · 15 Daily Pipeline (M5) · 16 Serving Layer (M6)

## 1. Project Overview

This project investigates whether the volume and types of New York City 311 service requests vary with local weather conditions, time of day, and day of the week.

It combines two public data sources:

- NYC Open Data — 311 Service Requests
- Open-Meteo — Historical Weather API

Hourly weather values are collected for representative points in the five NYC boroughs: Bronx, Brooklyn, Manhattan, Queens, and Staten Island. These values can later be compared with service requests by borough and local time.

The project follows the data lifecycle:

**INGEST → STORE → CLEAN → EXPLORE → MODEL → COMMUNICATE**

M1 established the standalone data-ingestion workflow and preserved raw source responses. M2 added a SQLite schema and transactional loader that builds the database from saved raw files. M3 introduced the cleaning workflow, and M4 added exploratory analysis. M5 introduced a daily operational pipeline for ingestion, database loading, cleaning, and validation. M6 extends the pipeline with a serving-layer build and serving-specific validation step. The current entry point is `scripts/run_scheduled_pipeline.sh`, which launches `src/run_pipeline.py`. The runner executes ingestion (unless `--skip-ingest` is used), loading, cleaning, serving build, serving validation, and final data-quality validation. The wrapper then runs monitoring, including after a pipeline-step failure.

## 2. Date Range and Variables

The requested date range is **2025-10-12 through 2026-10-11, inclusive**.

This is the historical M1–M4 analysis window, not a fixed M5 end date. M5 uses a rolling retrieval window anchored to the shared UTC run time.

For the historical M1–M4 snapshot, NYC 311 records were selected by `created_date` without a complaint-type filter. M5 uses `created_date >= START_DATE` and a rolling `:updated_at` watermark with a 24-hour overlap. Its checkpoint stores `:updated_at`, `unique_key`, and page offset.

Hourly weather data is requested for five representative borough coordinates. Variables include:


- Temperature at 2 metres
- Relative humidity
- Precipitation
- Weather code
- Wind speed and direction
- Cloud cover

For M5, weather ingestion includes a one-day leading buffer and retrieves data through the finalized New York local date six days before the shared run time. The loader trims the leading buffer before inserting analytical rows.

Weather timestamps are converted from Unix timestamps to the `America/New_York` timezone before local dates and daily summaries are derived.

The Open-Meteo historical archive is based on gridded model/reanalysis data, so the hourly values are modelled estimates for each coordinate point, not direct station measurements.

The five coordinates are representative points, not a dense network covering every neighbourhood. Citywide daily summaries are estimates derived from these points, not official citywide measurements.

## 3. Data Sources

### Source 1: NYC 311 Service Requests

- **Provider:** City of New York / NYC Open Data
- **Dataset:** [311 Service Requests from 2020 to Present](https://data.cityofnewyork.us/Social-Services/311-Service-Requests-from-2020-to-Present/erm2-nwe9)
- **JSON API:** https://data.cityofnewyork.us/resource/erm2-nwe9.json
- **Access:** Public Socrata JSON API
- **Historical M1–M4 snapshot interval:** 2025-10-12 through 2026-10-11, inclusive
- **Record identifier:** `unique_key`

At validation time, the local extraction contained 3,953,178 records. The source API count query returned the same total. The latest `created_date` returned by the source was `2026-10-10T03:03:53.000`. The requested end date is the same day the data was retrieved, so the most recent days of the snapshot are expected to be incomplete.

The dataset is publicly accessible, but a dataset-specific redistribution licence has not been confirmed for this project. Raw source files are kept out of Git because of their size and while the applicable terms remain under review.

### Source 2: Open-Meteo Historical Weather

- **Provider:** Open-Meteo
- **Documentation:** [Historical Weather API](https://open-meteo.com/en/docs/historical-weather-api)
- **API endpoint:** https://archive-api.open-meteo.com/v1/archive
- **Access:** Public HTTP GET API
- **Historical M1–M4 snapshot interval:** 2025-10-12 through 2026-10-11, inclusive
- **Locations:** Five representative borough coordinates
- **Licence:** Creative Commons Attribution 4.0 International (CC BY 4.0)

When publishing results based on Open-Meteo data, include appropriate attribution and a link to the licence. Suggested attribution: "Weather data by Open-Meteo.com."

See [`docs/sources.md`](docs/sources.md) for source metadata and retrieval notes.

## 4. Historical M1 Snapshot Status

The figures below describe the original M1 snapshot and were verified locally on 2026-10-11. They are historical results, not current M5 ingestion totals. Current operational evidence is documented in `docs/pipeline.md`.

### NYC 311

- **Total records:** 3,953,178
- **JSON files:** 263
- **Unique `unique_key` values:** 3,953,178
- **Duplicate keys:** 0
- **Records missing `unique_key`:** 0
- **Unreadable or invalid JSON files:** 0

The local record count matched the source API count query at the time of validation. The source may publish additional or revised records later.

### Weather Data

The raw weather response uses Unix timestamps and is stored locally under `data/raw/weather/`.

| File | Rows | Description |
|---|---:|---|
| `weather_hourly_by_borough.csv` | 43,800 | Hourly values for five borough points |
| `weather_daily_by_borough.csv` | 1,825 | Daily summaries for five boroughs over 365 dates |
| `weather_daily_citywide.csv` | 365 | Estimated daily summaries derived from the five points |

Each borough has 8,760 hourly values in the requested snapshot. All three CSV files passed the expected row-count checks and had no empty cells at the time of validation.

Daylight-saving-time checks also passed: 2025-11-02 has 25 local hourly values per borough, and 2026-03-08 has 23.

These checks establish structural consistency; they do not eliminate uncertainty in the underlying source data.

## 5. Repository Structure

```text
nyc-311-weather-analysis/
├── README.md
├── .env.example
├── .gitignore
├── requirements.txt
├── data/
│   ├── raw/
│   ├── processed/
│   ├── mappings/
│   └── nyc311_weather.db
├── docs/
│   ├── evidence/
│   │   ├── m6_pipeline_build.txt
│   │   ├── m6_serving_hash_before.txt
│   │   ├── m6_serving_rebuild.txt
│   │   ├── m6_serving_hash_after.txt
│   │   ├── m6_serving_hash_final.txt
│   │   ├── m6_final_pipeline_run.txt
│   │   ├── m6_serving_reproducibility.txt
│   │   ├── m6_measurements.txt
│   │   ├── m6_index_scale_experiment.txt
│   │   ├── m6_borough_history_detail.py
│   │   ├── m6_failure_drills.txt
│   │   ├── m6_final_validation.txt
│   │   ├── m6_final_monitor.txt
│   │   ├── m6_interrupted_run_8133474a.txt
│   │   ├── m6_raw_borough_history_audit.txt
│   │   ├── m6_raw_borough_history_detail.txt
│   │   ├── m6_dst_behavior_audit.txt
│   │   ├── hash_serving_tables.py
│   │   └── README.md
│   ├── sources.md
│   ├── pipeline.md
│   ├── M1-Report.md
│   ├── M2-Report.md
│   ├── M3-Report.md
│   ├── cleaning_report.md
│   ├── eda_report.md
│   └── design.md
├── figures/
├── notebooks/
│   ├── m3_profile.ipynb
│   └── m4_eda.ipynb
├── ops/
│   └── task_scheduler.xml
├── scripts/
│   ├── run_scheduled_pipeline.sh
│   ├── verify_real_db_idempotence.py
│   └── m6_scale_index_experiment.py
├── sql/
│   ├── schema.sql
│   ├── clean_schema.sql
│   └── queries/
│       └── hourly_complaints_vs_weather.sql
└── src/
    ├── ingest.py
    ├── ingest_nyc311.py
    ├── ingest_weather.py
    ├── process_weather.py
    ├── db.py
    ├── load.py
    ├── checks.py
    ├── clean.py
    ├── clean_config.py
    ├── validate.py
    ├── test_validate_failures.py
    ├── monitor.py
    ├── run_pipeline.py
    ├── test_m5_monitor.py
    ├── test_m5_process_group_interrupt.py
    ├── test_m5_process_group_timeout.py
    ├── build_serving.py
    ├── validate_serving.py
    ├── measure.py
    ├── test_serving_failure_drills.py
    └── m3_integrity.py
```

The tree shows the logical project layout. Raw files, generated CSVs, and the analytical database are local data products excluded from Git. The historical M2 loader reads preserved raw files without downloading missing source data. In M5, the runner invokes `src/load.py` as the LOAD step; use the wrapper or the Section 15 offline-rebuild command rather than running the load step directly. Submit the generated database separately when required.

## 6. Requirements

- Python 3.10 or later.
- SQLite 3.37 or later (required for `STRICT` tables). Check the SQLite library used by the active Python interpreter with:

  ```bash
  python3 -c "import sqlite3; print(sqlite3.sqlite_version)"
  ```

- `pip` and the dependencies listed in `requirements.txt`.
- Bash-compatible Linux environment (the operational setup uses WSL Ubuntu). Windows Task Scheduler invokes the WSL wrapper for scheduled runs.
- Internet access is required for live M5 ingestion from NYC Open Data and Open-Meteo. An offline rebuild with `src/run_pipeline.py --skip-ingest` does not call the source APIs, but requires the retained raw files under `data/raw/`.

## 7. Setup and Execution

Run these commands from the repository root in a Linux/WSL terminal:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Review `.env` and verify the requested date range and NYC 311 settings before starting an extraction. Do not commit `.env`, API credentials, or other secrets.

### Configuration

Settings are read from environment variables (see `.env.example`):

| Variable | Used by | Purpose |
|---|---|---|
| `START_DATE` | NYC 311 and weather ingestion | Inclusive project start date (`2025-10-12`) |
| `REQUEST_TIMEOUT_SECONDS` | Ingestion clients | HTTP request timeout; default 120 seconds |
| `NYC311_PAGE_SIZE` | NYC 311 ingestion | Records per page; default 20,000, maximum 50,000 |
| `NYC311_OVERLAP_HOURS` | NYC 311 ingestion | Re-fetch window before the last successful watermark; default 24 hours |
| `NYC311_MAX_CATCHUP_RECORDS` | NYC 311 ingestion | Per-invocation catch-up limit; default 1,500,000 |
| `NYC311_INITIAL_WATERMARK` | NYC 311 ingestion | Initial watermark used before a successful run is recorded |
| `NYC311_COMPLAINT_TYPES` | NYC 311 ingestion | Optional comma-separated filter; empty means all types |
| `WEATHER_FINALIZATION_LAG_DAYS` | Open-Meteo ingestion | New York local-date finalization lag; default 6 days |
| `NYC311_BASE_URL`, `WEATHER_BASE_URL` | Ingestion clients | Optional source endpoint overrides |

`START_DATE` is read by `src/ingest_nyc311.py` as the NYC 311
creation-date lower bound and by `src/ingest_weather.py` as the weather
request start date. The loader (`src/load.py`) does not read this
environment variable for weather coverage; it uses a separate hardcoded
`2025-10-12` value. These settings have not yet been unified into one
code-level source of truth.

### M5 NYC 311 ingestion module (pipeline-managed)



The runner invokes `src/ingest.py` as the INGEST step. This orchestration
module calls `src/ingest_weather.py` for the Open-Meteo refresh and
`src/ingest_nyc311.py` for incremental NYC 311 retrieval. For routine
operation, use the pipeline wrapper rather than invoking these modules
individually.

### Historical M1/M2 weather workflow (legacy)

The original standalone M1/M2 command sequence is retained as historical context but is not reproduced as an executable instruction. The current ingestion CLI requires an explicit `--run-time`; routine M5 ingestion is launched by the runner. `src/process_weather.py` is a legacy post-processing utility and is not part of M5. It was tested in isolation against the 2026-12-10 weather snapshot and exited with code 1 on the expected Bronx date-coverage mismatch: the utility retains the fixed M1 date range and does not support the extended M5 snapshot.



The weather ingestion script saves the raw API response using Unix timestamps. The processing script reads the `*_weather_unix.json` file with the latest UTC timestamp embedded in its filename, matching the M2 loader's selection rule, converts timestamps to New York local time, and generates hourly, borough-level daily, and estimated citywide daily CSV files under `data/processed/`. These derived files are ignored by Git and can be regenerated from the raw weather response. Note: this utility expects the fixed M1 date range (`END_DATE`, 2026-10-11) and is expected to exit with a date-coverage error on the extended M5 weather snapshot, so it is not usable for current data.

### Current M5/M6 Pipeline

For a manual end-to-end run, use the wrapper from the repository root:

```bash
scripts/run_scheduled_pipeline.sh manual
```

The runner executes ingestion, loading, cleaning, serving build, serving validation, and final data-quality validation. The wrapper then runs monitoring even if a pipeline step fails. Windows Task Scheduler uses the same wrapper for the daily scheduled run.

## 8. Historical Validation and Join Strategy (M1–M4)

NYC 311 validation checks include:

- JSON readability
- Total record count
- Presence and uniqueness of `unique_key`
- Comparison of the local count with a source API count query

Weather validation checks include:

- Expected hourly array lengths
- Requested local-date coverage
- Unique and consecutive UTC timestamps
- Expected row counts in derived CSV files
- Correct handling of daylight-saving-time transitions

For later analysis, service requests can be associated with weather using borough and local hour. NYC 311 `created_date` values are published without a timezone offset and are treated as New York local time. Localize them to `America/New_York` (do not convert them from UTC) before joining with weather timestamps. Two daylight-saving-time edge cases need explicit handling: 2025-11-02 01:00–01:59 occurs twice (ambiguous local times), and 2026-03-08 02:00–02:59 does not exist (nonexistent local times). Records with a missing borough or the `UNSPECIFIED` borough value cannot be matched to one of the five representative borough weather points.

Daily files can support comparisons of complaint volume with daily weather summaries. Such relationships are observational and do not, by themselves, prove that weather caused changes in complaints.

## 9. Historical M1 Snapshot Limitations

The figures below describe the original M1 data snapshot retrieved in October 2026. They are historical evidence, not a description of current M5 pipeline coverage. Current operational limitations are documented in `docs/pipeline.md`.

- **Recent NYC 311 coverage:** The requested range ends on 11 October 2026, but the latest `created_date` in the saved NYC 311 snapshot is `2026-10-10T03:03:53.000`. The snapshot contains no requests dated 11 October 2026 and only partial coverage for 10 October. Treat the most recent days as incomplete in later analysis.
- **Weather snapshot timing:** The weather snapshot was retrieved at `2026-10-11T18:38:14Z`, but includes observations through `2026-10-12T03:00:00Z` (23:00 local time on 11 October). The latest hourly values were therefore beyond the retrieval time and should be treated as preliminary/modelled values, not settled historical observations.
- **Weather-grid similarity:** All five borough series have 8,760 aligned hourly timestamps. Across the ten borough pairs, Pearson temperature correlations range from `0.995132` to `0.998818`; precipitation correlations range from `0.606599` to `0.828007`. No pair has an exactly identical temperature series or precipitation series. Temperature patterns are highly similar, so borough-specific weather effects should be interpreted cautiously; precipitation varies more across the selected grid points.
- **Modelled weather values:** Open-Meteo provides gridded model/reanalysis estimates for five representative coordinates, not direct station measurements or a dense neighbourhood-level weather network.
- **Timestamp edge cases:** NYC 311 `created_date` values have no timezone offset and must be localized to `America/New_York`. In the saved snapshot, 796 creation timestamps fall in the repeated DST hour on 2 November 2025 and one falls in the nonexistent local hour on 8 March 2026. Those records are retained without invented UTC instants and are excluded from the UTC-hour weather join.
- **Unspecified borough:** 3,958 of 3,953,178 requests (`0.1001%`) have borough `UNSPECIFIED`; they remain in the database but cannot be joined to one of the five borough weather locations.
- **Live source changes:** NYC 311 may publish additional or revised records after retrieval, so later source queries may return different counts. See [`docs/M1-Report.md`](docs/M1-Report.md) for the wider ingestion limitations.

## 10. M2 — Schema Design and Database Load

### 10.1 Database implementation

M2 adds a local SQLite database built from preserved raw JSON files.
The loader reads `data/raw/` and does not call either source API.
The database is stored at `data/nyc311_weather.db`, which is excluded
from Git and must be submitted separately where required.

All nine tables use SQLite `STRICT` typing. Each table has a
`retrieved_at` value recording the relevant source snapshot time.
Foreign-key enforcement is enabled immediately when the database
connection opens. Data loading uses a transaction so that a fatal
loading error rolls back the data changes.

The schema is defined in `sql/schema.sql`. Database connection management is implemented in `src/db.py`, the loader in `src/load.py`, and automated tests in `src/checks.py`. The more detailed source audit, design rationale, and milestone checklist are in [`docs/M2-Report.md`](docs/M2-Report.md).

All SQL values in the project's Python code and notebooks are bound as parameters (`?` or named). The only text interpolated into SQL is fixed table and column identifiers (quoted with `quote_identifier` or taken from constant lists), which cannot be bound as parameters.

### 10.2 Entity relationship diagram

```mermaid
erDiagram
    AGENCIES ||--o{ SERVICE_REQUESTS : handles
    BOROUGHS ||--o{ SERVICE_REQUESTS : contains
    COMPLAINT_TYPES ||--o{ SERVICE_REQUESTS : classifies
    REQUEST_STATUSES ||--o{ SERVICE_REQUESTS : status
    SUBMISSION_CHANNELS ||--o{ SERVICE_REQUESTS : submitted_via
    BOROUGHS ||--o| WEATHER_LOCATIONS : represented_by
    WEATHER_LOCATIONS ||--o{ WEATHER_OBSERVATIONS : records
```

`QUARANTINE_RECORDS` is independent of the entity tables because a
rejected record may not have trustworthy foreign-key values. It stores
the source file, source row number, reason, original JSON, and retrieval
timestamp.

### 10.3 Table grain and key decisions

| Table | Grain and key |
|---|---|
| `agencies` | One row per source agency code. `agency_id` is the surrogate primary key; `agency_code` is unique. |
| `boroughs` | One row per borough value. `borough_id` is the surrogate primary key; `borough_name` is unique. `UNSPECIFIED` is retained. |
| `complaint_types` | One row per observed complaint type. The type name is unique. The design does not limit the number of types. |
| `request_statuses` | One row per observed request status, identified by a surrogate key and unique status name. |
| `submission_channels` | One row per observed submission channel, identified by a surrogate key and unique channel name. |
| `weather_locations` | One row per representative weather point. Each row references one borough. Requested coordinates and returned model-grid coordinates are stored separately. |
| `service_requests` | One row per NYC 311 request. `unique_key` is the natural primary key. Foreign keys reference agency, borough, complaint type, status, and submission channel. |
| `weather_observations` | One row per weather location and UTC hour. The composite primary key is `(weather_location_id, observed_at_utc)`. |
| `quarantine_records` | One row per source file, source row number, and quarantine reason. The original JSON is retained. |

All 44 inspected NYC 311 source fields have destinations in the database.
Some are stored directly in `service_requests`, some are represented by
foreign keys, and the GeoJSON `location` value is preserved as JSON text.
Source timestamp strings are stored separately from normalized UTC values.

### 10.4 Source audit findings

The raw-snapshot totals and ingestion validation are summarized in Section 4 and [`docs/M1-Report.md`](docs/M1-Report.md). Before choosing the database keys, the source audit confirmed that every observed `unique_key` is non-null and distinct, with no duplicate keys or conflicts in the tested `created_date`, `complaint_type`, or `borough` attributes.

The categorical values observed were 194 complaint types, 16 agency codes, 7 statuses, 5 submission channels, and 6 borough values, including `UNSPECIFIED`. A total of 3,958 requests (`0.1001%`) have borough `UNSPECIFIED`; those records remain in `service_requests`, but there is no corresponding weather location for that borough value. Another 82,051 requests lack latitude and longitude; missing coordinates are stored as `NULL`, not used to discard the requests.

The weather snapshot has five locations and 43,800 hourly observations, with 8,760 aligned timestamps per location and no duplicate timestamps, hourly gaps, missing hourly variables, or invalid numeric types in the seven requested variables. Returned weather-grid coordinates are stored separately from requested coordinates.

The database contains these row counts after loading:

| Table | Loaded rows |
|---|---:|
| `agencies` | 16 |
| `boroughs` | 6 |
| `complaint_types` | 194 |
| `request_statuses` | 7 |
| `submission_channels` | 5 |
| `weather_locations` | 5 |
| `service_requests` | 3,953,178 |
| `weather_observations` | 43,800 |
| `quarantine_records` | 0 |

### 10.5 Timestamp normalization and limitations

The NYC 311 source timestamps do not provide explicit timezone offsets.
Naive source timestamps are interpreted as `America/New_York` local time.
Unambiguous timestamps are converted to UTC, and the original source
string is retained.

Daylight-saving-time edge cases are not assigned invented UTC values.
Ambiguous and nonexistent local timestamps retain their source strings
and receive a timestamp-quality status. For `created_date`, the loaded
table contains 3,952,381 normalized timestamps, 796 ambiguous local
timestamps, and 1 nonexistent local timestamp. The request records
themselves remain in `service_requests`.

Missing optional dates remain `NULL`. In particular, 3,938,171 records
have no `due_date` value. Missing coordinates are also represented as
`NULL` rather than causing an otherwise valid request to be discarded.

Requests with `UNSPECIFIED` borough values cannot be directly matched
to one of the five weather points. Weather observations are modelled
estimates for representative points, not measurements for every
neighbourhood. Any relationship between weather and request volume is
observational and does not establish causation.

### 10.6 Missing values, unknown references, and changes over time

**Key validation.** The raw audit found 3,953,178 non-null, distinct `unique_key` values across the 3,953,178 NYC 311 records. No duplicate or missing request keys were found in this snapshot. The entity dimensions use stable natural values such as `agency_code`, `borough_name`, `complaint_type`, `status_name`, and `channel_name`; their rows receive surrogate integer primary keys. A weather event is identified by `(weather_location_id, observed_at_utc)`.

**Missing and non-numeric values.** Missing optional dates and unavailable coordinates are stored as `NULL`, not as zero. The audited snapshot contains 82,051 requests without latitude/longitude, and those requests remain in `service_requests`. The loader converted 15,484,998 numeric source strings into typed numeric values; the run summary reported zero empty-string-to-NULL conversions. Required request values that are missing or cannot be normalized are recorded in `quarantine_records` with the source location, reason, and original JSON. No request records were quarantined in the verified load. Invalid or out-of-range weather values raise a load error and roll back the transaction rather than being silently accepted.

**Unknown references.** The loader creates or updates dimension rows from the source's agency, borough, complaint-type, status, and channel values before inserting the corresponding service request. A new source value therefore becomes a new dimension member instead of leaving an orphaned foreign key. Records with unusable required fields are quarantined. The loader runs `PRAGMA foreign_key_check` before committing; a referential-integrity failure aborts and rolls back the load.

**Changes over time.** For a known natural key, a newer `retrieved_at` snapshot wins and updates the current dimension attributes. This is a current-state/Type 1 approach; the schema does not preserve a full history of dimension versions. Where the label itself is the natural key (for example, a complaint-type name), a changed label is represented as a separate dimension value rather than being linked automatically to the old label. The raw source strings and `retrieved_at` provenance are retained to support traceability.

### 10.7 Analytical query and example result

The query in `sql/queries/hourly_complaints_vs_weather.sql` counts requests by borough, local date, local hour, and complaint type, and attaches weather for the corresponding UTC hour. Its result grain is one row per borough, local date, local hour, and complaint type. Requests with ambiguous or nonexistent creation timestamps have no normalized UTC instant and are excluded from this UTC-hour join. The inner join to `weather_locations` also excludes `UNSPECIFIED`, which has no representative weather location. A `LEFT JOIN` preserves aggregated request groups if an expected weather observation is missing.

To execute the query using Python's built-in SQLite library, run this from the repository root. Change the bound dates as needed; `start_date` is inclusive and `end_date` is exclusive.

```bash
python3 - <<'PY'
from pathlib import Path
import sqlite3

query = Path("sql/queries/hourly_complaints_vs_weather.sql").read_text(encoding="utf-8")
with sqlite3.connect("data/nyc311_weather.db") as connection:
    rows = connection.execute(
        query,
        {"start_date": "2025-10-12", "end_date": "2025-10-13"},
    ).fetchmany(5)
for row in rows:
    print(row)
PY
```

For the local date 2025-10-12 (`start_date = 2025-10-12`, `end_date = 2025-10-13`), the query returned:

| Metric | Result |
|---|---:|
| Result rows (aggregated groups) | 2,448 |
| Distinct complaint types represented | 118 |
| Joined requests represented | 9,990 |
| Groups without a matching weather observation | 0 |

Examples from the highest-count result rows:

| Borough | Local hour | Complaint type | Requests | Temperature (°C) | Precipitation (mm) |
|---|---:|---|---:|---:|---:|
| BRONX | 00:00 | NOISE - RESIDENTIAL | 133 | 16.9 | 0.0 |
| BRONX | 22:00 | NOISE - RESIDENTIAL | 110 | 13.5 | 1.5 |
| BRONX | 23:00 | NOISE - RESIDENTIAL | 108 | 13.6 | 1.2 |
| BRONX | 20:00 | NOISE - RESIDENTIAL | 107 | 13.1 | 0.7 |
| BRONX | 01:00 | NOISE - RESIDENTIAL | 105 | 16.7 | 0.0 |

These results demonstrate that the query executes and associates request counts with hourly weather; they do not establish that weather caused the complaint patterns. The query plan confirmed use of `idx_requests_local_date` for the date-range filter.

### 10.8 Historical M2 build and validation evidence (legacy)

The commands and results in this section document the original M2 workflow. They are retained as historical evidence and are not the current M5 operating procedure. For current pipeline execution and offline rebuild instructions, see Section 15.

Run commands from the repository root with the project's virtual environment activated.

**Important for a fresh clone:** `data/raw/` is excluded from Git. Restore the complete verified M1 raw snapshot locally before running the loader: the 263 NYC 311 JSON pages under `data/raw/nyc311/` and the verified `*_weather_unix.json` file under `data/raw/weather/`. The M2 loader makes no API calls and cannot recreate missing raw inputs. A subset is sufficient for a small development test but will not reproduce the recorded full database row counts.

Build or update the database:

```bash
python -u src/load.py
```

Compile the M2 scripts and run the schema, loader-level DST, quarantine, new-dimension, content-based idempotence, and rollback checks:

```bash
python -m py_compile src/db.py src/load.py src/checks.py
python -u src/checks.py
```

To regenerate the two loader summaries and the normal test output in the repository's evidence folder (requires the complete raw snapshot):

```bash
mkdir -p docs/evidence
set -o pipefail
python -u src/load.py 2>&1 | tee docs/evidence/load-run-1.txt
python -u src/load.py 2>&1 | tee docs/evidence/load-run-2.txt
python -u src/checks.py 2>&1 | tee docs/evidence/checks.txt
```

The commands above save run logs in `docs/evidence/`, where the committed copies are kept.

The original M2 idempotence comparison is preserved in `docs/evidence/load-run-real-idempotence.txt`. The script's saved hashes predate M5 ingestion and are not a valid acceptance test for the current database.

Different source snapshots or retrieval metadata can legitimately change hashes.

The full load reads local source files only. On the recorded snapshot, each full run processed 3,953,178 NYC 311 requests and 43,800 weather observations; the additional full reload reported 3,953,178 valid request UPSERT attempts and zero quarantine candidates. The subsequent full reload left row counts and SHA-256 row-content hashes unchanged in all nine tables. The hashes include `retrieved_at` and are computed in deterministic `rowid` order. The synthetic idempotence check uses the same content-hash method on its fixture database; the atomicity check compares table state before and after an injected load failure.

The validation files committed under `docs/evidence/` are `load-run-1.txt`, `load-run-2.txt`, `load-run-real-idempotence.txt`, `real-db-state-before.json`, `real-db-state-after.json`, `checks.txt`, `cold-rebuild.txt`, and `atomicity-mutation-test.txt`. The baseline JSON was recorded before the additional reload and the after-state JSON after it. The mutation log records the expected atomicity assertion failure when `rollback()` was deliberately replaced with `commit()`; the separate `checks.txt` file records the normal passing run.

The generated `data/nyc311_weather.db` file is excluded from Git and should be delivered separately in a format accepted by the course submission system. Raw source files also remain excluded from Git. Open-Meteo-derived outputs should include the attribution “Weather data by Open-Meteo.com” and a link to the provider and applicable licence.

For more detailed milestone evidence and design rationale, see [`docs/M2-Report.md`](docs/M2-Report.md).

The cold-rebuild log records a full load into a newly created temporary SQLite database: all 3,953,178 service requests and 43,800 weather observations were inserted, the quarantine count was zero, and the foreign-key check passed. The subsequent nine-table SHA-256 comparison matched the saved full-database after-state; both command outputs are recorded in `docs/evidence/cold-rebuild.txt`. The temporary database was removed after verification and is not committed.

## 11. Current Status

**M1 — INGEST:** The saved NYC 311 and Open-Meteo snapshots and their recorded structural checks are documented in [`docs/M1-Report.md`](docs/M1-Report.md). Live source datasets may change after retrieval.

The following M2 counts and hash comparisons describe the historical M2 baseline, not current M5 database totals.

**M2 — STORE:** The relational schema, transactional loader, source-to-database transformations, content-based synthetic idempotence check, rollback check, and hourly complaint/weather query are implemented. The full local database contains 3,953,178 service requests and 43,800 weather observations, with zero quarantined records and a passing foreign-key check. The synthetic test script reports `ALL CHECKS PASSED`. A subsequent full reload left row counts and SHA-256 content hashes unchanged in all nine tables; the baseline, after-state, and reload log are retained in `docs/evidence/`. A cold rebuild from an empty temporary database also matched the saved after-state hashes for all nine tables; the load and comparison outputs are recorded in `docs/evidence/cold-rebuild.txt`.

The database is a local, reproducible product built from the landed raw files and is intentionally excluded from Git. See [`docs/M2-Report.md`](docs/M2-Report.md) for the milestone design decisions and validation details.

**M3 — CLEAN:** The cleaned layer preserves raw values, adds explicit quality flags, and keeps the same row counts as M2. At M3 milestone validation, five STOP checks passed and three WARN checks documented source coverage and analytical limitations. These are historical M3 results, not current M5 validation counts. See Section 13 and [`docs/M3-Report.md`](docs/M3-Report.md).

**M4 — EXPLORE:** The executed notebook, eight figures and the exploratory report are complete; findings are labelled exploratory. See Section 14 and [`docs/eda_report.md`](docs/eda_report.md).

**Status: M5 — Complete. Daily pipeline operational since 2026-11-22; reproducibility, cold rebuild, missed-run recovery, failure drills, and tag-day monitor evidence are documented.**

**Status: M6 — serving layer built by the pipeline since 2026-12-12; design justified in [`docs/design.md`](docs/design.md).**

**M5 — OPERATE:** As of the 2026-12-10 scheduled run, the pipeline log contained 23 run IDs across 17 UTC calendar days (2026-11-22 through 2026-12-10): 15 successful scheduled runs, six successful manual runs, and two failed runs. The failures were a manual ingestion failure (exit 1) and the 2026-11-28 scheduled ingestion interruption by SIGHUP (exit 129). The 2026-11-23 scheduled lock-conflict attempt (exit 75) is recorded in the wrapper log only. Seven consecutive successful scheduled pipeline runs were recorded from 2026-11-29 through 2026-12-05. The deliberate 2026-12-07 and 2026-12-08 missed-schedule drill was followed by successful recovery on 2026-12-09 (`d509bd12`). The 2026-12-10 scheduled run (`7fca3516`) also succeeded with exit code 0, adding 12,040 service requests and 120 weather observations with zero quarantined records; all validation STOP checks passed and WARN checks were zero. The tag-day monitor passed last-success, weather-completeness, and freshness checks, and raised only the documented 72-hour scheduled-gap ALARM from the deliberate missed-run drill. See Section 15, `docs/pipeline.md`, and the M5 evidence files.

## 12. Team

- Şeyma Nur Demirkoparan — GitHub: `@seng-210717026`
- Melike Aldemir — GitHub: `@se-210717019`

## 13. Data Quality — M3

Profiling identified 82,051 requests with both coordinates missing. Of these, 3,684 (about 4.5%) are in the UNSPECIFIED group; the remaining 78,367 belong to the five named boroughs. The investigation also found 797 creation timestamps without a unique UTC instant and chronological inconsistencies in closed and resolution-update timestamps.
Borough-specific IQR fences flagged 518 high-precipitation and 784 high-wind observations; these unusual but plausible values were retained.
The cleaned layer preserves raw values, records cleaned values and explicit flags, and maintains the same 3,953,178 request rows and 43,800 weather rows as M2.
At M3 milestone validation, five STOP checks passed and three WARN checks documented source coverage and analytical limitations. These are historical M3 results, not current M5 validation counts. On 8 November 2026, the latest request dates were 29 days old for the five named boroughs and 30 days old for UNSPECIFIED. The latest request timestamp (2026-10-10 03:03:53 America/New_York; 2026-10-10T07:03:53Z) precedes the latest service-request file retrieval timestamp (2026-10-11T16:13:02.789888Z) by approximately 33 hours and 9 minutes. This compares the latest source-event timestamp with the final file retrieval in the snapshot; it is not the elapsed time from the first page download or an individual-record latency. The stored snapshot was approximately 28 days old. These are distinct freshness measurements.

Read the [M3 Milestone Report](docs/M3-Report.md) for the implementation and test summary, and the [detailed Cleaning Report](docs/cleaning_report.md) for the data-quality investigation.

### Historical M3 validation workflow (legacy)

The direct `src/load.py`, `src/clean.py`, and `src/validate.py` commands document the original M3 workflow. They are not current M5 operating instructions. Current validation runs through the M5 runner with its shared run time and run ID; see Section 15. The recorded M3 test outputs remain available below.

### M3 evidence

- `docs/evidence/m3_clean_run_1.txt`
- `docs/evidence/m3_clean_run_2.txt`
- `docs/evidence/m3_validate_output.txt`
- `docs/evidence/m3_self_test.txt`
- `docs/evidence/m3_stop_failure_tests.txt`
- `docs/evidence/m3_integrity_compare.txt`
- `docs/evidence/m3_atomicity_test.txt`

**Status: M3 — cleaned layer and quality report complete.**

## 14. Exploration (M4)

The M4 analysis uses 363 complete local dates (12 October 2025–9 October 2026) and the five named boroughs. Daily 311 volume is right-skewed, the local request profile peaks at 10:00, and weekday volume is higher than weekend volume (exploratory, post-hoc comparison; week-block bootstrap difference: 1,308 requests/day; 95% CI: 966–1,658). Snow-coded weather-hour share is positively associated with the `SNOW OR ICE` request share, but the result is exploratory and not causal. The full methods, limitations, findings register, and figures are in [`docs/eda_report.md`](docs/eda_report.md); the reproducible notebook is [`notebooks/m4_eda.ipynb`](notebooks/m4_eda.ipynb).

![Snow/ice request share rises with the share of snow-coded weather hours (exploratory)](figures/snow_ice_share_vs_snow_hours.png)

### Re-run the M4 notebook

The notebook was executed successfully against an isolated copy of the M5 cold-rebuild database. All 15 code cells completed with zero errors, the database was opened read-only, and all eight figures were generated. The test output is retained in `docs/evidence/m5_m4_fresh_build.txt`. This verifies notebook compatibility with the rebuilt M5 database without modifying the production database.

Run from the repository root: `jupyter nbconvert --to notebook --execute --inplace notebooks/m4_eda.ipynb`.
The notebook opens `data/nyc311_weather.db` in read-only mode and writes figures to `figures/`.

**Status:** M4 — exploratory analysis complete.


## 15. Daily Pipeline — M5

**Status: M5 — Complete. The latest verified scheduled run was 2026-12-10 (`7fca3516`), with all four pipeline steps successful. The seven-day scheduled-run requirement, missed-run recovery drill, reproducibility tests, failure drills, and tag-day monitor evidence are complete and documented.**

M5 adds a daily fail-fast pipeline:

`INGEST → LOAD → CLEAN → VALIDATE; wrapper then runs MONITOR`

The Windows Task Scheduler task `NYC311-M5-Daily` launches the WSL wrapper daily at 22:30 Europe/Istanbul. The runner uses one UTC run clock, a unique run ID, an exclusive lock, per-step timeouts, and a separate SQLite `pipeline_run` log. The wrapper runs the monitor even when a pipeline step fails.

### Run and monitor

The scheduled wrapper is `scripts/run_scheduled_pipeline.sh`.

For a deliberate manual invocation, run:

    scripts/run_scheduled_pipeline.sh manual

For an offline rebuild using already landed raw files, run:

    set -a
    source .env
    set +a

    .venv/bin/python src/run_pipeline.py --skip-ingest

The wrapper normally runs the monitor after the pipeline. For a standalone diagnostic run, avoid concurrent load or clean writes and run:

    .venv/bin/python src/monitor.py

The monitor checks the last successful scheduled run, gaps between scheduled attempts, seven finalized New York local dates of borough-hour weather completeness, and latest weather observation freshness. It exits with code `1` if any check is in `ALARM`.

### When it fails

The runner is fail-fast: if a step returns a nonzero exit code (or times out with code 124), it records that step in `data/pipeline_log.db`, runs no later step, and exits with the step's code. A second invocation while one is running exits with code 75 without running a step.

The wrapper runs the monitor after each invocation, including failed pipeline invocations. The monitor evaluates its configured health checks, including the age of the last successful scheduled run and weather-data completeness. Because it is launched by the wrapper rather than an independent scheduled service, a missed run is detected only when a later wrapper invocation runs the monitor. Alerts are written to the wrapper logs under `logs/`; no notification is sent. Exit codes and recovery steps are in [`docs/pipeline.md`](docs/pipeline.md).

To run the runner directly, without the wrapper:

    set -a
    source .env
    set +a

    .venv/bin/python src/run_pipeline.py                 # M5 shorthand; see §16.3 for the current M6 order
    .venv/bin/python src/run_pipeline.py --skip-ingest   # rebuild from landed raw data
    .venv/bin/python src/monitor.py                      # is it healthy?

### Scheduling and evidence

The exported Windows task definition is [`ops/task_scheduler.xml`](ops/task_scheduler.xml).

The daily operational design, overlap analysis, source limits, measured run times, monitoring thresholds, operations guide, failure drills, and recovery evidence are documented in [`docs/pipeline.md`](docs/pipeline.md). Source retry and catch-up rules are documented in [`docs/sources.md`](docs/sources.md).

M5 evidence files currently retained:

- `docs/evidence/m5_credential_failure_drill.txt`
- `docs/evidence/m5_step_failure_rollback_drill.txt`
- `docs/evidence/m5_step_timeout_drill.txt`
- `docs/evidence/m5_process_group_timeout_drill.txt`
- `docs/evidence/m5_process_group_interrupt_drill.txt`
- `docs/evidence/m5_concurrent_run_lock_drill.txt`
- `docs/evidence/m5_old_raw_reload_protection_drill.txt`
- `docs/evidence/m5_monitor_tests.txt`
- `docs/evidence/m5_monitor_pre_schedule_20261210.txt` (pre-schedule monitor snapshot; not tag-day evidence)
- `docs/evidence/m5_monitor_tag_day.txt`
- `docs/evidence/m5_reproducibility.txt`
- `docs/evidence/m5_cold_rebuild.txt`
- `docs/evidence/m5_m4_fresh_build.txt`
- `docs/evidence/m5_missed_run_recovery.txt`

The seven-day consecutive scheduled pipeline-step success streak is complete: all four steps succeeded on each day from 2026-11-29 through 2026-12-05. The two-consecutive-day missed-schedule/recovery drill is documented in `docs/evidence/m5_missed_run_recovery.txt`. The tag-day monitor output was captured on 2026-12-11 Europe/Istanbul and is retained in `docs/evidence/m5_monitor_tag_day.txt`. It reported one ALARM for the historical 72-hour scheduled gap; the other three checks passed. M5 acceptance evidence is complete. The `m5` release tag and course submission are the final handoff steps.

## 16. M6 Serving Layer

M6 adds an analytical serving layer built from the cleaned core tables. The serving model uses a small star schema with shared date and borough dimensions and two fact tables at different levels of detail.

**Dimensional-model diagram and rationale:** [docs/design.md §3](docs/design.md#3-dimensional-model-and-grain).

### 16.1 Serving Model and Grain

The serving schema contains four tables:

| Table | Grain |
|---|---|
| `dim_date` | One row per New York local calendar date. |
| `dim_borough` | One row per borough member, including `UNSPECIFIED`. |
| `fact_borough_day` | One row per borough and New York local calendar date. |
| `fact_borough_hour` | One row per borough, local date, and local clock hour (0-23). |

Both fact tables reference the conformed date and borough dimensions.

The daily fact supports borough-level daily and monthly summaries, weekday and holiday comparisons, and weather-related analysis. The hourly fact supports local-hour demand profiles and comparisons between requests and hourly weather conditions.

### 16.2 Aggregation and Coverage Rules

The fact tables preserve additive components instead of storing only pre-calculated averages or rates.

- Temperature, humidity, precipitation, wind speed, and cloud-cover statistics retain their relevant sum/count components.
- Wind direction is represented by `wind_direction_sin_sum`, `wind_direction_cos_sum`, and `wind_direction_count`. Its circular mean is calculated with `atan2`, rather than an arithmetic mean of degrees.
- Request and snow/ice request shares retain their numerator and denominator.
- Weather coverage is represented through expected and observed observation counts.
- Daily weather-validity flags are retained as explicit measures.
- Incomplete borough-day periods are not silently removed from the serving tables.

This design allows analyses to be recalculated correctly across different boroughs, dates, and periods without averaging already-aggregated averages. Circular direction components also handle wrap-around correctly: 359 and 1 degrees average to approximately 0 degrees.

All request records, including requests assigned to `UNSPECIFIED`, are retained in request counts. Weather measures are available only for the five boroughs with representative weather locations.

Daylight-saving-time transitions are handled using New York local dates and hours. The repeated fall-back hour is aggregated into the corresponding local-hour bucket, while a nonexistent spring-forward hour remains represented with zero observed weather observations.

### 16.3 Build and Validation

The M6 serving layer is integrated into the pipeline after cleaning:

`LOAD -> CLEAN -> BUILD_SERVING -> VALIDATE_SERVING -> VALIDATE`

Run a full offline rebuild from the retained raw snapshots with:

```bash
set -a
source .env
set +a

.venv/bin/python src/run_pipeline.py --skip-ingest
```

The offline rebuild reads existing raw files and does not call the source APIs.

The serving build is implemented in `src/build_serving.py`. Its table rebuild is transactional: the existing serving tables are replaced within a transaction, and a failed build does not leave a partially rebuilt serving layer.

Eight serving-specific STOP checks are implemented in `src/validate_serving.py`. They cover request and weather reconciliation, exactly-once contribution at both fact grains, dimension-key coverage, date continuity, additive temperature reconciliation, circular wind-direction reconciliation, and foreign-key integrity.

Coverage checks are reported as WARN conditions rather than automatically stopping the pipeline. This preserves incomplete periods for transparent downstream analysis.

### 16.4 Reproducibility and Failure Testing

The serving tables were rebuilt twice from the same cleaned source data in the pre-scheduled reproducibility check. SHA-256 comparisons produced identical results for all four tables:

- `dim_date`: 425 rows
- `dim_borough`: 6 rows
- `fact_borough_day`: 2,550 rows
- `fact_borough_hour`: 61,200 rows

The pre-scheduled reproducibility evidence is stored in `docs/evidence/m6_serving_reproducibility.txt`, with matching before/after hashes in `m6_serving_hash_before.txt` and `m6_serving_hash_after.txt`. The final scheduled snapshot hashes are stored separately in `m6_serving_hash_final.txt`.

Nine corruption scenarios were detected by the real validator running as a subprocess. A duplicate hourly primary-key insertion was separately rejected by SQLite. The tests restored every mutation and confirmed that the final baseline validation passed. A build-failure drill also verified that all four serving tables retained identical hashes after transaction rollback.

Run the failure drills only when the pipeline is idle:

```bash
.venv/bin/python src/test_serving_failure_drills.py
```

The complete output is retained in `docs/evidence/m6_failure_drills.txt`.

### 16.5 Physical Design, Capacity, and Query Measurements

The read-only measurement utility is implemented in `src/measure.py`:

```bash
.venv/bin/python src/measure.py
```

It reports database size, table row counts, observed ingestion growth, source-table and serving-grain capacity projections, query execution plans, and query timings. Each benchmark includes one warm-up run followed by five measured runs; the median is reported.

The final scheduled database measured 7,458,955,264 bytes (6.947 GiB). It contained 4,647,889 service requests, 50,525 weather observations, 426 date rows, 2,556 daily fact rows, and 61,344 hourly fact rows. The five analytical queries had the following median execution times:

| Analytical query | Median |
|---|---:|
| Daily request volume by borough | 19.939 ms |
| Local-hour request profile | 70.558 ms |
| Weekday and holiday profile | 2.036 ms |
| Monthly request volume | 2.347 ms |
| Snow-coded weather versus `SNOW OR ICE` request share | 8.757 ms |

The query plans primarily scan the serving facts, perform dimension lookups using integer primary keys, and use temporary B-trees for grouping and ordering. The hourly profile uses the hourly fact's composite primary-key index.

#### Source-table growth projection

The largest source fact table, `service_requests`, contained 4,647,889 rows. A 100x row-count target is 464,788,900 rows, requiring 460,141,011 additional rows.

Scheduled M5 LOAD logs contained 16 positive insertion days. The median was 11,956 inserted source rows/day and the mean was 13,360.4. At those observed rates, the additional rows correspond to approximately 105.4 years at the median rate or 94.3 years at the mean rate. This is an arithmetic capacity projection, not a forecast of future source growth.

SQLite `dbstat` reported 4,900,052,992 bytes for the `service_requests` table B-tree at the measured snapshot. A simple 100x row-and-space extrapolation is approximately 456.4 GiB for that table alone. This excludes its indexes, other tables, and any changes in average row size. A similarly linear extrapolation of the complete 6.947 GiB database file would be about 694.7 GiB; it is a rough scale comparison, not a disk-use forecast.

For comparison, the dense hourly serving grain adds 144 rows per additional local date (six borough members x 24 clock-hour buckets). Its current 61,344 rows would reach a 100x row-count target of 6,134,400 after approximately 42,174 additional dates. This is also a grain-based projection, not a disk-growth estimate.

#### Date-range index experiment

A candidate `fact_borough_day(date_key)` index was tested on a temporary database copy for the 30-day period 2026-11-11 through 2026-12-10, before the final scheduled ingestion.

| Measurement | Before index | After index |
|---|---:|---:|
| Query median | 0.743 ms | 0.242 ms |
| Query plan for fact table | Full scan | Indexed search |
| Result rows | 180 | 180 |

The candidate index reduced the measured median by 67.4% (0.501 ms). It required 36,864 bytes and took 0.048580 seconds to build. The experiment did not modify the production database.

The candidate index was not added to the production schema. The absolute saving was below one millisecond for the 2,550-row daily fact in that experiment, while full-range analytical queries were already fast on that snapshot. The production design therefore retains its fact primary-key indexes without a workload-specific secondary index. Reassess this decision if short-window queries become a material workload or the serving facts grow substantially.

The experiment source is `scripts/m6_scale_index_experiment.py`; its retained output is `docs/evidence/m6_index_scale_experiment.txt`. The output predates later safety changes to the script. Its separate logical 100x source-table scan was attempted but did not complete, so no measured 100x execution time is claimed.

The detailed measurements and index experiment are retained in `docs/evidence/m6_measurements.txt` and `docs/evidence/m6_index_scale_experiment.txt`.

### 16.6 Evidence and Design Documentation

The following files retain the M6 implementation and test evidence under `docs/evidence/`:

- `m6_pipeline_build.txt`
- `m6_final_pipeline_run.txt`
- `m6_serving_hash_before.txt`
- `m6_serving_rebuild.txt`
- `m6_serving_hash_after.txt`
- `m6_serving_hash_final.txt`
- `m6_serving_reproducibility.txt`
- `m6_measurements.txt`
- `m6_index_scale_experiment.txt`
- `m6_failure_drills.txt`
- `m6_final_validation.txt`
- `m6_final_monitor.txt`
- `m6_interrupted_run_8133474a.txt` (archived interrupted run; not final success evidence)
- `m6_raw_borough_history_audit.txt`
- `m6_raw_borough_history_detail.txt`
- `m6_borough_history_detail.py`
- `m6_dst_behavior_audit.txt`
- `hash_serving_tables.py`

The detailed design rationale, grain definitions, query rules, Type 1/Type 2 decisions, coverage handling, physical measurements, validation results, and analytical limitations are documented in [`docs/design.md`](docs/design.md).

**Status: M6 - Serving layer implementation, pipeline integration, reproducibility checks, physical measurements, and failure drills complete.**
