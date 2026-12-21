# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tests/test_indexer_java.py — Java (.java) constructor indexing via tree-sitter-java (#520).

Covers:
  - regular class constructors (`constructor_declaration`) named `Type.constructor`
  - record compact constructors (`compact_constructor_declaration`) named `Type.constructor`
  - enum, nested class, and overloaded constructors
  - constructors not colliding with their enclosing CLASS graph node
  - `who_calls` graph attribution for calls made inside constructors
"""
from __future__ import annotations

import textwrap
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from tree_sitter import Parser

from intelligence.indexer.ast_indexer import _extract_symbols_ts
from intelligence.indexer.language_registry import _get_language

pytest.importorskip("tree_sitter_java")


@pytest.fixture()
def fresh_indexer(isolated_cognirepo):
    import numpy as np

    fake_model = MagicMock()
    fake_model.embed.side_effect = lambda texts: iter([np.zeros(384, dtype="float32") for _ in texts])
    with patch("intelligence.indexer.ast_indexer.get_model", return_value=fake_model):
        from data.graph.knowledge_graph import KnowledgeGraph
        from intelligence.indexer.ast_indexer import ASTIndexer
        from intelligence.indexer.language_registry import clear_cache

        clear_cache()
        kg = KnowledgeGraph()
        return ASTIndexer(graph=kg)


def _write(tmp: Path, name: str, content: str) -> Path:
    p = tmp / name
    p.write_text(textwrap.dedent(content), encoding="utf-8")
    return p


def _callers_of(graph, name: str) -> list[str]:
    """Graph-only who_calls lookup (mirrors tests/test_indexer_csharp.py::_callers_of)."""
    from data.graph.knowledge_graph import EdgeType

    node = f"symbol::{name}"
    if not graph.G.has_node(node):
        candidates = [n for n in graph.G.nodes() if n.endswith(f"::{name}") and not n.startswith("symbol::")]
        if not candidates:
            return []
        node = candidates[0]
    return [s for s in graph.G.successors(node) if graph.G[node][s].get("rel") == EdgeType.CALLS]


class TestJavaConstructorExtraction:
    """Direct tree-sitter extraction for Java constructors (#520)."""

    def test_class_and_record_compact_constructors(self):
        source = b"""\
class Service {
    Service() { init(); }
    void run() { go(); }
}
record Range(int lo) {
    Range { check(lo); }
}
"""
        tree = Parser(_get_language(".java")).parse(source)
        assert not tree.root_node.has_error
        symbols = _extract_symbols_ts(tree, source, ".java")
        assert [(s["name"], s["type"], s["calls"]) for s in symbols] == [
            ("Service", "CLASS", []),
            ("Service.constructor", "FUNCTION", ["init"]),
            ("run", "FUNCTION", ["go"]),
            ("Range", "CLASS", []),
            ("Range.constructor", "FUNCTION", ["check"]),
        ]

    def test_overloaded_nested_and_enum_constructors(self):
        source = b"""\
class Outer {
    Outer() { boot(); }
    Outer(int n) { this(); configure(n); }
    static class Inner {
        Inner() { innerInit(); }
    }
}
record Pair(int a, int b) {
    Pair { validate(a); }
    Pair(int x) { this(x, x); normalize(); }
}
enum Mode {
    FAST(1);
    Mode(int level) { registerLevel(level); }
}
"""
        tree = Parser(_get_language(".java")).parse(source)
        assert not tree.root_node.has_error
        symbols = _extract_symbols_ts(tree, source, ".java")
        ctors = [(s["name"], s["start_line"], s["calls"]) for s in symbols if s["type"] == "FUNCTION"]
        assert ctors == [
            ("Outer.constructor", 2, ["boot"]),
            ("Outer.constructor", 3, ["configure"]),
            ("Inner.constructor", 5, ["innerInit"]),
            ("Pair.constructor", 9, ["validate"]),
            ("Pair.constructor", 10, ["normalize"]),
            ("Mode.constructor", 14, ["registerLevel"]),
        ]


class TestJavaConstructorGraph:
    """End-to-end indexing and who_calls attribution for Java constructors (#520)."""

    def test_who_calls_lists_class_and_record_constructors(self, fresh_indexer, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _write(tmp_path, "App.java", """\
            class Helpers {
                static void init() {}
                static void check(int lo) {}
                static void go() {}
            }
            class Service {
                Service() { Helpers.init(); }
                void run() { Helpers.go(); }
            }
            record Range(int lo) {
                Range { Helpers.check(lo); }
            }
        """)
        fresh_indexer.index_repo(str(tmp_path))
        graph = fresh_indexer.graph
        assert any(c.endswith("::Service.constructor") for c in _callers_of(graph, "init"))
        assert any(c.endswith("::Range.constructor") for c in _callers_of(graph, "check"))
        assert any(c.endswith("::run") for c in _callers_of(graph, "go"))

    def test_constructors_do_not_collide_with_class_nodes(self, fresh_indexer, tmp_path, monkeypatch):
        from data.graph.knowledge_graph import EdgeType

        monkeypatch.chdir(tmp_path)
        _write(tmp_path, "Two.java", """\
            class Order { Order() { wire(); } }
            class Invoice { Invoice() { wire(); } }
            class Di { static void wire() {} }
        """)
        fresh_indexer.index_repo(str(tmp_path))
        g = fresh_indexer.graph.G
        assert g.nodes["Two.java::Order"]["line"] == 1
        assert not [n for n in g.successors("Two.java::Order") if g["Two.java::Order"][n].get("rel") == EdgeType.CALLS]
        callers = set(_callers_of(fresh_indexer.graph, "wire"))
        assert {"Two.java::Order.constructor", "Two.java::Invoice.constructor"} <= callers
