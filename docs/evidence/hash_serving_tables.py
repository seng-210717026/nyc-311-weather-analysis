import hashlib
import json
import sqlite3
from pathlib import Path

DB = Path("data/nyc311_weather.db")
TABLES = [
    "dim_date",
    "dim_borough",
    "fact_borough_day",
    "fact_borough_hour",
]

con = sqlite3.connect(f"file:{DB.resolve()}?mode=ro", uri=True)
con.row_factory = sqlite3.Row

for table in TABLES:
    quoted = '"' + table.replace('"', '""') + '"'
    schema_row = con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()

    if schema_row is None:
        raise RuntimeError(f"Missing serving table: {table}")

    schema = schema_row["sql"] or ""
    columns = con.execute(f"PRAGMA table_info({quoted})").fetchall()
    pk_columns = [
        row["name"]
        for row in sorted(columns, key=lambda r: r["pk"])
        if row["pk"]
    ]

    if not pk_columns:
        raise RuntimeError(f"{table} has no declared primary key")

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

    print(f"{table}\trows={count}\tsha256={digest.hexdigest()}")

con.close()
