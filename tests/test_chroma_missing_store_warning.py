# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Regression tests for warning when a previously populated Chroma store goes missing or empty (Fixes #485)."""

from __future__ import annotations

import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

from core.vector_db.chroma_adapter import (
    ChromaDBAdapter,
    chroma_had_prior_memories,
    chroma_marker_path,
)


def _fake_chromadb(initial_count: int = 0) -> types.SimpleNamespace:
    state = {"count": initial_count}
    col = MagicMock()
    col.count.side_effect = lambda: state["count"]
    col.get.return_value = {"ids": []}

    def _add(**kwargs) -> None:
        state["count"] += len(kwargs.get("ids", []))

    def _delete(**kwargs) -> None:
        state["count"] = max(0, state["count"] - len(kwargs.get("ids", [])))

    col.add.side_effect = _add
    col.delete.side_effect = _delete
    client = MagicMock()
    client.get_or_create_collection.return_value = col
    return types.SimpleNamespace(PersistentClient=MagicMock(return_value=client), state=state)


def test_fresh_repo_open_store_emits_no_warning(tmp_path: Path, monkeypatch, capsys) -> None:
    """Opening a brand-new Chroma store on a fresh repo must not warn."""
    store_path = tmp_path / ".cognirepo" / "vector_db" / "chroma"
    fake_chroma = _fake_chromadb(initial_count=0)
    monkeypatch.setattr("core.vector_db.chroma_adapter._CHROMA_AVAILABLE", True)
    monkeypatch.setattr("core.vector_db.chroma_adapter.chromadb", fake_chroma, raising=False)

    adapter = ChromaDBAdapter(path=str(store_path))

    assert adapter.store_was_missing is False
    assert adapter.store_warning is None
    assert chroma_had_prior_memories(str(store_path)) is False
    assert "Warning:" not in capsys.readouterr().err


def test_real_write_path_and_existing_populated_store_create_marker(
    tmp_path: Path, monkeypatch
) -> None:
    """Both add()/add_batch() and opening a pre-existing populated store must write the marker."""
    # 1. Real write path via add()
    store_a = tmp_path / "repo_a" / ".cognirepo" / "vector_db" / "chroma"
    fake_a = _fake_chromadb(initial_count=0)
    monkeypatch.setattr("core.vector_db.chroma_adapter._CHROMA_AVAILABLE", True)
    monkeypatch.setattr("core.vector_db.chroma_adapter.chromadb", fake_a, raising=False)

    adapter_a = ChromaDBAdapter(path=str(store_a))
    assert chroma_had_prior_memories(str(store_a)) is False
    adapter_a.add(np.zeros(4, dtype=np.float32), "first memory", 0.8)
    assert chroma_had_prior_memories(str(store_a)) is True

    # 2. Pre-existing populated store opened before any new write
    store_b = tmp_path / "repo_b" / ".cognirepo" / "vector_db" / "chroma"
    fake_b = _fake_chromadb(initial_count=5)
    monkeypatch.setattr("core.vector_db.chroma_adapter.chromadb", fake_b, raising=False)

    adapter_b = ChromaDBAdapter(path=str(store_b))
    assert adapter_b.store_was_missing is False
    assert chroma_had_prior_memories(str(store_b)) is True


