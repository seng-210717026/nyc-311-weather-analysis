#!/usr/bin/env python3
"""Build the M6 serving layer from the M3 cleaned tables.

The build is deterministic for a fixed core database. All serving DDL and
inserts run in one transaction, so a failed rebuild restores the previous
serving layer.
"""

from __future__ import annotations

import argparse
import math
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from db import DEFAULT_DB_PATH, connect

TIMEZONE_NAME = "America/New_York"
LOCAL_TZ = ZoneInfo(TIMEZONE_NAME)
UTC = timezone.utc
COVERAGE_THRESHOLD = 0.90
SNOW_CODES = {71, 73, 75, 77, 85, 86}

# Type 1 calendar attributes are generated from the U.S. federal holiday
# calendar. These are calendar indicators, not a claim about NYC agency hours.
WEEKDAY_NAMES = (
    "Monday", "Tuesday", "Wednesday", "Thursday",
    "Friday", "Saturday", "Sunday",
)


def observed_date(day: date) -> date:
    """Return the weekday on which a fixed-date federal holiday is observed."""
    if day.weekday() == 5:  # Saturday -> Friday
        return day - timedelta(days=1)
    if day.weekday() == 6:  # Sunday -> Monday
        return day + timedelta(days=1)
    return day


def nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (n - 1))


def last_weekday(year: int, month: int, weekday: int) -> date:
    if month == 12:
        next_month = date(year + 1, 1, 1)
    else:
        next_month = date(year, month + 1, 1)
    last = next_month - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def federal_holidays(start_day: date, end_day: date) -> dict[str, str]:
    """Return observed U.S. federal holidays inside the requested date range."""
    result: dict[str, str] = {}
    for year in range(start_day.year - 1, end_day.year + 2):
        fixed = (
            (date(year, 1, 1), "New Year's Day"),
            (date(year, 6, 19), "Juneteenth National Independence Day"),
            (date(year, 7, 4), "Independence Day"),
            (date(year, 11, 11), "Veterans Day"),
            (date(year, 12, 25), "Christmas Day"),
        )
        holidays = [(observed_date(day), name) for day, name in fixed]
        holidays.extend([
            (nth_weekday(year, 1, 0, 3), "Birthday of Martin Luther King, Jr."),
            (nth_weekday(year, 2, 0, 3), "Washington's Birthday"),
            (last_weekday(year, 5, 0), "Memorial Day"),
            (nth_weekday(year, 9, 0, 1), "Labor Day"),
            (nth_weekday(year, 10, 0, 2), "Columbus Day"),
            (nth_weekday(year, 11, 3, 4), "Thanksgiving Day"),
        ])
        for holiday_day, name in holidays:
            if start_day <= holiday_day <= end_day:
                result[holiday_day.isoformat()] = name
    return result


def parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"Expected a timezone-aware UTC timestamp, got {value!r}")
    return parsed.astimezone(UTC)


def expected_local_hour_counts(day: date) -> Counter[int]:
    """Count real UTC-hour instants by New York wall-clock hour for one date.

    A spring-forward local hour has an expected count of zero. The repeated
    fall-back hour has an expected count of two.
    """
    local_start = datetime.combine(day, time.min, tzinfo=LOCAL_TZ)
    local_end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=LOCAL_TZ)
    cursor = local_start.astimezone(UTC)
    end_utc = local_end.astimezone(UTC)
    counts: Counter[int] = Counter()
    while cursor < end_utc:
        counts[cursor.astimezone(LOCAL_TZ).hour] += 1
        cursor += timedelta(hours=1)
    return counts


def direction_components(degrees: float) -> tuple[float, float]:
    """Return additive sine/cosine components for a compass direction."""
    angle = math.radians(float(degrees) % 360.0)
    return math.sin(angle), math.cos(angle)


