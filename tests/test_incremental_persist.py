# pylint: disable=missing-docstring, import-outside-toplevel, too-few-public-methods, protected-access
# pylint: disable=redefined-outer-name, unused-argument
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tests/test_incremental_persist.py — COGNIREPO-154 / COGNIREPO-155.

`index-repo --files` (the post-commit hook) and `--changed-only` must persist the AST
index (+ FAISS + manifest), not just the graph; the hook and `--changed-only` must take
their extension lists from `language_registry`; and `--changed-only` must fail honestly
when git is unavailable.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest


_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run_cli(monkeypatch, *argv):
    from interface.cli import main as cli
    old_cognirepo_dir = os.environ.get("COGNIREPO_DIR")
    monkeypatch.setattr(sys, "argv", ["cognirepo", *argv])
    try:
        cli._main()
    finally:
        # _enter_index_target absolutises COGNIREPO_DIR when given a non-cwd path;
        # restore it so subprocess-based tests later in this worker don't inherit this temp store.
        if old_cognirepo_dir is None:
            os.environ.pop("COGNIREPO_DIR", None)
        else:
            os.environ["COGNIREPO_DIR"] = old_cognirepo_dir


def _git(*args, cwd=None):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
                   check=True, capture_output=True, cwd=cwd)


@pytest.fixture()
def no_model(monkeypatch):
    """Fail loudly if anything tries to load the embedding model."""
    from intelligence.indexer import ast_indexer

    def _boom(*_a, **_k):
        raise AssertionError("embedding model must not be loaded with --no-embed")
    monkeypatch.setattr(ast_indexer, "get_model", _boom)


@pytest.fixture()
def indexed_repo(isolated_cognirepo, tmp_path, no_model):
    """A repo with a complete full index (graph marked complete + AST index on disk)."""
    from data.graph.knowledge_graph import KnowledgeGraph
    from intelligence.indexer.ast_indexer import ASTIndexer
    (tmp_path / "a.py").write_text("def existing():\n    return 1\n")
    (tmp_path / "b.py").write_text("from a import existing\n\ndef caller():\n    return existing()\n")
    kg = KnowledgeGraph()
    indexer = ASTIndexer(graph=kg)
    indexer.index_repo(str(tmp_path), embed=False)
    indexer.save()
    kg.save()
    return tmp_path


def _fresh_process_lookup(tmp_path, name: str, *, store=None, cwd=None) -> list:
    """lookup_symbol against what is on disk, from a separate interpreter."""
    code = (
        "import json, sys\n"
        "from data.graph.knowledge_graph import KnowledgeGraph\n"
        "from intelligence.indexer.ast_indexer import ASTIndexer\n"
        "idx = ASTIndexer(graph=KnowledgeGraph()); idx.load()\n"
        f"print(json.dumps(idx.lookup_symbol({name!r})))\n"
    )
    env = {**os.environ, "COGNIREPO_DIR": str(store or (tmp_path / ".cognirepo")),
           "PYTHONPATH": _REPO_ROOT}
    out = subprocess.run([sys.executable, "-c", code], cwd=cwd or tmp_path, env=env,
                         check=True, capture_output=True, text=True).stdout
    return json.loads(out.strip().splitlines()[-1])


@pytest.mark.parametrize(("code", "expected"), [
    ("def later():\n    return Base()\n", ["b.py", "later.py"]),
    ("class Derived(Base):\n    pass\n", ["b.py"]),
], ids=["caller", "subclass"])
def test_new_stub_keeps_existing_callers_visible(tmp_path, monkeypatch, no_model, code, expected):
    """Incremental indexing can split callers between a stub and the real definition."""
    from interface.server.mcp_server import who_calls

    monkeypatch.setenv("COGNIREPO_ROOT", str(tmp_path))
    (tmp_path / "a.py").write_text("class Base:\n    pass\n")
    (tmp_path / "b.py").write_text("from a import Base\n\ndef caller():\n    return Base()\n")
    _run_cli(monkeypatch, "index-repo", ".", "--no-embed", "--no-watch")

    (tmp_path / "later.py").write_text("from a import Base\n\n" + code)
    _run_cli(monkeypatch, "index-repo", "--files", "later.py", "--no-embed", "--no-watch")

    assert sorted(c["file"] for c in who_calls("Base")["local_callers"]) == expected


