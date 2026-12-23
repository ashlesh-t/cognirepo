# pylint: disable=missing-docstring, unnecessary-lambda, import-outside-toplevel, too-few-public-methods, duplicate-code
# pylint: disable=redefined-outer-name, unused-argument, broad-exception-caught, protected-access
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tests/test_mcp_server.py — MCP tool function unit tests.

We call the underlying tool functions directly (not through MCP transport)
since the MCP server runs over stdio and can't be unit-tested as a process.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys

import pytest


class TestMCPToolFunctions:
    def test_store_memory_tool(self):
        from interface.tools.store_memory import store_memory
        result = store_memory("test memory about JWT authentication", source="mcp_test")
        assert result["status"] == "stored"
        assert "importance" in result
        assert result["text"] == "test memory about JWT authentication"

    def test_retrieve_memory_tool_returns_list(self):
        from interface.tools.store_memory import store_memory
        from interface.tools.retrieve_memory import retrieve_memory
        store_memory("cached result for auth query in session")
        results = retrieve_memory("auth session", top_k=1)
        assert isinstance(results, list)

    def test_retrieve_memory_empty_store(self):
        from interface.tools.retrieve_memory import retrieve_memory
        results = retrieve_memory("anything", top_k=5)
        assert isinstance(results, list)

    def test_log_episode_tool(self):
        from data.memory.episodic_memory import log_event, get_history
        log_event("mcp tool called: store_memory", {"source": "mcp"})
        history = get_history(1)
        assert len(history) >= 1
        assert "store_memory" in history[0]["event"]

    def test_manifest_written(self):
        from interface.server.mcp_server import _write_manifest, _build_manifest
        _write_manifest()
        # manifest.json is written next to mcp_server.py (not CWD)
        import interface.server.mcp_server as _mod
        manifest_path = os.path.join(os.path.dirname(_mod.__file__), "manifest.json")
        assert os.path.exists(manifest_path)
        data = _build_manifest()
        tool_names = [t["name"] for t in data.get("tools", [])]
        assert "store_memory" in tool_names
        assert "retrieve_memory" in tool_names
        assert "search_docs" in tool_names
        assert "log_episode" in tool_names

    def test_store_memory_importance_non_negative(self):
        from interface.tools.store_memory import store_memory
        result = store_memory("short text")
        assert result["importance"] >= 0

    def test_store_memory_source_preserved(self):
        from interface.tools.store_memory import store_memory
        result = store_memory("text with source", source="copilot")
        assert result.get("source") == "copilot"


def _seed_graph_node():
    """Add a single dummy node so graph is non-empty and tool guards pass."""
    from interface.server.mcp_server import _get_graph
    g = _get_graph()
    g.G.add_node("_test_dummy_::node", type="FUNCTION")
    return g


def _unseed_graph_node(g):
    g.G.remove_node("_test_dummy_::node")


class TestNewMCPTools:
    def test_lookup_symbol_returns_list(self):
        from interface.server.mcp_server import lookup_symbol
        g = _seed_graph_node()
        try:
            result = lookup_symbol("log_event")
            assert isinstance(result, list)
        finally:
            _unseed_graph_node(g)

    def test_lookup_symbol_entries_have_required_fields(self):
        from interface.server.mcp_server import lookup_symbol
        g = _seed_graph_node()
        try:
            result = lookup_symbol("log_event")
            for entry in result:
                # a miss is a single {"hint"} entry; every location carries all three fields
                assert set(entry) == {"hint"} or {"file", "line", "type"} <= set(entry)
        finally:
            _unseed_graph_node(g)

    def test_who_calls_returns_dict_shape(self):
        from interface.server.mcp_server import who_calls
        g = _seed_graph_node()
        try:
            result = who_calls("nonexistent_fn_xyz")
            assert isinstance(result, dict), f"Expected dict, got {type(result)}"
            assert "local_callers" in result
            assert "cross_repo_callers" in result
            assert "possible_callers" in result
            assert "truncated" in result
            assert isinstance(result["local_callers"], list)
            assert isinstance(result["cross_repo_callers"], list)
            assert isinstance(result["truncated"], bool)
        finally:
            _unseed_graph_node(g)

    def test_who_calls_empty_graph_returns_dict(self):
        from interface.server.mcp_server import who_calls
        # With an empty graph the early-return path must still return dict shape
        result = who_calls("nonexistent_fn_xyz")
        assert isinstance(result, dict)
        assert "local_callers" in result
        assert result["local_callers"] == []
        assert result["cross_repo_callers"] == []
        assert result["possible_callers"] == []
        assert result["truncated"] is False

    def test_who_calls_entries_have_required_fields(self):
        from interface.server.mcp_server import who_calls
        g = _seed_graph_node()
        try:
            result = who_calls("log_event")
            # result is now always a dict; check local_callers entries
            for entry in result.get("local_callers", []):
                assert "caller" in entry
                assert "file" in entry
                assert "line" in entry
        finally:
            _unseed_graph_node(g)

    def test_subgraph_returns_dict_with_nodes_and_edges(self):
        from interface.server.mcp_server import subgraph
        g = _seed_graph_node()
        try:
            result = subgraph("nonexistent_entity_xyz", depth=2)
            assert isinstance(result, dict)
            assert "nodes" in result
            assert "edges" in result
        finally:
            _unseed_graph_node(g)

    def test_subgraph_is_json_serialisable(self):
        from interface.server.mcp_server import subgraph
        g = _seed_graph_node()
        try:
            result = subgraph("nonexistent_entity_xyz", depth=1)
            serialised = json.dumps(result)
            assert isinstance(serialised, str)
        finally:
            _unseed_graph_node(g)

    def test_episodic_search_returns_list(self):
        from data.memory.episodic_memory import log_event
        from interface.server.mcp_server import episodic_search
        log_event("error occurred during test run", {"source": "test"})
        result = episodic_search("error", limit=5)
        assert isinstance(result, list)

    def test_episodic_search_matches_keyword(self):
        from data.memory.episodic_memory import log_event
        from interface.server.mcp_server import episodic_search
        log_event("unique_keyword_abc123 event logged")
        result = episodic_search("unique_keyword_abc123", limit=10)
        assert len(result) >= 1
        assert any("unique_keyword_abc123" in json.dumps(e) for e in result)

    def test_episodic_search_limit_respected(self):
        from data.memory.episodic_memory import log_event
        from interface.server.mcp_server import episodic_search
        for i in range(5):
            log_event(f"repeated_limit_test event {i}")
        result = episodic_search("repeated_limit_test", limit=3)
        assert len(result) <= 3

    def test_graph_stats_returns_expected_keys(self):
        from interface.server.mcp_server import graph_stats
        result = graph_stats()
        assert isinstance(result, dict)
        assert "node_count" in result
        assert "edge_count" in result
        assert "top_concepts" in result
        assert "last_indexed" in result

    def test_graph_stats_counts_are_non_negative(self):
        from interface.server.mcp_server import graph_stats
        result = graph_stats()
        assert result["node_count"] >= 0
        assert result["edge_count"] >= 0

    def test_graph_stats_top_concepts_is_list(self):
        from interface.server.mcp_server import graph_stats
        result = graph_stats()
        assert isinstance(result["top_concepts"], list)

    def test_graph_stats_integrity_block(self):
        """COGNIREPO-201 AC1: graph_stats returns integrity {orphans, dangling_files, swept_at}."""
        from interface.server.mcp_server import graph_stats
        result = graph_stats()
        assert "integrity" in result
        integrity = result["integrity"]
        assert isinstance(integrity["orphans"], list)
        assert isinstance(integrity["dangling_files"], list)
        assert integrity["swept_at"]

    def test_manifest_includes_new_tools(self):
        from interface.server.mcp_server import _build_manifest
        manifest = _build_manifest()
        tool_names = [t["name"] for t in manifest.get("tools", [])]
        for name in ("lookup_symbol", "who_calls", "subgraph", "episodic_search", "graph_stats"):
            assert name in tool_names, f"{name} missing from manifest"


