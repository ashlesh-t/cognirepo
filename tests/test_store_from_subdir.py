# pylint: disable=missing-docstring, redefined-outer-name, protected-access
# SPDX-FileCopyrightText: 2026 Ashlesh T
# SPDX-License-Identifier: MIT
"""A repo's .cognirepo is found from any subdirectory, like git does (COG-92)."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core.config import paths

_SRC = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.delenv("COGNIREPO_DIR", raising=False)
    monkeypatch.setattr(paths, "_OVERRIDE_DIR", None)
    monkeypatch.setattr(paths, "_UPWARD_SEARCH", True)


def _repo(root: Path) -> Path:
    (root / ".git").mkdir(parents=True)
    (root / ".cognirepo").mkdir()
    (root / "src" / "pkg").mkdir(parents=True)
    return root


def test_subdirectory_resolves_to_the_repo_store(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    monkeypatch.chdir(repo / "src" / "pkg")
    assert paths.get_cognirepo_dir() == str(repo / ".cognirepo")
    assert paths.get_path("config.json") == str(repo / ".cognirepo" / "config.json")


def test_nearest_store_wins_for_a_nested_store(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    (repo / "src" / ".cognirepo").mkdir()
    monkeypatch.chdir(repo / "src" / "pkg")
    assert paths.get_cognirepo_dir() == str(repo / "src" / ".cognirepo")


def test_search_stops_at_the_git_root(tmp_path, monkeypatch):
    outer = _repo(tmp_path / "outer")
    inner = outer / "vendored"
    (inner / ".git").mkdir(parents=True)
    monkeypatch.chdir(inner)
    assert paths.find_local_store(str(inner)) is None      # the outer repo's store is not adopted


def test_no_git_root_means_no_upward_search(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    (proj / ".cognirepo").mkdir(parents=True)
    sub = proj / "a" / "b"
    sub.mkdir(parents=True)
    monkeypatch.chdir(sub)
    assert paths.find_local_store(str(sub)) is None


def test_the_global_home_store_is_never_a_repo_store(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".git").mkdir(parents=True)
    (home / ".cognirepo").mkdir()
    (home / "work").mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    assert paths.find_local_store(str(home / "work")) is None


def test_upward_search_can_be_switched_off(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    monkeypatch.chdir(repo / "src")
    paths.set_upward_search(False)
    assert paths.find_local_store(str(repo / "src")) is None


def test_cli_from_a_subdirectory_uses_the_repo_store(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "COGNIREPO_DIR"}
    env.update(HOME=str(tmp_path / "home"), PYTHONPATH=str(_SRC))

    def cli(cwd, *args):
        return subprocess.run([sys.executable, "-m", "interface.cli.main", *args], cwd=cwd, env=env,
                              capture_output=True, text=True, timeout=180, check=False)

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "a.py").write_text("def top_fn():\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    assert cli(repo, "init", "--non-interactive", "--no-index", "--no-link").returncode == 0
    assert cli(repo, "index-repo", ".", "--no-watch", "--no-embed").returncode == 0
    res = cli(repo / "src", "lookup-symbol", "top_fn")
    assert res.returncode == 0 and "a.py" in res.stdout, res.stderr
    res = cli(repo / "src", "ask", "where is top_fn")             # the ask router reads the same store
    assert res.returncode == 0 and "a.py" in res.stdout, res.stdout + res.stderr
    # index-repo from a subdirectory must NOT write into the parent's store
    before = (repo / ".cognirepo" / "index" / "ast_index.json").read_bytes()
    cli(repo / "src", "index-repo", ".", "--no-watch", "--no-embed")
    assert (repo / ".cognirepo" / "index" / "ast_index.json").read_bytes() == before
    storage = tmp_path / "home" / ".cognirepo" / "storage"        # the old fallback wrote here
    assert not [p for p in storage.rglob("*") if p.is_file()]      # empty dirs are a get_path side effect


_SERVE_PROBE = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
import interface.cli.main as cli
seen = []
cli._start_watcher_bg = seen.append          # record the watcher root instead of starting a thread
from interface.server import mcp_server
mcp_server._prepare_runtime(*sys.argv[2:])
from intelligence.indexer.ast_indexer import ASTIndexer
from intelligence.indexer.file_watcher import find_stale_paths
from data.graph.knowledge_graph import KnowledgeGraph
idx = ASTIndexer(graph=KnowledgeGraph()); idx.load()
files = idx.index_data.get("files", {})
_, removed = find_stale_paths(seen[0], files)
_, removed_if_subdir = find_stale_paths(os.path.join(seen[0], "src"), files)
print(json.dumps({"watch": seen, "cwd": os.getcwd(), "files": sorted(files),
                  "removed": removed, "removed_if_subdir": removed_if_subdir}))
"""


