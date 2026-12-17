# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Regression tests for warning when a previously populated Chroma store goes missing (Fixes #485)."""

from __future__ import annotations

import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.vector_db.chroma_adapter import (
    ChromaDBAdapter,
    chroma_had_prior_memories,
    chroma_marker_path,
)


def _fake_chromadb(count: int = 0) -> types.SimpleNamespace:
    col = MagicMock()
    col.count.return_value = count
    col.get.return_value = {"ids": []}
    client = MagicMock()
    client.get_or_create_collection.return_value = col
    return types.SimpleNamespace(PersistentClient=MagicMock(return_value=client))


def test_fresh_repo_open_store_emits_no_warning(tmp_path: Path, monkeypatch, capsys) -> None:
    """Opening a brand-new Chroma store on a fresh repo must not warn."""
    store_path = tmp_path / ".cognirepo" / "vector_db" / "chroma"
    fake_chroma = _fake_chromadb(count=0)
    monkeypatch.setattr("core.vector_db.chroma_adapter._CHROMA_AVAILABLE", True)
    monkeypatch.setattr("core.vector_db.chroma_adapter.chromadb", fake_chroma, raising=False)

    adapter = ChromaDBAdapter(path=str(store_path))

    assert adapter.store_was_missing is False
    assert chroma_had_prior_memories(str(store_path)) is False
    assert "Warning:" not in capsys.readouterr().err


def test_missing_chroma_store_after_prior_memories_warns_on_reopen(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """If vector_db/chroma is missing after memories were previously stored, _open_store must warn."""
    store_path = tmp_path / ".cognirepo" / "vector_db" / "chroma"
    store_path.parent.mkdir(parents=True, exist_ok=True)
    Path(chroma_marker_path(str(store_path))).write_text("1\n", encoding="utf-8")

    fake_chroma = _fake_chromadb(count=0)
    monkeypatch.setattr("core.vector_db.chroma_adapter._CHROMA_AVAILABLE", True)
    monkeypatch.setattr("core.vector_db.chroma_adapter.chromadb", fake_chroma, raising=False)

    adapter = ChromaDBAdapter(path=str(store_path))

    err = capsys.readouterr().err
    assert adapter.store_was_missing is True
    assert "Warning:" in err
    assert "missing" in err.lower()


def test_doctor_warns_only_when_empty_chroma_had_prior_memories(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """`cognirepo doctor` must warn on 0-vector Chroma if memories existed before, and stay quiet on a fresh repo."""
    from interface.cli.main import _cmd_doctor

    chroma_dir = tmp_path / ".cognirepo" / "vector_db" / "chroma"
    chroma_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setitem(sys.modules, "chromadb", _fake_chromadb(count=0))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    def _fake_get_path(rel: str) -> str:
        return str(tmp_path / ".cognirepo" / rel) if rel else str(tmp_path / ".cognirepo")

    with (
        patch("interface.cli.main.get_path", side_effect=_fake_get_path),
        patch("core.config.paths.get_path", side_effect=_fake_get_path),
    ):
        _cmd_doctor(verbose=False)
        fresh_out = capsys.readouterr().out
        assert "was missing or emptied" not in fresh_out

        # Now simulate memories having been stored previously before chroma was lost/recreated empty
        Path(chroma_marker_path(str(chroma_dir))).write_text("1\n", encoding="utf-8")
        _cmd_doctor(verbose=False)
        missing_out = capsys.readouterr().out
        assert "was missing or emptied" in missing_out
