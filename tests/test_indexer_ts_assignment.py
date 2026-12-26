# SPDX-FileCopyrightText: 2026 Boulea7
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Regression tests for functions assigned to JavaScript/TypeScript members."""

import pytest
from tree_sitter import Parser

from intelligence.indexer.ast_indexer import _extract_symbols_ts
from intelligence.indexer.language_registry import _get_language


@pytest.mark.parametrize("ext", [".js", ".ts"])
def test_member_assignment_functions_are_named_and_calls_are_attributed(ext):
    """Anonymous member-assigned functions become symbols with their property names."""
    grammar = "tree_sitter_typescript" if ext == ".ts" else "tree_sitter_javascript"
    pytest.importorskip(grammar)
    source = b"""\
var req = {};
req.accepts = function () { helper(); };
req.arrow = () => arrowHelper();
module.exports.other = async function () { otherHelper(); };
exports.query = function query() { queryHelper(); };
"""
    tree = Parser(_get_language(ext)).parse(source)
    assert not tree.root_node.has_error
    symbols = [s for s in _extract_symbols_ts(tree, source, ext) if s["type"] == "FUNCTION"]
    assert [(s["name"], s["calls"]) for s in symbols] == [
        ("accepts", ["helper"]),
        ("arrow", ["arrowHelper"]),
        ("other", ["otherHelper"]),
        ("query", ["queryHelper"]),
    ]


@pytest.mark.parametrize("ext", [".js", ".ts"])
def test_member_assignment_aliases_keep_their_calls(ext):
    """Both public aliases and a distinct function name are searchable."""
    pytest.importorskip("tree_sitter_typescript" if ext == ".ts" else "tree_sitter_javascript")
    source = b"""\
res.json = function sendJson() {
    helper();
    function nested() { hidden(); }
    class Local { handle() { deepest(); } }
};
req.get = req.header = function () { readHeader(() => callback()); };
req.set = req.write = function write() { writeHeader(); };
req.value = req.count = 1;
"""
    tree = Parser(_get_language(ext)).parse(source)
    assert not tree.root_node.has_error
    symbols = [s for s in _extract_symbols_ts(tree, source, ext) if s["type"] == "FUNCTION"]
    assert [(s["name"], s["calls"]) for s in symbols] == [
        ("json", ["helper"]),
        ("sendJson", ["helper"]),
        ("nested", ["hidden"]),
        ("handle", ["deepest"]),
        ("get", ["readHeader", "callback"]),
        ("header", ["readHeader", "callback"]),
        ("set", ["writeHeader"]),
        ("write", ["writeHeader"]),
    ]
