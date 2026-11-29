#!/usr/bin/env python3
"""Incremental NYC 311 ingestion using Socrata system update timestamps."""

import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests


ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw" / "nyc311"
STATE_DIR = ROOT / "data" / "state"

STATE_PATH = STATE_DIR / "nyc311_watermark.json"
CHECKPOINT_PATH = STATE_DIR / "nyc311_checkpoint.json"

DEFAULT_URL = "https://data.cityofnewyork.us/resource/erm2-nwe9.json"

# Earliest retrieval time in the verified M1 database.
# The overlap is subtracted from this initial watermark.
DEFAULT_INITIAL_WATERMARK = "2026-10-11T12:34:09.616565Z"

DEFAULT_OVERLAP_HOURS = 24
DEFAULT_PAGE_SIZE = 20_000
DEFAULT_MAX_CATCHUP_RECORDS = 1_500_000

MAX_PAGE_SIZE = 50_000
MAX_ATTEMPTS = 5
BACKOFF_SECONDS = 2

HEADERS = {"User-Agent": "nyc-311-weather-analysis/2.0"}
UTC = timezone.utc


class IngestionError(Exception):
    """Raised when ingestion cannot be completed safely."""


def canonical_utc(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("An aware datetime is required.")

    return (
        value.astimezone(UTC)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))

    if parsed.tzinfo is None:
        raise ValueError(f"Timestamp lacks timezone: {value}")

    return parsed.astimezone(UTC)


def get_run_time(value: str | None) -> str:
    if value:
        return canonical_utc(parse_utc(value))

    configured = os.environ.get("PIPELINE_RUN_TIME")

    if configured:
        return canonical_utc(parse_utc(configured))

    raise IngestionError(
        "--run-time must be supplied by the pipeline runner."
    )


def get_run_id(run_time: str) -> str:
    """Use the pipeline clock for deterministic raw filenames."""
    return parse_utc(run_time).strftime("%Y%m%dT%H%M%S_%fZ")


def quote_soql(value: str) -> str:
    """Escape a string literal in a SoQL expression."""
    return "'" + value.replace("'", "''") + "'"


def atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")

    with temporary.open("w", encoding="utf-8") as output:
        json.dump(payload, output, indent=2)
        output.write("\n")
        output.flush()
        os.fsync(output.fileno())

    os.replace(temporary, path)


def request_with_retry(url: str, params: dict) -> requests.Response:
    timeout = float(
        os.environ.get("REQUEST_TIMEOUT_SECONDS", "120")
    )

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = requests.get(
                url,
                params=params,
                headers=HEADERS,
                timeout=timeout,
            )
        except requests.RequestException as exc:
            if attempt == MAX_ATTEMPTS:
                raise IngestionError(
                    f"NYC 311 request failed after {MAX_ATTEMPTS} "
                    f"attempts: {exc}"
                ) from exc

            delay = BACKOFF_SECONDS * (2 ** (attempt - 1))
            print(
                f"Network error; retrying in {delay}s "
                f"({attempt}/{MAX_ATTEMPTS})",
                flush=True,
            )
            time.sleep(delay)
            continue

        if response.status_code in (401, 403):
            status = response.status_code
            response.close()
            raise IngestionError(
                f"NYC 311 authentication/access failure: HTTP {status}"
            )

        if response.status_code == 429 or response.status_code >= 500:
            status = response.status_code
            response.close()

            if attempt == MAX_ATTEMPTS:
                raise IngestionError(
                    f"NYC 311 returned HTTP {status} after "
                    f"{MAX_ATTEMPTS} attempts."
                )

            delay = BACKOFF_SECONDS * (2 ** (attempt - 1))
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
            raise IngestionError(
                f"NYC 311 HTTP failure: {exc}; {detail}"
            ) from exc

        return response

    raise IngestionError("NYC 311 request failed unexpectedly.")


def read_response(response: requests.Response) -> list[dict]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise IngestionError(
            "NYC 311 returned invalid JSON."
        ) from exc
    finally:
        response.close()

    if isinstance(payload, dict) and payload.get("error"):
        raise IngestionError(f"NYC 311 API error: {payload}")

    if not isinstance(payload, list):
        raise IngestionError("Expected a JSON array from NYC 311.")

    for index, record in enumerate(payload):
        if not isinstance(record, dict):
            raise IngestionError(
                f"Record {index} is not a JSON object."
            )

        for field in ("unique_key", ":updated_at", "created_date"):
            if record.get(field) is None:
                raise IngestionError(
                    f"Record {index} is missing {field}."
                )

    return payload


