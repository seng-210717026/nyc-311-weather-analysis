from __future__ import annotations

import argparse
import datetime as dt
import shutil
import sqlite3
import statistics
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE_DB = ROOT / "data/nyc311_weather.db"
LOG_DB = ROOT / "data/pipeline_log.db"
INDEX_NAME = "idx_m6_test_fact_day_date_key"

QUERY = """
SELECT
    b.borough_name,
    d.local_date,
    SUM(f.request_count) AS request_count,
    SUM(f.snow_ice_request_count) AS snow_ice_request_count,
    1.0 * SUM(f.snow_ice_request_count)
        / NULLIF(SUM(f.request_count), 0) AS snow_ice_request_share
FROM fact_borough_day AS f
JOIN dim_borough AS b ON b.borough_key = f.borough_key
JOIN dim_date AS d ON d.date_key = f.date_key
WHERE d.local_date BETWEEN :start_date AND :end_date
GROUP BY b.borough_key, b.borough_name, d.date_key, d.local_date
ORDER BY d.local_date, b.borough_name
"""


def ro_connect(path: Path):
    con = sqlite3.connect(
        f"file:{path.resolve().as_posix()}?mode=ro",
        uri=True,
        timeout=120,
    )
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = ON")
    con.execute("PRAGMA busy_timeout = 120000")
    return con


