#!/usr/bin/env python3
"""
Probe Quicken Simplifi API endpoints to discover investment-related endpoints.

Uses the OAuth token to test various endpoint patterns.
"""
import json
import requests
from pathlib import Path

# Load token
token_path = Path.home() / ".simplifi_token"
if not token_path.exists():
    print("No token found. Run test_simplifi.py first.")
    exit(1)

token = token_path.read_text().strip()
headers = {"Authorization": f"Bearer {token}"}

BASE = "https://services.quicken.com"

# Known endpoints from simplifiapi
known_endpoints = [
    "/datasets",
    "/accounts",
    "/transactions",
    "/tags",
    "/categories",
]

# Investment-related endpoints to test
investment_endpoints = [
    "/investments",
    "/investments/holdings",
    "/investments/transactions",
    "/investment-accounts",
    "/securities",
    "/portfolio",
    "/portfolio/holdings",
    "/positions",
    "/market-data",
    "/quotes",
    "/security-search",
    "/investment-summary",
    "/net-worth",
    "/balance-sheet",
    "/assets",
    "/liabilities",
]

# Also test with dataset ID prefix patterns
dataset_endpoints = [
    "/datasets/{id}/investments",
    "/datasets/{id}/holdings",
    "/datasets/{id}/securities",
    "/datasets/{id}/portfolio",
]

print("Probing Quicken Simplifi API endpoints...")
print(f"Base URL: {BASE}")
print("=" * 60)

# First, get the dataset ID
print("\n--- Getting datasets ---")
resp = requests.get(f"{BASE}/datasets", headers=headers, params={"limit": 10})
if resp.status_code == 200:
    data = resp.json()
    datasets = data.get("resources", [])
    print(f"Found {len(datasets)} dataset(s)")
    for ds in datasets:
        ds_id = ds.get("id")
        print(f"  Dataset ID: {ds_id}")
        print(f"  Name: {ds.get('name', 'unnamed')}")
        print(f"  Type: {ds.get('type', 'unknown')}")
        
        # Test investment endpoints with this dataset ID
        print(f"\n--- Testing endpoints with dataset {ds_id} ---")
        
        for endpoint_template in investment_endpoints:
            url = f"{BASE}{endpoint_template}"
            try:
                resp = requests.get(url, headers=headers, params={"limit": 10})
                status = resp.status_code
                size = len(resp.content)
                
                if status == 200:
                    print(f"  ✅ {endpoint_template} → {status} ({size} bytes)")
                    try:
                        data = resp.json()
                        if isinstance(data, dict):
                            print(f"     Keys: {list(data.keys())}")
                        elif isinstance(data, list):
                            print(f"     Array with {len(data)} items")
                    except:
                        pass
                elif status == 404:
                    print(f"  ❌ {endpoint_template} → 404 Not Found")
                elif status == 403:
                    print(f"  🔒 {endpoint_template} → 403 Forbidden")
                else:
                    print(f"  ⚠️  {endpoint_template} → {status}")
            except Exception as e:
                print(f"  ❌ {endpoint_template} → Error: {e}")
        
        # Test dataset-specific endpoints
        print(f"\n--- Testing dataset-specific endpoints ---")
        for endpoint_template in dataset_endpoints:
            endpoint = endpoint_template.replace("{id}", ds_id)
            url = f"{BASE}{endpoint}"
            try:
                resp = requests.get(url, headers=headers, params={"limit": 10})
                status = resp.status_code
                size = len(resp.content)
                
                if status == 200:
                    print(f"  ✅ {endpoint} → {status} ({size} bytes)")
                    try:
                        data = resp.json()
                        if isinstance(data, dict):
                            print(f"     Keys: {list(data.keys())}")
                        elif isinstance(data, list):
                            print(f"     Array with {len(data)} items")
                    except:
                        pass
                elif status == 404:
                    print(f"  ❌ {endpoint} → 404 Not Found")
                elif status == 403:
                    print(f"  🔒 {endpoint} → 403 Forbidden")
                else:
                    print(f"  ⚠️  {endpoint} → {status}")
            except Exception as e:
                print(f"  ❌ {endpoint} → Error: {e}")

# Also try POST endpoints
print("\n--- Testing POST endpoints ---")
post_endpoints = [
    "/graphql",
    "/api/graphql",
    "/query",
]

for endpoint in post_endpoints:
    url = f"{BASE}{endpoint}"
    try:
        resp = requests.post(url, headers=headers, json={"query": "{ __schema { queryType { name } } }"})
        status = resp.status_code
        print(f"  {'✅' if status == 200 else '❌'} POST {endpoint} → {status}")
    except Exception as e:
        print(f"  ❌ POST {endpoint} → Error: {e}")

# Test the OAuth token info endpoint
print("\n--- Token info ---")
resp = requests.get(f"{BASE}/userprofiles/me", headers=headers)
if resp.status_code == 200:
    data = resp.json()
    print(f"User ID: {data.get('id')}")
    print(f"Email: {data.get('email')}")
    print(f"Profile keys: {list(data.keys())}")
else:
    print(f"Profile endpoint: {resp.status_code}")

print("\n" + "=" * 60)
print("Probe complete!")