class TestFilesPersistsAstIndex:
    def test_new_symbol_visible_to_a_fresh_process(self, indexed_repo, monkeypatch):
        (indexed_repo / "hookfile.py").write_text("def only_via_hook():\n    return 42\n")
        _run_cli(monkeypatch, "index-repo", "--files", "hookfile.py", "--no-watch", "--no-embed")
        ast_index = (indexed_repo / ".cognirepo" / "index" / "ast_index.json").read_text()
        assert "hookfile.py" in ast_index
        locs = _fresh_process_lookup(indexed_repo, "only_via_hook")
        assert [loc["file"] for loc in locs] == ["hookfile.py"]

    def test_existing_index_is_kept_not_replaced(self, indexed_repo, monkeypatch):
        """save() must write the loaded full index plus the new file, not just the new file."""
        (indexed_repo / "hookfile.py").write_text("def only_via_hook():\n    return 42\n")
        _run_cli(monkeypatch, "index-repo", "--files", "hookfile.py", "--no-embed")
        data = json.loads((indexed_repo / ".cognirepo" / "index" / "ast_index.json").read_text())
        assert {"a.py", "b.py", "hookfile.py"} <= set(data["files"])
        assert data["total_symbols"] == sum(len(f["symbols"]) for f in data["files"].values())
        assert "existing" in data["reverse_index"] and "only_via_hook" in data["reverse_index"]

    def test_edited_symbol_rename_drops_old_name(self, indexed_repo, monkeypatch):
        (indexed_repo / "a.py").write_text("def renamed():\n    return 1\n")
        _run_cli(monkeypatch, "index-repo", "--files", "a.py", "--no-embed")
        assert _fresh_process_lookup(indexed_repo, "existing") == []
        assert [loc["file"] for loc in _fresh_process_lookup(indexed_repo, "renamed")] == ["a.py"]

    def test_manifest_written(self, indexed_repo, monkeypatch):
        (indexed_repo / "hookfile.py").write_text("def only_via_hook():\n    return 42\n")
        _run_cli(monkeypatch, "index-repo", "--files", "hookfile.py", "--no-embed")
        manifest = json.loads((indexed_repo / ".cognirepo" / "index" / "manifest.json").read_text())
        assert manifest["source_file_count"] == 3       # a.py, b.py + the hook-indexed file

    def test_guard_still_runs_first_and_writes_nothing(
            self, isolated_cognirepo, tmp_path, monkeypatch, capsys):
        """COGNIREPO-122 unchanged: no base graph → exit 2, no AST index written."""
        (tmp_path / "new.py").write_text("def brand_new():\n    return 1\n")
        with pytest.raises(SystemExit) as exc:
            _run_cli(monkeypatch, "index-repo", "--files", "new.py", "--no-embed")
        assert exc.value.code == 2
        assert not (tmp_path / ".cognirepo" / "index" / "ast_index.json").exists()
        assert "not updating the graph" in capsys.readouterr().err


@pytest.mark.parametrize("exit_code", [0, 1])
def test_files_removes_lock_on_success_and_failure(
    isolated_cognirepo, tmp_path, monkeypatch, exit_code,
):
    from interface.cli import main as cli

    lock = tmp_path / "idx.lock"
    lock.touch()
    monkeypatch.setattr(cli, "_incremental_index", lambda *_args, **_kwargs: (0, []))
    monkeypatch.setattr(cli, "_report_incremental_failures", lambda _failures: exit_code)
    args = ("index-repo", "--files", "a.py", "--no-embed", "--remove-lock", str(lock))

    if exit_code:
        with pytest.raises(SystemExit) as exc:
            _run_cli(monkeypatch, *args)
        assert exc.value.code == exit_code
    else:
        _run_cli(monkeypatch, *args)

    assert not lock.exists()


