# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tests/test_dependency_graph.py — unit tests for the dependency_graph tool.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch


def _make_indexer(files: dict) -> MagicMock:
    """Build a mock ASTIndexer with given files dict."""
    from data.graph.knowledge_graph import KnowledgeGraph
    from intelligence.indexer.ast_indexer import ASTIndexer

    ASTIndexer.lookup_symbol.cache_clear()

    # build reverse_index from files
    rev: dict = {}
    for fp, fdata in files.items():
        for sym in fdata.get("symbols", []):
            rev.setdefault(sym["name"], [])
            rev[sym["name"]].append([fp, sym["start_line"]])

    kg = MagicMock(spec=KnowledgeGraph)
    kg.G = MagicMock()
    with patch("intelligence.indexer.ast_indexer.get_model", return_value=MagicMock()):
        indexer = ASTIndexer(graph=kg)
    indexer.index_data["files"] = files
    indexer.index_data["reverse_index"] = rev
    return indexer


class TestDependencyGraph:
    def _run(self, indexer, module, **kwargs):
        from interface.tools.dependency_graph import dependency_graph
        with patch("interface.tools.dependency_graph._load_indexer", return_value=indexer):
            return dependency_graph(module, **kwargs)

    def test_missing_module_returns_error(self):
        indexer = _make_indexer({})
        result = self._run(indexer, "nonexistent.py")
        assert "error" in result
        assert "not found" in result["error"]

    def test_direct_imports(self):
        files = {
            "auth.js": {"symbols": [
                {"name": "verify_token", "start_line": 1, "calls": ["decode_jwt"]},
            ]},
            "jwt.js": {"symbols": [
                {"name": "decode_jwt", "start_line": 5, "calls": []},
            ]},
        }
        indexer = _make_indexer(files)
        result = self._run(indexer, "auth.js", direction="imports")
        assert "jwt.js" in result["imports"]
        assert result["module"] == "auth.js"

    def test_imported_by(self):
        files = {
            "auth.js": {"symbols": [
                {"name": "login", "start_line": 1, "calls": []},
            ]},
            "api.js": {"symbols": [
                {"name": "handle_request", "start_line": 1, "calls": ["login"]},
            ]},
        }
        indexer = _make_indexer(files)
        result = self._run(indexer, "auth.js", direction="imported_by")
        assert "api.js" in result["imported_by"]

    def test_direction_imports_only(self):
        files = {
            "a.js": {"symbols": [{"name": "f", "start_line": 1, "calls": ["g"]}]},
            "b.js": {"symbols": [{"name": "g", "start_line": 1, "calls": []}]},
        }
        indexer = _make_indexer(files)
        result = self._run(indexer, "a.js", direction="imports")
        assert "imports" in result
        assert "imported_by" in result
        assert result["imported_by"] == []

    def test_direction_imported_by_only(self):
        files = {
            "a.js": {"symbols": [{"name": "f", "start_line": 1, "calls": ["g"]}]},
            "b.js": {"symbols": [{"name": "g", "start_line": 1, "calls": []}]},
        }
        indexer = _make_indexer(files)
        result = self._run(indexer, "b.js", direction="imported_by")
        assert "imported_by" in result
        assert "a.js" in result["imported_by"]
        assert result["imports"] == []

    def test_transitive_depth_1_no_transitive(self):
        files = {
            "a.js": {"symbols": [{"name": "fa", "start_line": 1, "calls": ["fb"]}]},
            "b.js": {"symbols": [{"name": "fb", "start_line": 1, "calls": ["fc"]}]},
            "c.js": {"symbols": [{"name": "fc", "start_line": 1, "calls": []}]},
        }
        indexer = _make_indexer(files)
        result = self._run(indexer, "a.js", direction="imports", depth=1)
        assert result["transitive_imports"] == []

    def test_transitive_depth_2(self):
        files = {
            "a.js": {"symbols": [{"name": "fa", "start_line": 1, "calls": ["fb"]}]},
            "b.js": {"symbols": [{"name": "fb", "start_line": 1, "calls": ["fc"]}]},
            "c.js": {"symbols": [{"name": "fc", "start_line": 1, "calls": []}]},
        }
        indexer = _make_indexer(files)
        result = self._run(indexer, "a.js", direction="imports", depth=3)
        assert "b.js" in result["transitive_imports"] or "c.js" in result["transitive_imports"]

    def test_invalid_direction_returns_error(self):
        indexer = _make_indexer({"a.py": {"symbols": []}})
        result = self._run(indexer, "a.py", direction="invalid")
        assert "error" in result

    def test_partial_name_match(self):
        files = {"src/auth/jwt.py": {"symbols": [{"name": "decode", "start_line": 1, "calls": []}]}}
        indexer = _make_indexer(files)
        result = self._run(indexer, "jwt.py", direction="imports")
        assert result["module"] == "src/auth/jwt.py"

    def test_result_has_depth_field(self):
        files = {"a.py": {"symbols": []}}
        indexer = _make_indexer(files)
        result = self._run(indexer, "a.py", depth=2)
        assert result["depth"] == 2


    def test_python_uses_import_edges_not_call_names(self):
        files = {
            "src/pkg/__main__.py": {"symbols": []},
            "src/pkg/cli.py": {"symbols": [
                {"name": "main", "start_line": 1, "calls": ["create_app"]},
            ]},
            "src/pkg/app.py": {"symbols": []},
            "examples/decoy.py": {"symbols": [
                {"name": "create_app", "start_line": 1, "calls": ["main"]},
            ]},
        }
        indexer = _make_indexer(files)
        edges = {
            ("src/pkg/__main__.py", "src/pkg/cli.py"): {"rel": "IMPORTS"},
            ("src/pkg/cli.py", "src/pkg/app.py"): {"rel": "IMPORTS"},
            ("src/pkg/cli.py", "examples/decoy.py"): {"rel": "CALLS"},
            ("src/pkg/cli.py", "unindexed.py"): {"rel": "IMPORTS"},
        }
        indexer.graph.successors.side_effect = lambda node: [b for a, b in edges if a == node]
        indexer.graph.predecessors.side_effect = lambda node: [a for a, b in edges if b == node]
        indexer.graph.edge_data.side_effect = lambda a, b: edges.get((a, b))
        assert self._run(indexer, "src/pkg/__main__.py", direction="imports", depth=1)["imports"] == [
            "src/pkg/cli.py",
        ]
        result = self._run(indexer, "src/pkg/cli.py")
        assert result["imports"] == ["src/pkg/app.py"]
        assert result["imported_by"] == ["src/pkg/__main__.py"]
        reverse = self._run(indexer, "src/pkg/cli.py", direction="imported_by")
        assert reverse["imports"] == []
        assert reverse["imported_by"] == ["src/pkg/__main__.py"]


def test_indexed_python_imports_end_to_end(tmp_path, monkeypatch):
    from data.graph.knowledge_graph import KnowledgeGraph
    from intelligence.indexer.ast_indexer import ASTIndexer
    from interface.tools.dependency_graph import dependency_graph

    monkeypatch.setenv("COGNIREPO_DIR", str(tmp_path / "store"))
    root = tmp_path / "project"
    files = {
        "cli.py": "def main(): pass\n",
        "src/pkg/__init__.py": "",
        "src/pkg/__main__.py": "from .cli import main\n",
        "src/pkg/cli.py": "def main(): pass\n",
        "examples/decoy.py": "def run(): main()\n",
    }
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    indexer = ASTIndexer(graph=KnowledgeGraph())
    indexer.index_repo(str(root), embed=False, skip_graph=False)
    with patch("interface.tools.dependency_graph._load_indexer", return_value=indexer):
        assert dependency_graph("src/pkg/__main__.py", "imports", 1)["imports"] == [
            "src/pkg/cli.py",
        ]
        assert dependency_graph("src/pkg/cli.py", "imported_by", 1)["imported_by"] == [
            "src/pkg/__main__.py",
        ]
