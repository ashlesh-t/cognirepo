# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Regression tests for search_docs relevance ranking and .rst/.txt matching (Fixes #482)."""

from __future__ import annotations

import itertools
import os
from pathlib import Path
from unittest.mock import patch

from intelligence.retrieval.docs_search import search_docs


def test_search_docs_ranks_high_occurrence_file_above_alphabetically_earlier_files(
    tmp_path: Path, monkeypatch
) -> None:
    """A doc with many mentions of the query must rank ahead of earlier-named single-mention docs."""
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()

    for letter in ("a", "b", "c", "d", "e", "f"):
        (docs_dir / f"{letter}.md").write_text(
            f"# Note {letter}\nSee blueprint overview.\n",
            encoding="utf-8",
        )

    many_lines = ["# Blueprints Guide\n"] + [
        f"Blueprint detail line {i} explaining blueprint usage.\n" for i in range(15)
    ]
    (docs_dir / "z_blueprints.md").write_text("".join(many_lines), encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    with patch("intelligence.retrieval.docs_search._ast_index_file", return_value=str(tmp_path / "missing.json")):
        results = search_docs("blueprint")

    assert results, "Expected text matches for 'blueprint'"
    top_5_paths = [os.path.basename(r["path"]) for r in results[:5]]
    assert top_5_paths[0] == "z_blueprints.md"
    assert len(set(top_5_paths)) > 1, "Other matching files should also appear in top_k"
    assert "a.md" in top_5_paths

    # Snippets from the same file must not emit overlapping context windows.
    z_lines = [r["line"] for r in results if os.path.basename(r["path"]) == "z_blueprints.md"]
    assert len(z_lines) >= 2
    for prev, curr in itertools.pairwise(z_lines):
        assert curr - prev > 2


def test_search_docs_matches_rst_and_txt_files(tmp_path: Path, monkeypatch) -> None:
    """Text search must cover .rst and .txt documentation files in addition to .md."""
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()

    (docs_dir / "guide.rst").write_text(
        "Blueprints\n==========\n\nConfigure blueprint routes here.\n",
        encoding="utf-8",
    )
    (docs_dir / "notes.txt").write_text(
        "Quick blueprint reference note.\n",
        encoding="utf-8",
    )

    monkeypatch.chdir(tmp_path)
    with patch("intelligence.retrieval.docs_search._ast_index_file", return_value=str(tmp_path / "missing.json")):
        results = search_docs("blueprint")

    matched_names = {os.path.basename(r["path"]) for r in results}
    assert "guide.rst" in matched_names
    assert "notes.txt" in matched_names


def test_search_docs_skips_generated_and_nondoc_txt_files(tmp_path: Path, monkeypatch) -> None:
    """Generated dirs (*.egg-info, build, dist, .tox) and non-doc .txt files must be ignored."""
    egg_info = tmp_path / "cognirepo.egg-info"
    egg_info.mkdir()
    (egg_info / "SOURCES.txt").write_text(
        "\n".join(f"src/auth/module_{i}.py" for i in range(25)),
        encoding="utf-8",
    )
    (tmp_path / "requirements.txt").write_text("authlib==1.0\n" * 10, encoding="utf-8")
    (tmp_path / "requirements-dev.txt").write_text("pytest-auth==1.0\n" * 10, encoding="utf-8")
    (tmp_path / "CMakeLists.txt").write_text("project(auth_service)\n" * 10, encoding="utf-8")

    build_dir = tmp_path / "build"
    build_dir.mkdir()
    (build_dir / "generated.txt").write_text("auth build artifact\n" * 10, encoding="utf-8")

    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "auth_notes.txt").write_text("How auth tokens are issued.\n", encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    with patch("intelligence.retrieval.docs_search._ast_index_file", return_value=str(tmp_path / "missing.json")):
        results = search_docs("auth")

    matched_paths = [r["path"].replace("\\", "/") for r in results]
    assert len(matched_paths) == 1
    assert matched_paths[0].endswith("docs/auth_notes.txt")
