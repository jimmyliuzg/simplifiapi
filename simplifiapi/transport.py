"""Resilient read-only HTTP transport with urllib3.Retry, 401 refresh replay, and secret redaction."""
from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urljoin

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from simplifiapi.auth import (
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_READ_TIMEOUT,
    SIMPLIFI_ENDPOINT,
    SIMPLIFI_ORIGIN,
    SessionManager,
)
from simplifiapi.exceptions import (
    RefreshRejectedError,
    SimplifiHTTPError,
    SimplifiRateLimitError,
    SimplifiReadOnlyError,
    TokenExpiredError,
)

logger = logging.getLogger("simplifiapi")

READ_ONLY_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
RETRY_STATUS_CODES = (429, 500, 502, 503, 504)

_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_SECRET_KV_RE = re.compile(
    r'("(?:access_?token|refresh_?token|password|mfaCode|clientSecret|authorization)"\s*:\s*")([^"]+)(")',
    re.IGNORECASE,
)


def redact_secrets(text: str) -> str:
    """Scrub bearer tokens, JWTs, passwords, and MFA codes from log/error strings."""
    cleaned = _BEARER_RE.sub(r"\1[REDACTED]", text)
    cleaned = _JWT_RE.sub("[REDACTED_JWT]", cleaned)
    cleaned = _SECRET_KV_RE.sub(r"\1[REDACTED]\3", cleaned)
    return cleaned


