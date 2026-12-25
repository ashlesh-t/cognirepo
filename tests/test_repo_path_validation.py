# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.
"""Allowed-roots validation matrix for MCP tools taking repo_path (#361)."""
from __future__ import annotations

import os
from pathlib import Path

import pytest


@pytest.fixture
def allowed_roots_env(tmp_path, monkeypatch):
    """Set up an isolated server project, a registered repo, an unregistered repo,
    an outside symlink inside the server project, and a nonexistent path."""
    from core.config import paths, repo_registry
    from interface.server import mcp_server

    global_dir = tmp_path / "global"
    global_dir.mkdir()
    server_repo = tmp_path / "server_repo"
    registered_repo = tmp_path / "registered_repo"
    unregistered_repo = tmp_path / "unregistered_repo"
    outside_secret = tmp_path / "outside_secret"
    nonexistent = tmp_path / "does_not_exist"

    for repo in (server_repo, registered_repo):
        for sub in ("memory", "graph", "index", "sessions", "vector_db"):
            (repo / ".cognirepo" / sub).mkdir(parents=True, exist_ok=True)

    unregistered_repo.mkdir()
    outside_secret.mkdir()

    # Symlink placed inside the server's own project that escapes to outside_secret.
    escape_symlink = server_repo / "escape_link"
    os.symlink(str(outside_secret), str(escape_symlink))

    paths.set_global_dir(str(global_dir))
    paths.set_cognirepo_dir(str(server_repo / ".cognirepo"))
    monkeypatch.chdir(server_repo)
    monkeypatch.setattr(mcp_server, "_GRAPH", None)
    monkeypatch.setattr(mcp_server, "_INDEXER", None)

    repo_registry.register_repo(str(registered_repo))

    # Plant a sentinel marker in the server's own store to prove disallowed calls
    # neither read nor mutate server data.
    sentinel = server_repo / ".cognirepo" / "sentinel.txt"
    sentinel.write_text("server-only-sentinel", encoding="utf-8")

    return {
        "server_repo": server_repo,
        "registered_repo": registered_repo,
        "unregistered_repo": unregistered_repo,
        "outside_secret": outside_secret,
        "escape_symlink": escape_symlink,
        "nonexistent": nonexistent,
        "global_dir": global_dir,
        "sentinel": sentinel,
    }


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    snap: dict[str, bytes] = {}
    if not root.exists():
        return snap
    for p in sorted(root.rglob("*")):
        if p.is_file():
            snap[str(p.relative_to(root))] = p.read_bytes()
    return snap


def _bad_path(env: dict, kind: str) -> str:
    if kind == "nonexistent":
        return str(env["nonexistent"])
    if kind == "dotdot_escape":
        return os.path.join("..", "..")
    if kind == "outside_symlink":
        return str(env["escape_symlink"])
    if kind == "unregistered_abs":
        return str(env["unregistered_repo"])
    raise AssertionError(f"unknown bad path kind: {kind}")


def _assert_refused(result: object, expected_path: str) -> None:
    assert isinstance(result, dict), f"expected shared error dict, got {type(result)}: {result!r}"
    assert result.get("code") == "invalid_repo_path", result
    assert result.get("repo_path") == expected_path, result
    assert isinstance(result.get("error"), str) and result["error"], result
    assert "cognirepo init" in str(result.get("hint", "")), result
    # Must never report write success or leak server data keys.
    assert result.get("stored") is not True
    assert result.get("logged") is not True
    assert result.get("linked") is not True
    assert "sections" not in result
    assert "server-only-sentinel" not in str(result)


BAD_KINDS = ("nonexistent", "dotdot_escape", "outside_symlink", "unregistered_abs")


@pytest.mark.parametrize("bad_kind", BAD_KINDS)
def test_write_tools_refuse_disallowed_paths_without_side_effects(allowed_roots_env, bad_kind):
    from interface.server import mcp_server

    bad = _bad_path(allowed_roots_env, bad_kind)
    server_before = _snapshot_tree(allowed_roots_env["server_repo"] / ".cognirepo")
    unreg_before = _snapshot_tree(allowed_roots_env["unregistered_repo"])
    outside_before = _snapshot_tree(allowed_roots_env["outside_secret"])

    calls = [
        mcp_server.store_memory("secret fact", source="test", repo_path=bad),
        mcp_server.supersede_learning("0", "replacement", repo_path=bad),
        mcp_server.record_decision("dec", "why", repo_path=bad),
        mcp_server.log_episode("ev", repo_path=bad),
        mcp_server.record_user_preference("tone", "short", repo_path=bad),
        mcp_server.record_error("boom", "fix", repo_path=bad),
        mcp_server.link_repos(str(allowed_roots_env["server_repo"]), bad),
        mcp_server.link_repos(bad, str(allowed_roots_env["registered_repo"])),
    ]
    for res in calls:
        _assert_refused(res, bad)

    # Zero side effects on server store, unregistered dir, outside dir, or nonexistent dir.
    assert _snapshot_tree(allowed_roots_env["server_repo"] / ".cognirepo") == server_before
    assert _snapshot_tree(allowed_roots_env["unregistered_repo"]) == unreg_before
    assert _snapshot_tree(allowed_roots_env["outside_secret"]) == outside_before
    assert not allowed_roots_env["nonexistent"].exists()