def empty_weather_stats() -> dict[str, float | int]:
    return {
        "observed": 0,
        "temperature_sum": 0.0,
        "temperature_count": 0,
        "relative_humidity_sum": 0.0,
        "relative_humidity_count": 0,
        "precipitation_ok_sum": 0.0,
        "precipitation_ok_count": 0,
        "precipitation_inclusive_sum": 0.0,
        "precipitation_inclusive_count": 0,
        "weather_code_ok_count": 0,
        "snow_coded_hours": 0,
        "wind_speed_ok_sum": 0.0,
        "wind_speed_ok_count": 0,
        "wind_direction_sin_sum": 0.0,
        "wind_direction_cos_sum": 0.0,
        "wind_direction_count": 0,
        "cloud_cover_ok_sum": 0.0,
        "cloud_cover_ok_count": 0,
    }


def add_value(stats: dict, value_name: str, count_name: str, value) -> None:
    if value is not None:
        stats[value_name] += float(value)
        stats[count_name] += 1


def update_weather_stats(stats: dict, row: sqlite3.Row) -> None:
    """Apply variable-specific quality rules to one cleaned weather row."""
    stats["observed"] += 1

    if row["temperature_2m_c_flag"] == "ok":
        add_value(stats, "temperature_sum", "temperature_count", row["temperature_2m_c"])

    if row["relative_humidity_2m_pct_flag"] == "ok":
        add_value(
            stats, "relative_humidity_sum", "relative_humidity_count",
            row["relative_humidity_2m_pct"],
        )

    precip = row["precipitation_mm"]
    precip_flag = row["precipitation_mm_flag"]
    if precip_flag == "ok":
        add_value(stats, "precipitation_ok_sum", "precipitation_ok_count", precip)
    if precip_flag in ("ok", "unusual_high"):
        add_value(
            stats, "precipitation_inclusive_sum",
            "precipitation_inclusive_count", precip,
        )

    code = row["weather_code"]
    if row["weather_code_flag"] == "ok" and code is not None:
        stats["weather_code_ok_count"] += 1
        if int(code) in SNOW_CODES:
            stats["snow_coded_hours"] += 1

    if row["wind_speed_10m_kmh_flag"] == "ok":
        add_value(stats, "wind_speed_ok_sum", "wind_speed_ok_count", row["wind_speed_10m_kmh"])

    if row["wind_direction_10m_degrees_flag"] == "ok":
        direction = row["wind_direction_10m_degrees"]
        if direction is not None:
            direction_sin, direction_cos = direction_components(direction)
            stats["wind_direction_sin_sum"] += direction_sin
            stats["wind_direction_cos_sum"] += direction_cos
            stats["wind_direction_count"] += 1

    if row["cloud_cover_pct_flag"] == "ok":
        add_value(stats, "cloud_cover_ok_sum", "cloud_cover_ok_count", row["cloud_cover_pct"])


def is_valid_coverage(valid_count: int, expected_count: int) -> int:
    if expected_count <= 0:
        return 0
    return int(valid_count / expected_count >= COVERAGE_THRESHOLD)


DAILY_COLUMNS = (
    "borough_key", "date_key", "request_count", "snow_ice_request_count",
    "expected_weather_hours", "observed_weather_hours",
    "temperature_sum", "temperature_count",
    "relative_humidity_sum", "relative_humidity_count",
    "precipitation_ok_sum", "precipitation_ok_count",
    "precipitation_inclusive_sum", "precipitation_inclusive_count",
    "weather_code_ok_count", "snow_coded_hours",
    "wind_speed_ok_sum", "wind_speed_ok_count",
    "wind_direction_sin_sum", "wind_direction_cos_sum", "wind_direction_count",
    "cloud_cover_ok_sum", "cloud_cover_ok_count",
    "is_valid_temperature_day", "is_valid_relative_humidity_day",
    "is_valid_precipitation_day", "is_valid_precipitation_inclusive_day",
    "is_valid_weather_code_day", "is_valid_wind_speed_day",
    "is_valid_wind_direction_day", "is_valid_cloud_cover_day",
)

