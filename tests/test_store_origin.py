# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
"""A `.cognirepo/` copied from another repo is reported; a moved repo is not (#558)."""
import os

from intelligence.indexer.store_origin import foreign_store_warning


def _repo(root, *files):
    for rel in files:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n", encoding="utf-8")
    (root / ".cognirepo").mkdir(parents=True, exist_ok=True)
    return root


def _index(repo_root, *files):
    return {"repo_root": str(repo_root), "files": {rel: {"symbols": []} for rel in files}}


FLASK_FILES = ("src/flask/app.py", "src/flask/helpers.py", "src/flask/cli.py")


def test_store_copied_from_another_repo_warns(tmp_path):
    flask = _repo(tmp_path / "flask", *FLASK_FILES)
    other = _repo(tmp_path / "other-repo", "main.py")
    warning = foreign_store_warning(_index(flask, *FLASK_FILES), str(other / ".cognirepo"))
    assert warning is not None
    assert str(flask) in warning
    assert "3 of 3" in warning
    assert "cognirepo index-repo ." in warning


def test_copied_store_warns_even_if_a_few_file_names_match(tmp_path):
    files = ("README.md", "setup.py", *FLASK_FILES)
    flask = _repo(tmp_path / "flask", *files)
    other = _repo(tmp_path / "other-repo", "README.md", "setup.py")
    assert foreign_store_warning(_index(flask, *files), str(other / ".cognirepo"))


def test_moved_repo_does_not_warn(tmp_path):
    moved = _repo(tmp_path / "new-home" / "flask", *FLASK_FILES)
    old_root = tmp_path / "old-home" / "flask"  # no longer exists
    assert foreign_store_warning(_index(old_root, *FLASK_FILES), str(moved / ".cognirepo")) is None


def test_same_repo_and_indexed_subdirectory_do_not_warn(tmp_path):
    repo = _repo(tmp_path / "repo", *FLASK_FILES)
    store = str(repo / ".cognirepo")
    assert foreign_store_warning(_index(repo, *FLASK_FILES), store) is None
    # `cognirepo index-repo src` records the subdirectory, with paths relative to it.
    assert foreign_store_warning(_index(repo / "src", "flask/app.py"), store) is None


def test_symlinked_path_to_the_same_repo_does_not_warn(tmp_path):
    repo = _repo(tmp_path / "repo", *FLASK_FILES)
    link = tmp_path / "link"
    os.symlink(repo, link)
    assert foreign_store_warning(_index(link, *FLASK_FILES), str(repo / ".cognirepo")) is None


def test_nothing_to_compare_does_not_warn(tmp_path):
    other = _repo(tmp_path / "other", "main.py")
    store = str(other / ".cognirepo")
    assert foreign_store_warning({"repo_root": "", "files": {"a.py": {}}}, store) is None
    assert foreign_store_warning({"repo_root": "/elsewhere", "files": {}}, store) is None
    # A global store under ~/.cognirepo/storage has no project directory to compare with.
    glob = tmp_path / "storage" / "other_abc123"
    glob.mkdir(parents=True)
    assert foreign_store_warning(_index("/elsewhere", "a.py"), str(glob)) is None


def test_cli_prints_the_warning_on_stderr_only(tmp_path, monkeypatch, capsys):
    from interface.cli import main as cli_main

    flask = _repo(tmp_path / "flask", *FLASK_FILES)
    other = _repo(tmp_path / "other-repo", "main.py")
    monkeypatch.setattr("core.config.paths.get_cognirepo_dir", lambda: str(other / ".cognirepo"))
    cli_main._warn_if_foreign_store(_index(flask, *FLASK_FILES))  # pylint: disable=protected-access
    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith("Warning: This .cognirepo/ was indexed in ")

    monkeypatch.setattr("core.config.paths.get_cognirepo_dir", lambda: str(flask / ".cognirepo"))
    cli_main._warn_if_foreign_store(_index(flask, *FLASK_FILES))  # pylint: disable=protected-access
    assert capsys.readouterr() == ("", "")


def test_moved_repo_indexed_from_a_subdirectory_does_not_warn(tmp_path):
    # `cognirepo index-repo src` recorded <old>/flask/src with paths relative to it.
    moved = _repo(tmp_path / "new-home" / "flask", *FLASK_FILES)
    old_src = tmp_path / "old-home" / "flask" / "src"  # no longer exists
    index = _index(old_src, "flask/app.py", "flask/helpers.py", "flask/cli.py")
    assert foreign_store_warning(index, str(moved / ".cognirepo")) is None


