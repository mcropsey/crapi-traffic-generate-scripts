# crAPI Lab Traffic Generator

Generates API traffic against a **crAPI** training instance to (1) advance the
API through your security sensor's *learning period* and (2) exercise the
specific detection patterns that show up as findings.

> crAPI is a deliberately vulnerable application built for security training.
> Point this tool at **your own lab only** — never at systems you don't own.

## Files

| File | Purpose |
|------|---------|
| `crapi_reinit_seed.sh` | **Run this after re-initializing crAPI.** Runs every seed step below in order and logs to `logs/`. |
| `crapi_seed_users_cars_forums.py` | One-time setup: creates the lab users, vehicles, and forum posts. |
| `crapi_seed_parts.py` | Adds shop products (idempotent; skips parts that already exist). |
| `crapi_seed_videos.py` | Uploads a profile video for each user. |
| `crapi_db_fixes.sql` | DB trigger that stops mechanic signups from breaking user signup (applied by the wrapper). |
| `crapi_seed_at_data.py` | Makes the Akamai Active Testing users (`at_seed.users`) scan-ready: repairs their password, and ensures a vehicle, video, order and mechanic report. |
| `crapi_traffic.py` | The traffic generator. |
| `crapi_learning_warmup.py` | Learning-period warmup: many distinct consumers each walk (almost) every crAPI API, so every API reaches the learning threshold. |
| `crapi_location_cycle.py` | Normal cycle: login, get own vehicle location, logout, next user. |
| `crapi_mechanic_cycle.py` | Normal cycle: own vehicles, mechanic list, own mechanic reports. |
| `crapi_community_cycle.py` | Normal cycle: recent community posts, own posts. |
| `crapi_coupon_cycle.py` | Normal cycle: get coupon, browse shop products. |
| `crapi_dashboard_cycle.py` | Normal cycle: user dashboard, profile picture. |
| `crapi_shop_cycle.py` | Normal cycle: browse products, own order history. |
| `baseline/` | 15 normal training scripts (one behavior each). |
| `vuln/` | 17 crAPI challenge scripts (BOLA, broken auth, SSRF, injection, JWT forgery, ...); see `vuln/INDEX.md`. |
| `run_cycle_scripts_hourly.sh` | Hourly runner for the cycle scripts (logs to `logs/crapi_cycle.log`). |
| `run_baseline_hourly.sh` | Hourly runner for the baseline scripts (logs to `logs/crapi_baseline.log`). |
| `crapi-swagger.json` | OWASP crAPI OpenAPI 3.0.1 spec (44 operations). |
| `crapi_config.yaml` | All options live here — edit this, not the scripts. |
| `requirements.txt` | Python dependencies. |
| `README.md` | This file. |

## Prerequisites

- Python 3.8 or newer (`python3 --version` to check).
- Network access from your machine to the crAPI instance.

## Setup (virtual environment)

Working in a virtual environment keeps these dependencies isolated from your
system Python. From the project folder:

### macOS / Linux

```bash
# 1. create the venv
python3 -m venv .venv

# 2. activate it
source .venv/bin/activate

# 3. install dependencies into the venv
python3 -m pip install --upgrade pip
python3 -m pip install -r requirements.txt
```

### Windows (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Once activated, your prompt shows `(.venv)`. Everything below assumes the venv
is active. To leave it later, run `deactivate`.

## Configure

Open `crapi_config.yaml` and set the things specific to your lab:

```yaml
target:
  base_url: "https://crapi.cropseyit.com"   # <- your crAPI instance
  mailhog_base: "http://mail.cropseyit.com" # <- your MailHog (seed script only)

known_users:
  password: "Mylab123!"                      # <- shared password for mike1..mike9
```

Both scripts read these same values, so set them once. Every option in the file
has an inline comment explaining exactly what changes when you edit it (which
phases run, how many consumers, credential-attempt volume, timeouts, etc.).
Review them before your first run.

## Seed the lab (one-time)

Before generating traffic, populate the lab with the known users, their
vehicles, and a forum post each. This is what makes the `mikeN` accounts exist
and gives the authenticated traffic something real to read.

```bash
python3 crapi_seed_users_cars_forums.py
```

For each user it: registers the account, waits for crAPI's enrollment email in
MailHog, parses the VIN and PIN from it, adds the vehicle, and creates a post.
It prints a summary table at the end (✅ SUCCESS / ⚠️ PARTIAL / ❌ FAILED).

Requirements for this step:

- `target.base_url` and `target.mailhog_base` in the config must both be
  reachable from your machine.
- The MailHog instance must be the one crAPI delivers to, or the VIN/PIN lookup
  will time out (`❌ Could not find VIN/PIN`).

Run it once per lab. Re-running is harmless — already-registered users just
report a registration error and are skipped.

## Re-initialize crAPI (full re-seed)

After a crAPI reset/re-init, run one command from this folder:

```bash
./crapi_reinit_seed.sh
```

It runs, in order: users/vehicles/posts, then shop parts, then videos, then Active Testing data. A log goes to
`logs/crapi_reinit_seed_<timestamp>.log`. It exits non-zero if the Active Testing users couldn't be fully seeded.
Every step is idempotent, so re-running is safe.

### Active Testing data (`crapi_seed_at_data.py`)

Akamai Active Testing scans crAPI as **mike1@my.lab** and **mike2@my.lab** (`at_seed.users` in the config; keep
at least two of the same role for cross-user BOLA tests). Many crAPI APIs take an object ID, so the scan can only
reach them if those users own the object. For each AT user the script, idempotently:

