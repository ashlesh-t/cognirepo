# SPDX-FileCopyrightText: 2026 Surgoz
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""C++ aliases in the symbol index (#549)."""

import pytest
from tree_sitter import Parser

from intelligence.indexer.ast_indexer import _extract_symbols_ts
from intelligence.indexer.language_registry import _get_language

pytest.importorskip("tree_sitter_cpp")


def _symbols(source, ext=".cpp"):
    tree = Parser(_get_language(ext)).parse(source)
    assert not tree.root_node.has_error
    return _extract_symbols_ts(tree, source, ext)


def test_cpp_type_aliases_and_class():
    """Keep regular classes alongside aliases, with the original declaration lines."""
    symbols = _symbols(b"using AliasT = int;\ntypedef int TypedefT;\nclass Kept {};")
    assert [(s["name"], s["type"], s["start_line"], s["end_line"]) for s in symbols] == [
        ("AliasT", "CLASS", 1, 1),
        ("TypedefT", "CLASS", 2, 2),
        ("Kept", "CLASS", 3, 3),
    ]


def test_cpp_alias_template_and_imports():
    """Importing names or namespaces does not define aliases."""
    symbols = _symbols(b"""
        using namespace std;
        using std::size_t;
        template<typename T> using Ptr = T*;
    """, ".hpp")
    assert [s["name"] for s in symbols] == ["Ptr"]


def test_cpp_typedef_declarators():
    """Follow each declarator down to the alias, ignoring parameters and array sizes."""
    symbols = _symbols(b"""
        typedef unsigned Index, *IndexPtr, Row[width];
        typedef const char *(*Read)(const char *path);
        typedef Index &Ref;
    """, ".cc")
    assert [s["name"] for s in symbols] == ["Index", "IndexPtr", "Row", "Read", "Ref"]


def test_typedef_of_a_named_struct_is_one_symbol():
    """`typedef struct Node {...} Node;` declares one type, not two (#519 + #549)."""
    from tree_sitter import Parser
    from intelligence.indexer.ast_indexer import _extract_symbols_ts
    from intelligence.indexer.language_registry import _get_language

    src = b"typedef struct Node { int x; } Node, *NodePtr;\ntypedef struct Fwd Fwd;\n"
    tree = Parser(_get_language(".cpp")).parse(src)
    names = [s["name"] for s in _extract_symbols_ts(tree, src, ".cpp") if s["type"] == "CLASS"]
    assert sorted(names) == ["Fwd", "Node", "NodePtr"]
