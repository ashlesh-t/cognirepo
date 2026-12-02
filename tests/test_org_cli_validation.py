# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT

"""Tests for repo-path validation in `org link-repos` and `init --parent-repo` (#302)."""

import sys
import pytest

from data.graph.org_graph import get_org_graph


def test_link_repos_rejects_invalid_paths_without_mutating_graph(tmp_path, monkeypatch):
    from interface.cli.main import main

    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"
    unregistered = tmp_path / "unregistered"
    regular_file = tmp_path / "not_a_dir.txt"
    for d in (repo_a, repo_b, unregistered):
        d.mkdir()
    regular_file.write_text("hi", encoding="utf-8")

    og = get_org_graph()
    og.add_repo(str(repo_a))
    og.add_repo(str(repo_b))
    og.save()

    # 1. Nonexistent destination
    monkeypatch.setattr(sys, "argv", ["cognirepo", "org", "link-repos", str(repo_a), str(tmp_path / "missing")])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code != 0

    # 2. Regular file
    monkeypatch.setattr(sys, "argv", ["cognirepo", "org", "link-repos", str(repo_a), str(regular_file)])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code != 0

    # 3. Unregistered repo
    monkeypatch.setattr(sys, "argv", ["cognirepo", "org", "link-repos", str(repo_a), str(unregistered)])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code != 0

    # 4. Self-link
    monkeypatch.setattr(sys, "argv", ["cognirepo", "org", "link-repos", str(repo_a), str(repo_a)])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code != 0

    # Graph unchanged: only repo_a and repo_b, 0 edges
    og_after = get_org_graph()
    assert set(og_after.G.nodes) == {str(repo_a.resolve()), str(repo_b.resolve())}
    assert og_after.G.number_of_edges() == 0


def test_validate_org_repo_path_cases_for_parent_repo(tmp_path):
    from interface.cli.main import _validate_org_repo_path

    self_repo = tmp_path / "self_repo"
    unregistered = tmp_path / "unregistered"
    registered_parent = tmp_path / "parent"
    regular_file = tmp_path / "file.txt"
    for d in (self_repo, unregistered, registered_parent):
        d.mkdir()
    regular_file.write_text("x", encoding="utf-8")

    og = get_org_graph()
    og.add_repo(str(registered_parent))

    for bad in (str(tmp_path / "missing"), str(regular_file), str(self_repo), str(unregistered)):
        with pytest.raises(SystemExit) as exc:
            _validate_org_repo_path(
                bad,
                "--parent-repo",
                og=og,
                require_registered=True,
                self_path=str(self_repo),
            )
        assert exc.value.code != 0

    assert _validate_org_repo_path(
        str(registered_parent),
        "--parent-repo",
        og=og,
        require_registered=True,
        self_path=str(self_repo),
    ) == str(registered_parent.resolve())
