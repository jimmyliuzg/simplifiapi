#!/usr/bin/env python3
"""
Test /investments/holdings with the correct header.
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
print(f"Dataset ID: {ds_id}")

# Test with header
print("\n=== Testing /investments/holdings with header ===")
headers = {
    "Authorization": f"Bearer {token}",
    "Qcs-Dataset-Id": ds_id
}

resp = requests.get(
    "https://services.quicken.com/investments/holdings",
    headers=headers,
    params={"limit": 10}
)
print(f"Status: {resp.status_code}")
print(f"Response: {resp.text[:1000]}")

if resp.status_code == 200:
    data = resp.json()
    print(f"\n✅ SUCCESS!")
    print(f"Keys: {list(data.keys())}")
    if "resources" in data:
        print(f"Number of holdings: {len(data['resources'])}")
        if data["resources"]:
            print(f"First holding keys: {list(data['resources'][0].keys())}")
