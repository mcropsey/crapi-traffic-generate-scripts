#!/usr/bin/env bash
# One-off crAPI training burst on BOTH hosts (normal traffic only: new consumers,
# public XFF IPs). Usage: ./run_learning_burst.sh [total_per_host] (default 2000; 100 per 3 min)
TOTAL="${1:-2000}"; CHUNK=100; PERIOD=180; ROUNDS=$(( (TOTAL + CHUNK - 1) / CHUNK ))
D=/home/mcropsey/crapi-traffic; LOG=$D/logs/learning_burst.log
run_host() {  # name config
  for r in $(seq 1 "$ROUNDS"); do
    t0=$(date +%s); echo "$(date '+%F %T') $1 round $r/$ROUNDS" >> "$LOG"
    CRAPI_CONFIG="$2" "$D/run_learning_slice.sh" "$CHUNK"
    left=$(( PERIOD - ($(date +%s) - t0) )); [ "$r" -lt "$ROUNDS" ] && [ "$left" -gt 0 ] && sleep "$left"
  done; echo "$(date '+%F %T') $1 done: $((ROUNDS*CHUNK)) consumers" >> "$LOG"
}
run_host crapi       $D/crapi_config.yaml &
run_host crapi-mikec $D/crapi_config_mikec.yaml &
wait
