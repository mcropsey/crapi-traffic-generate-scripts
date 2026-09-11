#!/usr/bin/env python3
"""Baseline 2: User accessing their own mechanic reports"""
import argparse, sys, time, random
from pathlib import Path
from typing import Optional, List, Dict, Any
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

def get_vehicles(base_url: str, token: str, timeout: float = 15) -> List[Dict[str, Any]]:
    headers = {"Authorization": f"Bearer {token}"}
    try:
        r = requests.get(f"{base_url.rstrip('/')}/identity/api/v2/vehicle/vehicles",
                        headers=headers, timeout=timeout).json()
        return r if isinstance(r, list) else r.get("vehicles") or []
    except:
        return []

def contact_mechanic(base_url: str, token: str, vin: str, timeout: float = 15) -> Optional[Dict[str, Any]]:
    """Create a service request (report) for the user's own vehicle."""
    headers = {"Authorization": f"Bearer {token}"}
    payload = {
        "mechanic_api": f"{base_url.rstrip('/')}/workshop/api/mechanic/receive_report",
        "mechanic_code": "TRAC_JHN",
        "number_of_repeats": 1,
        "problem_details": "Baseline: normal service request",
        "repeat_request_if_failed": False,
        "vin": vin
    }
    try:
        return requests.post(f"{base_url.rstrip('/')}/workshop/api/merchant/contact_mechanic",
                            json=payload, headers=headers, timeout=timeout).json()
    except:
        return None

def extract_report_id(response: Dict[str, Any]) -> Optional[int]:
    if not response:
        return None
    rfm = response.get("response_from_mechanic_api") or {}
    return int(rfm.get("id")) if rfm.get("id") else None

def get_mechanic_report(base_url: str, token: str, report_id: int, timeout: float = 15) -> Optional[Dict[str, Any]]:
    headers = {"Authorization": f"Bearer {token}"}
    try:
        return requests.get(f"{base_url.rstrip('/')}/workshop/api/mechanic/mechanic_report",
                           headers=headers, params={"report_id": report_id}, timeout=timeout).json()
    except:
        return None

def main():
    parser = argparse.ArgumentParser(description="Baseline 2: Access Own Mechanic Reports")
    parser.add_argument("--config", default="../crapi_config.yaml")
    args = parser.parse_args()

    cfg = load_config(Path(args.config))
    base_url = cfg["target"]["base_url"]
    password = cfg["known_users"]["password"]
    num_users = cfg["known_users"].get("num_users", 50)

    user_email = f"mike{random.randint(1, num_users)}@my.lab"
    print(f"[*] Baseline 2: Access Own Mechanic Reports\n[*] Target: {base_url}\n" + "-"*60)
    print(f"[+] User: {user_email}")

    token = login(base_url, user_email, password)
    if not token:
        print("[!] Login failed"); sys.exit(1)
    print("[+] Logged in")
    time.sleep(0.5)

    vehicles = get_vehicles(base_url, token)
    if not vehicles:
        print("[!] No vehicles found"); sys.exit(1)
    vin = vehicles[0].get("vin")
    print(f"[+] Using vehicle VIN: {vin}")

    print(f"[*] Creating a service request (own vehicle)...")
    contact_resp = contact_mechanic(base_url, token, vin)
    report_id = extract_report_id(contact_resp)
    if not report_id:
        print(f"[!] Could not create a report: {contact_resp}")
        sys.exit(1)
    print(f"[+] Created own report: ID={report_id}")
    time.sleep(1)

    print(f"[*] Accessing own report (ID={report_id})...")
    report = get_mechanic_report(base_url, token, report_id)
    if report and "status" in report:
        owner = ((report.get("vehicle") or {}).get("owner") or {})
        owner_email = owner.get("email") or "unknown"
        print(f"[+] Report {report_id}: owner={owner_email}, status={report.get('status')}")
        if owner_email == user_email:
            print(f"[+] BASELINE: Legitimate access to own mechanic report")
        else:
            print(f"[!] Report owner ({owner_email}) != requesting user ({user_email})")
    else:
        print(f"[!] Could not access report: {report}")

if __name__ == "__main__":
    main()
