#!/usr/bin/env python3
"""Refresh the complete Open-Meteo weather snapshot using the pipeline clock."""

import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests


ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw" / "weather"

API_URL = os.environ.get(
    "WEATHER_BASE_URL",
    "https://archive-api.open-meteo.com/v1/archive",
)

DEFAULT_START_DATE = os.environ.get("START_DATE", "2025-10-12")
DEFAULT_LAG_DAYS = int(
    os.environ.get("WEATHER_FINALIZATION_LAG_DAYS", "6")
)

TIMEOUT = float(os.environ.get("REQUEST_TIMEOUT_SECONDS", "120"))
MAX_ATTEMPTS = 5
BACKOFF_SECONDS = 2

TIMEZONE = "America/New_York"
NY_TZ = ZoneInfo(TIMEZONE)
UTC = timezone.utc

HEADERS = {
    "User-Agent": "nyc-311-weather-analysis/2.0",
}

BOROUGHS = [
    ("Bronx", 40.8448, -73.8648),
    ("Brooklyn", 40.6782, -73.9442),
    ("Manhattan", 40.7831, -73.9712),
    ("Queens", 40.7282, -73.7949),
    ("Staten Island", 40.5795, -74.1502),
]

VARIABLES = [
    "temperature_2m",
    "relative_humidity_2m",
    "precipitation",
    "weather_code",
    "wind_speed_10m",
    "wind_direction_10m",
    "cloud_cover",
]


class WeatherIngestionError(Exception):
    """Raised when weather ingestion cannot finish safely."""


def parse_run_time(value: str) -> datetime:
    """Parse an explicitly supplied, timezone-aware pipeline timestamp."""
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise WeatherIngestionError(
            f"Invalid pipeline run time: {value}"
        ) from exc

    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise WeatherIngestionError(
            "Pipeline run time must include a timezone."
        )

    return parsed.astimezone(UTC)


def get_run_time(value: str | None) -> datetime:
    """Get the shared pipeline clock; never invent a local current time."""
    configured = value or os.environ.get("PIPELINE_RUN_TIME")

    if not configured:
        raise WeatherIngestionError(
            "--run-time must be supplied by the pipeline runner."
        )

    return parse_run_time(configured)


def calculate_date_range(
    run_time: datetime,
    start_date: date,
    lag_days: int,
) -> date:
    """Choose the latest safely settled New York local calendar date."""
    if lag_days < 5:
        raise WeatherIngestionError(
            "Weather finalization lag must be at least 5 days."
        )

    local_run_date = run_time.astimezone(NY_TZ).date()
    end_date = local_run_date - timedelta(days=lag_days)

    if end_date < start_date:
        raise WeatherIngestionError(
            f"Calculated end date {end_date} is before start date "
            f"{start_date}."
        )

    return end_date


