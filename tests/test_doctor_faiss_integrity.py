# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Regression tests for plain `cognirepo doctor` detecting corrupt FAISS indexes (Fixes #457)."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

from interface.cli.main import _probe_faiss_index


def test_probe_faiss_index_detects_corrupt_file(tmp_path: Path, monkeypatch) -> None:
    """Corrupt .index bytes must be reported as CORRUPT without mutating the file."""
    corrupt_file = tmp_path / "ast.index"
    corrupt_file.write_bytes(b"\x00\xffnot-a-valid-faiss-index" * 5)

    fake_faiss = types.SimpleNamespace(
        read_index=MagicMock(side_effect=RuntimeError("Error in faiss::read_index: bad header"))
    )
    monkeypatch.setitem(sys.modules, "faiss", fake_faiss)

    ok, detail = _probe_faiss_index(str(corrupt_file), expected_dim=384)

    assert ok is False
    assert "CORRUPT" in detail
    assert corrupt_file.exists()


def test_probe_faiss_index_detects_dimension_mismatch(tmp_path: Path, monkeypatch) -> None:
    """An index whose dimension disagrees with expected_dim must be flagged."""
    idx_file = tmp_path / "ast.index"
    idx_file.write_bytes(b"placeholder")

    fake_idx = types.SimpleNamespace(d=768, ntotal=12)
    fake_faiss = types.SimpleNamespace(read_index=MagicMock(return_value=fake_idx))
    monkeypatch.setitem(sys.modules, "faiss", fake_faiss)

    ok, detail = _probe_faiss_index(str(idx_file), expected_dim=384)

    assert ok is False
    assert "DIMENSION MISMATCH" in detail
    assert "768 != 384" in detail


def test_probe_faiss_index_reports_healthy_index(tmp_path: Path, monkeypatch) -> None:
    """A valid index with matching dimension must pass the integrity probe."""
    idx_file = tmp_path / "ast.index"
    idx_file.write_bytes(b"valid")

    fake_idx = types.SimpleNamespace(d=384, ntotal=42)
    fake_faiss = types.SimpleNamespace(read_index=MagicMock(return_value=fake_idx))
    monkeypatch.setitem(sys.modules, "faiss", fake_faiss)

    ok, detail = _probe_faiss_index(str(idx_file), expected_dim=384)

    assert ok is True
    assert "OK" in detail
    assert "42 vectors" in detail


def test_cmd_doctor_fails_and_suggests_fix_on_corrupt_faiss_index(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Plain `cognirepo doctor` must print an error with `cognirepo doctor --fix` and exit non-zero."""
    from interface.cli.main import _cmd_doctor

    index_dir = tmp_path / ".cognirepo" / "index"
    index_dir.mkdir(parents=True, exist_ok=True)
    ast_json = index_dir / "ast_index.json"
    ast_json.write_text(
        json.dumps({"files": {"app.py": {"symbols": [{"name": "run"}]}}}),
        encoding="utf-8",
    )
    corrupt_index = index_dir / "ast.index"
    corrupt_index.write_bytes(b"corrupt-junk-bytes" * 8)

    fake_faiss = types.SimpleNamespace(
        __version__="1.8.0",
        read_index=MagicMock(side_effect=RuntimeError("corrupt index header")),
    )
    monkeypatch.setitem(sys.modules, "faiss", fake_faiss)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    def _fake_get_path(rel: str) -> str:
        return str(tmp_path / ".cognirepo" / rel) if rel else str(tmp_path / ".cognirepo")

    with (
        patch("interface.cli.main.get_path", side_effect=_fake_get_path),
        patch("core.config.paths.get_path", side_effect=_fake_get_path),
    ):
        exit_code = _cmd_doctor(verbose=False)

    out = capsys.readouterr().out
    assert exit_code != 0
    assert "CORRUPT" in out
    assert "cognirepo doctor --fix" in out
    assert corrupt_index.exists()


def test_cmd_doctor_detects_truncated_real_faiss_index(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Truncating a real faiss.IndexFlatL2(384) file must be caught by plain `cognirepo doctor`."""
    import pytest

    faiss = pytest.importorskip("faiss")
    np = pytest.importorskip("numpy")
    from interface.cli.main import _cmd_doctor

    index_dir = tmp_path / ".cognirepo" / "index"
    index_dir.mkdir(parents=True, exist_ok=True)
    ast_json = index_dir / "ast_index.json"
    ast_json.write_text(
        json.dumps({"files": {"app.py": {"symbols": [{"name": "run"}]}}}),
        encoding="utf-8",
    )

    real_idx = faiss.IndexFlatL2(384)
    real_idx.add(np.zeros((2, 384), dtype="float32"))
    idx_file = index_dir / "ast.index"
    faiss.write_index(real_idx, str(idx_file))

    raw = idx_file.read_bytes()
    truncated = raw[: max(1, len(raw) // 2)]
    idx_file.write_bytes(truncated)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    def _fake_get_path(rel: str) -> str:
        return str(tmp_path / ".cognirepo" / rel) if rel else str(tmp_path / ".cognirepo")

    with (
        patch("interface.cli.main.get_path", side_effect=_fake_get_path),
        patch("core.config.paths.get_path", side_effect=_fake_get_path),
        patch("intelligence.indexer.ast_indexer.get_path", side_effect=_fake_get_path),
    ):
        exit_code = _cmd_doctor(verbose=False)

    out = capsys.readouterr().out
    assert exit_code != 0
    assert "CORRUPT" in out
    assert "cognirepo doctor --fix" in out
    assert idx_file.read_bytes() == truncated


def test_cmd_doctor_suggests_index_repo_for_corrupt_generation_faiss_index(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """A corrupt FAISS index under ast.gen/ must suggest `cognirepo index-repo .` instead of looping on `--fix`."""
    from interface.cli.main import _cmd_doctor

    index_dir = tmp_path / ".cognirepo" / "index"
    gen_dir = index_dir / "ast.gen" / "gen-0001"
    gen_dir.mkdir(parents=True, exist_ok=True)
    ast_json = index_dir / "ast_index.json"
    ast_json.write_text(
        json.dumps({"files": {"app.py": {"symbols": [{"name": "run"}]}}}),
        encoding="utf-8",
    )
    corrupt_gen_index = gen_dir / "ast.index"
    corrupt_gen_index.write_bytes(b"corrupt-gen-bytes" * 8)

    fake_faiss = types.SimpleNamespace(
        __version__="1.8.0",
        read_index=MagicMock(side_effect=RuntimeError("corrupt gen index header")),
    )
    monkeypatch.setitem(sys.modules, "faiss", fake_faiss)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    def _fake_get_path(rel: str) -> str:
        return str(tmp_path / ".cognirepo" / rel) if rel else str(tmp_path / ".cognirepo")

    fake_ast_indexer = types.SimpleNamespace(
        _group_paths=lambda: (
            str(ast_json),
            str(corrupt_gen_index),
            str(gen_dir / "ast_metadata.json"),
        )
    )
    monkeypatch.setitem(sys.modules, "intelligence.indexer.ast_indexer", fake_ast_indexer)

    with (
        patch("interface.cli.main.get_path", side_effect=_fake_get_path),
        patch("core.config.paths.get_path", side_effect=_fake_get_path),
    ):
        exit_code = _cmd_doctor(verbose=False)

    out = capsys.readouterr().out
    assert exit_code != 0
    assert "CORRUPT" in out
    assert "cognirepo index-repo ." in out
    assert "cognirepo doctor --fix" not in out
    assert corrupt_gen_index.exists()
