"""Read-only M3 data-quality validation and STOP-check self-tests."""

from __future__ import annotations

import argparse
import os
import sqlite3
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from db import DEFAULT_DB_PATH, connect
from clean_config import (
    PRECIPITATION_UPPER_FENCE_MM,
    WIND_SPEED_UPPER_FENCE_KMH,
)

# Named boroughs above this missing-coordinate share receive a WARN.
# UNSPECIFIED is reported separately because it has no representative
# borough weather point and is not comparable to the five named boroughs.
MISSING_COORDINATE_WARN_THRESHOLD = 0.10

# A named borough whose latest request date is older than this many
# days relative to the shared pipeline clock receives a freshness WARN.
MAX_SOURCE_AGE_DAYS = 7

# Volume baseline: inspect the seven latest successful positive loads.
# Three observations are required before a median is considered useful.
VOLUME_HISTORY_RUNS = 7
VOLUME_MIN_HISTORY_RUNS = 3

# A load at least ten times the typical volume receives a WARN.
VOLUME_SPIKE_MULTIPLIER = 10

PIPELINE_LOG_DB_PATH = PROJECT_ROOT / "data" / "pipeline_log.db"

WMO_CODES = {
    0, 1, 2, 3, 45, 48,
    51, 53, 55, 56, 57,
    61, 63, 65, 66, 67,
    71, 73, 75, 77,
    80, 81, 82, 85, 86,
    95, 96, 99,
}


def check_service_request_row_count(con):
    raw = con.execute(
        "SELECT COUNT(*) FROM service_requests"
    ).fetchone()[0]
    clean = con.execute(
        "SELECT COUNT(*) FROM service_requests_clean"
    ).fetchone()[0]

    status = "PASS" if raw == clean else "STOP"
    return status, f"raw={raw:,}; clean={clean:,}; equal={raw == clean}"


def check_weather_row_count(con):
    raw = con.execute(
        "SELECT COUNT(*) FROM weather_observations"
    ).fetchone()[0]
    clean = con.execute(
        "SELECT COUNT(*) FROM weather_observations_clean"
    ).fetchone()[0]

    status = "PASS" if raw == clean else "STOP"
    return status, f"raw={raw:,}; clean={clean:,}; equal={raw == clean}"


def check_foreign_keys(con):
    errors = con.execute("PRAGMA foreign_key_check").fetchall()

    if errors:
        return "STOP", f"{len(errors):,} foreign-key violation(s); examples={errors[:3]}"

    return "PASS", "PRAGMA foreign_key_check returned zero rows"


def check_service_request_values(con):
    bad = con.execute("""
        SELECT COUNT(*)
        FROM service_requests_clean
        WHERE
            -- A valid creation timestamp must be retained exactly.
            (
                created_at_utc_flag = 'ok'
                AND (
                    created_at_utc IS NULL
                    OR created_at_utc_raw IS NOT created_at_utc
                )
            )
            OR (
                created_at_utc_flag != 'ok'
                AND created_at_utc IS NOT NULL
            )

            -- Non-OK optional timestamps must not contain invented values.
            OR (
                closed_at_utc_flag = 'ok'
                AND (
                    closed_at_utc IS NULL
                    OR closed_at_utc_raw IS NOT closed_at_utc
                )
            )
            OR (
                closed_at_utc_flag != 'ok'
                AND closed_at_utc IS NOT NULL
            )
            OR (
                closed_at_utc IS NOT NULL
                AND created_at_utc IS NOT NULL
                AND julianday(closed_at_utc) < julianday(created_at_utc)
            )

            OR (
                due_at_utc_flag = 'ok'
                AND (
                    due_at_utc IS NULL
                    OR due_at_utc_raw IS NOT due_at_utc
                )
            )
            OR (
                due_at_utc_flag != 'ok'
                AND due_at_utc IS NOT NULL
            )
            OR (
                due_at_utc IS NOT NULL
                AND created_at_utc IS NOT NULL
                AND julianday(due_at_utc) < julianday(created_at_utc)
            )

            OR (
                resolution_action_updated_at_utc_flag = 'ok'
                AND (
                    resolution_action_updated_at_utc IS NULL
                    OR resolution_action_updated_at_utc_raw
                       IS NOT resolution_action_updated_at_utc
                )
            )
            OR (
                resolution_action_updated_at_utc_flag != 'ok'
                AND resolution_action_updated_at_utc IS NOT NULL
            )
            OR (
                resolution_action_updated_at_utc IS NOT NULL
                AND created_at_utc IS NOT NULL
                AND julianday(resolution_action_updated_at_utc)
                    < julianday(created_at_utc)
            )

            -- Coordinates must retain valid raw values or remain NULL.
            OR (
                latitude_flag = 'ok'
                AND (
                    latitude IS NULL
                    OR latitude_raw IS NOT latitude
                )
            )
            OR (
                latitude_flag != 'ok'
                AND latitude IS NOT NULL
            )
            OR (
                latitude IS NOT NULL
                AND latitude NOT BETWEEN -90 AND 90
            )

            OR (
                longitude_flag = 'ok'
                AND (
                    longitude IS NULL
                    OR longitude_raw IS NOT longitude
                )
            )
            OR (
                longitude_flag != 'ok'
                AND longitude IS NOT NULL
            )
            OR (
                longitude IS NOT NULL
                AND longitude NOT BETWEEN -180 AND 180
            )
    """).fetchone()[0]

    if bad:
        return "STOP", f"{bad:,} request row(s) violate timestamp or coordinate rules"

    return "PASS", "timestamps, chronology, raw-to-clean values and coordinate ranges are valid"


