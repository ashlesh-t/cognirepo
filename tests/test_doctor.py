# pylint: disable=missing-docstring, unnecessary-lambda, import-outside-toplevel, too-few-public-methods, duplicate-code
# pylint: disable=redefined-outer-name, unused-argument, broad-exception-caught, protected-access
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tests/test_doctor.py — Sprint 3.8 acceptance criteria for `cognirepo doctor`.

Covered:
  - All systems healthy → exit 0, output shows all ✓
  - No API keys → ✗ on API key check, exit 1, all 4 var names in output
  - FAISS unreadable → ✗ on check 2, exit 1
  - Graph unreadable → ✗ on check 3, exit 1
  - Multiple failures → correct issue count in summary
  - --verbose flag adds optional component info
"""
from __future__ import annotations

import json
import os
import sys
import types

import pytest


@pytest.fixture(autouse=True)
def _model_cached(monkeypatch, tmp_path):
    """Doctor's model-cache check (#501) looks at the real fastembed cache; without this stub these
    tests would warn (and exit 1) on a fresh clone or offline machine with no cached model. The
    check itself is covered in test_doctor_model_cache.py."""
    from data.memory import embeddings
    fake_model = str(tmp_path / "fastembed_cache" / "model.onnx")
    monkeypatch.setattr(embeddings, "find_cached_model", lambda cache_dir=None: fake_model)


# ── helpers ───────────────────────────────────────────────────────────────────

def _run_doctor(
    capsys,
    monkeypatch,
    *,
    verbose: bool = False,
    faiss_fail: bool = False,
    graph_fail: bool = False,
    episodic_fail: bool = False,
    api_keys: bool = True,
    with_init: bool = True,
    ast_files=None,
    summaries_missing: bool = False,
    no_mcp: bool = False,
) -> int:
    """
    Exercise _cmd_doctor() in isolation, returning its exit-code integer.
    Monkeypatches all heavy imports so the test needs no real .cognirepo/.
    """
    # pylint: disable=too-many-locals
    from interface.cli.main import _cmd_doctor  # imported here so SPDX header is already applied

    # ── stub env ──────────────────────────────────────────────────────────────
    for var in ["ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
                "OPENAI_API_KEY", "GROK_API_KEY", "COGNIREPO_MULTI_AGENT_ENABLED"]:
        monkeypatch.delenv(var, raising=False)

    if api_keys:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-key")

    # ── stub vector_db ────────────────────────────────────────────────────────
    fake_vdb_mod = types.ModuleType("core.vector_db.local_vector_db")
    if faiss_fail:
        class _BadVDB:
            def __init__(self):
                raise RuntimeError("FAISS index not found")
        fake_vdb_mod.LocalVectorDB = _BadVDB
    else:
        class _FakeIndex:
            ntotal = 47
        class _FakeVDB:
            index = _FakeIndex()
        fake_vdb_mod.LocalVectorDB = _FakeVDB
    monkeypatch.setitem(sys.modules, "core.vector_db.local_vector_db", fake_vdb_mod)

    # ── stub graph ────────────────────────────────────────────────────────────
    fake_graph_mod = types.ModuleType("data.graph.knowledge_graph")
    if graph_fail:
        class _BadKG:
            def __init__(self):
                raise RuntimeError("graph.pkl not found")
        fake_graph_mod.KnowledgeGraph = _BadKG
    else:
        class _FakeG:
            def number_of_nodes(self):
                return 1832
            def number_of_edges(self):
                return 4218
        class _FakeKG:
            G = _FakeG()
            def node_count(self):
                return self.G.number_of_nodes()
            def edge_count(self):
                return self.G.number_of_edges()
            def integrity_report(self, repo_root):  # pylint: disable=unused-argument
                return {"orphans": [], "dangling_files": [], "swept_at": "2026-01-01T00:00:00+00:00"}
        fake_graph_mod.KnowledgeGraph = _FakeKG
    monkeypatch.setitem(sys.modules, "data.graph.knowledge_graph", fake_graph_mod)

    # ── stub episodic ─────────────────────────────────────────────────────────
    fake_ep_mod = types.ModuleType("data.memory.episodic_memory")
    if episodic_fail:
        def _bad_history(**_kw):
            raise RuntimeError("episodic.json not found")
        fake_ep_mod.get_history = _bad_history
    else:
        fake_ep_mod.get_history = lambda **_kw: [{"event": "x"}] * 89
    monkeypatch.setitem(sys.modules, "data.memory.episodic_memory", fake_ep_mod)

    # ── stub AST indexer ──────────────────────────────────────────────────────
    fake_idx_mod = types.ModuleType("intelligence.indexer.ast_indexer")
    class _FakeASTIndexer:
        def __init__(self, **_kw):
            self.index_data = {}
        def load(self):
            pass
    fake_idx_mod.ASTIndexer = _FakeASTIndexer
    monkeypatch.setitem(sys.modules, "intelligence.indexer.ast_indexer", fake_idx_mod)

    # ── stub language registry ────────────────────────────────────────────────
    fake_lang_mod = types.ModuleType("intelligence.indexer.language_registry")
    fake_lang_mod.supported_extensions = lambda: {".py", ".js", ".ts"}
    fake_lang_mod._GRAMMAR_MAP = {".py": "tree-sitter-python"}
    fake_lang_mod._get_language = lambda ext: None
    fake_lang_mod.clear_cache = lambda: None
    monkeypatch.setitem(sys.modules, "intelligence.indexer.language_registry", fake_lang_mod)

    # ── stub circuit breaker ──────────────────────────────────────────────────
    fake_cb_mod = types.ModuleType("data.memory.circuit_breaker")
    class _FakeCBState:
        value = "CLOSED"
    class _FakeCB:
        state = _FakeCBState()
        _rss_limit_mb = 6553.0
    fake_cb_mod.get_breaker = lambda: _FakeCB()
    monkeypatch.setitem(sys.modules, "data.memory.circuit_breaker", fake_cb_mod)

    # ── stub psutil ───────────────────────────────────────────────────────────
    fake_psutil = types.ModuleType("psutil")
    class _FakeProc:
        def memory_info(self):
            class _MI:
                rss = 412 * 1024 * 1024
            return _MI()
    fake_psutil.Process = lambda: _FakeProc()
    monkeypatch.setitem(sys.modules, "psutil", fake_psutil)

    # ── stub faiss ────────────────────────────────────────────────────────────
    fake_faiss = types.ModuleType("faiss")
    class _FakeFaissIndex:  # pylint: disable=too-few-public-methods
        ntotal = 47
    def _fake_read_index(_):
        if faiss_fail:
            raise RuntimeError("FAISS index not found")
        return _FakeFaissIndex()
    fake_faiss.read_index = _fake_read_index
    monkeypatch.setitem(sys.modules, "faiss", fake_faiss)

    # ── stub _bm25 ────────────────────────────────────────────────────────────
    fake_bm25_mod = types.ModuleType("_bm25")
    fake_bm25_mod.BACKEND = "python"
    monkeypatch.setitem(sys.modules, "_bm25", fake_bm25_mod)

    # ── stub chromadb (check 2) ───────────────────────────────────────────────
    fake_chroma_mod = types.ModuleType("chromadb")
    class _FakeChromaCollection:
        def count(self):
            return 22
    class _FakeChromaClient:
        def get_or_create_collection(self, *_a, **_kw):
            return _FakeChromaCollection()
    fake_chroma_mod.PersistentClient = lambda path: _FakeChromaClient()
    monkeypatch.setitem(sys.modules, "chromadb", fake_chroma_mod)

    # ── stub fastembed (check 13) ─────────────────────────────────────────────
    fake_fe_mod = types.ModuleType("fastembed")
    fake_fe_mod.__version__ = "0.3.6"
    monkeypatch.setitem(sys.modules, "fastembed", fake_fe_mod)

    # ── stub server.mcp_server (new check 14) ─────────────────────────────────
    fake_mcp_server_mod = types.ModuleType("interface.server.mcp_server")
    fake_mcp_server_mod._REGISTERED_TOOLS = {
        "store_memory", "retrieve_memory", "record_decision",
        "context_pack", "semantic_search_code", "search_token",
        "lookup_symbol", "who_calls", "subgraph", "dependency_graph", "graph_stats",
        "episodic_search", "log_episode",
        "architecture_overview", "explain_change",
        "get_session_brief", "get_last_context", "get_session_history",
        "cross_repo_search", "org_dependencies", "cross_repo_traverse",
        "org_wide_search", "org_search", "list_org_context", "link_repos",
        "search_docs",
        "get_user_profile", "record_error", "get_error_patterns",
        "record_user_preference", "supersede_learning", "get_agent_bootstrap",
        "find_symbol_path", "get_service_endpoints",
    }
    monkeypatch.setitem(sys.modules, "interface.server.mcp_server", fake_mcp_server_mod)

    # ── stub .cognirepo/ presence ─────────────────────────────────────────────
    if with_init:
        _orig_isdir = os.path.isdir  # capture before monkeypatching

        def _fake_isdir(p):
            # doctor checks get_path(""), which may be global or local
            if ".cognirepo" in str(p):
                return True
            return _orig_isdir(p)

        monkeypatch.setattr(os.path, "isdir", _fake_isdir, raising=False)
        _orig_exists = os.path.exists
        def _fake_exists(p):
            ps = str(p)
            # When simulating FAISS failure, hide the AST index file so
            # the doctor treats it as "not built" → increments issues.
            if faiss_fail and "ast_index.json" in ps:
                return False
            if summaries_missing and "summaries.json" in ps:
                return False
            if no_mcp and ps.endswith(("settings.json", "mcp.json")):
                return False
            # Match files checked by doctor
            if "config.json" in ps or "semantic.index" in ps or \
               "graph.pkl" in ps or "ast_index.json" in ps or \
               "episodic.json" in ps or "summaries.json" in ps:
                return True
            # Fake at least one MCP config so the AI-tools check passes
            if ".claude/settings.json" in ps or "settings.json" in ps:
                return True
            return _orig_exists(p)
        monkeypatch.setattr(os.path, "exists", _fake_exists)
        # stub open for check files
        import builtins  # pylint: disable=import-outside-toplevel
        import io  # pylint: disable=import-outside-toplevel
        _orig_open = builtins.open
        def _fake_open(p, *a, **kw):
            ps = str(p)
            if "config.json" in ps and ".claude" not in ps and ".gemini" not in ps:
                return io.StringIO('{"project_name": "test-project"}')
            if "ast_index.json" in ps:
                files = ast_files if ast_files is not None else {"f1.py": {"symbols": [{"name": "s1"}]}}
                return io.StringIO(json.dumps({"files": files}))
            if "episodic.json" in ps:
                # episodic is opened in "rb" mode
                return io.BytesIO(b'[]')
            # Fake MCP settings.json so doctor can parse it
            if "settings.json" in ps:
                return io.StringIO('{"mcpServers": {"cognirepo-test": {}}}')
            return _orig_open(p, *a, **kw)
        monkeypatch.setattr(builtins, "open", _fake_open)

    return _cmd_doctor(verbose=verbose)


# ── tests ─────────────────────────────────────────────────────────────────────

class TestDoctorAllHealthy:
    def test_exit_0_when_all_pass(self, capsys, monkeypatch):
        code = _run_doctor(capsys, monkeypatch, api_keys=True)
        assert code == 0

    def test_all_checks_show_tick(self, capsys, monkeypatch):
        _run_doctor(capsys, monkeypatch, api_keys=True)
        out = capsys.readouterr().out
        # At minimum: config, FAISS, graph, episodic, language, API key, CB, BM25
        assert out.count("✓") >= 7

    def test_summary_no_issues(self, capsys, monkeypatch):
        _run_doctor(capsys, monkeypatch, api_keys=True)
        out = capsys.readouterr().out
        assert "All checks passed" in out or "No issues" in out or "warning" in out.lower()


class TestDoctorDoesNotCheckModelKeys:
    """Nothing calls a model (#269): a missing key is not a problem, and doctor must not probe a model stack."""

    def test_keys_do_not_change_the_result(self, capsys, monkeypatch):
        without_keys = _run_doctor(capsys, monkeypatch, api_keys=False)
        out_without = capsys.readouterr().out
        with_keys = _run_doctor(capsys, monkeypatch, api_keys=True)
        out_with = capsys.readouterr().out

        assert without_keys == with_keys, "a missing model key must not turn a healthy install into a warning"
        for out in (out_without, out_with):
            assert "API_KEY" not in out and "Model API keys" not in out and "cognirepo ask will not work" not in out

    def test_doctor_does_not_probe_agent_clis_or_model_lists(self, capsys, monkeypatch):
        def boom(*_a, **_k):
            raise AssertionError("doctor must not probe agent CLIs or read cached model lists")

        monkeypatch.setattr("intelligence.orchestrator.provider_status.detect_cli_agents", boom)
        monkeypatch.setattr("intelligence.orchestrator.model_discovery.load_entry", boom)

        code = _run_doctor(capsys, monkeypatch, api_keys=False)

        out = capsys.readouterr().out
        assert code <= 1
        assert "Agent CLIs" not in out and "Model lists" not in out


class TestDoctorFaissFailure:
    def test_exit_1_faiss_missing(self, capsys, monkeypatch):
        code = _run_doctor(capsys, monkeypatch, faiss_fail=True)
        assert code >= 1

    def test_cross_mark_on_faiss_check(self, capsys, monkeypatch):
        _run_doctor(capsys, monkeypatch, faiss_fail=True)
        out = capsys.readouterr().out
        # The hidden AST index is a warning (⚠). This used to pass on the "✗ grammar not installed"
        # lines that every bare install printed, not on the failing check itself.
        assert "⚠" in out or "✗" in out


class TestDoctorGraphFailure:
    def test_exit_1_graph_missing(self, capsys, monkeypatch):
        code = _run_doctor(capsys, monkeypatch, graph_fail=True)
        assert code >= 1

    def test_cross_mark_on_graph_check(self, capsys, monkeypatch):
        _run_doctor(capsys, monkeypatch, graph_fail=True)
        out = capsys.readouterr().out
        assert "✗" in out


class TestDoctorMultipleFailures:
    def test_issue_count_in_summary(self, capsys, monkeypatch):
        code = _run_doctor(capsys, monkeypatch, faiss_fail=True, graph_fail=True, api_keys=False)
        out = capsys.readouterr().out
        assert code >= 2
        # Summary line mentions the count (new format: "X error(s)" or legacy "X issue(s)")
        assert "error" in out or "issue" in out


class TestDoctorVerbose:
    def test_verbose_shows_optional_section(self, capsys, monkeypatch):
        _run_doctor(capsys, monkeypatch, verbose=True)
        out = capsys.readouterr().out
        assert "Optional" in out or "cryptography" in out or "keyring" in out


class TestDoctorGraphQuarantine:
    """COGNIREPO-103 AC3: doctor lists quarantined graph.pkl.corrupt-* files."""

    def test_quarantined_file_is_listed(self, capsys, monkeypatch):
        from core.config.paths import get_path

        graph_dir = get_path("graph")
        os.makedirs(graph_dir, exist_ok=True)
        quarantine_name = "graph.pkl.corrupt-1784120946"
        with open(os.path.join(graph_dir, quarantine_name), "w", encoding="utf-8") as f:
            f.write("corrupt")

        code = _run_doctor(capsys, monkeypatch)
        out = capsys.readouterr().out

        assert quarantine_name in out
        assert code >= 1  # warning-level, not a hard failure

    def test_no_quarantine_files_no_warning(self, capsys, monkeypatch):
        code = _run_doctor(capsys, monkeypatch)
        out = capsys.readouterr().out

        assert "corrupt-" not in out
        assert code == 0


class TestDoctorGraphBackend:
    """#115: doctor names the SQLite backend and says when encryption overrides the choice."""

    def test_pickle_backend_adds_nothing(self, capsys, monkeypatch):
        _run_doctor(capsys, monkeypatch)
        assert "[sqlite" not in capsys.readouterr().out

    def test_sqlite_backend_is_named(self, capsys, monkeypatch):
        monkeypatch.setenv("COGNIREPO_GRAPH_BACKEND", "sqlite")
        _run_doctor(capsys, monkeypatch)
        out = capsys.readouterr().out
        assert "Knowledge graph —" in out and "[sqlite," in out

    def test_encryption_overriding_sqlite_is_reported(self, capsys, monkeypatch):
        monkeypatch.setenv("COGNIREPO_GRAPH_BACKEND", "sqlite")
        monkeypatch.setattr("core.security.get_storage_config", lambda: (True, "p"))
        _run_doctor(capsys, monkeypatch)
        out = capsys.readouterr().out
        assert "'sqlite' requested but 'networkx' in use" in out and "storage.encrypt is on" in out


class TestDoctorGraphIntegrity:
    """COGNIREPO-201 AC2: doctor flags a seeded dangling node; clean fresh index reports 0/0."""

    def test_dangling_node_produces_warn(self, isolated_cognirepo, capsys):
        from data.graph.knowledge_graph import KnowledgeGraph, NodeType, EdgeType
        from interface.cli.main import _cmd_doctor

        kg = KnowledgeGraph()
        kg.add_node("gone.py", NodeType.FILE)
        kg.add_node("gone.py::stale", NodeType.FUNCTION, file="gone.py")
        kg.add_edge("gone.py::stale", "gone.py", EdgeType.DEFINED_IN)
        kg.save()

        code = _cmd_doctor(verbose=False)
        out = capsys.readouterr().out
        assert "Graph integrity" in out
        assert "1 dangling file" in out
        assert "cognirepo graph repair --apply" in out
        assert code >= 1

    def test_clean_graph_reports_zero(self, isolated_cognirepo, capsys):
        from data.graph.knowledge_graph import KnowledgeGraph
        from interface.cli.main import _cmd_doctor

        KnowledgeGraph().save()

        _cmd_doctor(verbose=False)
        out = capsys.readouterr().out
        assert "Graph integrity — 0 orphans · 0 dangling files" in out


class TestDoctorWorkingTreeDirty:
    """
    COGNIREPO-D11: doctor must surface the same uncommitted-working-tree
    finding as `verify-index`, as a non-fatal WARN. Uses a real git repo
    (isolated_cognirepo chdirs into tmp_path) rather than _run_doctor's
    in-process module stubs, since the check shells out to `git status`.
    """

    @staticmethod
    def _sh(*args):
        import subprocess
        subprocess.run(["git", *args], check=True, capture_output=True)

    def _write_manifest(self, isolated_cognirepo):  # pylint: disable=unused-argument
        import json
        import platform
        import subprocess
        from datetime import datetime, timezone
        import faiss
        from core.config.paths import get_path
        from intelligence.indexer.ast_indexer import (
            _ast_index_file, _ast_faiss_file, _ast_meta_file, _manifest_file, _sha256_file,
        )

        os.makedirs(get_path("index"), exist_ok=True)
        for f in (_ast_index_file(), _ast_faiss_file(), _ast_meta_file()):
            with open(f, "w", encoding="utf-8") as fh:
                fh.write("stub")
        git_commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        manifest = {
            "platform": {"arch": platform.machine(), "faiss": faiss.__version__},
            "index_checksums": {
                "ast_index.json": _sha256_file(_ast_index_file()),
                "ast.index": _sha256_file(_ast_faiss_file()),
                "ast_metadata.json": _sha256_file(_ast_meta_file()),
            },
            "git_commit": git_commit,
            "indexed_at": datetime.now(tz=timezone.utc).isoformat(),
            "source_file_count": 1,
            "symbol_count": 1,
        }
        with open(_manifest_file(), "w", encoding="utf-8") as fh:
            json.dump(manifest, fh)

    def test_dirty_tree_produces_warn_not_hard_failure(self, isolated_cognirepo, capsys):
        from interface.cli.main import _cmd_doctor

        self._sh("init", "-q")
        self._sh("config", "user.email", "test@example.com")
        self._sh("config", "user.name", "Test")
        with open("mod.py", "w", encoding="utf-8") as f:
            f.write("def foo(): pass\n")
        self._sh("add", "-A")
        self._sh("commit", "-q", "-m", "init")

        self._write_manifest(isolated_cognirepo)

        with open("mod.py", "a", encoding="utf-8") as f:
            f.write("def bar(): pass\n")

        code = _cmd_doctor()
        out = capsys.readouterr().out

        assert "Working tree" in out
        assert "uncommitted indexed source file" in out
        assert "verify-index" in out
        # WARN is non-fatal — must not be the sole reason for a nonzero exit.
        # (Other checks may legitimately warn/fail in a bare fresh env; we
        # only assert this specific check didn't escalate to a hard failure.)
        assert "✗" not in out.split("Working tree")[1].split("\n")[0]

    def test_clean_tree_no_working_tree_warning(self, isolated_cognirepo, capsys):
        from interface.cli.main import _cmd_doctor

        self._sh("init", "-q")
        self._sh("config", "user.email", "test@example.com")
        self._sh("config", "user.name", "Test")
        with open("mod.py", "w", encoding="utf-8") as f:
            f.write("def foo(): pass\n")
        self._sh("add", "-A")
        self._sh("commit", "-q", "-m", "init")

        self._write_manifest(isolated_cognirepo)

        _cmd_doctor()
        out = capsys.readouterr().out

        assert "Working tree" not in out


# ── #100: stale editable install detection + single-source version ───────────
# pylint: disable=wrong-import-position,ungrouped-imports,import-outside-toplevel,protected-access
import subprocess  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest import mock  # noqa: E402

import pytest  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def _pyproject_version() -> str:
    for line in (ROOT / "pyproject.toml").read_text().splitlines():
        if line.startswith("version"):
            return line.split("=")[1].strip().strip('"')
    raise AssertionError("no version in pyproject.toml")


def test_all_version_surfaces_agree_with_source():
    from core.config.version import __version__ as core_v
    from interface.cli import __version__ as cli_v
    assert cli_v == core_v == _pyproject_version()


def test_version_falls_back_to_metadata_without_version_yml(monkeypatch):
    from core.config import version as v
    monkeypatch.setattr(v, "_project", lambda key, fallback="": fallback)
    with mock.patch("importlib.metadata.version", return_value="9.9.9"):
        assert v._resolve_version() == "9.9.9"
    with mock.patch("importlib.metadata.version", side_effect=Exception("nope")):
        assert v._resolve_version() == "0.0.0+unknown"


def test_doctor_passes_when_install_is_importable(capsys, monkeypatch):
    assert _run_doctor(capsys, monkeypatch) == 0


def test_doctor_fails_loudly_on_stale_install(capsys, monkeypatch):
    real_run = subprocess.run

    def fake_run(cmd, *a, **kw):
        if isinstance(cmd, list) and cmd[:2] == [sys.executable, "-c"] and "find_spec" in cmd[2]:
            return subprocess.CompletedProcess(cmd, 1, b"", b"")
        return real_run(cmd, *a, **kw)

    monkeypatch.setattr(subprocess, "run", fake_run)
    code = _run_doctor(capsys, monkeypatch)
    out = capsys.readouterr().out
    assert code >= 2
    assert "not importable" in out
    assert "pip install -e" in out


def test_neutral_cwd_probe_really_detects_missing_module(tmp_path):
    """The probe code doctor runs must exit non-zero for a module that does not resolve."""
    code = (
        "import importlib.util, sys\n"
        "try:\n"
        "    ok = importlib.util.find_spec('interface.server.does_not_exist') is not None\n"
        "except ImportError:\n"
        "    ok = False\n"
        "sys.exit(0 if ok else 1)\n"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, check=False,
                       env={"PYTHONPATH": str(ROOT)})
    assert r.returncode == 1


def test_serve_reports_import_failure_on_stderr(capsys, monkeypatch):
    from interface.cli import main as cli_main
    monkeypatch.setitem(sys.modules, "interface.server.mcp_server", None)  # forces ImportError
    monkeypatch.setattr(sys, "argv", ["cognirepo", "serve"])
    with pytest.raises(SystemExit) as exc:
        cli_main.main()
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "cannot import the MCP server" in err
    assert sys.executable in err
    assert "cognirepo doctor" in err


@pytest.mark.parametrize("ast_files,summaries_missing", [
    ({}, False),
    ({"empty.py": {"symbols": []}}, False),
    (None, True),
    ({}, True),
])
def test_doctor_counts_empty_repo_checks_as_warnings(capsys, monkeypatch, ast_files, summaries_missing):
    code = _run_doctor(capsys, monkeypatch, ast_files=ast_files, summaries_missing=summaries_missing)
    out = capsys.readouterr().out
    assert code == 1
    assert "warning(s). No errors." in out
    assert "error(s)" not in out


def test_doctor_real_failure_still_exits_two(capsys, monkeypatch):
    code = _run_doctor(capsys, monkeypatch, graph_fail=True, ast_files={}, summaries_missing=True)
    out = capsys.readouterr().out
    assert code == 2
    assert "1 error(s)" in out


# ── exit 0 on a bare install (#305 follow-up) ────────────────────────────────

class TestDoctorBareInstall:
    """No agent MCP config and no optional grammars must not fail or warn a healthy install."""

    @staticmethod
    def _no_grammars(monkeypatch, repo_exts):
        from intelligence.indexer import language_registry
        import interface.cli.main as cli_main
        monkeypatch.setattr(language_registry, "_get_language", lambda ext: None)
        monkeypatch.setattr(cli_main, "_doctor_repo_extensions", lambda root, limit=50000: set(repo_exts))

    def test_no_mcp_config_is_informational_exit_0(self, capsys, monkeypatch):
        code = _run_doctor(capsys, monkeypatch, no_mcp=True)
        out = capsys.readouterr().out
        assert "AI tools" in out and "no agent MCP config" in out
        assert "\u2717  AI tools" not in out
        assert code == 0

    def test_missing_grammars_without_such_files_are_silent(self, capsys, monkeypatch):
        self._no_grammars(monkeypatch, {".py"})
        code = _run_doctor(capsys, monkeypatch)
        out = capsys.readouterr().out
        assert "grammar not installed" not in out
        assert code == 0

    def test_missing_grammar_for_a_language_in_the_repo_warns_once(self, capsys, monkeypatch):
        self._no_grammars(monkeypatch, {".py", ".go", ".ts"})
        code = _run_doctor(capsys, monkeypatch)
        out = capsys.readouterr().out
        assert out.count("grammar not installed") == 1
        assert "Go" in out and "TypeScript" in out and "Rust" not in out.split("grammar not installed")[1].split("\n")[0]
        assert "cognirepo[languages]" in out
        assert code == 1  # a warning, never an error