HOURLY_COLUMNS = (
    "borough_key", "date_key", "local_hour", "request_count",
    "snow_ice_request_count", "expected_weather_observations",
    "observed_weather_observations",
    "temperature_sum", "temperature_count",
    "relative_humidity_sum", "relative_humidity_count",
    "precipitation_ok_sum", "precipitation_ok_count",
    "precipitation_inclusive_sum", "precipitation_inclusive_count",
    "weather_code_ok_count", "snow_coded_hours",
    "wind_speed_ok_sum", "wind_speed_ok_count",
    "wind_direction_sin_sum", "wind_direction_cos_sum", "wind_direction_count",
    "cloud_cover_ok_sum", "cloud_cover_ok_count",
)


def insert_many(
    con: sqlite3.Connection,
    table: str,
    columns: tuple[str, ...],
    rows: list[tuple],
) -> None:
    if not rows:
        return
    allowed_columns = {
        "fact_borough_day": DAILY_COLUMNS,
        "fact_borough_hour": HOURLY_COLUMNS,
    }
    if table not in allowed_columns or columns != allowed_columns[table]:
        raise ValueError("Unexpected serving table or column identifier set.")

    column_sql = ", ".join(columns)
    placeholders = ", ".join("?" for _ in columns)
    # SQL identifiers come only from this fixed allow-list, not from data values.
    # Row values remain bound separately through SQLite placeholders.
    sql = f"INSERT INTO {table} ({column_sql}) VALUES ({placeholders})"
    con.executemany(sql, rows)


