#!/usr/bin/env python3
"""Detailed audit of borough-value changes across retained NYC 311 raw snapshots.

This script reads raw JSON pages only. It uses a temporary SQLite database under
/tmp, writes a text report to docs/evidence, then removes the temporary database.
File-name order is treated only as a retrieval-order proxy, not event-time truth.
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = ROOT / "data" / "raw" / "nyc311"
OUT = ROOT / "docs" / "evidence" / "m6_raw_borough_history_detail.txt"
TMP = Path(tempfile.gettempdir()) / "m6_raw_borough_history_detail.sqlite"

FILES = sorted(
    p for p in RAW_DIR.rglob("*.json")
    if p.name != ".cursor_checkpoint.json"
)

UPSERT = """
INSERT INTO key_borough (
    unique_key, borough,
    first_file_index, first_file, first_created_date, first_park_borough,
    first_incident_zip, first_city, first_complaint_type,
    last_file_index, last_file, last_created_date, last_park_borough,
    last_incident_zip, last_city, last_complaint_type, occurrences
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
ON CONFLICT(unique_key, borough) DO UPDATE SET
    last_file_index = excluded.last_file_index,
    last_file = excluded.last_file,
    last_created_date = excluded.last_created_date,
    last_park_borough = excluded.last_park_borough,
    last_incident_zip = excluded.last_incident_zip,
    last_city = excluded.last_city,
    last_complaint_type = excluded.last_complaint_type,
    occurrences = key_borough.occurrences + 1
"""


def clean_value(value: object) -> str:
    if value is None or str(value).strip() == "":
        return "<NULL>"
    return str(value).strip().upper()


def main() -> int:
    if not FILES:
        raise SystemExit(f"No JSON pages found under {RAW_DIR}")

    TMP.unlink(missing_ok=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)

    con = sqlite3.connect(TMP)
    con.execute("PRAGMA journal_mode=OFF")
    con.execute("PRAGMA synchronous=OFF")
    con.execute("PRAGMA cache_size=-65536")
    con.execute("""
        CREATE TABLE key_borough (
            unique_key TEXT NOT NULL,
            borough TEXT NOT NULL,
            first_file_index INTEGER NOT NULL,
            first_file TEXT NOT NULL,
            first_created_date TEXT,
            first_park_borough TEXT,
            first_incident_zip TEXT,
            first_city TEXT,
            first_complaint_type TEXT,
            last_file_index INTEGER NOT NULL,
            last_file TEXT NOT NULL,
            last_created_date TEXT,
            last_park_borough TEXT,
            last_incident_zip TEXT,
            last_city TEXT,
            last_complaint_type TEXT,
            occurrences INTEGER NOT NULL,
            PRIMARY KEY (unique_key, borough)
        ) WITHOUT ROWID
    """)

    records_seen = 0
    missing_keys = 0

    for file_index, path in enumerate(FILES):
        with path.open("r", encoding="utf-8") as handle:
            records = json.load(handle)
        if not isinstance(records, list):
            raise RuntimeError(f"Unexpected JSON page structure: {path}")

        batch = []
        for record in records:
            records_seen += 1
            key = record.get("unique_key")
            if key is None or not str(key).strip():
                missing_keys += 1
                continue

            borough = clean_value(record.get("borough"))
            created = record.get("created_date")
            park = record.get("park_borough")
            zipcode = record.get("incident_zip")
            city = record.get("city")
            complaint = record.get("complaint_type")

            batch.append((
                str(key).strip(), borough,
                file_index, path.name,
                created, park, zipcode, city, complaint,
                file_index, path.name,
                created, park, zipcode, city, complaint,
            ))

        if batch:
            con.executemany(UPSERT, batch)
        con.commit()

    # The pair table is unique per key/borough. Find keys with multiple boroughs,
    # then select their first and last borough by sorted raw filename order.
    changed = con.execute("""
        WITH ranked AS (
            SELECT *,
                   COUNT(*) OVER (PARTITION BY unique_key) AS borough_variants,
                   ROW_NUMBER() OVER (
                       PARTITION BY unique_key
                       ORDER BY first_file_index, borough
                   ) AS first_rank,
                   ROW_NUMBER() OVER (
                       PARTITION BY unique_key
                       ORDER BY last_file_index DESC, borough DESC
                   ) AS last_rank
            FROM key_borough
        ),
        first_last AS (
            SELECT
                unique_key,
                MAX(borough_variants) AS borough_variants,
                MAX(CASE WHEN first_rank = 1 THEN borough END) AS first_borough,
                MAX(CASE WHEN last_rank = 1 THEN borough END) AS last_borough,
                MAX(CASE WHEN first_rank = 1 THEN first_file END) AS first_file,
                MAX(CASE WHEN first_rank = 1 THEN first_created_date END) AS first_created_date,
                MAX(CASE WHEN first_rank = 1 THEN first_park_borough END) AS first_park_borough,
                MAX(CASE WHEN first_rank = 1 THEN first_incident_zip END) AS first_incident_zip,
                MAX(CASE WHEN first_rank = 1 THEN first_city END) AS first_city,
                MAX(CASE WHEN first_rank = 1 THEN first_complaint_type END) AS first_complaint_type,
                MAX(CASE WHEN last_rank = 1 THEN last_file END) AS last_file,
                MAX(CASE WHEN last_rank = 1 THEN last_created_date END) AS last_created_date,
                MAX(CASE WHEN last_rank = 1 THEN last_park_borough END) AS last_park_borough,
                MAX(CASE WHEN last_rank = 1 THEN last_incident_zip END) AS last_incident_zip,
                MAX(CASE WHEN last_rank = 1 THEN last_city END) AS last_city,
                MAX(CASE WHEN last_rank = 1 THEN last_complaint_type END) AS last_complaint_type
            FROM ranked
            GROUP BY unique_key
            HAVING MAX(borough_variants) > 1
        )
        SELECT * FROM first_last ORDER BY first_borough, last_borough, unique_key
    """).fetchall()

    transitions = Counter((row[2], row[3]) for row in changed)
    borough_pair_counts = Counter()
    for key, borough in con.execute("""
        SELECT unique_key, borough FROM key_borough ORDER BY unique_key, borough
    """):
        borough_pair_counts[borough] += 1

    different = sum(1 for row in changed if row[2] != row[3])
    created_changed = sum(
        1 for row in changed
        if row[5] is not None and row[11] is not None and row[5] != row[11]
    )
    same_borough_pair_created_drift = con.execute("""
        SELECT COUNT(*) FROM key_borough
        WHERE first_created_date IS NOT last_created_date
    """).fetchone()[0]

    lines: list[str] = []
    add = lines.append
    add("M6 RAW BOROUGH HISTORY — DETAILED AUDIT")
    add(f"Raw NYC JSON files scanned: {len(FILES):,}")
    add(f"Raw records scanned: {records_seen:,}")
    add(f"Records missing unique_key: {missing_keys:,}")
    add(f"Distinct unique_key values: {con.execute('SELECT COUNT(DISTINCT unique_key) FROM key_borough').fetchone()[0]:,}")
    add(f"Distinct key/borough pairs: {con.execute('SELECT COUNT(*) FROM key_borough').fetchone()[0]:,}")
    add(f"Keys with multiple borough values: {len(changed):,}")
    add(f"Keys whose first and last observed borough differ: {different:,}")
    add(f"Changed keys with different first/last created_date: {created_changed:,}")
    add(f"Key/borough pairs with created_date drift within the same borough: {same_borough_pair_created_drift:,}")
    add("")
    add("FIRST → LAST BOROUGH TRANSITIONS (sorted filename order)")
    for (first, last), count in sorted(transitions.items()):
        add(f"  {first} -> {last}: {count}")
    add("")
    add("ALL KEYS WITH MULTIPLE BOROUGH VALUES")
    add("Columns: unique_key | first borough -> last borough | first/last created_date | first/last park_borough | first/last ZIP | first/last filename")
    for row in changed:
        (key, variants, first_borough, last_borough, first_file,
         first_created, first_park, first_zip, first_city, first_complaint,
         last_file, last_created, last_park, last_zip, last_city,
         last_complaint) = row
        add(
            f"  {key} | {first_borough} -> {last_borough} | "
            f"created: {first_created} -> {last_created} | "
            f"park_borough: {first_park} -> {last_park} | "
            f"ZIP: {first_zip} -> {last_zip} | "
            f"files: {first_file} -> {last_file}"
        )
    add("")
    add("INTERPRETATION NOTE")
    add("First/last order is based on lexicographically sorted raw filenames, which encode retrieval timestamps and page offsets. It is a snapshot-order proxy, not a source event-time history or proof of when the borough value changed.")
    add("Multiple borough values for the same unique_key are directly observed in retained raw snapshots. Compare created_date, park_borough, ZIP, and source details before attributing the difference to a true geographic reassignment rather than a source correction or inconsistent field value.")

    report = "\n".join(lines) + "\n"
    OUT.write_text(report, encoding="utf-8")
    print(report, end="")
    print(f"\nEvidence written to: {OUT}")

    con.close()
    TMP.unlink(missing_ok=True)
    print("Temporary audit database removed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
