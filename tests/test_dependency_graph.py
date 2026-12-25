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

import pytest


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
    kg.incremental_base_status.return_value = (True, "")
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


_PROJECT = {
    "cli.py": "def main(): pass\n",
    "src/pkg/__init__.py": "class App: pass\n",
    "src/pkg/__main__.py": "from .cli import main\n",
    "src/pkg/cli.py": "from . import App\ndef main(): pass\n",
    "src/pkg/sub/__init__.py": "",
    "src/pkg/sub/tool.py": "from ..cli import main as run_main\n",
    "src/pkg/loader.py": "from .sub import tool\n",
    "examples/decoy.py": "def run(): main()\n",
    "tests/test_cli.py": "from pkg.cli import main\n",
}


@pytest.fixture(params=["networkx", "sqlite"])
def project(request, tmp_path, monkeypatch):
    """A src-layout project indexed on each graph backend."""
    from data.graph.backend import ENV_VAR
    from data.graph.knowledge_graph import KnowledgeGraph
    from intelligence.indexer.ast_indexer import ASTIndexer

    monkeypatch.setenv("COGNIREPO_DIR", str(tmp_path / "store"))
    monkeypatch.setenv(ENV_VAR, request.param)
    root = tmp_path / "project"
    for name, source in _PROJECT.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    indexer = ASTIndexer(graph=KnowledgeGraph())
    indexer.index_repo(str(root), embed=False, skip_graph=False)
    return root, indexer


def _imports(indexer, module: str) -> list[str]:
    from interface.tools.dependency_graph import dependency_graph
    with patch("interface.tools.dependency_graph._load_indexer", return_value=indexer):
        return dependency_graph(module, "imports", 1)["imports"]


def _imported_by(indexer, module: str) -> list[str]:
    from interface.tools.dependency_graph import dependency_graph
    with patch("interface.tools.dependency_graph._load_indexer", return_value=indexer):
        return dependency_graph(module, "imported_by", 1)["imported_by"]


def test_indexed_python_imports_match_the_import_statements(project):
    _, indexer = project
    assert _imports(indexer, "src/pkg/__main__.py") == ["src/pkg/cli.py"]
    assert _imports(indexer, "src/pkg/cli.py") == ["src/pkg/__init__.py"]
    assert _imports(indexer, "src/pkg/sub/tool.py") == ["src/pkg/cli.py"]
    assert _imports(indexer, "src/pkg/loader.py") == ["src/pkg/sub/__init__.py", "src/pkg/sub/tool.py"]
    assert _imports(indexer, "examples/decoy.py") == []
    # tests/ imports the package by its installed name, without the src/ prefix.
    assert _imported_by(indexer, "src/pkg/cli.py") == [
        "src/pkg/__main__.py", "src/pkg/sub/tool.py", "tests/test_cli.py",
    ]
    assert _imported_by(indexer, "cli.py") == []


def _watcher(root, indexer):
    from intelligence.indexer.file_watcher import RepoFileHandler
    return RepoFileHandler(
        repo_root=str(root), indexer=indexer, graph=indexer.graph,
        behaviour=MagicMock(), session_id="test", debounce_ms=0,
    )


@pytest.mark.parametrize("via_watcher", [False, True])
def test_reindexing_an_edited_file_keeps_its_importers(project, via_watcher):
    root, indexer = project
    before = _imported_by(indexer, "src/pkg/cli.py")
    path = root / "src/pkg/cli.py"
    path.write_text("def main(): return 1\n", encoding="utf-8")
    if via_watcher:
        _watcher(root, indexer)._reindex_mutate(str(path))
    else:
        indexer.index_file("src/pkg/cli.py", str(path))
    assert _imported_by(indexer, "src/pkg/cli.py") == before
    assert _imports(indexer, "src/pkg/cli.py") == []  # its own import was deleted


def test_deleting_a_file_removes_it_from_the_import_graph(project):
    _, indexer = project
    indexer.remove_file("src/pkg/cli.py")
    assert not indexer.graph.node_exists("src/pkg/cli.py")
    assert _imports(indexer, "src/pkg/__main__.py") == []


def test_full_reindex_replaces_old_edges_in_a_saved_graph(project):
    from data.graph.knowledge_graph import EdgeType
    from intelligence.indexer.ast_indexer import ASTIndexer

    root, indexer = project
    graph = indexer.graph
    # What an older version stored for `from .cli import main`, and an edit-time CO_OCCURS edge.
    graph.add_edge("src/pkg/__main__.py", "cli.py", EdgeType.IMPORTS)
    graph.remove_edge("src/pkg/loader.py", "src/pkg/sub/tool.py")
    graph.add_edge("src/pkg/loader.py", "src/pkg/sub/tool.py", EdgeType.CO_OCCURS)
    graph.add_edge("src/pkg/loader.py", "cli.py", EdgeType.CO_OCCURS)
    (root / "tests/test_cli.py").write_text("", encoding="utf-8")

    rebuilt = ASTIndexer(graph=graph)  # `index-repo` starts a new indexer on the saved graph
    rebuilt.index_repo(str(root), embed=False, skip_graph=False)

    assert _imports(rebuilt, "src/pkg/__main__.py") == ["src/pkg/cli.py"]
    assert _imports(rebuilt, "src/pkg/loader.py") == ["src/pkg/sub/__init__.py", "src/pkg/sub/tool.py"]
    assert _imports(rebuilt, "tests/test_cli.py") == []
    assert graph.edge_data("src/pkg/loader.py", "cli.py")["rel"] == EdgeType.CO_OCCURS


