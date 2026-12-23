# pylint: disable=missing-docstring, redefined-outer-name
"""tests/test_org_unlink_repos.py — org unlink-repos removes dependency edges."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest


def _run(tmp_path, cwd, *args):
    env = {**os.environ, "COGNIREPO_ORG_GRAPH": str(tmp_path / "org_graph.pkl")}
    return subprocess.run(
        [sys.executable, "-m", "interface.cli.main", *args],
        capture_output=True, text=True, timeout=60, env=env, cwd=str(cwd) if cwd else None,
    )


@pytest.fixture()
def linked(tmp_path):
    a, b = tmp_path / "repo_a", tmp_path / "repo_b"
    for repo in (a, b):
        repo.mkdir()
        res = _run(tmp_path, repo, "init", "--no-index", "--non-interactive")
        assert res.returncode == 0, res.stderr
    res = _run(tmp_path, None, "org", "link-repos", str(a), str(b))
    assert res.returncode == 0, res.stderr
    return a, b


@pytest.mark.parametrize("reverse", [False, True])
def test_unlink_removes_both_directions(tmp_path, linked, reverse):
    a, b = reversed(linked) if reverse else linked
    res = _run(tmp_path, None, "org", "unlink-repos", str(a), str(b))
    assert res.returncode == 0, res.stderr
    assert "Unlinked" in res.stdout
    # a second run finds nothing, in either order
    for x, y in ((a, b), (b, a)):
        res = _run(tmp_path, None, "org", "unlink-repos", str(x), str(y))
        assert res.returncode != 0
        assert "no edge" in res.stderr


def test_other_type_is_not_removed(tmp_path, linked):
    a, b = linked
    res = _run(tmp_path, None, "org", "unlink-repos", str(a), str(b), "--type", "CALLS_API")
    assert res.returncode != 0
    assert "no edge of type CALLS_API" in res.stderr
    res = _run(tmp_path, None, "org", "unlink-repos", str(a), str(b), "--type", "IMPORTS")
    assert res.returncode == 0, res.stderr


def test_parent_child_link_is_kept(tmp_path):
    hub, svc = tmp_path / "hub", tmp_path / "svc"
    hub.mkdir()
    svc.mkdir()
    res = _run(tmp_path, hub, "init", "--no-index", "--non-interactive")
    assert res.returncode == 0, res.stderr
    res = _run(tmp_path, svc, "init", "--no-index", "--non-interactive", "--parent-repo", str(hub))
    assert res.returncode == 0, res.stderr
    res = _run(tmp_path, None, "org", "unlink-repos", str(hub), str(svc))
    assert res.returncode != 0
    assert "no edge" in res.stderr


def test_mcp_link_repos_does_not_restore_removed_edge(tmp_path, monkeypatch):
    from data.graph import org_graph
    from interface.server import mcp_server

    monkeypatch.setenv("COGNIREPO_ORG_GRAPH", str(tmp_path / "org_graph.pkl"))
    monkeypatch.setattr(mcp_server, "_resolve_allowed_repo_path", lambda p: (p, None))
    a, b, c, d = (str(tmp_path / name) for name in "abcd")

    first = org_graph.OrgGraph()
    first.link(a, b)
    first.save()
    org_graph.invalidate_org_graph()
    assert org_graph.get_org_graph().G.has_edge(a, b)  # now cached, as in a running server

    other = org_graph.OrgGraph()
    other.unlink(a, b)
    other.save(removed=[(a, b), (b, a)])

    mcp_server.link_repos(c, d)

    final = org_graph.OrgGraph()
    assert final.G.has_edge(c, d)
    assert not final.G.has_edge(a, b)
    org_graph.invalidate_org_graph()


def test_read_path_sees_edge_removed_by_another_process(tmp_path, monkeypatch):
    from data.graph import org_graph

    monkeypatch.setenv("COGNIREPO_ORG_GRAPH", str(tmp_path / "org_graph.pkl"))
    a, b = str(tmp_path / "a"), str(tmp_path / "b")

    first = org_graph.OrgGraph()
    first.link(a, b)
    first.save()
    org_graph.invalidate_org_graph()
    assert org_graph.get_org_graph().G.has_edge(a, b)  # cached, as in a running server

    other = org_graph.OrgGraph()  # the CLI, in another process
    other.unlink(a, b)
    other.save(removed=[(a, b), (b, a)])

    # the org_* read tools all call get_org_graph(), so they stop reporting the edge
    assert not org_graph.get_org_graph().G.has_edge(a, b)
    org_graph.invalidate_org_graph()


def test_unlink_handles_two_kinds_between_the_same_repos(tmp_path, linked):
    """#360: IMPORTS and CALLS_API coexist; --type removes one, no --type removes the rest."""
    a, b = linked
    res = _run(tmp_path, None, "org", "link-repos", str(a), str(b), "--type", "CALLS_API")
    assert res.returncode == 0, res.stderr

    def kinds():
        out = _run(tmp_path, None, "org", "graph", "--json")
        assert out.returncode == 0, out.stderr
        return sorted(e["kind"] for e in json.loads(out.stdout)["edges"] if e["src"] == os.path.realpath(a))

    assert kinds() == ["CALLS_API", "IMPORTS"]

    res = _run(tmp_path, None, "org", "unlink-repos", str(a), str(b), "--type", "IMPORTS")
    assert res.returncode == 0, res.stderr
    assert kinds() == ["CALLS_API"]  # the save did not bring IMPORTS back

    res = _run(tmp_path, None, "org", "unlink-repos", str(a), str(b))
    assert res.returncode == 0, res.stderr
    assert kinds() == []