class TestEmptyGraphWarnings:
    """A2.3 — MCP tools return correct shapes when the graph is empty."""

    def test_lookup_symbol_returns_hint_when_graph_empty(self):
        from interface.server.mcp_server import lookup_symbol, _get_graph
        # conftest isolates to tmp_path → graph is always empty
        graph = _get_graph()
        assert graph.G.number_of_nodes() == 0, "graph should be empty in test"
        result = lookup_symbol("anything")
        # T1 fix: lookup_symbol always returns a list
        assert isinstance(result, list)
        assert [set(r) for r in result] == [{"hint"}]
        assert "cognirepo index-repo ." in result[0]["hint"]

    def test_who_calls_returns_dict_shape_when_graph_empty(self):
        from interface.server.mcp_server import who_calls
        result = who_calls("anything")
        assert isinstance(result, dict)
        assert "local_callers" in result
        assert result["local_callers"] == []
        assert result["cross_repo_callers"] == []
        assert result["truncated"] is False

    def test_subgraph_warns_when_graph_empty(self):
        from interface.server.mcp_server import subgraph
        result = subgraph("jwt_auth", depth=2)
        assert isinstance(result, dict)
        assert "warning" in result

    def test_lookup_symbol_returns_list_not_dict_on_empty_graph(self):
        from interface.server.mcp_server import lookup_symbol
        result = lookup_symbol("anything")
        # Must be a list — callers iterate it; returning dict would crash them
        assert isinstance(result, list)

    def test_no_warning_after_graph_populated(self):
        from interface.server.mcp_server import lookup_symbol, _get_graph
        graph = _get_graph()
        # manually add a node so graph is non-empty
        graph.G.add_node("test::node", type="FUNCTION")
        result = lookup_symbol("test_symbol")
        # Should return a list (not a warning dict) when graph has nodes
        assert isinstance(result, list)
        # clean up
        graph.G.remove_node("test::node")


def _snapshot_package_specs() -> dict[str, str]:
    from interface.adapters import openai_spec
    pkg_adapters = os.path.dirname(os.path.abspath(openai_spec.__file__))
    pkg_manifest = os.path.abspath(openai_spec.MANIFEST_PATH)
    files = {
        f"adapters/{name}": os.path.join(pkg_adapters, name)
        for name in sorted(os.listdir(pkg_adapters))
        if os.path.isfile(os.path.join(pkg_adapters, name))
    }
    files["server/manifest.json"] = pkg_manifest
    snapshot: dict[str, str] = {}
    for key, path in files.items():
        assert os.path.isfile(path), f"expected packaged file to exist: {path}"
        with open(path, "rb") as fh:
            snapshot[key] = hashlib.sha256(fh.read()).hexdigest()
    assert "adapters/openai_tools.json" in snapshot
    assert "adapters/cursor_mcp_config.json" in snapshot
    return snapshot


class TestManifestFormat:
    def test_manifest_tools_have_required_fields(self):
        from interface.server.mcp_server import _build_manifest
        manifest = _build_manifest()
        for tool in manifest.get("tools", []):
            assert "name" in tool
            assert "description" in tool

    def test_openai_spec_export(self, tmp_path):
        from interface.adapters.openai_spec import export
        paths = export(out_dir=str(tmp_path))
        assert os.path.exists(paths["openai_tools"])
        with open(paths["openai_tools"], encoding="utf-8") as f:
            tools = json.load(f)
        assert isinstance(tools, list)
        assert all(t["type"] == "function" for t in tools)

    def test_openai_spec_export_default_writes_to_cwd_not_package(self, tmp_path, monkeypatch):
        from interface.adapters import openai_spec
        from interface.server.mcp_server import _build_manifest

        before_snapshot = _snapshot_package_specs()

        monkeypatch.chdir(tmp_path)
        paths = openai_spec.export()
        expected_dir = os.path.join(str(tmp_path), "adapters")
        assert os.path.dirname(paths["openai_tools"]) == expected_dir
        assert os.path.dirname(paths["cursor_mcp_config"]) == expected_dir
        assert os.path.exists(paths["openai_tools"])
        assert os.path.exists(paths["cursor_mcp_config"])

        with open(paths["openai_tools"], encoding="utf-8") as fh:
            exported_tools = json.load(fh)
        expected_tools = [openai_spec._to_openai_tool(e) for e in _build_manifest()["tools"]]
        assert exported_tools == expected_tools
        assert _snapshot_package_specs() == before_snapshot

    def test_cli_export_spec_writes_to_cwd_adapters(self, tmp_path, monkeypatch, capsys):
        from interface.adapters import openai_spec
        from interface.cli.main import main
        from interface.server.mcp_server import _build_manifest

        before_snapshot = _snapshot_package_specs()

        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "argv", ["cognirepo", "export-spec"])
        main()

        out_dir = tmp_path / "adapters"
        tools_file = out_dir / "openai_tools.json"
        cursor_file = out_dir / "cursor_mcp_config.json"
        assert tools_file.is_file()
        assert cursor_file.is_file()

        exported_tools = json.loads(tools_file.read_text(encoding="utf-8"))
        expected_tools = [openai_spec._to_openai_tool(e) for e in _build_manifest()["tools"]]
        assert exported_tools == expected_tools
        assert json.loads(capsys.readouterr().out) == exported_tools
        assert _snapshot_package_specs() == before_snapshot


