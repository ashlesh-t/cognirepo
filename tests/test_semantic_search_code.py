# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tests/test_semantic_search_code.py — unit tests for semantic_search_code tool.
"""
from __future__ import annotations

import numpy as np
from unittest.mock import MagicMock, patch


def _make_indexer_with_symbols(symbols: list[dict]):
    """Build a mock ASTIndexer with a FAISS index populated from symbols."""
    import faiss
    from data.graph.knowledge_graph import KnowledgeGraph
    from intelligence.indexer.ast_indexer import ASTIndexer

    ASTIndexer.lookup_symbol.cache_clear()

    kg = MagicMock(spec=KnowledgeGraph)
    kg.G = MagicMock()
    with patch("intelligence.indexer.ast_indexer.get_model", return_value=MagicMock()):
        indexer = ASTIndexer(graph=kg)

    # Build a real FAISS index
    dim = 384
    inner = faiss.IndexFlatL2(dim)
    indexer.faiss_index = faiss.IndexIDMap2(inner)
    indexer.faiss_meta = []

    rng = np.random.default_rng(42)
    for i, sym in enumerate(symbols):
        vec = rng.random(dim).astype("float32")
        indexer.faiss_index.add_with_ids(
            np.array([vec], dtype="float32"),
            np.array([i], dtype=np.int64),
        )
        indexer.faiss_meta.append({
            "name": sym["name"],
            "type": sym.get("type", "FUNCTION"),
            "file": sym["file"],
            "start_line": sym.get("line", 1),
            "docstring": sym.get("docstring", ""),
            "source": "symbol",
        })

    return indexer


class TestSemanticSearchCodeValidation:
    def _run(self, **kwargs):
        from interface.tools.semantic_search_code import semantic_search_code
        indexer = _make_indexer_with_symbols([
            {"name": "py_func", "file": "auth.py"},
            {"name": "ts_func", "file": "auth.ts"},
        ])
        with patch("interface.tools.semantic_search_code.ASTIndexer") as mock_cls:
            with patch("interface.tools.semantic_search_code.KnowledgeGraph"):
                with patch("interface.tools.semantic_search_code.encode_with_timeout",
                           return_value=np.zeros(384, dtype="float32")):
                    mock_cls.return_value = indexer
                    return semantic_search_code("auth", **kwargs)

    def test_top_k_zero_raises(self):
        import pytest
        with pytest.raises(ValueError, match="top_k must be between 1 and"):
            self._run(top_k=0)

    def test_top_k_negative_raises(self):
        import pytest
        with pytest.raises(ValueError, match="top_k must be between 1 and"):
            self._run(top_k=-1)

    def test_unknown_language_lists_indexed_ones(self):
        import pytest
        with pytest.raises(ValueError, match="python, typescript"):
            self._run(language="cobol")

    def test_empty_language_means_no_filter(self):
        result = self._run(language="")
        assert len(result) == 2

    def test_top_k_above_cap_is_clamped(self):
        from interface.tools.semantic_search_code import MAX_TOP_K
        result = self._run(top_k=10000)
        assert len(result) <= MAX_TOP_K
        assert "10000" in result[0]["note"]


class TestSemanticSearchCode:
    def test_returns_list(self):
        from interface.tools.semantic_search_code import semantic_search_code
        with patch("interface.tools.semantic_search_code.ASTIndexer") as mock_cls:
            mock_cls.return_value = MagicMock(
                faiss_index=None, faiss_meta=[]
            )
            mock_cls.return_value.faiss_index = None
            result = semantic_search_code("auth logic")
        assert isinstance(result, list)

    def test_returns_empty_when_no_index(self):
        from interface.tools.semantic_search_code import semantic_search_code
        with patch("interface.tools.semantic_search_code.ASTIndexer") as mock_cls:
            inst = MagicMock()
            inst.faiss_index = None
            mock_cls.return_value = inst
            result = semantic_search_code("anything")
        assert result == []

    def test_result_fields(self):
        from interface.tools.semantic_search_code import semantic_search_code
        symbols = [
            {"name": "verify_token", "type": "FUNCTION", "file": "auth.py", "line": 10},
            {"name": "hash_password", "type": "FUNCTION", "file": "auth.py", "line": 30},
        ]
        indexer = _make_indexer_with_symbols(symbols)

        with patch("interface.tools.semantic_search_code.ASTIndexer") as mock_cls:
            with patch("interface.tools.semantic_search_code.KnowledgeGraph"):
                with patch("interface.tools.semantic_search_code.encode_with_timeout",
                           return_value=np.zeros(384, dtype="float32")):
                    mock_cls.return_value = indexer
                    result = semantic_search_code("token verification", top_k=2)

        assert isinstance(result, list)
        if result:
            for r in result:
                assert "name" in r
                assert "type" in r
                assert "file" in r
                assert "line" in r
                assert "score" in r

    def test_language_filter_python(self):
        from interface.tools.semantic_search_code import semantic_search_code
        symbols = [
            {"name": "py_func", "type": "FUNCTION", "file": "auth.py", "line": 1},
            {"name": "ts_func", "type": "FUNCTION", "file": "auth.ts", "line": 1},
        ]
        indexer = _make_indexer_with_symbols(symbols)

        with patch("interface.tools.semantic_search_code.ASTIndexer") as mock_cls:
            with patch("interface.tools.semantic_search_code.KnowledgeGraph"):
                with patch("interface.tools.semantic_search_code.encode_with_timeout",
                           return_value=np.zeros(384, dtype="float32")):
                    mock_cls.return_value = indexer
                    result = semantic_search_code("func", language="python")

        files = [r["file"] for r in result]
        assert all(f.endswith(".py") for f in files), f"Expected only .py files, got: {files}"

    def test_language_filter_typescript(self):
        from interface.tools.semantic_search_code import semantic_search_code
        symbols = [
            {"name": "pyFunc", "type": "FUNCTION", "file": "main.py", "line": 1},
            {"name": "tsFunc", "type": "FUNCTION", "file": "main.ts", "line": 1},
        ]
        indexer = _make_indexer_with_symbols(symbols)

        with patch("interface.tools.semantic_search_code.ASTIndexer") as mock_cls:
            with patch("interface.tools.semantic_search_code.KnowledgeGraph"):
                with patch("interface.tools.semantic_search_code.encode_with_timeout",
                           return_value=np.zeros(384, dtype="float32")):
                    mock_cls.return_value = indexer
                    result = semantic_search_code("func", language="typescript")

        files = [r["file"] for r in result]
        assert all(f.endswith(".ts") for f in files), f"Expected only .ts files, got: {files}"

    def test_no_episodic_entries_in_results(self):
        """semantic_search_code must never return episodic (non-symbol) entries."""
        from interface.tools.semantic_search_code import semantic_search_code
        import faiss as _faiss
        from data.graph.knowledge_graph import KnowledgeGraph
        from intelligence.indexer.ast_indexer import ASTIndexer

        ASTIndexer.lookup_symbol.cache_clear()
        kg = MagicMock(spec=KnowledgeGraph)
        kg.G = MagicMock()
        with patch("intelligence.indexer.ast_indexer.get_model", return_value=MagicMock()):
            indexer = ASTIndexer(graph=kg)

        dim = 384
        inner = _faiss.IndexFlatL2(dim)
        indexer.faiss_index = _faiss.IndexIDMap2(inner)
        rng = np.random.default_rng(0)
        vec = rng.random(dim).astype("float32")
        indexer.faiss_index.add_with_ids(
            np.array([vec], dtype="float32"), np.array([0], dtype=np.int64)
        )
        # inject an episodic (non-symbol) entry
        indexer.faiss_meta = [{"name": "ep", "source": "memory", "file": "ep.log", "start_line": 0, "type": "EP"}]

        with patch("interface.tools.semantic_search_code.ASTIndexer") as mock_cls:
            with patch("interface.tools.semantic_search_code.KnowledgeGraph"):
                with patch("interface.tools.semantic_search_code.encode_with_timeout", return_value=vec):
                    mock_cls.return_value = indexer
                    result = semantic_search_code("anything")

        # episodic entries must be filtered out
        assert all(r.get("type") != "EP" for r in result)

    def test_deduplicates_identical_file_symbol_line_and_fills_top_k(self):
        """Duplicate (file, symbol, line) entries collapse to one and still fill top_k."""
        from interface.tools.semantic_search_code import semantic_search_code

        # Five duplicates of auth.py:verify_token:10 followed by two distinct symbols
        # (exceeds the initial top_k * 2 = 4 fetch window for top_k=2).
        meta = [
            {"name": "verify_token", "type": "FUNCTION", "file": "auth.py", "start_line": 10, "docstring": "", "source": "symbol"},
            {"name": "verify_token", "type": "FUNCTION", "file": "auth.py", "start_line": 10, "docstring": "", "source": "symbol"},
            {"name": "verify_token", "type": "FUNCTION", "file": "auth.py", "start_line": 10, "docstring": "", "source": "symbol"},
            {"name": "verify_token", "type": "FUNCTION", "file": "auth.py", "start_line": 10, "docstring": "", "source": "symbol"},
            {"name": "verify_token", "type": "FUNCTION", "file": "auth.py", "start_line": 10, "docstring": "", "source": "symbol"},
            {"name": "hash_password", "type": "FUNCTION", "file": "auth.py", "start_line": 30, "docstring": "", "source": "symbol"},
            {"name": "verify_token", "type": "FUNCTION", "file": "auth.py", "start_line": 80, "docstring": "", "source": "symbol"},
        ]

        class _FakeFaissIndex:
            def __init__(self, n: int):
                self.ntotal = n

            def search(self, _query, k: int):
                n = min(k, self.ntotal)
                dists = np.array([[0.1 * (i + 1) for i in range(n)]], dtype="float32")
                ids = np.array([[i for i in range(n)]], dtype="int64")
                return dists, ids

        indexer = MagicMock()
        indexer.faiss_index = _FakeFaissIndex(len(meta))
        indexer.faiss_meta = meta

        with patch("interface.tools.semantic_search_code.ASTIndexer", return_value=indexer):
            with patch("interface.tools.semantic_search_code.KnowledgeGraph"):
                with patch("interface.tools.semantic_search_code.tombstones.hidden", return_value=set()):
                    with patch(
                        "interface.tools.semantic_search_code.encode_with_timeout",
                        return_value=np.zeros(384, dtype="float32"),
                    ):
                        results = semantic_search_code("verify token", top_k=3)

        assert len(results) == 3
        keys = [(r["file"], r["name"], r["line"]) for r in results]
        assert keys == [
            ("auth.py", "verify_token", 10),
            ("auth.py", "hash_password", 30),
            ("auth.py", "verify_token", 80),
        ]
        # Highest score (lowest distance 0.1) is kept for the deduplicated entry
        assert results[0]["score"] == round(1.0 - 0.1 / 2.0, 4)

    def test_retrieve_memory_unaffected(self):
        """retrieve_memory() must still return mixed results (backward compat)."""
        from core.vector_db.local_vector_db import LocalVectorDB
        db = LocalVectorDB()
        # the search() with no source filter returns all entries
        # just verify the method accepts and ignores the source=None param
        if db.index.ntotal > 0:
            vec = np.zeros(384, dtype="float32")
            result = db.search(vec, k=5, source=None)
            assert isinstance(result, list)
