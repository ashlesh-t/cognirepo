# SPDX-FileCopyrightText: 2026 loaff123
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Rust path calls in the symbol index (#516)."""

import pytest
from tree_sitter import Parser

from intelligence.indexer.ast_indexer import _extract_symbols_ts
from intelligence.indexer.language_registry import _get_language

pytest.importorskip("tree_sitter_rust")


def test_rust_calls_use_the_final_identifier():
    """Keep plain and method calls alongside associated and module functions."""
    source = b"""
        impl Foo {
            fn f(&self) {
                Self::g();
                Foo::bar();
                a::b::c();
                h();
                self.m();
            }
        }
    """
    tree = Parser(_get_language(".rs")).parse(source)
    symbols = _extract_symbols_ts(tree, source, ".rs")
    caller = next(s for s in symbols if s["name"] == "f")
    assert caller["calls"] == ["g", "bar", "c", "h", "m"]


def test_rust_turbofish_calls_use_the_underlying_function():
    """Generic arguments can wrap path, plain and method calls."""
    source = b"fn f<T>(s: S) { Foo::bar::<u8>(); a::parse::<T>(); h::<T>(); s.m::<T>(); }"
    tree = Parser(_get_language(".rs")).parse(source)
    assert not tree.root_node.has_error
    symbols = _extract_symbols_ts(tree, source, ".rs")
    assert symbols[0]["calls"] == ["bar", "parse", "h", "m"]


def test_rust_new_can_be_a_user_defined_function():
    """A path used as a value is not a call, even when passed to a constructor."""
    source = b"fn build() { Widget::new(module::callback); }"
    tree = Parser(_get_language(".rs")).parse(source)
    symbols = _extract_symbols_ts(tree, source, ".rs")
    assert symbols[0]["calls"] == ["new"]