def plan_and_benchmark(con, label, params):
    print(f"\n=== {label} ===")
    print("EXPLAIN QUERY PLAN")
    for row in con.execute("EXPLAIN QUERY PLAN " + QUERY, params):
        print(f"  id={row[0]} parent={row[1]} detail={row[3]}")

    warmup = con.execute(QUERY, params).fetchall()
    expected_rows = len(warmup)
    del warmup

    durations = []
    final_rows = None

    for _ in range(5):
        start = time.perf_counter()
        rows = con.execute(QUERY, params).fetchall()
        durations.append((time.perf_counter() - start) * 1000)
        if len(rows) != expected_rows:
            raise RuntimeError("Query result row count changed.")
        final_rows = rows

    print(f"Result rows: {expected_rows:,}")
    print("Measured times (ms): " + ", ".join(f"{x:.3f}" for x in durations))
    print(f"Median (ms): {statistics.median(durations):.3f}")
    return final_rows, statistics.median(durations)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run-logical-100x",
        action="store_true",
        help=("opt in to the expensive logical 100x source-table scan; "
              "it is not part of the recorded index comparison"),
    )
    args = parser.parse_args()
    if not SOURCE_DB.is_file():
        raise FileNotFoundError(SOURCE_DB)

    if (ROOT / "data/pipeline.lock").exists():
        raise RuntimeError("Pipeline lock exists; stop before running the experiment.")

    for suffix in ("-wal", "-shm"):
        if Path(str(SOURCE_DB) + suffix).exists():
            raise RuntimeError(f"SQLite sidecar exists: {SOURCE_DB}{suffix}")

    free = shutil.disk_usage(SOURCE_DB.parent).free
    if free < SOURCE_DB.stat().st_size * 2:
        raise RuntimeError("Insufficient free space for a safe test copy.")

    # Derive the most recent 30-day serving window.
    with ro_connect(SOURCE_DB) as con:
        last_date = dt.date.fromisoformat(
            con.execute("SELECT MAX(local_date) FROM dim_date").fetchone()[0]
        )
    first_date = last_date - dt.timedelta(days=29)
    params = {
        "start_date": first_date.isoformat(),
        "end_date": last_date.isoformat(),
    }

    print("M6 INDEX AND SCALE EXPERIMENT")
    print(f"30-day window: {params['start_date']} through {params['end_date']}")
    print("Production database: read-only; no index will be added to it.")

    # Experiment with the candidate secondary index on a temporary DB copy.
    with tempfile.TemporaryDirectory(prefix="m6_index_experiment_") as tmp:
        test_db = Path(tmp) / "nyc311_weather_index_test.db"
        print("\nCreating temporary DB copy...", flush=True)
        shutil.copy2(SOURCE_DB, test_db)

        size_before = test_db.stat().st_size

        with ro_connect(test_db) as con:
            rows_before, median_before = plan_and_benchmark(
                con, "BEFORE INDEX", params
            )

        print(f"\nCreating candidate index: {INDEX_NAME}", flush=True)
        rw = sqlite3.connect(str(test_db), timeout=120)
        try:
            start = time.perf_counter()
            # INDEX_NAME is a fixed constant identifier, not a data value.
            rw.execute(
                f"CREATE INDEX {INDEX_NAME} ON fact_borough_day(date_key)"
            )
            rw.commit()
            index_build_seconds = time.perf_counter() - start
        finally:
            rw.close()

        size_after = test_db.stat().st_size

        with ro_connect(test_db) as con:
            rows_after, median_after = plan_and_benchmark(
                con, "AFTER INDEX", params
            )

            if rows_before != rows_after:
                raise RuntimeError("Query results changed after creating the index.")

            try:
                index_bytes = int(con.execute(
                    "SELECT COALESCE(SUM(pgsize), 0) FROM dbstat WHERE name = ?",
                    (INDEX_NAME,),
                ).fetchone()[0])
            except sqlite3.Error:
                index_bytes = None

        print("\n=== INDEX COST / BENEFIT ===")
        print(f"Index build time: {index_build_seconds:.6f} seconds")
        print(f"Database size before: {size_before:,} bytes")
        print(f"Database size after: {size_after:,} bytes")
        print(f"Database size increase: {size_after - size_before:,} bytes")
        if index_bytes is not None:
            print(f"Index dbstat size: {index_bytes:,} bytes")
        print(f"Median before: {median_before:.3f} ms")
        print(f"Median after: {median_after:.3f} ms")
        if median_before > 0:
            print(
                f"Median change: "
                f"{(median_after / median_before - 1) * 100:+.1f}%"
            )

    if args.run_logical_100x:
        # Run a logical 100x source-table query without materializing 100 copies.
        print("\n=== LOGICAL 100x SOURCE-TABLE QUERY ===", flush=True)
        with ro_connect(SOURCE_DB) as con:
            con.execute("PRAGMA temp_store = MEMORY")

            base_count = int(con.execute(
                "SELECT COUNT(*) FROM service_requests"
            ).fetchone()[0])
            target_count = base_count * 100

            scale_sql = """
            WITH RECURSIVE copies(n) AS (
                SELECT 1
                UNION ALL
                SELECT n + 1 FROM copies WHERE n < 100
            )
            SELECT r.created_local_date, COUNT(*) AS scaled_request_count
            FROM copies AS c
            CROSS JOIN service_requests AS r INDEXED BY idx_requests_local_date
            GROUP BY r.created_local_date
            ORDER BY r.created_local_date
            """

            print("Query plan:")
            for row in con.execute("EXPLAIN QUERY PLAN " + scale_sql):
                print(f"  id={row[0]} parent={row[1]} detail={row[3]}")

            print("Executing 100x logical aggregation...", flush=True)
            start = time.perf_counter()
            scaled_rows = con.execute(scale_sql).fetchall()
            elapsed = time.perf_counter() - start

            scaled_total = sum(int(row[1]) for row in scaled_rows)
            if scaled_total != target_count:
                raise RuntimeError(
                    f"Expected {target_count:,} logical rows; got {scaled_total:,}."
                )

            print(f"Current source rows: {base_count:,}")
            print(f"Logical 100x row target: {target_count:,}")
            print(f"Date groups returned: {len(scaled_rows):,}")
            print(f"Sum of grouped rows: {scaled_total:,}")
            print(f"Execution time: {elapsed:.3f} seconds")
            print("PASS: logical 100x result reconciles exactly.")

    else:
        print("\n[SKIPPED] Logical 100x source-table aggregation.")
        print("Pass --run-logical-100x to opt in to this expensive scan.")

    print("\nINDEX EXPERIMENT RESULT: PASS")
    print("The production database was not modified.")
    print("The temporary indexed database copy was removed.")


if __name__ == "__main__":
    main()
