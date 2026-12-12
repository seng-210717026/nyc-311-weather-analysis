#!/usr/bin/env python3
"""Isolated PASS/ALARM tests for M5 and M6 pipeline runs and weather checks."""

import sqlite3
import tempfile
from contextlib import redirect_stdout, redirect_stderr
from datetime import timedelta
from io import StringIO
from pathlib import Path

import monitor


NOW_TEXT = "2026-11-28T17:00:00Z"
NOW = monitor.parse_now(NOW_TEXT)

EXPECTED_M5_STEPS = [
    "src/ingest.py",
    "src/load.py",
    "src/clean.py",
    "src/validate.py",
]
EXPECTED_M6_STEPS = [
    "src/ingest.py",
    "src/load.py",
    "src/clean.py",
    "src/build_serving.py",
    "src/validate_serving.py",
    "src/validate.py",
]

BOROUGHS = [
    "BRONX",
    "BROOKLYN",
    "MANHATTAN",
    "QUEENS",
    "STATEN ISLAND",
]


def create_log_db(
    path: Path, run_times: list[str], steps: list[str] | None = None
) -> None:
    """Create an isolated scheduled-run log with complete pipeline records."""
    with sqlite3.connect(path) as connection:
        connection.execute("""
            CREATE TABLE pipeline_run (
                run_id TEXT NOT NULL,
                run_time TEXT NOT NULL,
                step TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT NOT NULL,
                exit_code INTEGER NOT NULL,
                rows_added INTEGER,
                detail TEXT,
                PRIMARY KEY (run_id, step)
            )
        """)

        for index, run_time in enumerate(run_times, start=1):
            run_id = f"monitor-test-{index}"

            for step in (steps or EXPECTED_M5_STEPS):
                connection.execute(
                    """
                    INSERT INTO pipeline_run (
                        run_id, run_time, step,
                        started_at, finished_at,
                        exit_code, rows_added, detail
                    )
                    VALUES (?, ?, ?, ?, ?, 0, NULL, ?)
                    """,
                    (
                        run_id,
                        run_time,
                        step,
                        run_time,
                        run_time,
                        "trigger=scheduled; synthetic test success",
                    ),
                )


def create_weather_db(
    path: Path,
    *,
    complete: bool,
    stale: bool = False,
) -> None:
    """Create an isolated five-borough hourly weather database."""
    periods, _, _ = monitor.expected_weather_periods(NOW)

    with sqlite3.connect(path) as connection:
        connection.execute("""
            CREATE TABLE boroughs (
                borough_id INTEGER PRIMARY KEY,
                borough_name TEXT NOT NULL
            )
        """)

        connection.execute("""
            CREATE TABLE weather_locations (
                weather_location_id INTEGER PRIMARY KEY,
                borough_id INTEGER NOT NULL
            )
        """)

        connection.execute("""
            CREATE TABLE weather_observations (
                weather_location_id INTEGER NOT NULL,
                observed_at_utc TEXT NOT NULL
            )
        """)

        for index, borough in enumerate(BOROUGHS, start=1):
            connection.execute(
                "INSERT INTO boroughs VALUES (?, ?)",
                (index, borough),
            )
            connection.execute(
                "INSERT INTO weather_locations VALUES (?, ?)",
                (index, index),
            )

        if stale:
            old_timestamp = (
                NOW - timedelta(days=10)
            ).strftime("%Y-%m-%dT%H:%M:%SZ")

            for location_id in range(1, 6):
                connection.execute(
                    """
                    INSERT INTO weather_observations
                    VALUES (?, ?)
                    """,
                    (location_id, old_timestamp),
                )

        else:
            selected_periods = periods if complete else periods[:-1]

            for location_id in range(1, 6):
                connection.executemany(
                    """
                    INSERT INTO weather_observations
                    VALUES (?, ?)
                    """,
                    [
                        (location_id, timestamp)
                        for timestamp in selected_periods
                    ],
                )


def check_weather(path: Path, function) -> tuple[str, str]:
    with sqlite3.connect(path) as connection:
        connection.row_factory = sqlite3.Row
        return function(connection, NOW)


def assert_status(
    description: str,
    actual: tuple[str, str],
    expected: str,
) -> None:
    status, detail = actual
    assert status == expected, (
        f"{description}: expected {expected}, got {status}: {detail}"
    )
    print(f"PASS: {description} -> {status}")


def test_monitor_main(
    log_db: Path,
    weather_db: Path,
    expected_exit: int,
    description: str,
) -> None:
    output = StringIO()

    with redirect_stdout(output), redirect_stderr(output):
        actual_exit = monitor.main([
            "--now", NOW_TEXT,
            "--db", str(weather_db),
            "--log-db", str(log_db),
        ])

    assert actual_exit == expected_exit, (
        f"{description}: expected exit {expected_exit}, "
        f"got {actual_exit}\n{output.getvalue()}"
    )

    print(f"PASS: {description} -> exit {actual_exit}")