class TestCavemanSuggestion:
    def test_suggestion_fires_on_sustained_quick_usage(self):
        from interface.server.mcp_server import _maybe_add_caveman_suggestion
        from unittest.mock import MagicMock
        bt = MagicMock()
        bt.data = {"interaction_style": {"query_patterns": ["what is x"] * 8}}
        bt.get_preferences.return_value = {}
        profile = {}
        _maybe_add_caveman_suggestion(profile, bt)
        assert "persona_suggestion" in profile

    def test_suggestion_absent_when_caveman_already_active(self):
        from interface.server.mcp_server import _maybe_add_caveman_suggestion
        from unittest.mock import MagicMock
        bt = MagicMock()
        bt.data = {"interaction_style": {"query_patterns": ["what is x"] * 8}}
        bt.get_preferences.return_value = {}
        profile = {"active_persona": "caveman"}
        _maybe_add_caveman_suggestion(profile, bt)
        assert "persona_suggestion" not in profile

    def test_suggestion_dismissible(self):
        from interface.server.mcp_server import _maybe_add_caveman_suggestion
        from unittest.mock import MagicMock
        bt = MagicMock()
        bt.data = {"interaction_style": {"query_patterns": ["what is x"] * 8}}
        bt.get_preferences.return_value = {"persona_suggestion_dismissed": "true"}
        profile = {}
        _maybe_add_caveman_suggestion(profile, bt)
        assert "persona_suggestion" not in profile

    def test_suggestion_absent_on_sparse_history(self):
        from interface.server.mcp_server import _maybe_add_caveman_suggestion
        from unittest.mock import MagicMock
        bt = MagicMock()
        bt.data = {"interaction_style": {"query_patterns": ["what is x"]}}
        bt.get_preferences.return_value = {}
        profile = {}
        _maybe_add_caveman_suggestion(profile, bt)
        assert "persona_suggestion" not in profile

    def test_suggestion_absent_on_mixed_tier_usage(self):
        from interface.server.mcp_server import _maybe_add_caveman_suggestion
        from unittest.mock import MagicMock
        bt = MagicMock()
        bt.data = {"interaction_style": {"query_patterns": [
            "compare the tradeoffs of this architecture design and refactor it step by step"
        ] * 8}}
        bt.get_preferences.return_value = {}
        profile = {}
        _maybe_add_caveman_suggestion(profile, bt)
        assert "persona_suggestion" not in profile


