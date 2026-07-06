#!/usr/bin/env python3
"""
Deep probe of the /investments/holdings endpoint.
"""
import json
import requests
from pathlib import Path

token_path = Path.home() / ".simplifi_token"
token = token_path.read_text().strip()
headers = {"Authorization": f"Bearer {token}"}
BASE = "https://services.quicken.com"

# Get dataset ID first
resp = requests.get(f"{BASE}/datasets", headers=headers, params={"limit": 10})
datasets = resp.json().get("resources", [])
ds_id = datasets[0]["id"] if datasets else None
print(f"Dataset ID: {ds_id}")

# Test /investments/holdings with various params
print("\n=== Testing /investments/holdings ===")

test_cases = [
    {},
    {"limit": 10},
    {"datasetId": ds_id},
    {"Qcs-Dataset-Id": ds_id},
    {"dataset_id": ds_id},
    {"accountId": ds_id},
]

for params in test_cases:
    resp = requests.get(f"{BASE}/investments/holdings", headers=headers, params=params)
    print(f"\nParams: {params}")
    print(f"Status: {resp.status_code}")
    print(f"Response: {resp.text[:500]}")

# Try POST with different bodies
print("\n=== Testing POST /investments/holdings ===")

post_bodies = [
    {},
    {"datasetId": ds_id},
    {"limit": 10},
    {"query": "holdings"},
]

for body in post_bodies:
    resp = requests.post(f"{BASE}/investments/holdings", headers=headers, json=body)
    print(f"\nBody: {body}")
    print(f"Status: {resp.status_code}")
    print(f"Response: {resp.text[:500]}")

# Try other variations
print("\n=== Testing other variations ===")

other_endpoints = [
    f"/investments/holdings?datasetId={ds_id}",
    f"/investments?datasetId={ds_id}",
    f"/accounts/{ds_id}/investments",
    f"/accounts/{ds_id}/holdings",
    f"/datasets/{ds_id}/investment-holdings",
    f"/datasets/{ds_id}/security-holdings",
]

for endpoint in other_endpoints:
    resp = requests.get(f"{BASE}{endpoint}", headers=headers)
    print(f"{endpoint} → {resp.status_code}")
    if resp.status_code == 200:
        print(f"  Response: {resp.text[:300]}")
