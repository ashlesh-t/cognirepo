# pylint: disable=missing-docstring, redefined-outer-name
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
"""tests/test_org_link_validation.py — org link-repos and init --parent-repo reject bad paths."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest


def _link(tmp_path, a, b):
    graph = str(tmp_path / "org_graph.pkl")
    env = {**os.environ, "COGNIREPO_ORG_GRAPH": graph}
    res = subprocess.run(
        [sys.executable, "-m", "interface.cli.main", "org", "link-repos", str(a), str(b)],
        capture_output=True, text=True, timeout=30, env=env,
    )
    return res, graph


def _snapshot(graph):
    if not os.path.exists(graph):
        return None
    with open(graph, "rb") as fh:
        return fh.read()


@pytest.fixture()
def two_dirs(tmp_path):
    a = tmp_path / "repo_a"
    b = tmp_path / "repo_b"
    a.mkdir()
    b.mkdir()
    return a, b


def test_rejects_nonexistent_path(tmp_path, two_dirs):
    a, _ = two_dirs
    res, graph = _link(tmp_path, a, tmp_path / "missing")
    assert res.returncode != 0
    assert "does not exist" in res.stderr
    assert _snapshot(graph) is None


def test_rejects_file_instead_of_directory(tmp_path, two_dirs):
    a, _ = two_dirs
    f = tmp_path / "notes.txt"
    f.write_text("x")
    res, graph = _link(tmp_path, a, f)
    assert res.returncode != 0
    assert "not a directory" in res.stderr
    assert _snapshot(graph) is None


def test_rejects_self_link(tmp_path, two_dirs):
    a, _ = two_dirs
    res, graph = _link(tmp_path, a, a)
    assert res.returncode != 0
    assert "itself" in res.stderr
    assert _snapshot(graph) is None


def test_rejects_unregistered_repo(tmp_path, two_dirs):
    a, b = two_dirs
    res, graph = _link(tmp_path, a, b)
    assert res.returncode != 0
    assert "not registered" in res.stderr
    assert _snapshot(graph) is None


def _init(tmp_path, parent):
    proj = tmp_path / "proj"
    proj.mkdir(exist_ok=True)
    graph = str(tmp_path / "org_graph.pkl")
    env = {**os.environ, "COGNIREPO_ORG_GRAPH": graph}
    res = subprocess.run(
        [sys.executable, "-m", "interface.cli.main", "init",
         "--no-index", "--non-interactive", "--parent-repo", str(parent)],
        capture_output=True, text=True, timeout=60, env=env, cwd=str(proj),
    )
    return res, proj, graph


def test_init_rejects_nonexistent_parent(tmp_path):
    res, proj, graph = _init(tmp_path, tmp_path / "missing")
    assert res.returncode != 0
    assert "does not exist" in res.stderr
    assert not (proj / ".cognirepo").exists()
    assert _snapshot(graph) is None


def test_init_rejects_file_parent(tmp_path):
    f = tmp_path / "notes.txt"
    f.write_text("x")
    res, proj, graph = _init(tmp_path, f)
    assert res.returncode != 0
    assert "not a directory" in res.stderr
    assert not (proj / ".cognirepo").exists()
    assert _snapshot(graph) is None


def test_init_rejects_self_parent(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir(exist_ok=True)
    res, _, graph = _init(tmp_path, proj)
    assert res.returncode != 0
    assert "own parent" in res.stderr
    assert not (proj / ".cognirepo").exists()
    assert _snapshot(graph) is None

def _init_repo(tmp_path, repo, *extra):
    graph = str(tmp_path / "org_graph.pkl")
    env = {**os.environ, "COGNIREPO_ORG_GRAPH": graph}
    res = subprocess.run(
        [sys.executable, "-m", "interface.cli.main", "init",
         "--no-index", "--non-interactive", *extra],
        capture_output=True, text=True, timeout=60, env=env, cwd=str(repo),
    )
    return res, graph


def test_link_repos_succeeds_when_both_registered(tmp_path, two_dirs):
    a, b = two_dirs
    for repo in (a, b):
        res, _ = _init_repo(tmp_path, repo)
        assert res.returncode == 0, res.stderr
    res, graph = _link(tmp_path, a, b)
    assert res.returncode == 0, res.stderr
    assert "Linked" in res.stdout
    assert os.path.exists(graph)


def test_init_accepts_existing_unregistered_parent(tmp_path, two_dirs):
    parent, child = two_dirs
    res, graph = _init_repo(tmp_path, child, "--parent-repo", str(parent))
    assert res.returncode == 0, res.stderr
    assert (child / ".cognirepo").exists()
    assert os.path.exists(graph)