def test_copied_subdirectory_index_still_warns(tmp_path):
    flask = _repo(tmp_path / "flask", *FLASK_FILES)
    other = _repo(tmp_path / "other-repo", "src/main.py")  # has a src/ too, but no flask/
    index = _index(flask / "src", "flask/app.py", "flask/helpers.py", "flask/cli.py")
    assert foreign_store_warning(index, str(other / ".cognirepo"))


class _FakeGraph:
    def __init__(self):
        self.calls = 0
        self.saves = 0

    def remove_code_nodes(self):
        self.calls += 1
        return 7

    def save(self):
        self.saves += 1


def _store_with_index(monkeypatch, tmp_path, store_dir, index):
    import json

    index_file = tmp_path / "ast_index.json"
    index_file.write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "intelligence.indexer.ast_indexer._group_paths",
        lambda: (str(index_file), "", ""),
    )
    monkeypatch.setattr("core.config.paths.get_cognirepo_dir", lambda: str(store_dir))
    queue = tmp_path / "pending_tier2.json"
    monkeypatch.setattr("core.config.paths.pending_tier2_path", lambda: str(queue))
    return queue


def test_full_index_drops_the_code_graph_of_a_copied_store(tmp_path, monkeypatch, capsys):
    from intelligence.indexer.ast_indexer import drop_foreign_code_graph

    flask = _repo(tmp_path / "flask", *FLASK_FILES)
    other = _repo(tmp_path / "other-repo", "main.py")
    _store_with_index(monkeypatch, tmp_path, other / ".cognirepo", _index(flask, *FLASK_FILES))
    kg = _FakeGraph()
    assert drop_foreign_code_graph(kg) == 7
    assert kg.calls == 1
    err = capsys.readouterr().err
    assert str(flask) in err and "Memories and learnings" in err


def test_full_index_keeps_the_graph_of_this_repo(tmp_path, monkeypatch):
    from intelligence.indexer.ast_indexer import drop_foreign_code_graph

    repo = _repo(tmp_path / "repo", *FLASK_FILES)
    _store_with_index(monkeypatch, tmp_path, repo / ".cognirepo", _index(repo, *FLASK_FILES))
    kg = _FakeGraph()
    assert drop_foreign_code_graph(kg) == 0
    assert kg.calls == 0


def test_every_full_index_path_drops_the_foreign_graph(tmp_path, monkeypatch):
    """`cognirepo init` and setup call ASTIndexer.index_repo directly, not `_direct_index`.

    The cleanup must run inside index_repo, before repo_root is overwritten with this repo,
    or a copied store keeps the other repo's graph and stops warning (#558 review).
    """
    from intelligence.indexer import ast_indexer

    flask = _repo(tmp_path / "flask", *FLASK_FILES)
    other = _repo(tmp_path / "other-repo", "main.py")
    _store_with_index(monkeypatch, tmp_path, other / ".cognirepo", _index(flask, *FLASK_FILES))
    seen = []

    def fake_impl(self, repo_root, *_args):
        seen.append(("impl", kg.calls))
        return {}

    monkeypatch.setattr(ast_indexer.ASTIndexer, "_index_repo_impl", fake_impl)
    monkeypatch.setattr(ast_indexer, "_journal_settings", lambda: (False, 0, 0, False))
    kg = _FakeGraph()
    indexer = ast_indexer.ASTIndexer.__new__(ast_indexer.ASTIndexer)
    indexer.graph = kg
    indexer.index_repo(str(other), embed=False)
    assert seen == [("impl", 1)]  # graph dropped once, before the walk


def test_copied_store_loses_its_tier2_queue(tmp_path, monkeypatch):
    """A queue of absolute paths into the other repo must not start a Tier 2 pass here."""
    import json

    from intelligence.indexer.ast_indexer import drop_foreign_code_graph

    flask = _repo(tmp_path / "flask", *FLASK_FILES)
    other = _repo(tmp_path / "other-repo", "main.py")
    queue = _store_with_index(monkeypatch, tmp_path, other / ".cognirepo", _index(flask, *FLASK_FILES))
    queue.write_text(json.dumps({"repo_root": str(flask), "files": [{"path": str(flask / "app.py")}]}))
    drop_foreign_code_graph(_FakeGraph(), str(other))
    assert not queue.exists()


