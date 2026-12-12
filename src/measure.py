#!/usr/bin/env python3
"""Read-only M6 serving-layer measurements for the NYC 311 + weather project.

The script reports database/table sizes, observed scheduled ingestion growth,
serving-table growth at the designed grain, EXPLAIN QUERY PLAN output, and
query runtimes (one warm-up followed by five measured executions).

It never creates indexes or modifies either SQLite database.
"""

from __future__ import annotations

import argparse
import math
import sqlite3
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

DEFAULT_DB = Path("data/nyc311_weather.db")
DEFAULT_LOG_DB = Path("data/pipeline_log.db")
MEASURED_RUNS = 5

# Queries intentionally use the serving star schema only. Non-additive means
# and rates are calculated from their additive sums/counts or numerators/
# denominators, rather than averaging already-aggregated averages or rates.
QUERIES: dict[str, tuple[str, str]] = {
    "Q1_daily_volume": (
        "Daily service-request volume by borough",
        """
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
        """,
    ),
    "Q2_local_hour_profile": (
        "Request volume by borough and New York local clock hour",
        """
        SELECT
            b.borough_name,
            f.local_hour,
            SUM(f.request_count) AS total_requests,
            COUNT(*) AS borough_days,
            1.0 * SUM(f.request_count) / NULLIF(COUNT(*), 0)
                AS average_requests_per_borough_day
        FROM fact_borough_hour AS f
        JOIN dim_borough AS b ON b.borough_key = f.borough_key
        JOIN dim_date AS d ON d.date_key = f.date_key
        WHERE d.local_date BETWEEN :start_date AND :end_date
        GROUP BY b.borough_key, b.borough_name, f.local_hour
        ORDER BY b.borough_name, f.local_hour
        """,
    ),
    "Q3_weekday_holiday_profile": (
        "Request volume by weekday, weekend and holiday status",
        """
        SELECT
            d.weekday,
            d.is_weekend,
            d.is_holiday,
            d.is_working_day,
            COUNT(*) AS borough_day_periods,
            SUM(f.request_count) AS total_requests,
            1.0 * SUM(f.request_count) / NULLIF(COUNT(*), 0)
                AS average_requests_per_borough_day,
            SUM(f.snow_ice_request_count) AS snow_ice_request_count
        FROM fact_borough_day AS f
        JOIN dim_date AS d ON d.date_key = f.date_key
        WHERE d.local_date BETWEEN :start_date AND :end_date
        GROUP BY d.weekday, d.is_weekend, d.is_holiday, d.is_working_day
        ORDER BY d.is_weekend, d.weekday, d.is_holiday
        """,
    ),
    "Q4_monthly_volume": (
        "Monthly request volume by borough",
        """
        SELECT
            b.borough_name,
            d.year,
            d.month,
            COUNT(*) AS borough_day_periods,
            SUM(f.request_count) AS total_requests,
            1.0 * SUM(f.request_count) / NULLIF(COUNT(*), 0)
                AS average_requests_per_borough_day
        FROM fact_borough_day AS f
        JOIN dim_borough AS b ON b.borough_key = f.borough_key
        JOIN dim_date AS d ON d.date_key = f.date_key
        WHERE d.local_date BETWEEN :start_date AND :end_date
        GROUP BY b.borough_key, b.borough_name, d.year, d.month
        ORDER BY d.year, d.month, b.borough_name
        """,
    ),
    "Q5_snow_weather_vs_requests": (
        "Snow-coded weather-hour share versus SNOW OR ICE request share",
        """
        SELECT
            b.borough_name,
            d.local_date,
            SUM(f.snow_coded_hours) AS snow_coded_hours,
            SUM(f.weather_code_ok_count) AS valid_weather_code_hours,
            SUM(f.snow_ice_request_count) AS snow_ice_requests,
            SUM(f.request_count) AS total_requests,
            100.0 * SUM(f.snow_coded_hours)
                / NULLIF(SUM(f.weather_code_ok_count), 0)
                AS snow_coded_weather_hour_pct,
            100.0 * SUM(f.snow_ice_request_count)
                / NULLIF(SUM(f.request_count), 0)
                AS snow_ice_request_pct,
            MIN(f.is_valid_weather_code_day) AS weather_code_day_valid
        FROM fact_borough_day AS f
        JOIN dim_borough AS b ON b.borough_key = f.borough_key
        JOIN dim_date AS d ON d.date_key = f.date_key
        WHERE d.local_date BETWEEN :start_date AND :end_date
        GROUP BY b.borough_key, b.borough_name, d.date_key, d.local_date
        ORDER BY d.local_date, b.borough_name
        """,
    ),
}

