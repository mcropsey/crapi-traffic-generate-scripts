#!/usr/bin/env python3
"""
crapi_learning_warmup.py
========================
Pushes every crAPI API through the sensor's learning period by generating many
DISTINCT consumers. The learning threshold (e.g. 2000 consumers) applies per
API, so each consumer walks (almost) the whole API surface, not just a few
endpoints like crapi_traffic.py's warmup does.

Per consumer: fresh signup -> VIN/PIN from MailHog -> add_vehicle -> browse,
location, video/picture CRUD, coupon, order lifecycle, mechanic report,
community post/comment, token APIs, OTP/password/email flows -> MailHog cleanup.

Lab-safety choices:
  * POST /workshop/api/shop/products  -> malformed body (no junk products in shop)
  * POST /workshop/api/mechanic/signup -> malformed body (avoids user_login
    sequence breakage documented in README)
  * password/email changes only touch the throwaway consumer itself
  * each consumer's MailHog messages are deleted afterwards

Usage:
  python3 crapi_learning_warmup.py --consumers 2500 --threads 12
  python3 crapi_learning_warmup.py --consumers 1 --verbose      # smoke test
"""
import argparse, os, quopri, random, re, string, sys, threading, time, uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests, yaml

UAS = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Gecko/20100101 Firefox/124.0",
    "crAPI-Mobile/2.3.1 (Android 14; Pixel 8)",
    "crAPI-Mobile/2.3.1 (iOS 17.4; iPhone15,3)",
    "okhttp/4.12.0",
]
COUPONS = ["TRAC075", "TRAC065", "TRAC125"]
MECHANIC = "TRAC_JHN"
TIMEOUT = 15
stats, lock = {}, threading.Lock()
VERBOSE = False
HOST_HDR = None   # set via --host-header when bypassing Cloudflare
LOC_REPEATS = 1   # --location-repeats
VEHICLE_ONLY = False   # --vehicle-only


def public_ip() -> str:
    """Random globally-routable IPv4 (no private/reserved ranges). Sensors don't
    count private 10.x addresses as distinct external consumers, so unauthenticated
    endpoints stayed at a flat consumer count."""
    import ipaddress
    while True:
        ip = ipaddress.IPv4Address(random.randint(0x01000000, 0xDFFFFFFF))
        if ip.is_global:
            return str(ip)


def bump(k, code):
    with lock:
        stats.setdefault(k, {})
        stats[k][code] = stats[k].get(code, 0) + 1


class C:
    """One distinct consumer."""
    def __init__(self, idx):
        self.idx = idx
        self.s = requests.Session()
        self.email = f"learn_{uuid.uuid4().hex[:10]}@my.lab"
        self.pw = "Learn" + str(random.randint(1000, 9999)) + "!a"
        self.token = ""
        self.hdrs = {"User-Agent": random.choice(UAS),
                     "X-Forwarded-For": public_ip()}

    def req(self, key, method, path, auth=True, **kw):
        h = dict(self.hdrs)
        if auth and self.token:
            h["Authorization"] = f"Bearer {self.token}"
        if HOST_HDR:
            h["Host"] = HOST_HDR
        h.update(kw.pop("headers", {}))
        try:
            r = self.s.request(method, f"{BASE}{path}", headers=h,
                               timeout=kw.pop("timeout", TIMEOUT), **kw)
            bump(key, r.status_code)
            if VERBOSE:
                print(f"  {r.status_code} {method:6} {path}  {r.text[:90]!r}")
            return r
        except requests.RequestException as e:
            bump(key, type(e).__name__)
            if VERBOSE:
                print(f"  ERR {method} {path} {e}")
            return None


def js(r):
    try:
        return r.json() if r is not None else {}
    except ValueError:
        return {}


# ── MailHog (search API: per-recipient, cheap even with many messages) ────────
def mh_msgs(email):
    try:
        r = requests.get(f"{MAILHOG}/api/v2/search", params={"kind": "to", "query": email,
                         "limit": 50}, timeout=10)
        return (r.json() or {}).get("items") or []
    except (requests.RequestException, ValueError):
        return []


