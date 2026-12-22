#!/bin/bash
# Run all baseline scripts once per hour
# Logs to /home/mcropsey/crapi-traffic/logs/crapi_baseline.log

CRAPI_CONFIG="${CRAPI_CONFIG:-/home/mcropsey/crapi-traffic/crapi_config.yaml}"; export CRAPI_CONFIG
TAG=$(basename "$CRAPI_CONFIG" .yaml | sed "s/^crapi_config//")   # "" or "_mikec"
LOG_FILE="/home/mcropsey/crapi-traffic/logs/crapi_baseline${TAG}.log"
BASELINE_DIR="/home/mcropsey/crapi-traffic/baseline"
TIMESTAMP=$(date '+%Y-%m-%d %H:%M:%S')

{
    echo "[$TIMESTAMP] Starting baseline training data generation ($CRAPI_CONFIG)..."
    cd "$BASELINE_DIR"

    for i in {01..15}; do
        SCRIPT=$(ls baseline_${i}_*.py 2>/dev/null)
        if [ -z "$SCRIPT" ]; then
            echo "[$TIMESTAMP] Baseline $i: Script not found"
            continue
        fi

        if timeout 20 python3 "$SCRIPT" --config "$CRAPI_CONFIG" > /dev/null 2>&1; then
            echo "[$TIMESTAMP] Baseline $i: SUCCESS"
        else
            echo "[$TIMESTAMP] Baseline $i: FAILED/TIMEOUT"
        fi
    done

    echo "[$TIMESTAMP] Baseline training run complete"
} >> "$LOG_FILE" 2>&1

# Ongoing learning: new consumers every run (see run_learning_slice.sh)
"$(dirname "$(readlink -f "$0")")/run_learning_slice.sh"
