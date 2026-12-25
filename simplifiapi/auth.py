"""OAuth authentication, refresh-token lifecycle, and private session vault."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import fcntl
import json
import logging
import os
from pathlib import Path
import stat
import tempfile
from typing import Any, Callable, Iterator
import uuid

import requests

from simplifiapi.exceptions import (
    InvalidCredentialsError,
    MFARequiredError,
    RefreshRejectedError,
    SimplifiAuthError,
    TokenExpiredError,
)

logger = logging.getLogger("simplifiapi")

SIMPLIFI_ENDPOINT = "https://services.quicken.com"
SIMPLIFI_ORIGIN = "https://simplifi.quicken.com"
OAUTH_CLIENT_ID = "acme_web"
OAUTH_CLIENT_SECRET = "BCDCxXwdWYcj@bK6"
OAUTH_REDIRECT_URI = "https://app.simplifimoney.com/login"

DEFAULT_REFRESH_BUFFER_SECONDS = 300
DEFAULT_CONNECT_TIMEOUT = 10.0
DEFAULT_READ_TIMEOUT = 30.0
SESSION_SCHEMA_VERSION = 1


def default_session_path() -> Path:
    env_path = os.environ.get("SIMPLIFI_SESSION_PATH")
    if env_path:
        return Path(env_path).expanduser()
    return Path.home() / ".config" / "simplifi" / "session.json"


def default_legacy_token_path() -> Path:
    env_path = os.environ.get("SIMPLIFI_TOKEN_PATH")
    if env_path:
        return Path(env_path).expanduser()
    return Path.home() / ".simplifi_token"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    normalized = value.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def decode_jwt_exp(token: str | None) -> datetime | None:
    """Decode unverified JWT ``exp`` claim as a UTC datetime, or return None."""
    if not token or token.count(".") != 2:
        return None
    try:
        payload_b64 = token.split(".")[1]
        padding = "=" * (-len(payload_b64) % 4)
        raw = base64.urlsafe_b64decode(payload_b64 + padding)
        payload = json.loads(raw.decode("utf-8"))
        exp = payload.get("exp")
        if isinstance(exp, (int, float)) and exp > 0:
            return datetime.fromtimestamp(float(exp), tz=timezone.utc)
    except Exception:
        return None
    return None


@dataclass
class SessionData:
    """Serializable OAuth session bundle persisted in the private token vault."""

    access_token: str = ""
    refresh_token: str | None = None
    token_type: str = "Bearer"
    issued_at: str | None = None
    expires_at: str | None = None
    refresh_count: int = 0
    last_refreshed_at: str | None = None
    user_id: str | None = None
    default_dataset_id: str | None = None
    device_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    cookies: dict[str, str] = field(default_factory=dict)
    version: int = SESSION_SCHEMA_VERSION

    @property
    def has_refresh_token(self) -> bool:
        return bool(self.refresh_token and self.refresh_token.strip())

    def expires_at_dt(self) -> datetime | None:
        parsed = _parse_iso(self.expires_at)
        if parsed is not None:
            return parsed
        return decode_jwt_exp(self.access_token)

    def seconds_until_expiry(self, *, now: datetime | None = None) -> float | None:
        exp_dt = self.expires_at_dt()
        if exp_dt is None:
            return None
        current = (now or _utc_now()).astimezone(timezone.utc)
        return (exp_dt - current).total_seconds()

    def is_expired(
        self,
        *,
        buffer_seconds: int = DEFAULT_REFRESH_BUFFER_SECONDS,
        now: datetime | None = None,
    ) -> bool:
        if not self.access_token:
            return True
        remaining = self.seconds_until_expiry(now=now)
        if remaining is None:
            return False
        return remaining <= float(buffer_seconds)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "token_type": self.token_type,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "refresh_count": self.refresh_count,
            "last_refreshed_at": self.last_refreshed_at,
            "user_id": self.user_id,
            "default_dataset_id": self.default_dataset_id,
            "device_id": self.device_id,
            "cookies": dict(self.cookies),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SessionData:
        raw_cookies = data.get("cookies")
        cookies = (
            {str(k): str(v) for k, v in raw_cookies.items()}
            if isinstance(raw_cookies, dict)
            else {}
        )
        return cls(
            version=int(data.get("version") or SESSION_SCHEMA_VERSION),
            access_token=str(data.get("access_token") or "").strip(),
            refresh_token=(str(data["refresh_token"]).strip() if data.get("refresh_token") else None),
            token_type=str(data.get("token_type") or "Bearer"),
            issued_at=data.get("issued_at"),
            expires_at=data.get("expires_at"),
            refresh_count=int(data.get("refresh_count") or 0),
            last_refreshed_at=data.get("last_refreshed_at"),
            user_id=str(data["user_id"]) if data.get("user_id") is not None else None,
            default_dataset_id=(
                str(data["default_dataset_id"])
                if data.get("default_dataset_id") is not None
                else None
            ),
            device_id=str(data.get("device_id") or uuid.uuid4()),
            cookies=cookies,
        )


class TokenVault:
    """Atomic, flock-synchronized, 0600-permission JSON vault for OAuth sessions."""

    def __init__(
        self,
        path: Path | str | None = None,
        *,
        legacy_token_path: Path | str | None = None,
    ) -> None:
        self.path = Path(path).expanduser() if path is not None else default_session_path()
        if legacy_token_path is not None:
            self.legacy_token_path: Path | None = Path(legacy_token_path).expanduser()
        elif path is None:
            self.legacy_token_path = default_legacy_token_path()
        else:
            self.legacy_token_path = None

    @property
    def lock_path(self) -> Path:
        return self.path.parent / f".{self.path.name}.lock"

    def _ensure_private_parent(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        mode = stat.S_IMODE(self.path.parent.stat().st_mode)
        if mode & 0o077:
            try:
                os.chmod(self.path.parent, 0o700)
            except OSError:
                pass

    @staticmethod
    def _tighten_file_permissions(target: Path) -> None:
        try:
            mode = stat.S_IMODE(target.stat().st_mode)
            if mode & 0o077:
                os.chmod(target, 0o600)
        except OSError:
            pass

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Serialize concurrent token refreshes with an exclusive advisory lock."""
        self._ensure_private_parent()
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def load(self) -> SessionData | None:
        """Load session from JSON vault, falling back to legacy plain token file."""
        if self.path.exists():
            self._tighten_file_permissions(self.path)
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise SimplifiAuthError(
                    f"Session file at {self.path} is unreadable or corrupted: {exc}"
                ) from exc
            if not isinstance(raw, dict):
                raise SimplifiAuthError(f"Session file at {self.path} must contain a JSON object.")
            session = SessionData.from_dict(raw)
            return session if (session.access_token or session.has_refresh_token) else None

        if self.legacy_token_path is not None and self.legacy_token_path.exists():
            self._tighten_file_permissions(self.legacy_token_path)
            token = self.legacy_token_path.read_text(encoding="utf-8").strip()
            if token:
                exp_dt = decode_jwt_exp(token)
                return SessionData(
                    access_token=token,
                    expires_at=exp_dt.isoformat() if exp_dt else None,
                )

        return None

    def save(self, session: SessionData) -> None:
        """Atomically persist SessionData with strict 0600 permissions."""
        if not session.access_token and not session.has_refresh_token:
            raise SimplifiAuthError("Refusing to save an empty session without tokens.")
        self._ensure_private_parent()
        fd, tmp_name = tempfile.mkstemp(dir=self.path.parent, prefix=f".{self.path.name}.")
        try:
            os.chmod(tmp_name, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(session.to_dict(), handle, indent=2, sort_keys=True)
                handle.write("\n")
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def clear(self) -> None:
        """Remove stored session file if present."""
        if self.path.exists():
            self.path.unlink()


class SessionManager:
    """Manages OAuth login, persistent device identity, and automatic token refresh."""

    def __init__(
        self,
        *,
        vault: TokenVault | None = None,
        http_session: requests.Session | None = None,
        endpoint: str = SIMPLIFI_ENDPOINT,
        client_id: str = OAUTH_CLIENT_ID,
        client_secret: str = OAUTH_CLIENT_SECRET,
        redirect_uri: str = OAUTH_REDIRECT_URI,
        timeout: tuple[float, float] = (DEFAULT_CONNECT_TIMEOUT, DEFAULT_READ_TIMEOUT),
        refresh_buffer_seconds: int = DEFAULT_REFRESH_BUFFER_SECONDS,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.vault = vault or TokenVault()
        self.http_session = http_session or requests.Session()
        self.endpoint = endpoint.rstrip("/")
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.timeout = timeout
        self.refresh_buffer_seconds = refresh_buffer_seconds
        self.now_fn = now_fn
        self._current: SessionData | None = None

    @property
    def current(self) -> SessionData | None:
        return self._current

    def _oauth_headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Origin": SIMPLIFI_ORIGIN,
            "Referer": f"{SIMPLIFI_ORIGIN}/",
        }

    def _extract_token_fields(
        self,
        payload: dict[str, Any],
        *,
        previous: SessionData | None = None,
        is_refresh: bool = False,
    ) -> SessionData:
        now = self.now_fn().astimezone(timezone.utc)
        access_token = str(
            payload.get("accessToken") or payload.get("access_token") or ""
        ).strip()
        if not access_token:
            if is_refresh:
                raise RefreshRejectedError("OAuth refresh response did not include an access token.")
            raise SimplifiAuthError("OAuth token response did not include an access token.")

        new_refresh = payload.get("refreshToken") or payload.get("refresh_token")
        if new_refresh is not None:
            refresh_token: str | None = str(new_refresh).strip() or None
        else:
            refresh_token = previous.refresh_token if previous is not None else None

        token_type = str(
            payload.get("tokenType") or payload.get("token_type") or "Bearer"
        ).strip() or "Bearer"

        expires_at_dt = decode_jwt_exp(access_token)
        if expires_at_dt is None:
            expires_in = payload.get("expiresIn") or payload.get("expires_in")
            if isinstance(expires_in, (int, float)) and expires_in > 0:
                expires_at_dt = now + timedelta(seconds=float(expires_in))

        cookies: dict[str, str] = dict(previous.cookies) if previous else {}
        for cookie in self.http_session.cookies:
            if cookie.name and cookie.value is not None:
                cookies[cookie.name] = cookie.value

        return SessionData(
            access_token=access_token,
            refresh_token=refresh_token,
            token_type=token_type,
            issued_at=now.isoformat(),
            expires_at=expires_at_dt.isoformat() if expires_at_dt else None,
            refresh_count=(previous.refresh_count + 1) if (previous and is_refresh) else 0,
            last_refreshed_at=now.isoformat() if is_refresh else None,
            user_id=previous.user_id if previous else None,
            default_dataset_id=previous.default_dataset_id if previous else None,
            device_id=previous.device_id if previous else str(uuid.uuid4()),
            cookies=cookies,
        )

    def load_session(self) -> SessionData | None:
        """Load session from vault into memory and hydrate HTTP cookies."""
        loaded = self.vault.load()
        self._current = loaded
        if loaded and loaded.cookies:
            for name, value in loaded.cookies.items():
                self.http_session.cookies.set(name, value)
        return loaded

    def login(
        self,
        email: str,
        password: str,
        *,
        mfa_code_provider: Callable[[str | None], str] | None | bool = None,
        persist: bool = True,
    ) -> SessionData:
        """Authenticate with email/password (+ optional MFA) and capture full token bundle."""
        existing = self._current or self.vault.load()
        device_id = existing.device_id if existing else str(uuid.uuid4())
        if existing and existing.cookies:
            for name, value in existing.cookies.items():
                self.http_session.cookies.set(name, value)

        body: dict[str, Any] = {
            "clientId": self.client_id,
            "mfaChannel": None,
            "mfaCode": None,
            "password": password,
            "redirectUri": self.redirect_uri,
            "responseType": "code",
            "threatMetrixRequestId": None,
            "threatMetrixSessionId": device_id,
            "username": email,
        }

        resp = self.http_session.post(
            url=f"{self.endpoint}/oauth/authorize",
            json=body,
            headers=self._oauth_headers(),
            timeout=self.timeout,
        )
        if resp.status_code in (401, 403):
            raise InvalidCredentialsError(
                f"Simplifi rejected credentials (HTTP {resp.status_code})."
            )
        resp.raise_for_status()
        data = resp.json()
        status = data.get("status")

        if status == "MFA code sent":
            mfa_channel = data.get("mfaChannel")
            logger.info("MFA verification required (channel=%s).", mfa_channel)
            if mfa_code_provider is False:
                raise MFARequiredError(
                    f"MFA verification required on channel {mfa_channel}.",
                    mfa_channel=mfa_channel,
                )
            if callable(mfa_code_provider):
                mfa_code = str(mfa_code_provider(mfa_channel)).strip()
            else:
                mfa_code = input(f"MFA Code ({mfa_channel}): ").strip()

            body["mfaChannel"] = mfa_channel
            body["mfaCode"] = mfa_code
            resp = self.http_session.post(
                url=f"{self.endpoint}/oauth/authorize",
                json=body,
                headers=self._oauth_headers(),
                timeout=self.timeout,
            )
            if resp.status_code in (401, 403):
                raise MFARequiredError(
                    f"MFA verification rejected (HTTP {resp.status_code}).",
                    mfa_channel=mfa_channel,
                )
            resp.raise_for_status()
            data = resp.json()
            status = data.get("status")
            if status != "User passed MFA":
                raise MFARequiredError(
                    f"Login failed during MFA (status={status}).",
                    mfa_channel=mfa_channel,
                )

        code = data.get("code")
        if not code:
            raise InvalidCredentialsError(
                f"Login failed: no authorization code returned (status={status})."
            )

        token_resp = self.http_session.post(
            url=f"{self.endpoint}/oauth/token",
            json={
                "clientId": self.client_id,
                "clientSecret": self.client_secret,
                "grantType": "authorization_code",
                "code": code,
                "redirectUri": self.redirect_uri,
            },
            headers=self._oauth_headers(),
            timeout=self.timeout,
        )
        if token_resp.status_code in (400, 401, 403):
            raise SimplifiAuthError(
                f"OAuth token exchange failed (HTTP {token_resp.status_code})."
            )
        token_resp.raise_for_status()

        base_prev = existing or SessionData(device_id=device_id)
        session_data = self._extract_token_fields(
            token_resp.json(),
            previous=base_prev,
            is_refresh=False,
        )
        self._current = session_data
        if persist:
            with self.vault.locked():
                self.vault.save(session_data)
        logger.info(
            "OAuth session established (refresh_token=%s, expires_at=%s).",
            "present" if session_data.has_refresh_token else "absent",
            session_data.expires_at or "unknown",
        )
        return session_data

    def refresh(
        self,
        session_data: SessionData | None = None,
        *,
        force: bool = False,
        persist: bool = True,
    ) -> SessionData:
        """Exchange the stored refresh token for a fresh access token (with flock safety)."""
        with self.vault.locked():
            disk_session = self.vault.load()
            candidate = disk_session or session_data or self._current
            if candidate is None:
                raise RefreshRejectedError("No saved session available to refresh.")

            # Double-checked locking: if a sibling process already refreshed the token,
            # reuse it rather than re-submitting a rotated refresh token.
            if (
                not force
                and disk_session is not None
                and session_data is not None
                and disk_session.access_token != session_data.access_token
                and not disk_session.is_expired(
                    buffer_seconds=self.refresh_buffer_seconds,
                    now=self.now_fn(),
                )
            ):
                logger.info("Reusing fresh token already renewed by another process.")
                self._current = disk_session
                return disk_session

            if not candidate.has_refresh_token:
                raise RefreshRejectedError(
                    "Saved session has no refresh_token; interactive login is required."
                )

            resp = self.http_session.post(
                url=f"{self.endpoint}/oauth/token",
                json={
                    "clientId": self.client_id,
                    "clientSecret": self.client_secret,
                    "grantType": "refresh_token",
                    "refreshToken": candidate.refresh_token,
                    "redirectUri": self.redirect_uri,
                },
                headers=self._oauth_headers(),
                timeout=self.timeout,
            )
            if resp.status_code in (400, 401, 403):
                raise RefreshRejectedError(
                    f"Refresh token was rejected (HTTP {resp.status_code}); re-login required."
                )
            resp.raise_for_status()

            refreshed = self._extract_token_fields(
                resp.json(),
                previous=candidate,
                is_refresh=True,
            )
            self._current = refreshed
            if persist:
                self.vault.save(refreshed)
            logger.info(
                "Access token refreshed (refresh_count=%s, expires_at=%s).",
                refreshed.refresh_count,
                refreshed.expires_at or "unknown",
            )
            return refreshed

    def ensure_valid_session(self, *, force_refresh: bool = False) -> SessionData:
        """Return a valid SessionData, proactively refreshing if near/past expiry."""
        session = self._current or self.load_session()
        if session is None:
            raise TokenExpiredError("No Simplifi session found; login is required.")

        needs_refresh = force_refresh or session.is_expired(
            buffer_seconds=self.refresh_buffer_seconds,
            now=self.now_fn(),
        )
        if not needs_refresh:
            return session

        if not session.has_refresh_token:
            raise TokenExpiredError(
                "Access token expired and no refresh_token is stored; login is required."
            )
        return self.refresh(session, force=force_refresh)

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
        """Import tokens obtained from an authenticated browser session into the vault."""
        cleaned_access = access_token.strip()
        if not cleaned_access:
            raise SimplifiAuthError("access_token cannot be empty.")

        existing = self._current or self.vault.load()
        now = self.now_fn().astimezone(timezone.utc)
        exp_dt = decode_jwt_exp(cleaned_access)
        if exp_dt is None and expires_in is not None and expires_in > 0:
            exp_dt = now + timedelta(seconds=float(expires_in))

        session_data = SessionData(
            access_token=cleaned_access,
            refresh_token=(refresh_token.strip() if refresh_token else None),
            issued_at=now.isoformat(),
            expires_at=exp_dt.isoformat() if exp_dt else None,
            default_dataset_id=dataset_id or (existing.default_dataset_id if existing else None),
            device_id=device_id or (existing.device_id if existing else str(uuid.uuid4())),
            cookies=dict(existing.cookies) if existing else {},
        )
        self._current = session_data
        if persist:
            with self.vault.locked():
                self.vault.save(session_data)
        return session_data

    def update_metadata(
        self,
        *,
        user_id: str | None = None,
        default_dataset_id: str | None = None,
        persist: bool = True,
    ) -> None:
        """Persist non-secret session metadata (user_id, default_dataset_id) if changed."""
        if self._current is None:
            return
        changed = False
        if user_id and self._current.user_id != str(user_id):
            self._current.user_id = str(user_id)
            changed = True
        if default_dataset_id and self._current.default_dataset_id != str(default_dataset_id):
            self._current.default_dataset_id = str(default_dataset_id)
            changed = True
        if changed and persist:
            with self.vault.locked():
                self.vault.save(self._current)
