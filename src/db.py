"""SQLite connection management for the NYC 311 weather project."""

import sqlite3
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "nyc311_weather.db"


def connect(
    db_path: str | Path | None = None,
    *,
    create: bool = False,
    readonly: bool = False,
) -> sqlite3.Connection:
    """
    Open a SQLite connection with foreign-key checks enabled.

    Existing databases are required by default. Only the loader should
    explicitly request create=True. Read-only mode prevents validation
    from modifying the database.
    """
    if create and readonly:
        raise ValueError("A database cannot be both created and read-only.")

    database = str(DEFAULT_DB_PATH if db_path is None else db_path)

    if database == ":memory:":
        if readonly:
            raise ValueError("An in-memory database cannot be read-only.")
        connection = sqlite3.connect(database, timeout=60.0)

    else:
        path = Path(database).expanduser()

        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
        elif not path.is_file():
            raise FileNotFoundError(
                f"Database does not exist; refusing to create it: {path}"
            )

        if readonly:
            uri = path.resolve().as_uri() + "?mode=ro"
            connection = sqlite3.connect(
                uri,
                uri=True,
                timeout=60.0,
            )
        else:
            connection = sqlite3.connect(
                str(path),
                timeout=60.0,
            )

    try:
        connection.execute("PRAGMA foreign_keys = ON")

        enabled = connection.execute(
            "PRAGMA foreign_keys"
        ).fetchone()

        if enabled is None or enabled[0] != 1:
            raise RuntimeError(
                "SQLite foreign-key enforcement could not be enabled."
            )

        connection.execute("PRAGMA busy_timeout = 60000")
        connection.row_factory = sqlite3.Row

        return connection

    except Exception:
        connection.close()
        raise