def check_weather_values(con):
    placeholders = ",".join("?" for _ in WMO_CODES)

    query = f"""
        SELECT COUNT(*)
        FROM weather_observations_clean
        WHERE
            -- Values that are valid or merely unusual must be retained.
            (
                temperature_2m_c_flag IN ('ok', 'unusual_low', 'unusual_high')
                AND temperature_2m_c_raw IS NOT temperature_2m_c
            )
            OR (
                relative_humidity_2m_pct_flag
                    IN ('ok', 'unusual_low', 'unusual_high')
                AND relative_humidity_2m_pct_raw
                    IS NOT relative_humidity_2m_pct
            )
            OR (
                relative_humidity_2m_pct_flag = 'invalid_range'
                AND relative_humidity_2m_pct IS NOT NULL
            )
            OR (
                precipitation_mm_flag IN ('ok', 'unusual_high')
                AND precipitation_mm_raw IS NOT precipitation_mm
            )
            OR (
                precipitation_mm_flag = 'invalid_negative'
                AND precipitation_mm IS NOT NULL
            )
            OR (
                weather_code_flag = 'ok'
                AND (
                    weather_code IS NULL
                    OR weather_code_raw IS NOT weather_code
                )
            )
            OR (
                weather_code_flag = 'invalid_code'
                AND weather_code IS NOT NULL
            )
            OR (
                wind_speed_10m_kmh_flag IN ('ok', 'unusual_high')
                AND wind_speed_10m_kmh_raw IS NOT wind_speed_10m_kmh
            )
            OR (
                wind_speed_10m_kmh_flag = 'invalid_negative'
                AND wind_speed_10m_kmh IS NOT NULL
            )
            OR (
                wind_direction_10m_degrees_flag = 'ok'
                AND wind_direction_10m_degrees_raw
                    IS NOT wind_direction_10m_degrees
            )
            OR (
                wind_direction_10m_degrees_flag = 'invalid_range'
                AND wind_direction_10m_degrees IS NOT NULL
            )
            OR (
                cloud_cover_pct_flag = 'ok'
                AND cloud_cover_pct_raw IS NOT cloud_cover_pct
            )
            OR (
                cloud_cover_pct_flag = 'invalid_range'
                AND cloud_cover_pct IS NOT NULL
            )

            -- A missing measurement must have a NULL cleaned value.
            OR (
                temperature_2m_c_flag = 'missing_not_reported'
                AND temperature_2m_c IS NOT NULL
            )
            OR (
                relative_humidity_2m_pct_flag = 'missing_not_reported'
                AND relative_humidity_2m_pct IS NOT NULL
            )
            OR (
                precipitation_mm_flag = 'missing_not_reported'
                AND precipitation_mm IS NOT NULL
            )
            OR (
                weather_code_flag = 'missing_not_reported'
                AND weather_code IS NOT NULL
            )
            OR (
                wind_speed_10m_kmh_flag = 'missing_not_reported'
                AND wind_speed_10m_kmh IS NOT NULL
            )
            OR (
                wind_direction_10m_degrees_flag = 'missing_not_reported'
                AND wind_direction_10m_degrees IS NOT NULL
            )
            OR (
                cloud_cover_pct_flag = 'missing_not_reported'
                AND cloud_cover_pct IS NOT NULL
            )

            -- Physical/domain checks.
            OR (
                relative_humidity_2m_pct IS NOT NULL
                AND relative_humidity_2m_pct NOT BETWEEN 0 AND 100
            )
            OR (
                precipitation_mm IS NOT NULL
                AND precipitation_mm < 0
            )
            OR (
                weather_code IS NOT NULL
                AND weather_code NOT IN ({placeholders})
            )
            OR (
                wind_speed_10m_kmh IS NOT NULL
                AND wind_speed_10m_kmh < 0
            )
            OR (
                wind_direction_10m_degrees IS NOT NULL
                AND wind_direction_10m_degrees NOT BETWEEN 0 AND 360
            )
            OR (
                cloud_cover_pct IS NOT NULL
                AND cloud_cover_pct NOT BETWEEN 0 AND 100
            )
    """

    bad = con.execute(query, tuple(sorted(WMO_CODES))).fetchone()[0]

    if bad:
        return "STOP", f"{bad:,} weather row(s) violate value, domain or raw-to-clean rules"

    # Confirm borough-specific IQR flags agree with the exact configured fences.
    cursor = con.execute("""
        SELECT
            b.borough_name,
            w.precipitation_mm,
            w.precipitation_mm_flag,
            w.wind_speed_10m_kmh,
            w.wind_speed_10m_kmh_flag
        FROM weather_observations_clean AS w
        JOIN weather_locations AS wl
          ON wl.weather_location_id = w.weather_location_id
        JOIN boroughs AS b
          ON b.borough_id = wl.borough_id
    """)

    threshold_mismatches = 0

    for borough, rain, rain_flag, wind, wind_flag in cursor:
        borough_key = borough.strip().upper()

        rain_fence = PRECIPITATION_UPPER_FENCE_MM.get(borough_key)
        wind_fence = WIND_SPEED_UPPER_FENCE_KMH.get(borough_key)

        if rain_fence is None or wind_fence is None:
            threshold_mismatches += 1
            continue

        expected_rain_flag = (
            rain is not None and rain > rain_fence
        )
        expected_wind_flag = (
            wind is not None and wind > wind_fence
        )

        if expected_rain_flag != (rain_flag == "unusual_high"):
            threshold_mismatches += 1

        if expected_wind_flag != (wind_flag == "unusual_high"):
            threshold_mismatches += 1

    if threshold_mismatches:
        return (
            "STOP",
            f"{threshold_mismatches:,} precipitation/wind anomaly flag(s) "
            "do not match the configured IQR fences",
        )

    return "PASS", (
        "weather domains, raw-to-clean values and borough-specific IQR flags are valid"
    )