TABLES_TO_COUNT = (
    "service_requests",
    "weather_observations",
    "service_requests_clean",
    "weather_observations_clean",
    "dim_date",
    "dim_borough",
    "fact_borough_day",
    "fact_borough_hour",
)


def readonly_connection(path: Path) -> sqlite3.Connection:
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"SQLite database not found: {resolved}")
    con = sqlite3.connect(f"file:{resolved.as_posix()}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = ON")
    con.execute("PRAGMA busy_timeout = 30000")
    return con


def print_database_physical_metrics(db_path: Path, con: sqlite3.Connection) -> None:
    stat_bytes = db_path.stat().st_size
    page_size = int(con.execute("PRAGMA page_size").fetchone()[0])
    page_count = int(con.execute("PRAGMA page_count").fetchone()[0])
    freelist_count = int(con.execute("PRAGMA freelist_count").fetchone()[0])
    logical_bytes = page_size * page_count
    used_page_bytes = page_size * (page_count - freelist_count)

    print("\nDATABASE PHYSICAL SIZE")
    print(f"  File: {db_path.resolve()}")
    print(f"  File size: {stat_bytes:,} bytes ({stat_bytes / (1024 ** 3):.3f} GiB)")
    print(f"  SQLite page size: {page_size:,} bytes")
    print(f"  SQLite page count: {page_count:,}")
    print(f"  Free pages: {freelist_count:,}")
    print(f"  Allocated page bytes: {logical_bytes:,} ({logical_bytes / (1024 ** 3):.3f} GiB)")
    print(f"  Non-free page bytes: {used_page_bytes:,} ({used_page_bytes / (1024 ** 3):.3f} GiB)")

    wal_path = Path(str(db_path) + "-wal")
    if wal_path.exists():
        wal_bytes = wal_path.stat().st_size
        print(f"  WAL sidecar: {wal_bytes:,} bytes ({wal_bytes / (1024 ** 2):.2f} MiB)")
    else:
        print("  WAL sidecar: not present")


