# M6 Serving Layer Design

## 1. Purpose and analytical questions

The serving layer is a compact, reusable star-schema data mart built from the cleaned core tables. It supports the descriptive questions established by the M4 exploratory analysis while avoiding repeated scans and re-aggregation of the multi-million-row request table.

The serving model supports five analytical questions:

1. **Daily demand:** How many 311 requests were created in each borough on each New York local date, and what share were classified as `SNOW OR ICE`?
2. **Local hourly pattern:** How does request volume vary by New York local clock hour and borough?
3. **Calendar pattern:** How does demand differ by weekday, weekend, working-day, and federal-holiday status?
4. **Monthly pattern:** How does request volume change by borough and calendar month?
5. **Snow comparison:** How does the share of valid weather observations with a snow-coded WMO code compare with the share of requests classified as `SNOW OR ICE`?

### Question-to-core-query traceability

| Question | Core-table query and aggregation grain | Repeatable filters, time, scope, calendar and history rules | Expected analytical frequency |
|---|---|---|---|
| Q1 — Daily demand | `service_requests_clean`; group by `borough_id, created_local_date`; count requests and conditionally count the canonical `SNOW OR ICE` complaint type. | New York local date; all request statuses; all six borough members, including `UNSPECIFIED`; snow share is snow/ice requests divided by all requests. Uses the latest-observed request state retained by the UPSERT, not an historical version. | Daily reporting or dashboard refresh. |
| Q2 — Local hourly pattern | `service_requests_clean`; group by `borough_id, created_local_date, created_local_hour`; count requests and snow/ice requests. | New York local clock hour; all statuses and all six borough members. The repeated fall-back hour shares one local-hour bucket; ambiguous and nonexistent timestamps remain in local-clock request counts. Uses current/latest-observed request attributes. | Daily operational profile, with weekly review. |
| Q3 — Calendar pattern | `service_requests_clean` joined to `dim_date` through `created_local_date`; group by weekday, weekend, working-day and federal-holiday attributes. | New York local dates; configured US federal holiday calendar; all six borough members, including `UNSPECIFIED`. An average per borough-day includes all six members unless explicitly filtered. Uses current/latest-observed request state. | Monthly review or when calendar effects are reassessed. |
| Q4 — Monthly pattern | `service_requests_clean` joined to `dim_date`; group by `borough_id, year, month`; count requests. | Month and year derive from the New York local calendar date. All six borough members and all request statuses are included. Uses the latest-observed current request record. | Monthly reporting. |
| Q5 — Snow comparison | Aggregate `weather_observations_clean` joined to `weather_locations` by borough and New York local date, separately from `service_requests_clean` grouped by borough and local date. Compare the two aggregates only after each is reduced to the same grain. | Weather denominator includes only `weather_code_flag = 'ok'`; snow-coded WMO codes are 71, 73, 75, 77, 85 and 86. Request numerator uses the canonical `SNOW OR ICE` classification. Weather is available for five named boroughs; `UNSPECIFIED` remains in request counts but has no representative weather denominator. Separate aggregation prevents join fan-out. | Seasonal or event-driven analysis, particularly during winter weather periods. |

The expected frequencies describe intended analytical use, not measured query telemetry or scheduler service-level objectives.

### Shared execution and history rules

The measured serving scope is 426 continuous New York local dates, from 2025-10-12 through 2026-12-11. Date ranges can be parameterized, but local date and hour assignments are prepared during loading.

No request-status filter is applied to these descriptive volume questions. Requests assigned to `UNSPECIFIED` are retained. Where a result is described as an average per borough-day, the denominator includes all six borough members unless a query explicitly excludes the unknown member.

The core request table retains the latest-observed state for each `unique_key`. Historical versions of borough assignments and source timestamps are not available in the serving model. Weather observations are mapped through configured representative borough locations, not through an exact request-level spatial join.

These are descriptive comparisons. They do not establish that weather caused a change in 311 demand.

## 2. Source data and scope

The serving layer is derived from `service_requests_clean` and `weather_observations_clean`, with borough and location mapping supplied by the core dimension tables. The measured build contains:

- 4,647,889 cleaned service requests;
- 50,525 cleaned weather observations;
- 426 continuous New York local calendar dates, 2025-10-12 through 2026-12-11;
- six borough members: Bronx, Brooklyn, Manhattan, Queens, Staten Island, and `UNSPECIFIED`.

Request counts include `UNSPECIFIED`. Weather measures are available only for the five named boroughs with representative weather locations. `UNSPECIFIED` remains in the serving facts with request counts and explicit lack of weather coverage; its request rows are not discarded to make the weather joins appear complete.

## 3. Dimensional model and grain

A small star schema is used. Both facts share the conformed `dim_date` and `dim_borough` dimensions. The detailed cleaned core remains the source of record; the serving facts are pre-aggregated for the analysis grains.

| Table | Grain (one sentence) | Key contents |
|---|---|---|
| `dim_date` | One row per New York local calendar date. | `local_date`, year/month/day, weekday, weekend, federal-holiday flag/name, working-day flag. |
| `dim_borough` | One row per borough member, including `UNSPECIFIED`. | Source `borough_id` and canonical borough name. |
| `fact_borough_day` | One row per borough and New York local calendar date. | Request and snow/ice counts; weather sums/counts; expected/observed weather hours; daily coverage flags. |
| `fact_borough_hour` | One row per borough, local date, and local clock hour (0–23). | Hourly request and snow/ice counts; expected/observed weather observations; weather sums/counts. |

SQLite does not support a native table `COMMENT` clause. The corresponding one-sentence grain declarations appear as SQL comments immediately before each `CREATE TABLE` statement in `src/build_serving.py` as well as in this document:

