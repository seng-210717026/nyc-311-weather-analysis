# Project Validation Evidence — M1, M2, and M3

These files record the local ingestion, database, and cleaning validation runs
for the saved NYC 311 and Open-Meteo source snapshots.

- `load-run-1.txt` and `load-run-2.txt`: the two recorded full loader runs.
  Both ran against an already populated database and showed +0 net new rows;
  `cold-rebuild.txt` records the empty-database load.
- `load-run-real-idempotence.txt`: a subsequent full reload.
- `real-db-state-before.json`: row counts and SHA-256 content hashes recorded
  before that subsequent reload.
- `real-db-state-after.json`: the same measurements recorded after the reload.
- `checks.txt`: the normal synthetic schema, integrity, idempotence, and
  atomicity test run; the expected final line is `ALL CHECKS PASSED`.
- `atomicity-mutation-test.txt`: an intentional mutation-test run in which
  `rollback()` was temporarily replaced with `commit()`. The atomicity
  assertion failed as expected because the failed load changed table contents.
  This file is evidence of fault detection, not the normal passing test run.

The before and after JSON files were produced with `read_table_state()` from
`src/checks.py`. The recorded baseline predates the reload, and the after-state
was saved after the reload. The hashes include the stored row contents,
including `retrieved_at`, and use deterministic `rowid` order.

The verification script compares the saved states and then hashes the current
local database against the saved after-state. It does not rerun the loader.
Rebuilding with a different source snapshot or different recorded retrieval
metadata may legitimately produce different hashes.


## Cold rebuild

- `cold-rebuild.txt`: a full load into an empty temporary SQLite database. It recorded 3,953,178 service requests, 43,800 weather observations, zero quarantine candidates, a passing foreign-key check, and a successful commit. The verification script compared its table-content hashes with the saved full-database after-state. The temporary database was deleted after validation.


## M3 Cleaning and Quality Evidence

- `m3_clean_run_1.txt` and `m3_clean_run_2.txt`: final production clean runs.
- `m3_validate_output.txt`: final live validator output.
- `m3_self_test.txt`: function-level STOP self-tests.
- `m3_stop_failure_tests.txt`: five separate process tests; all exited with code 1.
- `m3_integrity_before.json` and `m3_integrity_compare.txt`: M2 source immutability and M3 idempotence evidence.
- `m3_atomicity_test.txt`: temporary-database injected-failure rollback test.

The production SQLite database and raw M1 files are excluded from Git. Submit the built database separately and include the raw-data ZIP if required by the course system.

## M5 Evidence and Reproduction Notes

M5 evidence is divided into automated tests, historical isolated drills,
and run-specific operational records. Run commands from the repository
root under Linux/WSL.

### Automated tests that can be rerun

These tests use temporary databases, projects, or child processes.
They do not use the production database, raw archive, or watermark.

```bash
.venv/bin/python src/checks.py
.venv/bin/python src/test_m5_monitor.py
.venv/bin/python src/test_m5_process_group_interrupt.py
.venv/bin/python src/test_m5_process_group_timeout.py
```
The process-group tests require Linux process behaviour and /proc.
The monitor and process-group test outputs are retained under
`docs/evidence/`. The loader checks can be rerun with the command above;
their recorded passing output is `checks.txt`.

### Actual loader transaction rollback
`src/checks.py` tests the real `load_dataset()` implementation from
`src/load.py` using synthetic raw fixtures and a temporary SQLite database.
It injects invalid weather data, expects `LoadError`, and compares row counts
and content hashes across all nine tables. It also verifies that a request
inserted earlier in the failed transaction is rolled back.

The passing result is recorded in `checks.txt`. This is the direct loader
rollback test; the M5 runner step-failure drill uses a synthetic child loader
and does not exercise `src/load.py`.

`atomicity-mutation-test.txt` is a negative test showing that the test detects
broken rollback behaviour. It is not the normal passing test.

### Historical M5 drills without retained harness scripts

The following files document isolated drills whose original temporary
harness scripts and exact shell commands were not retained. They are
historical evidence, not one-command reproduction tests.

- `m5_credential_failure_drill.txt` — mocked HTTP 403 responses for both
  public clients; not a real invalid-API-key test.
- `m5_step_failure_rollback_drill.txt` — synthetic runner child-step failure.
  It tests runner failure propagation, not the real loader.
- `m5_step_timeout_drill.txt` — temporary runner copy with a reduced timeout.
- `m5_concurrent_run_lock_drill.txt` — two isolated runner processes competing
  for the lock.
- `m5_old_raw_reload_protection_drill.txt` — real loader executed twice against
  temporary synthetic raw data and a temporary database.

The process-group interruption and timeout drills are reproducible with
the automated test scripts listed above.

### Run-specific and rebuild evidence

These files preserve outcomes from specific executions. They are records,
not standalone test runners.

- `m5_reproducibility.txt`
- `m5_cold_rebuild.txt`
- `m5_m4_fresh_build.txt`
- `m5_missed_run_recovery.txt`
- `m5_monitor_tests.txt`
- `m5_monitor_pre_schedule_20261210.txt`
- `m5_monitor_tag_day.txt`

The earlier milestone evidence is documented in the M1-M3 sections above.
