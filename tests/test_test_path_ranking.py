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
    test_path_weight,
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
    assert not query_mentions_tests("how does authentication work?")
    assert not query_mentions_tests("latest contest results")


def test_weight_only_for_test_paths_on_non_test_queries():
    assert test_path_weight("tests/test_auth.py", "auth flow") < 1.0
    assert test_path_weight("tests/test_auth.py", "auth tests") == 1.0
    assert test_path_weight("src/auth.py", "auth flow") == 1.0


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