```sql
-- Grain: one row per New York local calendar date.
CREATE TABLE dim_date (...);

-- Grain: one row per borough natural key; descriptive attributes use Type 1.
CREATE TABLE dim_borough (...);

-- Grain: one row per borough and New York local calendar date.
CREATE TABLE fact_borough_day (...);

-- Grain: one row per borough, local date, and local clock hour (0–23).
CREATE TABLE fact_borough_hour (...);
```

### Why these dimensions are used

`dim_date` is required for more than date labeling: it centralizes weekday, weekend, working-day and federal-holiday attributes so calendar comparisons use one consistent definition across boroughs and both fact grains. It also avoids repeating calendar calculations in each analytical query.

`dim_borough` is intentionally thin and currently contains only the source borough identifier and canonical borough name. This is a lookup-style dimension rather than a rich descriptive dimension, so no artificial attributes are added merely to make it wider. It is retained as the conformed borough key shared by both facts, provides a canonical `UNSPECIFIED` member, and enforces consistent foreign-key mapping. Its future value depends on whether additional stable borough descriptors become analytically useful.

### Relationship diagram

```mermaid
erDiagram
    DIM_DATE ||--o{ FACT_BOROUGH_DAY : date
    DIM_BOROUGH ||--o{ FACT_BOROUGH_DAY : borough
    DIM_DATE ||--o{ FACT_BOROUGH_HOUR : date
    DIM_BOROUGH ||--o{ FACT_BOROUGH_HOUR : borough

    DIM_DATE {
        int date_key PK
        text local_date UK
        int year
        int month
        text weekday
        int is_weekend
        int is_holiday
        int is_working_day
    }
    DIM_BOROUGH {
        int borough_key PK
        int borough_id UK
        text borough_name UK
    }
    FACT_BOROUGH_DAY {
        int borough_key PK, FK
        int date_key PK, FK
        int request_count
        int snow_ice_request_count
        real temperature_sum
        int temperature_count
        int observed_weather_hours
        real wind_direction_sin_sum
        real wind_direction_cos_sum
        int wind_direction_count
    }
    FACT_BOROUGH_HOUR {
        int borough_key PK, FK
        int date_key PK, FK
        int local_hour PK
        int request_count
        int snow_ice_request_count
        int observed_weather_observations
        real wind_direction_sin_sum
        real wind_direction_cos_sum
        int wind_direction_count
    }
```

The daily fact primary key is `(borough_key, date_key)`. The hourly fact primary key is `(borough_key, date_key, local_hour)`. The dimensions use surrogate integer keys and enforce uniqueness on their natural identifiers (`local_date`, `borough_id`, and `borough_name`). The hourly fact's composite primary key enforces the declared grain.

## 4. Measure semantics and aggregation rules

### Measure classification

| Measure class | Measures or derived values in this model | Aggregation rule |
|---|---|---|
| **Additive** | Request counts; snow/ice request counts; expected and observed weather counts; valid weather-code and snow-coded counts; numeric weather sums and valid counts; wind-direction sine/cosine sums and valid count. | Sum the components across compatible borough/date/hour dimensions. Do not combine daily and hourly facts in the same aggregation because they represent overlapping observations at different grains. |
| **Semi-additive** | None. | The serving model contains event counts and observation components, not periodic snapshot balances that are additive across boroughs but not across time. |
| **Non-additive** | Means, rates, shares, percentages, circular mean direction, daily validity flags and calendar attributes. | Derive means and ratios only after aggregating their additive components. Treat validity flags as classifications; derive a coverage percentage using an explicit valid-period numerator and a defined denominator. |

Weather values are stored as additive components:

- Temperature: `temperature_sum` and `temperature_count`.
- Relative humidity: `relative_humidity_sum` and `relative_humidity_count`.
- Precipitation: strict `precipitation_ok_sum` / `precipitation_ok_count`, plus the inclusive sensitivity pair.
- Wind speed and cloud cover: corresponding sum/count pairs.
- Wind direction: `wind_direction_sin_sum`, `wind_direction_cos_sum`, and `wind_direction_count`.

Wind direction is circular rather than linear. Each valid direction is normalized modulo 360 degrees and converted to radians before adding its sine and cosine components. The circular mean is derived after aggregation as `degrees(atan2(SUM(sin), SUM(cos)))` normalized to the range [0, 360). This handles wrap-around at north; for example, 359 degrees and 1 degree average to approximately 0 degrees. If the resultant vector is effectively zero, the mean direction is undefined.

A mean is calculated only after aggregation, for example:

```sql
SUM(temperature_sum) / NULLIF(SUM(temperature_count), 0)
```

It is not valid to average pre-aggregated borough-day or borough-hour averages when the underlying counts differ. The same rule applies to rates and shares: retain and aggregate the numerator and denominator separately, then divide. For example:

```sql
SUM(snow_ice_request_count) * 1.0
    / NULLIF(SUM(request_count), 0)
```

For wind direction, aggregate the sine and cosine components first and derive the circular mean using `atan2`; do not calculate an arithmetic average of degrees.

### Coverage and quality rules

Coverage is represented by columns rather than by removing incomplete borough-date rows. The daily fact retains expected and observed weather hours and per-variable validity flags. The hourly fact retains expected and observed weather observation counts. The daily validity indicators use the project's 90% coverage threshold. Coverage failures are WARN conditions, not STOP failures.

Precipitation has two supported definitions: the strict measure counts only observations whose quality flag is `ok`; the inclusive sensitivity measure also retains `unusual_high` observations. The two versions are deliberately separate rather than silently mixing quality policies.