def create_serving_schema(con: sqlite3.Connection) -> None:
    """Drop and recreate all M6 serving objects inside the caller's transaction."""
    # Drop dependent fact tables before their dimensions.
    con.execute("DROP TABLE IF EXISTS fact_borough_hour")
    con.execute("DROP TABLE IF EXISTS fact_borough_day")
    con.execute("DROP TABLE IF EXISTS dim_date")
    con.execute("DROP TABLE IF EXISTS dim_borough")

    con.execute("""
        -- Grain: one row per borough natural key; descriptive attributes use Type 1.
        CREATE TABLE dim_borough (
            borough_key INTEGER PRIMARY KEY,
            borough_id INTEGER NOT NULL UNIQUE,
            borough_name TEXT NOT NULL UNIQUE
        ) STRICT
    """)

    con.execute("""
        -- Grain: one row per New York local calendar date.
        CREATE TABLE dim_date (
            date_key INTEGER PRIMARY KEY,
            local_date TEXT NOT NULL UNIQUE,
            year INTEGER NOT NULL,
            month INTEGER NOT NULL,
            day INTEGER NOT NULL,
            weekday TEXT NOT NULL,
            is_weekend INTEGER NOT NULL CHECK (is_weekend IN (0, 1)),
            is_holiday INTEGER NOT NULL CHECK (is_holiday IN (0, 1)),
            holiday_name TEXT,
            is_working_day INTEGER NOT NULL CHECK (is_working_day IN (0, 1))
        ) STRICT
    """)

    con.execute("""
        -- Grain: one row per borough per New York local calendar date.
        CREATE TABLE fact_borough_day (
            borough_key INTEGER NOT NULL REFERENCES dim_borough(borough_key),
            date_key INTEGER NOT NULL REFERENCES dim_date(date_key),
            request_count INTEGER NOT NULL CHECK (request_count >= 0),
            snow_ice_request_count INTEGER NOT NULL CHECK (
                snow_ice_request_count >= 0 AND snow_ice_request_count <= request_count
            ),
            expected_weather_hours INTEGER NOT NULL CHECK (expected_weather_hours >= 0),
            observed_weather_hours INTEGER NOT NULL CHECK (observed_weather_hours >= 0),
            temperature_sum REAL NOT NULL,
            temperature_count INTEGER NOT NULL CHECK (temperature_count >= 0),
            relative_humidity_sum REAL NOT NULL,
            relative_humidity_count INTEGER NOT NULL CHECK (relative_humidity_count >= 0),
            precipitation_ok_sum REAL NOT NULL,
            precipitation_ok_count INTEGER NOT NULL CHECK (precipitation_ok_count >= 0),
            precipitation_inclusive_sum REAL NOT NULL,
            precipitation_inclusive_count INTEGER NOT NULL CHECK (precipitation_inclusive_count >= 0),
            weather_code_ok_count INTEGER NOT NULL CHECK (weather_code_ok_count >= 0),
            snow_coded_hours INTEGER NOT NULL CHECK (snow_coded_hours >= 0),
            wind_speed_ok_sum REAL NOT NULL,
            wind_speed_ok_count INTEGER NOT NULL CHECK (wind_speed_ok_count >= 0),
            wind_direction_sin_sum REAL NOT NULL,
            wind_direction_cos_sum REAL NOT NULL,
            wind_direction_count INTEGER NOT NULL CHECK (wind_direction_count >= 0),
            cloud_cover_ok_sum REAL NOT NULL,
            cloud_cover_ok_count INTEGER NOT NULL CHECK (cloud_cover_ok_count >= 0),
            is_valid_temperature_day INTEGER NOT NULL CHECK (is_valid_temperature_day IN (0, 1)),
            is_valid_relative_humidity_day INTEGER NOT NULL CHECK (is_valid_relative_humidity_day IN (0, 1)),
            is_valid_precipitation_day INTEGER NOT NULL CHECK (is_valid_precipitation_day IN (0, 1)),
            is_valid_precipitation_inclusive_day INTEGER NOT NULL CHECK (is_valid_precipitation_inclusive_day IN (0, 1)),
            is_valid_weather_code_day INTEGER NOT NULL CHECK (is_valid_weather_code_day IN (0, 1)),
            is_valid_wind_speed_day INTEGER NOT NULL CHECK (is_valid_wind_speed_day IN (0, 1)),
            is_valid_wind_direction_day INTEGER NOT NULL CHECK (is_valid_wind_direction_day IN (0, 1)),
            is_valid_cloud_cover_day INTEGER NOT NULL CHECK (is_valid_cloud_cover_day IN (0, 1)),
            PRIMARY KEY (borough_key, date_key)
        ) STRICT
    """)

    con.execute("""
        -- Grain: one row per borough per New York local date per local clock hour.
        -- Repeated fall-back hours share a row; their observation count can be two.
        -- The nonexistent spring-forward hour has an expected count of zero.
        CREATE TABLE fact_borough_hour (
            borough_key INTEGER NOT NULL REFERENCES dim_borough(borough_key),
            date_key INTEGER NOT NULL REFERENCES dim_date(date_key),
            local_hour INTEGER NOT NULL CHECK (local_hour BETWEEN 0 AND 23),
            request_count INTEGER NOT NULL CHECK (request_count >= 0),
            snow_ice_request_count INTEGER NOT NULL CHECK (
                snow_ice_request_count >= 0 AND snow_ice_request_count <= request_count
            ),
            expected_weather_observations INTEGER NOT NULL CHECK (expected_weather_observations >= 0),
            observed_weather_observations INTEGER NOT NULL CHECK (observed_weather_observations >= 0),
            temperature_sum REAL NOT NULL,
            temperature_count INTEGER NOT NULL CHECK (temperature_count >= 0),
            relative_humidity_sum REAL NOT NULL,
            relative_humidity_count INTEGER NOT NULL CHECK (relative_humidity_count >= 0),
            precipitation_ok_sum REAL NOT NULL,
            precipitation_ok_count INTEGER NOT NULL CHECK (precipitation_ok_count >= 0),
            precipitation_inclusive_sum REAL NOT NULL,
            precipitation_inclusive_count INTEGER NOT NULL CHECK (precipitation_inclusive_count >= 0),
            weather_code_ok_count INTEGER NOT NULL CHECK (weather_code_ok_count >= 0),
            snow_coded_hours INTEGER NOT NULL CHECK (snow_coded_hours >= 0),
            wind_speed_ok_sum REAL NOT NULL,
            wind_speed_ok_count INTEGER NOT NULL CHECK (wind_speed_ok_count >= 0),
            wind_direction_sin_sum REAL NOT NULL,
            wind_direction_cos_sum REAL NOT NULL,
            wind_direction_count INTEGER NOT NULL CHECK (wind_direction_count >= 0),
            cloud_cover_ok_sum REAL NOT NULL,
            cloud_cover_ok_count INTEGER NOT NULL CHECK (cloud_cover_ok_count >= 0),
            PRIMARY KEY (borough_key, date_key, local_hour)
        ) STRICT
    """)