class RedactingFilter(logging.Filter):
    """Logging filter that ensures sensitive tokens/credentials never appear in logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: redact_secrets(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    redact_secrets(arg) if isinstance(arg, str) else arg
                    for arg in record.args
                )
        return True


def install_redacting_filter(target_logger: logging.Logger | None = None) -> RedactingFilter:
    """Attach a single RedactingFilter instance to the simplifiapi logger."""
    log = target_logger or logger
    for existing in log.filters:
        if isinstance(existing, RedactingFilter):
            return existing
    filt = RedactingFilter()
    log.addFilter(filt)
    return filt


def build_retry_session(
    *,
    max_retries: int = 3,
    backoff_factor: float = 0.5,
    pool_maxsize: int = 10,
) -> requests.Session:
    """Create a requests.Session configured with urllib3.Retry for idempotent reads."""
    session = requests.Session()
    retry = Retry(
        total=max_retries,
        connect=max_retries,
        read=max_retries,
        status=max_retries,
        backoff_factor=backoff_factor,
        status_forcelist=RETRY_STATUS_CODES,
        allowed_methods=READ_ONLY_METHODS,
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(
        max_retries=retry,
        pool_connections=pool_maxsize,
        pool_maxsize=pool_maxsize,
    )
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update(
        {
            "Accept": "application/json",
            "Origin": SIMPLIFI_ORIGIN,
            "Referer": f"{SIMPLIFI_ORIGIN}/",
        }
    )
    return session


def _parse_retry_after(header_val: str | None) -> float | None:
    if not header_val:
        return None
    try:
        return float(header_val.strip())
    except ValueError:
        return None


def _safe_error_detail(response: requests.Response) -> str | None:
    try:
        text = response.text or ""
    except Exception:
        return None
    snippet = text.strip()[:300]
    return redact_secrets(snippet) if snippet else None


class ResilientTransport:
    """Read-only HTTP client wrapper with proactive/reactive OAuth token refresh."""

    def __init__(
        self,
        *,
        session: requests.Session | None = None,
        session_manager: SessionManager | None = None,
        endpoint: str = SIMPLIFI_ENDPOINT,
        timeout: float | tuple[float, float] = (DEFAULT_CONNECT_TIMEOUT, DEFAULT_READ_TIMEOUT),
        auto_refresh: bool = True,
        max_retries: int = 3,
        backoff_factor: float = 0.5,
        pool_maxsize: int = 10,
    ) -> None:
        install_redacting_filter()
        self.session = session or build_retry_session(
            max_retries=max_retries,
            backoff_factor=backoff_factor,
            pool_maxsize=pool_maxsize,
        )
        self.session_manager = session_manager
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout
        self.auto_refresh = auto_refresh

    def set_bearer_token(self, token: str) -> None:
        self.session.headers["Authorization"] = f"Bearer {token.strip()}"

    def _prepare_auth_header(self, headers: dict[str, str]) -> dict[str, str]:
        merged = dict(headers)
        has_explicit_auth = any(k.lower() == "authorization" for k in merged)
        if has_explicit_auth:
            return merged

        if self.auto_refresh and self.session_manager is not None:
            current = self.session_manager.current
            if current is not None and current.is_expired(
                buffer_seconds=self.session_manager.refresh_buffer_seconds,
                now=self.session_manager.now_fn(),
            ):
                if current.has_refresh_token:
                    refreshed = self.session_manager.refresh(current)
                    self.set_bearer_token(refreshed.access_token)
            elif current is not None and current.access_token:
                if "Authorization" not in self.session.headers:
                    self.set_bearer_token(current.access_token)
        return merged

    def request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float | tuple[float, float] | None = None,
        allow_refresh_retry: bool = True,
    ) -> requests.Response:
        """Execute a strictly read-only HTTP request with optional 401 refresh replay."""
        upper = method.upper()
        if upper not in READ_ONLY_METHODS:
            raise SimplifiReadOnlyError(
                f"Mutating HTTP method '{upper}' is forbidden on data endpoint '{path}'."
            )

        url = path if path.startswith(("http://", "https://")) else urljoin(f"{self.endpoint}/", path.lstrip("/"))
        req_headers = self._prepare_auth_header(headers or {})
        req_timeout = self.timeout if timeout is None else timeout

        logger.debug("%s %s", upper, path)
        resp = self.session.request(
            method=upper,
            url=url,
            headers=req_headers,
            params=params,
            timeout=req_timeout,
        )

        # Reactive 401 recovery: refresh once and replay transparently
        if (
            resp.status_code == 401
            and allow_refresh_retry
            and self.auto_refresh
            and self.session_manager is not None
        ):
            current = self.session_manager.current or self.session_manager.vault.load()
            if current is not None and current.has_refresh_token:
                logger.info("HTTP 401 on %s; refreshing access token and retrying once.", path)
                refreshed = self.session_manager.refresh(current, force=True)
                self.set_bearer_token(refreshed.access_token)
                retry_headers = {
                    k: v for k, v in req_headers.items() if k.lower() != "authorization"
                }
                retry_headers["Authorization"] = f"Bearer {refreshed.access_token}"
                resp = self.session.request(
                    method=upper,
                    url=url,
                    headers=retry_headers,
                    params=params,
                    timeout=req_timeout,
                )

        if resp.status_code == 401:
            raise TokenExpiredError(
                f"Authentication failed with HTTP 401 on {upper} {path}."
            )
        if resp.status_code == 429:
            retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
            raise SimplifiRateLimitError(
                f"Rate limited (HTTP 429) on {upper} {path}.",
                method=upper,
                path=path,
                retry_after=retry_after,
                detail=_safe_error_detail(resp),
            )
        if resp.status_code >= 400:
            raise SimplifiHTTPError(
                f"HTTP {resp.status_code} on {upper} {path}.",
                status_code=resp.status_code,
                method=upper,
                path=path,
                detail=_safe_error_detail(resp),
            )

        return resp

    def get(
        self,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float | tuple[float, float] | None = None,
        allow_refresh_retry: bool = True,
    ) -> requests.Response:
        return self.request(
            "GET",
            path,
            headers=headers,
            params=params,
            timeout=timeout,
            allow_refresh_retry=allow_refresh_retry,
        )

    def get_json(
        self,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float | tuple[float, float] | None = None,
        allow_refresh_retry: bool = True,
    ) -> Any:
        resp = self.get(
            path,
            headers=headers,
            params=params,
            timeout=timeout,
            allow_refresh_retry=allow_refresh_retry,
        )
        return resp.json()