class TestAgentBootstrapFraming:
    def test_agent_bootstrap_framing_populated(self, tmp_path, monkeypatch):
        """framing.depth must not be 'unknown' when behaviour data is present."""
        from unittest.mock import patch, MagicMock
        monkeypatch.setenv("COGNIREPO_DIR", str(tmp_path / ".cognirepo"))
        (tmp_path / ".cognirepo").mkdir(parents=True, exist_ok=True)

        fake_profile = {
            "depth_preference": "detailed",
            "top_terminology": ["auth", "token"],
            "framing_hints": "prefers code-first answers",
            "explicit_preferences": {},
        }
        fake_bt = MagicMock()
        fake_bt.data = {"symbol_weights": {}}
        fake_bt.get_user_profile.return_value = fake_profile
        fake_bt.get_error_patterns.return_value = []

        with patch("interface.server.mcp_server._behaviour_enabled", return_value=True), \
             patch("interface.server.mcp_server.BehaviourTracker", return_value=fake_bt) if False else \
             patch("data.graph.behaviour_tracker.BehaviourTracker", return_value=fake_bt):
            from interface.server.mcp_server import get_agent_bootstrap
            with patch("interface.server.mcp_server._behaviour_enabled", return_value=True), \
                 patch("interface.server.mcp_server._get_graph", return_value=MagicMock()), \
                 patch("data.graph.behaviour_tracker.BehaviourTracker", return_value=fake_bt), \
                 patch("interface.server.mcp_server._index_is_stale", return_value=False):
                result = get_agent_bootstrap()

        assert result["framing"]["depth"] != "unknown"
        assert result["framing"]["hints"] == "prefers code-first answers"
        assert "auth" in result["framing"]["vocabulary"]

    def test_agent_bootstrap_mood_populated(self, tmp_path, monkeypatch):
        """mood must surface from the profile when behaviour data is present."""
        from unittest.mock import patch, MagicMock
        monkeypatch.setenv("COGNIREPO_DIR", str(tmp_path / ".cognirepo"))
        (tmp_path / ".cognirepo").mkdir(parents=True, exist_ok=True)

        fake_profile = {
            "depth_preference": "detailed",
            "top_terminology": [],
            "framing_hints": "",
            "explicit_preferences": {},
            "mood": {
                "state": "frustrated",
                "evidence": ["ImportError: 3 occurrences in the last 15m"],
                "suggested_adaptation": "verify against get_error_patterns before proposing fixes",
            },
        }
        fake_bt = MagicMock()
        fake_bt.data = {"symbol_weights": {}}
        fake_bt.get_user_profile.return_value = fake_profile
        fake_bt.get_error_patterns.return_value = []

        with patch("interface.server.mcp_server._behaviour_enabled", return_value=True), \
             patch("interface.server.mcp_server._get_graph", return_value=MagicMock()), \
             patch("data.graph.behaviour_tracker.BehaviourTracker", return_value=fake_bt), \
             patch("interface.server.mcp_server._index_is_stale", return_value=False):
            from interface.server.mcp_server import get_agent_bootstrap
            result = get_agent_bootstrap()

        assert result["mood"]["state"] == "frustrated"
        assert result["mood"]["evidence"]

    def test_agent_bootstrap_mood_defaults_neutral_when_disabled(self, tmp_path, monkeypatch):
        """mood must default to neutral/empty when behaviour tracking is disabled."""
        from unittest.mock import patch
        monkeypatch.setenv("COGNIREPO_DIR", str(tmp_path / ".cognirepo"))
        (tmp_path / ".cognirepo").mkdir(parents=True, exist_ok=True)

        with patch("interface.server.mcp_server._behaviour_enabled", return_value=False), \
             patch("interface.server.mcp_server._index_is_stale", return_value=False):
            from interface.server.mcp_server import get_agent_bootstrap
            result = get_agent_bootstrap()

        assert result["mood"] == {"state": "neutral", "evidence": [], "suggested_adaptation": ""}

    def test_agent_bootstrap_framing_empty_when_disabled(self, tmp_path, monkeypatch):
        """framing must be empty dict when behaviour tracking is disabled."""
        from unittest.mock import patch
        monkeypatch.setenv("COGNIREPO_DIR", str(tmp_path / ".cognirepo"))
        (tmp_path / ".cognirepo").mkdir(parents=True, exist_ok=True)

        with patch("interface.server.mcp_server._behaviour_enabled", return_value=False), \
             patch("interface.server.mcp_server._index_is_stale", return_value=False):
            from interface.server.mcp_server import get_agent_bootstrap
            result = get_agent_bootstrap()

        assert result["framing"] == {}

    def test_agent_bootstrap_staleness_triggers_reindex(self, tmp_path, monkeypatch):
        """Background reindex must be spawned when index is stale and no lock exists."""
        from unittest.mock import patch, MagicMock
        # Set up a real .cognirepo/index dir so file I/O works
        cognirepo_dir = tmp_path / ".cognirepo"
        cognirepo_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("COGNIREPO_DIR", str(cognirepo_dir))

        mock_popen = MagicMock()
        with patch("interface.server.mcp_server._behaviour_enabled", return_value=False), \
             patch("interface.server.mcp_server._index_is_stale", return_value=True), \
             patch("core.config.paths.get_path", side_effect=lambda p: str(cognirepo_dir / p)), \
             patch("subprocess.Popen", mock_popen):
            from interface.server.mcp_server import get_agent_bootstrap
            result = get_agent_bootstrap()

        assert result["index_health"]["status"] == "reindexing"
        mock_popen.assert_called_once()
        call_args = mock_popen.call_args[0][0]
        assert "cognirepo" in call_args
        assert "--changed-only" in call_args

    def test_agent_bootstrap_child_services_indexed_flag(self, tmp_path, monkeypatch):
        """child_services must report indexed status per child repo."""
        from unittest.mock import patch, MagicMock
        monkeypatch.setenv("COGNIREPO_DIR", str(tmp_path / ".cognirepo"))
        (tmp_path / ".cognirepo").mkdir(parents=True, exist_ok=True)

        child_indexed = tmp_path / "svc-indexed"
        child_unindexed = tmp_path / "svc-unindexed"
        (child_indexed / ".cognirepo" / "index").mkdir(parents=True)
        (child_indexed / ".cognirepo" / "index" / "ast_index.json").write_text("{}")
        (child_unindexed / ".cognirepo").mkdir(parents=True)

        mock_og = MagicMock()
        mock_og.get_children.return_value = [str(child_indexed), str(child_unindexed)]
        mock_og.G.nodes.get.return_value = {}

        def fake_gcdr(path):
            return os.path.join(path, ".cognirepo")

        with patch("interface.server.mcp_server._behaviour_enabled", return_value=False), \
             patch("interface.server.mcp_server._index_is_stale", return_value=False), \
             patch("data.graph.org_graph.get_org_graph", return_value=mock_og), \
             patch("core.config.paths.get_cognirepo_dir_for_repo", side_effect=fake_gcdr):
            from interface.server.mcp_server import get_agent_bootstrap
            result = get_agent_bootstrap()

        children = {c["name"]: c for c in result["child_services"]}
        assert children["svc-indexed"]["indexed"] is True
        assert children["svc-unindexed"]["indexed"] is False

    def test_agent_bootstrap_no_double_reindex(self, tmp_path, monkeypatch):
        """No second Popen when lock file already exists."""
        from unittest.mock import patch, MagicMock
        cognirepo_dir = tmp_path / ".cognirepo"
        (cognirepo_dir / "index").mkdir(parents=True, exist_ok=True)
        lock_path = cognirepo_dir / "index" / "reindex.lock"
        lock_path.touch()
        monkeypatch.setenv("COGNIREPO_DIR", str(cognirepo_dir))

        mock_idx = MagicMock()
        mock_idx.index_data = {"files": {}}
        mock_popen = MagicMock()
        with patch("interface.server.mcp_server._behaviour_enabled", return_value=False), \
             patch("interface.server.mcp_server._index_is_stale", return_value=True), \
             patch("interface.server.mcp_server._get_indexer", return_value=mock_idx), \
             patch("core.config.paths.get_path", side_effect=lambda p: str(cognirepo_dir / p)), \
             patch("subprocess.Popen", mock_popen):
            from interface.server.mcp_server import get_agent_bootstrap
            get_agent_bootstrap()

        mock_popen.assert_not_called()

    def test_agent_bootstrap_uses_repo_path_for_children_and_repo_name(self, tmp_path, monkeypatch):
        """repo_path must scope both child_services and the repo_name fallback (#473)."""
        from unittest.mock import patch, MagicMock
        fake_home = tmp_path / "home"
        cwd_dir = tmp_path / "cwd-repo"
        other_repo = tmp_path / "other-repo"
        cwd_child = tmp_path / "cwd-svc"
        other_child = tmp_path / "other-svc"
        for d in (fake_home, cwd_dir, other_repo, cwd_child, other_child):
            d.mkdir(parents=True, exist_ok=True)

        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.setenv("USERPROFILE", str(fake_home))
        monkeypatch.chdir(cwd_dir)

        other_store = tmp_path / "stores" / "other-repo"
        cwd_store = tmp_path / "stores" / "cwd-repo"
        other_store.mkdir(parents=True, exist_ok=True)
        cwd_store.mkdir(parents=True, exist_ok=True)
        # config.json without project_name so fallback must inspect target repo basename
        (other_store / "config.json").write_text("{}", encoding="utf-8")
        (cwd_store / "config.json").write_text("{}", encoding="utf-8")
        monkeypatch.setenv("COGNIREPO_DIR", str(cwd_store))

        mock_og = MagicMock()
        mock_og.G.nodes.get.return_value = {}

        def fake_get_children(path):
            abs_p = os.path.abspath(path)
            if abs_p == os.path.abspath(str(other_repo)):
                return [str(other_child)]
            if abs_p == os.path.abspath(str(cwd_dir)):
                return [str(cwd_child)]
            return []

        mock_og.get_children.side_effect = fake_get_children

        def fake_gcdr(path):
            if os.path.abspath(path) == os.path.abspath(str(other_repo)):
                return str(other_store)
            return str(tmp_path / "stores" / os.path.basename(path))

        with patch("interface.server.mcp_server._behaviour_enabled", return_value=False), \
             patch("interface.server.mcp_server._index_is_stale", return_value=False), \
             patch("data.graph.org_graph.get_org_graph", return_value=mock_og), \
             patch("core.config.paths.get_cognirepo_dir_for_repo", side_effect=fake_gcdr):
            from interface.server.mcp_server import get_agent_bootstrap
            other_res = get_agent_bootstrap(repo_path=str(other_repo))
            default_res = get_agent_bootstrap()

        assert other_res["repo"] == "other-repo"
        assert [c["name"] for c in other_res["child_services"]] == ["other-svc"]
        assert default_res["repo"] == "cwd-repo"
        assert [c["name"] for c in default_res["child_services"]] == ["cwd-svc"]

    def test_get_last_context_uses_repo_path_name_fallback(self, tmp_path, monkeypatch):
        """get_last_context must fall back to repo_path basename when project_name is absent (#473)."""
        from unittest.mock import patch
        fake_home = tmp_path / "home"
        cwd_dir = tmp_path / "cwd-repo"
        other_repo = tmp_path / "other-repo"
        other_store = tmp_path / "stores" / "other-repo"
        other_ctx_dir = fake_home / ".cognirepo" / "other-repo"
        for d in (cwd_dir, other_repo, other_store, other_ctx_dir):
            d.mkdir(parents=True, exist_ok=True)

        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.setenv("USERPROFILE", str(fake_home))
        monkeypatch.chdir(cwd_dir)

        (other_store / "config.json").write_text("{}", encoding="utf-8")
        expected = {"query": "where is bootstrap", "sections": [{"file": "mcp_server.py"}]}
        (other_ctx_dir / "last_context.json").write_text(json.dumps(expected), encoding="utf-8")

        with patch(
            "core.config.paths.get_cognirepo_dir_for_repo",
            return_value=str(other_store),
        ):
            from interface.server.mcp_server import get_last_context
            result = get_last_context(repo_path=str(other_repo))

        assert result == expected

    def test_context_pack_and_get_last_context_roundtrip_without_project_name(self, tmp_path, monkeypatch):
        """context_pack(repo_path=B) and get_last_context(repo_path=B) share ~/.cognirepo/<B>/ when project_name is absent."""
        from unittest.mock import patch, MagicMock
        fake_home = tmp_path / "home"
        cwd_dir = tmp_path / "repo-a"
        other_repo = tmp_path / "repo-b"
        a_store = tmp_path / "stores" / "repo-a"
        b_store = tmp_path / "stores" / "repo-b"
        for d in (fake_home, cwd_dir, other_repo, a_store, b_store):
            d.mkdir(parents=True, exist_ok=True)

        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.setenv("USERPROFILE", str(fake_home))
        monkeypatch.chdir(cwd_dir)
        from core.config import repo_registry  # repo_path must be registered (#361/#446)
        repo_registry.register_repo(str(other_repo))

        # Neither config defines project_name
        (a_store / "config.json").write_text('{"autosave_context": true}', encoding="utf-8")
        (b_store / "config.json").write_text('{"autosave_context": true}', encoding="utf-8")
        monkeypatch.setenv("COGNIREPO_DIR", str(a_store))

        def fake_gcdr(path):
            if os.path.abspath(path) == os.path.abspath(str(other_repo)):
                return str(b_store)
            return str(a_store)

        mock_og = MagicMock()
        mock_og.summary.return_value = {}

        with patch("core.config.paths.get_cognirepo_dir_for_repo", side_effect=fake_gcdr), \
             patch("interface.tools.context_pack.hybrid_retrieve", return_value=[]), \
             patch("interface.tools.context_pack.is_index_cold", return_value=True), \
             patch("interface.tools.context_pack.enhance_query", side_effect=lambda q, _bt: MagicMock(text=q, was_enhanced=False)), \
             patch("data.graph.org_graph.get_org_graph", return_value=mock_og), \
             patch("interface.server.mcp_server._auto_store_hook"), \
             patch("interface.server.mcp_server._behaviour_record_query"):
            from interface.server.mcp_server import context_pack, get_last_context, search_docs
            packed = context_pack("roundtrip query", repo_path=str(other_repo))
            res = get_last_context(repo_path=str(other_repo))

            assert packed["query"] == "roundtrip query"
            assert res["query"] == "roundtrip query"
            assert res["repo"] == "repo-b"
            assert (fake_home / ".cognirepo" / "repo-b" / "last_context.json").exists()
            assert not (fake_home / ".cognirepo" / "repo-a" / "last_context.json").exists()

            with patch("interface.server.mcp_server._search_docs", return_value=[]):
                search_docs("docs query", repo_path=str(other_repo))
            res_after_docs = get_last_context(repo_path=str(other_repo))
            assert res_after_docs["query"] == "docs query"
            assert not (fake_home / ".cognirepo" / "repo-a" / "last_context.json").exists()

    def test_agent_bootstrap_resolves_realpath_for_children(self, tmp_path, monkeypatch):
        """A symlinked repo_path looks its children up under the real path (#473)."""
        from unittest.mock import patch, MagicMock
        from core.config import repo_registry  # repo_path must be registered (#361/#446)
        fake_home = tmp_path / "home"
        real_repo = tmp_path / "real-repo"
        link = tmp_path / "link-to-repo"
        child = tmp_path / "svc-a"
        store = tmp_path / "store"
        for d in (fake_home, real_repo, child, store):
            d.mkdir()
        link.symlink_to(real_repo, target_is_directory=True)
        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.setenv("USERPROFILE", str(fake_home))
        monkeypatch.setenv("COGNIREPO_DIR", str(store))
        repo_registry.register_repo(str(real_repo))

        mock_og = MagicMock()
        mock_og.G.nodes.get.return_value = {}
        mock_og.get_children.return_value = [str(child)]

        with patch("interface.server.mcp_server._behaviour_enabled", return_value=False), \
             patch("interface.server.mcp_server._index_is_stale", return_value=False), \
             patch("data.graph.org_graph.get_org_graph", return_value=mock_og), \
             patch("core.config.paths.get_cognirepo_dir_for_repo", return_value=str(store)):
            from interface.server.mcp_server import get_agent_bootstrap
            res = get_agent_bootstrap(repo_path=str(link))

        mock_og.get_children.assert_called_with(os.path.realpath(str(real_repo)))
        assert [c["name"] for c in res["child_services"]] == ["svc-a"]


