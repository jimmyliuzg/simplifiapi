# `simplifiapi` v2 Architecture & Authentication Design

## Overview

`simplifiapi` is an unofficial, strictly read-only Python client and CLI for Quicken Simplifi (`services.quicken.com`). Version 0.2.0 hardens authentication, transport resilience, pagination safety, and endpoint coverage while dropping heavy runtime dependencies (`pandas`, `configargparse`).

## Authentication & Session Lifecycle (`simplifiapi/auth.py`)

### Why Legacy Single-Token Clients Trigger Frequent MFA
1. `POST /oauth/token` returns both a short-lived JWT `accessToken` (~1 hour TTL) and a long-lived `refreshToken`. Discarding `refreshToken` forces a full password + MFA login every time the access token expires.
2. Generating a fresh random `threatMetrixSessionId` (`uuid.uuid4()`) on a cookie-less session on every login causes ThreatMetrix to treat every login as an unrecognized device.

### v2 Solution: `TokenVault` & `SessionManager`
- **Private JSON vault (`0700` dir / `0600` file):** Stores `access_token`, `refresh_token`, `expires_at`, `issued_at`, `refresh_count`, `device_id`, `user_id`, `default_dataset_id`, and `cookies` at `~/.config/simplifi/session.json` (overridable via `SIMPLIFI_SESSION_PATH`).
- **Concurrency safety:** Uses `fcntl.flock` advisory locking around token refreshes with double-checked locking so sibling processes reuse an already-rotated token instead of double-spending a single-use refresh token.
- **Proactive + reactive refresh:** Decodes JWT `exp` (falling back to `expiresIn`) and automatically runs `grantType="refresh_token"` 5 minutes before expiry—plus a single transparent `401` refresh-and-replay hook in `ResilientTransport`.
- **Legacy migration:** Automatically falls back to `~/.simplifi_token` (`SIMPLIFI_TOKEN_PATH`) when no JSON session vault exists yet.
- **Browser import escape hatch:** `Client.import_session()` / `simplifiapi import-session` allows bootstrapping tokens from an authenticated browser session if interactive login challenges change.

## Resilient Read-Only Transport (`simplifiapi/transport.py`)

- **Read-only guardrail:** Data requests strictly reject `POST`, `PUT`, `PATCH`, and `DELETE` (`SimplifiReadOnlyError`); `POST` is permitted solely inside `SessionManager` for `/oauth/authorize` and `/oauth/token`.
- **Retries & timeouts:** Configures `requests.Session` + `urllib3.Retry` (`HTTPAdapter`) for idempotent reads on `429`, `500`, `502`, `503`, and `504` with exponential backoff and `Retry-After` support.
- **Secret redaction:** `RedactingFilter` scrubs bearer tokens, JWTs, passwords, refresh tokens, and MFA codes from all `simplifiapi` logs and HTTP error details.
- **Typed exceptions:** Separates auth failures (`InvalidCredentialsError`, `MFARequiredError`, `TokenExpiredError`, `RefreshRejectedError`), rate limits (`SimplifiRateLimitError`), HTTP errors (`SimplifiHTTPError`), pagination cycles (`SimplifiPaginationError`), and schema mismatches (`SimplifiSchemaError`).

## Client & Tooling (`simplifiapi/client.py`, `simplifiapi/har_inspect.py`)

- **Hardened pagination:** Tracks visited `nextLink` cursors to break infinite loops, enforces `max_pages`, and avoids duplicating query parameters already present in `nextLink`.
- **Concurrent account hydration:** `Client.get_accounts_detailed()` uses a bounded `ThreadPoolExecutor` (default 6 workers) while preserving deterministic ordering.
- **Server-side transaction filters:** `Client.get_transactions()` supports optional `date_on_after`, `date_before`, `modified_after`, and `account_id` query parameters.
- **Expanded endpoints:** Adds `get_scheduled_transactions()` (`/scheduled-transactions`) and strict/lenient error semantics on best-effort `get_holdings()` (never swallowing auth errors).
- **Offline HAR inspector:** `simplifiapi inspect-har <file.har>` maps endpoints, query parameter names, notable headers, and top-level response keys from browser DevTools captures while stripping tokens, cookies, numeric IDs, UUIDs, and values.
