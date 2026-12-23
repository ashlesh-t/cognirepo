# pylint: disable=missing-docstring, redefined-outer-name, unused-argument
# SPDX-FileCopyrightText: 2026 Ashlesh T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Memories moved out by `prune --archive` can be searched again, opt-in (#557)."""
import json
import os

import pytest

from core.config.paths import get_path
from data.memory import memory_archive
from ops.cron import prune_memory

ZEBRA = "zebra deployment uses the blue-green switch"
OTHER = "parser rejects unterminated strings"


def _archive(*texts):
    return prune_memory._archive_entries(  # pylint: disable=protected-access
        [{"text": t, "source": "debug", "importance": 0.2, "faiss_row": i} for i, t in enumerate(texts)])


def test_archived_memory_is_found_and_marked(isolated_cognirepo):
    _archive(ZEBRA, OTHER)
    hits = memory_archive.search_archived_memories("how does the zebra deployment switch work")
    assert [h["text"] for h in hits] == [ZEBRA]
    assert hits[0]["archived"] is True and hits[0]["source"] == "debug"
    assert "faiss_row" not in hits[0]
    assert 0 < hits[0]["score"] <= 1


def test_best_match_first_across_files_and_limit(isolated_cognirepo):
    _archive("zebra notes")
    _archive(ZEBRA, OTHER)
    hits = memory_archive.search_archived_memories("zebra deployment switch", limit=5)
    assert [h["text"] for h in hits] == [ZEBRA, "zebra notes"]
    assert memory_archive.search_archived_memories("zebra deployment switch", limit=1)[0]["text"] == ZEBRA
    assert memory_archive.search_archived_memories("nothing in common here") == []
    assert memory_archive.search_archived_memories("   ") == []


def test_no_archive_and_unreadable_files(isolated_cognirepo):
    assert memory_archive.search_archived_memories("zebra") == []
    os.makedirs(get_path("archive"), exist_ok=True)
    with open(os.path.join(get_path("archive"), "pruned_20260101_000000_000000.json"), "w",
              encoding="utf-8") as fh:
        fh.write("{not json")
    _archive(ZEBRA)
    assert [h["text"] for h in memory_archive.search_archived_memories("zebra")] == [ZEBRA]


def test_encrypted_archive_is_read(isolated_cognirepo, monkeypatch):
    fernet = pytest.importorskip("cryptography.fernet")
    from core.security import encryption
    keys: dict = {}
    monkeypatch.setattr(encryption, "get_or_create_key",
                        lambda pid: keys.setdefault(pid, fernet.Fernet.generate_key()))
    cfg_path = isolated_cognirepo / ".cognirepo" / "config.json"
    cfg = json.loads(cfg_path.read_text())
    cfg.setdefault("storage", {})["encrypt"] = True
    cfg_path.write_text(json.dumps(cfg))
    path = _archive(ZEBRA)
    with open(path, "rb") as fh:
        assert b"zebra" not in fh.read()                       # precondition: the archive is ciphertext
    assert [h["text"] for h in memory_archive.search_archived_memories("zebra")] == [ZEBRA]


def test_retrieve_memory_default_is_unchanged(isolated_cognirepo, monkeypatch):
    from interface.tools import retrieve_memory as tool
    live = [{"text": "live hit", "source": "memory", "final_score": 0.9}]
    monkeypatch.setattr(tool, "hybrid_retrieve", lambda q, k, min_score=None: list(live))
    _archive(ZEBRA)
    assert tool.retrieve_memory("zebra deployment", 5) == live
    both = tool.retrieve_memory("zebra deployment", 5, include_archived=True)
    assert [r["text"] for r in both] == ["live hit", ZEBRA]
    assert "archived" not in both[0] and both[1]["archived"] is True
    # structured output keeps its shape
    assert set(tool.retrieve_memory("zebra", 5, structured=True, include_archived=True)) == {
        "code_hits", "doc_hits", "confidence"}


def test_mcp_tool_and_cli_flag(isolated_cognirepo, monkeypatch, capsys):
    from interface.cli import main as cli_main
    from interface.server import mcp_server
    from interface.tools import retrieve_memory as tool
    monkeypatch.setattr(tool, "hybrid_retrieve", lambda q, k, min_score=None: [])
    _archive(ZEBRA)
    assert mcp_server.retrieve_memory("zebra deployment") == []
    hits = mcp_server.retrieve_memory("zebra deployment", include_archived=True)
    assert [(h["text"], h["archived"]) for h in hits] == [(ZEBRA, True)]

    cli_main._print_results(cli_main._direct_retrieve(  # pylint: disable=protected-access
        "zebra deployment", 5, include_archived=True))
    out = capsys.readouterr().out
    assert ZEBRA in out and "archived: yes" in out
