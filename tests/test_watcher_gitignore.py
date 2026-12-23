# pylint: disable=missing-docstring, protected-access, redefined-outer-name, import-outside-toplevel
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""tests/test_watcher_gitignore.py — the watcher indexes only what `index-repo` would (#449).

Gitignored paths (a wheel's build/lib copy), skip dirs (node_modules/, venv/) and files that
become ignored are kept out of the index; an untracked file that git does not ignore (a new
module you have not `git add`-ed yet) is still indexed, like the watcher's catch-up scan does.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from unittest.mock import MagicMock

import pytest
from watchdog.events import FileCreatedEvent, FileModifiedEvent, FileMovedEvent

from intelligence.indexer import file_watcher

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def _git(repo, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   cwd=repo, check=True, capture_output=True)


def _write(path, text="def fn():\n    return 1\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


@pytest.fixture
def repo(tmp_path):
    """A git repo whose .gitignore ignores build/ (but not node_modules/, to test the skip-dir rule alone)."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    (root / ".gitignore").write_text("build/\n", encoding="utf-8")
    _write(root / "app.py")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "init")
    return root


def _make_handler(root, debounce_ms=0, indexed=()):
    from data.graph.knowledge_graph import KnowledgeGraph
    import networkx as nx

    kg = KnowledgeGraph.__new__(KnowledgeGraph)
    kg.G = nx.DiGraph()
    kg.G.graph["complete"] = True
    kg.nodes_for_file = MagicMock(return_value=[])
    kg.remove_node_edges = MagicMock()
    kg.remove_file_nodes = MagicMock()
    kg.save = MagicMock()

    indexer = MagicMock()
    indexer.faiss_index = None
    indexer.index_data = {"files": {rel: {"symbols": []} for rel in indexed}, "reverse_index": {}}
    indexer.index_file = MagicMock(return_value={"symbols": []})
    indexer.remove_file = MagicMock(return_value=set())
    indexer.purge_tombstones = MagicMock(return_value=set())

    handler = file_watcher.RepoFileHandler(
        repo_root=str(root), indexer=indexer, graph=kg, behaviour=MagicMock(),
        session_id="test", debounce_ms=debounce_ms,
    )
    return handler, indexer


def _indexed_paths(indexer):
    return [os.path.normpath(call.args[0]) for call in indexer.index_file.call_args_list]


def _removed_paths(indexer):
    return [os.path.normpath(call.args[0]) for call in indexer.remove_file.call_args_list]


def _wait_until(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class TestGitRepo:
    def test_a_file_in_a_gitignored_dir_is_not_indexed(self, repo):
        handler, indexer = _make_handler(repo)
        handler.on_created(FileCreatedEvent(_write(repo / "build" / "lib" / "app.py")))
        handler.on_modified(FileModifiedEvent(str(repo / "build" / "lib" / "app.py")))
        assert indexer.index_file.call_count == 0

    def test_an_untracked_file_that_git_does_not_ignore_is_indexed(self, repo):
        handler, indexer = _make_handler(repo)
        handler.on_created(FileCreatedEvent(_write(repo / "new_module.py")))
        assert _indexed_paths(indexer) == ["new_module.py"]

    def test_a_tracked_file_is_indexed(self, repo):
        handler, indexer = _make_handler(repo)
        handler.on_modified(FileModifiedEvent(_write(repo / "app.py", "def changed():\n    return 2\n")))
        assert _indexed_paths(indexer) == ["app.py"]

    def test_a_tracked_file_inside_an_ignored_dir_is_still_indexed(self, repo):
        """index-repo reads `git ls-files`, which lists a force-added file, so the watcher keeps it too."""
        _write(repo / "build" / "kept.py")
        _git(repo, "add", "-f", "build/kept.py")
        handler, indexer = _make_handler(repo)
        handler.on_modified(FileModifiedEvent(str(repo / "build" / "kept.py")))
        assert _indexed_paths(indexer) == [os.path.join("build", "kept.py")]

    def test_a_skip_dir_is_not_indexed_even_when_git_does_not_ignore_it(self, repo):
        handler, indexer = _make_handler(repo)
        handler.on_created(FileCreatedEvent(_write(repo / "node_modules" / "pkg" / "index.js", "function f() {}\n")))
        handler.on_created(FileCreatedEvent(_write(repo / "venv" / "lib" / "site.py")))
        assert indexer.index_file.call_count == 0

    def test_a_file_moved_into_an_ignored_dir_is_removed_and_not_reindexed(self, repo):
        handler, indexer = _make_handler(repo, indexed=["app.py"])
        dest = repo / "build" / "app.py"
        dest.parent.mkdir()
        os.replace(repo / "app.py", dest)
        handler.on_moved(FileMovedEvent(str(repo / "app.py"), str(dest)))
        assert _removed_paths(indexer) == ["app.py"]
        assert indexer.index_file.call_count == 0

    def test_an_indexed_file_under_an_ignored_path_is_removed_when_it_changes(self, repo):
        """Indexed before this fix (or before it was ignored): the next event tombstones it."""
        rel = os.path.join("build", "lib", "app.py")
        handler, indexer = _make_handler(repo, indexed=[rel])
        handler.on_modified(FileModifiedEvent(_write(repo / rel)))
        assert _removed_paths(indexer) == [rel]
        assert indexer.index_file.call_count == 0

    def test_an_indexed_file_under_a_skip_dir_is_removed_when_it_changes(self, repo):
        rel = os.path.join("node_modules", "pkg", "util.py")
        handler, indexer = _make_handler(repo, indexed=[rel])
        handler.on_modified(FileModifiedEvent(_write(repo / rel)))
        assert _removed_paths(indexer) == [rel]
        assert indexer.index_file.call_count == 0

    def test_a_gitignore_change_removes_the_indexed_files_it_now_ignores(self, repo):
        _write(repo / "generated.py")
        handler, indexer = _make_handler(repo, indexed=["app.py", "generated.py"])
        (repo / ".gitignore").write_text("build/\ngenerated.py\n", encoding="utf-8")
        handler.on_modified(FileModifiedEvent(str(repo / ".gitignore")))
        assert _removed_paths(indexer) == ["generated.py"]

    def test_a_git_info_exclude_change_removes_the_indexed_files_it_now_ignores(self, repo):
        _write(repo / "local_notes.py")
        handler, indexer = _make_handler(repo, indexed=["app.py", "local_notes.py"])
        exclude = repo / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text("local_notes.py\n", encoding="utf-8")
        handler.on_modified(FileModifiedEvent(str(exclude)))
        assert _removed_paths(indexer) == ["local_notes.py"]

    def test_catch_up_removes_indexed_files_that_are_now_ignored(self, repo):
        """Ignore rules changed while no watcher ran: the start-up scan drops those files too."""
        _write(repo / "generated.py")
        rel = os.path.join("node_modules", "pkg", "util.py")
        _write(repo / rel)
        handler, indexer = _make_handler(repo, indexed=["app.py", "generated.py", rel])
        (repo / ".gitignore").write_text("build/\ngenerated.py\n", encoding="utf-8")
        file_watcher.catch_up(handler)
        assert set(_removed_paths(indexer)) == {"generated.py", rel}
        assert "app.py" not in _removed_paths(indexer)

    def test_one_git_call_per_batch(self, repo, monkeypatch):
        """A burst of events asks git once for the whole batch, not once per file."""
        calls = []
        real = file_watcher._git_ignored
        monkeypatch.setattr(file_watcher, "_git_ignored", lambda root, paths: calls.append(list(paths)) or real(root, paths))
        handler, indexer = _make_handler(repo, debounce_ms=100)
        for name in ("a.py", "b.py", "c.py"):
            handler.on_created(FileCreatedEvent(_write(repo / "build" / "lib" / name)))
        handler.on_created(FileCreatedEvent(_write(repo / "new_module.py")))
        assert _wait_until(lambda: len(calls) >= 1 and handler._consumer is None)
        assert len(calls) == 1 and len(calls[0]) == 4
        assert _indexed_paths(indexer) == ["new_module.py"]


@pytest.fixture
def repo_with_submodule(repo, tmp_path):
    """*repo* plus a submodule at sub/ whose own .gitignore ignores out/."""
    sub = tmp_path / "subrepo"
    sub.mkdir()
    _git(sub, "init", "-q")
    (sub / ".gitignore").write_text("out/\n", encoding="utf-8")
    _write(sub / "lib.py")
    _git(sub, "add", "-A")
    _git(sub, "commit", "-qm", "init")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "sub")
    _git(repo, "commit", "-qm", "add submodule")
    return repo


class TestSubmodules:
    def test_a_path_inside_a_submodule_does_not_break_the_batch(self, repo_with_submodule):
        """git check-ignore exits 128 for a path inside a submodule; the rest of the batch still counts."""
        paths = ["app.py", "build/x.py", "sub/lib.py", "sub/new.py", "sub/out/gen.py"]
        assert file_watcher._git_ignored(str(repo_with_submodule), paths) == {"build/x.py", "sub/out/gen.py"}

    def test_the_watcher_indexes_submodule_files_and_skips_their_ignored_output(self, repo_with_submodule):
        root = repo_with_submodule
        handler, indexer = _make_handler(root, debounce_ms=100)
        handler.on_created(FileCreatedEvent(_write(root / "sub" / "new.py")))
        handler.on_created(FileCreatedEvent(_write(root / "sub" / "out" / "gen.py")))
        handler.on_created(FileCreatedEvent(_write(root / "build" / "lib" / "app.py")))
        assert _wait_until(lambda: handler._consumer is None and indexer.index_file.called)
        assert _indexed_paths(indexer) == [os.path.join("sub", "new.py")]


class TestNotAGitRepo:
    def test_skip_dirs_still_apply_and_git_is_never_asked(self, tmp_path, monkeypatch):
        root = tmp_path / "plain"
        root.mkdir()
        monkeypatch.setattr(file_watcher, "_git_ignored", MagicMock(side_effect=AssertionError("git called")))
        handler, indexer = _make_handler(root)
        handler.on_created(FileCreatedEvent(_write(root / "build" / "out.py")))
        handler.on_created(FileCreatedEvent(_write(root / "node_modules" / "pkg" / "x.py")))
        handler.on_created(FileCreatedEvent(_write(root / "app.py")))
        assert _indexed_paths(indexer) == ["app.py"]


class TestSkipDirGitignore:
    def test_a_gitignore_under_a_skip_dir_does_not_recheck_the_index(self, repo, monkeypatch):
        handler, _ = _make_handler(repo, indexed=["app.py"])
        rechecks = []
        monkeypatch.setattr(handler, "_remove_unwanted_indexed", lambda: rechecks.append(1))
        handler.on_created(FileCreatedEvent(_write(repo / "node_modules" / "pkg" / ".gitignore", "x\n")))
        assert not rechecks


class TestGitLocale:
    def test_git_is_asked_for_untranslated_messages(self, repo, monkeypatch):
        seen = {}
        real_run = subprocess.run

        def run(cmd, **kwargs):
            seen.update(kwargs.get("env") or {})
            return real_run(cmd, **kwargs)
        monkeypatch.setenv("LANGUAGE", "de")
        monkeypatch.setattr(subprocess, "run", run)
        file_watcher._git_ignored(str(repo), ["app.py"])
        assert seen["LC_ALL"] == "C" and seen["LANGUAGE"] == "C"


class TestGitIgnored:
    def test_reports_only_ignored_paths(self, repo):
        assert file_watcher._git_ignored(str(repo), ["app.py", os.path.join("build", "x.py")]) == {"build/x.py"}

    def test_empty_input_needs_no_git(self, repo):
        assert file_watcher._git_ignored(str(repo), []) == set()

    def test_not_a_git_repo_is_none(self, tmp_path):
        assert file_watcher._git_ignored(str(tmp_path), ["a.py"]) is None