class TestChangedOnly:
    def _git_repo(self, tmp_path):
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
        _git("add", "a.py", "b.py")
        _git("commit", "-qm", "init")

    def test_changed_only_persists_ast_index(self, indexed_repo, monkeypatch):
        self._git_repo(indexed_repo)
        (indexed_repo / "fresh.py").write_text("def from_changed_only():\n    return 1\n")
        _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")
        locs = _fresh_process_lookup(indexed_repo, "from_changed_only")
        assert [loc["file"] for loc in locs] == ["fresh.py"]

    def test_who_calls_reports_ambiguous_call_added_by_incremental_index(self, tmp_path, monkeypatch, no_model):
        pytest.importorskip("tree_sitter_java")
        from data.graph.knowledge_graph import KnowledgeGraph
        from intelligence.indexer.ast_indexer import ASTIndexer
        from interface.server.mcp_server import who_calls

        monkeypatch.setenv("COGNIREPO_ROOT", str(tmp_path))
        (tmp_path / "A.java").write_text("class A { void runTask() {} }\n", encoding="utf-8")
        (tmp_path / "B.java").write_text("class B { void runTask() {} }\n", encoding="utf-8")
        caller = tmp_path / "C.java"
        caller.write_text("class C { void run(A x) {} }\n", encoding="utf-8")
        _git("init", "-q")
        _git("add", "A.java", "B.java", "C.java")
        _git("commit", "-qm", "init")

        graph = KnowledgeGraph()
        indexer = ASTIndexer(graph=graph)
        indexer.index_repo(str(tmp_path), embed=False)
        assert not graph.node_exists("symbol::runTask")
        indexer.save()
        graph.save()

        caller.write_text("class C { void run(A x) { x.runTask(); } }\n", encoding="utf-8")
        _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")

        result = who_calls("runTask")

        assert result["local_callers"] == []
        assert result["possible_callers"] == [{
            "caller": "C.java::run", "file": "C.java", "line": 1, "found_via": "ambiguous_name",
        }]
        assert "possible_callers" in result["coverage_note"]

    def test_git_mv_drops_the_old_paths_symbols(self, indexed_repo, monkeypatch):
        """COG-34: a rename must leave the same symbol set as a full re-index."""
        self._git_repo(indexed_repo)
        _git("mv", "a.py", "a2.py")
        _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")
        locs = _fresh_process_lookup(indexed_repo, "existing")
        assert [loc["file"] for loc in locs] == ["a2.py"]

    def test_edit_add_delete_rename_in_one_change(self, indexed_repo, monkeypatch):
        self._git_repo(indexed_repo)
        _git("mv", "b.py", "b2.py")
        (indexed_repo / "a.py").write_text("def existing():\n    return 2\n\ndef edited():\n    return 3\n")
        (indexed_repo / "new.py").write_text("def added():\n    return 4\n")
        _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")
        got = {n: [loc["file"] for loc in _fresh_process_lookup(indexed_repo, n)]
               for n in ("caller", "edited", "added", "existing")}
        assert got == {"caller": ["b2.py"], "edited": ["a.py"], "added": ["new.py"], "existing": ["a.py"]}

    def test_extension_set_comes_from_language_registry(self, indexed_repo, monkeypatch, capsys):
        self._git_repo(indexed_repo)
        (indexed_repo / "fresh.py").write_text("def p():\n    return 1\n")
        (indexed_repo / "fresh.go").write_text("package m\nfunc G() {}\n")
        from intelligence.indexer import language_registry
        monkeypatch.setattr(language_registry, "supported_extensions", lambda: [".py"])
        _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")
        out = capsys.readouterr().out
        assert "Re-indexed 1 changed file(s): fresh.py" in out

    def test_commit_after_last_index_is_picked_up(self, indexed_repo, monkeypatch):
        """COG-156: right after `git commit` the working tree is clean — the committed file must
        still be indexed, diffed against the commit the index was last built from."""
        self._git_repo(indexed_repo)
        baseline = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=indexed_repo, text=True,
        ).strip()
        manifest_path = indexed_repo / ".cognirepo" / "index" / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["git_commit"] = baseline
        manifest_path.write_text(json.dumps(manifest))
        from interface.cli.main import _write_last_indexed_sha
        _write_last_indexed_sha(str(indexed_repo))

        (indexed_repo / "n.py").write_text("def new_fn():\n    return 1\n")
        _git("add", "n.py")
        _git("commit", "-qm", "add n.py")
        assert subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], text=True).strip() == ""

        _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")
        locs = _fresh_process_lookup(indexed_repo, "new_fn")
        assert [loc["file"] for loc in locs] == ["n.py"]

    def test_clean_tree_without_recorded_commit_uses_last_commit(self, indexed_repo, monkeypatch):
        """Fallback for a store with no usable recorded commit: `HEAD~1..HEAD`."""
        self._git_repo(indexed_repo)
        (indexed_repo / "n.py").write_text("def from_head():\n    return 1\n")
        _git("add", "n.py")
        _git("commit", "-qm", "add n.py")
        assert subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], text=True).strip() == ""

        _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")
        locs = _fresh_process_lookup(indexed_repo, "from_head")
        assert [loc["file"] for loc in locs] == ["n.py"]

    def _record_index_commit(self, repo):
        """Pin both index records (last_indexed.json and manifest.json) to current HEAD."""
        head = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=repo, text=True,
        ).strip()
        manifest_path = repo / ".cognirepo" / "index" / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["git_commit"] = head
        manifest_path.write_text(json.dumps(manifest))
        from interface.cli.main import _write_last_indexed_sha
        _write_last_indexed_sha(str(repo))
        return head

    def test_clean_tree_at_recorded_commit_is_noop(self, indexed_repo, monkeypatch, capsys):
        """COG-156: an index already at HEAD must make a clean run a no-op, not re-index HEAD~1."""
        self._git_repo(indexed_repo)
        self._record_index_commit(indexed_repo)
        (indexed_repo / "n.py").write_text("def once():\n    return 1\n")
        _git("add", "n.py")
        _git("commit", "-qm", "add n.py")
        _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")
        assert "Re-indexed 1 changed file(s): n.py" in capsys.readouterr().out

        _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")
        out = capsys.readouterr().out
        assert "No changed files detected." in out
        assert "Re-indexed" not in out

    def test_root_commit_fallback_indexes_root_commit_files(self, indexed_repo, monkeypatch):
        """Fallback for a store with no usable recorded commit when HEAD is the root commit."""
        subprocess.run(["git", "init", "-q"], cwd=indexed_repo, check=True)
        (indexed_repo / "rootonly.py").write_text("def from_root():\n    return 1\n")
        _git("add", "a.py", "b.py", "rootonly.py")
        _git("commit", "-qm", "root")
        _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")
        locs = _fresh_process_lookup(indexed_repo, "from_root")
        assert [loc["file"] for loc in locs] == ["rootonly.py"]

    def test_multiple_commits_since_last_index_are_indexed(self, indexed_repo, monkeypatch):
        """Every commit since the recorded base is included, not only the latest one."""
        self._git_repo(indexed_repo)
        self._record_index_commit(indexed_repo)
        (indexed_repo / "one.py").write_text("def from_one():\n    return 1\n")
        _git("add", "one.py")
        _git("commit", "-qm", "one")
        (indexed_repo / "two.py").write_text("def from_two():\n    return 2\n")
        _git("add", "two.py")
        _git("commit", "-qm", "two")
        _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")
        assert [loc["file"] for loc in _fresh_process_lookup(indexed_repo, "from_one")] == ["one.py"]
        assert [loc["file"] for loc in _fresh_process_lookup(indexed_repo, "from_two")] == ["two.py"]

    def test_committed_deletion_is_tombstoned(self, indexed_repo, monkeypatch):
        """A file deleted by a commit since the last index is hidden from lookup."""
        self._git_repo(indexed_repo)
        self._record_index_commit(indexed_repo)
        _git("rm", "-q", "a.py")
        _git("commit", "-qm", "remove a.py")
        _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")
        assert _fresh_process_lookup(indexed_repo, "existing") == []

    def test_committed_rename_tombstones_old_path(self, indexed_repo, monkeypatch):
        """Both sides of a rename are listed: the new path is indexed, the old one hidden."""
        self._git_repo(indexed_repo)
        self._record_index_commit(indexed_repo)
        _git("mv", "a.py", "renamed.py")
        _git("commit", "-qm", "rename a.py")
        _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")
        locs = _fresh_process_lookup(indexed_repo, "existing")
        assert [loc["file"] for loc in locs] == ["renamed.py"]

    def test_failed_committed_file_is_retried_after_new_commit(self, indexed_repo, monkeypatch):
        """A partial failure must not advance the successful-index base and skip the failed file."""
        self._git_repo(indexed_repo)
        baseline = self._record_index_commit(indexed_repo)
        (indexed_repo / "bad.py").write_text("def retry_me():\n    return 1\n")
        _git("add", "bad.py")
        _git("commit", "-qm", "add bad.py")
        bad_commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=indexed_repo, text=True,
        ).strip()

        from intelligence.indexer.ast_indexer import ASTIndexer
        original = ASTIndexer.index_file

        def flaky(self, rel, *args, **kwargs):
            if rel == "bad.py":
                raise RuntimeError("transient parse failure")
            return original(self, rel, *args, **kwargs)

        monkeypatch.setattr(ASTIndexer, "index_file", flaky)
        with pytest.raises(SystemExit) as exc:
            _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")
        assert exc.value.code == 1
        # The manifest is stamped even by the failed save; last_indexed.json must not move.
        manifest = json.loads(
            (indexed_repo / ".cognirepo" / "index" / "manifest.json").read_text()
        )
        assert manifest["git_commit"] == bad_commit
        last = json.loads(
            (indexed_repo / ".cognirepo" / "index" / "last_indexed.json").read_text()
        )
        assert last["commit_sha"] == baseline

        monkeypatch.setattr(ASTIndexer, "index_file", original)
        (indexed_repo / "later.py").write_text("def later_fn():\n    return 2\n")
        _git("add", "later.py")
        _git("commit", "-qm", "add later.py")
        _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")
        assert [loc["file"] for loc in _fresh_process_lookup(indexed_repo, "retry_me")] == ["bad.py"]
        assert [loc["file"] for loc in _fresh_process_lookup(indexed_repo, "later_fn")] == ["later.py"]

    def test_rebased_recorded_commit_falls_back_to_last_commit(self, indexed_repo, monkeypatch):
        """A recorded commit that resolves but is not an ancestor of HEAD is ignored."""
        self._git_repo(indexed_repo)
        _git("checkout", "-qb", "side")
        (indexed_repo / "side.py").write_text("def side_fn():\n    return 1\n")
        _git("add", "side.py")
        _git("commit", "-qm", "side")
        side_sha = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=indexed_repo, text=True,
        ).strip()
        _git("checkout", "-q", "-")
        last_path = indexed_repo / ".cognirepo" / "index" / "last_indexed.json"
        last_path.write_text(json.dumps({"commit_sha": side_sha, "indexed_at": "x"}))
        (indexed_repo / "n.py").write_text("def after_side():\n    return 2\n")
        _git("add", "n.py")
        _git("commit", "-qm", "after side")
        _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")
        assert [loc["file"] for loc in _fresh_process_lookup(indexed_repo, "after_side")] == ["n.py"]

    def test_dirty_worktree_plus_commits_indexes_both(self, indexed_repo, monkeypatch):
        """Uncommitted source edits are still indexed alongside commits since the base."""
        self._git_repo(indexed_repo)
        self._record_index_commit(indexed_repo)
        (indexed_repo / "c.py").write_text("def committed_fn():\n    return 1\n")
        _git("add", "c.py")
        _git("commit", "-qm", "add c.py")
        (indexed_repo / "a.py").write_text("def dirty_fn():\n    return 2\n")
        _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")
        assert [loc["file"] for loc in _fresh_process_lookup(indexed_repo, "committed_fn")] == ["c.py"]
        assert [loc["file"] for loc in _fresh_process_lookup(indexed_repo, "dirty_fn")] == ["a.py"]

    def test_non_source_untracked_file_does_not_suppress_commit_fallback(
            self, indexed_repo, monkeypatch):
        """An untracked README must not count as dirty worktree and block HEAD~1..HEAD."""
        self._git_repo(indexed_repo)
        (indexed_repo / "n.py").write_text("def from_head():\n    return 1\n")
        _git("add", "n.py")
        _git("commit", "-qm", "add n.py")
        (indexed_repo / "NOTES.txt").write_text("untracked notes\n")
        _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed")
        assert [loc["file"] for loc in _fresh_process_lookup(indexed_repo, "from_head")] == ["n.py"]

    def test_changed_only_from_subdirectory_resolves_paths(
            self, isolated_cognirepo, tmp_path, no_model, monkeypatch):
        """`index-repo sub --changed-only` must not mix git-root paths with subdir cwd."""
        import shutil

        from core.config.paths import set_cognirepo_dir
        from data.graph.knowledge_graph import KnowledgeGraph
        from intelligence.indexer.ast_indexer import ASTIndexer

        repo = tmp_path
        sub = repo / "sub"
        sub.mkdir()
        (sub / "a.py").write_text("def old_sub():\n    return 1\n")
        _git("init", "-q", cwd=repo)
        _git("add", "sub/a.py", cwd=repo)
        _git("commit", "-qm", "init", cwd=repo)

        sub_store = sub / ".cognirepo"
        sub_store.mkdir(parents=True, exist_ok=True)
        shutil.copy(str(tmp_path / ".cognirepo" / "config.json"), str(sub_store / "config.json"))
        set_cognirepo_dir(str(sub_store))
        (sub_store / "index").mkdir(parents=True, exist_ok=True)
        monkeypatch.chdir(sub)
        kg = KnowledgeGraph()
        indexer = ASTIndexer(graph=kg)
        indexer.index_repo(str(sub), embed=False)
        indexer.save()
        kg.save()
        from interface.cli.main import _write_last_indexed_sha
        _write_last_indexed_sha(str(sub))

        (sub / "a.py").write_text("def changed_sub():\n    return 2\n")
        (sub / "n.py").write_text("def new_sub():\n    return 3\n")
        _git("add", "sub/a.py", "sub/n.py", cwd=repo)
        _git("commit", "-qm", "update sub", cwd=repo)

        monkeypatch.chdir(repo)
        _run_cli(monkeypatch, "index-repo", "sub", "--changed-only", "--no-embed")
        locs = _fresh_process_lookup(sub, "new_sub", store=sub_store, cwd=sub)
        assert [loc["file"] for loc in locs] == ["n.py"]
        assert _fresh_process_lookup(sub, "old_sub", store=sub_store, cwd=sub) == []

    def test_no_git_fails_honestly(self, isolated_cognirepo, tmp_path, monkeypatch, capsys):
        """COGNIREPO-155: no fake 'fallback', non-zero exit, no last-indexed sha, lock removed."""
        lock = tmp_path / "idx.lock"
        lock.write_text("")
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
        with pytest.raises(SystemExit) as exc:
            _run_cli(monkeypatch, "index-repo", "--changed-only", "--remove-lock", str(lock))
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "Nothing was indexed" in err and "falling back" not in err
        assert not (tmp_path / ".cognirepo" / "index" / "last_indexed.json").exists()
        assert not lock.exists()


