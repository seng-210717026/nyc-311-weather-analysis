#!/usr/bin/env bash
set -Eeuo pipefail

TRIGGER="${1:-scheduled}"

case "$TRIGGER" in
    scheduled|manual) ;;
    *)
        echo "Usage: $0 [scheduled|manual]" >&2
        exit 2
        ;;
esac

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_ROOT"

umask 077
mkdir -p logs

RUN_STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
LOG_FILE="$PROJECT_ROOT/logs/${TRIGGER}_${RUN_STAMP}.log"

exec >> "$LOG_FILE" 2>&1

echo "=========================================="
echo "M5 PIPELINE: $TRIGGER"
echo "Started: $(date -Is)"
echo "=========================================="

if [[ ! -f .env ]]; then
    echo "ERROR: .env file not found."
    exit 2
fi

set -a
source .env
set +a

export PIPELINE_TRIGGER="$TRIGGER"

set +e
.venv/bin/python -u src/run_pipeline.py
PIPELINE_EXIT=$?
set -e

echo "Pipeline exit code: $PIPELINE_EXIT"
echo "Pipeline finished: $(date -Is)"

set +e
.venv/bin/python -u src/monitor.py
MONITOR_EXIT=$?
set -e

echo "Monitor exit code: $MONITOR_EXIT"
echo "Finished: $(date -Is)"

if (( PIPELINE_EXIT != 0 )); then
    exit "$PIPELINE_EXIT"
fi

exit "$MONITOR_EXIT"