def test_this_repos_tier2_queue_is_kept(tmp_path, monkeypatch):
    from intelligence.indexer.ast_indexer import drop_foreign_code_graph

    repo = _repo(tmp_path / "repo", *FLASK_FILES)
    queue = _store_with_index(monkeypatch, tmp_path, repo / ".cognirepo", _index(repo, *FLASK_FILES))
    queue.write_text("{}")
    drop_foreign_code_graph(_FakeGraph(), str(repo))
    assert queue.exists()


def test_store_chosen_with_cognirepo_dir_is_not_called_copied(tmp_path, monkeypatch):
    """COGNIREPO_DIR=/data/projA/.cognirepo for a repo at /src/projA is not a copy."""
    from intelligence.indexer.ast_indexer import drop_foreign_code_graph

    repo = _repo(tmp_path / "src" / "projA", *FLASK_FILES)
    store = tmp_path / "data" / "projA" / ".cognirepo"
    store.mkdir(parents=True)
    index = _index(repo, *FLASK_FILES)
    assert foreign_store_warning(index, str(store))  # without the override it would warn
    monkeypatch.setenv("COGNIREPO_DIR", str(store))
    assert foreign_store_warning(index, str(store)) is None
    _store_with_index(monkeypatch, tmp_path, store, index)
    kg = _FakeGraph()
    assert drop_foreign_code_graph(kg, str(repo)) == 0
    assert kg.calls == 0


def test_graph_is_kept_when_the_old_index_names_the_directory_being_indexed(tmp_path, monkeypatch):
    from intelligence.indexer.ast_indexer import drop_foreign_code_graph

    flask = _repo(tmp_path / "flask", *FLASK_FILES)
    other = _repo(tmp_path / "other-repo", "main.py")
    _store_with_index(monkeypatch, tmp_path, other / ".cognirepo", _index(flask, *FLASK_FILES))
    kg = _FakeGraph()
    assert drop_foreign_code_graph(kg, str(flask)) == 0
    assert kg.calls == 0


def _indexer_on_copied_store(tmp_path, monkeypatch, journal_enabled, begin_journal=None):
    from intelligence.indexer import ast_indexer

    flask = _repo(tmp_path / "flask", *FLASK_FILES)
    other = _repo(tmp_path / "other-repo", "main.py")
    _store_with_index(monkeypatch, tmp_path, other / ".cognirepo", _index(flask, *FLASK_FILES))
    monkeypatch.setattr(ast_indexer.ASTIndexer, "_index_repo_impl", lambda self, *a: {})
    monkeypatch.setattr(ast_indexer, "_journal_settings", lambda: (journal_enabled, 0, 0, False))
    kg = _FakeGraph()
    kg.begin_journal = begin_journal or (lambda *a, **k: None)
    kg.end_journal = lambda: None
    indexer = ast_indexer.ASTIndexer.__new__(ast_indexer.ASTIndexer)
    indexer.graph = kg
    return indexer, kg, other


def test_a_run_refused_by_the_journal_lease_drops_nothing(tmp_path, monkeypatch):
    """A second `index-repo` that loses the writer lease must not delete committed nodes."""
    import pytest

    from data.graph.journal import JournalBusy

    def busy(*_a, **_k):
        raise JournalBusy("another indexer owns the graph")

    indexer, kg, other = _indexer_on_copied_store(tmp_path, monkeypatch, True, busy)
    with pytest.raises(JournalBusy):
        indexer.index_repo(str(other), embed=False)
    assert kg.calls == 0 and kg.saves == 0


def test_removal_is_saved_when_no_journal_records_it(tmp_path, monkeypatch):
    """`--no-graph` with the journal off never saves the graph later, so save the removal now."""
    indexer, kg, other = _indexer_on_copied_store(tmp_path, monkeypatch, False)
    indexer.index_repo(str(other), embed=False)
    assert (kg.calls, kg.saves) == (1, 1)


def test_removal_is_left_to_the_journal_when_one_is_held(tmp_path, monkeypatch):
    indexer, kg, other = _indexer_on_copied_store(tmp_path, monkeypatch, True)
    indexer.index_repo(str(other), embed=False)
    assert (kg.calls, kg.saves) == (1, 0)
