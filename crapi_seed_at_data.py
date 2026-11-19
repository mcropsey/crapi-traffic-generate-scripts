#!/usr/bin/env python3
"""
crAPI Active Testing data seed
==============================
Makes sure the Active Testing (AT) scan users own every object the crAPI APIs
need, so the AT Coverage Center can reach them after a crAPI re-initialize.

Run AFTER crapi_seed_users_cars_forums.py (which creates mikeN + a vehicle each):

    python3 crapi_seed_at_data.py                 # users from at_seed.users in the config
    python3 crapi_seed_at_data.py --users mike1@my.lab mike2@my.lab
    python3 crapi_seed_at_data.py --config other.yaml

For each AT user, idempotently:
  1. Login works with the shared password. If NOT (an AT scan exercising
     reset-password / change-email will change it), repair it via crAPI's own
     flow: forget-password -> OTP from MailHog -> check-otp with the password.
  2. Has a vehicle (if missing: resend_email -> VIN/PIN from MailHog -> add_vehicle).
  3. Has a profile video          -> DELETE/GET /identity/api/v2/user/videos/{id}, convert_video
  4. Has a shop order             -> GET/PUT /workshop/api/shop/orders/{id}, return_order
     (tops up store credit with a default coupon first if needed)
  5. Has a mechanic service report -> GET /workshop/api/mechanic/mechanic_report, receive_report
  6. Confirms the default coupons exist -> validate-coupon / apply_coupon

Prints a summary of the IDs/values to paste into AT's Request Editor if an
API still shows partial coverage.

Dependencies:  pip install requests pyyaml
"""

import argparse
import os
import quopri
import re
import sys
import time

import requests

HTTP_TIMEOUT = 15
DEFAULT_USERS = ["mike1@my.lab", "mike2@my.lab"]
DEFAULT_COUPONS = ["TRAC075", "TRAC065", "TRAC125"]   # crAPI ships these in MongoDB
DEFAULT_MECHANIC = "TRAC_JHN"                          # crAPI default mechanic
MIN_CREDIT = 15.0                                      # top up if below this before ordering


# ── config ────────────────────────────────────────────────────────────────────
def load_config(path):
    try:
        import yaml
    except ImportError:
        sys.exit("Missing dependency. Run:  pip install pyyaml")
    if not os.path.exists(path):
        sys.exit(f"Config file not found: {path}")
    with open(path) as f:
        return yaml.safe_load(f) or {}


def banner(msg):
    print(f"\n{'=' * 64}\n  {msg}\n{'=' * 64}")


# ── MailHog ───────────────────────────────────────────────────────────────────
def _decode(raw):
    try:
        txt = quopri.decodestring(raw.encode()).decode("utf-8", errors="replace")
    except Exception:
        txt = raw
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", txt)).strip()


def mailhog_find(email, pattern, since_iso, retries=15, delay=3):
    """Newest MailHog message to `email` created at/after `since_iso` whose body
    matches `pattern`; returns the regex match or None."""
    for _ in range(retries):
        try:
            msgs = requests.get(f"{MAILHOG}/api/v1/messages", timeout=10).json() or []
        except (requests.RequestException, ValueError) as e:
            print(f"    MailHog error: {e}")
            time.sleep(delay)
            continue
        hits = []
        for m in msgs:
            raw = (m or {}).get("Raw") or {}
            if email.lower() not in " ".join(raw.get("To") or []).lower():
                continue
            if (m.get("Created") or "") < since_iso:
                continue
            mm = re.search(pattern, _decode(raw.get("Data") or ""), re.IGNORECASE)
            if mm:
                hits.append((m.get("Created") or "", mm))
        if hits:
            return sorted(hits, key=lambda h: h[0])[-1][1]
        time.sleep(delay)
    return None


def now_iso(skew=10):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - skew))


# ── crAPI calls ───────────────────────────────────────────────────────────────
def login(email):
    try:
        r = requests.post(f"{BASE}/identity/api/auth/login",
                          json={"email": email, "password": PASSWORD}, timeout=HTTP_TIMEOUT)
        return (r.json() or {}).get("token") if r.ok else None
    except (requests.RequestException, ValueError):
        return None


