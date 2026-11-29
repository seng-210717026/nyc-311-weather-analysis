#!/usr/bin/env python3
"""Run both approved data sources in fail-fast order."""

import argparse
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SCRIPTS = [
    ("Open-Meteo weather", ROOT / "src" / "ingest_weather.py"),
    ("NYC 311", ROOT / "src" / "ingest_nyc311.py"),
]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run both source ingestion scripts."
    )
    parser.add_argument(
        "--run-time",
        required=True,
        help="Shared timezone-aware ISO 8601 pipeline timestamp.",
    )
    args = parser.parse_args()

    try:
        parsed = datetime.fromisoformat(
            args.run_time.replace("Z", "+00:00")
        )
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("Timezone information is required.")
    except ValueError as exc:
        print(
            f"ERROR: Invalid pipeline run time: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return 2

    print("M5 source ingestion orchestration", flush=True)
    print("=================================", flush=True)
    print(f"Shared pipeline run time: {args.run_time}", flush=True)

    for source_name, script in SCRIPTS:
        relative_path = script.relative_to(ROOT)

        print(
            f"\nStarting {source_name}: {relative_path}",
            flush=True,
        )

        if not script.is_file():
            print(
                f"ERROR: Script not found: {script}",
                file=sys.stderr,
                flush=True,
            )
            return 2

        command = [
            sys.executable,
            str(script),
            "--run-time",
            args.run_time,
        ]

        try:
            result = subprocess.run(
                command,
                cwd=ROOT,
                check=False,
            )
        except OSError as exc:
            print(
                f"ERROR: Could not start {source_name}: {exc}",
                file=sys.stderr,
                flush=True,
            )
            return 127

        if result.returncode != 0:
            print(
                f"\nINGESTION FAILED: {source_name} "
                f"exited with code {result.returncode}.",
                file=sys.stderr,
                flush=True,
            )
            print(
                "Later ingestion steps were not executed.",
                flush=True,
            )
            return result.returncode

        print(f"{source_name}: SUCCESS", flush=True)

    print(
        "\nBoth data sources were retrieved successfully.",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