For the snow comparison, valid weather-code observations form the denominator and snow-coded observations the numerator. Snow-coded WMO codes are 71, 73, 75, 77, 85, and 86. The request-side measure uses the `SNOW OR ICE` complaint classification. These two percentages describe different processes and should not be interpreted as equivalent measures of snowfall.

### Local time and daylight-saving time

All calendar and hour grouping uses `America/New_York` local time. A borough-date can contain 23, 24, or 25 expected weather hours because of daylight-saving transitions. The hourly serving fact is dense at 24 local clock-hour buckets per borough-date. During the autumn repeated hour, both weather observations are aggregated into the same local-hour bucket (the observed count can therefore be two). During the spring missing hour, the local clock-hour bucket remains present with zero expected/observed weather observations. This preserves a stable 24-bin local-hour profile while the daily expected-hour count respects DST.

The request-side local date and hour are prepared during loading in `src/load.py`, not derived independently by the serving builder. Ambiguous and nonexistent source local timestamps retain their local wall-clock components but have no normalized UTC instant. Consequently, a local-clock aggregation and a UTC-hour weather join have different timestamp eligibility.

### Observed DST behavior in the measured database

The final snapshot contains 4,647,889 records: 4,646,180 have normalized timestamps, 1,708 have `ambiguous_local_time`, and one has `nonexistent_local_time`. The DST audit file was produced on the pre-scheduled snapshot (4,636,382 records); the ambiguous and nonexistent totals are unchanged.

The 1,708 ambiguous timestamps are distributed across two
fall-back transitions:

| New York local date | Local hour | Ambiguous requests |
|---|---:|---:|
| 2025-11-02 | 01 | 796 |
| 2026-11-01 | 01 | 912 |

On both dates, each of the five boroughs with representative
weather locations has two expected and two observed weather
observations in the local-hour-01 serving bucket. The two
physical UTC observations are intentionally aggregated into
one local clock-hour bucket.

On 2026-11-01, `UNSPECIFIED` has one request in local hour 01
but no representative weather location, so its expected and
observed weather counts are zero.

The spring-forward transition was also inspected. On
2026-03-08, local hour 02 has zero expected and observed
weather observations. One Manhattan request is assigned to
that local wall-clock hour and remains in the request count.
It has no valid UTC instant for an exact weather-hour join.

These results confirm that the serving model preserves local
request counts without inventing UTC instants or weather
observations. Local-clock profiles and UTC-hour weather joins
must therefore be interpreted as having different eligibility
rules.

The detailed output is retained in
`docs/evidence/m6_dst_behavior_audit.txt`.

## 5. History and change-over-time decisions

### 5.1 Entity and attribute history strategy

The design distinguishes changes to dimension attributes from changes to attributes of individual NYC 311 requests. These are different historical questions and do not automatically require the same SCD strategy.

| Entity | Attributes | Strategy | Rationale |
|---|---|---|---|
| `dim_date` | Local date, year, month, weekday, weekend, federal-holiday and working-day attributes | Deterministic calendar dimension; no Type 2 versions | Values are derived from the New York local date and configured calendar rules. |
| `dim_borough` | Source borough identifier and canonical borough name | Type 1 / current descriptive state | The serving model uses current borough members. No effective-dated borough-name or boundary history is supplied by the current source model. |
| `weather_locations` | Representative coordinates and timezone | Current configuration; no Type 2 versions | The five configured coordinate/timezone tuples were compared across 22 available raw weather snapshots and were identical. |
| `service_requests` | Borough assignment, created timestamp, complaint type, status and other request attributes | Latest-observed current-state UPSERT; no historical versions | The loader replaces the stored request state when a newer retrieval snapshot is available. Earlier request versions are not stored in the core database. |

Type 1 is therefore a decision about current descriptive dimension attributes. It must not be interpreted as evidence that request-level borough assignments never change.

### 5.2 Raw request borough-history audit

The retained NYC 311 raw snapshots were examined to determine whether the same request identifier appeared with different borough values.

The audit covered 670 JSON files and 11,905,667 raw records. It found:

| Audit result | Count |
|---|---:|
| Raw records missing `unique_key` | 0 |
| Distinct `unique_key` values | 4,636,382 |
| Distinct key/borough pairs | 4,636,442 |
| Keys observed with multiple borough values | 60 |
| Keys whose first and last observed borough differed | 57 |
| Keys with different first and last observed `created_date` | 37 |
| Key/borough pairs with `created_date` drift within the same borough | 18,437 |

The first-to-last borough transitions were:

| First observed borough | Last observed borough | Requests |
|---|---|---:|
| BROOKLYN | BROOKLYN | 3 |
| BROOKLYN | MANHATTAN | 5 |
| MANHATTAN | BRONX | 31 |
| QUEENS | MANHATTAN | 1 |
| STATEN ISLAND | BROOKLYN | 1 |
| UNSPECIFIED | MANHATTAN | 1 |
| UNSPECIFIED | QUEENS | 2 |
| UNSPECIFIED | STATEN ISLAND | 16 |
| **Total** | | **60** |

Three keys had multiple observed borough values but the same first and last borough values. Their intermediate observations explain why the total with multiple borough values is greater than the number whose first and last values differ.

The raw examples also show changes in related source attributes. For example, some `UNSPECIFIED` to named-borough changes coincide with ZIP values changing from NULL to a populated ZIP. Other changes include different borough and ZIP values for the same request.

The audit evidence is retained in:

- `docs/evidence/m6_raw_borough_history_audit.txt`
- `docs/evidence/m6_raw_borough_history_detail.txt`

The repeated `unique_key` identifies the same request entity across snapshots. A changed borough value is therefore treated as a revised source attribute or request assignment, not as evidence of a new request entity. The 19 `UNSPECIFIED`-to-named transitions are consistent with a previously missing borough value being populated. Named-to-named changes are also observed, but the snapshot evidence cannot distinguish a source correction from a genuine reassignment or inconsistent source value.