def test_watcher_keeps_the_imports_of_an_unchanged_file(project):
    """A touch or a save with no edits: index_file() skips the file, so nothing would add them back."""
    root, indexer = project
    imports = _imports(indexer, "src/pkg/cli.py")
    imported_by = _imported_by(indexer, "src/pkg/cli.py")
    assert imports and imported_by
    _watcher(root, indexer)._process_batch({str(root / "src/pkg/cli.py"): "reindex"})
    assert _imports(indexer, "src/pkg/cli.py") == imports
    assert _imported_by(indexer, "src/pkg/cli.py") == imported_by


@pytest.mark.parametrize("via", ["watcher batch", "watcher event", "--files"])
def test_a_file_created_after_its_importer_gets_its_importers(project, monkeypatch, via):
    from data.graph.knowledge_graph import KnowledgeGraph
    from intelligence.indexer.ast_indexer import ASTIndexer
    from interface.cli.main import _incremental_index

    root, indexer = project
    monkeypatch.chdir(root)
    indexer.graph.save()

    def add(name, source):
        nonlocal indexer
        path = root / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(source, encoding="utf-8")
        if via == "--files":
            assert _incremental_index([name], "--files", embed=False) == (1, [])
            indexer = ASTIndexer(graph=KnowledgeGraph())
            indexer.load()
        elif via == "watcher batch":
            _watcher(root, indexer)._process_batch({str(path): "reindex"})
        else:
            _watcher(root, indexer)._reindex(str(path))

    add("src/pkg/user.py", "from pkg import (\n    App,\n    late,\n)\n")
    add("src/pkg/other.py", "'''A docstring that wraps after\nimport\nlate\n'''\n")
    assert _imports(indexer, "src/pkg/user.py") == ["src/pkg/__init__.py"]
    add("src/pkg/late.py", "def run(): pass\n")
    assert _imported_by(indexer, "src/pkg/late.py") == ["src/pkg/user.py"]

    # A new package is also named by the dots of the files inside it.
    add("src/ns/mod.py", "from . import Name\n")
    add("src/ns/__init__.py", "Name = 1\n")
    assert _imported_by(indexer, "src/ns/__init__.py") == ["src/ns/mod.py"]


def test_a_restored_file_gets_its_importers_back(project):
    root, indexer = project
    before = _imported_by(indexer, "src/pkg/cli.py")
    path = root / "src/pkg/cli.py"
    source = path.read_text(encoding="utf-8")
    handler = _watcher(root, indexer)
    path.unlink()
    handler._process_batch({str(path): "remove"})
    assert _imports(indexer, "src/pkg/__main__.py") == []
    path.write_text(source, encoding="utf-8")
    handler._process_batch({str(path): "reindex"})
    assert _imported_by(indexer, "src/pkg/cli.py") == before


def test_python_without_a_graph_is_an_error_not_an_empty_answer(project):
    from pathlib import Path

    from core.config.graph_mode import set_graph_disabled
    from core.config.paths import get_cognirepo_dir
    from interface.tools.dependency_graph import dependency_graph

    _, indexer = project
    indexer.save()
    indexer.graph.save()
    assert dependency_graph("src/pkg/cli.py")["imports"] == ["src/pkg/__init__.py"]

    # `--no-graph` leaves an older graph on disk, and its edges are no longer updated.
    set_graph_disabled(True)
    result = dependency_graph("src/pkg/cli.py")
    assert "--no-graph" in result["error"]
    assert "cognirepo index-repo ." in result["hint"]
    assert "imports" not in result and "imported_by" not in result

    set_graph_disabled(False)
    for path in (Path(get_cognirepo_dir()) / "graph").iterdir():
        path.unlink()
    result = dependency_graph("src/pkg/cli.py")
    assert "no graph on disk" in result["error"]
    assert "cognirepo index-repo ." in result["hint"]


def test_a_locked_graph_reports_its_own_reason():
    indexer = _make_indexer({"a.py": {"symbols": []}, "b.js": {"symbols": []}})
    indexer.graph.incremental_base_status.return_value = (False, "graph.pkl is encrypted and cannot be decrypted")
    result = TestDependencyGraph()._run(indexer, "a.py")
    assert "cannot be decrypted" in result["error"]
    assert TestDependencyGraph()._run(indexer, "b.js")["imports"] == []  # call names need no graph
