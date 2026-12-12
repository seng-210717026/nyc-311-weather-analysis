#!/usr/bin/env python3
"""Monitor pipeline execution and weather-feed health from outside the pipeline."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = ROOT / "data" / "nyc311_weather.db"
DEFAULT_LOG_DB_PATH = ROOT / "data" / "pipeline_log.db"

UTC = timezone.utc
NY_TZ = ZoneInfo("America/New_York")

M5_EXPECTED_STEPS = frozenset({
    "src/ingest.py",
    "src/load.py",
    "src/clean.py",
    "src/validate.py",
})
M6_EXPECTED_STEPS = frozenset({
    "src/ingest.py",
    "src/load.py",
    "src/clean.py",
    "src/build_serving.py",
    "src/validate_serving.py",
    "src/validate.py",
})
EXPECTED_STEP_SETS = (M5_EXPECTED_STEPS, M6_EXPECTED_STEPS)

EXPECTED_BOROUGHS = {
    "BRONX",
    "BROOKLYN",
    "MANHATTAN",
    "QUEENS",
    "STATEN ISLAND",
}

# A daily schedule gets a 12-hour grace period beyond one missed daily run.
MAX_LAST_SUCCESS_AGE_HOURS = 36

# Two missed daily runs should produce a gap alarm.
MAX_GAP_HOURS = 36

# Inspect the recent seven-day window, including its preceding run as a baseline.
GAP_LOOKBACK_DAYS = 7

# Weather is checked over the latest seven finalized New York calendar dates.
COMPLETENESS_DAYS = 7

# Open-Meteo ingestion deliberately ends six New York local dates behind run_time.
WEATHER_FINALIZATION_LAG_DAYS = 6

# Six days of source finalization lag plus two days of operational tolerance.
MAX_WEATHER_AGE_DAYS = 8


def parse_now(value: str | None) -> datetime:
    """Parse --now or establish the current UTC monitoring time."""
    if value is None:
        return datetime.now(UTC)

    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Invalid --now value: {value}") from exc

    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("--now must include a timezone.")

    return parsed.astimezone(UTC)


def parse_timestamp(value: str) -> datetime:
    """Parse an ISO timestamp and return an aware UTC datetime."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))

    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"Timestamp is missing a timezone: {value}")

    return parsed.astimezone(UTC)


def open_log_readonly(path: Path) -> sqlite3.Connection:
    """Open the independent pipeline log without creating or modifying it."""
    path = Path(path).resolve()

    if not path.is_file():
        raise FileNotFoundError(f"Pipeline log does not exist: {path}")

    connection = sqlite3.connect(
        path.as_uri() + "?mode=ro",
        uri=True,
        timeout=10,
    )
    connection.row_factory = sqlite3.Row
    return connection


def extract_trigger(detail: str | None) -> str:
    """Read the trigger marker written by the pipeline runner."""
    if not detail:
        return "manual"

    for part in detail.split(";"):
        item = part.strip()
        if item.startswith("trigger="):
            return item.partition("=")[2].strip()

    return "manual"


def read_runs(connection: sqlite3.Connection) -> list[dict]:
    """Group pipeline step records into individual pipeline runs."""
    rows = connection.execute("""
        SELECT run_id, run_time, step, exit_code, detail
        FROM pipeline_run
        ORDER BY run_time, started_at
    """).fetchall()

    runs = {}

    for row in rows:
        run_id = row["run_id"]

        if run_id not in runs:
            runs[run_id] = {
                "run_id": run_id,
                "run_time_text": row["run_time"],
                "run_time": parse_timestamp(row["run_time"]),
                "steps": {},
                "triggers": set(),
            }

        run = runs[run_id]
        run["steps"][row["step"]] = row["exit_code"]
        run["triggers"].add(extract_trigger(row["detail"]))

    result = []

    for run in runs.values():
        run["scheduled"] = "scheduled" in run["triggers"]
        run["successful"] = (
            frozenset(run["steps"]) in EXPECTED_STEP_SETS
            and all(code == 0 for code in run["steps"].values())
        )
        result.append(run)

    return result


def check_last_success(
    connection: sqlite3.Connection,
    now: datetime,
) -> tuple[str, str]:
    """Alarm if no complete scheduled pipeline succeeded recently."""
    runs = read_runs(connection)
    scheduled = [run for run in runs if run["scheduled"]]

    if not scheduled:
        return (
            "ALARM",
            "no scheduled pipeline run is recorded in pipeline_run",
        )

    successful = [
        run for run in scheduled
        if run["successful"]
    ]

    if not successful:
        latest_attempt = max(
            scheduled,
            key=lambda run: run["run_time"],
        )
        return (
            "ALARM",
            "no fully successful scheduled run; latest attempt "
            f"{latest_attempt['run_time_text']} "
            f"(run_id={latest_attempt['run_id']})",
        )

    latest = max(successful, key=lambda run: run["run_time"])
    age_hours = (
        now - latest["run_time"]
    ).total_seconds() / 3600

    if age_hours < -0.05:
        return (
            "ALARM",
            "latest successful scheduled run_time is in the future: "
            f"{latest['run_time_text']}",
        )

    if age_hours > MAX_LAST_SUCCESS_AGE_HOURS:
        return (
            "ALARM",
            f"last successful scheduled run was {age_hours:.1f} hours ago; "
            f"threshold={MAX_LAST_SUCCESS_AGE_HOURS} hours",
        )

    return (
        "PASS",
        f"last successful scheduled run={latest['run_time_text']}; "
        f"age={age_hours:.1f} hours",
    )