The retained raw snapshot window runs from 2026-10-11 to 2026-12-11, an elapsed span of approximately 61 days (about two months). The first/last ordering is based on retrieval filenames, not an authoritative event timestamp for the attribute change.

The audit also found 37 keys whose first and last observed `created_date` values differ, and 18,437 key/borough pairs with `created_date` drift even though the borough value stayed the same. Because `created_date` determines `created_local_date` and `created_local_hour`, such changes can move a request between daily or hourly serving buckets. The current UPSERT updates these fields together, and the serving layer consistently represents the latest-observed core state; it does not preserve previous bucket assignments for historical as-of analysis.

**Ordering and interpretation limitation:** First and last observations are determined from lexicographically sorted raw filenames, which encode retrieval timestamps and page offsets. This is a snapshot-order proxy, not the event time of the change and not proof of why the source changed an attribute. The observed differences establish that multiple values exist in the retained snapshots; they do not independently establish whether each change was a geographic reassignment, a source correction, or a data-quality inconsistency.

### 5.3 Request loading and historical retention

`src/load.py` identifies each request using its natural key, `unique_key`.

The request UPSERT is parameterized and uses the following conflict rule:

`ON CONFLICT (unique_key) DO UPDATE`

The update is applied only when:

`excluded.retrieved_at > service_requests.retrieved_at`

All request attributes other than `unique_key` are updated together, including `borough_id`, `created_date_source`, normalized timestamp fields, complaint type, status, and other source attributes.

Consequently:

- A newer retrieved snapshot replaces the previous stored request state.
- An older or equally dated retrieval does not overwrite a newer stored state.
- The database preserves the current/latest-observed request representation, not every historical source version.
- Previous borough assignments and previous source timestamp values cannot be reconstructed from the current core table alone.

This is a Type 1-like current-state retention policy at the request-record level, not a Type 2 implementation in `dim_borough`.

For the current descriptive questions, a separate request-assignment history table is not required. If future analyses must reproduce the borough assigned to a request at an earlier retrieval time, the project will need a separate request-history structure containing at least `unique_key`, `retrieved_at`, the observed borough identifier, and source-file provenance. Such history should be captured before an UPSERT overwrites the prior state.

### 5.4 Source timestamp normalization and local grouping

`created_local_date` and `created_local_hour` are derived in `src/load.py` by `prepare_service_request()` from the normalized `created_date` result. They are not independently inferred by the M6 builder.

The timestamp policy is:

| Source timestamp condition | Normalization behavior |
|---|---|
| Explicit timezone offset | Convert the represented instant to `America/New_York` and calculate the local date/hour. |
| Naive, unambiguous local timestamp | Interpret as `America/New_York` local time and calculate its UTC instant. |
| Ambiguous autumn DST timestamp | Preserve the source local wall-clock value and quality status; leave UTC NULL because the instant cannot be uniquely determined. |
| Nonexistent spring DST timestamp | Preserve the source local wall-clock value and quality status; leave UTC NULL rather than inventing an instant. |

The original source timestamp text is retained. Requests with ambiguous or nonexistent timestamps remain in the core request table, but they do not receive a fabricated UTC instant.

The M6 local-clock grain combines repeated autumn clock hours into one hour bucket. The exact UTC-hour correspondence is unavailable for ambiguous timestamps. The nonexistent spring clock hour also requires special care because a source record may retain a local hour that has no corresponding weather observation.

These limitations must be considered when interpreting local-hour request profiles and UTC-based request/weather joins.

## 6. Build and reproducibility

The pipeline order is:

`LOAD → CLEAN → BUILD_SERVING → VALIDATE_SERVING → VALIDATE`

`src/build_serving.py` runs after cleaning and before validation. It rebuilds the serving dimensions and facts from the cleaned core tables. The replacement is performed transactionally: the prior serving version is not replaced by a partially built version if the transaction fails. No external API calls are required for the offline rebuild path (`--skip-ingest`).

The scheduled pipeline run log records all six steps under one run ID and shared UTC run time: `INGEST → LOAD → CLEAN → BUILD_SERVING → VALIDATE_SERVING → VALIDATE`. The final scheduled M6 run was `d0750ec3` at `2026-12-12T19:30:03.624280Z` (`trigger=scheduled`); all six steps returned `exit_code=0`, and the pipeline itself exited with code 0. The captured wrapper output is retained in `docs/evidence/m6_final_pipeline_run.txt`. The captured wrapper monitor output was produced by the earlier four-step-only monitor, so it did not recognize `d0750ec3` and instead reported the 2026-12-11 run as the latest successful scheduled run. After the monitor was updated to accept both M5 and M6 step sets, a direct read-only run against the production pipeline log recognized `d0750ec3` as the latest successful scheduled run (age 3.3 hours). The independent historical 72-hour scheduled-gap check remained ALARM; the corrected output is retained in `docs/evidence/m6_final_monitor.txt`. Neither monitor alarm changes the successful pipeline exit code. The run finished with 4,647,889 service requests, 50,525 weather observations, 426 dates, 6 boroughs, 2,556 daily fact rows, and 61,344 hourly fact rows. The serving build itself is a deterministic transformation of the cleaned core state and does not need a wall-clock timestamp to define the fact values.

An earlier reproducibility check, performed before the final scheduled ingestion, rebuilt the serving layer twice from the same cleaned source state and calculated SHA-256 hashes over each table's schema and rows in primary-key order. All four row counts and hashes matched exactly:

| Table | Rows | SHA-256 |
|---|---:|---|
| `dim_date` | 425 | `48c5c6d0b629d950dc5b0ead93cfb23d23390ef8a0682b0f889e7a7a197aee3a` |
| `dim_borough` | 6 | `bedd3cab5b8aec3726def97a09d825efb53f4bb413a7c7cc68cc07470b81c4ed` |
| `fact_borough_day` | 2,550 | `77c5450a7b5f2a9bdc2298bd42607d20dc21b4cc13969645e7703b693de46692` |
| `fact_borough_hour` | 61,200 | `6df09d16415bc193a1df95f1907a7f3dca400f501bcc18f667ad0be3859c99a4` |

This verifies deterministic serving rebuilds from an unchanged pre-scheduled cleaned source snapshot. The entire LOAD+CLEAN+SERVING sequence was not run twice for this hash comparison. The final scheduled run `d0750ec3` subsequently rebuilt and validated the current serving snapshot; its final hashes are:

| Final scheduled snapshot table | Rows | SHA-256 |
|---|---:|---|
| `dim_date` | 426 | `00d329ea3413088ad8a52a2dba9c299335c11a1ee1e0da6630b598a4d70808d1` |
| `dim_borough` | 6 | `bedd3cab5b8aec3726def97a09d825efb53f4bb413a7c7cc68cc07470b81c4ed` |
| `fact_borough_day` | 2,556 | `51595b91b24f967334d6601dfa51402a08b9d33069f184ecf4542554139d3b26` |
| `fact_borough_hour` | 61,344 | `cc8e1367b0e45ab4128e1aad63a70f289c0b74c6bd6574fe7e75b8c658d0c80f` |

The final snapshot hashes are also retained in `docs/evidence/m6_serving_hash_final.txt`.

## 7. Validation and failure drills

`src/validate_serving.py` runs eight logical STOP groups:

1. Core request total reconciles to both serving fact totals.
2. Each request contributes exactly once to its daily and hourly bucket.
3. Clean weather observations reconcile to daily/hourly serving aggregates and local-hour buckets are unique.
4. No fact or core record is missing a required dimension/location mapping.
5. `dim_date` is unique and continuous over the serving range.
6. Additive temperature sum/count parts reproduce a sampled mean computed from the clean core.
7. Circular wind-direction sine/cosine sums and counts reconcile to the clean core.
8. `PRAGMA foreign_key_check` returns no violations.

The validator also reports coverage as WARN. In the final scheduled build it examined 2,556 borough-day periods. Invalid periods were: temperature 451; relative humidity 451; precipitation strict 532; precipitation inclusive 451; weather code 451; wind speed 551; wind direction 451; cloud cover 451. One borough (`UNSPECIFIED`) has no representative weather location, accounting for 426 borough-day periods without expected weather coverage.

The common 451 invalid periods consist of the 426 `UNSPECIFIED` borough-days plus 25 additional periods below the relevant variable's 90% coverage threshold. The 25 additional periods are consistent with the five named boroughs across 2026-12-07 through 2026-12-11, after the weather snapshot's last date (2026-12-06); this is a source-coverage/finalization interpretation, not evidence that request rows were dropped. Strict precipitation has 81 more invalid periods than the inclusive definition because `unusual_high` observations are excluded from the strict `ok` count but retained in the inclusive sensitivity count. Wind speed has 100 more invalid periods than the common 451 baseline because its variable-specific `ok` observation count falls below the 90% threshold in those additional periods. These are variable-specific coverage failures, not rows removed from the serving facts.

Failure drills use a temporary copy of the SQLite database and invoke the real validator as a subprocess. The retained drills were run against the pre-scheduled snapshot (4,636,382 service requests, 50,405 weather observations, 2,550 daily fact rows, and 61,200 hourly fact rows); they were not rerun after the final scheduled ingestion. Their diagnostics and exit codes therefore describe the tested temporary snapshot, not the final post-ingestion row totals. The table records the primary validator diagnostic and the actual subprocess exit code for each injected corruption.

| Failure drill | Primary validator diagnostic | Validator exit code |
|---|---|---:|
| Untouched baseline | All STOP checks passed. | 0 |
| Request total reconciliation | `core=4,636,382; daily=4,636,383; hourly=4,636,382` | 1 |
| Daily exactly-once allocation | `daily bucket mismatches=2; hourly bucket mismatches=0` | 1 |
| Hourly exactly-once allocation | `daily bucket mismatches=0; hourly bucket mismatches=2` | 1 |
| Weather reconciliation | `core=50,405; daily=50,406; hourly=50,405; daily bucket mismatches=1` | 1 |
| Dimension coverage | `fact day missing dimensions=1`; associated allocation and foreign-key checks also failed. | 1 |
| Date dimension continuity | `rows=425; expected contiguous dates=27,109` | 1 |
| Additive temperature parts | Core sum/count/mean `358.7/24/14.9458`; corrupted serving mean `365.825/24/15.2427`. | 1 |
| Circular wind-direction components | Core sine sum `15.5426269829`; corrupted serving sine sum `15.9176269829`. | 1 |
| Foreign-key integrity | `PRAGMA foreign_key_check`: one violation. | 1 |
| Duplicate hourly primary key | SQLite rejected the duplicate with `UNIQUE constraint failed: fact_borough_hour.borough_key, fact_borough_hour.date_key, fact_borough_hour.local_hour`. The validator was not invoked for this constraint test. | N/A |
| Final restored baseline | All STOP checks passed after every injected value was restored. | 0 |
| Failed serving rebuild | An intentional exception after dimension creation left all four serving-table hashes unchanged after rollback. No validator subprocess was used for this build drill. | N/A |

