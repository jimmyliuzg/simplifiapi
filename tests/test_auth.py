"""Unit tests for OAuth authentication, TokenVault, and refresh lifecycle."""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import MagicMock

from simplifiapi.auth import (
    SessionData,
    SessionManager,
    TokenVault,
    decode_jwt_exp,
)
from simplifiapi.exceptions import (
    InvalidCredentialsError,
    MFARequiredError,
    RefreshRejectedError,
    TokenExpiredError,
)


def _make_jwt(exp_ts: int) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
    payload = base64.urlsafe_b64encode(json.dumps({"exp": exp_ts, "sub": "user-1"}).encode()).decode().rstrip("=")
    return f"{header}.{payload}.signature"


def _fake_response(status_code: int, payload: dict, cookies: dict | None = None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload
    resp.text = json.dumps(payload)
    resp.headers = {}
    resp.raise_for_status = MagicMock()
    if status_code >= 400:
        resp.raise_for_status.side_effect = RuntimeError(f"HTTP {status_code}")
    return resp


class AuthVaultTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.session_path = self.root / "cfg" / "session.json"
        self.legacy_path = self.root / ".simplifi_token"
        self.fixed_now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_decode_jwt_exp(self) -> None:
        exp_dt = self.fixed_now + timedelta(hours=1)
        jwt_tok = _make_jwt(int(exp_dt.timestamp()))
        self.assertEqual(decode_jwt_exp(jwt_tok), exp_dt)
        self.assertIsNone(decode_jwt_exp("opaque-non-jwt-token"))
        self.assertIsNone(decode_jwt_exp(""))

    def test_vault_save_and_load_enforces_0600_and_0700(self) -> None:
        vault = TokenVault(self.session_path)
        data = SessionData(
            access_token="tok-1",
            refresh_token="ref-1",
            device_id="dev-123",
            cookies={"sid": "cookie-val"},
        )
        vault.save(data)

        self.assertTrue(self.session_path.exists())
        file_mode = stat.S_IMODE(self.session_path.stat().st_mode)
        dir_mode = stat.S_IMODE(self.session_path.parent.stat().st_mode)
        self.assertEqual(file_mode & 0o077, 0)
        self.assertEqual(dir_mode & 0o077, 0)

        # Widen perms and ensure load() tightens them back
        os.chmod(self.session_path, 0o644)
        loaded = vault.load()
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded.access_token, "tok-1")
        self.assertEqual(loaded.refresh_token, "ref-1")
        self.assertEqual(loaded.device_id, "dev-123")
        self.assertEqual(loaded.cookies, {"sid": "cookie-val"})
        self.assertEqual(stat.S_IMODE(self.session_path.stat().st_mode) & 0o077, 0)

    def test_vault_falls_back_to_legacy_token_file(self) -> None:
        exp_ts = int((self.fixed_now + timedelta(minutes=30)).timestamp())
        jwt_tok = _make_jwt(exp_ts)
        self.legacy_path.write_text(jwt_tok + "\n", encoding="utf-8")
        os.chmod(self.legacy_path, 0o644)

        vault = TokenVault(self.session_path, legacy_token_path=self.legacy_path)
        loaded = vault.load()
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded.access_token, jwt_tok)
        self.assertFalse(loaded.has_refresh_token)
        self.assertEqual(stat.S_IMODE(self.legacy_path.stat().st_mode) & 0o077, 0)

    def test_login_with_mfa_persists_refresh_token_and_reuses_device_id(self) -> None:
        vault = TokenVault(self.session_path)
        # Seed a prior session with a known device_id
        vault.save(SessionData(access_token="old", device_id="stable-device-uuid"))

        exp_ts = int((self.fixed_now + timedelta(hours=1)).timestamp())
        new_jwt = _make_jwt(exp_ts)

        http = MagicMock()
        http.cookies = []
        http.post.side_effect = [
            _fake_response(202, {"status": "MFA code sent", "mfaChannel": "SMS"}),
            _fake_response(200, {"status": "User passed MFA", "code": "auth-code-1"}),
            _fake_response(
                200,
                {
                    "accessToken": new_jwt,
                    "refreshToken": "refresh-token-1",
                    "expiresIn": 3600,
                    "tokenType": "Bearer",
                },
            ),
        ]

        mgr = SessionManager(vault=vault, http_session=http, now_fn=lambda: self.fixed_now)
        channels: list[str | None] = []
        session = mgr.login(
            "user@example.com",
            "secret-pass",
            mfa_code_provider=lambda ch: (channels.append(ch), "654321")[1],
        )

        self.assertEqual(channels, ["SMS"])
        self.assertEqual(session.access_token, new_jwt)
        self.assertEqual(session.refresh_token, "refresh-token-1")
        self.assertEqual(session.device_id, "stable-device-uuid")

        # Verify persisted device_id was sent in authorize body
        first_call_body = http.post.call_args_list[0].kwargs["json"]
        self.assertEqual(first_call_body["threatMetrixSessionId"], "stable-device-uuid")

        # Verify persisted to disk
        reloaded = vault.load()
        assert reloaded is not None
        self.assertEqual(reloaded.refresh_token, "refresh-token-1")
        self.assertEqual(reloaded.device_id, "stable-device-uuid")

    def test_login_non_interactive_raises_mfa_required(self) -> None:
        vault = TokenVault(self.session_path)
        http = MagicMock()
        http.cookies = []
        http.post.return_value = _fake_response(202, {"status": "MFA code sent", "mfaChannel": "EMAIL"})

        mgr = SessionManager(vault=vault, http_session=http, now_fn=lambda: self.fixed_now)
        with self.assertRaises(MFARequiredError) as ctx:
            mgr.login("user@example.com", "pw", mfa_code_provider=False)
        self.assertEqual(ctx.exception.mfa_channel, "EMAIL")

    def test_login_401_raises_invalid_credentials(self) -> None:
        vault = TokenVault(self.session_path)
        http = MagicMock()
        http.cookies = []
        http.post.return_value = _fake_response(401, {"error": "invalid"})

        mgr = SessionManager(vault=vault, http_session=http, now_fn=lambda: self.fixed_now)
        with self.assertRaises(InvalidCredentialsError):
            mgr.login("user@example.com", "wrong-pw")

    def test_proactive_refresh_rotates_and_persists_refresh_token(self) -> None:
        vault = TokenVault(self.session_path)
        # Access token expires in 2 minutes (inside 5-minute buffer)
        near_exp = self.fixed_now + timedelta(minutes=2)
        vault.save(
            SessionData(
                access_token=_make_jwt(int(near_exp.timestamp())),
                refresh_token="refresh-v1",
                expires_at=near_exp.isoformat(),
                device_id="dev-abc",
            )
        )

        fresh_exp = self.fixed_now + timedelta(hours=1)
        fresh_jwt = _make_jwt(int(fresh_exp.timestamp()))
        http = MagicMock()
        http.cookies = []
        http.post.return_value = _fake_response(
            200,
            {
                "accessToken": fresh_jwt,
                "refreshToken": "refresh-v2-rotated",
                "expiresIn": 3600,
            },
        )

        mgr = SessionManager(vault=vault, http_session=http, now_fn=lambda: self.fixed_now)
        ensured = mgr.ensure_valid_session()

        self.assertEqual(ensured.access_token, fresh_jwt)
        self.assertEqual(ensured.refresh_token, "refresh-v2-rotated")
        self.assertEqual(ensured.refresh_count, 1)
        self.assertEqual(ensured.device_id, "dev-abc")

        req_body = http.post.call_args.kwargs["json"]
        self.assertEqual(req_body["grantType"], "refresh_token")
        self.assertEqual(req_body["refreshToken"], "refresh-v1")

        # Disk has rotated refresh token
        on_disk = vault.load()
        assert on_disk is not None
        self.assertEqual(on_disk.refresh_token, "refresh-v2-rotated")

    def test_double_checked_locking_reuses_sibling_refresh(self) -> None:
        vault = TokenVault(self.session_path)
        stale_exp = self.fixed_now - timedelta(minutes=5)
        stale = SessionData(
            access_token=_make_jwt(int(stale_exp.timestamp())),
            refresh_token="old-ref",
            expires_at=stale_exp.isoformat(),
        )
        # Simulate another process having already written a fresh token to disk
        fresh_exp = self.fixed_now + timedelta(hours=1)
        fresh_jwt = _make_jwt(int(fresh_exp.timestamp()))
        vault.save(
            SessionData(
                access_token=fresh_jwt,
                refresh_token="new-ref",
                expires_at=fresh_exp.isoformat(),
            )
        )

        http = MagicMock()
        mgr = SessionManager(vault=vault, http_session=http, now_fn=lambda: self.fixed_now)
        result = mgr.refresh(stale, force=False)

        self.assertEqual(result.access_token, fresh_jwt)
        http.post.assert_not_called()

    def test_refresh_rejected_raises_specific_error(self) -> None:
        vault = TokenVault(self.session_path)
        vault.save(
            SessionData(
                access_token="expired-tok",
                refresh_token="revoked-ref",
                expires_at=(self.fixed_now - timedelta(minutes=10)).isoformat(),
            )
        )
        http = MagicMock()
        http.cookies = []
        http.post.return_value = _fake_response(400, {"error": "invalid_grant"})

        mgr = SessionManager(vault=vault, http_session=http, now_fn=lambda: self.fixed_now)
        with self.assertRaises(RefreshRejectedError):
            mgr.ensure_valid_session()

    def test_expired_without_refresh_token_raises_token_expired(self) -> None:
        vault = TokenVault(self.session_path)
        vault.save(
            SessionData(
                access_token="expired-only",
                refresh_token=None,
                expires_at=(self.fixed_now - timedelta(minutes=10)).isoformat(),
            )
        )
        mgr = SessionManager(vault=vault, http_session=MagicMock(), now_fn=lambda: self.fixed_now)
        with self.assertRaises(TokenExpiredError):
            mgr.ensure_valid_session()

    def test_import_session_saves_tokens(self) -> None:
        vault = TokenVault(self.session_path)
        mgr = SessionManager(vault=vault, http_session=MagicMock(), now_fn=lambda: self.fixed_now)
        exp_ts = int((self.fixed_now + timedelta(hours=2)).timestamp())
        jwt_tok = _make_jwt(exp_ts)

        imported = mgr.import_session(
            jwt_tok,
            refresh_token="imported-ref",
            device_id="browser-dev-1",
            dataset_id="99999",
        )
        self.assertEqual(imported.access_token, jwt_tok)
        self.assertEqual(imported.refresh_token, "imported-ref")
        self.assertEqual(imported.device_id, "browser-dev-1")
        self.assertEqual(imported.default_dataset_id, "99999")
        self.assertIsNotNone(imported.expires_at)


if __name__ == "__main__":
    unittest.main()
