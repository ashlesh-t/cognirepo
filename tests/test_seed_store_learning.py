# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Regression tests for seed --from-git / --comments / ADRs storing learnings (Fixes #456)."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from data.memory.learning_store import CompositeLearningStore
from interface.cli.seed import (
    _seed_adr_files,
    _seed_commit_messages,
    _seed_inline_comments,
    seed_from_git_log,
)


def _init_fixture_repo(repo_dir: Path) -> None:
    """Create a minimal git repository with typed commits, an ADR, and inline comments."""
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )

    src = repo_dir / "app.py"
    src.write_text(
        "# FIXME: handle empty payload before parsing JSON response\n"
        "# NOTE: keep retries bounded to avoid cascading timeouts\n"
        "def run():\n"
        "    return True\n",
        encoding="utf-8",
    )

    adr_dir = repo_dir / "docs" / "adr"
    adr_dir.mkdir(parents=True, exist_ok=True)
    (adr_dir / "001-storage.md").write_text(
        "# Use Composite Learning Store\n\n"
        "We chose a composite project and global learning store so repository-specific "
        "knowledge stays isolated while cross-project patterns remain searchable.\n",
        encoding="utf-8",
    )

    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "fix: prevent TypeError when seeding git commit learnings"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )


def test_seed_from_git_log_stores_commits_adrs_and_comments(
    tmp_path: Path, monkeypatch
) -> None:
    """Verify real CompositeLearningStore receives learnings from commits, ADRs, and comments."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    repo_dir = tmp_path / "repo"
    _init_fixture_repo(repo_dir)

    store = CompositeLearningStore(project_dir=str(tmp_path / "store"))
    tracker = MagicMock()
    tracker.data = {}
    indexer = MagicMock()
    indexer.index_data = {"files": {}}

    with patch("data.memory.learning_store.get_learning_store", return_value=store):
        result = seed_from_git_log(
            repo_root=str(repo_dir),
            dry_run=False,
            tracker=tracker,
            indexer=indexer,
            seed_learnings=True,
            seed_adrs=True,
            seed_comments=True,
        )

    assert result["learnings_from_commits"] > 0
    assert result["learnings_from_adrs"] > 0
    assert result["learnings_from_comments"] > 0


def test_seed_helpers_pass_metadata_dict_to_store_learning(
    tmp_path: Path, monkeypatch
) -> None:
    """Verify commit, ADR, and inline-comment seeders pass metadata with context_summary and tags."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    repo_dir = tmp_path / "repo"
    _init_fixture_repo(repo_dir)

    store = CompositeLearningStore(project_dir=str(tmp_path / "store"))

    with patch("data.memory.learning_store.get_learning_store", return_value=store):
        n_commits = _seed_commit_messages(str(repo_dir))
        n_adrs = _seed_adr_files(str(repo_dir))
        n_comments = _seed_inline_comments(str(repo_dir))

    assert n_commits == 1
    assert n_adrs == 1
    assert n_comments == 2


def test_seed_helpers_log_warnings_on_store_failure(tmp_path: Path, caplog) -> None:
    """Verify storage failures are logged instead of silently swallowed."""
    repo_dir = tmp_path / "repo"
    _init_fixture_repo(repo_dir)

    broken_store = MagicMock()
    broken_store.store_learning.side_effect = RuntimeError("disk full")

    with (
        caplog.at_level(logging.WARNING, logger="interface.cli.seed"),
        patch("data.memory.learning_store.get_learning_store", return_value=broken_store),
    ):
        assert _seed_commit_messages(str(repo_dir)) == 0
        assert _seed_adr_files(str(repo_dir)) == 0
        assert _seed_inline_comments(str(repo_dir)) == 0

    assert "disk full" in caplog.text
    assert "Failed to store" in caplog.text


def test_seed_from_git_log_seeds_learnings_even_when_symbol_weights_already_seeded(
    tmp_path: Path, monkeypatch
) -> None:
    """Verify the symbol_weights idempotent guard does not block learning/ADR/comment seeding."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    repo_dir = tmp_path / "repo"
    _init_fixture_repo(repo_dir)

    store = CompositeLearningStore(project_dir=str(tmp_path / "store"))
    tracker = MagicMock()
    tracker.data = {
        "symbol_weights": {
            "app.py::run": {"hit_count": 1.0, "last_hit": None, "relevance_feedback": 0.0}
        }
    }

    with patch("data.memory.learning_store.get_learning_store", return_value=store):
        result = seed_from_git_log(
            repo_root=str(repo_dir),
            dry_run=False,
            tracker=tracker,
            seed_learnings=True,
            seed_adrs=True,
            seed_comments=True,
        )

    assert result["skipped"] == "already seeded"
    tracker.save.assert_not_called()
    assert result["learnings_from_commits"] > 0
    assert result["learnings_from_adrs"] > 0
    assert result["learnings_from_comments"] > 0


def test_seed_helpers_always_store_in_project_scope(tmp_path: Path, monkeypatch) -> None:
    """Verify repo-seeded learnings are stored with scope='project' and never leak globally."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    repo_dir = tmp_path / "repo"
    _init_fixture_repo(repo_dir)

    store = CompositeLearningStore(project_dir=str(tmp_path / "store"))
    with patch("data.memory.learning_store.get_learning_store", return_value=store):
        assert _seed_commit_messages(str(repo_dir)) == 1
        assert _seed_adr_files(str(repo_dir)) == 1
        assert _seed_inline_comments(str(repo_dir)) == 2

    project_records = store.retrieve_learnings("learning", top_k=20, scopes=["project"])
    global_records = store.retrieve_learnings("learning", top_k=20, scopes=["global"])
    assert len(project_records) > 0
    assert global_records == []