def main() -> int:
    with tempfile.TemporaryDirectory(
        prefix="m5-monitor-tests-"
    ) as temporary:
        root = Path(temporary)

        log_pass = root / "log_pass.db"
        log_stale = root / "log_stale.db"
        log_gap = root / "log_gap.db"
        log_m6_pass = root / "log_m6_pass.db"

        weather_pass = root / "weather_pass.db"
        weather_incomplete = root / "weather_incomplete.db"
        weather_stale = root / "weather_stale.db"

        # Two successful daily runs, 24 hours apart.
        create_log_db(
            log_pass,
            [
                "2026-11-27T16:00:00Z",
                "2026-11-28T16:00:00Z",
            ],
        )

        # Latest successful scheduled run is older than 36 hours.
        create_log_db(
            log_stale,
            ["2026-11-26T04:00:00Z"],
        )

        # A 52-hour gap between two scheduled attempts.
        create_log_db(
            log_gap,
            [
                "2026-11-25T16:00:00Z",
                "2026-11-27T20:00:00Z",
            ],
        )

        # A complete six-step M6 scheduled run must also count as successful.
        create_log_db(
            log_m6_pass,
            ["2026-11-28T16:30:00Z"],
            steps=EXPECTED_M6_STEPS,
        )

        create_weather_db(weather_pass, complete=True)
        create_weather_db(weather_incomplete, complete=False)
        create_weather_db(weather_stale, complete=False, stale=True)

        print("\nM5 MONITOR INDIVIDUAL CHECKS")
        print("=" * 65)

        # 1. Last successful scheduled run: PASS and ALARM.
        with sqlite3.connect(log_pass) as connection:
            connection.row_factory = sqlite3.Row
            result = monitor.check_last_success(connection, NOW)
        assert_status("Last scheduled success healthy", result, "PASS")

        with sqlite3.connect(log_m6_pass) as connection:
            connection.row_factory = sqlite3.Row
            result = monitor.check_last_success(connection, NOW)
        assert_status("M6 six-step scheduled success healthy", result, "PASS")

        with sqlite3.connect(log_stale) as connection:
            connection.row_factory = sqlite3.Row
            result = monitor.check_last_success(connection, NOW)
        assert_status("Last scheduled success stale", result, "ALARM")

        # 2. Scheduled run gaps: PASS and ALARM.
        with sqlite3.connect(log_pass) as connection:
            connection.row_factory = sqlite3.Row
            result = monitor.check_run_gaps(connection, NOW)
        assert_status("Scheduled run gaps healthy", result, "PASS")

        with sqlite3.connect(log_gap) as connection:
            connection.row_factory = sqlite3.Row
            result = monitor.check_run_gaps(connection, NOW)
        assert_status("Scheduled run gap exceeds threshold", result, "ALARM")

        # 3. Weather completeness: PASS and ALARM.
        result = check_weather(
            weather_pass,
            monitor.check_completeness,
        )
        assert_status("Weather borough-hour completeness", result, "PASS")

        result = check_weather(
            weather_incomplete,
            monitor.check_completeness,
        )
        assert_status("Weather missing borough-hour observation", result, "ALARM")

        # 4. Weather freshness: PASS and ALARM.
        result = check_weather(
            weather_pass,
            monitor.check_freshness,
        )
        assert_status("Weather observation freshness", result, "PASS")

        result = check_weather(
            weather_stale,
            monitor.check_freshness,
        )
        assert_status("Weather observations older than threshold", result, "ALARM")

        # Verify the actual CLI-level return values.
        print("\nM5 MONITOR CLI EXIT-CODE TESTS")
        print("=" * 65)

        test_monitor_main(
            log_pass,
            weather_pass,
            0,
            "All checks healthy",
        )

        test_monitor_main(
            log_m6_pass,
            weather_pass,
            0,
            "M6 six-step pipeline recognised",
        )

        test_monitor_main(
            log_gap,
            weather_stale,
            1,
            "At least one check alarmed",
        )

        print("\nALL M5 MONITOR TESTS PASSED")

    evidence = (
        Path(__file__).resolve().parent.parent
        / "docs"
        / "evidence"
        / "m5_monitor_tests.txt"
    )

    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(
        "M5/M6 MONITOR PASS/ALARM TESTS\n"
        "===========================\n"
        "All tests used temporary SQLite databases.\n"
        "The production analytical database and pipeline log were not used.\n\n"
        "PASS: Last successful scheduled run PASS and ALARM\n"
        "PASS: Complete six-step M6 scheduled run is recognised\n"
        "PASS: Scheduled run gaps PASS and ALARM\n"
        "PASS: Weather completeness PASS and ALARM\n"
        "PASS: Weather freshness PASS and ALARM\n"
        "PASS: Monitor CLI returns 0 when all checks pass\n"
        "PASS: Monitor CLI returns 1 when checks alarm\n",
        encoding="utf-8",
    )

    print(f"Evidence saved: {evidence.relative_to(Path.cwd())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