def check_missing_coordinates_by_borough(con):
    rows = con.execute("""
        SELECT
            b.borough_name,
            COUNT(*) AS total_rows,
            SUM(
                CASE
                    WHEN c.latitude IS NULL OR c.longitude IS NULL THEN 1
                    ELSE 0
                END
            ) AS missing_rows
        FROM service_requests_clean AS c
        JOIN boroughs AS b ON b.borough_id = c.borough_id
        GROUP BY b.borough_name
        ORDER BY b.borough_name
    """).fetchall()

    warnings = []
    unspecified_detail = None
    named_borough_count = 0

    for borough, total, missing in rows:
        share = missing / total if total else 0

        if borough.upper() == "UNSPECIFIED":
            unspecified_detail = (
                f"UNSPECIFIED={share:.2%} "
                f"({missing:,}/{total:,} missing coordinates)"
            )
            continue

        named_borough_count += 1

        if share > MISSING_COORDINATE_WARN_THRESHOLD:
            warnings.append(
                f"{borough}: {share:.2%} ({missing:,}/{total:,})"
            )

    if warnings:
        return "WARN", (
            f"coordinate missingness exceeds "
            f"{MISSING_COORDINATE_WARN_THRESHOLD:.0%} in: "
            + "; ".join(warnings)
        )

    detail = (
        f"all {named_borough_count} named borough(s) are at or below "
        f"{MISSING_COORDINATE_WARN_THRESHOLD:.0%} missing coordinates"
    )

    if unspecified_detail:
        detail += (
            f"; {unspecified_detail}; excluded from the borough threshold "
            "because UNSPECIFIED has no representative weather point"
        )

    return "PASS", detail

