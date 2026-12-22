#!/usr/bin/env bash
# Ongoing sensor learning: a small batch of NEW consumers (signup + email verify +
# login + normal use, each with its own public client IP and token) every
# scheduled run, so the API keeps learning. Called at the end of run_baseline_hourly.sh.
# Usage: ./run_learning_slice.sh [consumers]   (default ${LEARN_CONSUMERS:-25})
set -u
cd "$(dirname "$(readlink -f "$0")")"
N="${1:-${LEARN_CONSUMERS:-25}}"
PY=python3; [ -x .venv/bin/python3 ] && PY=.venv/bin/python3
mkdir -p logs
CRAPI_CONFIG="${CRAPI_CONFIG:-/home/mcropsey/crapi-traffic/crapi_config.yaml}"; export CRAPI_CONFIG
TAG=$(basename "$CRAPI_CONFIG" .yaml | sed "s/^crapi_config//")   # "" or "_mikec"
{ echo "$(date '+%F %T') learning slice: $N new consumers ($CRAPI_CONFIG)"
  timeout 900 "$PY" crapi_learning_warmup.py --config "$CRAPI_CONFIG" --consumers "$N" --threads 4 2>&1 | tail -45; } >> logs/learning_slice${TAG}.log
