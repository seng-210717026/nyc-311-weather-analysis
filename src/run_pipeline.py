#!/usr/bin/env python3
"""Run the complete pipeline, including M6 serving build and validation."""

import argparse
import os
import re
import signal
import sqlite3
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
LOG_DB_PATH = DATA_DIR / "pipeline_log.db"
LOCK_PATH = DATA_DIR / "pipeline.lock"

# Generous upper bounds for the multi-million-row full reload/rebuild.
# Revisit these values after measuring actual scheduled runtimes.
STEP_TIMEOUTS_SECONDS = {
    "src/ingest.py": 4 * 60 * 60,
    "src/load.py": 4 * 60 * 60,
    "src/clean.py": 4 * 60 * 60,
    "src/build_serving.py": 4 * 60 * 60,
    "src/validate_serving.py": 60 * 60,
    "src/validate.py": 60 * 60,
}

ROWS_ADDED_PATTERN = re.compile(
    r"(?m)^PIPELINE_ROWS_ADDED=(\d+)\s*$"
)


class PipelineInterrupted(Exception):
    """Raised when the runner receives a termination signal."""

    def __init__(self, signum: int):
        self.signum = signum
        self.exit_code = 128 + signum
        super().__init__(f"Interrupted by signal {signum}")


_PENDING_SIGNAL = None
_SPAWNING_PROCESS = False


def handle_termination_signal(signum, _frame):
    """Convert termination signals into controlled interruption."""
    global _PENDING_SIGNAL

    # Preserve the first signal while the active group is being stopped.
    if _PENDING_SIGNAL is not None:
        return

    _PENDING_SIGNAL = signum

    # Popen must finish assigning the process before interruption is raised.
    if _SPAWNING_PROCESS:
        return

    raise PipelineInterrupted(signum)


def utc_now() -> datetime:
    """Return the current UTC time for the pipeline clock or log timestamps."""
    return datetime.now(timezone.utc)


def format_utc(value: datetime) -> str:
    return (
        value.astimezone(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def parse_run_time(value: str | None) -> str:
    """Parse the supplied pipeline clock, or establish it once at startup."""
    if value is None:
        return format_utc(utc_now())

    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Invalid --run-time value: {value}") from exc

    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("--run-time must include a timezone.")

    return format_utc(parsed)


def initialize_run_log() -> None:
    """Create the independent pipeline run log."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(LOG_DB_PATH) as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS pipeline_run (
                run_id TEXT NOT NULL,
                run_time TEXT NOT NULL,
                step TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT NOT NULL,
                exit_code INTEGER NOT NULL,
                rows_added INTEGER,
                detail TEXT,
                PRIMARY KEY (run_id, step)
            ) STRICT
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_pipeline_run_time
            ON pipeline_run (run_time)
        """)


def acquire_lock(run_id: str) -> bool:
    """Create an exclusive lock; never overwrite an existing lock."""
    try:
        descriptor = os.open(
            LOCK_PATH,
            os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            0o600,
        )
    except FileExistsError:
        return False

    try:
        payload = (
            f"run_id={run_id}\n"
            f"pid={os.getpid()}\n"
        ).encode("utf-8")

        os.write(descriptor, payload)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)

    return True