@pytest.mark.parametrize("via_project_dir", [False, True])
def test_serve_from_a_subdirectory_leaves_the_repo_index_intact(tmp_path, via_project_dir):
    """Review of #437: `serve` in repo/src found repo/.cognirepo but rooted its watcher at repo/src,
    so the start-up catch-up saw every indexed path outside src/ as deleted and removed it."""
    import json
    env = {k: v for k, v in os.environ.items() if k not in ("COGNIREPO_DIR", "COGNIREPO_NO_WATCHER")}
    env.update(HOME=str(tmp_path / "home"), PYTHONPATH=str(_SRC))
    repo = tmp_path / "repo"
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "a.py").write_text("def top_fn():\n    return 1\n", encoding="utf-8")
    (repo / "src" / "pkg" / "x.py").write_text("def inner_fn():\n    return 2\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    for args in (("init", "--non-interactive", "--no-index", "--no-link"), ("index-repo", ".", "--no-watch", "--no-embed")):
        res = subprocess.run([sys.executable, "-m", "interface.cli.main", *args], cwd=repo, env=env,
                             capture_output=True, text=True, timeout=180, check=False)
        assert res.returncode == 0, res.stderr
    before = (repo / ".cognirepo" / "index" / "ast_index.json").read_bytes()

    extra = [str(repo / "src")] if via_project_dir else []
    res = subprocess.run([sys.executable, "-c", _SERVE_PROBE, str(_SRC), *extra], cwd=repo / "src", env=env,
                         capture_output=True, text=True, timeout=180, check=False)
    assert res.returncode == 0, res.stderr
    got = json.loads(res.stdout.strip().splitlines()[-1])
    assert got["watch"] == [str(repo)] and got["cwd"] == str(repo)
    assert {"a.py", "src/pkg/x.py"} <= set(got["files"])
    assert got["removed"] == []                                  # catch-up from the root removes nothing
    assert str(repo / "src" / "a.py") in got["removed_if_subdir"]  # what the subdirectory root would have removed
    assert (repo / ".cognirepo" / "index" / "ast_index.json").read_bytes() == before


def test_repo_root_for_only_moves_to_the_store_it_resolved(tmp_path):
    repo = _repo(tmp_path / "repo")
    sub = repo / "src" / "pkg"
    assert paths.repo_root_for(str(sub), str(repo / ".cognirepo")) == str(repo)
    assert paths.repo_root_for(str(repo), str(repo / ".cognirepo")) == str(repo)
    # an override (COGNIREPO_DIR / global fallback) that is not the store found upward keeps the start dir
    assert paths.repo_root_for(str(sub), str(tmp_path / "elsewhere" / ".cognirepo")) == str(sub)
    paths.set_upward_search(False)
    assert paths.repo_root_for(str(sub), str(repo / ".cognirepo")) == str(sub)


def test_for_repo_resolver_agrees_from_a_subdirectory(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    sub = repo / "src" / "pkg"
    monkeypatch.chdir(sub)
    assert paths.get_cognirepo_dir_for_repo(str(sub)) == paths.get_cognirepo_dir() == str(repo / ".cognirepo")


def test_ask_router_reads_the_repo_index_from_a_subdirectory(tmp_path, monkeypatch):
    import json
    from intelligence.orchestrator import router
    repo = _repo(tmp_path / "repo")
    (repo / ".cognirepo" / "index").mkdir()
    (repo / ".cognirepo" / "index" / "ast_index.json").write_text(
        json.dumps({"files": {"a.py": {}}}), encoding="utf-8")
    monkeypatch.chdir(repo / "src" / "pkg")
    assert "a.py" in (router._list_files() or "")


def test_ask_router_probe_creates_nothing_without_a_store(tmp_path, monkeypatch):
    from intelligence.orchestrator import router
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    (tmp_path / "plain").mkdir()
    monkeypatch.chdir(tmp_path / "plain")
    assert router._list_files() is None
    assert router._lookup_symbol("anything", None) is None
    assert not home.exists() and not (tmp_path / "plain" / ".cognirepo").exists()


def test_export_spec_reads_the_repo_config_from_a_subdirectory(tmp_path, monkeypatch):
    import json
    from interface.adapters import openai_spec
    repo = _repo(tmp_path / "repo")
    (repo / ".cognirepo" / "config.json").write_text(
        json.dumps({"api_url": "http://10.0.0.7:9000"}), encoding="utf-8")
    monkeypatch.chdir(repo / "src" / "pkg")
    assert openai_spec._load_config()["api_url"] == "http://10.0.0.7:9000"


def test_watch_and_insights_stay_cwd_only(tmp_path, monkeypatch):
    import sys
    from interface.cli import main as cli
    repo = _repo(tmp_path / "repo")
    monkeypatch.chdir(repo / "src")
    for cmd in ("watch", "insights", "ui", "daemon"):
        monkeypatch.setattr(paths, "_UPWARD_SEARCH", True)
        monkeypatch.setattr(sys, "argv", ["cognirepo", cmd, "--help"])
        try:
            cli._main()
        except SystemExit:
            pass
        # --help exits before the switch for some commands; assert via the source of truth instead
    assert {"watch", "insights", "ui", "daemon"} <= cli._CWD_ONLY_COMMANDS


def test_commands_from_a_subdirectory_act_on_the_repo_root(tmp_path):
    """Review of #437: finding the parent store is not enough, the command must run from the repo root."""
    import json
    env = {k: v for k, v in os.environ.items() if k not in ("COGNIREPO_DIR", "COGNIREPO_GLOBAL_DIR")}
    env.update(HOME=str(tmp_path / "home"), PYTHONPATH=str(_SRC), COGNIREPO_NO_WATCHER="1")
    repo = tmp_path / "repo"
    sub = repo / "src"
    (sub / "pkg").mkdir(parents=True)
    (sub / "pkg" / "x.py").write_text("def inner_fn():\n    return 2\n", encoding="utf-8")

    def run(cwd, *cmd, stdin=""):
        return subprocess.run(cmd, cwd=cwd, env=env, input=stdin, capture_output=True, text=True,
                              timeout=180, check=False)

    def cli(cwd, *args, **kw):
        return run(cwd, sys.executable, "-m", "interface.cli.main", *args, **kw)

    def git(*args):
        assert run(repo, "git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args).returncode == 0

    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "x")
    assert cli(repo, "init", "--non-interactive", "--no-index", "--no-link").returncode == 0
    assert cli(repo, "index-repo", ".", "--no-watch", "--no-embed").returncode == 0

    res = cli(sub, "summarize", "--scope", "pkg")                  # relative to where it was typed
    assert res.returncode == 0, res.stdout + res.stderr
    assert not (sub / ".cognirepo").exists()
    assert (repo / ".cognirepo" / "index" / "summaries.json").is_file()

    res = cli(sub, "coverage")
    assert res.returncode == 0 and "src/" in res.stdout, res.stdout + res.stderr

    with open(sub / "pkg" / "x.py", "a", encoding="utf-8") as f:
        f.write("\n\ndef added_fn():\n    return 3\n")
    res = cli(sub, "verify-index")
    assert res.returncode == 1 and "src/pkg/x.py" in res.stdout, res.stdout + res.stderr

    assert cli(sub, "prime").returncode == 0
    cli(sub, "doctor")
    registry = json.loads((tmp_path / "home" / ".cognirepo" / "repos.json").read_text(encoding="utf-8"))
    assert [r["path"] for r in registry["repos"]] == [str(repo)]

    res = cli(sub, "update-directives")
    assert res.returncode == 0, res.stderr
    assert (repo / ".claude" / "CLAUDE.md").is_file()
    assert sorted(p.name for p in sub.iterdir()) == ["pkg"]

    cli(sub, "delete", stdin="n\n")                               # still looks at ./.cognirepo only
    assert (repo / ".cognirepo" / "config.json").is_file()
    assert cli(sub, "export-spec").returncode == 0
    assert (sub / "adapters").is_dir() and not (repo / "adapters").exists()


def test_a_subdirectory_is_not_a_repo_of_its_own(tmp_path, monkeypatch, capsys):
    """Review of #437: `repos add src` recorded a second repo and the daemon started a second worker."""
    import argparse
    from core.config import repo_registry
    from interface.cli import main as cli
    from interface.daemon import proxy
    monkeypatch.setattr(paths, "_OVERRIDE_GLOBAL_DIR", str(tmp_path / "global"))
    repo = _repo(tmp_path / "repo")
    (repo / ".cognirepo" / "config.json").write_text("{}", encoding="utf-8")
    sub = repo / "src"
    assert repo_registry.is_initialised(str(repo)) and not repo_registry.is_initialised(str(sub))
    assert not repo_registry.register_if_initialised(str(sub))

    monkeypatch.setattr(proxy.paths, "enabled", lambda: True)
    assert proxy.can_proxy(str(sub)) == str(repo)

    assert cli._cmd_repos(argparse.Namespace(repos_command="add", path=str(sub))) == 0
    assert [r["path"] for r in repo_registry.load()] == [str(repo)]
