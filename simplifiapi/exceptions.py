"""Typed exception hierarchy for simplifiapi."""
from __future__ import annotations


class SimplifiError(Exception):
    """Base exception for all simplifiapi errors."""


class SimplifiAuthError(SimplifiError):
    """Base exception for authentication and session lifecycle failures."""


class InvalidCredentialsError(SimplifiAuthError):
    """Raised when username/password authentication is rejected."""


class MFARequiredError(SimplifiAuthError):
    """Raised when MFA is required in a non-interactive context or fails."""

    def __init__(self, message: str, *, mfa_channel: str | None = None) -> None:
        super().__init__(message)
        self.mfa_channel = mfa_channel


class TokenExpiredError(SimplifiAuthError):
    """Raised when no valid access token is available and refresh is not possible."""


class RefreshRejectedError(SimplifiAuthError):
    """Raised when a refresh_token grant is rejected or unavailable."""


class SimplifiReadOnlyError(SimplifiError):
    """Raised when a mutating HTTP method is attempted on a data endpoint."""


class SimplifiHTTPError(SimplifiError):
    """Raised on non-2xx HTTP responses from Quicken Cloud Services."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        method: str,
        path: str,
        detail: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.method = method
        self.path = path
        self.detail = detail


class SimplifiRateLimitError(SimplifiHTTPError):
    """Raised when HTTP 429 Too Many Requests persists after retries."""

    def __init__(
        self,
        message: str,
        *,
        method: str,
        path: str,
        retry_after: float | None = None,
        detail: str | None = None,
    ) -> None:
        super().__init__(
            message,
            status_code=429,
            method=method,
            path=path,
            detail=detail,
        )
        self.retry_after = retry_after


class SimplifiPaginationError(SimplifiError):
    """Raised when pagination enters a cycle or exceeds max_pages."""


class SimplifiSchemaError(SimplifiError):
    """Raised when an API payload violates expected structural invariants."""
