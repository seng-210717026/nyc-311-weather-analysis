# Data Source Cards

This document records the provenance, scope, access method, and known limitations of the two data sources used in the NYC 311 Service Requests and Weather Analysis project.

**Last updated:** 2026-12-11 (source data verified on 2026-10-11; M2 database checks performed on 2026-10-23)

## Source 1: NYC 311 Service Requests

- **source_name:** NYC 311 Service Requests from 2020 to Present
- **provider:** City of New York / NYC Open Data; service-request data provided through NYC 311
- **url:** [311 Service Requests from 2020 to Present](https://data.cityofnewyork.us/Social-Services/311-Service-Requests-from-2020-to-Present/erm2-nwe9)
- **api_url:** <https://data.cityofnewyork.us/resource/erm2-nwe9.json>
- **access_method:** Public Socrata JSON REST API; no API key is currently configured for this project.
- **retrieval_script:** `src/ingest_nyc311.py` (also run by the pipeline entry point `src/ingest.py`).
- **retrieval_parameters (M1 historical):** `$where` on `created_date` (half-open range: start date at 00:00:00 up to, but not including, the day after the end date); `$order` by `created_date ASC, unique_key ASC`; `$limit` equal to the configured page size; no complaint-type filter.
- **M5 retrieval_parameters:** `$where` filters `:updated_at` between the successful watermark minus 24 hours and the shared UTC `run_time`, inclusive, with `created_date >= START_DATE`; `$order` by `:updated_at ASC, unique_key ASC`; page size 20,000; maximum 1,500,000 records per invocation; optional complaint-type filter.
- **page_size:** Mixed. The M1 script default was 1,000; the current M5 ingestion default and `.env.example` value are 20,000. The 263 raw files hold 45 × 1,000, 26 × 5,000, 5 × 10,000 and 186 × 20,000 records, plus one final partial file of 8,178 records (total 3,953,178; checked 2026-10-13). The page size is not part of the checkpoint configuration. The retained files show that different page sizes were used across runs, but the exact run history was not recorded. Page size affects only how records are split across files, not which records are retrieved.
- **licence:** A dataset-specific redistribution licence has not been confirmed for this project.
- **terms_notes:** The dataset is publicly accessible and updated over time. Review the current dataset and portal terms before redistributing raw records. Raw source files are kept outside the public repository because of their size and while applicable redistribution permissions remain unconfirmed. Preserve retrieval metadata and source URLs for provenance.
- **update_cadence:** The dataset is updated daily.
- **requested_coverage:** `created_date` from 2025-10-12 through 2026-10-11, inclusive.
- **observed_coverage:** Earliest observed `created_date`: `2025-10-12T00:00:00.000`. Latest observed `created_date`: `2026-10-10T03:03:53.000`.
- **final_records_saved:** 3,953,178 records.
- **raw_json_page_files:** 263 files, saved under `data/raw/nyc311/`. A cursor checkpoint file (`.cursor_checkpoint.json`) was kept in the same directory during M1; the M5 watermark and checkpoint are stored in `data/state/`.
- **api_count_query:** The API count query returned 3,953,178 records at validation time, matching the local record count.
- **validation_status:** The local audit found 3,953,178 unique `unique_key` values, zero duplicate keys, zero records missing `unique_key`, and zero unreadable or invalid JSON files. These checks were run as local verification steps on 2026-10-11 and are not part of a repository script.
- **record_meaning:** One record represents one NYC 311 service request. The field `unique_key` identifies a request. Individual JSON objects may omit fields whose values are null, and the published schema may change over time.
- **join_key:** Borough plus `created_date` normalized to the local hour in `America/New_York`. This can be used to associate a request with the corresponding borough reference point and hourly weather value in a later milestone. Requests with a missing borough or borough `UNSPECIFIED` cannot match a representative weather location. Requests with ambiguous or nonexistent `created_date` local times also lack a normalized UTC instant for the hourly join. `created_date` has no timezone offset and is treated as local New York time; it must be localized, not converted from UTC. DST-ambiguous (2025-11-02 01:00–01:59) and nonexistent (2026-03-08 02:00–02:59) local hours must be handled explicitly when joining.
- **first_retrieved:** `2026-10-11T12:34:09Z` — the run identifier (UTC) of the earliest raw page file retained in `data/raw/nyc311/` (`20261011T123409_616565Z_offset_0.json`). Any earlier test requests are not documented by a retained raw file.
- **full_range_completed_at:** An exact UTC completion timestamp was not retained in the available verification notes. The completed local snapshot was verified on 2026-10-11.
- **known_issues:**
  - NYC Open Data is a live dataset, so record counts and field values may change after retrieval.
  - The requested interval contains millions of records. High-offset requests encountered read timeouts, and cursor-based pagination using `created_date` and `unique_key` was used to resume extraction.
  - The requested end date is the same day as the retrieval, and the latest observed record (2026-10-10 03:03:53) predates it. Because the source is updated daily, the last days of the snapshot should be treated as incomplete. This does not prove complete coverage of every hour or date earlier in the range either. A later milestone should define an analysis cut-off a few days before the retrieval date.
  - In the historical M1 cursor-based workflow, re-running the script after the checkpoint reached the end of the range could retrieve no new records and save an empty page file. This note applies to the legacy M1 workflow, not the M5 incremental refresh.
  - A crash between saving a raw page and writing the checkpoint could cause the same page to be downloaded twice on restart. No duplicates were found in the verified snapshot, but later stages should deduplicate on `unique_key`.
  - `created_date` carries no timezone offset. It is treated as New York local time, and ambiguous and nonexistent local hours around the daylight-saving-time transitions need an explicit rule in the join step.
  - Future count comparisons should record the query time and investigate any discrepancy.

## Source 2: Open-Meteo Historical Weather

- **source_name:** Open-Meteo Historical Weather API — hourly values
- **provider:** Open-Meteo
- **url:** [Historical Weather API documentation](https://open-meteo.com/en/docs/historical-weather-api)
- **api_url:** <https://archive-api.open-meteo.com/v1/archive>
- **access_method:** Public HTTP GET API; query parameters specify coordinates, dates, and hourly variables.
- **data_nature:** The historical archive is based on gridded model/reanalysis data, so the hourly values are modelled estimates for each coordinate point, not direct station measurements.
- **retrieval_script:** `src/ingest_weather.py` (also run by the pipeline entry point `src/ingest.py`). Derived files were produced by the legacy M1/M2 utility `src/process_weather.py`. It is not part of the M5 pipeline and expects the fixed M1 date range. An isolated test against the 2026-12-10 M5 weather snapshot exited with code 1 on the expected Bronx date-coverage mismatch (2025-10-11 to 2026-12-04; 420 distinct dates); this is a legacy utility limitation, not an M5 pipeline failure.
- **retrieval_parameters (M1 historical):** One request for all five points; `timezone=America/New_York`; `timeformat=unixtime`; temperature in °C, wind speed in km/h, precipitation in mm; hourly variables `temperature_2m`, `relative_humidity_2m`, `precipitation`, `weather_code`, `wind_speed_10m`, `wind_direction_10m`, `cloud_cover`.
- **M5 retrieval_parameters:** One archive request for all five borough points and seven hourly variables; `timezone=America/New_York`; `timeformat=unixtime`; request starts one local day before `START_DATE` as a boundary buffer and ends six New York local calendar days behind the shared UTC `run_time`. The raw response is preserved; `src/load.py` trims the preceding-day buffer before loading analytical observations.
- **requested_points:** Bronx (40.8448, -73.8648); Brooklyn (40.6782, -73.9442); Manhattan (40.7831, -73.9712); Queens (40.7282, -73.7949); Staten Island (40.5795, -74.1502). The processing script assigns borough names to the response locations by their order, matching the order of the request.
- **licence:** Creative Commons Attribution 4.0 International (CC BY 4.0).
- **terms_notes:** Attribute Open-Meteo, link to the applicable CC BY 4.0 licence, and indicate changes when distributing adapted data. Suggested attribution: "Weather data by Open-Meteo.com." Review current provider terms for uses beyond this academic project.
- **update_cadence:** Historical archive; availability and revision timing for recent dates depend on the data product and provider update schedule.
- **requested_coverage:** 2025-10-12 through 2026-10-11, inclusive, for five representative coordinate points corresponding to the Bronx, Brooklyn, Manhattan, Queens, and Staten Island.
- **observed_coverage:** 8,760 hourly values per point. After conversion to `America/New_York`, the processed local dates run from 2025-10-12 through 2026-10-11.
- **final_values_saved:** 43,800 hourly values across the five points.
- **raw_snapshot_file:** `data/raw/weather/20261011T183814Z_weather_unix.json`.
- **snapshot_file_timestamp:** `2026-10-11T18:38:14Z`, as indicated by the filename. A separate process-exit timestamp was not independently recorded.
- **superseded_raw_file:** `data/raw/weather/20261011T161302_789888Z_weather.json` is an earlier raw response that is retained but not used for processing. `src/process_weather.py` reads only `*_weather_unix.json` files.
- **derived_outputs:**
  - `data/processed/weather_hourly_by_borough.csv` — 43,800 rows.
  - `data/processed/weather_daily_by_borough.csv` — 1,825 rows.
  - `data/processed/weather_daily_citywide.csv` — 365 rows.
- **validation_status:** Array lengths, unique and consecutive UTC timestamps, and local-date coverage are checked inside `src/process_weather.py`. Output row counts, the absence of empty cells, and the daylight-saving-time hour counts were confirmed as local verification steps on 2026-10-11.
- **record_meaning:** One raw hourly record represents one hourly weather value set at one requested coordinate point. Variables include temperature at 2 metres, relative humidity, precipitation, weather code, wind speed, wind direction, and cloud cover.
- **join_key:** Borough label associated with the configured coordinate point plus the hourly timestamp normalized to `America/New_York`. Timestamp conversion is handled by the weather-processing script before any later join.
- **first_retrieved:** `2026-10-11T16:13:02Z` — the run identifier (UTC) of the earliest raw weather file retained in `data/raw/weather/` (`20261011T161302_789888Z_weather.json`, see `superseded_raw_file`). The snapshot actually used is the Unix-timestamp file listed above (`2026-10-11T18:38:14Z`).
- **known_issues:**
  - The five coordinates are representative points, not a dense measurement network covering every neighbourhood. Weather at one point may not represent an entire borough.
  - The historical archive is based on gridded model data, and the five points are only a few kilometres apart. M2 later compared the saved series: temperature Pearson correlations ranged from 0.995132 to 0.998818, and precipitation correlations ranged from 0.606599 to 0.828007. No pair had an exactly identical temperature or precipitation series. See Section 9 of the README for interpretation limits.
  - The hourly values are modelled estimates, not direct station measurements.
  - The citywide daily summaries are estimates derived from the five selected points, not official citywide measurements.
  - M1 snapshot: values for the most recent days were preliminary and may be revised by the provider. The M5 requests end six New York local days before the run time; this is a conservative setting intended to reduce exposure to preliminary values, and its effect has not been measured. The last hourly value (2026-10-11 23:00 local) lies after the snapshot time (2026-10-11T18:38Z), so the final hours cannot be settled historical values.
  - The processed output includes 25 local hourly values on 2025-11-02 and 23 on 2026-03-08 because of daylight-saving-time transitions.
  - The daily `weather_code_mode` column picks the first-encountered value when several codes tie; the mean wind direction is an unweighted circular mean.
  - Structural checks do not eliminate uncertainty in the underlying weather data.

## Retrieval and Validation Notes

The verification results recorded on 2026-10-11 are documented in [`M1-Report.md`](M1-Report.md).

The NYC 311 count query and local record count both returned 3,953,178 records at validation time. The exact UTC timestamp of the count query was not retained. The Open-Meteo snapshot contains 43,800 hourly values across the five points, and its three derived CSV files passed the recorded row-count and empty-cell checks.

The NYC 311 JSON files and raw Open-Meteo responses are retained locally and excluded from Git, because of their size and while redistribution terms for the NYC 311 data remain unconfirmed. The weather CSV files are derived local outputs, also excluded from Git, and can be regenerated from the raw weather snapshot using `src/process_weather.py`.

The original M1 verification did not retain the exact UTC time of the count query or the full extraction completion time. M5 records the shared pipeline run time and individual step start and finish times in `data/pipeline_log.db`, with wrapper output retained under `logs/`. However, a complete per-request parameter manifest is not stored alongside each raw file. Future source-count reconciliations should retain the exact UTC query time and query parameters.


## M2 Database Load and Validation

### Database and loading method

- **Database:** `data/nyc311_weather.db`
- **Database engine:** SQLite with `STRICT` tables.
- **Schema:** `sql/schema.sql`.
- **Connection management:** `src/db.py`.
- **Loader:** `src/load.py`.
- **Automated checks:** `src/checks.py`.
- **Input:** Existing JSON files under `data/raw/`; no API calls are made
  during database loading.
- **NYC 311 page files:** 263 JSON files were discovered and read.
- **Weather source file:** `data/raw/weather/20261011T183814Z_weather_unix.json`.
- **Weather snapshot timestamp:** `2026-10-11T18:38:14Z`, derived from
  the raw filename.
- **NYC 311 retrieval metadata:** The `retrieved_at` value is derived
  from the UTC run timestamp embedded in each page filename. It describes
  the retained extraction metadata, not the original creation time of a
  service request.

### Loaded table counts

| Table | Rows |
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

### Normalization and quality decisions

NYC 311 source timestamps have no explicit timezone offset. They are
interpreted as New York local time and converted to UTC only when the
instant can be determined reliably. Source timestamp strings are retained.

For `created_date`, 3,952,381 records have normalized UTC timestamps,
796 have ambiguous local times, and 1 has a nonexistent local time.
These 797 requests remain in `service_requests`; no arbitrary UTC
timestamp was assigned to them.

Other timestamp fields were also audited. The load reported 757 ambiguous
and 12 nonexistent `closed_date` values, and 754 ambiguous and 20
nonexistent `resolution_action_updated_date` values. Missing optional dates
remain `NULL`; 3,938,171 records have no `due_date` value.

The loader converted numeric source strings to numeric SQLite values where
required. Missing coordinates were retained as `NULL`. In particular,
82,051 records lacked latitude and longitude. The source borough value
`UNSPECIFIED` is retained but has no corresponding representative weather
location.

### Validation results

The following checks passed during local verification:

- All nine schema tables were created as SQLite `STRICT` tables.
- Every table has a `retrieved_at` field.
- Foreign-key enforcement is enabled on connections.
- SQLite `integrity_check` returned `ok`.
- `PRAGMA foreign_key_check` reported zero violations.
- The full load read all 3,953,178 NYC 311 records and 43,800 weather
  observations.
- No records were quarantined during the successful full load.
- A second complete load left every table's row count unchanged.
- Automated checks passed for duplicate keys, NULL keys, incorrect
  SQLite types, orphan references, timestamp-status constraints,
  idempotence, and rollback after an injected failure.
- A cold rebuild from an empty temporary SQLite database inserted all
  3,953,178 service requests and 43,800 weather observations, with zero
  quarantine candidates and a passing foreign-key check.
- The cold-rebuilt database's nine-table row counts and SHA-256 content
  hashes matched the saved full-database after-state. The load and comparison
  output is recorded in `docs/evidence/cold-rebuild.txt`.

The persistent database is excluded from Git through `.gitignore` and
must be submitted separately where required. Raw NYC 311 JSON files and
raw weather responses remain excluded from Git.


## M5 Incremental Refresh and Scheduled Operations

The original M1 extraction described above is retained as historical provenance for the initial snapshot. The M5 daily refresh path is different and should not be confused with that original `created_date`-based extraction.

### NYC 311 daily refresh

`src/ingest_nyc311.py` now queries the Socrata system field `:updated_at`, ordered by `:updated_at ASC, unique_key ASC`. It begins from the last successful watermark minus a 24-hour overlap and ends at the shared UTC pipeline run time.

The default page size is 20,000, the maximum page size is 50,000, and each invocation is limited to 1,500,000 catch-up records. A persistent checkpoint allows the next run to resume an unfinished catch-up. The successful watermark advances only after the full query completes.

The initial M5 watermark defaults to `2026-10-11T12:34:09.616565Z`, based on the earliest retained M1 raw-page retrieval timestamp. Watermark and checkpoint state are local runtime files under `data/state/`; they are excluded from Git.

A routine sample of 80 raw files and 1,567,079 records (the 2026-11-25 through 2026-11-27 daily runs) was compared with the pipeline clock. The age of a returned record's `:updated_at` relative to the run time had a median of 16.947 hours and a maximum of 40.949 hours; 20,354 records (1.299%) were older than 24 hours and none exceeded 48 hours. These intervals reflect the source's once-daily update batch (about 02:33 UTC) and the 19:30 UTC run time, and the query window excludes older stamps by design, so they are not a measurement of publication latency and do not guarantee that late updates are always captured. See [`pipeline.md`](pipeline.md) for the minute-level analysis.

`:updated_at` represents last modification, not a verified first-publication timestamp. The observed difference is a run-time-to-update interval relative to the source's `:updated_at` timestamp; it does not measure end-to-end retrieval latency or establish the source's true publication latency.

A wider initial catch-up sample had much larger delays because it included older historical updates and is not representative of routine daily retrieval. See [`pipeline.md`](pipeline.md) for the complete sample details, limits, and caveats.

### Open-Meteo daily refresh

Each full pipeline run refreshes the five-point hourly weather snapshot. The required start date remains `2025-10-12`; the end date is six New York local calendar days behind the shared pipeline run time. The ingestion requests one preceding local day as a boundary buffer, then validates and trims the response. The loader selects the newest `*_weather_unix.json` snapshot by the UTC timestamp in its filename.

### API access and retries

Neither public endpoint requires an API key in this project. Both clients use a 120-second default request timeout and at most five attempts. Network errors, HTTP 429, and HTTP 5xx responses are retried with exponential backoff. HTTP 401 and 403 responses fail immediately.

The M5 access-denied drill uses mocked HTTP 403 responses; it is not a real wrong-key test because neither public API requires a key.

### Scheduled run provenance

The Windows Task Scheduler task `NYC311-M5-Daily` runs the WSL wrapper daily at 22:30 Europe/Istanbul. A sanitized export template is stored at [`../ops/task_scheduler.xml`](../ops/task_scheduler.xml). Replace its Windows SID and WSL username placeholders before importing it.

The runner, separate pipeline run log, lock behavior, monitor checks, and failure evidence are described in [`pipeline.md`](pipeline.md).