def create_date_dimension(
    con: sqlite3.Connection,
    start_day: date,
    end_day: date,
) -> None:
    """Generate the local calendar recursively and attach federal holidays."""
    con.execute("""
        WITH RECURSIVE calendar(day) AS (
            SELECT date(?)
            UNION ALL
            SELECT date(day, '+1 day')
            FROM calendar
            WHERE day < date(?)
        )
        INSERT INTO dim_date (
            date_key, local_date, year, month, day, weekday,
            is_weekend, is_holiday, holiday_name, is_working_day
        )
        SELECT
            CAST(strftime('%Y%m%d', day) AS INTEGER),
            day,
            CAST(strftime('%Y', day) AS INTEGER),
            CAST(strftime('%m', day) AS INTEGER),
            CAST(strftime('%d', day) AS INTEGER),
            CASE strftime('%w', day)
                WHEN '0' THEN 'Sunday'
                WHEN '1' THEN 'Monday'
                WHEN '2' THEN 'Tuesday'
                WHEN '3' THEN 'Wednesday'
                WHEN '4' THEN 'Thursday'
                WHEN '5' THEN 'Friday'
                ELSE 'Saturday'
            END,
            CASE WHEN strftime('%w', day) IN ('0', '6') THEN 1 ELSE 0 END,
            0,
            NULL,
            CASE WHEN strftime('%w', day) IN ('0', '6') THEN 0 ELSE 1 END
        FROM calendar
    """, (start_day.isoformat(), end_day.isoformat()))

    holidays = federal_holidays(start_day, end_day)
    if holidays:
        con.executemany(
            "UPDATE dim_date SET is_holiday = 1, holiday_name = ? WHERE local_date = ?",
            [(name, day) for day, name in sorted(holidays.items())],
        )
    con.execute("""
        UPDATE dim_date
        SET is_working_day = CASE
            WHEN is_weekend = 0 AND is_holiday = 0 THEN 1
            ELSE 0
        END
    """)


def create_borough_dimension(con: sqlite3.Connection) -> None:
    """Build borough members actually referenced by cleaned requests."""
    con.execute("""
        INSERT INTO dim_borough (borough_key, borough_id, borough_name)
        SELECT
            ROW_NUMBER() OVER (ORDER BY source_borough.borough_id),
            source_borough.borough_id,
            source_borough.borough_name
        FROM (
            SELECT DISTINCT r.borough_id, b.borough_name
            FROM service_requests_clean AS r
            JOIN boroughs AS b ON b.borough_id = r.borough_id
        ) AS source_borough
        ORDER BY source_borough.borough_id
    """)