def check_run_gaps(
    connection: sqlite3.Connection,
    now: datetime,
) -> tuple[str, str]:
    """Alarm if scheduled full-pipeline attempts have an excessive gap."""
    runs = read_runs(connection)
    scheduled = [
        run for run in runs
        if run["scheduled"]
    ]

    if not scheduled:
        return (
            "ALARM",
            "no scheduled attempts are available for the gap check",
        )

    cutoff = now - timedelta(days=GAP_LOOKBACK_DAYS)

    recent = [
        run["run_time"]
        for run in scheduled
        if cutoff <= run["run_time"] <= now
    ]

    if not recent:
        return (
            "ALARM",
            f"no scheduled attempt in the last {GAP_LOOKBACK_DAYS} days",
        )

    earlier = [
        run["run_time"]
        for run in scheduled
        if run["run_time"] < cutoff
    ]

    timeline = []
    if earlier:
        timeline.append(max(earlier))

    timeline.extend(sorted(set(recent)))

    gaps = []
    for previous, current in zip(timeline, timeline[1:]):
        hours = (current - previous).total_seconds() / 3600
        if hours > MAX_GAP_HOURS:
            gaps.append((previous, current, hours))

    if gaps:
        previous, current, hours = max(gaps, key=lambda item: item[2])
        return (
            "ALARM",
            f"scheduled-run gap={hours:.1f} hours between "
            f"{previous.isoformat()} and {current.isoformat()}; "
            f"threshold={MAX_GAP_HOURS} hours",
        )

    return (
        "PASS",
        f"{len(recent)} scheduled attempt(s) in the last "
        f"{GAP_LOOKBACK_DAYS} days; no gap exceeds "
        f"{MAX_GAP_HOURS} hours",
    )