def parse_run_time(value):
    """Parse the shared, timezone-aware pipeline clock."""
    if not value:
        raise ValueError(
            "--run-time or PIPELINE_RUN_TIME must be supplied."
        )

    try:
        parsed = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )
    except ValueError as exc:
        raise ValueError(
            f"Invalid pipeline run time: {value}"
        ) from exc

    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(
            "Pipeline run time must include a timezone."
        )

    return parsed.astimezone(timezone.utc)


def check_coverage_freshness(con, run_time):
    rows = con.execute("""
        SELECT
            b.borough_name,
            MAX(c.created_local_date)
        FROM service_requests_clean AS c
        JOIN boroughs AS b ON b.borough_id = c.borough_id
        GROUP BY b.borough_name
        ORDER BY b.borough_name
    """).fetchall()

    if not rows:
        return "STOP", "no borough has service-request coverage"

    today = run_time.astimezone(
        ZoneInfo("America/New_York")
    ).date()
    warnings = []
    summaries = []

    for borough, latest in rows:
        if latest is None:
            warnings.append(f"{borough}: no dated requests")
            continue

        latest_date = datetime.strptime(latest, "%Y-%m-%d").date()
        age_days = (today - latest_date).days
        summaries.append(f"{borough}={latest} ({age_days} days old)")

        if age_days > MAX_SOURCE_AGE_DAYS:
            warnings.append(f"{borough}: {age_days} days old")

    if warnings:
        return "WARN", (
            f"latest date by borough: {'; '.join(summaries)}; "
            f"freshness threshold={MAX_SOURCE_AGE_DAYS} days; "
            f"stale/missing: {'; '.join(warnings)}"
        )

    return "PASS", "; ".join(summaries)


def check_project_specific_issues(con):
    row = con.execute("""
        SELECT
            COUNT(*) AS total_rows,
            SUM(CASE WHEN b.borough_name = 'UNSPECIFIED' THEN 1 ELSE 0 END),
            SUM(CASE WHEN c.created_at_utc_flag != 'ok' THEN 1 ELSE 0 END),
            SUM(
                CASE
                    WHEN c.due_at_utc_flag = 'missing_not_reported' THEN 1
                    ELSE 0
                END
            )
        FROM service_requests_clean AS c
        JOIN boroughs AS b ON b.borough_id = c.borough_id
    """).fetchone()

    total, unspecified, unresolved_created, missing_due = row

    unspecified = unspecified or 0
    unresolved_created = unresolved_created or 0
    missing_due = missing_due or 0
    due_share = missing_due / total if total else 0

    details = (
        f"UNSPECIFIED borough={unspecified:,}; "
        f"unresolved creation UTC={unresolved_created:,}; "
        f"missing due date={due_share:.2%} ({missing_due:,}/{total:,})"
    )

    if unspecified or unresolved_created or due_share > 0.95:
        return "INFO", (
            details
            + "; expected source-data limitations, not a pipeline failure "
              "or a new regression; see docs/cleaning_report.md"
        )

    return "PASS", details


def check_load_volume(
    run_id=None,
    log_db_path=PIPELINE_LOG_DB_PATH,
):
    """Compare this run's inserted fact rows with recent successful loads."""
    run_id = run_id or os.environ.get("PIPELINE_RUN_ID")

    if not run_id:
        return "STOP", (
            "PIPELINE_RUN_ID is missing; the current load cannot be identified"
        )

    log_path = Path(log_db_path)

    if not log_path.is_file():
        return "STOP", (
            f"pipeline run log does not exist: {log_path}"
        )

    log_con = None

    try:
        log_con = connect(log_path, readonly=True)

        current = log_con.execute(
            """
            SELECT exit_code, rows_added, started_at
            FROM pipeline_run
            WHERE run_id = ? AND step = ?
            """,
            (run_id, "src/load.py"),
        ).fetchone()

        if current is None:
            return "STOP", (
                f"no Load record exists for pipeline run {run_id}"
            )

        exit_code = current["exit_code"]
        current_rows = current["rows_added"]
        current_started_at = current["started_at"]

        if exit_code != 0:
            return "STOP", (
                f"Load step for run {run_id} has exit code {exit_code}"
            )

        if current_rows is None or current_rows < 0:
            return "STOP", (
                f"Load step for run {run_id} has no valid rows_added metric"
            )

        current_rows = int(current_rows)

        # Zero is explicitly a WARN, even before a historical baseline exists.
        if current_rows == 0:
            return "WARN", (
                "rows_added=0; no new service-request or weather fact rows "
                "were inserted during this run"
            )

        history_rows = log_con.execute(
            """
            SELECT rows_added
            FROM pipeline_run
            WHERE step = ?
              AND exit_code = 0
              AND rows_added > 0
              AND run_id != ?
              AND finished_at < ?
            ORDER BY finished_at DESC
            LIMIT ?
            """,
            (
                "src/load.py",
                run_id,
                current_started_at,
                VOLUME_HISTORY_RUNS,
            ),
        ).fetchall()

        history = [int(row["rows_added"]) for row in history_rows]

    except (sqlite3.Error, OSError) as exc:
        return "STOP", f"could not read pipeline volume history: {exc}"

    finally:
        if log_con is not None:
            log_con.close()

    if len(history) < VOLUME_MIN_HISTORY_RUNS:
        return "INFO", (
            f"rows_added={current_rows:,}; only {len(history)} prior "
            f"successful positive load(s); at least "
            f"{VOLUME_MIN_HISTORY_RUNS} are needed for a volume baseline"
        )

    typical = statistics.median(history)
    spike_threshold = typical * VOLUME_SPIKE_MULTIPLIER

    detail = (
        f"rows_added={current_rows:,}; "
        f"typical median={typical:,.1f} from {len(history)} prior "
        f"successful positive load(s); "
        f"spike threshold={spike_threshold:,.1f}"
    )

    if current_rows >= spike_threshold:
        return "WARN", (
            detail + "; current volume is at least "
            f"{VOLUME_SPIKE_MULTIPLIER}x the typical load"
        )

    return "PASS", detail


