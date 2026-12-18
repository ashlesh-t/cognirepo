# SPDX-FileCopyrightText: 2026 Surgoz
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Rust type declarations and default trait methods in the symbol index (#517)."""

import pytest
from tree_sitter import Parser

from intelligence.indexer.ast_indexer import _extract_symbols_ts
from intelligence.indexer.language_registry import _get_language

pytest.importorskip("tree_sitter_rust")


def test_rust_types_and_default_trait_method():
    """Index the enclosing trait without losing its method implementation."""
    source = b"""
        trait Shape {
            fn area(&self) -> u32 { 0 }
        }
        enum Color { Red, Blue }
        union Bits { integer: u32, float: f32 }
        struct Point;
    """
    tree = Parser(_get_language(".rs")).parse(source)
    symbols = _extract_symbols_ts(tree, source, ".rs")
    classes = {s["name"] for s in symbols if s["type"] == "CLASS"}
    assert classes == {"Shape", "Color", "Bits", "Point"}
    assert any(s["name"] == "area" and s["type"] == "FUNCTION" for s in symbols)
