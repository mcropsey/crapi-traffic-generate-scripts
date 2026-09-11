#!/usr/bin/env python3
"""Baseline 13: Normal coupon application"""
import argparse, sys, time, random
from pathlib import Path
from typing import Optional, Dict, Any
import requests, yaml

def load_config(path: str) -> dict:
    with open(path, "r") as f:
        return yaml.safe_load(f)

def login(base_url: str, email: str, password: str, timeout: float = 15) -> Optional[str]:
    try:
        r = requests.post(f"{base_url.rstrip('/')}/identity/api/auth/login",
                         json={"email": email, "password": password}, timeout=timeout)
        return r.json().get("token") or r.json().get("access_token")
    except:
        return None

def validate_coupon(base_url: str, token: str, coupon_code: str, timeout: float = 15) -> Optional[Dict[str, Any]]:
    headers = {"Authorization": f"Bearer {token}"}
    try:
        return requests.post(f"{base_url.rstrip('/')}/community/api/v2/coupon/validate-coupon",
                            json={"coupon_code": coupon_code}, headers=headers, timeout=timeout).json()
    except:
        return None

def apply_coupon(base_url: str, token: str, coupon_code: str, amount: int, timeout: float = 15) -> Optional[Dict[str, Any]]:
    headers = {"Authorization": f"Bearer {token}"}
    # ApplyCouponRequest requires: amount (int) + coupon_code (string).
    payload = {"coupon_code": coupon_code, "amount": amount}
    try:
        return requests.post(f"{base_url.rstrip('/')}/workshop/api/shop/apply_coupon",
                            json=payload, headers=headers, timeout=timeout).json()
    except:
        return None

def get_dashboard(base_url: str, token: str, timeout: float = 15) -> Optional[Dict[str, Any]]:
    headers = {"Authorization": f"Bearer {token}"}
    try:
        return requests.get(f"{base_url.rstrip('/')}/identity/api/v2/user/dashboard",
                           headers=headers, timeout=timeout).json()
    except:
        return None

def main():
    parser = argparse.ArgumentParser(description="Baseline 13: Normal Coupon Application")
    parser.add_argument("--config", default="../crapi_config.yaml")
    args = parser.parse_args()

    cfg = load_config(Path(args.config))
    base_url = cfg["target"]["base_url"]
    password = cfg["known_users"]["password"]
    num_users = cfg["known_users"].get("num_users", 50)

    user_email = f"mike{random.randint(1, num_users)}@my.lab"
    print(f"[*] Baseline 13: Normal Coupon Application\n[*] Target: {base_url}\n" + "-"*60)
    print(f"[+] User: {user_email}")

    token = login(base_url, user_email, password)
    if not token:
        print("[!] Login failed"); sys.exit(1)
    print("[+] Logged in")
    time.sleep(0.5)

    coupon_code = "TRAC075"
    print(f"[*] Validating coupon {coupon_code}...")
    vres = validate_coupon(base_url, token, coupon_code)
    amount = None
    if vres and vres.get("amount") is not None:
        amount = int(vres.get("amount"))
        print(f"[+] Coupon valid, amount={amount}")
    else:
        print(f"[!] Coupon validation failed: {vres}")
        sys.exit(1)

    dash_before = get_dashboard(base_url, token)
    credit_before = dash_before.get("available_credit") if dash_before else None
    print(f"[*] Credit before: {credit_before}")

    print(f"[*] Applying coupon {coupon_code} (amount={amount})...")
    result = apply_coupon(base_url, token, coupon_code, amount)
    if result and result.get("credit") is not None:
        print(f"[+] Coupon applied successfully, credit now={result.get('credit')}")
        print(f"[+] BASELINE: Legitimate coupon application")
    else:
        print(f"[*] Coupon application result: {result}")
        print(f"[+] BASELINE: Legitimate coupon application attempt")

if __name__ == "__main__":
    main()