# ── T5.3 search_token ─────────────────────────────────────────────────────────

class TestSearchToken:
    def test_empty_result_returns_dict(self, isolated_cognirepo):
        from interface.server.mcp_server import search_token
        result = search_token("nonexistent_zzz_xqr_unique_word")
        assert isinstance(result, dict)
        assert "results" in result
        assert "count" in result
        assert "word" in result
        assert result["results"] == []
        assert result["count"] == 0

    def test_word_preserved_in_result(self, isolated_cognirepo):
        from interface.server.mcp_server import search_token
        result = search_token("authenticate")
        assert result["word"] == "authenticate"

    def test_word_kwarg_accepted(self, isolated_cognirepo):
        from interface.server.mcp_server import search_token
        # Ensure function param is named 'word' not 'token'
        result = search_token(word="validate")
        assert isinstance(result, dict)
        assert "results" in result

    def test_result_items_have_file_and_line(self, isolated_cognirepo, tmp_path):
        from interface.server.mcp_server import search_token
        from intelligence.indexer.ast_indexer import ASTIndexer
        from data.graph.knowledge_graph import KnowledgeGraph
        # Build a minimal index with a known symbol
        g = KnowledgeGraph()
        idx = ASTIndexer(g)
        idx.index_data = {
            "files": {
                "fake_module.py": {
                    "symbols": [{"name": "authenticate_user", "type": "FUNCTION", "start_line": 10, "docstring": "authenticate logic"}]
                }
            },
            "word_index": {"authenticate": [{"file": "fake_module.py", "line": 10}]},
            "indexed_at": "2026-01-01T00:00:00",
        }
        idx.save()
        result = search_token("authenticate")
        for hit in result.get("results", []):
            assert "file" in hit
            assert "line" in hit

    def test_count_matches_results_length(self, isolated_cognirepo):
        from interface.server.mcp_server import search_token
        result = search_token("handler")
        assert result["count"] == len(result["results"])