def print_table_counts(con: sqlite3.Connection) -> dict[str, int]:
    existing = {
        row[0]
        for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    counts: dict[str, int] = {}
    print("\nTABLE ROW COUNTS")
    for table in TABLES_TO_COUNT:
        if table not in existing:
            print(f"  {table}: not present")
            continue
        # Names are selected only from the fixed allow-list above.
        count = int(con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
        counts[table] = count
        print(f"  {table}: {count:,}")
    return counts


def print_ingestion_growth(log_db_path: Path) -> list[int]:
    print("\nOBSERVED INGESTION GROWTH (scheduled M5 load runs)")
    if not log_db_path.is_file():
        print(f"  Pipeline log database not found: {log_db_path}")
        return []

    log_con = readonly_connection(log_db_path)
    try:
        cols = {
            row[1]
            for row in log_con.execute("PRAGMA table_info(pipeline_run)")
        }
        required = {"run_time", "step", "rows_added", "detail"}
        if not required.issubset(cols):
            print("  pipeline_run does not contain the expected growth columns.")
            return []

        rows = log_con.execute(
            """
            SELECT substr(run_time, 1, 10) AS run_date,
                   SUM(rows_added) AS rows_added
            FROM pipeline_run
            WHERE step = 'src/load.py'
              AND rows_added > 0
              AND detail LIKE '%trigger=scheduled%'
            GROUP BY substr(run_time, 1, 10)
            ORDER BY run_date
            """
        ).fetchall()
        daily = [int(row["rows_added"]) for row in rows]
        if not daily:
            print("  No positive scheduled rows_added observations were found.")
            return []

        print(f"  Positive scheduled-ingestion days: {len(daily)}")
        print(f"  Median inserted source fact rows/day: {statistics.median(daily):,.0f}")
        print(f"  Mean inserted source fact rows/day: {statistics.mean(daily):,.1f}")
        print(f"  Minimum / maximum: {min(daily):,} / {max(daily):,}")
        print("  Definition: daily sum of LOAD rows_added for scheduled runs only;")
        print("              manual reloads and zero-insert days are excluded.")
        return daily
    finally:
        log_con.close()


def print_source_table_projection(
    con: sqlite3.Connection,
    counts: dict[str, int],
    daily: list[int],
) -> None:
    print("\nSOURCE-TABLE 100x PROJECTION")
    rows = counts.get("service_requests")
    if rows is None or not daily:
        print("  unavailable")
        return

    target = rows * 100
    extra = target - rows
    for label, rate in (
        ("median", statistics.median(daily)),
        ("mean", statistics.mean(daily)),
    ):
        days = extra / rate
        print(
            f"  At {label} rate ({rate:,.0f}/day): "
            f"{days:,.0f} days (~{days / 365.2425:.1f} years)"
        )
    print(
        f"  service_requests rows: {rows:,}; 100x target: {target:,}; "
        f"additional: {extra:,}"
    )

    try:
        size = con.execute(
            "SELECT SUM(pgsize) FROM dbstat WHERE name = ?",
            ("service_requests",),
        ).fetchone()[0]
    except sqlite3.OperationalError as exc:
        print(f"  dbstat unavailable: {exc}")
        return

    if size is None:
        print("  dbstat returned no storage pages for service_requests")
        return

    print(f"  dbstat table B-tree: {size:,} bytes")
    projected_size = size * 100
    print(
        f"  Linear 100x extrapolation: {projected_size:,} bytes "
        f"({projected_size / 1024**3:.1f} GiB)"
    )


def print_serving_growth_projection(counts: dict[str, int]) -> None:
    print("\nSERVING-GRAIN GROWTH PROJECTION")
    hour_rows = counts.get("fact_borough_hour")
    if hour_rows is None:
        print("  fact_borough_hour row count unavailable.")
        return
    # Six borough members x 24 local clock-hour buckets for each new date.
    rows_per_new_date = 6 * 24
    target_rows = hour_rows * 100
    extra_dates = math.ceil((target_rows - hour_rows) / rows_per_new_date)
    years = extra_dates / 365.2425
    print(f"  Current fact_borough_hour rows: {hour_rows:,}")
    print(f"  Designed rows per additional local date: {rows_per_new_date:,} (6 boroughs x 24 hours)")
    print(f"  100x current row-count target: {target_rows:,}")
    print(f"  Additional local dates to reach target: {extra_dates:,} (~{years:.1f} years)")
    print("  This is a grain-based capacity projection, not a forecast of data retention or disk growth.")


def measure_query(
    con: sqlite3.Connection,
    name: str,
    description: str,
    sql: str,
    params: dict[str, str],
) -> None:
    print("\n" + "=" * 88)
    print(f"{name}: {description}")
    print("=" * 88)

    print("EXPLAIN QUERY PLAN")
    plan_rows = con.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
    for row in plan_rows:
        print(f"  id={row[0]} parent={row[1]} detail={row[3]}")

    # One unreported warm-up to reduce first-execution/cache initialization bias.
    warmup_rows = con.execute(sql, params).fetchall()
    result_count = len(warmup_rows)
    del warmup_rows

    durations_ms: list[float] = []
    for _ in range(MEASURED_RUNS):
        start = time.perf_counter()
        rows = con.execute(sql, params).fetchall()
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        durations_ms.append(elapsed_ms)
        if len(rows) != result_count:
            raise RuntimeError(f"{name}: result row count changed between runs")
        del rows

    print(f"Result rows: {result_count:,}")
    print(f"Warm-up runs: 1 (excluded from timing)")
    print(f"Measured runs: {MEASURED_RUNS}")
    print("Measured times (ms): " + ", ".join(f"{x:.3f}" for x in durations_ms))
    print(f"Median (ms): {statistics.median(durations_ms):.3f}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="Core SQLite database")
    parser.add_argument(
        "--pipeline-log-db",
        type=Path,
        default=DEFAULT_LOG_DB,
        help="M5 pipeline log SQLite database",
    )
    args = parser.parse_args()

    try:
        con = readonly_connection(args.db)
        try:
            print("M6 READ-ONLY MEASUREMENTS")
            print(f"Database: {args.db.resolve()}")
            print_database_physical_metrics(args.db, con)
            counts = print_table_counts(con)
            daily = print_ingestion_growth(args.pipeline_log_db)
            print_source_table_projection(con, counts, daily)
            print_serving_growth_projection(counts)

            date_range = con.execute(
                "SELECT MIN(local_date), MAX(local_date) FROM dim_date"
            ).fetchone()
            if not date_range or not date_range[0] or not date_range[1]:
                raise RuntimeError("dim_date does not contain a usable date range")
            params = {"start_date": date_range[0], "end_date": date_range[1]}
            print("\nQUERY BENCHMARKS")
            print(f"  Date range: {params['start_date']} through {params['end_date']}")
            print("  Connection mode: SQLite read-only; PRAGMA query_only=ON")
            print("  Secondary indexes created by this script: none")

            for name, (description, sql) in QUERIES.items():
                measure_query(con, name, description, sql, params)

            print("\nMEASUREMENTS COMPLETED")
        finally:
            con.close()
    except (sqlite3.Error, OSError, RuntimeError, ValueError) as exc:
        print(f"MEASUREMENTS FAILED: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