The nine corruption scenarios were rejected by the real validator with exit code 1. The initial and final baseline validations exited with code 0. The failure-drill harness itself completed with exit code 0 (`OVERALL RESULT: PASS`). The duplicate-key test was rejected directly by SQLite. The separate build-failure drill verified transactional rollback by comparing SHA-256 hashes of all four serving tables. Every mutation was restored, the final baseline passed, and the production database was not modified.

The complete console output is retained in `docs/evidence/m6_failure_drills.txt`.

The pipeline runner stops at the first step that returns a non-zero exit code, records that step in `pipeline_run`, skips all later steps, and exits with the same code. `validate_serving.py` returns 1 when any STOP check fails, so a failed serving validation makes the runner exit 1 before `validate.py` runs. Propagation of a failing step's exit code was demonstrated in `docs/evidence/m5_step_failure_rollback_drill.txt`; the M6 drills above exercise the validator's exit code directly and do not run the full runner against a corrupted database.

## 8. Physical design and measured performance

The physical measurements were taken against the final scheduled SQLite database using read-only connections (`mode=ro`, `PRAGMA query_only=ON`). Each benchmark query had one warm-up execution followed by five measured executions; the table reports the median of the five measured times. The date range was 2025-10-12 through 2026-12-11.

### Storage and row counts

| Metric | Measured value |
|---|---:|
| SQLite file size | 7,458,955,264 bytes (6.947 GiB) |
| Page size | 4,096 bytes |
| Page count | 1,821,034 |
| Free pages | 0 |
| Non-free page bytes | 7,458,955,264 bytes (6.947 GiB) |
| `service_requests` / `service_requests_clean` | 4,647,889 each |
| `weather_observations` / `weather_observations_clean` | 50,525 each |
| `dim_date` | 426 |
| `dim_borough` | 6 |
| `fact_borough_day` | 2,556 |
| `fact_borough_hour` | 61,344 |

No WAL sidecar was present during measurement. The measured file size is the physical SQLite database size at that point in time, not an estimate of future disk consumption.

SQLite `dbstat` reported 4,900,052,992 bytes (approximately 4,673.05 MiB) for the `service_requests` table B-tree. This table-level figure is separate from its secondary and primary-key indexes.

### Observed ingestion growth and capacity projections

Scheduled M5 LOAD logs contained 16 positive insertion days. The median was 11,956 inserted source fact rows/day; the mean was 13,360.4; the observed minimum and maximum were 120 and 55,941. These figures sum `rows_added` for scheduled LOAD runs by run date; manual reloads and zero-insert days are excluded. They describe source-fact insertion volume, not a direct measurement of bytes written or serving rows added per day.

The largest source fact table, `service_requests`, contained 4,647,889 rows. Its 100x row-count target is 464,788,900 rows, requiring 460,141,011 additional rows. At the observed median insertion rate, this corresponds to approximately 38,488 positive-ingestion days (105.4 years). At the observed mean rate, it corresponds to approximately 34,441 days (94.3 years). These are arithmetic projections from the observed scheduled-ingestion sample, not forecasts of future growth. The displayed median rate (11,956 rows/day) is rounded: with 16 daily observations, the exact median is 11,955.5 rows/day (the mean of the 8th and 9th values), and the day/year projection uses that unrounded median.

The measured `service_requests` table B-tree occupied 4,900,052,992 bytes. A linear 100x extrapolation is approximately 490,005,299,200 bytes (456.4 GiB) for this table alone. It excludes indexes, other tables, and possible changes in row size or data distribution. A linear 100x extrapolation of the entire 6.947 GiB database file would be approximately 694.7 GiB; this is a whole-file scaling comparison, not a storage forecast.

The dense hourly serving grain adds 6 borough members x 24 local clock-hour buckets = 144 rows for each additional local date. At 61,344 current hourly rows, a 100x row-count target is 6,134,400 rows, reached after approximately 42,174 additional local dates (about 115.5 years at one new date per day). This is only a grain-based row-count capacity projection; it is not a retention forecast or a disk-growth estimate.

### Query benchmarks and query plans

The benchmark connection was read-only (`mode=ro`, `PRAGMA query_only=ON`). Each query had one warm-up execution followed by five measured executions; the table reports the median of the five measured times. The date range was 2025-10-12 through 2026-12-11.

| Query | Result rows | Median time (ms) | Relevant plan observations |
|---|---:|---:|---|
| Q1 Daily request volume by borough/date | 2,556 | 19.939 | Scan daily fact; dimension lookups by integer primary key; temporary B-trees for grouping and ordering. |
| Q2 Borough/local-clock-hour request profile | 144 | 70.558 | Scan hourly fact using its composite primary-key autoindex; date and borough lookups by integer primary key; temporary B-trees for grouping and ordering. |
| Q3 Weekday/weekend/holiday profile | 12 | 2.036 | Scan daily fact; date lookup by integer primary key; temporary B-trees for grouping and ordering. |
| Q4 Monthly request volume by borough | 90 | 2.347 | Scan daily fact; date and borough lookups by integer primary key; temporary B-trees for grouping and ordering. |
| Q5 Snow-coded weather-hour share vs `SNOW OR ICE` request share | 2,556 | 8.757 | Scan daily fact; date and borough lookups by integer primary key; temporary B-trees for grouping and ordering. |

`SCAN` denotes a table/index scan; `SEARCH ... USING INTEGER PRIMARY KEY` denotes a key lookup; `USE TEMP B-TREE` denotes temporary storage for grouping or ordering. Q2 is the slowest full-range query. The 100x Q2 figure is a linear order-of-magnitude illustration, not a benchmark result or performance prediction.

### Date-range index experiment

A candidate index on `fact_borough_day(date_key)` was tested on a temporary database copy using the Q1 query restricted to 2026-11-11 through 2026-12-10. This experiment predates the final scheduled ingestion and therefore reports the earlier 2,550-row daily-fact snapshot.

