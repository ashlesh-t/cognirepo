# pylint: disable=missing-docstring, import-outside-toplevel, protected-access
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Regenerating agent directives keeps what the user wrote (COG-83)."""
import os

from interface.cli.init_project import _setup_copilot, _write_directives


def test_user_file_keeps_its_text_and_only_our_block_changes(tmp_path):
    path = tmp_path / "CLAUDE.md"
    path.write_text("my own rule\n", encoding="utf-8")
    _write_directives(str(path), "# CogniRepo\nv1\n")
    path.write_text(path.read_text(encoding="utf-8") + "added later\n", encoding="utf-8")
    _write_directives(str(path), "# CogniRepo\nv2\n")
    text = path.read_text(encoding="utf-8")
    assert "my own rule" in text and "added later" in text
    assert "v2" in text and "v1" not in text and text.count("cognirepo:start") == 1


def test_an_old_generated_file_is_replaced_and_backed_up(tmp_path):
    path = tmp_path / "CLAUDE.md"
    path.write_text("# CogniRepo\nold\nuser line\n", encoding="utf-8")
    _write_directives(str(path), "# CogniRepo\nnew\n")
    assert "user line" not in path.read_text(encoding="utf-8")
    assert "user line" in (tmp_path / "CLAUDE.md.bak").read_text(encoding="utf-8")


def test_copilot_instructions_keep_the_users_text(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / ".github" / "copilot-instructions.md"
    path.parent.mkdir()
    path.write_text("my own copilot rule\n", encoding="utf-8")
    _setup_copilot("proj", str(tmp_path))
    _setup_copilot("proj", str(tmp_path))
    text = path.read_text(encoding="utf-8")
    assert text.startswith("my own copilot rule") and text.count("cognirepo:start") == 1


def test_a_symlinked_directive_file_stays_a_link_and_its_target_is_updated(tmp_path):
    target = tmp_path / "AGENTS.md"
    target.write_text("shared rules\n", encoding="utf-8")
    link = tmp_path / ".claude" / "CLAUDE.md"
    link.parent.mkdir()
    link.symlink_to(os.path.join("..", "AGENTS.md"))
    _write_directives(str(link), "# CogniRepo\nv1\n")
    assert link.is_symlink()
    text = target.read_text(encoding="utf-8")
    assert "shared rules" in text and "v1" in text
