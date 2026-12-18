# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
#499 — an unreadable ``ast_index.json`` must not make ``graph_stats`` crash.

Non-UTF-8 bytes make ``json.load`` raise ``UnicodeDecodeError``, which escaped ``graph_stats``.
It now reports the rest of the stats, adds an ``index_error`` naming the file and the fix, and
leaves the file byte-for-byte untouched (readers never mutate a store).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os

import pytest

_GARBAGE = b"\xfa\xff\x00\x81garbage\xfe" * 20


def _write_index(raw: bytes) -> str:
    from core.config.paths import get_path
    path = get_path("index/ast_index.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(raw)
    return path


def _sha(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


@pytest.mark.parametrize("raw", [_GARBAGE, b"{not json", b"[1, 2, 3]"],
                         ids=["non-utf8", "malformed-json", "not-an-object"])
def test_unreadable_index_is_reported_not_raised(isolated_cognirepo, raw, caplog):
    from interface.server.mcp_server import graph_stats
    path = _write_index(raw)
    before = _sha(path)

    with caplog.at_level(logging.WARNING, logger="interface.server.mcp_server"):
        result = graph_stats()

    assert "node_count" in result and "edge_count" in result and "integrity" in result
    assert result["last_indexed"] is None
    assert result["stale_reindexing_triggered"] is False
    assert path in result["index_error"]
    assert "cognirepo index-repo ." in result["index_error"]
    assert path in caplog.text
    assert _sha(path) == before


def test_readable_index_has_no_index_error(isolated_cognirepo):
    from interface.server.mcp_server import graph_stats
    _write_index(json.dumps({"indexed_at": "2026-12-17T00:00:00+00:00", "files": {}}).encode())
    result = graph_stats()
    assert "index_error" not in result
    assert result["last_indexed"] == "2026-12-17T00:00:00+00:00"
