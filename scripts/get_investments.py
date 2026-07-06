#!/usr/bin/env python3
"""
Get all investment accounts with balances.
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
resp = requests.get(
    "https://services.quicken.com/accounts",
    headers=headers,
    params={"limit": 100}
)

accounts = resp.json().get("resources", [])

# Filter investment accounts
investment_accounts = [a for a in accounts if a.get("type") == "INVESTMENT"]

print(f"Found {len(investment_accounts)} investment accounts:\n")

total_investments = 0
for acc in investment_accounts:
    acc_id = acc.get("id")
    
    # Get full account details
    detail_resp = requests.get(
        f"https://services.quicken.com/accounts/{acc_id}",
        headers=headers
    )
    
    if detail_resp.status_code == 200:
        detail = detail_resp.json()
        balance = detail.get("onlineBalance", 0) or 0
        name = detail.get("name", "Unknown")
        subtype = detail.get("subType", "Unknown")
        
        print(f"  {name}")
        print(f"    Type: {subtype}")
        print(f"    Balance: ${balance:,.2f}")
        print(f"    ID: {acc_id}")
        print()
        
        total_investments += balance

print(f"{'='*50}")
print(f"Total Investment Balance: ${total_investments:,.2f}")

# Also get net worth summary
print(f"\n{'='*50}")
print("Net Worth Summary:")

all_accounts = accounts
total_assets = 0
total_liabilities = 0

for acc in all_accounts:
    acc_id = acc.get("id")
    detail_resp = requests.get(
        f"https://services.quicken.com/accounts/{acc_id}",
        headers=headers
    )
    
    if detail_resp.status_code == 200:
        detail = detail_resp.json()
        balance = detail.get("onlineBalance", 0) or 0
        acc_type = detail.get("type", "")
        name = detail.get("name", "")
        
        if acc_type in ["INVESTMENT", "BANK", "REAL_ESTATE", "VEHICLE"]:
            total_assets += balance
        elif acc_type in ["LOAN", "CREDIT"]:
            total_liabilities += abs(balance)

print(f"  Total Assets: ${total_assets:,.2f}")
print(f"  Total Liabilities: ${total_liabilities:,.2f}")
print(f"  Net Worth: ${total_assets - total_liabilities:,.2f}")
