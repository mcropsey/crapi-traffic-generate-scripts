#!/bin/bash
# Re-seed crAPI after a re-initialize, in dependency order.
#
#   ./crapi_reinit_seed.sh            # uses crapi_config.yaml in this folder
#
# 0. crapi_db_fixes.sql               (via ssh to crapi_db.ssh_host) ID-sequence triggers so
#                                     mechanic signups can't break user signup
# 1. crapi_seed_users_cars_forums.py  mike1..mikeN, VIN/PIN from MailHog, vehicle, forum post
#                                     (self-heals a lagging user_login id sequence)
# 2. crapi_seed_parts.py              shop products (as mike1)
# 3. crapi_seed_videos.py             a profile video per user
# 4. (DB) reset at_seed.users store credit to at_seed.credit (scans drain it via real orders)
# 5. crapi_seed_at_data.py            Active Testing users (at_seed.users): repair password,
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

cfg() { "$PY" -c "import yaml,sys; c=yaml.safe_load(open('crapi_config.yaml')); v=c
for k in sys.argv[1].split('.'): v=(v or {}).get(k)
print(' '.join(v) if isinstance(v,list) else (v if v is not None else ''))" "$1"; }
DB_HOST="$(cfg crapi_db.ssh_host)"; DB_CT="$(cfg crapi_db.container)"
AT_USERS="$(cfg at_seed.users)"; AT_CREDIT="$(cfg at_seed.credit)"

db() {  # run SQL from stdin inside crAPI's Postgres container
    ssh -o BatchMode=yes -o ConnectTimeout=10 "$DB_HOST" \
        "sudo -n podman exec -i ${DB_CT:-postgresdb} sh -c 'psql -v ON_ERROR_STOP=1 -U \$POSTGRES_USER -d crapi -tA'"
}

{
    if [ -n "$DB_HOST" ]; then
        echo; echo "################ crapi_db_fixes.sql ($DB_HOST) ################"
        db < crapi_db_fixes.sql && echo "---- DB fixes applied" || echo "---- ⚠️  DB fixes FAILED (signup may hit duplicate-key errors)"
    else
        echo "(crapi_db.ssh_host empty: skipping DB fixes)"
    fi

    run crapi_seed_users_cars_forums.py
    run crapi_seed_parts.py
    run crapi_seed_videos.py
    if [ -n "$DB_HOST" ] && [ -n "$AT_USERS" ] && [ -n "$AT_CREDIT" ]; then
        echo; echo "################ reset AT users' store credit to \$$AT_CREDIT ################"
        EMAILS="$(printf "'%s'," $AT_USERS)"; EMAILS="${EMAILS%,}"
        echo "UPDATE user_details SET available_credit = $AT_CREDIT WHERE user_id IN (SELECT id FROM user_login WHERE email IN ($EMAILS)); SELECT l.email||' credit='||d.available_credit FROM user_login l JOIN user_details d ON d.user_id=l.id WHERE l.email IN ($EMAILS);" | db
    fi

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
