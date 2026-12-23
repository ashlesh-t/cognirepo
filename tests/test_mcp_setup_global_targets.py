# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tests/test_mcp_setup_global_targets.py — #402.

``mcp-setup --global`` used to be honoured only for the claude and gemini targets. For
``--target cursor`` and ``--target vscode`` it exited 0 and wrote only project files, with no hint that
``--global`` had been ignored.
"""
from __future__ import annotations

import json

import pytest

from interface.cli.init_project import setup_mcp


@pytest.fixture()
def home_and_project(tmp_path, monkeypatch):
    home = tmp_path / "home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(project)
    return home, project


def test_cursor_global_writes_user_config_and_keeps_other_servers(home_and_project):
    home, project = home_and_project
    (home / ".cursor").mkdir()
    (home / ".cursor" / "mcp.json").write_text(json.dumps(
        {"mcpServers": {"other": {"command": "other-bin", "args": ["x"]}}}))

    setup_mcp(["cursor"], "demo", str(project), global_scope=True)

    cfg = json.loads((home / ".cursor" / "mcp.json").read_text())
    assert cfg["mcpServers"]["other"] == {"command": "other-bin", "args": ["x"]}
    assert "cognirepo-demo" in cfg["mcpServers"]
    assert cfg["mcpServers"]["cognirepo-demo"]["args"][-2:] == ["--project-dir", str(project)]
    # the project-level file is still written
    assert (project / ".cursor" / "mcp.json").exists()


def test_cursor_global_creates_user_config_when_missing(home_and_project):
    home, project = home_and_project

    setup_mcp(["cursor"], "demo", str(project), global_scope=True)

    cfg = json.loads((home / ".cursor" / "mcp.json").read_text())
    assert "cognirepo-demo" in cfg["mcpServers"]


def test_cursor_without_global_leaves_user_config_alone(home_and_project):
    home, project = home_and_project

    setup_mcp(["cursor"], "demo", str(project), global_scope=False)

    assert not (home / ".cursor" / "mcp.json").exists()
    assert (project / ".cursor" / "mcp.json").exists()


def test_cursor_global_does_not_overwrite_unparseable_user_config(home_and_project, capsys):
    home, project = home_and_project
    (home / ".cursor").mkdir()
    broken = home / ".cursor" / "mcp.json"
    broken.write_text("{ not json")

    setup_mcp(["cursor"], "demo", str(project), global_scope=True)

    assert broken.read_text() == "{ not json"
    assert "left it unchanged" in capsys.readouterr().out


def test_vscode_global_says_it_is_not_supported(home_and_project, capsys):
    home, project = home_and_project

    setup_mcp(["vscode"], "demo", str(project), global_scope=True)

    out = capsys.readouterr().out
    assert "--global is not supported for the vscode target" in out
    assert (project / ".vscode" / "mcp.json").exists()


def test_vscode_without_global_prints_no_notice(home_and_project, capsys):
    home, project = home_and_project

    setup_mcp(["vscode"], "demo", str(project), global_scope=False)

    assert "not supported" not in capsys.readouterr().out
