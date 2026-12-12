# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
"""`index-repo <path>` must index <path> into <path>'s own store, never into the caller's."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[1]


@pytest.fixture
def two_repos(tmp_path):
    """Run the real CLI in subprocesses: the bug is in how the store is resolved from the cwd."""
    env = {k: v for k, v in os.environ.items() if k != "COGNIREPO_DIR"}
    env.update(HOME=str(tmp_path / "home"), USERPROFILE=str(tmp_path / "home"), PYTHONPATH=str(_SRC))

    def cli(cwd, *args):
        return subprocess.run([sys.executable, "-m", "interface.cli.main", *args], cwd=cwd, env=env,
                              capture_output=True, text=True, timeout=180, check=False)

    mine, other = tmp_path / "mine", tmp_path / "other repo"
    for repo, module in ((mine, "a.py"), (other, "b.py")):
        repo.mkdir()
        (repo / module).write_text(f"def {module[0]}_fn():\n    return 1\n", encoding="utf-8")
        assert cli(repo, "init", "--non-interactive", "--no-index", "--no-link").returncode == 0
    assert cli(mine, "index-repo", ".", "--no-watch", "--no-embed").returncode == 0
    return cli, mine, other


def _indexed(repo):
    path = repo / ".cognirepo" / "index" / "ast_index.json"
    return sorted(json.loads(path.read_text(encoding="utf-8"))["files"]) if path.exists() else None


def test_indexing_another_path_leaves_the_current_index_alone(two_repos):
    cli, mine, other = two_repos

    res = cli(mine, "index-repo", str(other), "--no-watch", "--no-embed")

    assert res.returncode == 0, res.stderr
    assert _indexed(mine) == ["a.py"]
    assert _indexed(other) == ["b.py"]


def test_files_and_lock_paths_with_another_repo(two_repos):
    """--files is relative to PATH; --remove-lock stays relative to where the command was run."""
    cli, mine, other = two_repos
    assert cli(mine, "index-repo", str(other), "--no-watch", "--no-embed").returncode == 0
    (other / "c.py").write_text("def c_fn():\n    return 3\n", encoding="utf-8")
    (mine / "idx.lock").touch()

    res = cli(mine, "index-repo", str(other), "--files", "c.py", "--no-embed", "--remove-lock", "idx.lock")

    assert res.returncode == 0, res.stderr
    assert _indexed(other) == ["b.py", "c.py"]
    assert _indexed(mine) == ["a.py"]
    assert not (mine / "idx.lock").exists()


@pytest.mark.parametrize("target", ["sub", "missing"])
def test_uninitialised_or_missing_path_changes_nothing(two_repos, target):
    cli, mine, _ = two_repos
    (mine / "sub").mkdir()
    (mine / "sub" / "s.py").write_text("def s_fn():\n    return 1\n", encoding="utf-8")

    res = cli(mine, "index-repo", target, "--no-watch", "--no-embed")

    assert res.returncode == 1
    assert target in res.stderr
    assert _indexed(mine) == ["a.py"]
