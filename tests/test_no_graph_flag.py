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

import os
import textwrap
from pathlib import Path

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