#!/usr/bin/env python3
"""
crAPI Seed / Auto-Enroll Script
===============================
Registers the lab users defined in crapi_config.yaml, grabs each user's
VIN/PIN from MailHog, adds their vehicle, and creates a forum post.

Reads its target URLs and shared password from the SAME YAML config as
crapi_traffic.py, so both stay in sync:
    target.base_url        -> crAPI
    target.mailhog_base    -> MailHog
    known_users.emails     -> which users to enroll
    known_users.password   -> shared password

Run:
    python3 crapi_seed_users_cars_forums.py
    python3 crapi_seed_users_cars_forums.py --config other.yaml

Dependencies:  pip install requests pyyaml

Fixes vs. the original (intermittent "vehicle not added"):
  1. add_vehicle now RETRIES with backoff instead of giving up after one
     pass. The real cause wasn't a slow program -- it was a readiness race:
     right after signup crAPI's identity/vehicle service often isn't ready,
     so the single immediate attempt failed. Retrying clears it.
  2. get_vin_and_pin now uses the NEWEST matching email (sorted by MailHog's
     Created timestamp) instead of the first one it happens to see, so a
     stale VIN left in MailHog from a previous run can't poison the add.
  3. Idempotent: an "already added" response is treated as success, and
     request timeouts were added everywhere so a hung call can't stall a run.
"""

import argparse
import os
import re
import sys
import time
import quopri

import requests


# ── Tunables ──────────────────────────────────────────────────────────────────
HTTP_TIMEOUT       = 10     # per-request timeout (seconds)
VEHICLE_RETRIES    = 6      # how many times to retry add_vehicle
VEHICLE_DELAY      = 5      # seconds between add_vehicle retries
POST_RETRIES       = 3      # how many times to retry create_post
POST_DELAY         = 4      # seconds between create_post retries


# ── Config loading ────────────────────────────────────────────────────────────
def load_config(path):
    try:
        import yaml
    except ImportError:
        sys.exit("Missing dependency. Run:  pip install pyyaml")
    if not os.path.exists(path):
        sys.exit(f"Config file not found: {path}")
    with open(path) as f:
        return yaml.safe_load(f) or {}


def build_users(emails):
    """Derive name/phone for each configured email. The numeric suffix in the
    local part (mike1 -> 1) drives the lab name; phone is generated as 10-digit."""
    users = []
    for pos, email in enumerate(emails, start=1):
        m = re.search(r"(\d+)", email.split("@")[0])
        n = m.group(1) if m else str(pos)
        users.append({
            "name": f"Mike Williams{n}",
            "email": email,
            "phone": f"{pos:03d}-{pos:03d}-{pos:04d}",
        })
    return users


# ── Helpers ───────────────────────────────────────────────────────────────────
def banner(msg):
    print(f"\n{'='*60}\n  {msg}\n{'='*60}")


def fmt_dur(seconds):
    """Human-readable duration, e.g. '4m 12s' / '9s'."""
    m, s = divmod(int(round(seconds)), 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}h {m:02d}m {s:02d}s"
    if m:
        return f"{m}m {s:02d}s"
    return f"{s}s"


def decode_body(raw_data):
    """Decode quoted-printable email and strip HTML tags."""
    try:
        decoded = quopri.decodestring(raw_data.encode()).decode("utf-8", errors="replace")
    except Exception:
        decoded = raw_data
    plain = re.sub(r"<[^>]+>", " ", decoded)
    plain = re.sub(r"\s+", " ", plain).strip()
    return plain


SIGNUP_SEQ_RETRIES = 200   # see register(): duplicate-key retries after a DB restore


def register(user):
    """Sign the user up.

    After a crAPI DB restore/re-init the Postgres sequence user_login_id_seq can
    lag behind max(user_login.id). Every signup then fails with
    'duplicate key value violates unique constraint "user_login_pkey"', but each
    failed INSERT still advances the sequence by one -- so retrying walks it past
    the existing rows and signup heals itself (no DB access needed).
    Permanent fix on the crAPI host:
      SELECT setval('user_login_id_seq',  (SELECT max(id) FROM user_login));
      SELECT setval('user_details_id_seq', (SELECT max(id) FROM user_details));
    """
    r = None
    for attempt in range(1, SIGNUP_SEQ_RETRIES + 1):
        try:
            r = requests.post(
                f"{CRAPI_BASE}/identity/api/auth/signup",
                json={
                    "name":     user["name"],
                    "email":    user["email"],
                    "number":   user["phone"],
                    "password": PASSWORD,
                },
                timeout=HTTP_TIMEOUT,
            )
        except requests.RequestException as e:
            print(f"  Register → request error: {e}")
            return False
        if "duplicate key" in r.text and "_pkey" in r.text:
            if attempt == 1:
                print("  Register → DB id sequence is behind; retrying to advance it...")
            continue
        break
    if attempt > 1:
        print(f"  Register → sequence advanced after {attempt - 1} duplicate-key retries")
    print(f"  Register → {r.status_code}: {r.text.strip()[:200]}")
    if r.status_code == 403 and "already registered" in r.text.lower():
        return "exists"
    return r.status_code in (200, 201)


