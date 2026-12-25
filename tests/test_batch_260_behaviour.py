# pylint: disable=missing-docstring, protected-access, import-outside-toplevel
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Usage hits and error patterns (#577, COG-117)."""
from unittest.mock import MagicMock

from data.graph.behaviour_tracker import BehaviourTracker


def _tracker():
    return BehaviourTracker(MagicMock())


def test_concurrent_writers_keep_every_error_pattern():
    first, second = _tracker(), _tracker()     # both loaded before either saved
    first.record_error("ErrA", "a.py")
    second.record_error("ErrB", "b.py")
    second.record_error("ErrA", "b.py")
    first.save()
    second.save()
    second.save()                              # saving again must not count anything twice
    errors = _tracker().data["error_patterns"]
    assert errors["ErrA"]["count"] == 2 and errors["ErrB"]["count"] == 1
    assert sorted(errors["ErrA"]["files"]) == ["a.py", "b.py"]


def test_hot_symbols_are_code_symbols_only():
    tracker = _tracker()
    tracker.data["symbol_weights"] = {"ast": {"hit_count": 9}, "memory": {"hit_count": 5},
                                      "src/a.py::run": {"hit_count": 1}}
    assert [s["symbol_id"] for s in tracker.get_hot_symbols()] == ["src/a.py::run"]


def test_context_pack_section_is_keyed_by_its_symbol(monkeypatch):
    from interface.server import mcp_server
    indexer = MagicMock()
    indexer.index_data = {"files": {"src/a.py": {"symbols": [{"name": "run", "start_line": 4}]}}}
    monkeypatch.setattr(mcp_server, "_get_indexer", lambda: indexer)
    assert mcp_server._section_hit_key({"bucket": "code", "source": "src/a.py:4"}) == "src/a.py::run"
    assert mcp_server._section_hit_key({"bucket": "doc", "source": "src/a.py:4"}) == ""
    assert mcp_server._section_hit_key({"bucket": "code", "source": "memory"}) == ""
