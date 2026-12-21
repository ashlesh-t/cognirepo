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