def get_vin_and_pin(email, retries=15, delay=4):
    """Poll MailHog for the FRESHEST VIN/PIN email addressed to `email`.

    Previously this returned the first matching email it found. If MailHog
    still held an email from an earlier run (e.g. crAPI's DB was reset but
    MailHog wasn't cleared), that stale VIN could be picked and the later
    add_vehicle would fail. Sorting newest-first avoids that.
    """
    for attempt in range(1, retries + 1):
        print(f"  MailHog attempt {attempt}/{retries}...")
        try:
            r = requests.get(f"{MAILHOG_BASE}/api/v1/messages", timeout=5)
            r.raise_for_status()
        except requests.RequestException as e:
            print(f"  MailHog error: {e}")
            time.sleep(delay)
            continue

        # Collect every message addressed to this user...
        matches = []
        for msg in (r.json() or []):
            if not isinstance(msg, dict):
                continue
            raw     = msg.get("Raw") or {}
            to_raw  = " ".join(raw.get("To") or [])
            content = msg.get("Content") or {}
            to_hdr  = " ".join((content.get("Headers") or {}).get("To") or [])
            if email.lower() in (to_raw + " " + to_hdr).lower():
                matches.append(msg)

        # ...and look at the newest first so we use the freshest VIN/PIN.
        matches.sort(key=lambda m: m.get("Created") or "", reverse=True)

        for msg in matches:
            raw   = msg.get("Raw") or {}
            plain = decode_body(raw.get("Data") or "")
            vin_match = re.search(r"VIN:\s*([A-HJ-NPR-Z0-9]{17})", plain, re.IGNORECASE)
            pin_match = re.search(r"Pincode:\s*(\d+)", plain, re.IGNORECASE)
            if vin_match and pin_match:
                vin = vin_match.group(1)
                pin = pin_match.group(1)
                print(f"  ✅ VIN: {vin}  PIN: {pin}")
                return vin, pin

        if matches:
            newest = decode_body((matches[0].get("Raw") or {}).get("Data") or "")
            print(f"  Found {len(matches)} email(s) but no VIN/PIN yet: {newest[:160]}")
        print(f"  Email not ready yet — waiting {delay}s...")
        time.sleep(delay)

    print(f"  ❌ Could not find VIN/PIN for {email}")
    return None, None


def login(email, retries=4, delay=3):
    """Log in, retrying briefly in case the user record isn't committed yet."""
    for attempt in range(1, retries + 1):
        try:
            r = requests.post(
                f"{CRAPI_BASE}/identity/api/auth/login",
                json={"email": email, "password": PASSWORD},
                timeout=HTTP_TIMEOUT,
            )
        except requests.RequestException as e:
            print(f"  Login attempt {attempt}/{retries} → request error: {e}")
            time.sleep(delay)
            continue

        print(f"  Login attempt {attempt}/{retries} → {r.status_code}")
        if r.status_code == 200:
            token = r.json().get("token")
            if token:
                return token
            print("  ❌ No token in response")
        else:
            print(f"  Login not ready: {r.text.strip()[:160]}")

        if attempt < retries:
            time.sleep(delay)

    print("  ❌ Login failed after retries")
    return None


def add_vehicle(token, vin, pin, retries=VEHICLE_RETRIES, delay=VEHICLE_DELAY):
    """Add the vehicle, retrying with backoff.

    This is the main fix. crAPI's vehicle/identity service is frequently not
    ready in the moment right after signup, so the original single immediate
    pass (string pin, then int pin, then give up) failed intermittently.
    We now retry the whole thing a few times with a delay between rounds.
    """
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    # crAPI has historically accepted the pincode as either a string or an int,
    # so try both forms within each round.
    pin_variants = [pin]
    try:
        pin_variants.append(int(pin))
    except (TypeError, ValueError):
        pass

    last = "no response"
    for attempt in range(1, retries + 1):
        for pin_val in pin_variants:
            try:
                r = requests.post(
                    f"{CRAPI_BASE}/identity/api/v2/vehicle/add_vehicle",
                    json={"vin": vin, "pincode": pin_val},
                    headers=headers, timeout=HTTP_TIMEOUT,
                )
            except requests.RequestException as e:
                last = f"request error: {e}"
                continue

            body = r.text.strip()
            if r.status_code in (200, 201):
                print(f"  Add vehicle → {r.status_code}: {body}")
                print("  ✅ Vehicle added!")
                return True
            # Re-running against an already-seeded DB shouldn't count as a fail.
            if "already" in body.lower():
                print(f"  Add vehicle → {r.status_code}: {body}")
                print("  ✅ Vehicle already present — treating as success.")
                return True
            last = f"{r.status_code}: {body[:160]}"

        print(f"  Add vehicle attempt {attempt}/{retries} → {last}")
        if attempt < retries:
            time.sleep(delay)

    print(f"  ❌ Failed to add vehicle after {retries} attempts ({last})")
    return False


