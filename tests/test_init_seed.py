# pylint: disable=missing-docstring, unnecessary-lambda, import-outside-toplevel, too-few-public-methods, duplicate-code
# pylint: disable=redefined-outer-name, unused-argument, broad-exception-caught, protected-access
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tests/test_init_seed.py — A2.1 init UX and A2.2 git-seed tests.
"""
from __future__ import annotations

import json
import os

import pytest


# ── A2.1 init ─────────────────────────────────────────────────────────────────

class TestInitProject:
    def test_gitignore_is_created(self):
        from interface.cli.init_project import init_project
        init_project(no_index=True, interactive=False, non_interactive=True)
        assert os.path.exists(".cognirepo/.gitignore")

    def test_gitignore_content(self):
        from interface.cli.init_project import init_project
        init_project(no_index=True, interactive=False, non_interactive=True)
        with open(".cognirepo/.gitignore", encoding="utf-8") as f:
            content = f.read()
        # Blanket pattern: everything is excluded, only .gitignore is whitelisted
        assert "*" in content
        assert "!.gitignore" in content

    def test_config_json_created(self):
        from interface.cli.init_project import init_project
        init_project(no_index=True, interactive=False, non_interactive=True)
        assert os.path.exists(".cognirepo/config.json")
        with open(".cognirepo/config.json", encoding="utf-8") as f:
            data = json.load(f)
        # Secrets no longer live in config — project_id and model key must be present
        assert "project_id" in data
        assert "model" in data
        assert "storage" in data

    def test_no_index_returns_none_triple(self):
        from interface.cli.init_project import init_project
        result = init_project(no_index=True, interactive=False, non_interactive=True)
        assert result == (None, None, None)

    def test_idempotent_project_id_preserved(self):
        """Re-running init must not regenerate the project_id."""
        from interface.cli.init_project import init_project
        init_project(no_index=True, interactive=False, non_interactive=True)
        with open(".cognirepo/config.json", encoding="utf-8") as f:
            original_id = json.load(f)["project_id"]
        init_project(no_index=True, interactive=False, non_interactive=True)
        with open(".cognirepo/config.json", encoding="utf-8") as f:
            current_id = json.load(f)["project_id"]
        assert current_id == original_id

    def test_no_secrets_in_config_when_keyring_available(self, monkeypatch):
        """Config must not contain password_hash or jwt_secret (removed in v0.2)."""
        from interface.cli.init_project import init_project
        init_project(no_index=True, interactive=False, non_interactive=True)
        with open(".cognirepo/config.json", encoding="utf-8") as f:
            data = json.load(f)
        assert "password_hash" not in data
        assert "jwt_secret" not in data

    def test_prompt_n_returns_none_triple(self, monkeypatch):
        """--no-index skips indexing and returns (None, None, None)."""
        from interface.cli.init_project import init_project
        result = init_project(no_index=True, interactive=False, non_interactive=True)
        assert result == (None, None, None)

    def test_prompt_no_returns_none_triple(self, monkeypatch):
        """no_index=True is the canonical way to skip indexing (prompt was removed)."""
        from interface.cli.init_project import init_project
        result = init_project(no_index=True, interactive=False, non_interactive=True)
        assert result == (None, None, None)

    def test_scaffold_dirs_created(self):
        from interface.cli.init_project import init_project
        init_project(no_index=True, interactive=False, non_interactive=True)
        for d in (".cognirepo/memory", ".cognirepo/index", ".cognirepo/graph", ".cognirepo/vector_db"):
            assert os.path.isdir(d)


# ── A2.2 seed ─────────────────────────────────────────────────────────────────

class TestSeedFromGitLog:
    def test_returns_dict(self):
        from interface.cli.seed import seed_from_git_log
        result = seed_from_git_log(dry_run=True)
        assert isinstance(result, dict)

    def test_non_git_dir_returns_skipped(self, tmp_path, monkeypatch):
        """In a directory with no git repo, seed should fail silently."""
        monkeypatch.chdir(tmp_path)
        # tmp_path has no .cognirepo; create minimal dirs
        os.makedirs(".cognirepo/graph", exist_ok=True)
        os.makedirs("vector_db", exist_ok=True)
        from interface.cli.seed import seed_from_git_log
        result = seed_from_git_log()
        # Should be skipped — no error raised to user
        assert "skipped" in result

    def test_already_seeded_is_idempotent(self):
        from data.graph.knowledge_graph import KnowledgeGraph
        from data.graph.behaviour_tracker import BehaviourTracker
        from interface.cli.seed import seed_from_git_log

        kg = KnowledgeGraph()
        tracker = BehaviourTracker(graph=kg)
        # Pre-populate weights so it looks already seeded
        tracker.data["symbol_weights"]["some::symbol"] = {
            "hit_count": 1.0, "last_hit": None, "relevance_feedback": 0.0
        }

        result = seed_from_git_log(tracker=tracker)
        assert result.get("skipped") == "already seeded"

    def test_dry_run_writes_nothing(self):
        from data.graph.knowledge_graph import KnowledgeGraph
        from data.graph.behaviour_tracker import BehaviourTracker
        from interface.cli.seed import seed_from_git_log

        kg = KnowledgeGraph()
        tracker = BehaviourTracker(graph=kg)
        seed_from_git_log(dry_run=True, tracker=tracker)
        # Weights should still be empty — nothing written
        assert not tracker.data.get("symbol_weights")

    def test_seed_in_git_repo_populates_weights(self):
        """In the actual cognirepo git repo, seeding should produce entries."""
        import subprocess
        # Verify we can reach a git repo
        proc = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            pytest.skip("no git repo available")

        from data.graph.knowledge_graph import KnowledgeGraph
        from data.graph.behaviour_tracker import BehaviourTracker
        from intelligence.indexer.ast_indexer import ASTIndexer
        from interface.cli.seed import seed_from_git_log

        # Use the real cognirepo root
        import pathlib
        repo_root = str(pathlib.Path(__file__).parent.parent)

        kg = KnowledgeGraph()
        tracker = BehaviourTracker(graph=kg)
        indexer = ASTIndexer(graph=kg)
        indexer.load()

        result = seed_from_git_log(repo_root=repo_root, tracker=tracker, indexer=indexer)
        # Either seeded some entries or skipped (already seeded)
        assert "seeded" in result or "skipped" in result
        if result.get("seeded", 0) > 0:
            assert len(tracker.data.get("symbol_weights", {})) > 0


class TestDotenvGitignore:
    def test_env_gets_ignored_in_fresh_git_repo(self, tmp_path, monkeypatch):
        from interface.cli.init_project import _seed_dotenv
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".git").mkdir()
        _seed_dotenv()
        assert (tmp_path / ".env").exists()
        assert ".env" in (tmp_path / ".gitignore").read_text().splitlines()

    def test_existing_gitignore_is_appended_not_overwritten_and_no_duplicates(self, tmp_path, monkeypatch):
        from interface.cli.init_project import _seed_dotenv
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".git").mkdir()
        (tmp_path / ".gitignore").write_text("node_modules")
        _seed_dotenv()
        (tmp_path / ".env").unlink()
        _seed_dotenv()
        lines = (tmp_path / ".gitignore").read_text().splitlines()
        assert lines == ["node_modules", ".env"]

    def test_no_gitignore_written_outside_git_repo(self, tmp_path, monkeypatch):
        from interface.cli.init_project import _seed_dotenv
        monkeypatch.chdir(tmp_path)
        _seed_dotenv()
        assert not (tmp_path / ".gitignore").exists()

    def test_env_gets_ignored_from_a_subfolder_of_a_git_repo(self, tmp_path, monkeypatch):
        from interface.cli.init_project import _seed_dotenv
        (tmp_path / ".git").mkdir()
        service_folder = tmp_path / "services" / "api"
        service_folder.mkdir(parents=True)
        monkeypatch.chdir(service_folder)
        _seed_dotenv()
        assert ".env" in (service_folder / ".gitignore").read_text().splitlines()

    def test_gitignore_that_is_not_utf8_does_not_abort_init(self, tmp_path, monkeypatch):
        from interface.cli.init_project import _seed_dotenv
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".git").mkdir()
        raw_bytes = b"caf\xe9\n"
        (tmp_path / ".gitignore").write_bytes(raw_bytes)
        _seed_dotenv()
        assert (tmp_path / ".env").exists()
        assert (tmp_path / ".gitignore").read_bytes() == raw_bytes

    def test_crlf_gitignore_keeps_its_line_endings(self, tmp_path, monkeypatch):
        from interface.cli.init_project import _seed_dotenv
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".git").mkdir()
        (tmp_path / ".gitignore").write_bytes(b"node_modules\r\nbuild")
        _seed_dotenv()
        assert (tmp_path / ".gitignore").read_bytes() == b"node_modules\r\nbuild\r\n.env\r\n"