class TestRemoveLockOnEveryExit:
    """COG-134: --remove-lock must be honoured however --changed-only / the full walk ends."""

    def test_changed_only_without_base_graph_removes_lock(self, isolated_cognirepo, tmp_path, monkeypatch):
        (tmp_path / "a.py").write_text("def a():\n    return 1\n")
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
        _git("add", "a.py")
        _git("commit", "-qm", "init")
        (tmp_path / "new.py").write_text("def n():\n    return 1\n")
        lock = tmp_path / "idx.lock"
        lock.write_text("")
        with pytest.raises(SystemExit) as exc:      # never indexed: the base-graph guard exits 2
            _run_cli(monkeypatch, "index-repo", "--changed-only", "--no-embed",
                     "--remove-lock", str(lock))
        assert exc.value.code == 2
        assert not lock.exists()

    def test_full_walk_failure_removes_lock(self, isolated_cognirepo, tmp_path, monkeypatch):
        from interface.cli import main as cli

        def _boom(*_a, **_k):
            raise RuntimeError("index exploded")
        monkeypatch.setattr(cli, "_direct_index", _boom)
        lock = tmp_path / "idx.lock"
        lock.write_text("")
        with pytest.raises(SystemExit) as exc:
            _run_cli(monkeypatch, "index-repo", ".", "--no-embed", "--no-watch",
                     "--remove-lock", str(lock))
        assert exc.value.code == 1
        assert not lock.exists()


