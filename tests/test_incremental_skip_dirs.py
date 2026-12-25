# pylint: disable=missing-docstring, import-outside-toplevel
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Incremental indexing skips the same dependency dirs as a full index (COG-135)."""
from unittest.mock import MagicMock


def test_incremental_index_leaves_vendor_out(tmp_path, monkeypatch):
    from interface.cli import main
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    for rel in ("main.py", "vendor/v.py"):
        (tmp_path / rel).parent.mkdir(exist_ok=True)
        (tmp_path / rel).write_text("def f():\n    pass\n", encoding="utf-8")
    indexer = MagicMock()
    indexer.index_data = {"files": {}}
    indexer.index_file.return_value = {"symbols": []}
    indexer.purge_tombstones.return_value = set()
    monkeypatch.setattr("intelligence.indexer.ast_indexer.ASTIndexer", lambda graph: indexer)
    monkeypatch.setattr("data.graph.knowledge_graph.KnowledgeGraph", MagicMock())
    monkeypatch.setattr("core.config.graph_mode.graph_disabled", lambda: True)

    main._incremental_index(["main.py", "vendor/v.py"], "--files", embed=False)

    assert [c.args[0] for c in indexer.index_file.call_args_list] == ["main.py"]