Before the index, the plan scanned the daily fact and used dimension primary-key lookups; the median of five measured executions was 0.743 ms. After creating `idx_m6_test_fact_day_date_key`, the planner searched `dim_date` using its covering local-date index and searched the fact using the candidate date-key index. The median was 0.242 ms for the same 180 result rows, a 67.4% reduction (0.501 ms absolute).

The candidate index occupied 36,864 bytes and took 0.048580 seconds to build. It was tested only on a temporary copy and was not added to production. The absolute saving was below one millisecond on the 2,550-row daily fact used in that experiment, while full-range analytical queries completed in a few milliseconds on the then-current snapshot. The production design therefore retains the primary-key/unique-constraint indexes without this additional date-key index.

The experiment source is `scripts/m6_scale_index_experiment.py`; the retained output is `docs/evidence/m6_index_scale_experiment.txt`. That output was generated by the earlier version of the script, before the project-root resolution and opt-in safety changes. The current script runs the temporary-copy index comparison with `python -u scripts/m6_scale_index_experiment.py`; the separate logical 100x source-table scan now requires the explicit `--run-logical-100x` option. The retained logical 100x query was attempted but did not complete, so no measured 100x execution time is claimed.

The measurement script `src/measure.py` is read-only and does not create indexes. Revisit the no-index decision if `fact_borough_day` approaches 255,600 rows (100x its current 2,556-row baseline), if short-window query latency becomes material, or if serving-table volumes grow substantially; benchmark query-time benefit against index build time and storage cost.

### The storage choice

SQLite fits the current data and workload. The database is a single 6.947 GiB file rebuilt by one nightly pipeline with one writer, and the serving layer is small (2,556 daily and 61,344 hourly rows). All five questions run in 2.036–70.558 ms (median of five runs) on a read-only connection, so no server or columnar engine is needed now. The file size is dominated by the core tables, not the serving layer: `service_requests` alone occupies 4,900,052,992 bytes. A linear 100x extrapolation gives about 456.4 GiB for that table alone (or about 694.7 GiB for the whole database file under the same simple assumption); these are scale comparisons, not storage forecasts. At the observed ingestion rate, the table-only size is far away (about 94–105 years), so the realistic trigger is a new question, for example analysis by complaint type, that scans the core table, not growth. For the serving layer, Q2 is the slowest question: it scans every hourly row (70.558 ms for 61,344 rows). The earlier pre-scheduled Q2 median was 35.365 ms, compared with 70.558 ms in the final measurement; the corresponding linear 100x comparisons are about 3.5–7.1 seconds. These are order-of-magnitude illustrations, not benchmark results or performance predictions. The final Q1 measurements also varied from 5.225 to 91.872 ms. The higher final medians occurred despite only 6 additional daily and 144 additional hourly fact rows, indicating substantial run-to-run/system-state variability. Cache effects are plausible but were not isolated experimentally. A synthetic 100x benchmark was attempted but did not complete, so no measured 100x time is claimed.

### Complete measurement output (verbatim)

The following is the complete stdout retained in `docs/evidence/m6_measurements.txt`, including all raw `EXPLAIN QUERY PLAN` rows and timing observations.

