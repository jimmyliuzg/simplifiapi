# simplifiapi

Unofficial API for Quicken Simplifi — extended with investment accounts, holdings, and net worth.

Forked from [rijn/simplifiapi](https://github.com/rijn/simplifiapi) with additional endpoints for investment tracking.

## Install

```shell
pip3 install git+https://github.com/jimmyliuzg/simplifiapi
```

## Quick Start

```python
from simplifiapi.client import Client

client = Client()
token = client.get_token(email="you@example.com", password="...")
client.verify_token(token)

datasets = client.get_datasets()
ds_id = datasets[0]["id"]

# Accounts with balances
accounts = client.get_accounts(ds_id)

# Investment accounts
investments = client.get_investment_accounts(ds_id)
# [{"name": "Joint Brokerage", "balance": 673492.47, "subtype": "BROKERAGE"}, ...]

# Net worth
net_worth = client.get_net_worth(ds_id)
# {"total_assets": 1558468.20, "total_liabilities": 1176094.64, "net_worth": 382373.56}

# Transactions
transactions = client.get_transactions(ds_id)

# Holdings (endpoint exists but may return empty)
holdings = client.get_holdings(ds_id)
```

## Available Methods

| Method | Returns |
|--------|---------|
| `get_datasets()` | List of Simplifi datasets (accounts/portfolios) |
| `get_accounts(datasetId)` | All accounts |
| `get_account_details(accountId, datasetId)` | Single account with balance |
| `get_investment_accounts(datasetId)` | Investment accounts only, with balances |
| `get_holdings(datasetId, accountId)` | Investment holdings (may be empty) |
| `get_net_worth(datasetId)` | Assets, liabilities, net worth |
| `get_transactions(datasetId)` | Transaction history |
| `get_tags(datasetId)` | User-defined tags |
| `get_categories(datasetId)` | Spending categories |

## CLI

```shell
simplifiapi --token="..." --accounts
simplifiapi --token="..." --transactions --filename=20240101 --format=csv
```

## API Limitations

- **Individual holdings** (stocks/ETFs): Endpoint exists (`/investments/holdings`) but returns empty. This appears to be a Quicken API limitation.
- **Budgets, goals, bills**: Not available through the API.
- **Token expiry**: Tokens expire. Re-run `get_token()` when needed.
- **Unofficial**: Reverse-engineered from Quicken's internal API. May break without notice.

## Thanks

Originally by [rijn](https://github.com/rijn/simplifiapi). Inspired by [mintapi](https://github.com/mintapi/mintapi).
