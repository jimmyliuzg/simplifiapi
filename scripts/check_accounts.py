#!/usr/bin/env python3
"""
Check all accounts and their types to find investment accounts.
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

# Get all accounts
print("=== All Accounts ===")
resp = requests.get(
    "https://services.quicken.com/accounts",
    headers=headers,
    params={"limit": 100}
)

if resp.status_code == 200:
    data = resp.json()
    accounts = data.get("resources", [])
    print(f"Found {len(accounts)} accounts")
    
    for acc in accounts:
        print(f"\n  ID: {acc.get('id')}")
        print(f"  Name: {acc.get('name')}")
        print(f"  Type: {acc.get('type')}")
        print(f"  Subtype: {acc.get('subtype')}")
        print(f"  Balance: {acc.get('totalBalance', {}).get('amount')}")
        print(f"  Currency: {acc.get('totalBalance', {}).get('currencyCode')}")
        
        # Check if this is an investment account
        acc_type = acc.get('type', '').lower()
        if 'invest' in acc_type or 'brokerage' in acc_type or '401' in acc_type or 'ira' in acc_type:
            print(f"  *** INVESTMENT ACCOUNT ***")
            
            # Try to get holdings for this account
            print(f"\n  --- Trying holdings for this account ---")
            
            # Try with account ID in different ways
            acc_id = acc.get('id')
            
            # Method 1: Query param
            resp2 = requests.get(
                f"https://services.quicken.com/investments/holdings",
                headers=headers,
                params={"accountId": acc_id, "limit": 100}
            )
            print(f"  With accountId param: {resp2.status_code}")
            if resp2.status_code == 200:
                holdings = resp2.json().get("resources", [])
                print(f"    Holdings: {len(holdings)}")
            
            # Method 2: Path segment
            resp3 = requests.get(
                f"https://services.quicken.com/investments/holdings/{acc_id}",
                headers=headers,
                params={"limit": 100}
            )
            print(f"  With account ID in path: {resp3.status_code}")
            
            # Method 3: Different endpoint
            resp4 = requests.get(
                f"https://services.quicken.com/accounts/{acc_id}/holdings",
                headers=headers,
                params={"limit": 100}
            )
            print(f"  /accounts/{{id}}/holdings: {resp4.status_code}")
            if resp4.status_code == 200:
                holdings = resp4.json().get("resources", [])
                print(f"    Holdings: {len(holdings)}")
