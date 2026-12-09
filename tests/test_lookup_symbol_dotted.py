# pylint: disable=missing-docstring, import-outside-toplevel, protected-access, redefined-outer-name
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tests/test_lookup_symbol_dotted.py — lookup_symbol with `Class.method` and padded names (#399).
"""
from __future__ import annotations

import textwrap
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

SOURCE = textwrap.dedent(
    """\
    class Flask:
        def make_response(self, rv):
            return rv

        def run(self):
            return None


    class Blueprint:
        def make_response(self, rv):
            return rv


    def make_response(*args):
        return args
    """
)


@pytest.fixture()
def indexer(isolated_cognirepo, tmp_path, monkeypatch):  # pylint: disable=unused-argument
    from data.graph.knowledge_graph import KnowledgeGraph
    from intelligence.indexer.ast_indexer import ASTIndexer
    from intelligence.indexer.language_registry import clear_cache

    clear_cache()
    monkeypatch.chdir(tmp_path)
    (tmp_path / "app.py").write_text(SOURCE, encoding="utf-8")
    idx = ASTIndexer(graph=KnowledgeGraph())
    idx.index_file("app.py", str(tmp_path / "app.py"))
    idx._build_reverse_index()
    return idx


def _lines(locations):
    return sorted(loc["line"] for loc in locations)


def test_a_bare_name_finds_every_definition(indexer):
    assert _lines(indexer.lookup_symbol("make_response")) == [2, 10, 14]


def test_class_dot_method_finds_the_method_of_that_class_only(indexer):
    assert _lines(indexer.lookup_symbol("Flask.make_response")) == [2]
    assert _lines(indexer.lookup_symbol("Blueprint.make_response")) == [10]


def test_a_qualified_class_name_uses_its_last_segment(indexer):
    assert _lines(indexer.lookup_symbol("app.Flask.make_response")) == [2]


@pytest.mark.parametrize("name", [" make_response ", "\tmake_response\n", " Flask.make_response "])
def test_surrounding_whitespace_is_ignored(indexer, name):
    assert indexer.lookup_symbol(name) == indexer.lookup_symbol(name.strip())
    assert indexer.lookup_symbol(name)


@pytest.mark.parametrize(
    "name",
    ["Other.make_response", "Flask.no_such_method", "make_response.Flask", "Flask.", ".make_response", "nope"],
)
def test_an_unknown_name_finds_nothing_rather_than_a_wrong_match(indexer, name):
    assert indexer.lookup_symbol(name) == []


def test_a_method_is_not_found_under_a_class_that_only_sits_in_the_same_file(indexer):
    # `run` is Flask's; Blueprint is in the same file but does not enclose it.
    assert _lines(indexer.lookup_symbol("Flask.run")) == [5]
    assert indexer.lookup_symbol("Blueprint.run") == []


def _mcp_lookup(indexer, tmp_path, name):
    from interface.server import mcp_server

    @contextmanager
    def fake_ctx(_repo_path=None):
        yield str(tmp_path), MagicMock(), indexer

    with patch.object(mcp_server, "_repo_ctx", fake_ctx), \
            patch.object(mcp_server, "_behaviour_record_query", lambda *a, **k: None):
        return mcp_server.lookup_symbol(name, repo_path=str(tmp_path))


@pytest.mark.parametrize("name", ["Flask.make_response", " Flask.make_response ", " make_response "])
def test_mcp_tool_returns_the_definition_with_its_type(indexer, tmp_path, name):
    result = _mcp_lookup(indexer, tmp_path, name)

    assert all("hint" not in entry for entry in result)
    assert {"file": "app.py", "line": 2, "type": "FUNCTION", "repo": "local"} in result or any(
        entry["line"] == 2 and entry["type"] != "UNKNOWN" for entry in result
    )


def test_mcp_tool_still_returns_the_hint_for_an_unknown_dotted_name(indexer, tmp_path):
    result = _mcp_lookup(indexer, tmp_path, "Other.make_response")

    assert len(result) == 1
    assert "hint" in result[0] and "file" not in result[0]
