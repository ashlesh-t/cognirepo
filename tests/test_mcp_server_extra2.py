# pylint: disable=missing-docstring, import-outside-toplevel, broad-exception-caught
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
"""tests/test_mcp_server_extra2.py — Extra server/mcp_server.py coverage."""
from __future__ import annotations

import json
import os
from unittest.mock import MagicMock, patch

import pytest


# ── _evict_singletons ─────────────────────────────────────────────────────────

def test_evict_singletons_no_crash():
    from interface.server.mcp_server import _evict_singletons
    _evict_singletons()  # first call: nothing to evict


def test_evict_singletons_with_graph():
    import interface.server.mcp_server as ms
    # Set fake singletons then evict
    with ms._SINGLETON_LOCK:
        ms._GRAPH = MagicMock()
        ms._INDEXER = MagicMock()
    ms._evict_singletons()
    assert ms._GRAPH is None
    assert ms._INDEXER is None


# ── _behaviour_enabled ────────────────────────────────────────────────────────

def test_behaviour_enabled_no_config():
    from interface.server.mcp_server import _behaviour_enabled
    with patch("core.config.paths.get_path", side_effect=FileNotFoundError("no config")):
        result = _behaviour_enabled()
    assert result is False


def test_behaviour_enabled_true(tmp_path):
    from interface.server.mcp_server import _behaviour_enabled
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"behaviour_tracking": True}))
    with patch("core.config.paths.get_path", return_value=str(cfg)):
        result = _behaviour_enabled()
    assert result is True


# ── retrieve_memory with include_org ──────────────────────────────────────────

def test_retrieve_memory_include_org_false():
    from interface.server.mcp_server import retrieve_memory
    result = retrieve_memory("test query", include_org=False)
    assert isinstance(result, list)


def test_retrieve_memory_include_org_true():
    from interface.server.mcp_server import retrieve_memory
    with patch("intelligence.retrieval.cross_repo.CrossRepoRouter") as mock_router_cls:
        mock_router = MagicMock()
        mock_router.query_org_memories.return_value = []
        mock_router_cls.return_value = mock_router
        result = retrieve_memory("test query", include_org=True, top_k=3)
    assert isinstance(result, list)


# ── org_search ────────────────────────────────────────────────────────────────

def test_org_search_returns_list():
    from interface.server.mcp_server import org_search
    with patch("intelligence.retrieval.cross_repo.CrossRepoRouter") as mock_router_cls:
        mock_router = MagicMock()
        mock_router.query_org_memories.return_value = []
        mock_router_cls.return_value = mock_router
        result = org_search("test query")
    assert isinstance(result, list)


# ── lookup_symbol ──────────────────────────────────────────────────────────────

def test_lookup_symbol_returns_list():
    from interface.server.mcp_server import lookup_symbol
    result = lookup_symbol("hybrid_retrieve")
    assert isinstance(result, list)


def test_lookup_symbol_unknown():
    from interface.server.mcp_server import lookup_symbol
    result = lookup_symbol("nonexistent_function_xyz_abc_123")
    assert isinstance(result, list)


def test_unsupported_language_hint_detects_scala_and_c(tmp_path):
    from interface.server.mcp_server import _unsupported_language_hint

    (tmp_path / "KafkaServer.scala").write_text("class KafkaServer {}", encoding="utf-8")
    (tmp_path / "sleep.c").write_text("void schedule_timeout() {}", encoding="utf-8")
    hint = _unsupported_language_hint(str(tmp_path))
    assert hint is not None
    assert "Scala" in hint
    assert "C" in hint
    assert "not indexed" in hint


def test_unsupported_language_hint_returns_none_for_supported_repo(tmp_path):
    from interface.server.mcp_server import _unsupported_language_hint

    (tmp_path / "app.py").write_text("def hello(): pass\n", encoding="utf-8")
    assert _unsupported_language_hint(str(tmp_path)) is None


def test_lookup_symbol_returns_hint_for_scala_and_c_repo(tmp_path):
    from contextlib import contextmanager
    from interface.server import mcp_server

    mcp_server._unsupported_hint_cache.clear()
    (tmp_path / "KafkaServer.scala").write_text("class KafkaServer {}", encoding="utf-8")
    (tmp_path / "sleep.c").write_text("void schedule_timeout() {}", encoding="utf-8")

    mock_idx = MagicMock()
    mock_idx.lookup_symbol.return_value = []
    mock_g = MagicMock()
    mock_g.node_count.return_value = 0

    @contextmanager
    def _fake_ctx(_repo_path=None):
        yield str(tmp_path), mock_g, mock_idx

    with patch.object(mcp_server, "_repo_ctx", _fake_ctx):
        result = mcp_server.lookup_symbol("KafkaServer", repo_path=str(tmp_path))

    assert len(result) == 1
    assert "hint" in result[0]
    assert "Scala" in result[0]["hint"]
    assert "C" in result[0]["hint"]


