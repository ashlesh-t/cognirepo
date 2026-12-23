# pylint: disable=missing-docstring, redefined-outer-name
"""tests/test_cli_error_messages.py — CLI errors name the cause and the exact next command (#535)."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest


def _cli(tmp_path, cwd, *args):
    env = {**os.environ, "COGNIREPO_ORG_GRAPH": str(tmp_path / "org_graph.pkl"), "HOME": str(tmp_path)}
    return subprocess.run(
        [sys.executable, "-m", "interface.cli.main", *args],
        capture_output=True, text=True, timeout=90, env=env, cwd=str(cwd),
    )


def _tree(repo):
    return sorted(
        (os.path.relpath(os.path.join(d, f), repo), os.path.getsize(os.path.join(d, f)))
        for d, _, files in os.walk(repo / ".cognirepo") for f in files
    )


@pytest.fixture()
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    res = _cli(tmp_path, r, "init", "--no-index", "--non-interactive")
    assert res.returncode == 0, res.stderr
    return r


@pytest.mark.parametrize("text", ["", "   "])
def test_store_memory_rejects_empty_text(tmp_path, repo, text):
    before = _tree(repo)
    res = _cli(tmp_path, repo, "store-memory", text)
    assert res.returncode == 2
    assert 'Run: cognirepo store-memory "your note"' in res.stderr
    assert "stored" not in res.stdout
    assert "Traceback" not in res.stderr
    assert _tree(repo) == before


def test_retrieve_memory_rejects_empty_query(tmp_path, repo):
    res = _cli(tmp_path, repo, "retrieve-memory", "")
    assert res.returncode == 2
    assert "Run: cognirepo retrieve-memory" in res.stderr
    assert "Traceback" not in res.stderr


def test_index_repo_missing_path_names_next_command(tmp_path, repo):
    missing = tmp_path / "no" / "such" / "path"
    res = _cli(tmp_path, repo, "index-repo", str(missing))
    assert res.returncode == 1
    assert "not a directory" in res.stderr and str(missing) in res.stderr
    assert "Run: cognirepo index-repo ." in res.stderr


def test_repos_add_file_names_next_command(tmp_path, repo):
    a_file = tmp_path / "notes.txt"
    a_file.write_text("x")
    res = _cli(tmp_path, repo, "repos", "add", str(a_file))
    assert res.returncode == 1
    assert "not a directory" in res.stderr
    assert "Run: cognirepo repos add /path/to/repo" in res.stderr


def test_encrypt_stores_off_says_how_to_turn_it_on(tmp_path, repo):
    res = _cli(tmp_path, repo, "encrypt-stores")
    assert res.returncode == 1
    assert '"encrypt": true' in res.stdout + res.stderr
    assert "docs/CONFIGURATION.md" in res.stdout + res.stderr


@pytest.mark.parametrize("text", ["", "   ", "\n\t"])
def test_mcp_store_memory_tool_rejects_blank_text(monkeypatch, text):
    from interface.tools import store_memory as tool

    def _must_not_run(*_a, **_k):
        raise AssertionError("a blank memory must not reach any store")

    monkeypatch.setattr(tool, "ensure_config_readable", _must_not_run)
    monkeypatch.setattr(tool, "ensure_writable", _must_not_run)
    monkeypatch.setattr(tool, "SemanticMemory", _must_not_run)
    res = tool.store_memory(text)
    assert res["code"] == "empty_text"
    assert "error" in res and "hint" in res
    assert "status" not in res
