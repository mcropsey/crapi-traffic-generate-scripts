#!/bin/bash
# Re-seed crAPI after a re-initialize, in dependency order.
#
#   ./crapi_reinit_seed.sh            # uses crapi_config.yaml in this folder
#
# 1. crapi_seed_users_cars_forums.py  mike1..mikeN, VIN/PIN from MailHog, vehicle, forum post
#                                     (self-heals a lagging user_login id sequence)
# 2. crapi_seed_parts.py              shop products (as mike1)
# 3. crapi_seed_videos.py             a profile video per user
# 4. crapi_seed_at_data.py            Active Testing users (at_seed.users): repair password,
#                                     ensure vehicle/video/order/mechanic report, verify coupons
#
# Each step is idempotent; re-running is safe. Exit code is non-zero if the
# Active Testing step could not fully seed its users.
set -uo pipefail
cd "$(dirname "$0")"

PY=python3
[ -x .venv/bin/python ] && PY=.venv/bin/python

mkdir -p logs
LOG="logs/crapi_reinit_seed_$(date +%Y%m%d-%H%M%S).log"
echo "Logging to $LOG"

run() {
    echo
    echo "################ $1 ################"
    "$PY" "$@"
    local rc=$?
    echo "---- $1 exited $rc"
    return $rc
}

{
    run crapi_seed_users_cars_forums.py
    run crapi_seed_parts.py
    run crapi_seed_videos.py
    run crapi_seed_at_data.py
    AT_RC=$?
    echo
    if [ "$AT_RC" -eq 0 ]; then
        echo "✅ crAPI re-seed complete; Active Testing users fully seeded."
    else
        echo "⚠️  crAPI re-seed finished, but the Active Testing seed was partial (see above)."
    fi
    exit "$AT_RC"
} 2>&1 | tee "$LOG"
exit "${PIPESTATUS[0]}"
