# pylint: disable=missing-docstring, import-outside-toplevel
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""The no-match gate also covers doc-only results (#561) and unembedded indexes (COG-140)."""
from unittest.mock import patch

from interface.tools import context_pack as cp


def _doc(text, score=0.35):
    return {"source": "memory", "text": text, "vector_score": score, "final_score": score}


def _pack(query, candidates, not_embedded=False):
    with patch("intelligence.retrieval.hybrid.hybrid_retrieve", return_value=candidates), \
            patch.object(cp, "hybrid_retrieve", return_value=candidates, create=True), \
            patch.object(cp, "_symbols_not_embedded", return_value=not_embedded), \
            patch.object(cp, "_autosave_context"):
        return cp.context_pack(query, include_episodic=False)


def test_one_stray_word_in_a_doc_is_not_a_match():
    result = _pack("purple elephant tax invoice", [_doc("how to add a tax to your app")])
    assert result["status"] == "no_confident_match"


def test_two_query_words_in_one_doc_are_a_match():
    result = _pack("session cookie signing", [_doc("the session cookie is signed with the secret key")])
    assert result["status"] == "ok"


def test_unembedded_index_says_so_instead_of_returning_docs():
    result = _pack("session cookie signing", [_doc("the session cookie is signed", 0.6)], not_embedded=True)
    assert result["status"] == "no_confident_match"
    assert "--no-embed" in result["suggestion"]