def repair_password(email):
    """forget-password -> OTP (MailHog) -> check-otp (v3, then v2) sets PASSWORD."""
    since = now_iso()
    r = requests.post(f"{BASE}/identity/api/auth/forget-password",
                      json={"email": email}, timeout=HTTP_TIMEOUT)
    print(f"    forget-password -> {r.status_code}")
    if not r.ok:
        return False
    m = mailhog_find(email, r"OTP[^0-9]{0,40}(\d{4,6})", since)
    if not m:
        print("    ❌ no OTP email found in MailHog")
        return False
    otp = m.group(1)
    for ver in ("v3", "v2"):
        r = requests.post(f"{BASE}/identity/api/auth/{ver}/check-otp",
                          json={"email": email, "otp": otp, "password": PASSWORD},
                          timeout=HTTP_TIMEOUT)
        print(f"    check-otp ({ver}) -> {r.status_code}: {r.text.strip()[:80]}")
        if r.ok:
            return True
    return False


def ensure_login(email):
    token = login(email)
    if token:
        print("  ✅ login OK")
        return token
    print("  ⚠️  login failed with the shared password -> repairing via OTP reset")
    if repair_password(email):
        token = login(email)
        if token:
            print("  ✅ password restored, login OK")
            return token
    print("  ❌ could not log in")
    return None


def H(token):
    return {"Authorization": f"Bearer {token}"}


def ensure_vehicle(email, token):
    v = requests.get(f"{BASE}/identity/api/v2/vehicle/vehicles", headers=H(token), timeout=HTTP_TIMEOUT)
    vehicles = v.json() if v.ok else []
    if isinstance(vehicles, list) and vehicles:
        vin = vehicles[0].get("vin")
        print(f"  ✅ vehicle present: VIN {vin}")
        return vin
    print("  ⚠️  no vehicle -> resend_email + add_vehicle")
    since = now_iso()
    requests.post(f"{BASE}/identity/api/v2/vehicle/resend_email", headers=H(token), timeout=HTTP_TIMEOUT)
    vin_m = mailhog_find(email, r"VIN:\s*([A-HJ-NPR-Z0-9]{17})", since)
    pin_m = mailhog_find(email, r"Pincode:\s*(\d+)", since)
    if not (vin_m and pin_m):
        print("  ❌ VIN/PIN email not found")
        return None
    vin, pin = vin_m.group(1), pin_m.group(1)
    for _ in range(6):
        r = requests.post(f"{BASE}/identity/api/v2/vehicle/add_vehicle", headers=H(token),
                          json={"vin": vin, "pincode": pin}, timeout=HTTP_TIMEOUT)
        if r.ok or "already" in r.text.lower():
            print(f"  ✅ vehicle added: VIN {vin}")
            return vin
        time.sleep(5)
    print(f"  ❌ add_vehicle failed: {r.status_code} {r.text[:120]}")
    return None


def dashboard(token):
    r = requests.get(f"{BASE}/identity/api/v2/user/dashboard", headers=H(token), timeout=HTTP_TIMEOUT)
    return r.json() if r.ok else {}


def ensure_video(token):
    d = dashboard(token)
    if d.get("video_id"):
        print(f"  ✅ video present: id {d['video_id']}")
        return d["video_id"]
    r = requests.post(f"{BASE}/identity/api/v2/user/videos", headers=H(token),
                      files={"file": ("at-seed.mp4", b"\x00\x00\x00\x18ftypmp42at-seed-video")},
                      timeout=HTTP_TIMEOUT)
    if r.ok:
        vid = (r.json() or {}).get("id")
        print(f"  ✅ video uploaded: id {vid}")
        return vid
    print(f"  ❌ video upload failed: {r.status_code} {r.text[:120]}")
    return None


def top_up_credit(token):
    """Apply default coupons (each works once per user) until credit >= MIN_CREDIT."""
    for code in DEFAULT_COUPONS:
        credit = float(dashboard(token).get("available_credit") or 0)
        if credit >= MIN_CREDIT:
            return credit
        v = requests.post(f"{BASE}/community/api/v2/coupon/validate-coupon", headers=H(token),
                          json={"coupon_code": code}, timeout=HTTP_TIMEOUT)
        if not v.ok:
            continue
        amount = (v.json() or {}).get("amount")
        r = requests.post(f"{BASE}/workshop/api/shop/apply_coupon", headers=H(token),
                          json={"coupon_code": code, "amount": float(amount or 0)},
                          timeout=HTTP_TIMEOUT)
        print(f"    apply_coupon {code} -> {r.status_code}: {r.text.strip()[:80]}")
    return float(dashboard(token).get("available_credit") or 0)


