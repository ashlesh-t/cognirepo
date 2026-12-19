# SPDX-FileCopyrightText: 2026 Boulea7
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Class-field functions in JavaScript and TypeScript (#521)."""

import pytest
from tree_sitter import Parser

from intelligence.indexer.ast_indexer import _extract_symbols_ts
from intelligence.indexer.language_registry import _get_language


@pytest.mark.parametrize("ext", [".js", ".jsx", ".ts", ".tsx"])
def test_class_field_functions_keep_their_owner_and_calls(ext):
    """Only direct function initializers define handlers on the class."""
    grammar = "tree_sitter_typescript" if ext.startswith(".ts") else "tree_sitter_javascript"
    pytest.importorskip(grammar)
    source = b"""class Button {
    onClick = () => this.submit();
    static create = function build() { return makeButton(); };
    count = 0;
    label = format(() => text());
    render() { draw(); }
}
class Link {
    onClick = function () { follow(); };
}
"""
    tree = Parser(_get_language(ext)).parse(source)
    assert not tree.root_node.has_error
    symbols = _extract_symbols_ts(tree, source, ext)
    assert [(s["name"], s["type"], s["start_line"], s["calls"]) for s in symbols] == [
        ("Button", "CLASS", 1, []),
        ("Button.onClick", "FUNCTION", 2, ["submit"]),
        ("Button.create", "FUNCTION", 3, ["makeButton"]),
        ("render", "FUNCTION", 6, ["draw"]),
        ("Link", "CLASS", 8, []),
        ("Link.onClick", "FUNCTION", 9, ["follow"]),
    ]


@pytest.mark.parametrize("ext", [".js", ".jsx", ".ts", ".tsx"])
def test_class_expressions_and_nested_definitions(ext):
    """Keep the nearest class and preserve declarations inside a handler."""
    grammar = "tree_sitter_typescript" if ext.startswith(".ts") else "tree_sitter_javascript"
    pytest.importorskip(grammar)
    source = b"""const First = class First { run = () => one(); };
const Second = class { run = () => two(); };
class Outer {
    boxed = class Child { run = () => three(); };
    handle = () => {
        function helper() { inside(); }
        class Local { run = () => four(); }
        helper();
    };
}
"""
    tree = Parser(_get_language(ext)).parse(source)
    assert not tree.root_node.has_error
    symbols = _extract_symbols_ts(tree, source, ext)
    assert [(s["name"], s["calls"]) for s in symbols if s["type"] == "FUNCTION"] == [
        ("First.run", ["one"]),
        ("Second.run", ["two"]),
        ("Child.run", ["three"]),
        ("Outer.handle", ["helper"]),
        ("helper", ["inside"]),
        ("Local.run", ["four"]),
    ]