def mh_body(m):
    raw = ((m.get("Content") or {}).get("Body")) or ((m.get("Raw") or {}).get("Data")) or ""
    try:
        raw = quopri.decodestring(raw.encode()).decode("utf-8", "replace")
    except Exception:
        pass
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw))


def mh_find(email, pattern, tries=8, delay=2):
    for _ in range(tries):
        for m in sorted(mh_msgs(email), key=lambda x: x.get("Created") or "", reverse=True):
            mm = re.search(pattern, mh_body(m), re.I)
            if mm:
                return mm
        time.sleep(delay)
    return None


def mh_cleanup(*emails):
    for e in emails:
        for m in mh_msgs(e):
            try:
                requests.delete(f"{MAILHOG}/api/v1/messages/{m['ID']}", timeout=5)
            except requests.RequestException:
                pass


# ── one consumer journey ──────────────────────────────────────────────────────
def journey(idx):
    c = C(idx)
    new_email = None
    try:
        # identity / auth
        c.req("signup", "POST", "/identity/api/auth/signup", auth=False, json={
            "name": "Learner " + "".join(random.choices(string.ascii_uppercase, k=3)),
            "email": c.email, "number": "".join(random.choices(string.digits, k=10)),
            "password": c.pw})
        r = None
        for _ in range(3):
            r = c.req("login", "POST", "/identity/api/auth/login", auth=False,
                      json={"email": c.email, "password": c.pw})
            if r is not None and r.ok:
                break
            time.sleep(1.5)
        c.token = js(r).get("token", "")
        if not c.token:
            bump("journey", "no_token")
            return
        c.req("verify", "POST", "/identity/api/auth/verify", auth=False, json={"token": c.token})
        c.req("login_tok_v4", "POST", "/identity/api/auth/v4.0/user/login-with-token",
              auth=False, json={"email": c.email, "token": c.token})
        c.req("login_tok_v27", "POST", "/identity/api/auth/v2.7/user/login-with-token",
              auth=False, json={"email": c.email, "token": c.token})
        c.req("dashboard", "GET", "/identity/api/v2/user/dashboard")

        # vehicle: VIN/PIN from the signup email (fallback: resend_email)
        vin = pin = None  # VIN/PIN from the signup welcome email (resend_email is called AFTER
                          # add_vehicle: a second email in the same second made us pick a stale VIN)
        mv = mh_find(c.email, tries=15, pattern=r"VIN:\s*([A-HJ-NPR-Z0-9]{17}).{0,200}?Pincode:\s*(\d+)")
        if mv:
            vin, pin = mv.group(1), mv.group(2)
        c.req("add_vehicle", "POST", "/identity/api/v2/vehicle/add_vehicle",
              json={"vin": vin or "0BADVIN0000000000", "pincode": pin or "0000"})
        c.req("resend_email", "POST", "/identity/api/v2/vehicle/resend_email")
        vr = c.req("vehicles", "GET", "/identity/api/v2/vehicle/vehicles")
        vl = js(vr) if isinstance(js(vr), list) else []
        if vl:
            vin = vl[0].get("vin") or vin
            for _ in range(LOC_REPEATS):   # owner re-reads own car: teaches 1 user <-> 1 vehicle
                c.req("vehicle_location", "GET", f"/identity/api/v2/vehicle/{vl[0].get('uuid')}/location")
                if LOC_REPEATS > 1:
                    time.sleep(random.uniform(1.0, 4.0))
                    if random.random() < 0.3:
                        c.req("vehicles", "GET", "/identity/api/v2/vehicle/vehicles")
        bump("journey.vehicle", "ok" if vl else "missing")
        if VEHICLE_ONLY:
            bump("journey", "done")
            return

        # media
        c.req("pictures", "POST", "/identity/api/v2/user/pictures",
              files={"file": ("me.png", b"\x89PNG\r\n\x1a\nlearn", "image/png")})
        vr = c.req("video_upload", "POST", "/identity/api/v2/user/videos",
                   files={"file": ("clip.mp4", b"\x00\x00\x00\x18ftypmp42learn", "video/mp4")})
        vid = js(vr).get("id")
        if vid:
            c.req("video_get", "GET", f"/identity/api/v2/user/videos/{vid}")
            c.req("video_put", "PUT", f"/identity/api/v2/user/videos/{vid}",
                  json={"videoName": f"trip-{idx}.mp4"})
            c.req("convert_video", "GET", "/identity/api/v2/user/videos/convert_video",
                  params={"video_id": vid})

        # community
        c.req("posts_recent", "GET", "/community/api/v2/community/posts/recent")
        pr = c.req("post_create", "POST", "/community/api/v2/community/posts",
                   json={"title": random.choice(["Trip review", "Oil change", "New tires"]),
                         "content": "Smooth drive today."})
        pid = js(pr).get("id")
        if pid:
            c.req("post_get", "GET", f"/community/api/v2/community/posts/{pid}")
            c.req("post_comment", "POST", f"/community/api/v2/community/posts/{pid}/comment",
                  json={"content": "Thanks for sharing!"})

        # coupons + shop
        code = random.choice(COUPONS)
        cr = c.req("validate_coupon", "POST", "/community/api/v2/coupon/validate-coupon",
                   json={"coupon_code": code})
        c.req("apply_coupon", "POST", "/workshop/api/shop/apply_coupon",
              json={"coupon_code": code, "amount": int(float(js(cr).get("amount") or 75))})
        c.req("new_coupon", "POST", "/community/api/v2/coupon/new-coupon",
              json={"coupon_code": f"LRN{uuid.uuid4().hex[:8].upper()}", "amount": "5"})
        pr = c.req("products", "GET", "/workshop/api/shop/products")
        prods = js(pr).get("products") or []
        c.req("product_add", "POST", "/workshop/api/shop/products", json={"name": ""})  # malformed on purpose
        if prods:
            cheapest = min(prods, key=lambda p: float(p.get("price") or 1e9))
            orr = c.req("order_create", "POST", "/workshop/api/shop/orders",
                        json={"product_id": cheapest["id"], "quantity": 1})
            oid = js(orr).get("id")
            c.req("orders_all", "GET", "/workshop/api/shop/orders/all")
            if oid:
                c.req("order_get", "GET", f"/workshop/api/shop/orders/{oid}")
                c.req("order_put", "PUT", f"/workshop/api/shop/orders/{oid}",
                      json={"product_id": cheapest["id"], "quantity": 1})
                c.req("return_order", "POST", "/workshop/api/shop/orders/return_order",
                      params={"order_id": oid})
        else:
            c.req("orders_all", "GET", "/workshop/api/shop/orders/all")
        c.req("return_qr", "GET", "/workshop/api/shop/return_qr_code",
              headers={"Accept": "*/*"})

        # mechanic
        c.req("mechanics", "GET", "/workshop/api/mechanic/")
        mr = c.req("contact_mechanic", "POST", "/workshop/api/merchant/contact_mechanic", json={
            "mechanic_code": MECHANIC, "problem_details": "Strange noise when braking",
            "vin": vin or "0BADVIN0000000000",
            "mechanic_api": f"{MECH_API}/workshop/api/mechanic/receive_report",
            "repeat_request_if_failed": False, "number_of_repeats": 1}, timeout=30)
        rid = (js(mr).get("response_from_mechanic_api") or {}).get("id")
        if rid:
            c.req("mechanic_report", "GET", "/workshop/api/mechanic/mechanic_report",
                  params={"report_id": rid})
        c.req("receive_report", "GET", "/workshop/api/mechanic/receive_report", params={
            "mechanic_code": MECHANIC, "problem_details": "Check engine light",
            "vin": vin or "0BADVIN0000000000"})
        c.req("service_requests", "GET", "/workshop/api/mechanic/service_requests")
        c.req("mechanic_signup", "POST", "/workshop/api/mechanic/signup", json={})  # malformed on purpose
        c.req("mgmt_users", "GET", "/workshop/api/management/users/all")
        c.req("genai_state", "GET", "/chatbot/genai/state")

        # destructive-to-self, last
        if vid:
            c.req("video_delete", "DELETE", f"/identity/api/v2/user/videos/{vid}")
            c.req("admin_video_delete", "DELETE", f"/identity/api/v2/admin/videos/{vid}")
        c.req("forget_password", "POST", "/identity/api/auth/forget-password", auth=False,
              json={"email": c.email})
        mo = mh_find(c.email, r"OTP[^0-9]{0,40}(\d{4,6})", tries=4)
        newpw = c.pw + "x"
        c.req("check_otp_v3", "POST", "/identity/api/auth/v3/check-otp", auth=False,
              json={"email": c.email, "otp": mo.group(1) if mo else "0000", "password": newpw})
        c.req("check_otp_v2", "POST", "/identity/api/auth/v2/check-otp", auth=False,
              json={"email": c.email, "otp": "0000", "password": newpw})
        c.req("reset_password", "POST", "/identity/api/v2/user/reset-password",
              json={"email": c.email, "password": newpw + "y"})
        new_email = f"moved_{uuid.uuid4().hex[:8]}@my.lab"
        c.req("change_email", "POST", "/identity/api/v2/user/change-email",
              json={"old_email": c.email, "new_email": new_email})
        mt = mh_find(new_email, r"token[^A-Za-z0-9]{0,20}([A-Za-z0-9]{6,})", tries=3)
        c.req("verify_email_token", "POST", "/identity/api/v2/user/verify-email-token",
              json={"old_email": c.email, "new_email": new_email,
                    "token": mt.group(1) if mt else "BADTOKEN"})
        bump("journey", "done")
    except Exception as e:
        bump("journey", f"exc:{type(e).__name__}")
        if VERBOSE:
            raise
    finally:
        mh_cleanup(c.email, *( [new_email] if new_email else []))
        c.s.close()


