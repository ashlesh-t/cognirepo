# pylint: disable=missing-docstring, import-outside-toplevel
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Default skip-dirs must also apply to git-tracked files (COG-28 / #308)."""

from __future__ import annotations

import json
from pathlib import Path

from intelligence.indexer.ast_indexer import _filter_skip_dirs, _SKIP_DIRS
from tests.test_git_non_ascii_paths import (
    _commit_files, _indexed_files, _index, _init_git_repo, _write_py,
)

_FILES = ["src/app.py", "vendor/x.py", "third_party/y.py", "build/z.py", "bin/tool.py",
          "pkg/vendor/deep.py", "vendor.py", "pkg/bin/cli.py", "pkg/logs/logs.py",
          "pkg/env/loader.py", "api/types/build/t.go", "web/node_modules/m.py"]


def _make_repo(repo: Path) -> None:
    _init_git_repo(repo)
    for i, rel in enumerate(_FILES):
        _write_py(repo / rel, f"fn_{i}", i)
    _commit_files(repo, _FILES, "init")


def test_tracked_skip_dirs_not_indexed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    _make_repo(tmp_path)
    _index(tmp_path)
    # dependency dirs are skipped; first-party bin/, build/, logs/, env/ are indexed (COG-132)
    assert _indexed_files() == {"src/app.py", "vendor.py", "build/z.py", "bin/tool.py",
                                "pkg/bin/cli.py", "pkg/logs/logs.py", "pkg/env/loader.py",
                                "api/types/build/t.go"}


def test_unskip_dirs_opts_back_in(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    _make_repo(tmp_path)
    cfg = tmp_path / ".cognirepo" / "config.json"
    cfg.parent.mkdir(exist_ok=True)
    cfg.write_text(json.dumps({"indexing": {"unskip_dirs": ["vendor"]}}), encoding="utf-8")
    _index(tmp_path)
    got = _indexed_files()
    assert "vendor/x.py" in got and "pkg/vendor/deep.py" in got
    assert "web/node_modules/m.py" not in got


def test_config_skip_dirs_still_applies_to_tracked_files(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    _make_repo(tmp_path)
    cfg = tmp_path / ".cognirepo" / "config.json"
    cfg.parent.mkdir(exist_ok=True)
    cfg.write_text(json.dumps({"indexing": {"skip_dirs": ["build"]}}), encoding="utf-8")
    _index(tmp_path)
    got = _indexed_files()
    assert "build/z.py" not in got and "bin/tool.py" in got


def test_filter_matches_directories_only() -> None:
    kept = _filter_skip_dirs({"vendor.py", "a/vendor/b.py", "a/b.py"}, _SKIP_DIRS)
    assert kept == {"vendor.py", "a/b.py"}