def ensure_order(token):
    r = requests.get(f"{BASE}/workshop/api/shop/orders/all", headers=H(token), timeout=HTTP_TIMEOUT)
    orders = (r.json() or {}).get("orders", []) if r.ok else []
    if orders:
        print(f"  ✅ order present: id {orders[0]['id']}")
        return orders[0]["id"]
    products = requests.get(f"{BASE}/workshop/api/shop/products", headers=H(token),
                            timeout=HTTP_TIMEOUT).json().get("products", [])
    if not products:
        print("  ❌ no products to order (run crapi_seed_parts.py)")
        return None
    cheapest = min(products, key=lambda p: float(p.get("price") or 1e9))
    if float(dashboard(token).get("available_credit") or 0) < float(cheapest["price"]):
        print(f"    credit low -> topping up; now {top_up_credit(token):.2f}")
    r = requests.post(f"{BASE}/workshop/api/shop/orders", headers=H(token),
                      json={"product_id": cheapest["id"], "quantity": 1}, timeout=HTTP_TIMEOUT)
    if r.ok:
        oid = (r.json() or {}).get("id")
        print(f"  ✅ order placed: id {oid} ({cheapest['name']})")
        return oid
    print(f"  ❌ order failed: {r.status_code} {r.text[:120]}")
    return None


def ensure_mechanic_report(token, vin):
    if not vin:
        print("  ❌ no VIN -> cannot contact mechanic")
        return None
    r = requests.post(f"{BASE}/workshop/api/merchant/contact_mechanic", headers=H(token), json={
        "mechanic_code": DEFAULT_MECHANIC,
        "problem_details": "Seeded service request for Active Testing coverage",
        "vin": vin,
        "mechanic_api": f"{BASE}/workshop/api/mechanic/receive_report",
        "repeat_request_if_failed": False,
        "number_of_repeats": 1,
    }, timeout=30)
    if r.ok:
        rid = ((r.json() or {}).get("response_from_mechanic_api") or {}).get("id")
        print(f"  ✅ mechanic report created: report_id {rid}")
        return rid
    print(f"  ❌ contact_mechanic failed: {r.status_code} {r.text[:120]}")
    return None


def check_coupons(token):
    ok = []
    for code in DEFAULT_COUPONS:
        r = requests.post(f"{BASE}/community/api/v2/coupon/validate-coupon", headers=H(token),
                          json={"coupon_code": code}, timeout=HTTP_TIMEOUT)
        if r.ok:
            ok.append(code)
    print(f"  {'✅' if ok else '❌'} valid coupons: {', '.join(ok) or 'none'}")
    return ok


# ── main ──────────────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description="Seed crAPI objects for Active Testing users")
    ap.add_argument("--config", default="crapi_config.yaml")
    ap.add_argument("--users", nargs="*", help="override at_seed.users from the config")
    args = ap.parse_args()
    cfg = load_config(args.config)

    global BASE, MAILHOG, PASSWORD
    target = cfg.get("target", {}) or {}
    BASE = str(target.get("base_url", "http://localhost:8888")).rstrip("/")
    MAILHOG = str(target.get("mailhog_base", "http://localhost:8025")).rstrip("/")
    PASSWORD = (cfg.get("known_users", {}) or {}).get("password", "Mylab123!")
    users = args.users or (cfg.get("at_seed", {}) or {}).get("users") or DEFAULT_USERS

    banner(f"crAPI Active Testing seed — {len(users)} user(s)")
    print(f"Target:  {BASE}\nMailHog: {MAILHOG}")

    rows, mechanic_code = [], DEFAULT_MECHANIC
    for email in users:
        banner(email)
        token = ensure_login(email)
        if not token:
            rows.append((email, "❌ login", "", "", "", ""))
            continue
        vin = ensure_vehicle(email, token)
        video = ensure_video(token)
        order = ensure_order(token)
        report = ensure_mechanic_report(token, vin)
        coupons = check_coupons(token)
        ok = all([vin, video, order, report, coupons])
        rows.append((email, "✅" if ok else "⚠️ partial", vin or "-", video or "-",
                     order or "-", report or "-"))

    banner("Summary (values for AT Request Editor if needed)")
    print(f"{'User':<16} {'Status':<11} {'VIN':<19} {'video_id':<9} {'order_id':<9} report_id")
    for r in rows:
        print(f"{r[0]:<16} {r[1]:<11} {str(r[2]):<19} {str(r[3]):<9} {str(r[4]):<9} {r[5]}")
    print(f"\nmechanic_code: {mechanic_code}   coupons: {', '.join(DEFAULT_COUPONS)}")
    sys.exit(0 if all(r[1] == "✅" for r in rows) else 1)


if __name__ == "__main__":
    main()
