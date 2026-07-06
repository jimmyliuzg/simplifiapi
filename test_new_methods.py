#!/usr/bin/env python3
"""Test the new simplifiapi methods."""
import json
from simplifiapi.client import Client
from pathlib import Path

client = Client()
token = (Path.home() / ".simplifi_token").read_text().strip()

# Verify token
if not client.verify_token(token):
    print("Token verification failed!")
    exit(1)

# Get dataset
datasets = client.get_datasets()
ds_id = datasets[0]["id"]
print(f"Dataset: {datasets[0].get('name', 'unnamed')} ({ds_id})\n")

# Test get_investment_accounts
print("="*60)
print("INVESTMENT ACCOUNTS")
print("="*60)
investments = client.get_investment_accounts(ds_id)
for inv in investments:
    print(f"  {inv['name']}: ${inv['balance']:,.2f} ({inv['subtype']})")

total = sum(i['balance'] for i in investments)
print(f"\n  TOTAL: ${total:,.2f}")

# Test get_net_worth
print("\n" + "="*60)
print("NET WORTH SUMMARY")
print("="*60)
net_worth = client.get_net_worth(ds_id)
print(f"  Total Assets: ${net_worth['total_assets']:,.2f}")
print(f"  Total Liabilities: ${net_worth['total_liabilities']:,.2f}")
print(f"  Net Worth: ${net_worth['net_worth']:,.2f}")

# Test get_holdings (may be empty)
print("\n" + "="*60)
print("HOLDINGS (may be empty)")
print("="*60)
holdings = client.get_holdings(ds_id)
print(f"  Holdings found: {len(holdings)}")
if holdings:
    for h in holdings[:5]:
        print(f"    {h}")