def request_with_retry(params: dict) -> requests.Response:
    """Request the archive with bounded retries for transient failures."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = requests.get(
                API_URL,
                params=params,
                headers=HEADERS,
                timeout=TIMEOUT,
            )
        except requests.RequestException as exc:
            if attempt == MAX_ATTEMPTS:
                raise WeatherIngestionError(
                    f"Open-Meteo request failed after "
                    f"{MAX_ATTEMPTS} attempts: {exc}"
                ) from exc

            delay = min(BACKOFF_SECONDS * (2 ** (attempt - 1)), 30)
            print(
                f"Network error; retrying in {delay}s "
                f"({attempt}/{MAX_ATTEMPTS}): {exc}",
                flush=True,
            )
            time.sleep(delay)
            continue

        if response.status_code in (401, 403):
            status = response.status_code
            response.close()
            raise WeatherIngestionError(
                f"Open-Meteo access failure: HTTP {status}"
            )

        if response.status_code == 429 or response.status_code >= 500:
            status = response.status_code
            response.close()

            if attempt == MAX_ATTEMPTS:
                raise WeatherIngestionError(
                    f"Open-Meteo returned HTTP {status} after "
                    f"{MAX_ATTEMPTS} attempts."
                )

            delay = min(BACKOFF_SECONDS * (2 ** (attempt - 1)), 30)
            print(
                f"HTTP {status}; retrying in {delay}s "
                f"({attempt}/{MAX_ATTEMPTS})",
                flush=True,
            )
            time.sleep(delay)
            continue

        try:
            response.raise_for_status()
        except requests.RequestException as exc:
            detail = response.text[:1000]
            response.close()
            raise WeatherIngestionError(
                f"Open-Meteo HTTP failure: {exc}; {detail}"
            ) from exc

        return response

    raise WeatherIngestionError(
        "Open-Meteo request failed unexpectedly."
    )


def save_raw_response(content: bytes, run_time: datetime) -> Path:
    """Save the original response without overwriting an existing snapshot."""
    RAW_DIR.mkdir(parents=True, exist_ok=True)

    # Keep the exact filename format required by src/load.py.
    run_id = run_time.strftime("%Y%m%dT%H%M%SZ")
    path = RAW_DIR / f"{run_id}_weather_unix.json"

    try:
        with path.open("xb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())

    except FileExistsError:
        if path.read_bytes() != content:
            raise WeatherIngestionError(
                "A weather raw file already exists for this run time "
                f"with different content: {path}"
            )

        print(
            f"Reusing identical raw file: {path.relative_to(ROOT)}",
            flush=True,
        )

    return path


def trim_payload_to_date_range(
    payload: object,
    start_date: date,
    end_date: date,
) -> list[dict]:
    """Remove the one-day API boundary buffer without changing the raw bytes."""
    if not isinstance(payload, list) or len(payload) != len(BOROUGHS):
        raise WeatherIngestionError(
            f"Expected {len(BOROUGHS)} weather locations before trimming."
        )

    start_local = datetime(
        start_date.year,
        start_date.month,
        start_date.day,
        tzinfo=NY_TZ,
    )
    end_local = datetime(
        (end_date + timedelta(days=1)).year,
        (end_date + timedelta(days=1)).month,
        (end_date + timedelta(days=1)).day,
        tzinfo=NY_TZ,
    )

    start_epoch = int(start_local.astimezone(UTC).timestamp())
    end_epoch = int(end_local.astimezone(UTC).timestamp())

    for (borough, _, _), item in zip(BOROUGHS, payload):
        if not isinstance(item, dict):
            raise WeatherIngestionError(
                f"Invalid response object for {borough} before trimming."
            )

        hourly = item.get("hourly")
        if not isinstance(hourly, dict):
            raise WeatherIngestionError(
                f"Missing hourly object for {borough} before trimming."
            )

        times = hourly.get("time")
        if not isinstance(times, list):
            raise WeatherIngestionError(
                f"Invalid timestamps for {borough} before trimming."
            )

        start_index = next(
            (
                index for index, stamp in enumerate(times)
                if type(stamp) is int and stamp == start_epoch
            ),
            None,
        )

        if start_index is None:
            raise WeatherIngestionError(
                f"{borough}: API response does not contain the required "
                f"local-midnight boundary for {start_date}."
            )

        end_index = next(
            (
                index for index, stamp in enumerate(times)
                if type(stamp) is int and stamp >= end_epoch
            ),
            len(times),
        )

        if end_index <= start_index:
            raise WeatherIngestionError(
                f"{borough}: no hourly observations in the requested period."
            )

        for variable in VARIABLES:
            values = hourly.get(variable)
            if not isinstance(values, list) or len(values) != len(times):
                raise WeatherIngestionError(
                    f"{borough}: invalid original array length for {variable}."
                )

            hourly[variable] = values[start_index:end_index]

        hourly["time"] = times[start_index:end_index]

    return payload


def expected_hour_count(start_date: date, end_date: date) -> int:
    """Count local hourly boundaries while respecting DST transitions."""
    start_local = datetime(
        start_date.year,
        start_date.month,
        start_date.day,
        tzinfo=NY_TZ,
    )

    following_date = end_date + timedelta(days=1)
    end_local = datetime(
        following_date.year,
        following_date.month,
        following_date.day,
        tzinfo=NY_TZ,
    )

    elapsed = (
        end_local.astimezone(UTC) - start_local.astimezone(UTC)
    )

    return int(elapsed.total_seconds() // 3600)


def validate_payload(
    payload: object,
    start_date: date,
    end_date: date,
) -> list[tuple[str, int, datetime, datetime]]:
    """Validate all locations, variables, timestamps, and date coverage."""
    if isinstance(payload, dict) and payload.get("error"):
        raise WeatherIngestionError(
            f"Open-Meteo API error: {payload}"
        )

    responses = payload if isinstance(payload, list) else [payload]

    if len(responses) != len(BOROUGHS):
        raise WeatherIngestionError(
            f"Expected {len(BOROUGHS)} location responses, "
            f"received {len(responses)}."
        )

    expected_hours = expected_hour_count(start_date, end_date)
    reference_times = None
    summaries = []

    for (borough, _, _), item in zip(BOROUGHS, responses):
        if not isinstance(item, dict):
            raise WeatherIngestionError(
                f"Invalid response object for {borough}."
            )

        if item.get("error"):
            raise WeatherIngestionError(
                f"API error for {borough}: {item}"
            )

        hourly = item.get("hourly")

        if not isinstance(hourly, dict):
            raise WeatherIngestionError(
                f"Missing hourly object for {borough}."
            )

        times = hourly.get("time")

        if not isinstance(times, list) or not times:
            raise WeatherIngestionError(
                f"No hourly timestamps returned for {borough}."
            )

        try:
            unix_times = [int(value) for value in times]
        except (TypeError, ValueError) as exc:
            raise WeatherIngestionError(
                f"Invalid Unix timestamp in {borough} response."
            ) from exc

        if any(
            current - previous != 3600
            for previous, current in zip(
                unix_times,
                unix_times[1:],
            )
        ):
            raise WeatherIngestionError(
                f"Timestamps are not consecutive hourly values "
                f"for {borough}."
            )

        if len(unix_times) != expected_hours:
            raise WeatherIngestionError(
                f"{borough} returned {len(unix_times):,} hours; "
                f"expected {expected_hours:,} for "
                f"{start_date} through {end_date}."
            )

        first_local = datetime.fromtimestamp(
            unix_times[0], UTC
        ).astimezone(NY_TZ)

        last_local = datetime.fromtimestamp(
            unix_times[-1], UTC
        ).astimezone(NY_TZ)

        if first_local.date() != start_date:
            raise WeatherIngestionError(
                f"{borough} starts on {first_local.date()}, "
                f"not {start_date}."
            )

        if last_local.date() != end_date:
            raise WeatherIngestionError(
                f"{borough} ends on {last_local.date()}, "
                f"not {end_date}."
            )

        if reference_times is None:
            reference_times = unix_times
        elif unix_times != reference_times:
            raise WeatherIngestionError(
                f"Hourly timestamps do not align across boroughs: "
                f"{borough}."
            )

        for variable in VARIABLES:
            values = hourly.get(variable)

            if (
                not isinstance(values, list)
                or len(values) != len(unix_times)
            ):
                raise WeatherIngestionError(
                    f"Invalid array length for {borough}: {variable}."
                )

        summaries.append(
            (borough, len(unix_times), first_local, last_local)
        )

    return summaries


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Refresh the complete Open-Meteo weather snapshot."
    )
    parser.add_argument(
        "--run-time",
        default=None,
        help="Shared pipeline time in timezone-aware ISO 8601 format.",
    )
    parser.add_argument(
        "--start-date",
        default=DEFAULT_START_DATE,
        help="Inclusive New York local start date (YYYY-MM-DD).",
    )
    parser.add_argument(
        "--lag-days",
        type=int,
        default=DEFAULT_LAG_DAYS,
        help="Conservative archive finalization lag; minimum 5 days.",
    )

    args = parser.parse_args(argv)

    try:
        run_time = get_run_time(args.run_time)
        start_date = date.fromisoformat(args.start_date)

        if TIMEOUT <= 0:
            raise WeatherIngestionError(
                "REQUEST_TIMEOUT_SECONDS must be positive."
            )

        end_date = calculate_date_range(
            run_time,
            start_date,
            args.lag_days,
        )

        # Open-Meteo omits the first local-midnight hour at this
        # archive boundary. Request one preceding day as a buffer.
        request_start_date = start_date - timedelta(days=1)

        params = {
            "latitude": ",".join(
                str(point[1]) for point in BOROUGHS
            ),
            "longitude": ",".join(
                str(point[2]) for point in BOROUGHS
            ),
            "start_date": request_start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "hourly": ",".join(VARIABLES),
            "timezone": TIMEZONE,
            "timeformat": "unixtime",
            "temperature_unit": "celsius",
            "wind_speed_unit": "kmh",
            "precipitation_unit": "mm",
        }

        print("\nOpen-Meteo full weather refresh", flush=True)
        print(f"Run time (UTC): {run_time.isoformat()}", flush=True)
        print(f"Required data start date: {start_date}", flush=True)
        print(f"API request start date (boundary buffer): {request_start_date}", flush=True)
        print(f"End date: {end_date}", flush=True)
        print(f"Finalization lag: {args.lag_days} days", flush=True)
        print(f"Timezone: {TIMEZONE}", flush=True)
        print(f"Locations: {len(BOROUGHS)}", flush=True)
        print(f"Hourly variables: {', '.join(VARIABLES)}", flush=True)

        response = request_with_retry(params)

        try:
            raw_content = response.content
        finally:
            response.close()

        # Validate the response before landing it as the newest raw snapshot.
        try:
            payload = json.loads(raw_content)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WeatherIngestionError(
                "Open-Meteo returned invalid JSON."
            ) from exc

        payload = trim_payload_to_date_range(
            payload,
            start_date,
            end_date,
        )

        summaries = validate_payload(
            payload,
            start_date,
            end_date,
        )

        # Preserve the original response bytes after successful validation.
        raw_path = save_raw_response(raw_content, run_time)
        print(f"Raw response saved: {raw_path.relative_to(ROOT)}", flush=True)

        print("\nWeather response validation", flush=True)

        for borough, count, first_local, last_local in summaries:
            print(
                f"{borough}: {count:,} hourly rows; "
                f"{first_local.isoformat()} to "
                f"{last_local.isoformat()}",
                flush=True,
            )

        print("\nOpen-Meteo ingestion completed successfully.", flush=True)
        print(
            "The complete weather snapshot is ready for the database loader.",
            flush=True,
        )
        return 0

    except (
        WeatherIngestionError,
        ValueError,
        OSError,
        requests.RequestException,
    ) as exc:
        print(
            f"\nOPEN-METEO INGESTION FAILED: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
