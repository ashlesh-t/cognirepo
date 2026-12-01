# pylint: disable=missing-docstring, import-outside-toplevel
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Non-ASCII and spaced git paths must be indexed (COG-30 / #299)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from data.graph.knowledge_graph import KnowledgeGraph
from intelligence.indexer.ast_indexer import ASTIndexer, _ast_index_file, _git_tracked_files


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _init_git_repo(repo: Path) -> None:
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    # Reproduce the issue: default core.quotepath escapes non-ASCII names
    # unless ls-files / diff is called with -z.
    _git(repo, "config", "core.quotepath", "true")


def _write_py(path: Path, fn_name: str, value: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"def {fn_name}():\n    return {value}\n", encoding="utf-8")


def _commit_files(repo: Path, rel_paths: list[str], message: str) -> None:
    _git(repo, "add", "--", *rel_paths)
    _git(repo, "commit", "-m", message)


def _index(repo: Path) -> ASTIndexer:
    indexer = ASTIndexer(graph=KnowledgeGraph())
    indexer.index_repo(str(repo), embed=False)
    return indexer


def _indexed_files() -> set[str]:
    data = json.loads(Path(_ast_index_file()).read_text(encoding="utf-8"))
    return set(data.get("files", {}).keys())


def _assert_symbol(indexer: ASTIndexer, name: str, rel_file: str) -> None:
    matches = indexer.lookup_symbol(name)
    assert matches, f"expected lookup_symbol to find {name}"
    assert any(m.get("file") == rel_file for m in matches), matches


def test_git_tracked_files_preserves_non_ascii_and_spaces(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _write_py(tmp_path / "ファイル.py", "japanese_file_fn", 1)
    _write_py(tmp_path / "emoji🙂.py", "emoji_file_fn", 2)
    _write_py(tmp_path / "dir with spaces" / "spaced file.py", "spaced_file_fn", 3)
    _commit_files(
        tmp_path,
        ["ファイル.py", "emoji🙂.py", "dir with spaces/spaced file.py"],
        "initial",
    )

    tracked = _git_tracked_files(str(tmp_path))
    assert tracked == {
        "ファイル.py",
        "emoji🙂.py",
        "dir with spaces/spaced file.py",
    }


def test_index_repo_and_lookup_symbol_non_ascii_paths(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _write_py(tmp_path / "ファイル.py", "japanese_file_fn", 1)
    _write_py(tmp_path / "emoji🙂.py", "emoji_file_fn", 2)
    _write_py(tmp_path / "dir with spaces" / "spaced file.py", "spaced_file_fn", 3)
    _commit_files(
        tmp_path,
        ["ファイル.py", "emoji🙂.py", "dir with spaces/spaced file.py"],
        "initial",
    )

    indexer = _index(tmp_path)

    assert "ファイル.py" in _indexed_files()
    assert "emoji🙂.py" in _indexed_files()
    assert "dir with spaces/spaced file.py" in _indexed_files()

    _assert_symbol(indexer, "japanese_file_fn", "ファイル.py")
    _assert_symbol(indexer, "emoji_file_fn", "emoji🙂.py")
    _assert_symbol(indexer, "spaced_file_fn", "dir with spaces/spaced file.py")


def test_cli_index_repo_changed_only_non_ascii_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from interface.cli.main import main as cli_main

    _init_git_repo(tmp_path)
    jp_file = tmp_path / "ファイル.py"
    deleted_file = tmp_path / "削除🙂.py"
    _write_py(jp_file, "japanese_v1", 1)
    _write_py(deleted_file, "deleted_fn", 0)
    _commit_files(tmp_path, ["ファイル.py", "削除🙂.py"], "initial")

    monkeypatch.setattr("sys.argv", ["cognirepo", "index-repo", ".", "--no-embed", "--no-watch"])
    cli_main()

    _write_py(jp_file, "japanese_v2", 2)
    _write_py(tmp_path / "emoji🙂.py", "emoji_untracked_fn", 3)
    _write_py(tmp_path / "dir with spaces" / "spaced file.py", "spaced_untracked_fn", 4)
    deleted_file.unlink()

    monkeypatch.setattr(
        "sys.argv",
        ["cognirepo", "index-repo", ".", "--changed-only", "--no-embed", "--no-watch"],
    )
    cli_main()

    indexed = _indexed_files()
    assert "ファイル.py" in indexed
    assert "emoji🙂.py" in indexed
    assert "dir with spaces/spaced file.py" in indexed

    indexer = ASTIndexer(graph=KnowledgeGraph())
    indexer.load()
    _assert_symbol(indexer, "japanese_v2", "ファイル.py")
    _assert_symbol(indexer, "emoji_untracked_fn", "emoji🙂.py")
    _assert_symbol(indexer, "spaced_untracked_fn", "dir with spaces/spaced file.py")
    # Deletions are tombstoned immediately and hidden from lookup; the AST
    # record may remain until the tombstone grace window passes (#169).
    assert indexer.lookup_symbol("deleted_fn") == []
    assert indexer.lookup_symbol("japanese_v1") == []