def test_lookup_symbol_miss_in_python_repo_with_stray_sql_names_no_language(tmp_path):
    from contextlib import contextmanager
    from interface.server import mcp_server

    mcp_server._unsupported_hint_cache.clear()
    (tmp_path / "app.py").write_text("def hello(): pass\n", encoding="utf-8")
    (tmp_path / "schema.sql").write_text("SELECT 1;\n", encoding="utf-8")

    mock_idx = MagicMock()
    mock_idx.lookup_symbol.return_value = []
    mock_g = MagicMock()
    mock_g.node_count.return_value = 1

    @contextmanager
    def _fake_ctx(_repo_path=None):
        yield str(tmp_path), mock_g, mock_idx

    with patch.object(mcp_server, "_repo_ctx", _fake_ctx):
        result = mcp_server.lookup_symbol("missing_symbol", repo_path=str(tmp_path))

    assert [set(r) for r in result] == [{"hint"}]
    assert "cognirepo index-repo " in result[0]["hint"]
    assert "not indexed" not in result[0]["hint"]


def test_lookup_symbol_miss_in_supported_repo_says_to_reindex(tmp_path):
    from contextlib import contextmanager
    from interface.server import mcp_server

    mcp_server._unsupported_hint_cache.clear()
    for i in range(5):
        (tmp_path / f"mod_{i}.py").write_text(f"def fn_{i}(): pass\n", encoding="utf-8")
    (tmp_path / "stray.c").write_text("void stray() {}", encoding="utf-8")

    mock_idx = MagicMock()
    mock_idx.lookup_symbol.return_value = []
    mock_g = MagicMock()
    mock_g.node_count.return_value = 5

    @contextmanager
    def _fake_ctx(_repo_path=None):
        yield str(tmp_path), mock_g, mock_idx

    with patch.object(mcp_server, "_repo_ctx", _fake_ctx):
        result = mcp_server.lookup_symbol("missing_symbol", repo_path=str(tmp_path))

    assert [set(r) for r in result] == [{"hint"}]
    assert "cognirepo index-repo " in result[0]["hint"]
    assert "not indexed" not in result[0]["hint"]


def test_lookup_symbol_miss_without_repo_path_names_unsupported_language(tmp_path, monkeypatch):
    """Agents normally omit repo_path; the server's own repo must still be checked."""
    from interface.server import mcp_server

    mcp_server._unsupported_hint_cache.clear()
    (tmp_path / ".cognirepo").mkdir(exist_ok=True)
    (tmp_path / "KafkaServer.scala").write_text("class KafkaServer {}", encoding="utf-8")
    monkeypatch.setattr("core.config.paths.get_cognirepo_dir", lambda: str(tmp_path / ".cognirepo"))
    monkeypatch.setattr(mcp_server, "_get_indexer", lambda: MagicMock(index_data={"files": {}}))

    result = mcp_server.lookup_symbol("KafkaServer")

    assert len(result) == 1
    assert "cognirepo index-repo ." in result[0]["hint"]
    assert "Scala is not indexed" in result[0]["hint"]


def test_lookup_symbol_on_never_indexed_repo_says_the_index_is_empty(monkeypatch):
    """"Not found" must not be the answer when there was nothing to search."""
    from interface.server import mcp_server

    monkeypatch.setattr(mcp_server, "_get_indexer", lambda: MagicMock(index_data={"files": {}}))

    hint = mcp_server.lookup_symbol("old_committed_fn")[0]["hint"]

    assert "index is empty" in hint
    assert "cannot tell whether 'old_committed_fn' exists" in hint
    assert "No definition found" not in hint


def test_lookup_symbol_finds_symbols_when_the_graph_is_empty(monkeypatch):
    """--no-graph leaves the graph empty but the AST index complete."""
    from interface.server import mcp_server

    idx = MagicMock(index_data={"files": {"a.py": {"symbols": [{"name": "fn", "start_line": 1, "type": "FUNCTION"}]}}})
    idx.lookup_symbol.return_value = [{"file": "a.py", "line": 1}]
    monkeypatch.setattr(mcp_server, "_get_indexer", lambda: idx)
    monkeypatch.setattr(mcp_server, "_graph_is_empty", lambda: True)

    assert mcp_server.lookup_symbol("fn") == [{"file": "a.py", "line": 1, "type": "FUNCTION", "repo": "local"}]


def test_lookup_symbol_miss_on_other_repo_does_not_bind_the_server_graph(tmp_path, monkeypatch):
    """Behaviour tracking must not build the graph singleton while pointed at repo_path."""
    from core.config import paths, repo_registry
    from interface.server import mcp_server

    paths.set_global_dir(str(tmp_path / ".cognirepo-global"))
    other = tmp_path / "other repo"
    (other / ".cognirepo").mkdir(parents=True)
    (other / ".cognirepo" / "config.json").write_text('{"behaviour_tracking": true}', encoding="utf-8")
    repo_registry.register_repo(str(other))
    monkeypatch.setattr(mcp_server, "_GRAPH", None)

    hint = mcp_server.lookup_symbol("far_fn", repo_path=str(other))[0]["hint"]

    graph = mcp_server._GRAPH
    assert graph is None or str(other) not in str(graph._disk_path)
    assert f"cognirepo index-repo '{other}'" in hint