| Ensures | Unblocks in AT |
|---|---|
| login works with `known_users.password`. If not, it resets it via forget-password, then the OTP from MailHog, then check-otp | everything (see below) |
| a vehicle (resend_email, then VIN/PIN from MailHog, then add_vehicle) | vehicle/location APIs, contact_mechanic |
| a profile video | `GET/DELETE /identity/api/v2/user/videos/{id}`, `convert_video` |
| a shop order (tops up credit with a default coupon if needed) | `GET/PUT /workshop/api/shop/orders/{id}`, `return_order` |
| a mechanic service report (contact_mechanic with `TRAC_JHN`) | `mechanic_report`, `receive_report` |
| default coupons `TRAC075/065/125` validate | `validate-coupon`, `apply_coupon` |

The summary prints the VIN, video_id, order_id and report_id, to paste into AT's **Request Editor** if an API still
shows partial coverage. Run it alone with `python3 crapi_seed_at_data.py [--users a@x b@y]`.

**Why passwords get "repaired":** crAPI's `POST /identity/api/v2/user/reset-password` and `change-email` really change
the logged-in account. An AT scan or coverage check that exercises them with mike1's or mike2's token changes those
accounts' credentials (seen 2026-11-18). In the AT crAPI environment both APIs are set to scan scope
**never_contact**. The repair step is the safety net.

**Signup "duplicate key … user_login_pkey" (root cause found 2026-11-18):** crAPI has two services inserting into
`user_login`. The Java identity service (user signup) takes IDs from `user_login_id_seq`. The Python workshop service
(`POST /workshop/api/mechanic/signup`) writes IDs itself and never advances that sequence. Any burst of mechanic
signups (AT scans, traffic warmup, workshop students) leaves the sequence behind, and then **every user signup fails**.
In AT, that shows up as signup and login dropping to partial coverage.

`crapi_db_fixes.sql` adds an `AFTER INSERT` trigger on `user_login` and `user_details` that keeps each sequence at or above
`max(id)`. `crapi_reinit_seed.sh` applies it automatically (step 0) over ssh to `crapi_db.ssh_host`, because a
re-initialize drops it. It needs passwordless ssh plus `docker` group membership on the crAPI host (crAPI runs on Docker since 2026-12-03). To apply it by hand:

```bash
ssh mcropsey@192.168.1.101 'docker exec -i postgresdb sh -c "psql -U \$POSTGRES_USER -d crapi"' < crapi_db_fixes.sql
```

As a fallback, the user seed also retries signup through duplicate-key errors, because every failed insert still
advances the sequence.

**Store credit:** AT scans place real orders as the AT users, so their credit drains. Below the cheapest product's
price, the order APIs drop to partial coverage. The wrapper resets the credit of `at_seed.users` to `at_seed.credit`
($1000) in the DB on every run.

## Run

```bash
python3 crapi_traffic.py
```

That reads `crapi_config.yaml` from the current folder. To use a different
config file:

```bash
python3 crapi_traffic.py --config staging.yaml
```

### What a run does

Driven by the `run:` switches in the config:

- **warmup** — many distinct-consumer journeys (signup → login → browse) to
  build the observed-consumer count and move the API out of learning.
- **findings** — three labeled populations:
  - *authenticated* — valid sessions from the `mikeN` accounts,
  - *unauthenticated* — requests with no token at all,
  - *bad-token* — unsigned / expired / long-life / bypass tokens.

A typical first-day pattern is warmup-only (`run.findings: false`) to start the
learning clock, then flip to `run.findings: true` once the API reports out of
learning so the detection patterns actually surface.

## Troubleshooting

- **`Missing dependency. Run: pip install pyyaml`** — the venv isn't active or
  deps aren't installed. Re-activate and run the `pip install -r requirements.txt`
  step. Confirm with `python3 -m pip list | grep -i pyyaml`.
- **`obtained tokens for 0/9 known users`** — the `known_users.password` in the
  config doesn't match the lab accounts. Fix it and re-run.
- **`NotOpenSSLWarning ... LibreSSL`** (yellow line on macOS) — harmless, from
  the system Python's TLS build. It doesn't affect `http://` traffic. Silence it
  by uncommenting `urllib3<2` in `requirements.txt` and reinstalling.
- **`❌ Could not find VIN/PIN` (seed script)** — MailHog isn't reachable at
  `target.mailhog_base`, or it isn't the inbox crAPI delivers to. Verify with
  `curl <mailhog_base>/api/v1/messages` and confirm crAPI's SMTP points there.
- **Connection errors / timeouts** — confirm `target.base_url` is reachable
  (`curl <base_url>/identity/api/auth/login`) and raise `http.timeout` if the
  lab is slow.

## Notes

- Status codes printed in the run summary are crAPI's responses, **not** the
  sensor's verdict. Findings are raised by the monitoring platform after the
  learning period completes.
- Re-running is safe; warmup creates fresh throwaway accounts each time.

## Ongoing learning

Every `run_baseline_hourly.sh` run ends by calling `run_learning_slice.sh`, which
sends a small batch of new consumers (default 25, set `LEARN_CONSUMERS` to change)
so the API keeps learning. Each consumer is a fresh signup + email verify + login
with its own public client IP and token. Log: `logs/learning_slice.log`.

To run one batch by hand:

```
./run_learning_slice.sh 25
```
