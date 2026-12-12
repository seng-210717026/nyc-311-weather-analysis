#!/usr/bin/env python3
"""Run M6 failure drills against a temporary copy of the production database."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
VALIDATOR = SRC / "validate_serving.py"
EVIDENCE = ROOT / "docs/evidence/m6_failure_drills.txt"

sys.path.insert(0, str(SRC))
import build_serving as builder  # noqa: E402

SERVING_TABLES = (
    "dim_date",
    "dim_borough",
    "fact_borough_day",
    "fact_borough_hour",
)


def read_one(db: Path, sql: str, params: tuple = ()) -> tuple:
    con = sqlite3.connect(str(db), timeout=120)
    try:
        row = con.execute(sql, params).fetchone()
        if row is None:
            raise RuntimeError(f"Expected a source row for query: {sql}")
        return tuple(row)
    finally:
        con.close()


def execute_updates(db: Path, updates: list[tuple[str, tuple]]) -> None:
    """Apply a group of exact-one-row updates in a single transaction."""
    con = sqlite3.connect(str(db), timeout=120)
    con.execute("PRAGMA foreign_keys = OFF")
    try:
        for sql, params in updates:
            cur = con.execute(sql, params)
            if cur.rowcount != 1:
                raise RuntimeError(
                    f"Expected one updated row, got {cur.rowcount}: {sql}"
                )
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def inject_request_total(db: Path):
    borough_key, date_key, old_count = read_one(
        db,
        """
        SELECT borough_key, date_key, request_count
        FROM fact_borough_day
        WHERE request_count > 0
        ORDER BY date_key, borough_key
        LIMIT 1
        """,
    )
    execute_updates(db, [
        (
            """
            UPDATE fact_borough_day SET request_count = ?
            WHERE borough_key = ? AND date_key = ?
            """,
            (old_count + 1, borough_key, date_key),
        )
    ])

    def restore():
        execute_updates(db, [
            (
                """
                UPDATE fact_borough_day SET request_count = ?
                WHERE borough_key = ? AND date_key = ?
                """,
                (old_count, borough_key, date_key),
            )
        ])

    return restore


def inject_request_transfer(db: Path, table: str, pk_columns: tuple[str, ...]):
    allowed_keys = {
        "fact_borough_day": ("borough_key", "date_key"),
        "fact_borough_hour": ("borough_key", "date_key", "local_hour"),
    }
    if table not in allowed_keys or pk_columns != allowed_keys[table]:
        raise ValueError("Unexpected fact table or primary-key identifier set.")

    # Table and column identifiers below come from this fixed allow-list, not values.
    columns = ", ".join((*pk_columns, "request_count"))
    order = ", ".join(pk_columns)
    rows = read_two = None

    con = sqlite3.connect(str(db), timeout=120)
    try:
        # `{table}`, `{columns}`, and `{order}` are allow-listed identifiers,
        # not values; any future data values must be bound with SQL placeholders.
        read_two = con.execute(
            f"""
            SELECT {columns}
            FROM {table}
            WHERE request_count > 0
            ORDER BY {order}
            LIMIT 2
            """
        ).fetchall()
    finally:
        con.close()

    if len(read_two) != 2:
        raise RuntimeError(f"Not enough populated rows in {table}.")

    originals = []
    updates = []
    where = " AND ".join(f"{column} = ?" for column in pk_columns)

    for index, row in enumerate(read_two):
        keys = tuple(row[:-1])
        old_count = int(row[-1])
        new_count = old_count + (1 if index == 0 else -1)
        originals.append((keys, old_count))
        # `{table}` and `{where}` contain only allow-listed identifiers;
        # the updated request count and primary-key values remain bound parameters.
        updates.append((
            f"UPDATE {table} SET request_count = ? WHERE {where}",
            (new_count, *keys),
        ))

    execute_updates(db, updates)

    def restore():
        execute_updates(db, [
            (
                f"UPDATE {table} SET request_count = ? WHERE {where}",
                (old_count, *keys),
            )
            for keys, old_count in originals
        ])

    return restore


def inject_weather_total(db: Path):
    borough_key, date_key, old_count = read_one(
        db,
        """
        SELECT borough_key, date_key, observed_weather_hours
        FROM fact_borough_day
        WHERE observed_weather_hours > 0
        ORDER BY date_key, borough_key
        LIMIT 1
        """,
    )
    execute_updates(db, [
        (
            """
            UPDATE fact_borough_day SET observed_weather_hours = ?
            WHERE borough_key = ? AND date_key = ?
            """,
            (old_count + 1, borough_key, date_key),
        )
    ])

    def restore():
        execute_updates(db, [
            (
                """
                UPDATE fact_borough_day SET observed_weather_hours = ?
                WHERE borough_key = ? AND date_key = ?
                """,
                (old_count, borough_key, date_key),
            )
        ])

    return restore


def inject_dimension_coverage(db: Path):
    borough_key, date_key = read_one(
        db,
        """
        SELECT borough_key, date_key
        FROM fact_borough_day
        ORDER BY date_key, borough_key
        LIMIT 1
        """,
    )
    max_date_key = int(read_one(
        db, "SELECT COALESCE(MAX(date_key), 0) FROM dim_date"
    )[0])
    invalid_date_key = max_date_key + 999999

    execute_updates(db, [
        (
            """
            UPDATE fact_borough_day SET date_key = ?
            WHERE borough_key = ? AND date_key = ?
            """,
            (invalid_date_key, borough_key, date_key),
        )
    ])

    def restore():
        execute_updates(db, [
            (
                """
                UPDATE fact_borough_day SET date_key = ?
                WHERE borough_key = ? AND date_key = ?
                """,
                (date_key, borough_key, invalid_date_key),
            )
        ])

    return restore


def inject_date_gap(db: Path):
    date_key, old_date = read_one(
        db,
        """
        SELECT date_key, local_date
        FROM dim_date
        ORDER BY local_date DESC
        LIMIT 1
        """,
    )
    replacement = "2099-12-31"

    existing = read_one(
        db,
        "SELECT COUNT(*) FROM dim_date WHERE local_date = ?",
        (replacement,),
    )[0]
    if existing:
        raise RuntimeError(f"Replacement date already exists: {replacement}")

    execute_updates(db, [
        (
            "UPDATE dim_date SET local_date = ? WHERE date_key = ?",
            (replacement, date_key),
        )
    ])

    def restore():
        execute_updates(db, [
            (
                "UPDATE dim_date SET local_date = ? WHERE date_key = ?",
                (old_date, date_key),
            )
        ])

    return restore


def inject_additive_error(db: Path):
    borough_key, date_key, old_sum = read_one(
        db,
        """
        SELECT f.borough_key, f.date_key, f.temperature_sum
        FROM fact_borough_day f
        JOIN dim_borough b USING (borough_key)
        JOIN dim_date d USING (date_key)
        WHERE f.temperature_count > 0
        ORDER BY d.local_date, b.borough_id
        LIMIT 1
        """,
    )
    new_sum = float(old_sum) + 7.125

    execute_updates(db, [
        (
            """
            UPDATE fact_borough_day SET temperature_sum = ?
            WHERE borough_key = ? AND date_key = ?
            """,
            (new_sum, borough_key, date_key),
        )
    ])

    def restore():
        execute_updates(db, [
            (
                """
                UPDATE fact_borough_day SET temperature_sum = ?
                WHERE borough_key = ? AND date_key = ?
                """,
                (old_sum, borough_key, date_key),
            )
        ])

    return restore



def inject_wind_direction_error(db: Path):
    borough_key, date_key, old_sum = read_one(
        db,
        """
        SELECT borough_key, date_key, wind_direction_sin_sum
        FROM fact_borough_day
        WHERE wind_direction_count > 0
        ORDER BY date_key, borough_key
        LIMIT 1
        """,
    )

    new_sum = float(old_sum) + 0.375

    execute_updates(db, [
        (
            """
            UPDATE fact_borough_day SET wind_direction_sin_sum = ?
            WHERE borough_key = ? AND date_key = ?
            """,
            (new_sum, borough_key, date_key),
        )
    ])

    def restore():
        execute_updates(db, [
            (
                """
                UPDATE fact_borough_day SET wind_direction_sin_sum = ?
                WHERE borough_key = ? AND date_key = ?
                """,
                (old_sum, borough_key, date_key),
            )
        ])

    return restore


def inject_foreign_key_error(db: Path):
    borough_key, date_key, local_hour = read_one(
        db,
        """
        SELECT borough_key, date_key, local_hour
        FROM fact_borough_hour
        ORDER BY date_key, borough_key, local_hour
        LIMIT 1
        """,
    )
    max_borough_key = int(read_one(
        db, "SELECT COALESCE(MAX(borough_key), 0) FROM dim_borough"
    )[0])
    invalid_borough_key = max_borough_key + 999999

    execute_updates(db, [
        (
            """
            UPDATE fact_borough_hour SET borough_key = ?
            WHERE borough_key = ? AND date_key = ? AND local_hour = ?
            """,
            (invalid_borough_key, borough_key, date_key, local_hour),
        )
    ])

    def restore():
        execute_updates(db, [
            (
                """
                UPDATE fact_borough_hour SET borough_key = ?
                WHERE borough_key = ? AND date_key = ? AND local_hour = ?
                """,
                (borough_key, invalid_borough_key, date_key, local_hour),
            )
        ])

    return restore


def run_validator(db: Path) -> subprocess.CompletedProcess:
    print("  Running the real serving validator...", flush=True)
    return subprocess.run(
        [
            sys.executable,
            str(VALIDATOR),
            "--db",
            str(db),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def output_text(result: subprocess.CompletedProcess) -> str:
    return (result.stdout or "") + (result.stderr or "")


def check_validator_failure(
    name: str,
    result: subprocess.CompletedProcess,
    markers: tuple[str, ...],
) -> str:
    output = output_text(result)

    if result.returncode != 1:
        raise AssertionError(
            f"{name}: expected validator exit code 1, "
            f"received {result.returncode}.\n{output}"
        )

    if "STOP" not in output.upper():
        raise AssertionError(f"{name}: validator output contains no STOP.\n{output}")

    missing = [marker for marker in markers if marker.lower() not in output.lower()]
    if missing:
        raise AssertionError(
            f"{name}: expected diagnostic marker(s) missing: {missing}\n{output}"
        )

    return output


def run_failure_case(
    db: Path,
    report: list[str],
    name: str,
    inject,
    markers: tuple[str, ...],
) -> None:
    print(f"\n[DRILL] {name}", flush=True)
    restore = inject(db)

    try:
        result = run_validator(db)
        output = check_validator_failure(name, result, markers)
    finally:
        # Restore the exact original values even if the validator assertion fails.
        restore()

    report.extend([
        "",
        f"DRILL: {name}",
        "Expected validator exit code: 1",
        f"Actual validator exit code: {result.returncode}",
        "Expected diagnostic markers: " + "; ".join(markers),
        "Validator output:",
        output.rstrip(),
        "RESULT: PASS — corruption was detected and the original values were restored.",
    ])
    print("  PASS: validator rejected the injected corruption.", flush=True)


def duplicate_primary_key_drill(db: Path) -> str:
    con = sqlite3.connect(str(db), timeout=120)
    con.execute("PRAGMA foreign_keys = OFF")

    try:
        columns = con.execute(
            'PRAGMA table_info("fact_borough_hour")'
        ).fetchall()
        names = [row[1] for row in columns]

        row = con.execute(
            "SELECT * FROM fact_borough_hour LIMIT 1"
        ).fetchone()
        if row is None:
            raise RuntimeError("fact_borough_hour is empty.")

        quoted_columns = ", ".join(
            '"' + name.replace('"', '""') + '"' for name in names
        )
        placeholders = ", ".join("?" for _ in names)

        try:
            con.execute(
                f"""
                INSERT INTO fact_borough_hour ({quoted_columns})
                VALUES ({placeholders})
                """,
                tuple(row),
            )
        except sqlite3.IntegrityError as exc:
            message = str(exc)
            if "unique constraint failed" not in message.lower() and \
                    "primary key" not in message.lower():
                raise
            return message
        else:
            con.rollback()
            raise AssertionError(
                "SQLite unexpectedly accepted a duplicate fact_borough_hour row."
            )
    finally:
        con.rollback()
        con.close()


def serving_hashes(db: Path) -> dict[str, tuple[int, str]]:
    uri = db.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=120)
    con.row_factory = sqlite3.Row
    hashes = {}

    try:
        for table in SERVING_TABLES:
            # Table identifiers are selected from SERVING_TABLES; schema-derived
            # primary-key identifiers are quoted before use in dynamic SQL.
            quoted = '"' + table.replace('"', '""') + '"'
            schema_row = con.execute(
                """
                SELECT sql FROM sqlite_master
                WHERE type = 'table' AND name = ?
                """,
                (table,),
            ).fetchone()

            if schema_row is None:
                raise RuntimeError(f"Missing serving table: {table}")

            schema = schema_row["sql"] or ""
            columns = con.execute(f"PRAGMA table_info({quoted})").fetchall()
            pk_columns = [
                row["name"]
                for row in sorted(columns, key=lambda item: item["pk"])
                if row["pk"]
            ]
            if not pk_columns:
                raise RuntimeError(f"{table} has no declared primary key.")

            order = ", ".join(
                '"' + name.replace('"', '""') + '"'
                for name in pk_columns
            )

            digest = hashlib.sha256()
            digest.update(schema.encode("utf-8"))
            digest.update(b"\0")

            count = 0
            for row in con.execute(f"SELECT * FROM {quoted} ORDER BY {order}"):
                values = []
                for value in row:
                    if isinstance(value, bytes):
                        values.append({"blob_hex": value.hex()})
                    else:
                        values.append(value)

                encoded = json.dumps(
                    values,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    allow_nan=False,
                )
                digest.update(encoded.encode("utf-8"))
                digest.update(b"\n")
                count += 1

            hashes[table] = (count, digest.hexdigest())

    finally:
        con.close()

    return hashes


class InjectedBuildFailure(RuntimeError):
    pass


def run_build_rollback_drill(db: Path) -> tuple[dict, dict]:
    before = serving_hashes(db)
    original = builder.create_date_dimension

    def fail_after_date_dimension(con, start_day, end_day):
        original(con, start_day, end_day)
        raise InjectedBuildFailure(
            "Intentional failure after dim_date creation."
        )

    builder.create_date_dimension = fail_after_date_dimension

    try:
        try:
            builder.build_serving(db)
        except InjectedBuildFailure:
            pass
        else:
            raise AssertionError(
                "The injected build failure did not interrupt the serving build."
            )
    finally:
        builder.create_date_dimension = original

    after = serving_hashes(db)
    if before != after:
        raise AssertionError(
            "Serving-table hashes changed after the failed build; rollback failed."
        )

    return before, after


def write_evidence(lines: list[str]) -> None:
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")



def circular_direction_smoke_test() -> float:
    """Check wrap-around behavior at north (359/1 degrees and 0/360)."""
    sin_359, cos_359 = builder.direction_components(359.0)
    sin_1, cos_1 = builder.direction_components(1.0)

    mean = math.degrees(
        math.atan2(sin_359 + sin_1, cos_359 + cos_1)
    ) % 360.0

    if math.isclose(mean, 0.0, abs_tol=1e-10) or math.isclose(
        mean, 360.0, abs_tol=1e-10
    ):
        mean = 0.0

    distance_from_north = min(mean, 360.0 - mean)
    if distance_from_north > 1e-9:
        raise AssertionError(
            f"359/1 degree circular mean should be near north, got {mean}."
        )

    sin_0, cos_0 = builder.direction_components(0.0)
    sin_360, cos_360 = builder.direction_components(360.0)

    if not (
        math.isclose(sin_0, sin_360, abs_tol=1e-12)
        and math.isclose(cos_0, cos_360, abs_tol=1e-12)
    ):
        raise AssertionError("0 and 360 degrees must represent the same direction.")

    return mean


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run real M6 validator and serving-build failure drills."
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=ROOT / "data/nyc311_weather.db",
        help="Source database; never modified by this script.",
    )
    args = parser.parse_args()

    source_db = args.db.resolve()
    report = [
        "M6 REAL VALIDATOR FAILURE DRILLS",
        f"Source database: {source_db}",
        "All injected mutations are applied only to a temporary database copy.",
        "Each validator failure drill restores its original values before continuing.",
    ]

    try:
        edge_mean = circular_direction_smoke_test()
        report.extend([
            "",
            "CIRCULAR DIRECTION EDGE-CASE TEST",
            "359 and 1 degrees produce a mean at north.",
            "0 and 360 degrees produce identical components.",
            f"Calculated 359/1 degree mean: {edge_mean:.12f} degrees.",
            "RESULT: PASS",
        ])
        print(
            f"[PASS] Circular direction edge cases; 359/1 mean={edge_mean:.12f} degrees.",
            flush=True,
        )

        if not source_db.is_file():
            raise FileNotFoundError(source_db)

        lock_file = ROOT / "data/pipeline.lock"
        if lock_file.exists():
            raise RuntimeError(
                f"Pipeline lock exists: {lock_file}. Stop the pipeline before testing."
            )

        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(source_db) + suffix)
            if sidecar.exists():
                raise RuntimeError(
                    f"SQLite sidecar exists: {sidecar}. "
                    "Do not copy the database while sidecars are present."
                )

        print(f"Source database: {source_db}")
        print("Creating one temporary database copy...", flush=True)

        with tempfile.TemporaryDirectory(prefix="m6_failure_drills_") as temp:
            test_db = Path(temp) / "nyc311_weather_test.db"
            shutil.copy2(source_db, test_db)

            report.append(
                f"Temporary test database: {test_db.name} "
                "(removed automatically after completion)"
            )

            print()
            print("[TEST SETUP] Rebuilding serving tables on the temporary copy.")
            build_counts = builder.build_serving(test_db)
            report.extend([
                "",
                "TEMPORARY COPY SERVING BUILD",
                "The serving layer was rebuilt using the new circular wind-direction schema.",
            ])
            for table in SERVING_TABLES:
                report.append(f"{table}: {build_counts[table]:,} rows")
            report.append("RESULT: PASS")

            print("[TEST SETUP] Temporary serving rebuild completed.", flush=True)
            print()

            print("\n[BASELINE] Running validator on the rebuilt test copy.", flush=True)
            baseline = run_validator(test_db)
            baseline_output = output_text(baseline)

            if baseline.returncode != 0:
                raise AssertionError(
                    "The untouched test copy did not pass validation.\n"
                    + baseline_output
                )

            report.extend([
                "",
                "BASELINE VALIDATION",
                f"Exit code: {baseline.returncode}",
                baseline_output.rstrip(),
                "RESULT: PASS",
            ])
            print("  PASS: untouched test copy validates.", flush=True)

            # Capture totals to verify the exact reconciliation diagnostics.
            core_requests, daily_requests, hourly_requests = read_one(
                test_db,
                """
                SELECT
                    (SELECT COUNT(*) FROM service_requests_clean),
                    (SELECT COALESCE(SUM(request_count), 0)
                     FROM fact_borough_day),
                    (SELECT COALESCE(SUM(request_count), 0)
                     FROM fact_borough_hour)
                """,
            )

            core_weather, daily_weather, hourly_weather = read_one(
                test_db,
                """
                SELECT
                    (SELECT COUNT(*) FROM weather_observations_clean),
                    (SELECT COALESCE(SUM(observed_weather_hours), 0)
                     FROM fact_borough_day),
                    (SELECT COALESCE(SUM(observed_weather_observations), 0)
                     FROM fact_borough_hour)
                """,
            )

            run_failure_case(
                test_db,
                report,
                "Request total reconciliation",
                inject_request_total,
                (
                    f"core={core_requests:,}",
                    f"daily={daily_requests + 1:,}",
                    f"hourly={hourly_requests:,}",
                ),
            )

            run_failure_case(
                test_db,
                report,
                "Daily request exactly-once allocation",
                lambda path: inject_request_transfer(
                    path, "fact_borough_day", ("borough_key", "date_key")
                ),
                (
                    "daily bucket mismatches=2",
                    "hourly bucket mismatches=0",
                ),
            )

            run_failure_case(
                test_db,
                report,
                "Hourly request exactly-once allocation",
                lambda path: inject_request_transfer(
                    path,
                    "fact_borough_hour",
                    ("borough_key", "date_key", "local_hour"),
                ),
                (
                    "daily bucket mismatches=0",
                    "hourly bucket mismatches=2",
                ),
            )

            run_failure_case(
                test_db,
                report,
                "Weather reconciliation",
                inject_weather_total,
                (
                    f"core={core_weather:,}",
                    f"daily={daily_weather + 1:,}",
                    f"hourly={hourly_weather:,}",
                ),
            )

            run_failure_case(
                test_db,
                report,
                "Dimension coverage",
                inject_dimension_coverage,
                ("fact day missing dimensions=1",),
            )

            run_failure_case(
                test_db,
                report,
                "Date dimension continuity",
                inject_date_gap,
                ("expected contiguous dates=",),
            )

            run_failure_case(
                test_db,
                report,
                "Additive temperature sum/count validation",
                inject_additive_error,
                ("core sum/count/mean=",),
            )

            run_failure_case(
                test_db,
                report,
                "Circular wind-direction component validation",
                inject_wind_direction_error,
                ("core sin/cos/count=",),
            )

            run_failure_case(
                test_db,
                report,
                "Foreign-key integrity",
                inject_foreign_key_error,
                ("violation(s)",),
            )

            print("\n[DRILL] Duplicate primary-key constraint", flush=True)
            duplicate_message = duplicate_primary_key_drill(test_db)
            report.extend([
                "",
                "DRILL: Duplicate fact_borough_hour primary key",
                f"SQLite error: {duplicate_message}",
                "RESULT: PASS — SQLite rejected the duplicate row.",
            ])
            print("  PASS: SQLite rejected the duplicate primary key.", flush=True)

            print("\n[FINAL BASELINE] Confirming all mutations were restored.", flush=True)
            final_baseline = run_validator(test_db)
            final_output = output_text(final_baseline)

            if final_baseline.returncode != 0:
                raise AssertionError(
                    "The restored test database failed final validation.\n"
                    + final_output
                )

            report.extend([
                "",
                "FINAL BASELINE VALIDATION",
                f"Exit code: {final_baseline.returncode}",
                final_output.rstrip(),
                "RESULT: PASS — all injected values were restored.",
            ])
            print("  PASS: restored test copy validates.", flush=True)

            print("\n[DRILL] Failed serving build and transaction rollback", flush=True)
            before, after = run_build_rollback_drill(test_db)

            report.extend([
                "",
                "DRILL: Serving build rollback",
                "Injected failure: immediately after dim_date creation.",
                "Comparison: SHA-256 over schema and ordered contents of all four serving tables.",
            ])

            for table in SERVING_TABLES:
                rows, digest = before[table]
                report.append(
                    f"{table}: rows={rows:,}; before_sha256={digest}; "
                    f"after_sha256={after[table][1]}"
                )

            report.append(
                "RESULT: PASS — all four serving tables were identical after rollback."
            )
            print("  PASS: all four serving-table hashes are unchanged.", flush=True)

        report.extend([
            "",
            "OVERALL RESULT: PASS",
            "Production database was not modified.",
            "Temporary test database was removed.",
        ])
        write_evidence(report)

        print(f"\nOVERALL RESULT: PASS")
        print(f"Evidence written to: {EVIDENCE.relative_to(ROOT)}")
        return 0

    except Exception as exc:
        report.extend([
            "",
            f"OVERALL RESULT: FAIL",
            f"Error: {type(exc).__name__}: {exc}",
            "The production database was not used for injected mutations.",
        ])
        write_evidence(report)
        raise


if __name__ == "__main__":
    raise SystemExit(main())
