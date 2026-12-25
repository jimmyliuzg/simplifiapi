"""Command-line interface for simplifiapi (stdlib only — no pandas/configargparse)."""
from __future__ import annotations

import argparse
import csv
import getpass
import json
import logging
import os
from pathlib import Path
import sys
from typing import Any

from simplifiapi.auth import TokenVault
from simplifiapi.client import Client
from simplifiapi.exceptions import SimplifiError
from simplifiapi.har_inspect import inspect_har

logger = logging.getLogger("simplifiapi")

JSON_FORMAT = "json"
CSV_FORMAT = "csv"


def _flatten_row(obj: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """Flatten nested dicts for CSV export without requiring pandas."""
    flat: dict[str, Any] = {}
    for key, value in obj.items():
        col = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            flat.update(_flatten_row(value, col))
        elif isinstance(value, list):
            flat[col] = json.dumps(value, ensure_ascii=False)
        else:
            flat[col] = value
    return flat


def write_data(
    data: list[dict[str, Any]],
    name: str,
    *,
    filename_prefix: str = "output",
    fmt: str = JSON_FORMAT,
) -> Path:
    """Write resource rows to JSON or CSV with private 0600 permissions."""
    out_path = Path(f"{filename_prefix}_{name}.{fmt}")
    logger.info("Saving %s (%d rows) to %s", name, len(data), out_path)
    if fmt == CSV_FORMAT:
        flat_rows = [_flatten_row(row) if isinstance(row, dict) else {"value": row} for row in data]
        fieldnames: list[str] = []
        seen: set[str] = set()
        for row in flat_rows:
            for col in row:
                if col not in seen:
                    seen.add(col)
                    fieldnames.append(col)
        with out_path.open("w", encoding="utf-8", newline="") as handle:
            if fieldnames:
                writer = csv.DictWriter(handle, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(flat_rows)
    else:
        with out_path.open("w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
    try:
        os.chmod(out_path, 0o600)
    except OSError:
        pass
    return out_path


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="simplifiapi",
        description="Read-only Quicken Simplifi CLI with automatic OAuth refresh.",
    )
    parser.add_argument(
        "--session-path",
        default=None,
        help="Path to private session JSON vault (default: ~/.config/simplifi/session.json)",
    )
    parser.add_argument("--email", default=None, help="Quicken Simplifi email (or SIMPLIFI_EMAIL)")
    parser.add_argument("--password", default=None, help="Quicken Simplifi password (prompts if omitted)")
    parser.add_argument("--token", default=None, help="Explicit bearer token to use for this run")
    parser.add_argument("--dataset-id", default=None, help="Explicit dataset ID (default: first dataset)")

    # Legacy & direct export flags
    parser.add_argument("--accounts", action="store_true", help="Export accounts")
    parser.add_argument("--transactions", action="store_true", help="Export transactions")
    parser.add_argument("--scheduled", action="store_true", help="Export scheduled transactions")
    parser.add_argument("--tags", action="store_true", help="Export tags")
    parser.add_argument("--categories", action="store_true", help="Export categories")
    parser.add_argument("--date-on-after", default=None, help="Filter transactions on/after YYYY-MM-DD")
    parser.add_argument("--filename", default="output", help="Output filename prefix")
    parser.add_argument("--format", choices=[JSON_FORMAT, CSV_FORMAT], default=JSON_FORMAT)

    subparsers = parser.add_subparsers(dest="command")

    login_cmd = subparsers.add_parser("login", help="Log in (with MFA if prompted) and save session vault")
    login_cmd.add_argument("--email", dest="login_email", default=None)

    status_cmd = subparsers.add_parser("status", help="Inspect saved session vault and token expiry")
    status_cmd.add_argument("--check-auth", action="store_true", help="Verify token live (auto-refreshing if needed)")

    imp_cmd = subparsers.add_parser("import-session", help="Import tokens from a browser session into vault")
    imp_cmd.add_argument("--access-token", required=True)
    imp_cmd.add_argument("--refresh-token", default=None)
    imp_cmd.add_argument("--device-id", default=None)
    imp_cmd.add_argument("--dataset-id", dest="import_dataset_id", default=None)

    har_cmd = subparsers.add_parser("inspect-har", help="Sanitize and summarize endpoints from a browser .har file")
    har_cmd.add_argument("har_path", help="Path to exported .har file")
    har_cmd.add_argument("--host", default="services.quicken.com", help="Host filter")

    return parser


def parse_arguments(args: list[str]) -> argparse.Namespace:
    return _build_parser().parse_args(args)


def main(argv: list[str] | None = None) -> int:
    options = parse_arguments(sys.argv[1:] if argv is None else argv)

    try:
        if options.command == "inspect-har":
            summary = inspect_har(options.har_path, host_filter=options.host)
            print(json.dumps(summary, indent=2))
            return 0

        client = Client(session_path=options.session_path)

        if options.command == "import-session":
            session = client.import_session(
                options.access_token,
                refresh_token=options.refresh_token,
                device_id=options.device_id,
                dataset_id=options.import_dataset_id,
            )
            print(
                f"Session imported to {client.vault.path} "
                f"(refresh_token={'present' if session.has_refresh_token else 'absent'})."
            )
            return 0

        if options.command == "status":
            vault = TokenVault(options.session_path)
            session = vault.load()
            if session is None:
                print(f"Session vault ({vault.path}): missing")
                return 1
            remaining = session.seconds_until_expiry()
            exp_note = f"{int(remaining)}s remaining" if remaining is not None else "unknown"
            print(f"Session vault: {vault.path}")
            print(f"Refresh token: {'present' if session.has_refresh_token else 'absent'}")
            print(f"Access token expiry: {session.expires_at or 'unknown'} ({exp_note})")
            print(f"Refresh count: {session.refresh_count}")
            if options.check_auth:
                ok = client.verify_token()
                print(f"Live auth check: {'OK' if ok else 'FAILED'}")
                return 0 if ok else 1
            return 0

        if options.command == "login":
            email = (options.login_email or options.email or os.environ.get("SIMPLIFI_EMAIL") or "").strip()
            if not email:
                email = input("Simplifi email: ").strip()
            password = options.password or getpass.getpass("Simplifi password: ")
            session = client.login(email=email, password=password)
            if not client.verify_token(session.access_token):
                print("Login succeeded, but token verification failed.", file=sys.stderr)
                return 1
            print(
                f"Logged in and saved session to {client.vault.path} "
                f"(refresh_token={'present' if session.has_refresh_token else 'absent'})."
            )
            return 0

        # Default export mode (backward-compatible with original CLI flags)
        if options.token:
            if not client.verify_token(options.token):
                logger.error("Unable to log in to Simplifi with provided token.")
                return 1
        elif options.email:
            password = options.password or getpass.getpass("Simplifi password: ")
            session = client.login(email=options.email, password=password)
            if not client.verify_token(session.access_token):
                logger.error("Unable to verify token after login.")
                return 1
        else:
            client.ensure_valid_token()

        datasets = client.get_datasets()
        if not datasets:
            logger.error("No Simplifi datasets found.")
            return 1
        dataset_id = str(options.dataset_id or datasets[0]["id"])

        if options.accounts:
            write_data(
                client.get_accounts(dataset_id),
                "accounts",
                filename_prefix=options.filename,
                fmt=options.format,
            )
        if options.transactions:
            write_data(
                client.get_transactions(dataset_id, date_on_after=options.date_on_after),
                "transactions",
                filename_prefix=options.filename,
                fmt=options.format,
            )
        if options.scheduled:
            write_data(
                client.get_scheduled_transactions(dataset_id),
                "scheduled",
                filename_prefix=options.filename,
                fmt=options.format,
            )
        if options.tags:
            write_data(
                client.get_tags(dataset_id),
                "tags",
                filename_prefix=options.filename,
                fmt=options.format,
            )
        if options.categories:
            write_data(
                client.get_categories(dataset_id),
                "categories",
                filename_prefix=options.filename,
                fmt=options.format,
            )
        return 0
    except SimplifiError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
