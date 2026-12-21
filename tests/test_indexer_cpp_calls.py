# SPDX-FileCopyrightText: 2026 loaff123
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Qualified and templated C++ calls in the symbol index (#518)."""

import pytest
from tree_sitter import Parser

from intelligence.indexer.ast_indexer import _extract_symbols_ts
from intelligence.indexer.language_registry import _get_language

pytest.importorskip("tree_sitter_cpp")


@pytest.mark.parametrize(("body", "expected"), [
    ("N::g(); Foo::bar(); tmpl<int>(); o->h(); o.m();", ["g", "bar", "tmpl", "h", "m"]),
    ("a::b::c<int>(); ns::Box<int>::build<T>();", ["c", "build"]),
    ("obj.read<T>(); ptr->write<int>();", ["read", "write"]),
    ("ns::wrap<int>(ns::callback);", ["wrap"]),
    ("static_cast<int>(g());", ["g"]),
    ("dynamic_cast<T*>(p); reinterpret_cast<int*>(p); const_cast<T*>(p);", []),
])
def test_cpp_call_names(body, expected):
    """Only the callee contributes a name, not its qualifiers or a callback argument."""
    source = f"void f() {{ {body} }}".encode()
    tree = Parser(_get_language(".cpp")).parse(source)
    assert not tree.root_node.has_error
    symbols = _extract_symbols_ts(tree, source, ".cpp")
    caller = next(s for s in symbols if s["name"] == "f")
    assert caller["calls"] == expected


@pytest.mark.parametrize("wrapped", [False, True])
def test_cpp_loop_condition_preserves_later_functions(wrapped):
    """A declaration in a for condition must not swallow the next definition (#550)."""
    source = b"""namespace outer {
ABSL_NAMESPACE_BEGIN
namespace inner {
const char* First(const char* p) {
  for (; const char* dp = strchr(k, *p); ++p) {}
  return p;
}
bool Second() { return true; }
}
ABSL_NAMESPACE_END
}
"""
    if not wrapped:
        source = source.replace(b"ABSL_NAMESPACE_BEGIN", b"").replace(b"ABSL_NAMESPACE_END", b"")
    tree = Parser(_get_language(".cpp")).parse(source)
    symbols = _extract_symbols_ts(tree, source, ".cpp")
    assert [(s["name"], s["start_line"]) for s in symbols] == [("First", 4), ("Second", 8)]
    assert symbols[0]["calls"] == ["strchr"]
