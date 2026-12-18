# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tests/test_abbreviations.py — abbreviation expansion before retrieval (#504).
"""
from __future__ import annotations

from unittest.mock import patch

import pytest

from intelligence.retrieval.abbreviations import abbreviation_expansions, expand_abbreviations


class TestExpandAbbreviations:
    @pytest.mark.parametrize(
        "query, expected",
        [
            ("tmpl rendering", "tmpl rendering template"),
            ("app ctx push", "app ctx push context"),
            ("load cfg", "load cfg config"),
        ],
    )
    def test_issue_abbreviations_expand(self, query, expected):
        assert expand_abbreviations(query) == expected

    def test_original_token_is_kept(self):
        # A real symbol named ctx must still match, so "ctx" stays in the query.
        expanded = expand_abbreviations("ctx")
        assert expanded.split()[0] == "ctx"
        assert "context" in expanded.split()

    @pytest.mark.parametrize(
        "query",
        ["render template", "how does hybrid retrieval work", "parse_config", "", "contextual"],
    )
    def test_query_without_abbreviations_is_unchanged(self, query):
        assert expand_abbreviations(query) == query

    def test_case_insensitive(self):
        assert expand_abbreviations("Load CFG") == "Load CFG config"

    def test_snake_and_camel_parts(self):
        assert abbreviation_expansions("app_ctx") == ["context"]
        assert abbreviation_expansions("renderTmpl") == ["template"]

    def test_abbreviation_inside_word_is_not_expanded(self):
        # "ctx" only counts as a whole word, not as part of "ctxmgr".
        assert expand_abbreviations("ctxmgr") == "ctxmgr"

    def test_full_word_already_present_is_not_duplicated(self):
        assert expand_abbreviations("cfg config loader") == "cfg config loader"

    def test_each_expansion_added_once(self):
        assert expand_abbreviations("ctx ctx tmpl") == "ctx ctx tmpl context template"


class TestContextPackExpansion:
    pytest.importorskip("tiktoken", reason="tiktoken not installed")

    _RENDER_HIT = "FUNCTION render_template in flask/templating.py:130 — render"

    @staticmethod
    def _hit(text, final_score, vector_score):
        return {"text": text, "final_score": final_score,
                "vector_score": vector_score, "source": "ast"}

    @staticmethod
    def _run(query, hits):
        from interface.tools.context_pack import context_pack
        mod = "interface.tools.context_pack"
        with patch(f"{mod}.enhance_query", side_effect=RuntimeError("no tracker")), \
                patch(f"{mod}.hybrid_retrieve", return_value=hits) as retrieve, \
                patch(f"{mod}.episodic_bm25_filter", return_value=[]):
            return context_pack(query), retrieve

    def test_retrieval_query_includes_expansion(self):
        _, retrieve = self._run("tmpl rendering", [])
        assert retrieve.call_args.args[0] == "tmpl rendering template"

    def test_plain_query_reaches_retrieval_unchanged(self):
        result, retrieve = self._run("render template", [])
        assert retrieve.call_args.args[0] == "render template"
        assert "enhanced_query" not in result

    def test_original_query_reported_and_expansion_exposed(self):
        hits = [self._hit(self._RENDER_HIT, 0.40, 0.42)]
        result, _ = self._run("tmpl rendering", hits)
        assert result["query"] == "tmpl rendering"
        assert result["enhanced_query"] == "tmpl rendering template"
        assert result["enhancement_method"] == "ABBREVIATION"

    def test_expanded_word_passes_overlap_gate(self):
        # Low vector score and no raw-query word in the hit: only the expansion
        # ("template") links the query to render_template.
        hits = [self._hit(self._RENDER_HIT, 0.40, 0.42)]
        result, _ = self._run("tmpl", hits)
        assert result["status"] == "ok"