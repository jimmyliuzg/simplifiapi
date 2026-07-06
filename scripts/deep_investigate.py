#!/usr/bin/env python3
"""
Deep investigation of investment accounts to find holdings data.
"""
import json
import requests
from pathlib import Path

token_path = Path.home() / ".simplifi_token"
token = token_path.read_text().strip()

# Get dataset ID
resp = requests.get(
    "https://services.quicken.com/datasets",
    headers={"Authorization": f"Bearer {token}"},
    params={"limit": 10}
)
datasets = resp.json().get("resources", [])
ds_id = datasets[0]["id"]

headers = {
    "Authorization": f"Bearer {token}",
    "Qcs-Dataset-Id": ds_id
}

# Get a specific investment account with full details
print("=== Detailed Investment Account Info ===")
acc_id = "409764923753195779"  # Jimmy's Personal Brokerage

# Try different account endpoints
endpoints = [
    f"/accounts/{acc_id}",
    f"/accounts/{acc_id}/details",
    f"/accounts/{acc_id}/summary",
    f"/accounts/{acc_id}/positions",
    f"/accounts/{acc_id}/securities",
]

for endpoint in endpoints:
    resp = requests.get(f"https://services.quicken.com{endpoint}", headers=headers)
    print(f"\n{endpoint} → {resp.status_code}")
    if resp.status_code == 200:
        data = resp.json()
        print(f"  Keys: {list(data.keys()) if isinstance(data, dict) else 'array'}")
        print(f"  Response: {json.dumps(data, indent=2)[:500]}")

# Try securities endpoints
print("\n=== Securities Endpoints ===")
security_endpoints = [
    "/securities",
    "/securities/search",
    f"/datasets/{ds_id}/securities",
]

for endpoint in security_endpoints:
    resp = requests.get(f"https://services.quicken.com{endpoint}", headers=headers)
    print(f"\n{endpoint} → {resp.status_code}")
    if resp.status_code == 200:
        data = resp.json()
        print(f"  Keys: {list(data.keys()) if isinstance(data, dict) else 'array'}")

# Try investments summary
print("\n=== Investment Summary ===")
summary_endpoints = [
    "/investments/summary",
    "/investments/performance",
    f"/datasets/{ds_id}/investments",
    "/investment-performance",
]

for endpoint in summary_endpoints:
    resp = requests.get(f"https://services.quicken.com{endpoint}", headers=headers)
    print(f"\n{endpoint} → {resp.status_code}")
    if resp.status_code == 200:
        data = resp.json()
        print(f"  Keys: {list(data.keys()) if isinstance(data, dict) else 'array'}")