class TestHookExtensions:
    def _regex(self, block: str) -> str:
        line = next(l for l in block.splitlines() if "grep -E" in l)
        return line.split("grep -E '", 1)[1].rsplit("'", 1)[0]

    def test_hook_regex_matches_language_registry(self):
        import re
        from interface.cli.main import _hook_block
        from intelligence.indexer.language_registry import known_extensions
        m = re.fullmatch(r"\\\.\((.*)\)\$", self._regex(_hook_block()))
        assert m is not None
        assert {"." + e for e in m.group(1).split("|")} == set(known_extensions())

    def test_hook_grep_selects_registry_extensions_only(self):
        from interface.cli.main import _hook_block
        from intelligence.indexer.language_registry import known_extensions
        names = [f"src/x{ext}" for ext in known_extensions()] + ["README.md", "notes.txt"]
        res = subprocess.run(["grep", "-E", self._regex(_hook_block())],
                             input="\n".join(names) + "\n", capture_output=True, text=True,
                             check=False)
        assert res.stdout.split() == names[:-2]

    def test_hook_skips_embedding(self):
        from interface.cli.main import _hook_block
        assert "--files $changed --no-watch --no-embed" in _hook_block()

    def test_install_hooks_replaces_a_stale_block(self, tmp_path, monkeypatch):
        from interface.cli.main import (
            _HOOK_SENTINEL_END, _HOOK_SENTINEL_START, _cmd_install_hooks, _hook_block,
        )
        monkeypatch.chdir(tmp_path)
        hooks = tmp_path / ".git" / "hooks"
        hooks.mkdir(parents=True)
        stale = (f"{_HOOK_SENTINEL_START}\nchanged=$(git diff-tree … | grep -E '\\.(py|js)$')\n"
                 f"{_HOOK_SENTINEL_END}\n")
        (hooks / "post-commit").write_text("#!/bin/sh\necho mine\n\n" + stale)
        assert _cmd_install_hooks() == 0
        content = (hooks / "post-commit").read_text()
        assert "echo mine" in content                      # user's own hook lines kept
        assert _hook_block() in content
        assert "(py|js)" not in content
        assert content.count(_HOOK_SENTINEL_START) == 1
        assert _cmd_install_hooks() == 0                   # idempotent
        assert (hooks / "post-commit").read_text() == content