def record_step(
    run_id: str,
    run_time: str,
    step: str,
    started_at: str,
    finished_at: str,
    exit_code: int,
    rows_added: int | None,
    detail: str,
) -> None:
    """Persist one completed or failed step in its own transaction."""
    with sqlite3.connect(LOG_DB_PATH) as connection:
        connection.execute(
            """
            INSERT INTO pipeline_run (
                run_id,
                run_time,
                step,
                started_at,
                finished_at,
                exit_code,
                rows_added,
                detail
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                run_time,
                step,
                started_at,
                finished_at,
                exit_code,
                rows_added,
                detail,
            ),
        )


def build_steps(skip_ingest: bool, db_path: Path | None) -> list[tuple[str, list[str]]]:
    """Build the ordered subprocess command list."""
    steps = []

    if not skip_ingest:
        steps.append((
            "src/ingest.py",
            [
                sys.executable,
                "src/ingest.py",
                "--run-time",
            ],
        ))

    load_command = [sys.executable, "src/load.py"]
    clean_command = [sys.executable, "src/clean.py"]
    build_serving_command = [
        sys.executable,
        "src/build_serving.py",
    ]
    validate_serving_command = [
        sys.executable,
        "src/validate_serving.py",
    ]
    validate_command = [
        sys.executable,
        "src/validate.py",
    ]

    if db_path is not None:
        database = str(db_path)
        load_command.extend(["--db-path", database])
        clean_command.extend(["--db", database])
        build_serving_command.extend(["--db", database])
        validate_serving_command.extend(["--db", database])
        validate_command.extend(["--db", database])

    steps.extend([
        ("src/load.py", load_command),
        ("src/clean.py", clean_command),
        ("src/build_serving.py", build_serving_command),
        ("src/validate_serving.py", validate_serving_command),
        ("src/validate.py", validate_command),
    ])

    return steps


def output_text(value) -> str:
    """Normalize captured subprocess output, including partial timeout output."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def terminate_process_group(
    process: subprocess.Popen,
    grace_seconds: float = 3.0,
) -> None:
    """Terminate the timed-out child and all processes in its process group."""
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass

    # Give the process group a short opportunity to stop cleanly.
    try:
        process.wait(timeout=grace_seconds)
    except subprocess.TimeoutExpired:
        pass

    # The group may still contain descendants even if its leader has exited.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass

    process.wait()


def run_step(
    command: list[str],
    step: str,
    run_time: str,
    run_id: str,
    environment: dict[str, str],
) -> tuple[int, int | None, str]:
    """Run one step with a timeout and return its status and summary."""
    global _SPAWNING_PROCESS

    timeout = STEP_TIMEOUTS_SECONDS[step]

    print(f"\nStarting {step}", flush=True)
    print(f"Timeout: {timeout:,} seconds", flush=True)

    started_at = format_utc(utc_now())
    rows_added = None
    detail = ""
    process = None

    try:
        _SPAWNING_PROCESS = True
        try:
            process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
                start_new_session=True,
            )
        finally:
            _SPAWNING_PROCESS = False

        if _PENDING_SIGNAL is not None:
            raise PipelineInterrupted(_PENDING_SIGNAL)

        timed_out = False

        try:
            captured, _ = process.communicate(timeout=timeout)
            exit_code = process.returncode

        except subprocess.TimeoutExpired:
            terminate_process_group(process)
            captured, _ = process.communicate()
            exit_code = 124
            timed_out = True

        captured = output_text(captured)

        if captured:
            print(
                captured,
                end="" if captured.endswith("\n") else "\n",
                flush=True,
            )

        if timed_out:
            detail = f"timed out after {timeout} seconds"

            print(
                f"TIMEOUT: {step} exceeded {timeout:,} seconds. "
                "Its process group was terminated.",
                file=sys.stderr,
                flush=True,
            )

        elif exit_code == 0 and step == "src/load.py":
            matches = ROWS_ADDED_PATTERN.findall(captured)

            if len(matches) != 1:
                exit_code = 1
                detail = (
                    "Load exited successfully but did not report exactly "
                    "one PIPELINE_ROWS_ADDED metric."
                )
                print(f"ERROR: {detail}", file=sys.stderr, flush=True)
            else:
                rows_added = int(matches[0])
                detail = f"rows_added={rows_added}"

        elif exit_code == 0:
            detail = "completed successfully"

        else:
            detail = f"subprocess exit code={exit_code}"

    except PipelineInterrupted as exc:
        if process is not None:
            terminate_process_group(process)
            captured, _ = process.communicate()
            captured = output_text(captured)

            if captured:
                print(
                    captured,
                    end="" if captured.endswith("\n") else "\n",
                    flush=True,
                )

        exit_code = exc.exit_code
        detail = f"interrupted by signal {exc.signum}"

        print(
            f"INTERRUPTED: {step} received signal {exc.signum}; "
            "its process group was terminated.",
            file=sys.stderr,
            flush=True,
        )

    except OSError as exc:
        if process is not None:
            terminate_process_group(process)

        exit_code = 127
        detail = f"could not start subprocess: {exc}"

        print(
            f"ERROR: {detail}",
            file=sys.stderr,
            flush=True,
        )

    finished_at = format_utc(utc_now())
    trigger = environment.get("PIPELINE_TRIGGER", "manual").strip()
    if not trigger:
        trigger = "manual"
    detail = f"trigger={trigger}; {detail}"

    record_step(
        run_id=run_id,
        run_time=run_time,
        step=step,
        started_at=started_at,
        finished_at=finished_at,
        exit_code=exit_code,
        rows_added=rows_added,
        detail=detail,
    )

    if exit_code == 0:
        print(f"{step}: SUCCESS", flush=True)
    else:
        print(
            f"{step}: FAILED (exit code {exit_code})",
            file=sys.stderr,
            flush=True,
        )

    return exit_code, rows_added, detail