def main():
    global BASE, MAILHOG, VERBOSE, HOST_HDR, PUBLIC, MECH_API, LOC_REPEATS, VEHICLE_ONLY
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                     "crapi_config.yaml"))
    ap.add_argument("--consumers", type=int, default=2500)
    ap.add_argument("--threads", type=int, default=12)
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--location-repeats", type=int, default=1,
                    help="times each consumer re-reads its OWN vehicle location (BOLA ownership signal)")
    ap.add_argument("--vehicle-only", action="store_true",
                    help="stop each journey after signup/vehicle/location (fast ownership warmup)")
    ap.add_argument("--base-url", help="override target, e.g. http://192.168.1.100 (Kong direct, skips Cloudflare limits)")
    ap.add_argument("--host-header", help="Host header to send with --base-url, e.g. crapi.cropseyit.com")
    ap.add_argument("--mechanic-api", help="base URL crAPI itself calls for contact_mechanic "
                    "(server-side), e.g. http://192.168.1.101:8888 to avoid Cloudflare 429s")
    ap.add_argument("--mailhog", help="override MailHog URL, e.g. http://192.168.1.101:8025")
    a = ap.parse_args()
    cfg = yaml.safe_load(open(a.config)) or {}
    BASE = cfg["target"]["base_url"].rstrip("/")
    MAILHOG = cfg["target"]["mailhog_base"].rstrip("/")
    PUBLIC = BASE
    BASE = (a.base_url or BASE).rstrip("/")
    MAILHOG = (a.mailhog or MAILHOG).rstrip("/")
    HOST_HDR = a.host_header
    MECH_API = (a.mechanic_api or PUBLIC).rstrip("/")
    VERBOSE = a.verbose
    LOC_REPEATS = max(1, a.location_repeats)
    VEHICLE_ONLY = a.vehicle_only
    print(f"[{time.strftime('%F %T')}] learning warmup: {a.consumers} consumers, "
          f"{a.threads} threads -> {BASE}", flush=True)
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=a.threads) as ex:
        futs = [ex.submit(journey, i) for i in range(a.consumers)]
        for n, _ in enumerate(as_completed(futs), 1):
            if n % 100 == 0:
                print(f"[{time.strftime('%F %T')}] {n}/{a.consumers} consumers "
                      f"({time.time()-t0:.0f}s) journey={stats.get('journey')}", flush=True)
    print("\n--- status codes per API ---")
    for k in sorted(stats):
        print(f"{k:20} {stats[k]}")
    print(f"total {time.time()-t0:.0f}s")


if __name__ == "__main__":
    main()
