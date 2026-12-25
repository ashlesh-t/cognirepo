# SPDX-FileCopyrightText: 2026 Abid Hasan
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Shared ranking adjustments for code retrieval.

Test files often mention the feature under test more densely than the module
that implements it, so raw similarity can fill the top results with tests for
an implementation question. Both ranking paths (hybrid retrieval and
semantic_search_code) down-weight test paths through this helper, unless the
query itself is about tests.
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath

# Multiplier applied to a test file's score for a non-test query. 0.5 is
# enough for an implementation with a comparable raw score to rank first,
# while a test that is overwhelmingly more relevant can still surface.
TEST_PATH_WEIGHT = 0.5

_TEST_DIRS = {"tests", "test", "__tests__"}
_TEST_QUERY_RE = re.compile(
    r"\b(test|tests|testing|unittest|pytest|fixture|fixtures|spec|specs)\b",
    re.IGNORECASE,
)
# A test looked up by name: test_login_flow / TestLogin. \btest\b does not
# match inside those identifiers, so they need their own pattern.
_TEST_IDENTIFIER_RE = re.compile(r"\btest_\w+|\bTest[A-Z]\w*")


def is_test_path(path: str) -> bool:
    """True for paths under tests/, test_* modules, and *_test.* files."""
    if not path:
        return False
    pure = PurePosixPath(str(path).replace("\\", "/"))
    if any(part.lower() in _TEST_DIRS for part in pure.parts[:-1]):
        return True
    name = pure.name.lower()
    stem = pure.stem.lower()
    return (
        name == "conftest.py"
        or stem.startswith("test_")
        or stem.endswith("_test")
        or stem.endswith(".test")
        or stem.endswith(".spec")
    )


def query_mentions_tests(query: str) -> bool:
    """True when the query is asking about tests, so no down-weighting."""
    return bool(
        query
        and (_TEST_QUERY_RE.search(query) or _TEST_IDENTIFIER_RE.search(query))
    )


def weight_for_path(path: str, query: str = "") -> float:
    """Score multiplier for `path` under `query` (1.0 = unchanged)."""
    if is_test_path(path) and not query_mentions_tests(query):
        return TEST_PATH_WEIGHT
    return 1.0


def downweight_test_score(score: float, path: str, query: str = "") -> float:
    """Apply the test-path weight to a relevance score."""
    return score * weight_for_path(path, query)