def main(argv: list[str] | None = None) -> int:
    global _PENDING_SIGNAL, _SPAWNING_PROCESS

    parser = argparse.ArgumentParser(
        description="Run ingestion (unless skipped), load, clean, serving build, serving validation, and final validation as separate processes."
    )
    parser.add_argument(
        "--run-time",
        default=None,
        help="Shared timezone-aware ISO 8601 pipeline clock; defaults to now.",
    )
    parser.add_argument(
        "--skip-ingest",
        action="store_true",
        help="Rebuild the database from already landed raw files.",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="Optional database path for load, clean, serving build, serving validation, and final validation.",
    )

    args = parser.parse_args(argv)

    try:
        run_time = parse_run_time(args.run_time)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    run_id = uuid.uuid4().hex[:8]

    DATA_DIR.mkdir(parents=True, exist_ok=True)

    if not acquire_lock(run_id):
        print(
            f"PIPELINE ALREADY RUNNING: lock exists at {LOCK_PATH}",
            file=sys.stderr,
            flush=True,
        )
        return 75

    previous_signal_handlers = {}
    _PENDING_SIGNAL = None
    _SPAWNING_PROCESS = False

    try:
        for signum in (
            signal.SIGINT,
            signal.SIGTERM,
            signal.SIGHUP,
        ):
            previous_signal_handlers[signum] = signal.getsignal(signum)
            signal.signal(signum, handle_termination_signal)

        initialize_run_log()

        db_path = args.db
        if db_path is not None:
            if not db_path.is_absolute():
                db_path = ROOT / db_path
            db_path = db_path.resolve()

        environment = os.environ.copy()
        environment["PIPELINE_RUN_TIME"] = run_time
        environment["PIPELINE_RUN_ID"] = run_id

        steps = build_steps(args.skip_ingest, db_path)

        print("\nM6 PIPELINE", flush=True)
        print("=" * 60, flush=True)
        print(f"Run ID: {run_id}", flush=True)
        print(f"Run time (UTC): {run_time}", flush=True)
        print(
            f"Mode: {'offline rebuild' if args.skip_ingest else 'full ingestion'}",
            flush=True,
        )

        failed_step = None
        failure_code = 0

        for step, command in steps:
            if step == "src/ingest.py":
                command = command + [run_time]
            elif step == "src/validate.py":
                command = command + ["--run-time", run_time]

            exit_code, _, _ = run_step(
                command=command,
                step=step,
                run_time=run_time,
                run_id=run_id,
                environment=environment,
            )

            if exit_code != 0:
                failed_step = step
                failure_code = exit_code
                break

        if failed_step is None:
            print(
                f"\nPIPELINE SUCCEEDED (run_id={run_id})",
                flush=True,
            )
            return 0

        print(
            f"\nPIPELINE FAILED at {failed_step} "
            f"(exit code {failure_code}; run_id={run_id})",
            file=sys.stderr,
            flush=True,
        )
        print("No later steps were executed.", flush=True)
        return failure_code

    except PipelineInterrupted as exc:
        print(
            f"\nPIPELINE INTERRUPTED by signal {exc.signum}.",
            file=sys.stderr,
            flush=True,
        )
        return exc.exit_code

    except Exception as exc:
        print(
            f"\nPIPELINE RUNNER ERROR: {type(exc).__name__}: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return 1

    finally:
        try:
            LOCK_PATH.unlink(missing_ok=True)
        except OSError as exc:
            print(
                f"WARNING: Could not remove pipeline lock: {exc}",
                file=sys.stderr,
                flush=True,
            )

        finally:
            for signum, previous_handler in previous_signal_handlers.items():
                signal.signal(signum, previous_handler)


if __name__ == "__main__":
    raise SystemExit(main())