def create_post(token, name, retries=POST_RETRIES, delay=POST_DELAY):
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    payload = {
        "title":   f"Sample Post from {name}",
        "content": f"Sample post from {name}",
    }
    last = "no response"
    for attempt in range(1, retries + 1):
        try:
            r = requests.post(
                f"{CRAPI_BASE}/community/api/v2/community/posts",
                json=payload, headers=headers, timeout=HTTP_TIMEOUT,
            )
        except requests.RequestException as e:
            last = f"request error: {e}"
            print(f"  Create post attempt {attempt}/{retries} → {last}")
            if attempt < retries:
                time.sleep(delay)
            continue

        body = r.text.strip()
        if r.status_code in (200, 201):
            print(f"  Create post → {r.status_code}: {body}")
            print("  ✅ Post created!")
            return True
        last = f"{r.status_code}: {body[:160]}"
        print(f"  Create post attempt {attempt}/{retries} → {last}")
        if attempt < retries:
            time.sleep(delay)

    print(f"  ❌ Failed to create post after {retries} attempts ({last})")
    return False


# ── Main ───────────────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description="crAPI lab seed/enroll (config-driven)")
    ap.add_argument("--config", default="crapi_config.yaml",
                    help="path to the YAML config file (default: crapi_config.yaml)")
    args = ap.parse_args()
    cfg = load_config(args.config)

    global CRAPI_BASE, MAILHOG_BASE, PASSWORD
    target = cfg.get("target", {}) or {}
    CRAPI_BASE   = str(target.get("base_url", "http://localhost:8888")).rstrip("/")
    MAILHOG_BASE = str(target.get("mailhog_base", "http://localhost:8025")).rstrip("/")

    ku = cfg.get("known_users", {}) or {}
    num_users = ku["num_users"]
    emails = [f"mike{i}@my.lab" for i in range(1, num_users + 1)]
    PASSWORD = ku.get("password", "Mylab123!")
    users    = build_users(emails)

    banner(f"crAPI Bulk Enroll — {len(users)} users")
    print(f"Config:  {args.config}")
    print(f"Target:  {CRAPI_BASE}")
    print(f"MailHog: {MAILHOG_BASE}")

    start = time.time()
    results = []

    for user in users:
        banner(f"Processing {user['email']}")
        print(f"  Name:  {user['name']}")
        print(f"  Phone: {user['phone']}")

        reg = register(user)
        if reg == "exists":
            results.append({**user, "vin": "-", "pin": "-", "post": "-", "status": "⏭️  already registered (skipped)"})
            continue
        if not reg:
            results.append({**user, "vin": "N/A", "pin": "N/A", "post": "❌", "status": "❌ FAILED - registration"})
            continue

        print("  Waiting 3s for welcome email...")
        time.sleep(3)

        vin, pin = get_vin_and_pin(user["email"])
        if not vin:
            results.append({**user, "vin": "N/A", "pin": "N/A", "post": "❌", "status": "❌ FAILED - no VIN/PIN"})
            continue

        token = login(user["email"])
        if not token:
            results.append({**user, "vin": vin, "pin": pin, "post": "❌", "status": "❌ FAILED - login"})
            continue

        vehicle_ok = add_vehicle(token, vin, pin)
        post_ok    = create_post(token, user["name"])

        results.append({
            **user,
            "vin":    vin,
            "pin":    pin,
            "post":   "✅" if post_ok else "❌",
            "status": "✅ SUCCESS" if (vehicle_ok and post_ok) else "⚠️  PARTIAL",
        })

        time.sleep(2)

    banner("Summary")
    print(f"{'Email':<20} {'Name':<20} {'Phone':<15} {'VIN':<20} {'PIN':<6} {'Post':<6} Status")
    print("-" * 110)
    for r in results:
        print(f"{r['email']:<20} {r['name']:<20} {r['phone']:<15} {r['vin']:<20} {r['pin']:<6} {r['post']:<6} {r['status']}")

    total = time.time() - start
    print(f"\nTotal run time: {fmt_dur(total)} ({total:.1f}s)")


if __name__ == "__main__":
    main()
