# SPDX-FileCopyrightText: 2026 Abid Hasan
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""C++ struct and enum definitions in the symbol index (#519)."""

import pytest
from tree_sitter import Parser

from intelligence.indexer.ast_indexer import _extract_symbols_ts
from intelligence.indexer.language_registry import _get_language

pytest.importorskip("tree_sitter_cpp")


def _class_names(source: bytes) -> set[str]:
    tree = Parser(_get_language(".cpp")).parse(source)
    symbols = _extract_symbols_ts(tree, source, ".cpp")
    return {s["name"] for s in symbols if s["type"] == "CLASS"}


def test_cpp_struct_and_enum_definitions_are_indexed():
    """Struct, enum class and class definitions are all CLASS symbols."""
    source = b"""
        struct Point { int x; };
        enum class Color { Red };
        enum Plain { A, B };
        class Kept {};
    """
    assert _class_names(source) == {"Point", "Color", "Plain", "Kept"}


def test_cpp_struct_uses_and_forward_declarations_add_no_symbol():
    """Uses and forward declarations share the node type but are not definitions."""
    source = b"""
        struct Point;
        enum class Color;
        struct Point p;
        enum class Color c;
        void draw(struct Point q) {}
    """
    assert _class_names(source) == set()
