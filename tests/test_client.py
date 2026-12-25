"""Unit tests for Client v2 pagination, concurrency, filters, and error semantics."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

from simplifiapi.client import Client
from simplifiapi.exceptions import (
    SimplifiHTTPError,
    SimplifiPaginationError,
    SimplifiSchemaError,
    TokenExpiredError,
)


class ClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.transport = MagicMock()
        self.transport.session = MagicMock()
        self.transport.session_manager = None
        self.client = Client(
            transport=self.transport,
            session_path=Path(self.tmp.name) / "session.json",
            max_workers=4,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_unpaginate_merges_params_without_duplicating_nextlink_query(self) -> None:
        self.transport.get_json.side_effect = [
            {
                "resources": [{"id": "1"}, {"id": "2"}],
                "metaData": {"nextLink": "/transactions?limit=1000&next=cursor2"},
            },
            {
                "resources": [{"id": "3"}],
                "metaData": {},
            },
        ]

        rows = self.client.get_transactions("ds-1", date_on_after="2026-01-01", limit=1000)
        self.assertEqual([r["id"] for r in rows], ["1", "2", "3"])

        first_call = self.transport.get_json.call_args_list[0]
        self.assertEqual(first_call.args[0], "/transactions")
        self.assertEqual(
            first_call.kwargs["params"],
            {"limit": 1000, "dateOnAfter": "2026-01-01"},
        )

        second_call = self.transport.get_json.call_args_list[1]
        self.assertEqual(second_call.args[0], "/transactions?limit=1000&next=cursor2")
        # limit is already in nextLink, so only dateOnAfter should remain in params
        self.assertEqual(second_call.kwargs["params"], {"dateOnAfter": "2026-01-01"})

    def test_unpaginate_detects_pagination_cycle(self) -> None:
        self.transport.get_json.side_effect = [
            {"resources": [{"id": "1"}], "metaData": {"nextLink": "/accounts?p=2"}},
            {"resources": [{"id": "2"}], "metaData": {"nextLink": "/accounts?p=2"}},
        ]
        with self.assertRaises(SimplifiPaginationError):
            self.client.get_accounts("ds-1")

    def test_unpaginate_validates_schema(self) -> None:
        self.transport.get_json.return_value = {"resources": "not-a-list"}
        with self.assertRaises(SimplifiSchemaError):
            self.client.get_datasets()

    def test_get_accounts_detailed_hydrates_concurrently_preserving_order(self) -> None:
        self.transport.get_json.side_effect = lambda path, **kwargs: (
            {
                "resources": [
                    {"id": "a1", "type": "BANK"},
                    {"id": "a2", "type": "INVESTMENT"},
                    {"id": "a3", "type": "CREDIT"},
                ]
            }
            if path == "/accounts"
            else {
                "id": path.split("/")[-1],
                "name": f"Acct-{path.split('/')[-1]}",
                "type": "BANK" if path.endswith("a1") else ("INVESTMENT" if path.endswith("a2") else "CREDIT"),
                "onlineBalance": 1000.0 if path.endswith("a1") else (5000.0 if path.endswith("a2") else -250.0),
                "isClosed": path.endswith("a3"),
            }
        )

        detailed = self.client.get_accounts_detailed("ds-1")
        self.assertEqual([a["id"] for a in detailed], ["a1", "a2", "a3"])

        open_only = self.client.get_accounts_detailed("ds-1", exclude_closed=True)
        self.assertEqual([a["id"] for a in open_only], ["a1", "a2"])

        nw = self.client.get_net_worth("ds-1", detailed_accounts=detailed)
        self.assertEqual(nw["total_assets"], 6000.0)
        self.assertEqual(nw["total_liabilities"], 250.0)
        self.assertEqual(nw["net_worth"], 5750.0)

        inv = self.client.get_investment_accounts("ds-1", detailed_accounts=detailed)
        self.assertEqual(len(inv), 1)
        self.assertEqual(inv[0]["id"], "a2")
        self.assertEqual(inv[0]["balance"], 5000.0)

    def test_get_scheduled_transactions(self) -> None:
        self.transport.get_json.return_value = {
            "resources": [{"id": "sched-1", "payee": "Rent"}]
        }
        items = self.client.get_scheduled_transactions("ds-1")
        self.assertEqual(len(items), 1)
        self.assertEqual(self.transport.get_json.call_args.args[0], "/scheduled-transactions")

    def test_get_holdings_never_swallows_auth_errors(self) -> None:
        self.transport.get_json.side_effect = TokenExpiredError("expired")
        with self.assertRaises(TokenExpiredError):
            self.client.get_holdings("ds-1", strict=False)

    def test_get_holdings_handles_404_lenient_vs_strict(self) -> None:
        self.transport.get_json.side_effect = SimplifiHTTPError(
            "not found", status_code=404, method="GET", path="/investments/holdings"
        )
        self.assertEqual(self.client.get_holdings("ds-1", strict=False), [])
        with self.assertRaises(SimplifiHTTPError):
            self.client.get_holdings("ds-1", strict=True)


if __name__ == "__main__":
    unittest.main()