def test_server_repo_root_is_none_for_the_global_store(tmp_path, monkeypatch):
    """~/.cognirepo is not a repo; a miss must not walk the whole home directory."""
    from core.config import paths
    from interface.server import mcp_server

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(paths, "get_cognirepo_dir", lambda: str(tmp_path / ".cognirepo"))

    assert mcp_server._server_repo_root() is None


def test_result_count_ignores_miss_hints():
    """Session history must not report a miss as "1 results"."""
    from interface.server.mcp_server import _result_count

    assert _result_count([{"hint": "No definition found"}]) == 0
    assert _result_count([{"file": "a.py", "line": 1}]) == 1


# ── who_calls ─────────────────────────────────────────────────────────────────

def test_who_calls_returns_dict():
    from interface.server.mcp_server import who_calls
    result = who_calls("hybrid_retrieve")
    assert isinstance(result, dict)
    assert "local_callers" in result or "cross_repo_callers" in result or isinstance(result, dict)


def test_who_calls_unknown_function():
    from interface.server.mcp_server import who_calls
    result = who_calls("nonexistent_function_xyz_123")
    assert isinstance(result, dict)


# ── search_docs ───────────────────────────────────────────────────────────────

def test_search_docs_returns_dict():
    from interface.server.mcp_server import search_docs
    result = search_docs("architecture overview")
    assert isinstance(result, dict) or isinstance(result, list)


# ── architecture_overview ─────────────────────────────────────────────────────

def test_architecture_overview_no_summaries(tmp_path):
    from interface.server.mcp_server import architecture_overview
    with patch("core.config.paths.get_path", return_value=str(tmp_path / "nonexistent.json")):
        result = architecture_overview(scope="root")
    assert isinstance(result, str)
    assert "not found" in result.lower() or "summarize" in result.lower()


def test_architecture_overview_root(tmp_path):
    from interface.server.mcp_server import architecture_overview
    summaries = {"repo": "This is a cognitive infrastructure repo."}
    summary_path = tmp_path / "summaries.json"
    summary_path.write_text(json.dumps(summaries))
    with patch("core.config.paths.get_path", return_value=str(summary_path)):
        result = architecture_overview(scope="root")
    assert "cognitive" in result


@pytest.mark.parametrize("scope", ["", "   ", " root "])
def test_architecture_overview_blank_scope_is_root(tmp_path, scope):
    from interface.server.mcp_server import architecture_overview
    summaries = {"repo": "This is a cognitive infrastructure repo."}
    summary_path = tmp_path / "summaries.json"
    summary_path.write_text(json.dumps(summaries))
    with patch("core.config.paths.get_path", return_value=str(summary_path)):
        result = architecture_overview(scope=scope)
    assert "cognitive" in result


def test_architecture_overview_unknown_scope(tmp_path):
    from interface.server.mcp_server import architecture_overview
    summaries = {"repo": "test", "directories": {}, "files": {}}
    summary_path = tmp_path / "summaries.json"
    summary_path.write_text(json.dumps(summaries))
    with patch("core.config.paths.get_path", return_value=str(summary_path)):
        result = architecture_overview(scope="nonexistent_scope")
    assert "No summary found" in result


# ── episodic_search ───────────────────────────────────────────────────────────

def test_episodic_search_returns_list():
    from interface.server.mcp_server import episodic_search
    result = episodic_search("authentication bug")
    assert isinstance(result, list)


# ── list_org_context with data ────────────────────────────────────────────────

def test_list_org_context_with_orgs():
    from interface.server.mcp_server import list_org_context
    with patch("core.config.orgs.list_orgs", return_value={"myorg": {"repos": ["/path/to/repo"]}}):
        result = list_org_context()
    assert isinstance(result, dict)


# ── _auto_store_hook ──────────────────────────────────────────────────────────

def test_auto_store_hook_no_crash():
    from interface.server.mcp_server import _auto_store_hook
    _auto_store_hook("context_pack", {"status": "ok", "sections": []})


def test_auto_store_hook_with_list_result():
    from interface.server.mcp_server import _auto_store_hook
    result = [{"name": "hybrid_retrieve", "file": "retrieval/hybrid.py", "score": 0.9}]
    _auto_store_hook("semantic_search_code", result)


# ── _behaviour_record_query ───────────────────────────────────────────────────

def test_behaviour_record_query_disabled():
    from interface.server.mcp_server import _behaviour_record_query
    with patch("interface.server.mcp_server._behaviour_enabled", return_value=False):
        _behaviour_record_query("test query", {"sections": []})


def test_behaviour_record_query_list_result():
    from interface.server.mcp_server import _behaviour_record_query
    with patch("interface.server.mcp_server._behaviour_enabled", return_value=False):
        _behaviour_record_query("test", [{"name": "fn", "score": 0.9}])
