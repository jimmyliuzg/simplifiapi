"""Unit tests for ResilientTransport, read-only guardrails, and secret redaction."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

from simplifiapi.auth import SessionData, SessionManager, TokenVault
from simplifiapi.exceptions import (
    SimplifiHTTPError,
    SimplifiRateLimitError,
    SimplifiReadOnlyError,
    TokenExpiredError,
)
from simplifiapi.transport import (
    RedactingFilter,
    ResilientTransport,
    build_retry_session,
    redact_secrets,
)


def _mock_resp(status: int, payload: dict | str = "", headers: dict | None = None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.headers = headers or {}
    if isinstance(payload, dict):
        resp.json.return_value = payload
        resp.text = json.dumps(payload)
    else:
        resp.text = payload
        resp.json.side_effect = ValueError("not json")
    return resp


class TransportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = TokenVault(Path(self.tmp.name) / "session.json")
        self.now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_read_only_guardrail_blocks_mutations(self) -> None:
        transport = ResilientTransport(session=MagicMock())
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.assertRaises(SimplifiReadOnlyError):
                transport.request(method, "/transactions")

    def test_build_retry_session_mounts_retry_adapter(self) -> None:
        sess = build_retry_session(max_retries=4, backoff_factor=0.25)
        adapter = sess.get_adapter("https://services.quicken.com")
        self.assertEqual(adapter.max_retries.total, 4)
        self.assertEqual(adapter.max_retries.backoff_factor, 0.25)
        self.assertIn(429, adapter.max_retries.status_forcelist)
        self.assertIn(503, adapter.max_retries.status_forcelist)
        self.assertNotIn("POST", adapter.max_retries.allowed_methods)

    def test_reactive_401_refreshes_once_and_replays(self) -> None:
        self.vault.save(
            SessionData(
                access_token="stale-access",
                refresh_token="valid-refresh",
                expires_at=(self.now + timedelta(minutes=30)).isoformat(),
            )
        )
        http = MagicMock()
        http.headers = {}
        http.cookies = []
        # First GET -> 401; refresh POST -> 200; retried GET -> 200
        http.request.side_effect = [
            _mock_resp(401, {"error": "expired"}),
            _mock_resp(200, {"resources": [{"id": "1"}]}),
        ]
        http.post.return_value = _mock_resp(
            200,
            {"accessToken": "fresh-access", "refreshToken": "rotated-refresh", "expiresIn": 3600},
        )
        http.post.return_value.raise_for_status = MagicMock()

        mgr = SessionManager(vault=self.vault, http_session=http, now_fn=lambda: self.now)
        mgr.load_session()
        transport = ResilientTransport(session=http, session_manager=mgr)

        data = transport.get_json("/datasets")
        self.assertEqual(data, {"resources": [{"id": "1"}]})
        self.assertEqual(http.request.call_count, 2)
        second_headers = http.request.call_args_list[1].kwargs["headers"]
        self.assertEqual(second_headers["Authorization"], "Bearer fresh-access")

    def test_401_without_refresh_token_raises_token_expired(self) -> None:
        http = MagicMock()
        http.headers = {}
        http.request.return_value = _mock_resp(401, {"error": "unauthorized"})

        transport = ResilientTransport(session=http, session_manager=None)
        with self.assertRaises(TokenExpiredError):
            transport.get("/datasets")

    def test_429_maps_to_rate_limit_error_with_retry_after(self) -> None:
        http = MagicMock()
        http.headers = {}
        http.request.return_value = _mock_resp(429, "slow down", headers={"Retry-After": "12"})

        transport = ResilientTransport(session=http)
        with self.assertRaises(SimplifiRateLimitError) as ctx:
            transport.get("/accounts")
        self.assertEqual(ctx.exception.status_code, 429)
        self.assertEqual(ctx.exception.retry_after, 12.0)

    def test_500_maps_to_http_error_with_redacted_detail(self) -> None:
        http = MagicMock()
        http.headers = {}
        http.request.return_value = _mock_resp(
            500,
            '{"error": "fail", "accessToken": "super-secret-value"}',
        )

        transport = ResilientTransport(session=http)
        with self.assertRaises(SimplifiHTTPError) as ctx:
            transport.get("/transactions")
        self.assertEqual(ctx.exception.status_code, 500)
        assert ctx.exception.detail is not None
        self.assertNotIn("super-secret-value", ctx.exception.detail)
        self.assertIn("[REDACTED]", ctx.exception.detail)

    def test_redacting_filter_scrubs_tokens_and_jwts(self) -> None:
        fake_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyMSJ9.abcdef1234567890"
        sample = f'Authorization: Bearer my-secret-tok jwt={fake_jwt} "refreshToken": "ref-xyz"'
        redacted = redact_secrets(sample)
        self.assertNotIn("my-secret-tok", redacted)
        self.assertNotIn(fake_jwt, redacted)
        self.assertNotIn("ref-xyz", redacted)

        filt = RedactingFilter()
        record = logging.LogRecord(
            name="simplifiapi",
            level=logging.DEBUG,
            pathname=__file__,
            lineno=1,
            msg="Header %s",
            args=("Bearer leaked-token-99",),
            exc_info=None,
        )
        filt.filter(record)
        self.assertNotIn("leaked-token-99", record.getMessage())


if __name__ == "__main__":
    unittest.main()
