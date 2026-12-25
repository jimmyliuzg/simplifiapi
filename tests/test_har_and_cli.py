"""Unit tests for offline HAR inspector and CLI."""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout

from simplifiapi.cli import main, write_data
from simplifiapi.har_inspect import inspect_har, normalize_path


class HarInspectAndCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_normalize_path_redacts_ids_and_uuids(self) -> None:
        self.assertEqual(normalize_path("/accounts/123456789012345"), "/accounts/{id}")
        self.assertEqual(
            normalize_path("/items/550e8400-e29b-41d4-a716-446655440000/details"),
            "/items/{uuid}/details",
        )

    def test_inspect_har_summarizes_routes_without_leaking_secrets(self) -> None:
        har = {
            "log": {
                "entries": [
                    {
                        "request": {
                            "method": "GET",
                            "url": "https://services.quicken.com/accounts/987654321098?limit=100",
                            "headers": [
                                {"name": "Authorization", "value": "Bearer super-secret-jwt"},
                                {"name": "Qcs-Dataset-Id", "value": "111222333444"},
                                {"name": "Cookie", "value": "session=secret"},
                            ],
                        },
                        "response": {
                            "status": 200,
                            "content": {
                                "text": json.dumps(
                                    {
                                        "id": "987654321098",
                                        "name": "Private Checking",
                                        "onlineBalance": 99999.99,
                                    }
                                )
                            },
                        },
                    },
                    {
                        "request": {
                            "method": "GET",
                            "url": "https://analytics.example.com/pixel",
                            "headers": [],
                        },
                        "response": {"status": 204, "content": {"text": ""}},
                    },
                ]
            }
        }
        har_path = self.root / "capture.har"
        har_path.write_text(json.dumps(har), encoding="utf-8")

        summary = inspect_har(har_path)
        serialized = json.dumps(summary)
        self.assertEqual(summary["total_entries"], 2)
        self.assertEqual(summary["matched_entries"], 1)
        self.assertEqual(summary["unique_endpoints"], 1)
        ep = summary["endpoints"][0]
        self.assertEqual(ep["path"], "/accounts/{id}")
        self.assertEqual(ep["query_params"], ["limit"])
        self.assertEqual(ep["notable_headers"], ["qcs-dataset-id"])
        self.assertEqual(ep["response_keys"], ["id", "name", "onlineBalance"])
        # Ensure zero secret or PII values appear in output
        for forbidden in ("super-secret-jwt", "111222333444", "987654321098", "Private Checking", "99999.99"):
            self.assertNotIn(forbidden, serialized)

    def test_write_data_csv_flattens_nested_dicts_without_pandas(self) -> None:
        prefix = str(self.root / "out")
        path = write_data(
            [
                {"id": "1", "meta": {"a": 10}, "tags": ["x", "y"]},
                {"id": "2", "meta": {"b": 20}},
            ],
            "accounts",
            filename_prefix=prefix,
            fmt="csv",
        )
        with path.open("r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["meta.a"], "10")
        self.assertEqual(rows[1]["meta.b"], "20")

    def test_cli_import_and_status_commands(self) -> None:
        session_path = self.root / "session.json"
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(
                [
                    "--session-path",
                    str(session_path),
                    "import-session",
                    "--access-token",
                    "tok-abc",
                    "--refresh-token",
                    "ref-xyz",
                ]
            )
        self.assertEqual(rc, 0)
        self.assertIn("refresh_token=present", buf.getvalue())

        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = main(["--session-path", str(session_path), "status"])
        self.assertEqual(rc2, 0)
        self.assertIn("Refresh token: present", buf2.getvalue())


if __name__ == "__main__":
    unittest.main()
