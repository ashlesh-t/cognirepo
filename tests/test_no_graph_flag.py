# pylint: disable=missing-docstring, import-outside-toplevel
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tests/test_no_graph_flag.py — COG-31 (#452): --no-graph must not build the graph.

Acceptance criteria from issue #452:
  - --no-graph leaves graph-stats at 0 nodes / 0 edges on a fresh index
  - no graph/graph.pkl, graph.journal or graph.stats is created
  - unit tests for both `init --no-graph` and `index-repo --no-graph`
"""
from __future__ import annotations

import json
import os
import textwrap
from pathlib import Path

import pytest

# A sample repo with cross-file imports, a subclass and calls, so the per-file
# call/inheritance/import edge passes (the ones that ignored _skip_graph) run.
_SAMPLE_FILES = {
    "pkg/__init__.py": "",
    "pkg/helper.py": textwrap.dedent("""\
        def helper():
            return 1
        """),
    "pkg/main.py": textwrap.dedent("""\
        from pkg.helper import helper


        class Main:
            def run(self):
                return helper()
        """),
}


def _sample_repo(tmp_path: Path) -> str:
    repo = tmp_path / "sample_repo"
    for rel, content in _SAMPLE_FILES.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return str(repo)


def _graph_artifacts() -> list[str]:
    """Graph persistence artifacts that exist under the isolated .cognirepo/ store."""
    from data.graph import graph_seq  # pylint: disable=import-outside-toplevel
    from data.graph.knowledge_graph import _graph_file, journal_file_exists  # pylint: disable=import-outside-toplevel
    from core.config.paths import get_cognirepo_dir  # pylint: disable=import-outside-toplevel
    store = str(get_cognirepo_dir())
    found = []
    if os.path.exists(_graph_file()):
        found.append("graph.pkl")
    if journal_file_exists():
        found.append("graph.journal")
    if graph_seq.read_stats(store) is not None:
        found.append("graph.stats")
    return found


def _run(*args: str):
    """Invoke the CLI in-process (same pattern as tests/test_cli_main_extended.py)."""
    import io
    import subprocess
    import sys
    from contextlib import redirect_stderr, redirect_stdout
    from interface.cli import main as cli_mod

    out, err = io.StringIO(), io.StringIO()
    code = 0
    old_argv = sys.argv
    old_cognirepo_dir = os.environ.get("COGNIREPO_DIR")
    sys.argv = ["cognirepo", *args]
    try:
        with redirect_stdout(out), redirect_stderr(err):
            cli_mod._main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    except Exception:
        code = 1
    finally:
        sys.argv = old_argv
        # _enter_index_target absolutises COGNIREPO_DIR for the duration of a run; restore it so
        # subprocess-based tests later in this worker do not inherit this test's temp store.
        if old_cognirepo_dir is None:
            os.environ.pop("COGNIREPO_DIR", None)
        else:
            os.environ["COGNIREPO_DIR"] = old_cognirepo_dir
    return subprocess.CompletedProcess(sys.argv, code, out.getvalue(), err.getvalue())


class TestNoGraphIndexerLevel:
    def test_skip_graph_true_builds_no_graph(self, tmp_path):
        from data.graph.knowledge_graph import KnowledgeGraph
        from intelligence.indexer.ast_indexer import ASTIndexer

        repo = _sample_repo(tmp_path)
        kg = KnowledgeGraph()
        summary = ASTIndexer(graph=kg).index_repo(repo, embed=False, skip_graph=True)
        assert summary  # the AST index itself was still built
        assert kg.node_count() == 0
        assert kg.edge_count() == 0

    def test_skip_graph_false_builds_graph(self, tmp_path):
        """Control: without the flag the same input produces a non-empty graph."""
        from data.graph.knowledge_graph import KnowledgeGraph
        from intelligence.indexer.ast_indexer import ASTIndexer

        repo = _sample_repo(tmp_path)
        kg = KnowledgeGraph()
        ASTIndexer(graph=kg).index_repo(repo, embed=False, skip_graph=False)
        assert kg.node_count() > 0
        assert kg.edge_count() > 0


class TestNoGraphCli:
    def test_index_repo_no_graph_leaves_no_graph_artifacts(self, tmp_path):
        _sample_repo(tmp_path)
        res = _run("index-repo", "sample_repo", "--no-graph", "--no-watch", "--no-embed")
        assert res.returncode == 0, res.stderr
        assert _graph_artifacts() == []

    def test_index_repo_without_flag_builds_graph(self, tmp_path):
        _sample_repo(tmp_path)
        res = _run("index-repo", "sample_repo", "--no-watch", "--no-embed")
        assert res.returncode == 0, res.stderr
        from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
        assert KnowledgeGraph().node_count() > 0

    def test_init_no_graph_leaves_no_graph_artifacts(self):
        # --no-index would skip indexing entirely; stdin is not a tty under pytest,
        # so --non-interactive alone reaches the automatic indexing path.
        res = _run("init", "--no-graph", "--non-interactive")
        assert res.returncode == 0, res.stderr
        assert _graph_artifacts() == []
        from core.config.graph_mode import graph_disabled  # pylint: disable=import-outside-toplevel
        assert graph_disabled() is True

    def test_files_after_no_graph_still_updates_ast_index(self, tmp_path):
        """COG-31: a --no-graph repo is not an incomplete-graph error for --files / the hooks."""
        _sample_repo(tmp_path)
        res = _run("index-repo", "sample_repo", "--no-graph", "--no-watch", "--no-embed")
        assert res.returncode == 0, res.stderr
        (tmp_path / "sample_repo" / "pkg" / "added.py").write_text(
            "def added_after_no_graph():\n    return 1\n", encoding="utf-8"
        )
        res = _run("index-repo", "--files", "pkg/added.py", "--no-embed", "--no-watch")
        assert res.returncode == 0, res.stderr
        assert _graph_artifacts() == []
        from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
        assert KnowledgeGraph().node_count() == 0
        from core.config.paths import get_path  # pylint: disable=import-outside-toplevel
        data = json.loads(
            Path(get_path("index/ast_index.json")).read_text(encoding="utf-8")
        )
        assert "pkg/added.py" in data["files"]

    def test_full_index_without_flag_turns_the_graph_back_on(self, tmp_path):
        _sample_repo(tmp_path)
        res = _run("index-repo", "sample_repo", "--no-graph", "--no-watch", "--no-embed")
        assert res.returncode == 0, res.stderr
        res = _run("index-repo", ".", "--no-watch", "--no-embed")
        assert res.returncode == 0, res.stderr
        from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
        assert KnowledgeGraph().node_count() > 0
        from core.config.graph_mode import graph_disabled  # pylint: disable=import-outside-toplevel
        assert graph_disabled() is False

    def test_auto_full_run_keeps_the_disabled_choice(self, tmp_path):
        """COG-31: the hook's automatic full run must not clear --no-graph or rebuild the graph."""
        _sample_repo(tmp_path)
        res = _run("index-repo", "sample_repo", "--no-graph", "--no-watch", "--no-embed")
        assert res.returncode == 0, res.stderr
        res = _run("index-repo", ".", "--auto", "--no-watch", "--no-embed")
        assert res.returncode == 0, res.stderr
        from core.config.graph_mode import graph_disabled  # pylint: disable=import-outside-toplevel
        from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
        assert graph_disabled() is True
        assert KnowledgeGraph().node_count() == 0

    @pytest.mark.parametrize("backend", ["networkx", "sqlite"])
    def test_no_graph_invalidates_an_existing_graph(self, tmp_path, monkeypatch, backend):
        """COG-31: disabling the graph on a repo that had one drops the stale code graph,
        but keeps non-code data (a MEMORY node) so it is not lost."""
        from data.graph import backend as graph_backend  # pylint: disable=import-outside-toplevel
        from data.graph.knowledge_graph import KnowledgeGraph, NodeType  # pylint: disable=import-outside-toplevel
        monkeypatch.setenv(graph_backend.ENV_VAR, backend)
        _sample_repo(tmp_path)
        res = _run("index-repo", "sample_repo", "--no-watch", "--no-embed")
        assert res.returncode == 0, res.stderr
        kg = KnowledgeGraph()
        assert kg.node_count() > 0
        kg.add_node("mem-keep", NodeType.MEMORY, name="keep me")
        kg.save()
        if hasattr(kg, "close"):
            kg.close()
        res = _run("index-repo", ".", "--no-graph", "--no-watch", "--no-embed")
        assert res.returncode == 0, res.stderr
        kg2 = KnowledgeGraph()
        code_types = {NodeType.FILE, NodeType.FUNCTION, NodeType.CLASS, NodeType.ENDPOINT}
        assert not [n for n, a in kg2.nodes_with_data() if a.get("type") in code_types], res.stderr
        assert kg2.node_exists("mem-keep")

    def test_hook_full_reindex_passes_auto(self):
        from interface.cli.main import _hook_block  # pylint: disable=import-outside-toplevel
        assert "cognirepo index-repo . --no-watch --no-embed --auto" in _hook_block("post-commit")


class TestNoGraphTier2:
    def test_init_passes_no_graph_to_the_tier2_child(self, isolated_cognirepo, monkeypatch):
        import subprocess as _sp
        from interface.cli import init_project as ip
        from core.config.paths import pending_tier2_path
        from intelligence.indexer.ast_indexer import ASTIndexer

        def fake_index_repo(self, repo_root, embed=True, skip_graph=None, tier=None):  # pylint: disable=unused-argument
            with open(pending_tier2_path(), "w", encoding="utf-8") as fh:
                json.dump({"files": [{"rel_path": "a.py", "abs_path": "a.py", "weight": 0.5}]}, fh)
            return {"files_indexed": 1, "symbols": 1}

        spawned = []

        def fake_popen(argv, **_kwargs):
            spawned.append(list(argv))
            return object()

        monkeypatch.setattr(ASTIndexer, "index_repo", fake_index_repo)
        monkeypatch.setattr(_sp, "Popen", fake_popen)
        from intelligence.indexer.summarizer import SummarizationEngine
        from intelligence.indexer import doc_ingester
        monkeypatch.setattr(SummarizationEngine, "run_full_summarization", lambda self: {})
        monkeypatch.setattr(doc_ingester, "run_ingest_subprocess", lambda *_a, **_k: {})

        summary, _kg, _indexer = ip.init_project(no_graph=True, interactive=False, non_interactive=True)
        assert summary is not None
        tier2 = [argv for argv in spawned if "index-repo" in argv and "--tier" in argv]
        assert tier2, spawned
        assert "--no-graph" in tier2[0]


class TestNoGraphWatcher:
    def test_watcher_updates_ast_but_not_the_graph_when_disabled(self, isolated_cognirepo, tmp_path):
        from unittest.mock import MagicMock
        import networkx as nx
        from watchdog.events import FileModifiedEvent
        from data.graph.knowledge_graph import KnowledgeGraph
        from intelligence.indexer.file_watcher import RepoFileHandler
        from core.config.graph_mode import set_graph_disabled

        set_graph_disabled(True)
        kg = KnowledgeGraph.__new__(KnowledgeGraph)
        kg.G = nx.DiGraph()
        kg.save = MagicMock()
        kg.remove_file_nodes = MagicMock()
        kg.nodes_for_file = MagicMock(return_value=[])
        indexer = MagicMock()
        indexer.faiss_index = None
        indexer.index_data = {"files": {}, "reverse_index": {}}
        handler = RepoFileHandler(
            repo_root=str(tmp_path), indexer=indexer, graph=kg,
            behaviour=MagicMock(), session_id="test", debounce_ms=0,
        )
        f = tmp_path / "a.py"
        f.write_text("def x():\n    return 1\n", encoding="utf-8")
        handler.on_modified(FileModifiedEvent(str(f)))
        indexer.save.assert_called_once()
        kg.remove_file_nodes.assert_not_called()
        kg.save.assert_not_called()
        assert indexer._skip_graph is True  # pylint: disable=protected-access