@pytest.mark.parametrize("bad_kind", BAD_KINDS)
def test_read_tools_refuse_disallowed_paths_with_shared_error_shape(allowed_roots_env, bad_kind):
    from interface.server import mcp_server

    bad = _bad_path(allowed_roots_env, bad_kind)
    server_before = _snapshot_tree(allowed_roots_env["server_repo"] / ".cognirepo")

    calls = [
        mcp_server.retrieve_memory("sentinel", repo_path=bad),
        mcp_server.context_pack("sentinel", repo_path=bad),
        mcp_server.lookup_symbol("foo", repo_path=bad),
        mcp_server.search_token("foo", repo_path=bad),
        mcp_server.who_calls("foo", repo_path=bad),
        mcp_server.subgraph("foo", repo_path=bad),
        mcp_server.episodic_search("foo", repo_path=bad),
        mcp_server.graph_stats(repo_path=bad),
        mcp_server.architecture_overview(repo_path=bad),
        mcp_server.get_session_brief(repo_path=bad),
        mcp_server.get_last_context(repo_path=bad),
        mcp_server.get_session_history(repo_path=bad),
        mcp_server.get_user_profile(repo_path=bad),
        mcp_server.get_error_patterns(repo_path=bad),
        mcp_server.get_service_endpoints(repo_path=bad),
        mcp_server.generate_insights(since="90d", repo_path=bad),
    ]
    for res in calls:
        _assert_refused(res, bad)

    assert _snapshot_tree(allowed_roots_env["server_repo"] / ".cognirepo") == server_before


def test_registered_repo_and_server_project_and_subdirs_are_allowed(allowed_roots_env):
    from interface.server import mcp_server

    reg = allowed_roots_env["registered_repo"]
    reg_sub = reg / "packages" / "core"
    reg_sub.mkdir(parents=True)
    srv = allowed_roots_env["server_repo"]
    srv_sub = srv / "src"
    srv_sub.mkdir()

    for ok_path in (str(reg), str(reg_sub), str(srv), str(srv_sub)):
        stats = mcp_server.graph_stats(repo_path=ok_path)
        assert isinstance(stats, dict) and stats.get("code") != "invalid_repo_path", (ok_path, stats)
        eps = mcp_server.get_service_endpoints(repo_path=ok_path)
        assert isinstance(eps, dict) and eps.get("code") != "invalid_repo_path", (ok_path, eps)
        ep_log = mcp_server.log_episode("allowed check", repo_path=ok_path)
        assert ep_log.get("logged") is True, (ok_path, ep_log)

    linked = mcp_server.link_repos(str(srv), str(reg))
    assert linked.get("linked") is True, linked


def test_architecture_overview_bad_repo_path_through_mcp_call_tool(allowed_roots_env):
    import asyncio
    import json
    from interface.server import mcp_server

    bad = str(allowed_roots_env["outside_secret"])
    raw = asyncio.run(mcp_server.mcp.call_tool("architecture_overview", {"repo_path": bad}))
    items = raw[0] if isinstance(raw, tuple) else raw
    payload = json.loads(items[0].text)
    _assert_refused(payload, bad)


def test_find_symbol_path_validates_from_repo_and_to_repo(allowed_roots_env):
    import asyncio
    import json
    from interface.server import mcp_server

    bad = str(allowed_roots_env["outside_secret"])
    srv = str(allowed_roots_env["server_repo"])

    _assert_refused(mcp_server.find_symbol_path("foo", "bar", from_repo=bad), bad)
    _assert_refused(mcp_server.find_symbol_path("foo", "bar", to_repo=bad), bad)
    _assert_refused(mcp_server.find_symbol_path("foo", "bar", from_repo=srv, to_repo=bad), bad)

    raw = asyncio.run(
        mcp_server.mcp.call_tool(
            "find_symbol_path",
            {"from_symbol": "foo", "to_symbol": "bar", "from_repo": bad},
        )
    )
    items = raw[0] if isinstance(raw, tuple) else raw
    _assert_refused(json.loads(items[0].text), bad)

    ok_res = mcp_server.find_symbol_path("foo", "bar", from_repo=srv, to_repo=srv)
    assert isinstance(ok_res, dict) and ok_res.get("code") != "invalid_repo_path", ok_res


@pytest.mark.parametrize("target, expected", [
    ("registered_repo", []),
    ("server_repo", ["src/a.py::run"]),
])
def test_only_own_repo_hits_are_counted(allowed_roots_env, monkeypatch, target, expected):
    from data.graph import behaviour_tracker
    from interface.server import mcp_server

    recorded = []
    monkeypatch.setattr(behaviour_tracker.BehaviourTracker, "record_query",
                        lambda self, query_id, query_text, retrieved_symbols, **kw: recorded.extend(retrieved_symbols))
    monkeypatch.setattr(mcp_server, "_behaviour_enabled", lambda: True)
    mcp_server._behaviour_record_query(
        "run", [{"name": "run", "file": "src/a.py", "score": 1.0}], str(allowed_roots_env[target]))
    assert recorded == expected
