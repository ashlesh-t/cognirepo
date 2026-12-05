# pylint: disable=missing-docstring, unnecessary-lambda, import-outside-toplevel, too-few-public-methods, duplicate-code
# pylint: disable=redefined-outer-name, unused-argument, broad-exception-caught, protected-access
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Shared pytest fixtures for CogniRepo tests.

Uses a temporary directory for all .cognirepo/ storage so tests are
fully isolated from the developer's real data.

Tests never touch a real OS keychain: those that exercise encryption mock
``keyring`` themselves (see ``tests/test_encryption.py``).
"""
from __future__ import annotations

import gc
import json
import os
import sys
from unittest.mock import MagicMock

import psutil
import pytest
import numpy as np

# Calculate 70% of total RAM for the circuit breaker
_TOTAL_RAM = psutil.virtual_memory().total
_MEMORY_LIMIT_BYTES = int(_TOTAL_RAM * 0.7)
_MEMORY_LIMIT_GB = _MEMORY_LIMIT_BYTES / (1024 ** 3)
_proc = psutil.Process(os.getpid())


@pytest.fixture(autouse=True, scope="session")
def mock_embeddings():
    """
    Globally mock fastembed to prevent ONNX model downloads/loading in tests.
    Returns deterministic one-hot vectors based on keywords to ensure 
    predictable ranking for tests that rely on similarity.
    """
    import numpy as np

    with MagicMock() as mock_engine:
        def fake_embed(texts, batch_size=256, **_kw):
            results = []
            # List of keywords that tests look for. 
            # Order matters: we pick the FIRST matching keyword to define the vector.
            keywords = [
                "jwt", "auth", "authentication", "docker", "python", 
                "memory", "graph", "context", "store", "retrieve", 
                "implementation", "setup", "verify", "token"
            ]
            
            for text in texts:
                vec = np.zeros(384, dtype="float32")
                found = False
                for i, kw in enumerate(keywords):
                    if kw in text.lower():
                        # One-hot encoding for the keyword
                        vec[i] = 1.0
                        found = True
                        break
                
                if not found:
                    # Fallback for texts with no keywords: use hash of first char
                    if text:
                        idx = (ord(text[0]) % 100) + len(keywords)
                        vec[idx] = 1.0
                    else:
                        vec[0] = 1.0
                
                results.append(vec)
            return iter(results)

        mock_engine.embed.side_effect = fake_embed
        
        with MagicMock() as mock_class:
            mock_class.return_value = mock_engine
            
            # Patch fastembed.TextEmbedding
            with pytest.MonkeyPatch().context() as mp:
                try:
                    import fastembed
                    mp.setattr("fastembed.TextEmbedding", mock_class)
                except ImportError:
                    pass
                yield


@pytest.fixture(autouse=True)
def memory_circuit_breaker():
    """Abort test session if process RSS exceeds 70% of total RAM."""
    rss_bytes = _proc.memory_info().rss
    if rss_bytes >= _MEMORY_LIMIT_BYTES:
        pytest.exit(
            f"Memory circuit breaker: {rss_bytes / 1024**3:.2f} GB >= {_MEMORY_LIMIT_GB:.2f} GB (70% RAM). "
            "Aborting to prevent system crash.",
            returncode=3,
        )
    yield
    gc.collect()


@pytest.fixture(autouse=True)
def _reset_singletons():
    """
    Reset module-level singletons that accumulate memory across tests.

    Each test gets isolated tmp_path storage, but Python module globals
    (FAISS indices, BM25 corpora, hybrid caches, learning store, circuit
    breaker) persist for the process lifetime. Nulling them here lets
    CPython and C-extension allocators reclaim memory before the next test.
    """
    yield
    _null_attrs = [
        # (module_path, attr_name, reset_value)
        ("data.memory.embeddings",        "MODEL",       None),
        ("data.memory.circuit_breaker",   "_BREAKER",    None),
        ("data.memory.episodic_memory",   "_BM25_CORPUS", None),
        ("data.memory.episodic_memory",   "_BM25_INDEX",  None),
        ("data.memory.learning_store",    "_STORE",      None),
        ("intelligence.retrieval.hybrid",         "_HYBRID_CACHE", {}),
        ("intelligence.retrieval.hybrid",         "_IN_FLIGHT",   {}),
        # Reset MCP server singletons so tests don't share state across execution order
        ("interface.server.mcp_server",        "_GRAPH",      None),
        ("interface.server.mcp_server",        "_INDEXER",    None),
    ]
    for _mod_path, _attr, _reset_val in _null_attrs:
        try:
            import importlib
            _mod = importlib.import_module(_mod_path)
            if hasattr(_mod, _attr):
                setattr(_mod, _attr, _reset_val)
        except Exception:  # pylint: disable=broad-except
            pass

    gc.collect()


# Secrets generated at import time — never stored as literals in source.
_TEST_PASSWORD = "changeme-test"
_TEST_PROJECT_ID = "test-project-00000000-0000-0000-0000"


@pytest.fixture
def real_path_install():
    """Opt out of ``_hermetic_path_install``: the test resolves/probes the PATH ``cognirepo``."""


@pytest.fixture(autouse=True)
def _hermetic_path_install(request, monkeypatch):
    """`cognirepo doctor` probes the interpreter behind the `cognirepo` on PATH (COGNIREPO-124).

    Which one that is — and whether it is stale — depends on the machine running the tests, and
    a new warning changes doctor's exit code (0 healthy / 1 warnings / 2 errors). Without this,
    every doctor test fails on a dev box with an old pipx install. Tests that exercise the
    PATH check request the ``real_path_install`` fixture instead.
    """
    if "real_path_install" in request.fixturenames:
        return
    from interface.cli import install_probe
    monkeypatch.setattr(install_probe, "resolve_cli_interpreter", lambda *_a, **_k: None)


@pytest.fixture
def real_watcher_spawn():
    """Opt out of ``_no_real_watcher_spawn``: the test really starts a background watcher."""


@pytest.fixture(autouse=True)
def _no_real_watcher_spawn(request, monkeypatch):
    """``cognirepo init`` / ``index-repo --daemon`` start a background watcher process.

    Run from a test — in-process OR as a ``subprocess`` the test launches — they leave a real daemon
    behind, watching a temp dir that pytest deletes: the suite itself was the source of the "leaked
    `init` processes" (80 of them, ~40 MB each, days old) in COGNIREPO-119. ``COGNIREPO_NO_WATCHER``
    is inherited by child processes, which patching ``_start_watcher`` could not reach. Tests of the
    daemon path request ``real_watcher_spawn`` and must stop what they start.
    """
    if "real_watcher_spawn" in request.fixturenames:
        return
    monkeypatch.setenv("COGNIREPO_NO_WATCHER", "1")


@pytest.fixture
def real_process_scan():
    """Opt out of ``_hermetic_process_scan``: the test scans the real /proc."""


@pytest.fixture(autouse=True)
def _hermetic_process_scan(request, monkeypatch):
    """`cognirepo doctor` reports stale cognirepo processes on the host (COGNIREPO-119). A dev box
    that has some would turn every doctor test into a warning (exit 1), so scan nothing by default."""
    if "real_process_scan" in request.fixturenames:
        return
    from interface.cli import proc_scan
    monkeypatch.setattr(proc_scan, "scan", lambda *_a, **_k: [])


@pytest.fixture(autouse=True)
def _isolated_org_graph(tmp_path, monkeypatch):
    """Point the org graph (and its lock) at a per-test temp file.

    The suite used to write to the developer's REAL ``~/.cognirepo/org_graph.pkl``: every run added
    its fixture repos (``a0``, ``myrepo``, ``/tmp/pytest-…``) to it — 205 of them were found in one
    checkout — flooding ``cognirepo doctor`` with "Org member … index not found" and making parallel
    workers contend on the one real-home lock. Tests that need a specific path set the variable
    themselves (a later ``monkeypatch.setenv`` wins).
    """
    monkeypatch.setenv("COGNIREPO_ORG_GRAPH", str(tmp_path / "org" / "org_graph.pkl"))


@pytest.fixture(autouse=True)
def _strict_lock_order(monkeypatch):
    """Every test runs with COGNIREPO_LOCK_STRICT=1: taking a second, different store lock while
    holding one raises LockOrderError (COGNIREPO-141). Run over the whole suite when it was
    introduced, no code path nested two store locks; this keeps it that way."""
    monkeypatch.setenv("COGNIREPO_LOCK_STRICT", "1")


@pytest.fixture(autouse=True)
def isolated_cognirepo(tmp_path, monkeypatch):
    """
    Redirect all .cognirepo/ and vector_db/ paths to a temp directory.
    Every test gets a fresh, empty store.

    Secrets are injected as env vars — no keychain access required in tests.
    """
    from core.config.paths import set_cognirepo_dir, set_global_dir
    set_cognirepo_dir(str(tmp_path / ".cognirepo"))
    set_global_dir(str(tmp_path / ".cognirepo-global"))

    # Change CWD so relative paths land in tmp
    monkeypatch.chdir(tmp_path)

    # A developer's own gateway must not leak into a test (it would add a provider and change routing)
    for _var in ("COGNIREPO_GATEWAY_BASE_URL", "COGNIREPO_GATEWAY_API_KEY", "COGNIREPO_GATEWAY_PREFER"):
        monkeypatch.delenv(_var, raising=False)

    # Inject secrets via env vars (mirrors CI / Docker behaviour)

    # Create required subdirectories
    for d in [
        ".cognirepo/memory",
        ".cognirepo/graph",
        ".cognirepo/index",
        ".cognirepo/sessions",
        ".cognirepo/vector_db",
        "server",
        "adapters",
    ]:
        os.makedirs(d, exist_ok=True)

    # Write minimal config — no secrets in config (they live in env vars above)
    config = {
        "project_id": _TEST_PROJECT_ID,
        "api_url": "http://localhost:8080",
        "storage": {"encrypt": False},
        "retrieval_weights": {"vector": 0.5, "graph": 0.3, "behaviour": 0.2},
        "models": {
            "QUICK":    {"provider": "grok",      "model": "grok-beta"},
            "STANDARD": {"provider": "gemini",    "model": "gemini-2.0-flash"},
            "COMPLEX":  {"provider": "gemini",    "model": "gemini-2.0-flash"},
            "EXPERT":   {"provider": "anthropic", "model": "claude-sonnet-4-6"},
        },
    }
    with open(".cognirepo/config.json", "w", encoding="utf-8") as f:
        json.dump(config, f)

    yield tmp_path

    # A SqliteGraph a test mutated without save()/close() holds an open transaction and a 5s idle-commit
    # timer; left alone it fires during a later test in the same xdist worker (#342). Only touch the
    # module if something imported it — don't pay for (or trigger) the import otherwise.
    _sqlite_graph = sys.modules.get("data.graph.sqlite_graph")
    if _sqlite_graph is not None:
        for _g in list(_sqlite_graph._OPEN):  # pylint: disable=protected-access
            try:
                _g.close()
            except Exception:  # pylint: disable=broad-except
                pass


@pytest.fixture
def test_password():
    """Return the plaintext password used in the isolated test config."""
    return _TEST_PASSWORD