```text
M6 READ-ONLY MEASUREMENTS
Database: /home/seymanur/projects/nyc-311-weather-analysis/data/nyc311_weather.db

DATABASE PHYSICAL SIZE
  File: /home/seymanur/projects/nyc-311-weather-analysis/data/nyc311_weather.db
  File size: 7,458,955,264 bytes (6.947 GiB)
  SQLite page size: 4,096 bytes
  SQLite page count: 1,821,034
  Free pages: 0
  Allocated page bytes: 7,458,955,264 (6.947 GiB)
  Non-free page bytes: 7,458,955,264 (6.947 GiB)
  WAL sidecar: not present

TABLE ROW COUNTS
  service_requests: 4,647,889
  weather_observations: 50,525
  service_requests_clean: 4,647,889
  weather_observations_clean: 50,525
  dim_date: 426
  dim_borough: 6
  fact_borough_day: 2,556
  fact_borough_hour: 61,344

OBSERVED INGESTION GROWTH (scheduled M5 load runs)
  Positive scheduled-ingestion days: 16
  Median inserted source fact rows/day: 11,956
  Mean inserted source fact rows/day: 13,360.4
  Minimum / maximum: 120 / 55,941
  Definition: daily sum of LOAD rows_added for scheduled runs only;
              manual reloads and zero-insert days are excluded.

SOURCE-TABLE 100x PROJECTION
  At median rate (11,956/day): 38,488 days (~105.4 years)
  At mean rate (13,360/day): 34,441 days (~94.3 years)
  service_requests rows: 4,647,889; 100x target: 464,788,900; additional: 460,141,011
  dbstat table B-tree: 4,900,052,992 bytes
  Linear 100x extrapolation: 490,005,299,200 bytes (456.4 GiB)

SERVING-GRAIN GROWTH PROJECTION
  Current fact_borough_hour rows: 61,344
  Designed rows per additional local date: 144 (6 boroughs x 24 hours)
  100x current row-count target: 6,134,400
  Additional local dates to reach target: 42,174 (~115.5 years)
  This is a grain-based capacity projection, not a forecast of data retention or disk growth.

QUERY BENCHMARKS
  Date range: 2025-10-12 through 2026-12-11
  Connection mode: SQLite read-only; PRAGMA query_only=ON
  Secondary indexes created by this script: none

========================================================================================
Q1_daily_volume: Daily service-request volume by borough
========================================================================================
EXPLAIN QUERY PLAN
  id=9 parent=0 detail=SCAN f
  id=11 parent=0 detail=SEARCH b USING INTEGER PRIMARY KEY (rowid=?)
  id=14 parent=0 detail=SEARCH d USING INTEGER PRIMARY KEY (rowid=?)
  id=20 parent=0 detail=USE TEMP B-TREE FOR GROUP BY
  id=74 parent=0 detail=USE TEMP B-TREE FOR ORDER BY
Result rows: 2,556
Warm-up runs: 1 (excluded from timing)
Measured runs: 5
Measured times (ms): 91.872, 7.914, 19.939, 30.855, 5.225
Median (ms): 19.939

========================================================================================
Q2_local_hour_profile: Request volume by borough and New York local clock hour
========================================================================================
EXPLAIN QUERY PLAN
  id=10 parent=0 detail=SCAN f USING INDEX sqlite_autoindex_fact_borough_hour_1
  id=13 parent=0 detail=SEARCH d USING INTEGER PRIMARY KEY (rowid=?)
  id=19 parent=0 detail=SEARCH b USING INTEGER PRIMARY KEY (rowid=?)
  id=22 parent=0 detail=USE TEMP B-TREE FOR GROUP BY
  id=71 parent=0 detail=USE TEMP B-TREE FOR ORDER BY
Result rows: 144
Warm-up runs: 1 (excluded from timing)
Measured runs: 5
Measured times (ms): 97.740, 70.558, 70.460, 75.079, 59.899
Median (ms): 70.558

========================================================================================
Q3_weekday_holiday_profile: Request volume by weekday, weekend and holiday status
========================================================================================
EXPLAIN QUERY PLAN
  id=8 parent=0 detail=SCAN f
  id=10 parent=0 detail=SEARCH d USING INTEGER PRIMARY KEY (rowid=?)
  id=16 parent=0 detail=USE TEMP B-TREE FOR GROUP BY
  id=77 parent=0 detail=USE TEMP B-TREE FOR ORDER BY
Result rows: 12
Warm-up runs: 1 (excluded from timing)
Measured runs: 5
Measured times (ms): 2.282, 1.965, 2.036, 1.574, 2.871
Median (ms): 2.036

========================================================================================
Q4_monthly_volume: Monthly request volume by borough
========================================================================================
EXPLAIN QUERY PLAN
  id=9 parent=0 detail=SCAN f
  id=11 parent=0 detail=SEARCH b USING INTEGER PRIMARY KEY (rowid=?)
  id=14 parent=0 detail=SEARCH d USING INTEGER PRIMARY KEY (rowid=?)
  id=20 parent=0 detail=USE TEMP B-TREE FOR GROUP BY
  id=73 parent=0 detail=USE TEMP B-TREE FOR ORDER BY
Result rows: 90
Warm-up runs: 1 (excluded from timing)
Measured runs: 5
Measured times (ms): 2.347, 2.452, 2.237, 2.365, 2.001
Median (ms): 2.347

========================================================================================
Q5_snow_weather_vs_requests: Snow-coded weather-hour share versus SNOW OR ICE request share
========================================================================================
EXPLAIN QUERY PLAN
  id=9 parent=0 detail=SCAN f
  id=11 parent=0 detail=SEARCH b USING INTEGER PRIMARY KEY (rowid=?)
  id=14 parent=0 detail=SEARCH d USING INTEGER PRIMARY KEY (rowid=?)
  id=20 parent=0 detail=USE TEMP B-TREE FOR GROUP BY
  id=93 parent=0 detail=USE TEMP B-TREE FOR ORDER BY
Result rows: 2,556
Warm-up runs: 1 (excluded from timing)
Measured runs: 5
Measured times (ms): 8.757, 7.855, 9.177, 8.298, 13.718
Median (ms): 8.757

MEASUREMENTS COMPLETED
```

## 9. Why physical serving tables rather than views?

The serving facts are materialized tables rather than views because the cleaned request core has more than 4.6 million rows and the same borough/date/hour aggregations are reused by several analyses. Building the small aggregate facts once as part of the controlled pipeline gives stable, reusable measures and fast read queries. Transactional rebuilding keeps the materialized result synchronized with the cleaned source after each pipeline run. Views remain appropriate for ad hoc detail queries where a pre-aggregated serving grain is not needed.

## 10. Limitations and interpretation cautions

- The analysis is observational and borough-level. Weather/request co-movement does not demonstrate causation.
- Five representative borough weather points cannot describe block-level weather variation.
- `UNSPECIFIED` requests are retained in counts but cannot be linked to a representative borough weather point.
- Weather coverage is incomplete for some borough-day periods. Users should inspect validity and coverage columns before interpreting weather means or rates.
- The local-hour grain combines the two occurrences of a repeated autumn clock hour. The observation count preserves that two observations contributed, but the fact does not preserve separate DST-fold labels.
- Snow-coded weather hours and `SNOW OR ICE` complaint counts are different constructs: one describes weather-code observations and the other a complaint classification.
- The serving facts retain total request counts and a dedicated `SNOW OR ICE` measure, not a full complaint-type dimension. Analysis by other complaint types requires a future complaint-type serving dimension/fact extension or a query against the core tables.
- Wind direction is circular data and is stored using additive sine and cosine components plus a valid-observation count. Its circular mean is derived with `atan2`; for example, directions near 359° and 1° average near north. When the resultant vector is effectively zero, the mean direction is undefined.
- Holiday fields use the configured US federal holiday calendar; this is not a complete calendar of every NYC-specific closure or cultural observance.
- Type 1 dimensions are sufficient for current descriptive grouping. Historical borough boundary/name changes are not represented as effective-dated Type 2 versions.

The first structural change would be to add a `dim_complaint_type` dimension if complaint-type analysis becomes a recurring query requirement.