def live_checks(con, run_time):
    return [
        ("STOP", "Pipeline load volume measurement", check_load_volume()),
        ("STOP", "Service-request row count", check_service_request_row_count(con)),
        ("STOP", "Weather-observation row count", check_weather_row_count(con)),
        ("STOP", "Foreign-key integrity", check_foreign_keys(con)),
        ("STOP", "Service-request cleaned values", check_service_request_values(con)),
        ("STOP", "Weather cleaned values", check_weather_values(con)),
        ("WARN", "Coordinate missingness by borough", check_missing_coordinates_by_borough(con)),
        ("WARN", "Coverage freshness", check_coverage_freshness(con, run_time)),
        ("INFO", "Project-specific data limitations", check_project_specific_issues(con)),
    ]


def expect_stop(label, setup_sql, checker):
    con = connect(":memory:")
    con.execute("PRAGMA foreign_keys = ON")

    try:
        setup_sql(con)
        status, detail = checker(con)

        if status != "STOP":
            raise AssertionError(
                f"{label}: expected STOP, got {status}. Detail: {detail}"
            )

        print(f"PASS: {label} correctly returned STOP")

    finally:
        con.close()


def run_self_tests():
    """Demonstrate that every STOP check rejects an intentionally bad fixture."""

    def setup_request_count(con):
        con.executescript("""
            CREATE TABLE service_requests (unique_key TEXT PRIMARY KEY);
            CREATE TABLE service_requests_clean (unique_key TEXT PRIMARY KEY);
            INSERT INTO service_requests VALUES ('REQ-1');
        """)

    def setup_weather_count(con):
        con.executescript("""
            CREATE TABLE weather_observations (
                weather_location_id INTEGER,
                observed_at_utc TEXT
            );
            CREATE TABLE weather_observations_clean (
                weather_location_id INTEGER,
                observed_at_utc TEXT
            );
            INSERT INTO weather_observations VALUES (1, '2026-01-01T00:00:00Z');
        """)

    def setup_foreign_key(con):
        con.execute("PRAGMA foreign_keys = OFF")
        con.executescript("""
            CREATE TABLE parent_entity (id INTEGER PRIMARY KEY);
            CREATE TABLE child_entity (
                parent_id INTEGER REFERENCES parent_entity(id)
            );
            INSERT INTO child_entity VALUES (999);
        """)
        con.execute("PRAGMA foreign_keys = ON")

    def setup_service_values(con):
        con.executescript("""
            CREATE TABLE service_requests_clean (
                created_at_utc_raw TEXT,
                created_at_utc TEXT,
                created_at_utc_flag TEXT,
                closed_at_utc_raw TEXT,
                closed_at_utc TEXT,
                closed_at_utc_flag TEXT,
                due_at_utc_raw TEXT,
                due_at_utc TEXT,
                due_at_utc_flag TEXT,
                resolution_action_updated_at_utc_raw TEXT,
                resolution_action_updated_at_utc TEXT,
                resolution_action_updated_at_utc_flag TEXT,
                latitude_raw REAL,
                latitude REAL,
                latitude_flag TEXT,
                longitude_raw REAL,
                longitude REAL,
                longitude_flag TEXT
            );

            INSERT INTO service_requests_clean VALUES (
                '2026-01-01T10:00:00Z',
                NULL,
                'ok',
                NULL, NULL, 'missing_not_reported',
                NULL, NULL, 'missing_not_reported',
                NULL, NULL, 'missing_not_reported',
                NULL, NULL, 'missing_not_reported',
                NULL, NULL, 'missing_not_reported'
            );
        """)

    def setup_weather_values(con):
        con.executescript("""
            CREATE TABLE weather_observations_clean (
                temperature_2m_c_raw REAL,
                temperature_2m_c REAL,
                temperature_2m_c_flag TEXT,
                relative_humidity_2m_pct_raw REAL,
                relative_humidity_2m_pct REAL,
                relative_humidity_2m_pct_flag TEXT,
                precipitation_mm_raw REAL,
                precipitation_mm REAL,
                precipitation_mm_flag TEXT,
                weather_code_raw INTEGER,
                weather_code INTEGER,
                weather_code_flag TEXT,
                wind_speed_10m_kmh_raw REAL,
                wind_speed_10m_kmh REAL,
                wind_speed_10m_kmh_flag TEXT,
                wind_direction_10m_degrees_raw REAL,
                wind_direction_10m_degrees REAL,
                wind_direction_10m_degrees_flag TEXT,
                cloud_cover_pct_raw REAL,
                cloud_cover_pct REAL,
                cloud_cover_pct_flag TEXT
            );

            INSERT INTO weather_observations_clean VALUES (
                10, 10, 'ok',
                50, 50, 'ok',
                -1, -1, 'ok',
                0, 0, 'ok',
                5, 5, 'ok',
                180, 180, 'ok',
                50, 50, 'ok'
            );
        """)

    tests = [
        (
            "Service-request row-count STOP",
            setup_request_count,
            check_service_request_row_count,
        ),
        (
            "Weather-observation row-count STOP",
            setup_weather_count,
            check_weather_row_count,
        ),
        (
            "Foreign-key STOP",
            setup_foreign_key,
            check_foreign_keys,
        ),
        (
            "Service-request impossible-value STOP",
            setup_service_values,
            check_service_request_values,
        ),
        (
            "Weather impossible-value STOP",
            setup_weather_values,
            check_weather_values,
        ),
    ]

    print("M3 STOP-CHECK SELF-TESTS")
    print("-" * 65)

    for label, setup, checker in tests:
        expect_stop(label, setup, checker)

    print("\nALL STOP-CHECK SELF-TESTS PASSED")


