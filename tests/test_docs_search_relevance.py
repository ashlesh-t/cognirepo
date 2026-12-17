# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Regression tests for search_docs relevance ranking and .rst/.txt matching (Fixes #482)."""

from __future__ import annotations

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
    assert all(p == "z_blueprints.md" for p in top_5_paths)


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