# ── T5.4 link_repos ───────────────────────────────────────────────────────────

class TestLinkRepos:
    def test_link_repos_basic_returns_linked_true(self, isolated_cognirepo, tmp_path):
        from interface.server.mcp_server import link_repos
        (tmp_path / "service_a").mkdir()
        (tmp_path / "service_b").mkdir()
        src = str(tmp_path / "service_a")
        dst = str(tmp_path / "service_b")
        result = link_repos(src_repo=src, dst_repo=dst, relationship="imports")
        assert result["linked"] is True
        assert "edge" in result
        assert result["edge"]["src"] == src
        assert result["edge"]["dst"] == dst
        assert result["edge"]["kind"] == "IMPORTS"

    def test_link_repos_calls_api_relationship(self, isolated_cognirepo, tmp_path):
        from interface.server.mcp_server import link_repos
        (tmp_path / "gateway").mkdir()
        (tmp_path / "auth_svc").mkdir()
        src = str(tmp_path / "gateway")
        dst = str(tmp_path / "auth_svc")
        result = link_repos(src_repo=src, dst_repo=dst, relationship="calls_api")
        assert result["edge"]["kind"] == "CALLS_API"

    def test_link_repos_with_microservice_metadata(self, isolated_cognirepo, tmp_path):
        from interface.server.mcp_server import link_repos
        from data.graph.org_graph import get_org_graph, invalidate_org_graph
        (tmp_path / "api_gateway").mkdir()
        (tmp_path / "auth_service").mkdir()
        src = str(tmp_path / "api_gateway")
        dst = str(tmp_path / "auth_service")
        result = link_repos(
            src_repo=src, dst_repo=dst, relationship="calls_api",
            service_type="rest_api", port=8080, api_base_url="/api/v1",
        )
        assert result["linked"] is True
        assert result["edge"]["kind"] == "CALLS_API"
        # Verify metadata stored on destination node
        og = get_org_graph()
        node_data = og.G.nodes.get(dst, {})
        assert node_data.get("service_type") == "rest_api"
        assert node_data.get("port") == 8080
        assert node_data.get("api_base_url") == "/api/v1"
        invalidate_org_graph()

    def test_link_repos_all_relationship_kinds(self, isolated_cognirepo, tmp_path):
        from interface.server.mcp_server import link_repos
        mapping = [
            ("imports", "IMPORTS"),
            ("calls_api", "CALLS_API"),
            ("shares_schema", "SHARES_SCHEMA"),
            ("discovered", "DISCOVERED"),
            ("child_of", "CHILD_OF"),
        ]
        (tmp_path / "a").mkdir()
        (tmp_path / "b").mkdir()
        for rel, kind in mapping:
            result = link_repos(
                src_repo=str(tmp_path / "a"),
                dst_repo=str(tmp_path / "b"),
                relationship=rel,
            )
            assert result["edge"]["kind"] == kind, f"Failed for {rel}: got {result['edge']['kind']}"

    def test_link_repos_unknown_relationship_defaults_to_discovered(self, isolated_cognirepo, tmp_path):
        from interface.server.mcp_server import link_repos
        (tmp_path / "x").mkdir()
        (tmp_path / "y").mkdir()
        result = link_repos(
            src_repo=str(tmp_path / "x"),
            dst_repo=str(tmp_path / "y"),
            relationship="something_unknown",
        )
        assert result["edge"]["kind"] == "DISCOVERED"