def expected_weather_periods(now: datetime) -> tuple[list[str], date, date]:
    """Build a UTC hourly calendar for seven finalized New York local dates."""
    today_ny = now.astimezone(NY_TZ).date()
    end_date = today_ny - timedelta(
        days=WEATHER_FINALIZATION_LAG_DAYS
    )
    start_date = end_date - timedelta(days=COMPLETENESS_DAYS - 1)

    start_local = datetime.combine(
        start_date,
        time.min,
    ).replace(tzinfo=NY_TZ)

    end_local = datetime.combine(
        end_date + timedelta(days=1),
        time.min,
    ).replace(tzinfo=NY_TZ)

    current = start_local.astimezone(UTC)
    end_utc = end_local.astimezone(UTC)

    periods = []
    while current < end_utc:
        periods.append(
            current.strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        current += timedelta(hours=1)

    return periods, start_date, end_date


def check_completeness(
    connection: sqlite3.Connection,
    now: datetime,
) -> tuple[str, str]:
    """Check every borough-hour pair in the recent finalized weather calendar."""
    periods, start_date, end_date = expected_weather_periods(now)

    locations = connection.execute("""
        SELECT
            b.borough_name,
            wl.weather_location_id
        FROM weather_locations AS wl
        JOIN boroughs AS b
            ON b.borough_id = wl.borough_id
    """).fetchall()

    location_ids = {
        row["borough_name"].strip().upper(): row["weather_location_id"]
        for row in locations
    }

    actual_boroughs = set(location_ids)
    missing_boroughs = EXPECTED_BOROUGHS - actual_boroughs
    unexpected_boroughs = actual_boroughs - EXPECTED_BOROUGHS

    if missing_boroughs or unexpected_boroughs:
        parts = []

        if missing_boroughs:
            parts.append(
                "missing expected location(s): "
                + ", ".join(sorted(missing_boroughs))
            )

        if unexpected_boroughs:
            parts.append(
                "unexpected location(s): "
                + ", ".join(sorted(unexpected_boroughs))
            )

        return "ALARM", "; ".join(parts)

    rows = connection.execute("""
        SELECT
            b.borough_name,
            o.observed_at_utc
        FROM weather_observations AS o
        JOIN weather_locations AS wl
            ON wl.weather_location_id = o.weather_location_id
        JOIN boroughs AS b
            ON b.borough_id = wl.borough_id
        WHERE o.observed_at_utc >= ?
          AND o.observed_at_utc < ?
    """, (
        periods[0],
        (
            parse_timestamp(periods[-1]) + timedelta(hours=1)
        ).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )).fetchall()

    actual = {
        (
            row["borough_name"].strip().upper(),
            row["observed_at_utc"],
        )
        for row in rows
    }

    expected = {
        (borough, period)
        for borough in EXPECTED_BOROUGHS
        for period in periods
    }

    missing = expected - actual

    if missing:
        samples = sorted(missing)[:5]
        sample_text = ", ".join(
            f"{borough}@{period}"
            for borough, period in samples
        )

        return (
            "ALARM",
            f"{len(missing):,} missing borough-hour observation(s) "
            f"from {start_date} through {end_date}; "
            f"examples: {sample_text}",
        )

    return (
        "PASS",
        f"{len(EXPECTED_BOROUGHS)} boroughs × {len(periods):,} UTC hours "
        f"complete from {start_date} through {end_date}",
    )


def check_freshness(
    connection: sqlite3.Connection,
    now: datetime,
) -> tuple[str, str]:
    """Check latest weather observation age for every expected borough."""
    rows = connection.execute("""
        SELECT
            b.borough_name,
            MAX(o.observed_at_utc) AS latest_observation
        FROM weather_locations AS wl
        JOIN boroughs AS b
            ON b.borough_id = wl.borough_id
        LEFT JOIN weather_observations AS o
            ON o.weather_location_id = wl.weather_location_id
        GROUP BY b.borough_name
    """).fetchall()

    latest_by_borough = {
        row["borough_name"].strip().upper(): row["latest_observation"]
        for row in rows
    }

    problems = []

    for borough in sorted(EXPECTED_BOROUGHS):
        latest_text = latest_by_borough.get(borough)

        if not latest_text:
            problems.append(f"{borough}: no observation")
            continue

        latest = parse_timestamp(latest_text)
        age_days = (now - latest).total_seconds() / 86400

        if age_days < -0.01:
            problems.append(
                f"{borough}: latest observation is {abs(age_days):.2f} "
                "days in the future"
            )
        elif age_days > MAX_WEATHER_AGE_DAYS:
            problems.append(
                f"{borough}: {age_days:.2f} days old"
            )

    if problems:
        return (
            "ALARM",
            "; ".join(problems)
            + f"; threshold={MAX_WEATHER_AGE_DAYS} days",
        )

    ages = []
    for borough in sorted(EXPECTED_BOROUGHS):
        latest_text = latest_by_borough[borough]
        latest = parse_timestamp(latest_text)
        ages.append(
            (now - latest).total_seconds() / 86400
        )

    return (
        "PASS",
        f"latest observation age by borough is within "
        f"{MAX_WEATHER_AGE_DAYS} days; maximum={max(ages):.2f} days",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check pipeline execution and weather-feed health."
    )
    parser.add_argument(
        "--now",
        default=None,
        help="Timezone-aware ISO 8601 monitoring clock; defaults to now.",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="Read-only analytical SQLite database.",
    )
    parser.add_argument(
        "--log-db",
        type=Path,
        default=DEFAULT_LOG_DB_PATH,
        help="Read-only pipeline log database.",
    )

    args = parser.parse_args(argv)

    try:
        now = parse_now(args.now)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    print("M5 PIPELINE MONITOR")
    print("=" * 65)
    print(f"Monitor time (UTC): {now.isoformat()}")

    results = []

    try:
        with closing(open_log_readonly(args.log_db)) as log_connection:
            log_results = [
                (
                    "Last successful scheduled run",
                    check_last_success(log_connection, now),
                ),
                (
                    "Scheduled run gaps",
                    check_run_gaps(log_connection, now),
                ),
            ]
            results.extend(log_results)

    except (OSError, sqlite3.Error, ValueError) as exc:
        results.extend([
            ("Last successful scheduled run", (
                "ALARM",
                f"cannot inspect pipeline log: {type(exc).__name__}: {exc}",
            )),
            ("Scheduled run gaps", (
                "ALARM",
                f"cannot inspect pipeline log: {type(exc).__name__}: {exc}",
            )),
        ])

    try:
        try:
            from src.db import connect
        except ModuleNotFoundError:
            from db import connect

        database_path = args.db
        if not database_path.is_absolute():
            database_path = ROOT / database_path

        with closing(connect(database_path, readonly=True)) as db_connection:
            db_connection.row_factory = sqlite3.Row

            results.extend([
                (
                    "Weather completeness",
                    check_completeness(db_connection, now),
                ),
                (
                    "Weather freshness",
                    check_freshness(db_connection, now),
                ),
            ])

    except (OSError, sqlite3.Error, ValueError) as exc:
        detail = (
            f"cannot inspect analytical database read-only: "
            f"{type(exc).__name__}: {exc}"
        )
        results.extend([
            ("Weather completeness", ("ALARM", detail)),
            ("Weather freshness", ("ALARM", detail)),
        ])

    alarm_count = 0

    print("-" * 65)
    for name, (status, detail) in results:
        print(f"[{status}] {name}: {detail}")
        if status == "ALARM":
            alarm_count += 1

    print("-" * 65)

    if alarm_count:
        print(f"MONITOR ALARM: {alarm_count} check(s) require attention.")
        return 1

    print("MONITOR PASS: all checks are healthy.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
