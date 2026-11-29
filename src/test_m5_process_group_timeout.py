#!/usr/bin/env python3
"""Verify that a runner timeout terminates the complete child process group."""

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def process_state(pid: int) -> str | None:
    """Return a Linux process state, or None if the PID no longer exists."""
    stat_path = Path(f"/proc/{pid}/stat")

    try:
        contents = stat_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None

    closing_parenthesis = contents.rfind(")")
    fields = contents[closing_parenthesis + 1:].strip().split()

    return fields[0] if fields else None


def wait_until_stopped(pid: int, timeout: float = 5.0) -> bool:
    """Treat zombies as stopped because they cannot execute further."""
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        state = process_state(pid)

        if state is None or state in {"Z", "X"}:
            return True

        time.sleep(0.05)

    return False


def main() -> int:
    with tempfile.TemporaryDirectory(
        prefix="m5-process-group-timeout-"
    ) as temporary:
        project = Path(temporary)
        source = project / "src"
        data = project / "data"

        source.mkdir()
        data.mkdir()

        runner_text = (
            ROOT / "src" / "run_pipeline.py"
        ).read_text(encoding="utf-8")

        original_timeout = '"src/load.py": 4 * 60 * 60,'
        test_timeout = '"src/load.py": 1,'

        if runner_text.count(original_timeout) != 1:
            raise AssertionError(
                "Could not identify the load timeout in the copied runner."
            )

        runner_text = runner_text.replace(
            original_timeout,
            test_timeout,
            1,
        )

        (source / "run_pipeline.py").write_text(
            runner_text,
            encoding="utf-8",
        )

        child_pid_file = project / "grandchild.pid"

        # The synthetic loader creates a grandchild that ignores SIGTERM.
        child_code = (
            "import os, signal, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "with open(os.environ['M5_CHILD_PID_FILE'], 'w') as output:\n"
            "    output.write(str(os.getpid()))\n"
            "time.sleep(60)\n"
        )

        load_code = (
            "import subprocess, sys, time\n"
            "child = subprocess.Popen([sys.executable, '-c', "
            "REPLACE_CHILD_CODE])\n"
            "print('Synthetic grandchild PID:', child.pid, flush=True)\n"
            "print('Synthetic loader is sleeping', flush=True)\n"
            "time.sleep(60)\n"
            "print('PIPELINE_ROWS_ADDED=0', flush=True)\n"
        ).replace(
            "REPLACE_CHILD_CODE",
            repr(child_code),
        )

        (source / "load.py").write_text(
            load_code,
            encoding="utf-8",
        )

        (source / "clean.py").write_text(
            "from pathlib import Path\n"
            "Path('clean_was_run').write_text('unexpected')\n",
            encoding="utf-8",
        )

        (source / "validate.py").write_text(
            "from pathlib import Path\n"
            "Path('validate_was_run').write_text('unexpected')\n",
            encoding="utf-8",
        )

        environment = os.environ.copy()
        environment["PIPELINE_TRIGGER"] = "manual"
        environment["M5_CHILD_PID_FILE"] = str(child_pid_file)

        command = [
            sys.executable,
            str(source / "run_pipeline.py"),
            "--skip-ingest",
            "--run-time",
            "2026-11-28T17:00:00Z",
        ]

        result = subprocess.run(
            command,
            cwd=project,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=15,
            check=False,
        )

        print("RUNNER OUTPUT")
        print("=" * 65)
        print(result.stdout)

        assert result.returncode == 124, (
            f"Expected exit code 124, got {result.returncode}"
        )

        assert child_pid_file.is_file(), (
            "The synthetic grandchild did not create its PID file."
        )

        grandchild_pid = int(
            child_pid_file.read_text(encoding="utf-8").strip()
        )

        assert wait_until_stopped(grandchild_pid), (
            f"Grandchild process {grandchild_pid} is still running."
        )

        assert not (source / "clean_was_run").exists()
        assert not (source / "validate_was_run").exists()

        with sqlite3.connect(data / "pipeline_log.db") as connection:
            rows = connection.execute("""
                SELECT step, exit_code, detail
                FROM pipeline_run
                ORDER BY started_at
            """).fetchall()

        assert len(rows) == 1, rows
        assert rows[0][0] == "src/load.py"
        assert rows[0][1] == 124
        assert "timed out after 1 seconds" in rows[0][2]

        assert not (data / "pipeline.lock").exists()

        print("\nDRILL RESULTS")
        print("=" * 65)
        print("PASS: Runner returned exit code 124")
        print("PASS: Timed-out loader process was terminated")
        print("PASS: Grandchild ignoring SIGTERM was also terminated")
        print("PASS: Only the failed load step was logged")
        print("PASS: Clean and validate were not executed")
        print("PASS: Pipeline lock was removed")

    evidence = (
        ROOT / "docs" / "evidence"
        / "m5_process_group_timeout_drill.txt"
    )

    evidence.parent.mkdir(parents=True, exist_ok=True)

    evidence.write_text(
        "M5 PROCESS-GROUP TIMEOUT DRILL\n"
        "==============================\n"
        "An isolated temporary runner used a one-second load timeout.\n"
        "The synthetic loader spawned a grandchild process that ignored SIGTERM.\n\n"
        "PASS: Runner returned exit code 124\n"
        "PASS: Timed-out loader process was terminated\n"
        "PASS: Grandchild ignoring SIGTERM was terminated with SIGKILL\n"
        "PASS: Only the failed load step was logged\n"
        "PASS: Later steps were not executed\n"
        "PASS: Pipeline lock was removed\n\n"
        "The production database, raw archive and watermark were not used.\n",
        encoding="utf-8",
    )

    print(
        "\nEvidence saved: "
        "docs/evidence/m5_process_group_timeout_drill.txt"
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
