# SPDX-FileCopyrightText: 2026 Abid Hasan
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Test files must not rank above the implementing module (issue #503)."""
from intelligence.retrieval.ranking import (
    downweight_test_score,
    is_test_path,
    query_mentions_tests,
    weight_for_path,
)


def test_is_test_path():
    assert is_test_path("tests/test_auth.py")
    assert is_test_path("pkg/tests/helpers.py")
    assert is_test_path("src/test_auth.py")
    assert is_test_path("pkg/auth_test.go")
    assert is_test_path("web/__tests__/auth.js")
    assert is_test_path("web/auth.test.ts")
    assert is_test_path("conftest.py")
    assert not is_test_path("src/auth.py")
    assert not is_test_path("src/contest.py")
    assert not is_test_path("src/latest.py")
    assert not is_test_path("")


def test_query_mentions_tests():
    assert query_mentions_tests("where are the auth tests?")
    assert query_mentions_tests("pytest fixtures for login")
    # A test looked up by name counts as a test query.
    assert query_mentions_tests("where is test_login_flow defined?")
    assert query_mentions_tests("TestLogin setup")
    assert not query_mentions_tests("how does authentication work?")
    assert not query_mentions_tests("latest contest results")


def test_weight_only_for_test_paths_on_non_test_queries():
    assert weight_for_path("tests/test_auth.py", "auth flow") < 1.0
    assert weight_for_path("tests/test_auth.py", "auth tests") == 1.0
    assert weight_for_path("src/auth.py", "auth flow") == 1.0


def test_implementation_ranks_first_over_its_test():
    # Fixture: an implementation and its test, test raw score higher.
    rows = [
        ("tests/test_auth.py", 0.90),
        ("src/auth.py", 0.80),
    ]
    query = "how does authentication work?"
    ranked = sorted(
        rows,
        key=lambda row: downweight_test_score(row[1], row[0], query),
        reverse=True,
    )
    assert ranked[0][0] == "src/auth.py"

    # A test query keeps the test first.
    ranked = sorted(
        rows,
        key=lambda row: downweight_test_score(row[1], row[0], "auth tests"),
        reverse=True,
    )
    assert ranked[0][0] == "tests/test_auth.py"


def test_semantic_search_widens_past_a_pool_of_only_tests():
    # More than 2 * top_k test symbols sit ahead of the implementation in
    # the index; the search must keep widening until it reads past them.
    from unittest.mock import MagicMock, patch

    import numpy as np

    from interface.tools.semantic_search_code import semantic_search_code

    top_k = 5
    meta = [
        {
            "name": f"test_auth_{i}",
            "type": "FUNCTION",
            "file": "tests/test_auth.py",
            "start_line": i + 1,
            "docstring": "",
            "source": "symbol",
        }
        for i in range(2 * top_k + 1)
    ]
    meta.append({
        "name": "login",
        "type": "FUNCTION",
        "file": "src/auth.py",
        "start_line": 1,
        "docstring": "",
        "source": "symbol",
    })
    distances = [0.02 * i for i in range(len(meta) - 1)] + [0.4]

    def fake_search(_query_batch, fetch_k):
        ids = list(range(min(fetch_k, len(meta))))
        return (
            np.array([[distances[i] for i in ids]], dtype="float32"),
            np.array([ids], dtype="int64"),
        )

    indexer = MagicMock()
    indexer.faiss_index.ntotal = len(meta)
    indexer.faiss_index.search.side_effect = fake_search
    indexer.faiss_meta = meta

    with patch(
        "interface.tools.semantic_search_code.ASTIndexer",
        return_value=indexer,
    ), patch(
        "interface.tools.semantic_search_code.KnowledgeGraph"
    ), patch(
        "interface.tools.semantic_search_code.encode_with_timeout",
        return_value=np.zeros(384, dtype="float32"),
    ), patch(
        "interface.tools.semantic_search_code.tombstones"
    ) as tombstones:
        tombstones.hidden.return_value = set()
        result = semantic_search_code(
            "how does authentication work?", top_k=top_k
        )

    assert result[0]["file"] == "src/auth.py"
