"""Offline HAR sanitizer and endpoint mapper for Quicken Simplifi traffic.

Parses browser DevTools ``.har`` exports locally to summarize API routes,
query parameter names, response top-level keys, and custom headers on
``services.quicken.com`` while stripping all tokens, cookies, emails,
numeric IDs, and financial values.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

DEFAULT_HOST_FILTER = "services.quicken.com"
_NUMERIC_SEGMENT_RE = re.compile(r"/\d{4,}(?=/|$)")
_UUID_SEGMENT_RE = re.compile(
    r"/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?=/|$)",
    re.IGNORECASE,
)
_SAFE_HEADERS = frozenset(
    {
        "accept",
        "content-type",
        "origin",
        "qcs-dataset-id",
        "x-requested-with",
    }
)


def normalize_path(path: str) -> str:
    """Replace long numeric IDs and UUIDs in URL paths with generic placeholders."""
    normalized = _UUID_SEGMENT_RE.sub("/{uuid}", path)
    normalized = _NUMERIC_SEGMENT_RE.sub("/{id}", normalized)
    return normalized


def inspect_har(
    har_path: Path | str,
    *,
    host_filter: str = DEFAULT_HOST_FILTER,
) -> dict[str, Any]:
    """Summarize unique API endpoints from a browser HAR file without leaking PII."""
    raw = json.loads(Path(har_path).read_text(encoding="utf-8"))
    entries = (raw.get("log") or {}).get("entries") or []

    endpoints: dict[str, dict[str, Any]] = {}
    matched_entries = 0

    for entry in entries:
        request = entry.get("request") or {}
        response = entry.get("response") or {}
        url = str(request.get("url") or "")
        parsed = urlparse(url)
        if host_filter and host_filter not in (parsed.netloc or ""):
            continue

        matched_entries += 1
        method = str(request.get("method") or "GET").upper()
        norm_path = normalize_path(parsed.path or "/")
        key = f"{method} {norm_path}"

        query_keys = sorted(parse_qs(parsed.query).keys())
        header_names = sorted(
            {
                str(h.get("name") or "").lower()
                for h in (request.get("headers") or [])
                if str(h.get("name") or "").lower() in _SAFE_HEADERS
            }
        )
        status = int(response.get("status") or 0)

        top_keys: list[str] = []
        resource_keys: list[str] = []
        text = ((response.get("content") or {}).get("text")) or ""
        if text:
            try:
                body = json.loads(text)
                if isinstance(body, dict):
                    top_keys = sorted(str(k) for k in body.keys())
                    resources = body.get("resources")
                    if isinstance(resources, list) and resources and isinstance(resources[0], dict):
                        resource_keys = sorted(str(k) for k in resources[0].keys())
            except ValueError:
                pass

        record = endpoints.setdefault(
            key,
            {
                "method": method,
                "path": norm_path,
                "count": 0,
                "statuses": set(),
                "query_params": set(),
                "notable_headers": set(),
                "response_keys": set(),
                "resource_item_keys": set(),
            },
        )
        record["count"] += 1
        record["statuses"].add(status)
        record["query_params"].update(query_keys)
        record["notable_headers"].update(header_names)
        record["response_keys"].update(top_keys)
        record["resource_item_keys"].update(resource_keys)

    serialized = [
        {
            "method": rec["method"],
            "path": rec["path"],
            "count": rec["count"],
            "statuses": sorted(rec["statuses"]),
            "query_params": sorted(rec["query_params"]),
            "notable_headers": sorted(rec["notable_headers"]),
            "response_keys": sorted(rec["response_keys"]),
            "resource_item_keys": sorted(rec["resource_item_keys"]),
        }
        for _, rec in sorted(endpoints.items())
    ]

    return {
        "host_filter": host_filter,
        "total_entries": len(entries),
        "matched_entries": matched_entries,
        "unique_endpoints": len(serialized),
        "endpoints": serialized,
    }
