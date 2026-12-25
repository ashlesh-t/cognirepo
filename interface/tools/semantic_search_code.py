# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tools/semantic_search_code.py — semantic vector search over code symbols only.

Unlike retrieve_memory() which mixes episodic memories and code symbols,
this tool searches only the AST FAISS index (source="symbol") so results
are always code symbols, never episodic chat log entries.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from data.memory.embeddings import encode_with_timeout
from intelligence.indexer.ast_indexer import ASTIndexer
from intelligence.indexer import tombstones
from data.graph.knowledge_graph import KnowledgeGraph
from intelligence.retrieval.ranking import (
    downweight_test_score,
    is_test_path,
    query_mentions_tests,
)

# language label → file extensions mapping (for the optional language filter)
_LANG_EXTENSIONS: dict[str, set[str]] = {
    "python":     {".py"},
    "javascript": {".js", ".jsx", ".mjs"},
    "typescript": {".ts", ".tsx"},
    "swift":      {".swift"},
    "kotlin":     {".kt", ".kts"},
    "go":         {".go"},
    "rust":       {".rs"},
    "ruby":       {".rb"},
    "java":       {".java"},
    "csharp":     {".cs"},
    "cpp":        {".cpp", ".cc", ".cxx", ".h", ".hpp"},
    "c":          {".c", ".h"},
    "php":        {".php"},
}

MAX_TOP_K = 50

logger = logging.getLogger(__name__)


def _indexed_languages(faiss_meta: list[dict]) -> list[str]:
    """Return the sorted language labels that have at least one indexed file."""
    indexed_extensions = {
        Path(entry.get("file", "")).suffix.lower() for entry in faiss_meta
    }
    return sorted(
        label for label, extensions in _LANG_EXTENSIONS.items()
        if extensions & indexed_extensions
    )


def _lang_extensions(language: str | None) -> set[str] | None:
    """Return the set of file extensions for the given language name, or None."""
    if language is None:
        return None
    return _LANG_EXTENSIONS.get(language.lower())


def semantic_search_code(
    query: str,
    top_k: int = 5,
    language: str | None = None,
) -> list[dict]:
    """
    Semantic vector search over indexed code symbols only.

    Parameters
    ----------
    query    : Natural-language description of what to find
    top_k    : Maximum number of results to return
    language : Optional language filter — "python", "typescript", "go", etc.

    Returns
    -------
    List of dicts: [{name, type, file, line, score, language, docstring}]

    Raises
    ------
    ValueError if top_k is below 1 or language is not one of the indexed languages.
    top_k above MAX_TOP_K is clamped to MAX_TOP_K (and a warning is logged).
    """
    if top_k < 1:
        raise ValueError(f"top_k must be between 1 and {MAX_TOP_K}, got {top_k}.")
    clamped_from = None
    if top_k > MAX_TOP_K:
        clamped_from = top_k
        logger.warning("top_k=%d is above the cap, clamping to %d", top_k, MAX_TOP_K)
        top_k = MAX_TOP_K

    if not query or not query.strip():
        raise ValueError("Query must not be empty.")

    import numpy as np  # pylint: disable=import-outside-toplevel

    graph = KnowledgeGraph()
    indexer = ASTIndexer(graph=graph)
    indexer.load()

    if indexer.faiss_index is None or indexer.faiss_index.ntotal == 0:
        return []

    if language:
        indexed_languages = _indexed_languages(indexer.faiss_meta)
        if language.lower() not in indexed_languages:
            raise ValueError(
                f"language {language!r} is not indexed. "
                f"Indexed languages: {', '.join(indexed_languages) or 'none'}."
            )

    query_vec = encode_with_timeout(query).astype("float32")
    query_batch = np.array([query_vec], dtype="float32")

    ext_filter = _lang_extensions(language)
    gone = tombstones.hidden()
    ntotal = indexer.faiss_index.ntotal

    # Over-fetch to allow for language filtering, tombstones, and duplicates;
    # widen fetch_k if duplicates/filters prevent reaching top_k distinct hits.
    fetch_k = min(top_k * 5 if language else top_k * 2, ntotal)
    results: list[dict] = []

    while True:
        distances, ids = indexer.faiss_index.search(query_batch, fetch_k)
        results = []
        seen: set[tuple[str, str, int]] = set()

        for dist, fid in zip(distances[0], ids[0]):
            if fid < 0 or fid >= len(indexer.faiss_meta):
                continue
            meta = indexer.faiss_meta[fid]

            # all entries in the AST FAISS are symbols — but check tag for safety
            if meta.get("source", "symbol") != "symbol":
                continue

            file_path = meta.get("file", "")
            if file_path in gone:
                continue            # deleted, not yet purged (COGNIREPO-169)
            if ext_filter is not None:
                ext = Path(file_path).suffix.lower()
                if ext not in ext_filter:
                    continue

            sym_name = meta.get("name", "")
            sym_line = meta.get("start_line", -1)
            dedup_key = (file_path, sym_name, sym_line)
            if dedup_key in seen:
                continue
            seen.add(dedup_key)

            # Down-weight test files for implementation questions so the
            # implementing module ranks first (issue #503).
            score = downweight_test_score(
                max(0.0, 1.0 - float(dist) / 2.0), file_path, query
            )
            file_lang = meta.get("language") or Path(file_path).suffix.lstrip(".")

            results.append({
                "name": sym_name,
                "type": meta.get("type", ""),
                "file": file_path,
                "line": sym_line,
                "score": round(score, 4),
                "language": file_lang,
                "docstring": meta.get("docstring", ""),
            })

            # No early break at top_k: scores are re-weighted above, so the
            # final order is decided by the sort below over the whole
            # over-fetched pool, not by raw FAISS order.

        if fetch_k >= ntotal:
            break
        if query_mentions_tests(query):
            enough = len(results) >= top_k
        else:
            # Counting test files here would stop widening while the pool
            # is still all tests, so the implementing module further down
            # the index is never read (issue #503).
            enough = (
                sum(1 for r in results if not is_test_path(r["file"]))
                >= top_k
            )
        if enough:
            break
        fetch_k = min(fetch_k * 2, ntotal)

    # sort by score descending (already approximately sorted by FAISS, but re-sort after filter)
    results.sort(key=lambda r: r["score"], reverse=True)
    results = results[:top_k]
    if clamped_from is not None and results:
        results[0]["note"] = f"top_k={clamped_from} is above the cap; only the best {MAX_TOP_K} are returned."
    return results


if __name__ == "__main__":
    import json
    import sys

    q = " ".join(sys.argv[1:]) or "authentication logic"
    lang = os.environ.get("LANG_FILTER")
    print(json.dumps(semantic_search_code(q, language=lang), indent=2))
