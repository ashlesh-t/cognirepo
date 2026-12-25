# pylint: disable=missing-docstring, import-outside-toplevel
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""The no-match gate also covers doc-only results (#561) and unembedded indexes (COG-140)."""
from unittest.mock import patch

from interface.tools import context_pack as cp


def _doc(text, score=0.35, source="memory"):
    return {"source": source, "text": text, "vector_score": score, "final_score": score}


def _pack(query, candidates, not_embedded=False, include_episodic=False):
    with patch("intelligence.retrieval.hybrid.hybrid_retrieve", return_value=candidates), \
            patch.object(cp, "hybrid_retrieve", return_value=candidates, create=True), \
            patch.object(cp, "_symbols_not_embedded", return_value=not_embedded), \
            patch.object(cp, "_autosave_context"):
        return cp.context_pack(query, include_episodic=include_episodic)


def test_one_stray_word_in_a_doc_is_not_a_match():
    result = _pack("purple elephant tax invoice", [_doc("how to add a tax to your app")])
    assert result["status"] == "no_confident_match"


def test_two_query_words_in_one_doc_are_a_match():
    result = _pack("session cookie signing", [_doc("the session cookie is signed with the secret key")])
    assert result["status"] == "ok"


def test_unembedded_index_says_so_instead_of_returning_docs():
    doc = _doc("the session cookie is signed", 0.6, source="docs/sessions.md")
    result = _pack("session cookie signing", [doc], not_embedded=True)
    assert result["status"] == "no_confident_match"
    assert "--no-embed" in result["suggestion"]


def test_unembedded_index_keeps_stored_memories():
    memory = _doc("Decision: session cookies are signed with the secret key", 0.6, source="debug")
    doc = _doc("the session cookie is signed", 0.6, source="README.md")
    result = _pack("session cookie signing", [memory, doc], not_embedded=True)
    assert result["status"] == "ok"
    assert [s["content"] for s in result["sections"]] == [memory["text"]]
    assert "--no-embed" in result["suggestion"]


def test_unembedded_index_keeps_episodic_hits():
    event = {"event": "fixed session cookie signing", "time": "2026-01-01", "metadata": {}}
    with patch.object(cp, "episodic_bm25_filter", return_value=[event]):
        result = _pack("session cookie signing", [], not_embedded=True, include_episodic=True)
    assert result["status"] == "ok"
    assert result["sections"][0]["type"] == "episodic"