def test_missing_and_subsequently_empty_chroma_store_warns_every_open(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Warning must fire both when chroma.sqlite3 is missing and on later opens while empty."""
    store_path = tmp_path / ".cognirepo" / "vector_db" / "chroma"
    store_path.parent.mkdir(parents=True, exist_ok=True)
    Path(chroma_marker_path(str(store_path))).write_text("1\n", encoding="utf-8")

    fake_chroma = _fake_chromadb(initial_count=0)
    monkeypatch.setattr("core.vector_db.chroma_adapter._CHROMA_AVAILABLE", True)
    monkeypatch.setattr("core.vector_db.chroma_adapter.chromadb", fake_chroma, raising=False)

    # First open: sqlite file does not exist yet
    adapter1 = ChromaDBAdapter(path=str(store_path))
    err1 = capsys.readouterr().err
    assert adapter1.store_was_missing is True
    assert "Warning:" in err1
    assert "missing" in err1.lower()
    assert "cognirepo store-memory" in err1
    assert "cognirepo seed" not in err1

    # Simulate chroma.sqlite3 having been created empty by the first open
    (store_path / "chroma.sqlite3").write_bytes(b"")

    # Second open in a later process: sqlite exists, count is still 0 -> must still warn
    adapter2 = ChromaDBAdapter(path=str(store_path))
    err2 = capsys.readouterr().err
    assert adapter2.store_was_missing is True
    assert "Warning:" in err2
    assert "empty" in err2.lower()
    assert "cognirepo store-memory" in err2
    assert "cognirepo seed" not in err2


def test_intentional_delete_emptying_store_clears_marker(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Deleting the last entry via remove() or delete_entries() must clear the marker."""
    store_path = tmp_path / ".cognirepo" / "vector_db" / "chroma"
    fake_chroma = _fake_chromadb(initial_count=0)
    monkeypatch.setattr("core.vector_db.chroma_adapter._CHROMA_AVAILABLE", True)
    monkeypatch.setattr("core.vector_db.chroma_adapter.chromadb", fake_chroma, raising=False)

    adapter = ChromaDBAdapter(path=str(store_path))
    adapter.add(np.zeros(4, dtype=np.float32), "temp memory", 0.5)
    assert chroma_had_prior_memories(str(store_path)) is True

    adapter.delete_entries(["0"])
    assert chroma_had_prior_memories(str(store_path)) is False

    # Re-opening the intentionally emptied store must not warn
    reopened = ChromaDBAdapter(path=str(store_path))
    assert reopened.store_was_missing is False
    assert "Warning:" not in capsys.readouterr().err


def test_doctor_warns_when_chroma_empty_or_missing_after_prior_memories(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """`cognirepo doctor` must warn both when chroma dir is empty and when it is missing if marker exists."""
    from interface.cli.main import _cmd_doctor

    chroma_dir = tmp_path / ".cognirepo" / "vector_db" / "chroma"
    chroma_dir.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setitem(sys.modules, "chromadb", _fake_chromadb(initial_count=0))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    def _fake_get_path(rel: str) -> str:
        return str(tmp_path / ".cognirepo" / rel) if rel else str(tmp_path / ".cognirepo")

    with (
        patch("interface.cli.main.get_path", side_effect=_fake_get_path),
        patch("core.config.paths.get_path", side_effect=_fake_get_path),
    ):
        # Case 1: missing chroma directory WITH marker -> must warn about lost memories & restore hint
        Path(chroma_marker_path(str(chroma_dir))).write_text("1\n", encoding="utf-8")
        _cmd_doctor(verbose=False)
        missing_dir_out = capsys.readouterr().out
        assert "store is missing after memories were previously stored" in missing_dir_out
        assert "Restore vector_db/chroma from backup" in missing_dir_out
        assert "cognirepo store-memory" in missing_dir_out
        assert "cognirepo seed" not in missing_dir_out

        # Case 2: empty chroma directory WITH marker -> must warn about lost memories
        chroma_dir.mkdir(parents=True, exist_ok=True)
        _cmd_doctor(verbose=False)
        empty_dir_out = capsys.readouterr().out
        assert "was missing or emptied" in empty_dir_out
        assert "cognirepo store-memory" in empty_dir_out
        assert "cognirepo seed" not in empty_dir_out

        # Case 3: fresh repo without marker -> no lost-memories warning
        Path(chroma_marker_path(str(chroma_dir))).unlink()
        _cmd_doctor(verbose=False)
        fresh_out = capsys.readouterr().out
        assert "was missing or emptied" not in fresh_out
        assert "store is missing after memories were previously stored" not in fresh_out
