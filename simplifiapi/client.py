"""Quicken Simplifi read-only Python API client."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import logging
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, urlparse

from simplifiapi.auth import (
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_READ_TIMEOUT,
    SIMPLIFI_ENDPOINT,
    SessionData,
    SessionManager,
    TokenVault,
)
from simplifiapi.exceptions import (
    SimplifiAuthError,
    SimplifiHTTPError,
    SimplifiPaginationError,
    SimplifiSchemaError,
    TokenExpiredError,
)
from simplifiapi.transport import ResilientTransport, build_retry_session, install_redacting_filter

logger = logging.getLogger("simplifiapi")

DEFAULT_TIMEOUT: tuple[float, float] = (DEFAULT_CONNECT_TIMEOUT, DEFAULT_READ_TIMEOUT)
DEFAULT_MAX_PAGES = 500
DEFAULT_MAX_WORKERS = 6


class Client:
    """Read-only client for Quicken Simplifi (services.quicken.com)."""

    def __init__(
        self,
        timeout: float | tuple[float, float] = DEFAULT_TIMEOUT,
        *,
        endpoint: str = SIMPLIFI_ENDPOINT,
        session_path: Path | str | None = None,
        legacy_token_path: Path | str | None = None,
        auto_refresh: bool = True,
        max_retries: int = 3,
        backoff_factor: float = 0.5,
        max_workers: int = DEFAULT_MAX_WORKERS,
        vault: TokenVault | None = None,
        session_manager: SessionManager | None = None,
        transport: ResilientTransport | None = None,
    ) -> None:
        install_redacting_filter()
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout
        self.max_workers = max(1, int(max_workers))

        if transport is not None:
            self.transport = transport
            self.session = transport.session
            self.session_manager = session_manager or transport.session_manager
            self.vault = vault or (
                self.session_manager.vault if self.session_manager is not None else TokenVault(
                    session_path, legacy_token_path=legacy_token_path
                )
            )
        else:
            http_session = build_retry_session(
                max_retries=max_retries,
                backoff_factor=backoff_factor,
                pool_maxsize=max(10, self.max_workers + 4),
            )
            self.vault = vault or TokenVault(
                session_path,
                legacy_token_path=legacy_token_path,
            )
            self.session_manager = session_manager or SessionManager(
                vault=self.vault,
                http_session=http_session,
                endpoint=self.endpoint,
                timeout=timeout if isinstance(timeout, tuple) else (DEFAULT_CONNECT_TIMEOUT, float(timeout)),
            )
            self.transport = ResilientTransport(
                session=http_session,
                session_manager=self.session_manager,
                endpoint=self.endpoint,
                timeout=timeout,
                auto_refresh=auto_refresh,
            )
            self.session = http_session

    @classmethod
    def from_saved_session(
        cls,
        *,
        session_path: Path | str | None = None,
        legacy_token_path: Path | str | None = None,
        verify: bool = False,
        **kwargs: Any,
    ) -> Client:
        """Instantiate a Client hydrated from the saved session vault (auto-refreshing if needed)."""
        client = cls(
            session_path=session_path,
            legacy_token_path=legacy_token_path,
            **kwargs,
        )
        client.ensure_valid_token()
        if verify and not client.verify_token():
            raise TokenExpiredError("Saved session could not be verified with Simplifi.")
        return client

    # ------------------------------------------------------------------
    # Authentication & Session Lifecycle
    # ------------------------------------------------------------------

    def login(
        self,
        email: str,
        password: str,
        *,
        mfa_code_provider: Callable[[str | None], str] | None | bool = None,
        persist: bool = True,
    ) -> SessionData:
        """Log in with email/password (+ optional MFA), capturing both access & refresh tokens."""
        assert self.session_manager is not None
        session_data = self.session_manager.login(
            email=email,
            password=password,
            mfa_code_provider=mfa_code_provider,
            persist=persist,
        )
        self.transport.set_bearer_token(session_data.access_token)
        return session_data

    def get_token(
        self,
        email: str,
        password: str,
        mfa_code_provider: Callable[[str | None], str] | None | bool = None,
        *,
        persist: bool = True,
    ) -> str | None:
        """Backward-compatible login helper returning the access token string.

        Also persists the full OAuth session bundle (including refresh token and
        device_id) when ``persist=True`` so subsequent runs avoid MFA.
        """
        try:
            session_data = self.login(
                email=email,
                password=password,
                mfa_code_provider=mfa_code_provider,
                persist=persist,
            )
            return session_data.access_token
        except SimplifiAuthError as exc:
            logger.error("Login failed: %s", exc)
            return None

    def ensure_valid_token(self, *, force_refresh: bool = False) -> str:
        """Ensure a valid access token is active, proactively refreshing via refresh_token."""
        assert self.session_manager is not None
        session_data = self.session_manager.ensure_valid_session(force_refresh=force_refresh)
        self.transport.set_bearer_token(session_data.access_token)
        return session_data.access_token

    def refresh_token(self, *, force: bool = True) -> SessionData:
        """Explicitly exchange the stored refresh token for a new access token."""
        assert self.session_manager is not None
        session_data = self.session_manager.refresh(force=force)
        self.transport.set_bearer_token(session_data.access_token)
        return session_data

    def import_session(
        self,
        access_token: str,
        *,
        refresh_token: str | None = None,
        device_id: str | None = None,
        dataset_id: str | None = None,
        expires_in: int | None = None,
        persist: bool = True,
    ) -> SessionData:
        """Import tokens from an authenticated browser session into the vault."""
        assert self.session_manager is not None
        session_data = self.session_manager.import_session(
            access_token,
            refresh_token=refresh_token,
            device_id=device_id,
            dataset_id=dataset_id,
            expires_in=expires_in,
            persist=persist,
        )
        self.transport.set_bearer_token(session_data.access_token)
        return session_data

    def verify_token(self, token: str | None = None) -> bool:
        """Verify an access token (or the active saved session) against /userprofiles/me."""
        headers: dict[str, str] = {}
        allow_refresh = token is None
        if token is not None:
            cleaned = token.strip()
            if not cleaned:
                return False
            headers["Authorization"] = f"Bearer {cleaned}"
        else:
            try:
                self.ensure_valid_token()
            except SimplifiAuthError as exc:
                logger.error("Unable to prepare valid token for verification: %s", exc)
                return False

        try:
            payload = self.transport.get_json(
                "/userprofiles/me",
                headers=headers,
                allow_refresh_retry=allow_refresh,
            )
        except (SimplifiAuthError, SimplifiHTTPError) as exc:
            logger.error("Token verification failed: %s", exc)
            return False

        if not isinstance(payload, dict):
            return False

        user_id = payload.get("id")
        logger.info("User %s logged in.", user_id)

        if token is not None:
            self.transport.set_bearer_token(token)
        if self.session_manager is not None and user_id is not None:
            self.session_manager.update_metadata(user_id=str(user_id))
        return True

    # ------------------------------------------------------------------
    # Pagination
    # ------------------------------------------------------------------

    def iter_pages(
        self,
        path: str,
        *,
        max_pages: int = DEFAULT_MAX_PAGES,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float | tuple[float, float] | None = None,
    ) -> Iterator[list[dict[str, Any]]]:
        """Yield resource pages while guarding against pagination cycles and param duplication."""
        next_link: str | None = path
        seen_links: set[str] = set()
        page_count = 0

        while next_link:
            if next_link in seen_links:
                raise SimplifiPaginationError(
                    f"Pagination cycle detected on endpoint '{path}' at link '{next_link}'."
                )
            if page_count >= max_pages:
                raise SimplifiPaginationError(
                    f"Pagination exceeded max_pages={max_pages} on endpoint '{path}'."
                )
            seen_links.add(next_link)
            page_count += 1

            req_params: dict[str, Any] | None = None
            if params:
                existing_qs = parse_qs(urlparse(next_link).query)
                remaining = {
                    k: v
                    for k, v in params.items()
                    if v is not None and str(k) not in existing_qs
                }
                if remaining:
                    req_params = remaining

            payload = self.transport.get_json(
                next_link,
                headers=headers,
                params=req_params,
                timeout=timeout,
            )
            if not isinstance(payload, dict):
                raise SimplifiSchemaError(
                    f"Expected JSON object from '{next_link}', got {type(payload).__name__}."
                )
            resources = payload.get("resources", [])
            if not isinstance(resources, list):
                raise SimplifiSchemaError(
                    f"Expected list for 'resources' from '{next_link}', got {type(resources).__name__}."
                )
            yield resources
            meta = payload.get("metaData")
            next_link = meta.get("nextLink") if isinstance(meta, dict) else None

    def _unpaginate(
        self,
        path: str,
        *,
        max_pages: int = DEFAULT_MAX_PAGES,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        data: list[dict[str, Any]] = []
        for page in self.iter_pages(
            path,
            max_pages=max_pages,
            headers=kwargs.get("headers"),
            params=kwargs.get("params"),
            timeout=kwargs.get("timeout"),
        ):
            data.extend(page)
        return data

    # ------------------------------------------------------------------
    # Resource Endpoints (Read-Only)
    # ------------------------------------------------------------------

    def get_datasets(self, limit: int = 1000) -> list[dict[str, Any]]:
        datasets = self._unpaginate(
            path="/datasets",
            params={"limit": limit},
        )
        if datasets and self.session_manager is not None and datasets[0].get("id"):
            self.session_manager.update_metadata(default_dataset_id=str(datasets[0]["id"]))
        return datasets

    def get_accounts(self, datasetId: str, *, limit: int = 1000) -> list[dict[str, Any]]:
        return self._unpaginate(
            path="/accounts",
            headers={"Qcs-Dataset-Id": str(datasetId)},
            params={"limit": limit},
        )

    def get_account_details(self, accountId: str, datasetId: str = "") -> dict[str, Any]:
        """Get detailed account information including balance and refresh metadata."""
        headers: dict[str, str] = {}
        if datasetId:
            headers["Qcs-Dataset-Id"] = str(datasetId)
        payload = self.transport.get_json(f"/accounts/{accountId}", headers=headers)
        if not isinstance(payload, dict):
            raise SimplifiSchemaError(
                f"Expected JSON object for /accounts/{accountId}, got {type(payload).__name__}."
            )
        return payload

    def get_accounts_detailed(
        self,
        datasetId: str,
        *,
        max_workers: int | None = None,
        exclude_closed: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch all accounts and concurrently hydrate /accounts/{id} details."""
        accounts = self.get_accounts(datasetId)
        if not accounts:
            return []

        workers = max(1, int(max_workers or self.max_workers))
        results: list[dict[str, Any] | None] = [None] * len(accounts)

        if workers == 1 or len(accounts) == 1:
            detailed = [
                self.get_account_details(str(acc["id"]), datasetId)
                for acc in accounts
            ]
        else:
            with ThreadPoolExecutor(max_workers=min(workers, len(accounts))) as pool:
                future_to_idx = {
                    pool.submit(self.get_account_details, str(acc["id"]), datasetId): idx
                    for idx, acc in enumerate(accounts)
                }
                for future in as_completed(future_to_idx):
                    idx = future_to_idx[future]
                    results[idx] = future.result()
            detailed = [item for item in results if item is not None]

        if exclude_closed:
            detailed = [acc for acc in detailed if not acc.get("isClosed")]
        return detailed

    def get_transactions(
        self,
        datasetId: str,
        *,
        limit: int = 1000,
        date_on_after: str | None = None,
        date_before: str | None = None,
        modified_after: str | None = None,
        account_id: str | None = None,
        extra_params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch transactions with optional server-side date/modification filters."""
        params: dict[str, Any] = {"limit": limit}
        if date_on_after:
            params["dateOnAfter"] = date_on_after
        if date_before:
            params["dateBefore"] = date_before
        if modified_after:
            params["modifiedAfter"] = modified_after
        if account_id:
            params["accountId"] = str(account_id)
        if extra_params:
            params.update(extra_params)

        return self._unpaginate(
            path="/transactions",
            headers={"Qcs-Dataset-Id": str(datasetId)},
            params=params,
        )

    def get_scheduled_transactions(
        self,
        datasetId: str,
        *,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        """Fetch recurring/scheduled transaction series (Bills & Income)."""
        return self._unpaginate(
            path="/scheduled-transactions",
            headers={"Qcs-Dataset-Id": str(datasetId)},
            params={"limit": limit},
        )

    def get_tags(self, datasetId: str, *, limit: int = 1000) -> list[dict[str, Any]]:
        return self._unpaginate(
            path="/tags",
            headers={"Qcs-Dataset-Id": str(datasetId)},
            params={"limit": limit},
        )

    def get_categories(self, datasetId: str, *, limit: int = 1000) -> list[dict[str, Any]]:
        return self._unpaginate(
            path="/categories",
            headers={"Qcs-Dataset-Id": str(datasetId)},
            params={"limit": limit},
        )

    def get_investment_accounts(
        self,
        datasetId: str,
        *,
        detailed_accounts: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Get all investment accounts with normalized balance and sync metadata."""
        if detailed_accounts is None:
            accounts = self.get_accounts(datasetId)
            inv_ids = [str(acc["id"]) for acc in accounts if acc.get("type") == "INVESTMENT"]
            if not inv_ids:
                return []
            if self.max_workers == 1 or len(inv_ids) == 1:
                inv_details = [self.get_account_details(acc_id, datasetId) for acc_id in inv_ids]
            else:
                ordered: list[dict[str, Any] | None] = [None] * len(inv_ids)
                with ThreadPoolExecutor(max_workers=min(self.max_workers, len(inv_ids))) as pool:
                    future_to_idx = {
                        pool.submit(self.get_account_details, acc_id, datasetId): idx
                        for idx, acc_id in enumerate(inv_ids)
                    }
                    for future in as_completed(future_to_idx):
                        ordered[future_to_idx[future]] = future.result()
                inv_details = [item for item in ordered if item is not None]
        else:
            inv_details = [acc for acc in detailed_accounts if acc.get("type") == "INVESTMENT"]

        return [
            {
                "id": details.get("id"),
                "name": details.get("name"),
                "type": details.get("type"),
                "subtype": details.get("subType"),
                "balance": details.get("onlineBalance", 0) or 0,
                "currency": details.get("currency", "USD"),
                "last_synced": details.get("lastSuccessfulRefreshAt"),
                "is_closed": bool(details.get("isClosed", False)),
            }
            for details in inv_details
        ]

    def get_holdings(
        self,
        datasetId: str,
        accountId: str = "",
        *,
        limit: int = 1000,
        strict: bool = False,
    ) -> list[dict[str, Any]]:
        """Get investment holdings (best-effort endpoint).

        Authentication errors are always re-raised. Other HTTP errors raise when
        ``strict=True`` and log a warning returning ``[]`` when ``strict=False``.
        """
        params: dict[str, Any] = {"limit": limit}
        if accountId:
            params["accountId"] = str(accountId)
        try:
            return self._unpaginate(
                path="/investments/holdings",
                headers={"Qcs-Dataset-Id": str(datasetId)},
                params=params,
            )
        except SimplifiAuthError:
            raise
        except SimplifiHTTPError as exc:
            if strict:
                raise
            logger.warning("Holdings endpoint returned HTTP %s: %s", exc.status_code, exc)
            return []

    def get_net_worth(
        self,
        datasetId: str,
        *,
        detailed_accounts: list[dict[str, Any]] | None = None,
        exclude_closed: bool = False,
    ) -> dict[str, Any]:
        """Calculate net worth from all accounts (using concurrent detail hydration)."""
        details_list = (
            detailed_accounts
            if detailed_accounts is not None
            else self.get_accounts_detailed(datasetId, exclude_closed=exclude_closed)
        )
        if exclude_closed and detailed_accounts is not None:
            details_list = [acc for acc in details_list if not acc.get("isClosed")]

        total_assets = 0.0
        total_liabilities = 0.0
        account_summary = []

        asset_types = {"INVESTMENT", "BANK", "REAL_ESTATE", "VEHICLE"}
        liability_types = {"LOAN", "CREDIT"}

        for details in details_list:
            balance = float(details.get("onlineBalance", 0) or 0)
            acc_type = details.get("type", "")
            name = details.get("name", "")

            account_summary.append(
                {
                    "name": name,
                    "type": acc_type,
                    "balance": balance,
                }
            )

            if acc_type in asset_types:
                total_assets += balance
            elif acc_type in liability_types:
                total_liabilities += abs(balance)

        return {
            "total_assets": total_assets,
            "total_liabilities": total_liabilities,
            "net_worth": total_assets - total_liabilities,
            "accounts": account_summary,
        }