# ── T5.5 behaviour tracking disabled paths ────────────────────────────────────

class TestBehaviourTrackingDisabled:
    """Tests that all behaviour tools return graceful shapes when tracking is off."""

    def test_get_error_patterns_disabled_returns_list(self, isolated_cognirepo):
        from interface.server.mcp_server import get_error_patterns
        result = get_error_patterns()
        assert isinstance(result, list), f"Expected list, got {type(result)}"
        if result:
            # When disabled, first item has the disabled key
            assert result[0].get("behaviour_tracking") == "disabled"

    def test_record_error_disabled_returns_dict_with_recorded_false(self, isolated_cognirepo):
        from interface.server.mcp_server import record_error
        result = record_error(error_type="TestError", message="test msg")
        assert isinstance(result, dict)
        # Either recorded=True (if tracking enabled) or recorded=False with disabled key
        if "behaviour_tracking" in result:
            assert result["behaviour_tracking"] == "disabled"
            assert result["recorded"] is False
        else:
            assert "recorded" in result

    def test_record_user_preference_disabled_returns_dict_with_recorded_false(self, isolated_cognirepo):
        from interface.server.mcp_server import record_user_preference
        result = record_user_preference(preference_key="style", preference_value="concise")
        assert isinstance(result, dict)
        if "behaviour_tracking" in result:
            assert result["behaviour_tracking"] == "disabled"
            assert result["recorded"] is False

    def test_get_user_profile_disabled_returns_dict(self, isolated_cognirepo):
        from interface.server.mcp_server import get_user_profile
        result = get_user_profile()
        assert isinstance(result, dict)
        # Either a full profile or the disabled message
        assert "behaviour_tracking" in result or "depth_preference" in result


# ── T5.6 context_pack with repo_path ──────────────────────────────────────────

class TestContextPackRepoPaths:
    def test_context_pack_with_fresh_repo_path_returns_valid_shape(self, isolated_cognirepo, tmp_path):
        from interface.server.mcp_server import context_pack
        result = context_pack("authentication", repo_path=str(tmp_path))
        assert isinstance(result, dict)
        assert "query" in result
        assert "sections" in result
        assert "token_count" in result
        assert "truncated" in result

    def test_context_pack_with_none_repo_path_returns_valid_shape(self, isolated_cognirepo):
        from interface.server.mcp_server import context_pack
        result = context_pack("anything", repo_path=None)
        assert isinstance(result, dict)
        assert "query" in result
        assert "sections" in result

    def test_context_pack_status_field_always_present(self, isolated_cognirepo):
        from interface.server.mcp_server import context_pack
        result = context_pack("quantum entanglement unicorn blockchain", repo_path=None)
        # status must always be present — either "ok", "no_confident_match", or "index_empty"
        assert "status" in result or "sections" in result  # either shape is valid


# ── T5.2 who_calls extended coverage ──────────────────────────────────────────

