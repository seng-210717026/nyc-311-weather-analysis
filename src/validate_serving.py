#!/usr/bin/env python3
"""Read-only M6 serving-layer validation for the NYC 311 weather project."""

from __future__ import annotations

import argparse
import math
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from db import DEFAULT_DB_PATH, connect  # noqa: E402

LOCAL_TZ = ZoneInfo("America/New_York")
UTC = timezone.utc
SNOW_CODES = {71, 73, 75, 77, 85, 86}
COVERAGE_COLUMNS = (
    "is_valid_temperature_day",
    "is_valid_relative_humidity_day",
    "is_valid_precipitation_day",
    "is_valid_precipitation_inclusive_day",
    "is_valid_weather_code_day",
    "is_valid_wind_speed_day",
    "is_valid_wind_direction_day",
    "is_valid_cloud_cover_day",
)


class ServingValidationError(RuntimeError):
    """Raised when a required serving-layer invariant cannot be evaluated."""


def parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"Expected timezone-aware UTC timestamp, got {value!r}")
    return parsed.astimezone(UTC)


def utc_text(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_day_bounds(day: date) -> tuple[str, str]:
    start_local = datetime.combine(day, time.min, tzinfo=LOCAL_TZ)
    end_local = datetime.combine(day + timedelta(days=1), time.min, tzinfo=LOCAL_TZ)
    return utc_text(start_local), utc_text(end_local)


def expected_local_hour_counts(day: date) -> Counter[int]:
    """Return the number of real UTC-hour instants belonging to each wall hour."""
    start_local = datetime.combine(day, time.min, tzinfo=LOCAL_TZ)
    end_local = datetime.combine(day + timedelta(days=1), time.min, tzinfo=LOCAL_TZ)
    cursor = start_local.astimezone(UTC)
    end_utc = end_local.astimezone(UTC)
    counts: Counter[int] = Counter()
    while cursor < end_utc:
        counts[cursor.astimezone(LOCAL_TZ).hour] += 1
        cursor += timedelta(hours=1)
    return counts


def table_names(con) -> set[str]:
    return {
        row[0]
        for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }


def require_tables(con) -> None:
    required = {
        "service_requests_clean",
        "weather_observations_clean",
        "weather_locations",
        "complaint_types",
        "dim_date",
        "dim_borough",
        "fact_borough_day",
        "fact_borough_hour",
    }
    missing = sorted(required - table_names(con))
    if missing:
        raise ServingValidationError(
            "Missing required table(s): " + ", ".join(missing)
        )


def request_groups(con, hourly: bool) -> dict[tuple, tuple[int, int]]:
    if hourly:
        sql = """
            SELECT borough_id, created_local_date, created_local_hour,
                   COUNT(*) AS request_count,
                   SUM(CASE WHEN complaint_type_id = ? THEN 1 ELSE 0 END)
                       AS snow_ice_request_count
            FROM service_requests_clean
            GROUP BY borough_id, created_local_date, created_local_hour
        """
    else:
        sql = """
            SELECT borough_id, created_local_date,
                   COUNT(*) AS request_count,
                   SUM(CASE WHEN complaint_type_id = ? THEN 1 ELSE 0 END)
                       AS snow_ice_request_count
            FROM service_requests_clean
            GROUP BY borough_id, created_local_date
        """

    snow_rows = con.execute("""
        SELECT complaint_type_id
        FROM complaint_types
        WHERE UPPER(TRIM(complaint_type)) = 'SNOW OR ICE'
    """).fetchall()
    if len(snow_rows) != 1:
        raise ServingValidationError(
            "Expected exactly one canonical SNOW OR ICE complaint type; "
            f"found {len(snow_rows)}."
        )

    result = {}
    for row in con.execute(sql, (int(snow_rows[0][0]),)):
        key = (int(row[0]), str(row[1]))
        if hourly:
            key += (int(row[2]),)
            values = (int(row[3]), int(row[4] or 0))
        else:
            values = (int(row[2]), int(row[3] or 0))
        result[key] = values
    return result


def serving_request_groups(con, hourly: bool) -> dict[tuple, tuple[int, int]]:
    if hourly:
        sql = """
            SELECT b.borough_id, d.local_date, f.local_hour,
                   f.request_count, f.snow_ice_request_count
            FROM fact_borough_hour f
            JOIN dim_borough b USING (borough_key)
            JOIN dim_date d USING (date_key)
        """
    else:
        sql = """
            SELECT b.borough_id, d.local_date,
                   f.request_count, f.snow_ice_request_count
            FROM fact_borough_day f
            JOIN dim_borough b USING (borough_key)
            JOIN dim_date d USING (date_key)
        """

    result = {}
    for row in con.execute(sql):
        key = (int(row[0]), str(row[1]))
        if hourly:
            key += (int(row[2]),)
            values = (int(row[3]), int(row[4]))
        else:
            values = (int(row[2]), int(row[3]))
        result[key] = values
    return result


def compare_group_maps(core: dict, serving: dict) -> tuple[int, list]:
    """Compare populated core groups with the serving grid, including zero buckets.

    The serving facts are deliberately dense: they contain a row for every
    borough/date and every borough/date/local-hour combination. Core GROUP BY
    queries are sparse and return no row when a bucket has zero requests or
    observations. Treat an absent sparse-core group as (0, 0), while still
    flagging any missing serving group for which the core has non-zero facts.
    """
    sample_value = next(iter(core.values()), None)
    if sample_value is None:
        sample_value = next(iter(serving.values()), None)

    if isinstance(sample_value, tuple):
        zero_value = tuple(0 for _ in sample_value)
    elif isinstance(sample_value, (int, float)):
        zero_value = 0
    else:
        zero_value = (0, 0)

    keys = set(core) | set(serving)
    mismatches = []

    for key in sorted(keys):
        core_value = core.get(key, zero_value)
        serving_value = serving.get(key, zero_value)
        if core_value != serving_value:
            mismatches.append((key, core_value, serving_value))

    return len(mismatches), mismatches[:5]


def weather_groups_from_core(con) -> tuple[dict, dict]:
    daily: Counter = Counter()
    hourly: Counter = Counter()
    sql = """
        SELECT wl.borough_id, w.observed_at_utc
        FROM weather_observations_clean w
        JOIN weather_locations wl
          ON wl.weather_location_id = w.weather_location_id
        ORDER BY wl.borough_id, w.observed_at_utc
    """
    row_count = 0
    for row in con.execute(sql):
        borough_id = int(row[0])
        local_dt = parse_utc(str(row[1])).astimezone(LOCAL_TZ)
        day_text = local_dt.date().isoformat()
        daily[(borough_id, day_text)] += 1
        hourly[(borough_id, day_text, local_dt.hour)] += 1
        row_count += 1
    return dict(daily), dict(hourly), row_count


def weather_groups_from_serving(con, hourly: bool) -> dict:
    if hourly:
        sql = """
            SELECT b.borough_id, d.local_date, f.local_hour,
                   f.observed_weather_observations
            FROM fact_borough_hour f
            JOIN dim_borough b USING (borough_key)
            JOIN dim_date d USING (date_key)
            WHERE f.observed_weather_observations > 0
        """
        return {
            (int(r[0]), str(r[1]), int(r[2])): int(r[3])
            for r in con.execute(sql)
        }

    sql = """
        SELECT b.borough_id, d.local_date, f.observed_weather_hours
        FROM fact_borough_day f
        JOIN dim_borough b USING (borough_key)
        JOIN dim_date d USING (date_key)
        WHERE f.observed_weather_hours > 0
    """
    return {
        (int(r[0]), str(r[1])): int(r[2])
        for r in con.execute(sql)
    }


def check_request_reconciliation(con) -> tuple[bool, str]:
    core_total = int(con.execute(
        "SELECT COUNT(*) FROM service_requests_clean"
    ).fetchone()[0])
    daily_total = int(con.execute(
        "SELECT COALESCE(SUM(request_count), 0) FROM fact_borough_day"
    ).fetchone()[0])
    hourly_total = int(con.execute(
        "SELECT COALESCE(SUM(request_count), 0) FROM fact_borough_hour"
    ).fetchone()[0])
    ok = core_total == daily_total == hourly_total
    return ok, (
        f"core={core_total:,}; daily={daily_total:,}; hourly={hourly_total:,}"
    )


def check_request_once(con) -> tuple[bool, str]:
    core_daily = request_groups(con, hourly=False)
    fact_daily = serving_request_groups(con, hourly=False)
    daily_n, daily_examples = compare_group_maps(core_daily, fact_daily)

    core_hourly = request_groups(con, hourly=True)
    fact_hourly = serving_request_groups(con, hourly=True)
    hourly_n, hourly_examples = compare_group_maps(core_hourly, fact_hourly)

    ok = daily_n == 0 and hourly_n == 0
    return ok, (
        f"daily bucket mismatches={daily_n}; hourly bucket mismatches={hourly_n}; "
        f"examples={(daily_examples or hourly_examples)!r}"
    )


def check_weather_reconciliation(con) -> tuple[bool, str]:
    core_daily, core_hourly, core_total = weather_groups_from_core(con)
    fact_daily = weather_groups_from_serving(con, hourly=False)
    fact_hourly = weather_groups_from_serving(con, hourly=True)
    fact_daily_total = int(con.execute(
        "SELECT COALESCE(SUM(observed_weather_hours), 0) FROM fact_borough_day"
    ).fetchone()[0])
    fact_hourly_total = int(con.execute(
        "SELECT COALESCE(SUM(observed_weather_observations), 0) FROM fact_borough_hour"
    ).fetchone()[0])
    daily_n, daily_examples = compare_group_maps(core_daily, fact_daily)
    hourly_n, hourly_examples = compare_group_maps(core_hourly, fact_hourly)

    ok = (
        core_total == fact_daily_total == fact_hourly_total
        and daily_n == 0 and hourly_n == 0
    )
    return ok, (
        f"core={core_total:,}; daily={fact_daily_total:,}; "
        f"hourly={fact_hourly_total:,}; daily bucket mismatches={daily_n}; "
        f"hourly bucket mismatches={hourly_n}; "
        f"examples={(daily_examples or hourly_examples)!r}"
    )


def check_dimension_coverage(con) -> tuple[bool, str]:
    missing_fact_day = int(con.execute("""
        SELECT COUNT(*)
        FROM fact_borough_day f
        LEFT JOIN dim_borough b ON b.borough_key = f.borough_key
        LEFT JOIN dim_date d ON d.date_key = f.date_key
        WHERE b.borough_key IS NULL OR d.date_key IS NULL
    """).fetchone()[0])
    missing_fact_hour = int(con.execute("""
        SELECT COUNT(*)
        FROM fact_borough_hour f
        LEFT JOIN dim_borough b ON b.borough_key = f.borough_key
        LEFT JOIN dim_date d ON d.date_key = f.date_key
        WHERE b.borough_key IS NULL OR d.date_key IS NULL
    """).fetchone()[0])
    missing_request_dimension = int(con.execute("""
        SELECT COUNT(*)
        FROM service_requests_clean r
        LEFT JOIN dim_borough b ON b.borough_id = r.borough_id
        LEFT JOIN dim_date d ON d.local_date = r.created_local_date
        WHERE b.borough_key IS NULL OR d.date_key IS NULL
    """).fetchone()[0])

    missing_weather_location = int(con.execute("""
        SELECT COUNT(*)
        FROM weather_observations_clean w
        LEFT JOIN weather_locations wl
          ON wl.weather_location_id = w.weather_location_id
        LEFT JOIN dim_borough b ON b.borough_id = wl.borough_id
        WHERE wl.weather_location_id IS NULL OR b.borough_key IS NULL
    """).fetchone()[0])

    ok = not any((missing_fact_day, missing_fact_hour,
                  missing_request_dimension, missing_weather_location))
    return ok, (
        f"fact day missing dimensions={missing_fact_day}; "
        f"fact hour missing dimensions={missing_fact_hour}; "
        f"core requests missing borough/date dimension={missing_request_dimension}; "
        f"core weather missing location/borough dimension={missing_weather_location}"
    )


def check_date_dimension(con) -> tuple[bool, str]:
    row = con.execute("""
        SELECT COUNT(*), MIN(local_date), MAX(local_date)
        FROM dim_date
    """).fetchone()
    count, first_day, last_day = int(row[0]), row[1], row[2]
    if not first_day or not last_day:
        return False, f"rows={count}; date range is empty"

    expected = (date.fromisoformat(last_day) - date.fromisoformat(first_day)).days + 1
    duplicate_keys = int(con.execute("""
        SELECT COUNT(*) FROM (
            SELECT local_date FROM dim_date GROUP BY local_date HAVING COUNT(*) != 1
        )
    """).fetchone()[0])
    ok = count == expected and duplicate_keys == 0
    return ok, (
        f"rows={count}; expected contiguous dates={expected}; "
        f"range={first_day}..{last_day}; duplicate local dates={duplicate_keys}"
    )


def check_additive_parts(con) -> tuple[bool, str]:
    sample = con.execute("""
        SELECT b.borough_id, b.borough_name, d.local_date,
               f.temperature_sum, f.temperature_count
        FROM fact_borough_day f
        JOIN dim_borough b USING (borough_key)
        JOIN dim_date d USING (date_key)
        WHERE f.temperature_count > 0
        ORDER BY d.local_date, b.borough_id
        LIMIT 1
    """).fetchone()
    if sample is None:
        return False, "No borough-day has valid temperature observations."

    borough_id = int(sample[0])
    borough_name = str(sample[1])
    local_day = date.fromisoformat(str(sample[2]))
    start_utc, end_utc = local_day_bounds(local_day)

    core = con.execute("""
        SELECT SUM(w.temperature_2m_c), COUNT(w.temperature_2m_c),
               AVG(w.temperature_2m_c)
        FROM weather_observations_clean w
        JOIN weather_locations wl
          ON wl.weather_location_id = w.weather_location_id
        WHERE wl.borough_id = ?
          AND w.observed_at_utc >= ? AND w.observed_at_utc < ?
          AND w.temperature_2m_c_flag = 'ok'
          AND w.temperature_2m_c IS NOT NULL
    """, (borough_id, start_utc, end_utc)).fetchone()

    core_sum = float(core[0] or 0.0)
    core_count = int(core[1] or 0)
    core_mean = float(core[2]) if core[2] is not None else None
    serving_sum = float(sample[3])
    serving_count = int(sample[4])
    serving_mean = serving_sum / serving_count if serving_count else None

    ok = (
        core_count == serving_count
        and math.isclose(core_sum, serving_sum, rel_tol=1e-12, abs_tol=1e-8)
        and core_mean is not None and serving_mean is not None
        and math.isclose(core_mean, serving_mean, rel_tol=1e-12, abs_tol=1e-10)
    )
    return ok, (
        f"sample={borough_name} {local_day.isoformat()}; "
        f"core sum/count/mean={core_sum:.12g}/{core_count}/{core_mean}; "
        f"serving sum/count/mean={serving_sum:.12g}/{serving_count}/{serving_mean}"
    )



def check_wind_direction_parts(con) -> tuple[bool, str]:
    """Verify circular wind-direction components against cleaned observations."""
    sample = con.execute("""
        SELECT b.borough_id, b.borough_name, d.local_date,
               f.wind_direction_sin_sum,
               f.wind_direction_cos_sum,
               f.wind_direction_count
        FROM fact_borough_day f
        JOIN dim_borough b USING (borough_key)
        JOIN dim_date d USING (date_key)
        WHERE f.wind_direction_count > 0
        ORDER BY d.local_date, b.borough_id
        LIMIT 1
    """).fetchone()

    if sample is None:
        return False, "No borough-day has valid wind-direction observations."

    borough_id = int(sample[0])
    borough_name = str(sample[1])
    local_day = date.fromisoformat(str(sample[2]))
    start_utc, end_utc = local_day_bounds(local_day)

    core_rows = con.execute("""
        SELECT w.wind_direction_10m_degrees
        FROM weather_observations_clean w
        JOIN weather_locations wl
          ON wl.weather_location_id = w.weather_location_id
        WHERE wl.borough_id = ?
          AND w.observed_at_utc >= ? AND w.observed_at_utc < ?
          AND w.wind_direction_10m_degrees_flag = 'ok'
          AND w.wind_direction_10m_degrees IS NOT NULL
        ORDER BY w.observed_at_utc
    """, (borough_id, start_utc, end_utc)).fetchall()

    core_sin = 0.0
    core_cos = 0.0

    for row in core_rows:
        angle = math.radians(float(row[0]) % 360.0)
        core_sin += math.sin(angle)
        core_cos += math.cos(angle)

    core_count = len(core_rows)
    serving_sin = float(sample[3])
    serving_cos = float(sample[4])
    serving_count = int(sample[5])

    ok = (
        core_count == serving_count
        and math.isclose(
            core_sin, serving_sin, rel_tol=1e-12, abs_tol=1e-10
        )
        and math.isclose(
            core_cos, serving_cos, rel_tol=1e-12, abs_tol=1e-10
        )
    )

    def circular_mean(sin_sum: float, cos_sum: float):
        if math.hypot(sin_sum, cos_sum) <= 1e-12:
            return None
        mean = math.degrees(math.atan2(sin_sum, cos_sum)) % 360.0
        if math.isclose(mean, 0.0, abs_tol=1e-10) or math.isclose(
            mean, 360.0, abs_tol=1e-10
        ):
            return 0.0
        return mean

    core_mean = circular_mean(core_sin, core_cos)
    serving_mean = circular_mean(serving_sin, serving_cos)

    def format_mean(value):
        return "undefined" if value is None else f"{value:.6f} degrees"

    return ok, (
        f"sample={borough_name} {local_day.isoformat()}; "
        f"core sin/cos/count={core_sin:.12g}/{core_cos:.12g}/{core_count}; "
        f"serving sin/cos/count="
        f"{serving_sin:.12g}/{serving_cos:.12g}/{serving_count}; "
        f"circular mean core/serving="
        f"{format_mean(core_mean)}/{format_mean(serving_mean)}"
    )


def check_foreign_keys(con) -> tuple[bool, str]:
    errors = con.execute("PRAGMA foreign_key_check").fetchall()
    return not errors, (
        "PRAGMA foreign_key_check returned zero rows"
        if not errors else f"{len(errors)} violation(s); examples={errors[:5]}"
    )


def print_coverage_warnings(con) -> int:
    total = int(con.execute("SELECT COUNT(*) FROM fact_borough_day").fetchone()[0])
    print("\nCOVERAGE (WARN; not a STOP condition)")
    print(f"  borough-day periods={total:,}")
    for column in COVERAGE_COLUMNS:
        # `column` is an SQL identifier from the fixed COVERAGE_COLUMNS allow-list,
        # not a data value; the only interpolated identifier is this known column.
        invalid = int(con.execute(
            f"SELECT COUNT(*) FROM fact_borough_day WHERE {column} = 0"
        ).fetchone()[0])
        print(f"  {column}: invalid periods={invalid:,}")

    no_weather_boroughs = int(con.execute("""
        SELECT COUNT(*)
        FROM dim_borough b
        WHERE NOT EXISTS (
            SELECT 1 FROM weather_locations wl WHERE wl.borough_id = b.borough_id
        )
    """).fetchone()[0])
    no_weather_periods = int(con.execute("""
        SELECT COUNT(*)
        FROM fact_borough_day f
        JOIN dim_borough b USING (borough_key)
        WHERE f.expected_weather_hours = 0
    """).fetchone()[0])
    print(f"  boroughs without representative weather location={no_weather_boroughs}")
    print(f"  borough-day periods without expected weather coverage={no_weather_periods:,}")
    return total


def run_validation(db_path: Path) -> int:
    if not db_path.is_file():
        print(f"SERVING VALIDATION ERROR: database not found: {db_path}", file=sys.stderr)
        return 2

    con = connect(db_path, readonly=True)
    try:
        con.execute("PRAGMA query_only = ON")
        require_tables(con)
        print("M6 SERVING VALIDATION")
        print(f"Database: {db_path}")
        print("-" * 78)

        checks = (
            ("STOP", "Request reconciliation", check_request_reconciliation),
            ("STOP", "Each request contributes exactly once at each serving grain", check_request_once),
            ("STOP", "Weather reconciliation and local-time bucket uniqueness", check_weather_reconciliation),
            ("STOP", "No fact or core record lacks a dimension/location row", check_dimension_coverage),
            ("STOP", "Date dimension is unique and contiguous", check_date_dimension),
            ("STOP", "Additive parts reproduce a core weather mean", check_additive_parts),
            ("STOP", "Circular wind-direction components reconcile to clean core", check_wind_direction_parts),
            ("STOP", "Foreign-key integrity", check_foreign_keys),
        )

        failures = 0
        for level, label, checker in checks:
            try:
                ok, detail = checker(con)
            except Exception as exc:  # report a failed check rather than hiding context
                ok = False
                detail = f"check raised {type(exc).__name__}: {exc}"
            status = "PASS" if ok else "STOP"
            print(f"[{status}] {label}: {detail}")
            if not ok:
                failures += 1

        print_coverage_warnings(con)
        print("-" * 78)
        if failures:
            print(f"SERVING VALIDATION FAILED: {failures} STOP check(s) failed.")
            return 1

        print("SERVING VALIDATION PASSED: all STOP checks passed.")
        return 0
    finally:
        con.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only M6 serving-layer validation."
    )
    parser.add_argument(
        "--db", type=Path, default=DEFAULT_DB_PATH,
        help="SQLite database path (defaults to data/nyc311_weather.db).",
    )
    args = parser.parse_args(argv)
    db_path = args.db.expanduser()
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path
    return run_validation(db_path.resolve())


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(
            f"SERVING VALIDATION ERROR: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        raise SystemExit(1)