def run_live_validation(db_path=DEFAULT_DB_PATH, run_time=None):
    db_path = Path(db_path)

    if run_time is None:
        raise ValueError("A shared pipeline run time is required.")

    if not db_path.is_file():
        raise FileNotFoundError(
            f"Database not found: {db_path}"
        )

    # Shared connection helper enforces existence and read-only access.
    con = connect(db_path, readonly=True)

    try:
        print("M3 DATA QUALITY VALIDATION")
        print(f"Database: {db_path}")
        print("-" * 75)

        results = live_checks(con, run_time)
        stop_failures = 0
        warning_count = 0

        for severity, label, (status, detail) in results:
            print(f"[{status}] {label}: {detail}")

            if severity == "STOP" and status == "STOP":
                stop_failures += 1

            if status == "WARN":
                warning_count += 1

        print("-" * 75)

        if stop_failures:
            print(f"VALIDATION FAILED: {stop_failures} STOP check(s) failed.")
            return 1

        print(
            f"VALIDATION PASSED: all STOP checks passed; "
            f"WARN checks={warning_count}."
        )
        return 0

    finally:
        con.close()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Read-only M3/M5 data-quality validation."
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run the synthetic STOP-check tests.",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite database path.",
    )
    parser.add_argument(
        "--run-time",
        default=os.environ.get("PIPELINE_RUN_TIME"),
        help="Shared timezone-aware ISO 8601 pipeline timestamp.",
    )

    args = parser.parse_args(argv)

    if args.self_test:
        run_self_tests()
        return 0

    try:
        run_time = parse_run_time(args.run_time)
    except ValueError as exc:
        print(f"VALIDATION ERROR: {exc}", file=sys.stderr)
        return 2

    return run_live_validation(
        db_path=args.db,
        run_time=run_time,
    )


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"VALIDATION ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
