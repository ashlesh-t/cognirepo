# SPDX-FileCopyrightText: 2026 lb1192176991-lab
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""tests/test_mcp_token_budget.py — CI gate for #382 (tools/list token budget).

Counts tokens per registered MCP tool as compact JSON
{name, description, inputSchema} with tiktoken cl100k_base and asserts the
budget targets (4,000 total, no single tool over 400). Marked xfail until the
trim groups land; the final sub-issue of #382 removes the marker.
"""
from __future__ import annotations

import asyncio
import json

import pytest
import tiktoken

from interface.server import mcp_server


def _tool_token_rows() -> list[tuple[str, int]]:
    """(name, token_count) per registered tool, measured exactly as #382 describes."""
    enc = tiktoken.get_encoding("cl100k_base")
    tools = asyncio.run(mcp_server.mcp.list_tools())
    rows: list[tuple[str, int]] = []
    for tool in tools:
        record = {
            "name": tool.name,
            "description": tool.description,
            "inputSchema": tool.inputSchema,
        }
        count = len(enc.encode(json.dumps(record, separators=(",", ":"))))
        rows.append((tool.name, count))
    return rows


class TestMcpTokenBudget:
    def test_print_per_tool_token_table(self, capsys):
        """Always prints the per-tool table and the total (see #382)."""
        rows = _tool_token_rows()
        total = sum(count for _, count in rows)
        with capsys.disabled():
            print(
                "per-tool tokens (cl100k_base, "
                "compact JSON {name, description, inputSchema}):"
            )
            for name, count in sorted(rows, key=lambda row: -row[1]):
                print(f"{count:5d}  {name}")
            print(f"total: {total}")

    @pytest.mark.xfail(strict=False, reason="budget not met yet, see #382")
    def test_total_tokens_at_most_4000(self):
        rows = _tool_token_rows()
        total = sum(count for _, count in rows)
        assert total <= 4000

    @pytest.mark.xfail(strict=False, reason="budget not met yet, see #382")
    def test_no_tool_over_400_tokens(self):
        rows = _tool_token_rows()
        over = [(name, count) for name, count in rows if count > 400]
        assert not over, f"tools over 400 tokens: {over}"
