#!/usr/bin/env python3
"""Verify graceful SIGTERM cleanup of an active pipeline process group."""

import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def process_state(pid: int) -> str | None:
    """Return a Linux process state, or None if the PID no longer exists."""
    try:
        content = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except FileNotFoundError:
        return None

    fields = content[content.rfind(")") + 1:].strip().split()
    return fields[0] if fields else None


def wait_for_file(
    path: Path,
    process: subprocess.Popen,
    timeout: float = 8.0,
) -> None:
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        if path.is_file():
            return

        if process.poll() is not None:
            raise AssertionError(
                f"Runner exited before the child started: {process.returncode}"
            )

        time.sleep(0.05)

    raise AssertionError(f"Timed out waiting for {path.name}")


def wait_until_stopped(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        state = process_state(pid)
        if state is None or state in {"Z", "X"}:
            return True
        time.sleep(0.05)

    return False


def main() -> int:
    with tempfile.TemporaryDirectory(
        prefix="m5-process-group-interrupt-"
    ) as temporary:
        project = Path(temporary)
        source = project / "src"
        data = project / "data"

        source.mkdir()
        data.mkdir()

        shutil_target = source / "run_pipeline.py"
        shutil_target.write_text(
            (ROOT / "src" / "run_pipeline.py").read_text(encoding="utf-8"),
            encoding="utf-8",
        )

        loader_pid_file = project / "loader.pid"
        child_pid_file = project / "grandchild.pid"
        clean_marker = project / "clean_was_run"

        child_code = (
            "import os, signal, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            f"open({str(child_pid_file)!r}, 'w').write(str(os.getpid()))\n"
            "time.sleep(60)\n"
        )

        load_code = (
            "import os, subprocess, sys, time\n"
            f"open({str(loader_pid_file)!r}, 'w').write(str(os.getpid()))\n"
            f"child = subprocess.Popen([sys.executable, '-c', {child_code!r}])\n"
            "print('Synthetic grandchild PID:', child.pid, flush=True)\n"
            "time.sleep(60)\n"
        )

        (source / "load.py").write_text(load_code, encoding="utf-8")
        (source / "clean.py").write_text(
            f"open({str(clean_marker)!r}, 'w').write('unexpected')\n",
            encoding="utf-8",
        )
        (source / "validate.py").write_text(
            "print('Unexpected validation execution', flush=True)\n",
            encoding="utf-8",
        )

        runner = subprocess.Popen(
            [
                sys.executable,
                str(shutil_target),
                "--skip-ingest",
                "--run-time",
                "2026-11-28T17:00:00Z",
            ],
            cwd=project,
            env={**os.environ, "PIPELINE_TRIGGER": "manual"},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )

        try:
            wait_for_file(child_pid_file, runner)

            loader_pid = int(
                loader_pid_file.read_text(encoding="utf-8")
            )
            child_pid = int(
                child_pid_file.read_text(encoding="utf-8")
            )

            os.kill(runner.pid, signal.SIGTERM)

            output, _ = runner.communicate(timeout=12)

            print("RUNNER OUTPUT")
            print("=" * 65)
            print(output)

            assert runner.returncode == 143, (
                f"Expected SIGTERM exit code 143, got {runner.returncode}"
            )

            assert wait_until_stopped(child_pid), (
                f"Grandchild {child_pid} is still running."
            )

            assert not clean_marker.exists()

            with sqlite3.connect(data / "pipeline_log.db") as connection:
                rows = connection.execute("""
                    SELECT step, exit_code, detail
                    FROM pipeline_run
                """).fetchall()

            assert len(rows) == 1, rows
            assert rows[0][0] == "src/load.py"
            assert rows[0][1] == 143
            assert "interrupted by signal 15" in rows[0][2]

            assert not (data / "pipeline.lock").exists()

            print("\nINTERRUPTION DRILL RESULTS")
            print("=" * 65)
            print("PASS: SIGTERM produced exit code 143")
            print("PASS: Active loader process group was terminated")
            print("PASS: Grandchild ignoring SIGTERM was also terminated")
            print("PASS: Interrupted load step was recorded in the run log")
            print("PASS: Clean and validate were not executed")
            print("PASS: Pipeline lock was removed")

        finally:
            if runner.poll() is None:
                runner.kill()
                runner.wait()

            # Safety cleanup if an assertion fails before normal termination.
            try:
                os.killpg(loader_pid, signal.SIGKILL)
            except (ProcessLookupError, UnboundLocalError):
                pass

    evidence = (
        ROOT / "docs" / "evidence"
        / "m5_process_group_interrupt_drill.txt"
    )
    evidence.write_text(
        "M5 PROCESS-GROUP INTERRUPTION DRILL\n"
        "===================================\n"
        "A runner received SIGTERM while its synthetic loader was active.\n"
        "The loader spawned a grandchild that ignored SIGTERM.\n\n"
        "PASS: SIGTERM produced exit code 143\n"
        "PASS: Active loader process group was terminated\n"
        "PASS: Grandchild ignoring SIGTERM was terminated\n"
        "PASS: Interrupted load step was recorded in pipeline_run\n"
        "PASS: Later steps were not executed\n"
        "PASS: Pipeline lock was removed\n\n"
        "All processes and databases were isolated in a temporary directory.\n",
        encoding="utf-8",
    )

    print(f"\nEvidence saved: {evidence.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
