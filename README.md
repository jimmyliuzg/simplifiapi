# simplifiapi

An unofficial, read-only Python API and CLI for Quicken Simplifi (`services.quicken.com`), featuring persistent OAuth refresh-token management, resilient HTTP retries, and concurrent account hydration.

Forked from [rijn/simplifiapi](https://github.com/rijn/simplifiapi).

## Install

```shell
pip install -e .
```

Or directly from GitHub:

```shell
pip install git+https://github.com/jimmyliuzg/simplifiapi
```

Requires Python 3.10+ and `requests` (no heavy `pandas` dependency).

## Authentication & Session Persistence

Unlike single-token scripts that force password + MFA login every hour when the short-lived access JWT expires, `simplifiapi` persists the full OAuth bundle (`access_token`, `refresh_token`, expiry, cookies, and a stable `device_id`) in a private (`0600`) locked JSON vault at `~/.config/simplifi/session.json` (override with `SIMPLIFI_SESSION_PATH`).

- **Proactive refresh:** Automatically exchanges `refresh_token` 5 minutes before access-token expiry.
- **Reactive `401` replay:** If an access token is invalidated early, refreshes once under an advisory file lock (`fcntl.flock`) and replays the request transparently.
- **Stable device identity:** Reuses the persisted `device_id` (`threatMetrixSessionId`) and session cookies across logins to reduce unnecessary MFA prompts.
- **Legacy compatibility:** Automatically reads `~/.simplifi_token` (`SIMPLIFI_TOKEN_PATH`) if no JSON session vault exists yet.

## CLI

```shell
# Interactive login (password + MFA if required); saves private session vault
simplifiapi login --email you@example.com

# Inspect saved session expiry and refresh-token status (add --check-auth for live check)
simplifiapi status --check-auth

# Export data using the saved auto-refreshing session
simplifiapi --accounts --transactions --date-on-after 2026-01-01 --format csv --filename export

# Import tokens captured from an authenticated browser session
simplifiapi import-session --access-token "..." --refresh-token "..."

# Offline HAR sanitizer & endpoint mapper (strips tokens, cookies, IDs, and values)
simplifiapi inspect-har path/to/capture.har
```

## Python API

```python
from simplifiapi import Client

# Option 1: Reuse saved session (auto-refreshes expired access tokens)
client = Client.from_saved_session()

# Option 2: Interactive login (persists access + refresh token + device_id)
client = Client()
session = client.login(email="you@example.com", password="...")

datasets = client.get_datasets()
dataset_id = datasets[0]["id"]

# Concurrent account detail hydration
accounts = client.get_accounts_detailed(dataset_id)

# Transactions with optional server-side filters
recent_txns = client.get_transactions(dataset_id, date_on_after="2026-01-01")

# Recurring / scheduled series
scheduled = client.get_scheduled_transactions(dataset_id)

# Investments & net worth (reuses detailed_accounts to avoid extra calls)
investments = client.get_investment_accounts(dataset_id, detailed_accounts=accounts)
net_worth = client.get_net_worth(dataset_id, detailed_accounts=accounts)
```

### Available Methods

| Method | Returns |
|---|---|
| `login(email, password, mfa_code_provider=...)` | `SessionData` (persisted to `0600` vault) |
| `from_saved_session()` | `Client` hydrated from vault with auto-refresh |
| `ensure_valid_token()` | Fresh access token string (proactively refreshed) |
| `verify_token(token=None)` | `bool` verifying active or explicit token |
| `get_datasets()` | List of Simplifi datasets |
| `get_accounts(datasetId)` | Raw account list |
| `get_account_details(accountId, datasetId)` | Single account detail dict |
| `get_accounts_detailed(datasetId)` | Concurrently hydrated account detail dicts |
| `get_transactions(datasetId, ...)` | Transaction history (supports `date_on_after`, `date_before`, `modified_after`) |
| `get_scheduled_transactions(datasetId)` | Scheduled / recurring transaction series |
| `get_investment_accounts(datasetId)` | Normalized investment accounts with balances |
| `get_holdings(datasetId, accountId="", strict=False)` | Investment holdings (best-effort endpoint) |
| `get_net_worth(datasetId)` | Assets, liabilities, and net worth summary |
| `get_tags(datasetId)` | User-defined tags |
| `get_categories(datasetId)` | Spending categories |

## Testing

```shell
python3 -m unittest discover -s tests -v
```

## Thanks

Originally inspired by [mintapi](https://github.com/mintapi/mintapi) and community Simplifi reverse-engineering efforts.