def build_serving(db_path: str | Path | None = None) -> dict[str, int | str]:
    con = connect(db_path, create=False, readonly=False)
    try:
        if con.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise RuntimeError("SQLite foreign-key enforcement is not enabled.")

        request_bounds = con.execute("""
            SELECT MIN(created_local_date), MAX(created_local_date)
            FROM service_requests_clean
        """).fetchone()
        if request_bounds is None or request_bounds[0] is None:
            raise RuntimeError("service_requests_clean contains no rows.")

        start_day = date.fromisoformat(request_bounds[0])
        end_day = date.fromisoformat(request_bounds[1])

        weather_bounds = con.execute("""
            SELECT MIN(observed_at_utc), MAX(observed_at_utc)
            FROM weather_observations_clean
        """).fetchone()
        if weather_bounds and weather_bounds[0] is not None:
            weather_start = parse_utc(weather_bounds[0]).astimezone(LOCAL_TZ).date()
            weather_end = parse_utc(weather_bounds[1]).astimezone(LOCAL_TZ).date()
            start_day = min(start_day, weather_start)
            end_day = max(end_day, weather_end)

        # Resolve all source identifiers before dropping the existing serving layer.
        snow_rows = con.execute("""
            SELECT complaint_type_id
            FROM complaint_types
            WHERE UPPER(TRIM(complaint_type)) = 'SNOW OR ICE'
        """).fetchall()
        if len(snow_rows) != 1:
            raise RuntimeError(
                "Expected exactly one canonical SNOW OR ICE complaint type; "
                f"found {len(snow_rows)}."
            )
        snow_complaint_type_id = int(snow_rows[0][0])

        con.execute("BEGIN IMMEDIATE")
        create_serving_schema(con)
        create_borough_dimension(con)
        create_date_dimension(con, start_day, end_day)

        borough_rows = con.execute("""
            SELECT borough_key, borough_id, borough_name
            FROM dim_borough
            ORDER BY borough_id
        """).fetchall()
        borough_key_by_id = {int(row["borough_id"]): int(row["borough_key"]) for row in borough_rows}
        borough_ids_with_weather = {
            int(row[0])
            for row in con.execute("SELECT DISTINCT borough_id FROM weather_locations")
        }

        date_key_by_day = {
            row["local_date"]: int(row["date_key"])
            for row in con.execute("SELECT local_date, date_key FROM dim_date")
        }
        days = []
        cursor_day = start_day
        while cursor_day <= end_day:
            days.append(cursor_day)
            cursor_day += timedelta(days=1)

        # Aggregate request facts directly from the cleaned request table.
        request_daily = {
            (int(row["borough_id"]), row["local_date"]): (int(row["request_count"]), int(row["snow_ice_request_count"]))
            for row in con.execute("""
                SELECT borough_id, created_local_date AS local_date,
                       COUNT(*) AS request_count,
                       SUM(CASE WHEN complaint_type_id = ? THEN 1 ELSE 0 END)
                           AS snow_ice_request_count
                FROM service_requests_clean
                GROUP BY borough_id, created_local_date
            """, (snow_complaint_type_id,))
        }
        request_hourly = {
            (int(row["borough_id"]), row["local_date"], int(row["local_hour"])):
                (int(row["request_count"]), int(row["snow_ice_request_count"]))
            for row in con.execute("""
                SELECT borough_id,
                       created_local_date AS local_date,
                       created_local_hour AS local_hour,
                       COUNT(*) AS request_count,
                       SUM(CASE WHEN complaint_type_id = ? THEN 1 ELSE 0 END)
                           AS snow_ice_request_count
                FROM service_requests_clean
                GROUP BY borough_id, created_local_date, created_local_hour
            """, (snow_complaint_type_id,))
        }

        # Convert UTC weather instants with IANA timezone rules before grouping.
        # This is essential for the spring-forward and fall-back transitions.
        weather_daily = defaultdict(empty_weather_stats)
        weather_hourly = defaultdict(empty_weather_stats)
        weather_sql = """
            SELECT wl.borough_id,
                   w.observed_at_utc,
                   w.temperature_2m_c, w.temperature_2m_c_flag,
                   w.relative_humidity_2m_pct, w.relative_humidity_2m_pct_flag,
                   w.precipitation_mm, w.precipitation_mm_flag,
                   w.weather_code, w.weather_code_flag,
                   w.wind_speed_10m_kmh, w.wind_speed_10m_kmh_flag,
                   w.wind_direction_10m_degrees, w.wind_direction_10m_degrees_flag,
                   w.cloud_cover_pct, w.cloud_cover_pct_flag
            FROM weather_observations_clean AS w
            JOIN weather_locations AS wl
              ON wl.weather_location_id = w.weather_location_id
            ORDER BY wl.borough_id, w.observed_at_utc
        """
        for row in con.execute(weather_sql):
            borough_id = int(row["borough_id"])
            local_dt = parse_utc(row["observed_at_utc"]).astimezone(LOCAL_TZ)
            local_day = local_dt.date().isoformat()
            if local_day not in date_key_by_day:
                raise RuntimeError(f"Weather local date {local_day} is missing from dim_date.")

            day_stats = weather_daily[(borough_id, local_day)]
            hour_stats = weather_hourly[(borough_id, local_day, local_dt.hour)]
            update_weather_stats(day_stats, row)
            update_weather_stats(hour_stats, row)

        # Expected local-hour occurrences are generated from UTC instants.
        expected_by_day = {day.isoformat(): expected_local_hour_counts(day) for day in days}

        daily_rows: list[tuple] = []
        hourly_rows: list[tuple] = []
        for borough in borough_rows:
            borough_id = int(borough["borough_id"])
            borough_key = int(borough["borough_key"])
            has_weather = borough_id in borough_ids_with_weather

            for day in days:
                day_text = day.isoformat()
                date_key = date_key_by_day[day_text]
                req_count, snow_req_count = request_daily.get((borough_id, day_text), (0, 0))
                day_weather = weather_daily[(borough_id, day_text)]
                expected_hours = sum(expected_by_day[day_text].values()) if has_weather else 0
                if not has_weather:
                    day_weather = empty_weather_stats()
                observed_hours = int(day_weather["observed"])

                daily_rows.append((
                    borough_key, date_key, req_count, snow_req_count,
                    expected_hours, observed_hours,
                    day_weather["temperature_sum"], day_weather["temperature_count"],
                    day_weather["relative_humidity_sum"], day_weather["relative_humidity_count"],
                    day_weather["precipitation_ok_sum"], day_weather["precipitation_ok_count"],
                    day_weather["precipitation_inclusive_sum"], day_weather["precipitation_inclusive_count"],
                    day_weather["weather_code_ok_count"], day_weather["snow_coded_hours"],
                    day_weather["wind_speed_ok_sum"], day_weather["wind_speed_ok_count"],
                    day_weather["wind_direction_sin_sum"],
                    day_weather["wind_direction_cos_sum"],
                    day_weather["wind_direction_count"],
                    day_weather["cloud_cover_ok_sum"], day_weather["cloud_cover_ok_count"],
                    is_valid_coverage(day_weather["temperature_count"], expected_hours),
                    is_valid_coverage(day_weather["relative_humidity_count"], expected_hours),
                    is_valid_coverage(day_weather["precipitation_ok_count"], expected_hours),
                    is_valid_coverage(day_weather["precipitation_inclusive_count"], expected_hours),
                    is_valid_coverage(day_weather["weather_code_ok_count"], expected_hours),
                    is_valid_coverage(day_weather["wind_speed_ok_count"], expected_hours),
                    is_valid_coverage(day_weather["wind_direction_count"], expected_hours),
                    is_valid_coverage(day_weather["cloud_cover_ok_count"], expected_hours),
                ))

                expected_hours_by_clock = expected_by_day[day_text]
                for local_hour in range(24):
                    req_hour_count, snow_req_hour_count = request_hourly.get(
                        (borough_id, day_text, local_hour), (0, 0)
                    )
                    hour_weather = weather_hourly[(borough_id, day_text, local_hour)]
                    expected_occurrences = expected_hours_by_clock.get(local_hour, 0) if has_weather else 0
                    if not has_weather:
                        hour_weather = empty_weather_stats()

                    hourly_rows.append((
                        borough_key, date_key, local_hour,
                        req_hour_count, snow_req_hour_count,
                        expected_occurrences, hour_weather["observed"],
                        hour_weather["temperature_sum"], hour_weather["temperature_count"],
                        hour_weather["relative_humidity_sum"], hour_weather["relative_humidity_count"],
                        hour_weather["precipitation_ok_sum"], hour_weather["precipitation_ok_count"],
                        hour_weather["precipitation_inclusive_sum"], hour_weather["precipitation_inclusive_count"],
                        hour_weather["weather_code_ok_count"], hour_weather["snow_coded_hours"],
                        hour_weather["wind_speed_ok_sum"], hour_weather["wind_speed_ok_count"],
                        hour_weather["wind_direction_sin_sum"],
                        hour_weather["wind_direction_cos_sum"],
                        hour_weather["wind_direction_count"],
                        hour_weather["cloud_cover_ok_sum"], hour_weather["cloud_cover_ok_count"],
                    ))

        insert_many(con, "fact_borough_day", DAILY_COLUMNS, daily_rows)
        insert_many(con, "fact_borough_hour", HOURLY_COLUMNS, hourly_rows)

        # No secondary indexes are added initially. The primary keys support
        # uniqueness and joins; every additional index must earn its place
        # through the M6 query-plan and index-cost measurements.

        # Build-time STOP invariants: reconcile both aggregate grains to core.
        clean_request_count = int(con.execute(
            "SELECT COUNT(*) FROM service_requests_clean"
        ).fetchone()[0])
        daily_request_count = int(con.execute(
            "SELECT COALESCE(SUM(request_count), 0) FROM fact_borough_day"
        ).fetchone()[0])
        hourly_request_count = int(con.execute(
            "SELECT COALESCE(SUM(request_count), 0) FROM fact_borough_hour"
        ).fetchone()[0])
        if not (clean_request_count == daily_request_count == hourly_request_count):
            raise RuntimeError(
                "Request reconciliation failed: "
                f"clean={clean_request_count}, daily={daily_request_count}, "
                f"hourly={hourly_request_count}."
            )

        clean_weather_count = int(con.execute(
            "SELECT COUNT(*) FROM weather_observations_clean"
        ).fetchone()[0])
        daily_weather_count = int(con.execute(
            "SELECT COALESCE(SUM(observed_weather_hours), 0) FROM fact_borough_day"
        ).fetchone()[0])
        hourly_weather_count = int(con.execute(
            "SELECT COALESCE(SUM(observed_weather_observations), 0) FROM fact_borough_hour"
        ).fetchone()[0])
        if not (clean_weather_count == daily_weather_count == hourly_weather_count):
            raise RuntimeError(
                "Weather reconciliation failed: "
                f"clean={clean_weather_count}, daily={daily_weather_count}, "
                f"hourly={hourly_weather_count}."
            )

        fk_errors = con.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise RuntimeError(f"Serving foreign-key check failed: {fk_errors[:5]}")

        counts = {
            "dim_date": int(con.execute("SELECT COUNT(*) FROM dim_date").fetchone()[0]),
            "dim_borough": int(con.execute("SELECT COUNT(*) FROM dim_borough").fetchone()[0]),
            "fact_borough_day": int(con.execute("SELECT COUNT(*) FROM fact_borough_day").fetchone()[0]),
            "fact_borough_hour": int(con.execute("SELECT COUNT(*) FROM fact_borough_hour").fetchone()[0]),
            "request_count": daily_request_count,
            "weather_observation_count": daily_weather_count,
        }

        # Dense-grain checks: each borough/date and borough/date/hour appears once.
        expected_daily_rows = len(borough_rows) * len(days)
        expected_hourly_rows = expected_daily_rows * 24
        if counts["fact_borough_day"] != expected_daily_rows:
            raise RuntimeError("fact_borough_day does not contain the complete borough/date grid.")
        if counts["fact_borough_hour"] != expected_hourly_rows:
            raise RuntimeError("fact_borough_hour does not contain the complete borough/date/hour grid.")

        con.commit()
        return counts

    except Exception:
        if con.in_transaction:
            con.rollback()
        raise
    finally:
        con.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build the M6 serving layer from cleaned SQLite tables."
    )
    parser.add_argument(
        "--db", type=Path, default=DEFAULT_DB_PATH,
        help="SQLite database path (defaults to data/nyc311_weather.db).",
    )
    args = parser.parse_args(argv)

    try:
        counts = build_serving(args.db)
    except Exception as exc:
        print(f"SERVING BUILD FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print("M6 SERVING BUILD COMPLETED")
    for name in ("dim_date", "dim_borough", "fact_borough_day", "fact_borough_hour"):
        print(f"{name}: {counts[name]:,} rows")
    print(f"Reconciled request rows: {counts['request_count']:,}")
    print(f"Reconciled weather observations: {counts['weather_observation_count']:,}")
    print("Foreign-key check: PASS")
    print("Secondary indexes: none")
    print("Transaction committed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