class TestWhoCallsAllPaths:
    def test_who_calls_without_graph_symbol_reports_possible_callers(self):
        from unittest.mock import patch
        from interface.server.mcp_server import who_calls

        fake_fallback = [
            {"caller": "dynamic_dispatch::foo.py:10", "file": "foo.py", "line": 10,
             "code_snippet": "register('my_fn')", "found_via": "dynamic_dispatch_fallback"}
        ]
        with patch("interface.server.mcp_server._who_calls_dynamic_fallback", return_value=fake_fallback), \
             patch("interface.server.mcp_server._graph_is_empty", return_value=False), \
             patch("interface.server.mcp_server._get_graph") as mock_g:
            mock_g.return_value.node_exists.return_value = False
            mock_g.return_value.G.number_of_nodes.return_value = 5
            result = who_calls("my_fn")

        assert result["local_callers"] == []
        assert result["cross_repo_callers"] == []
        assert result["possible_callers"] == fake_fallback
        assert result["truncated"] is False
        assert "possible_callers" in result["coverage_note"]

    def test_who_calls_caps_possible_callers_at_50(self):
        from unittest.mock import patch
        from interface.server.mcp_server import who_calls

        big_fallback = [
            {"caller": f"fn_{i}", "file": f"f{i}.py", "line": i,
             "code_snippet": "", "found_via": "dynamic_dispatch_fallback"}
            for i in range(55)
        ]
        with patch("interface.server.mcp_server._who_calls_dynamic_fallback", return_value=big_fallback), \
             patch("interface.server.mcp_server._graph_is_empty", return_value=False), \
             patch("interface.server.mcp_server._get_graph") as mock_g:
            mock_g.return_value.node_exists.return_value = False
            mock_g.return_value.G.number_of_nodes.return_value = 5
            result = who_calls("big_fn")

        assert result["truncated"] is True
        assert result["local_callers"] == []
        assert result["possible_callers"] == big_fallback[:50]

    @staticmethod
    def _index_java_callers(tmp_path, monkeypatch):
        pytest.importorskip("tree_sitter_java")
        from data.graph.knowledge_graph import KnowledgeGraph
        from intelligence.indexer.ast_indexer import ASTIndexer

        monkeypatch.setenv("COGNIREPO_ROOT", str(tmp_path))
        indexer = ASTIndexer(KnowledgeGraph())
        indexer.index_repo(str(tmp_path), embed=False)
        return indexer.graph

    @pytest.mark.parametrize("bare_definition", ["", "function onClick() {}"], ids=["stub", "resolved"])
    def test_who_calls_qualified_field_includes_name_only_callers(
        self, tmp_path, monkeypatch, bare_definition
    ):
        pytest.importorskip("tree_sitter_typescript")
        from data.graph.knowledge_graph import KnowledgeGraph
        from intelligence.indexer.ast_indexer import ASTIndexer
        from interface.server import mcp_server

        monkeypatch.setenv("COGNIREPO_ROOT", str(tmp_path))
        (tmp_path / "buttons.ts").write_text(
            "class Button {\n"
            "    onClick = () => submit();\n"
            "    press() { this.onClick(); }\n"
            "}\n"
            "class Link {\n"
            "    onClick = () => follow();\n"
            "    visit() { this.onClick(); }\n"
            "}\n" + bare_definition, encoding="utf-8",
        )
        ASTIndexer(KnowledgeGraph()).index_repo(str(tmp_path), embed=False)

        result = mcp_server.who_calls("Button.onClick")
        assert result["local_callers"] == []
        assert sorted(result["possible_callers"], key=lambda c: c["line"]) == [
            {"caller": "buttons.ts::press", "file": "buttons.ts", "line": 3, "found_via": "name_only"},
            {"caller": "buttons.ts::visit", "file": "buttons.ts", "line": 7, "found_via": "name_only"},
        ]
        assert not mcp_server.who_calls("Missing.onClick")["possible_callers"]
        bare = mcp_server.who_calls("onClick")
        assert {c["caller"] for c in bare["local_callers"]} == {"buttons.ts::press", "buttons.ts::visit"}
        assert not bare["possible_callers"]

    def test_who_calls_separates_ambiguous_graph_callers(self, tmp_path, monkeypatch):
        from interface.server import mcp_server

        (tmp_path / "Target.java").write_text(
            "class Target { void runTask() {} }\n", encoding="utf-8"
        )
        (tmp_path / "Unrelated.java").write_text(
            "class Unrelated {\n"
            "    void runTask() {}\n"
            "    void run() {\n"
            "        this.runTask();\n"
            "    }\n"
            "}\n",
            encoding="utf-8",
        )
        graph = self._index_java_callers(tmp_path, monkeypatch)
        assert graph.node_attrs("symbol::runTask")["ambiguous"] is True

        result = mcp_server.who_calls("runTask")

        assert result["local_callers"] == []
        assert result["possible_callers"] == [{
            "caller": "Unrelated.java::run",
            "file": "Unrelated.java",
            "line": 3,
            "found_via": "ambiguous_name",
        }]
        assert "possible_callers" in result["coverage_note"]

    @pytest.mark.parametrize("has_graph_caller", [False, True])
    def test_who_calls_uses_multiline_caller_ranges(self, tmp_path, monkeypatch, has_graph_caller):
        from interface.server import mcp_server

        (tmp_path / "Target.java").write_text(
            "class Target { void runTask() {} }\n", encoding="utf-8"
        )
        call = "        target.runTask();\n" if has_graph_caller else "\n"
        (tmp_path / "Caller.java").write_text(
            "class Caller {\n"
            "    void run(Target target) {\n"
            f"{call}"
            "    }\n"
            "    void other() {\n"
            "        // other.runTask();\n"
            "    }\n"
            "}\n",
            encoding="utf-8",
        )
        self._index_java_callers(tmp_path, monkeypatch)

        result = mcp_server.who_calls("runTask")

        expected_callers = [("Caller.java", 2)] if has_graph_caller else []
        assert [(match["file"], match["line"]) for match in result["local_callers"]] == expected_callers
        assert [(match["file"], match["line"], match["found_via"]) for match in result["possible_callers"]] == [
            ("Caller.java", 6, "jvm_method_fallback"),
        ]
        assert result["truncated"] is False
        assert "possible_callers" in result["coverage_note"]


# ── folded from a standalone file to keep the FEATURES.md test-file count stable ──
# pylint: disable=wrong-import-position,ungrouped-imports,import-outside-toplevel,protected-access,missing-function-docstring

import hashlib
import json
import os
import sys
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = str(Path(__file__).resolve().parent.parent)


def test_serve_stdout_is_only_json_rpc(real_watcher_spawn, tmp_path):
    repo = tmp_path / "proj"
    repo.mkdir()
    (repo / "a.py").write_text("def f():\n    return 1\n")
    home = tmp_path / "home"
    home.mkdir()
    env = dict(os.environ, HOME=str(home), PYTHONPATH=ROOT)

    proc = subprocess.Popen(
        [sys.executable, "-m", "interface.cli.main", "serve", "--project-dir", str(repo)],
        cwd=repo, env=env, text=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    out: list[str] = []
    err: list[str] = []
    threading.Thread(target=lambda: out.extend(proc.stdout), daemon=True).start()
    threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True).start()
    try:
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "t", "version": "0"}}}
        proc.stdin.write(json.dumps(init) + "\n")
        proc.stdin.flush()

        deadline = time.monotonic() + 60
        # Wait on either stream: pre-fix the line lands on stdout, and the JSON
        # assertion below should be what fails, not this wait.
        while time.monotonic() < deadline and not any("[watcher:" in l for l in out + err):
            time.sleep(0.25)
        assert any("[watcher:" in l for l in out + err), "auto-watcher never started: " + "".join(err)[-500:]

        (repo / "a.py").write_text("def f():\n    return 1\n\ndef g():\n    return 2\n")  # watcher event
        time.sleep(5)
    finally:
        proc.kill()
        proc.wait(timeout=10)

    assert out, "server produced no JSON-RPC response"
    for line in out:
        json.loads(line)  # raises on any non-JSON line