def save_raw_page(
    content: bytes,
    run_id: str,
    offset: int,
) -> Path:
    RAW_DIR.mkdir(parents=True, exist_ok=True)

    path = RAW_DIR / f"{run_id}_offset_{offset}.json"

    try:
        with path.open("xb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
    except FileExistsError:
        if path.read_bytes() != content:
            raise IngestionError(
                f"Raw file already exists with different content: {path}"
            )
        print(f"Reusing identical raw file: {path.relative_to(ROOT)}")

    return path


def build_base_where(
    start_date: date,
    window_start: str,
    run_time: str,
    complaint_types: list[str],
) -> str:
    clauses = [
        f":updated_at >= {quote_soql(window_start)}",
        f":updated_at <= {quote_soql(run_time)}",
        (
            "created_date >= "
            + quote_soql(start_date.isoformat() + "T00:00:00")
        ),
    ]

    if complaint_types:
        types = ", ".join(quote_soql(item) for item in complaint_types)
        clauses.append(f"complaint_type IN ({types})")

    return " AND ".join(clauses)


def validate_page(
    records: list[dict],
    previous_updated_at: str | None,
    previous_unique_key: str | None,
) -> None:
    previous_pair = None

    if previous_updated_at is not None:
        previous_pair = (
            parse_utc(previous_updated_at),
            previous_unique_key,
        )

    for record in records:
        pair = (
            parse_utc(str(record[":updated_at"])),
            str(record["unique_key"]),
        )

        if previous_pair is not None and pair <= previous_pair:
            raise IngestionError(
                "Pagination order is not strictly increasing. "
                f"Previous={previous_pair}; current={pair}"
            )

        previous_pair = pair


def load_json_state(path: Path) -> dict | None:
    if not path.exists():
        return None

    try:
        with path.open(encoding="utf-8") as source:
            result = json.load(source)
    except (OSError, json.JSONDecodeError) as exc:
        raise IngestionError(
            f"Cannot read state file {path}: {exc}"
        ) from exc

    if not isinstance(result, dict):
        raise IngestionError(f"Invalid state file: {path}")

    return result


def ingest(
    run_time: str,
    start_date: date,
    page_size: int,
    overlap_hours: int,
    max_records: int,
    base_url: str,
) -> tuple[int, int]:
    complaint_types = [
        item.strip()
        for item in os.environ.get(
            "NYC311_COMPLAINT_TYPES", ""
        ).split(",")
        if item.strip()
    ]

    config = {
        "base_url": base_url,
        "start_date": start_date.isoformat(),
        "complaint_types": complaint_types,
        "overlap_hours": overlap_hours,
    }

    STATE_DIR.mkdir(parents=True, exist_ok=True)

    state = load_json_state(STATE_PATH)
    checkpoint = load_json_state(CHECKPOINT_PATH)

    if state is not None and state.get("config") != config:
        raise IngestionError(
            "Watermark configuration differs from the current "
            "configuration. Review data/state/ before continuing."
        )

    if checkpoint is not None and checkpoint.get("config") != config:
        raise IngestionError(
            "Checkpoint configuration differs from the current "
            "configuration. Do not discard the checkpoint automatically."
        )

    if checkpoint is not None:
        window_start = checkpoint["window_start"]
        last_updated_at = checkpoint["last_updated_at"]
        last_unique_key = checkpoint["last_unique_key"]
        offset = int(checkpoint["next_offset"])

        print(
            "Resuming previous catch-up from "
            f"{last_updated_at}, unique_key={last_unique_key}",
            flush=True,
        )
    else:
        if state is not None:
            watermark = state["watermark"]
        else:
            watermark = os.environ.get(
                "NYC311_INITIAL_WATERMARK",
                DEFAULT_INITIAL_WATERMARK,
            )

        window_start = canonical_utc(
            parse_utc(watermark) - timedelta(hours=overlap_hours)
        )

        last_updated_at = None
        last_unique_key = None
        offset = 0

    if parse_utc(run_time) < parse_utc(window_start):
        raise IngestionError(
            "Pipeline run time is earlier than the ingestion window."
        )

    base_where = build_base_where(
        start_date,
        window_start,
        run_time,
        complaint_types,
    )

    print("\nNYC 311 incremental ingestion", flush=True)
    print(f"Start date: {start_date}", flush=True)
    print(f"Window start: {window_start}", flush=True)
    print(f"Run time: {run_time}", flush=True)
    print(f"Overlap: {overlap_hours} hours", flush=True)
    print(f"Page size: {page_size}", flush=True)
    print(f"Catch-up limit: {max_records:,}", flush=True)

    total_records = 0
    total_pages = 0

    while True:
        remaining = max_records - total_records

        # Never request more than the remaining capacity.
        # At the limit, request one record to detect unfinished work.
        request_limit = min(page_size, remaining) if remaining else 1

        clauses = [base_where]

        if last_updated_at is not None:
            clauses.append(
                "("
                f":updated_at > {quote_soql(last_updated_at)} "
                "OR ("
                f":updated_at = {quote_soql(last_updated_at)} "
                "AND "
                f"unique_key > {quote_soql(str(last_unique_key))}"
                ")"
                ")"
            )

        params = {
            "$select": ":*, *",
            "$where": " AND ".join(clauses),
            "$order": ":updated_at ASC, unique_key ASC",
            "$limit": request_limit,
        }

        response = request_with_retry(base_url, params)
        raw_content = response.content
        records = read_response(response)

        if not records:
            break

        validate_page(records, last_updated_at, last_unique_key)

        if remaining == 0:
            raise IngestionError(
                f"Catch-up limit of {max_records:,} reached. "
                "Checkpoint preserved; resume in the next run."
            )

        if len(records) > request_limit:
            raise IngestionError(
                "API returned more records than the requested page limit."
            )

        page_run_id = get_run_id(run_time)

        saved_path = save_raw_page(
            raw_content,
            page_run_id,
            offset,
        )

        last_record = records[-1]
        last_updated_at = str(last_record[":updated_at"])
        last_unique_key = str(last_record["unique_key"])

        offset += len(records)
        total_records += len(records)
        total_pages += 1

        checkpoint_data = {
            "version": 2,
            "config": config,
            "window_start": window_start,
            "last_updated_at": last_updated_at,
            "last_unique_key": last_unique_key,
            "next_offset": offset,
        }

        atomic_write_json(CHECKPOINT_PATH, checkpoint_data)

        print(
            f"Page {total_pages}: {len(records):,} records; "
            f"total this run={total_records:,}; "
            f"saved={saved_path.relative_to(ROOT)}",
            flush=True,
        )

        if len(records) < request_limit:
            break

        time.sleep(0.2)

    if total_records == 0 and state is None and checkpoint is None:
        raise IngestionError(
            "The initial NYC 311 catch-up returned zero records."
        )

    # Advance the successful watermark only after the entire query
    # window has been downloaded and all raw pages have been saved.
    state_data = {
        "version": 2,
        "config": config,
        "watermark": run_time,
        "last_successful_run_time": run_time,
    }

    atomic_write_json(STATE_PATH, state_data)

    if CHECKPOINT_PATH.exists():
        CHECKPOINT_PATH.unlink()

    print("\nNYC 311 ingestion completed successfully.", flush=True)
    print(f"Records saved this run: {total_records:,}", flush=True)
    print(f"Pages saved: {total_pages}", flush=True)
    print(f"New successful watermark: {run_time}", flush=True)

    return total_records, total_pages


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Incremental NYC 311 ingestion."
    )
    parser.add_argument("--run-time", default=None)
    parser.add_argument(
        "--start-date",
        default=os.environ.get("START_DATE", "2025-10-12"),
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=int(
            os.environ.get(
                "NYC311_PAGE_SIZE", str(DEFAULT_PAGE_SIZE)
            )
        ),
    )
    parser.add_argument(
        "--overlap-hours",
        type=int,
        default=int(
            os.environ.get(
                "NYC311_OVERLAP_HOURS",
                str(DEFAULT_OVERLAP_HOURS),
            )
        ),
    )
    parser.add_argument(
        "--max-records",
        type=int,
        default=int(
            os.environ.get(
                "NYC311_MAX_CATCHUP_RECORDS",
                str(DEFAULT_MAX_CATCHUP_RECORDS),
            )
        ),
    )

    args = parser.parse_args()

    try:
        start_date = date.fromisoformat(args.start_date)
        run_time = get_run_time(args.run_time)

        if not 1 <= args.page_size <= MAX_PAGE_SIZE:
            raise IngestionError(
                f"Page size must be between 1 and {MAX_PAGE_SIZE}."
            )

        if args.overlap_hours < 0:
            raise IngestionError("Overlap cannot be negative.")

        if args.max_records < 1:
            raise IngestionError("Maximum records must be positive.")

        base_url = os.environ.get("NYC311_BASE_URL", DEFAULT_URL)

        ingest(
            run_time=run_time,
            start_date=start_date,
            page_size=args.page_size,
            overlap_hours=args.overlap_hours,
            max_records=args.max_records,
            base_url=base_url,
        )

        return 0

    except (
        IngestionError,
        ValueError,
        OSError,
        requests.RequestException,
    ) as exc:
        print(
            f"\nNYC 311 INGESTION FAILED: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
