# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tests/test_typo_correction.py — typo correction before retrieval (#505).
"""
from __future__ import annotations

from unittest.mock import patch

import pytest

from intelligence.retrieval.typo_correction import (
    build_vocabulary,
    correct_typos,
    edit_distance,
    typo_corrections,
)

# Names as they appear in a flask AST index: symbols and file paths.
FLASK_NAMES = [
    "Request", "RequestContext", "request_context", "Blueprint", "register_blueprint",
    "render_template", "AppContext", "app_context", "Flask", "url_for",
    "src/flask/blueprints.py", "src/flask/ctx.py", "src/flask/templating.py",
]
VOCAB = build_vocabulary(FLASK_NAMES)


class TestEditDistance:
    @pytest.mark.parametrize(
        "a, b, expected",
        [
            ("request", "request", 0),
            ("reqeust", "request", 1),   # two letters swapped
            ("blueprnt", "blueprint", 1),  # one letter missing
            ("templte", "template", 1),
            ("tempalte", "template", 1),
            ("rendr", "render", 1),
        ],
    )
    def test_distance(self, a, b, expected):
        assert edit_distance(a, b) == expected

    def test_stops_above_limit(self):
        assert edit_distance("flask", "configuration", limit=2) == 3


class TestBuildVocabulary:
    def test_splits_snake_camel_and_paths(self):
        assert {"request", "context", "blueprint", "blueprints", "templating"} <= VOCAB

    def test_short_words_are_left_out(self):
        assert "app" not in VOCAB and "ctx" not in VOCAB


class TestCorrectTypos:
    @pytest.mark.parametrize(
        "query, expected",
        [
            ("reqeust ctx", "reqeust ctx request"),
            ("blueprnt registration", "blueprnt registration blueprint"),
            ("rendr tempalte", "rendr tempalte render template"),
        ],
    )
    def test_issue_typos_are_corrected(self, query, expected):
        assert correct_typos(query, VOCAB) == expected

    @pytest.mark.parametrize(
        "query",
        ["render template", "request context", "register blueprint", "url_for", ""],
    )
    def test_clean_query_is_unchanged(self, query):
        assert correct_typos(query, VOCAB) == query

    @pytest.mark.parametrize("query", ["xyzzy qwerty", "banana smoothie recipe"])
    def test_nonsense_query_gets_no_correction(self, query):
        assert correct_typos(query, VOCAB) == query

    def test_short_words_are_not_corrected(self):
        # "rq" is too short: many real words are one or two edits away from it.
        assert typo_corrections("rq", VOCAB) == []

    def test_abbreviations_are_left_to_the_abbreviation_list(self):
        assert typo_corrections("tmpl conf", VOCAB) == []

    def test_tie_between_candidates_is_not_guessed(self):
        assert typo_corrections("cast", {"cash", "case"}) == []

    def test_empty_vocabulary_turns_it_off(self):
        assert correct_typos("reqeust", set()) == "reqeust"

    def test_correction_added_once(self):
        assert correct_typos("reqeust reqeust", VOCAB) == "reqeust reqeust request"

    def test_correct_word_already_in_query_is_not_duplicated(self):
        assert correct_typos("reqeust request", VOCAB) == "reqeust request"


class TestContextPackTypoCorrection:
    pytest.importorskip("tiktoken", reason="tiktoken not installed")

    _REQUEST_HIT = "CLASS Request in src/flask/wrappers.py:18 — The request object"

    @staticmethod
    def _hit(text, final_score, vector_score):
        return {"text": text, "final_score": final_score,
                "vector_score": vector_score, "source": "ast"}

    @staticmethod
    def _run(query, hits):
        from interface.tools.context_pack import context_pack
        mod = "interface.tools.context_pack"
        with patch(f"{mod}.enhance_query", side_effect=RuntimeError("no tracker")), \
                patch(f"{mod}._index_vocabulary", return_value=VOCAB), \
                patch(f"{mod}.hybrid_retrieve", return_value=hits) as retrieve, \
                patch(f"{mod}.episodic_bm25_filter", return_value=[]):
            return context_pack(query), retrieve

    def test_retrieval_query_includes_correction(self):
        _, retrieve = self._run("reqeust ctx", [])
        assert retrieve.call_args.args[0] == "reqeust ctx context request"

    def test_clean_query_reaches_retrieval_unchanged(self):
        result, retrieve = self._run("render template", [])
        assert retrieve.call_args.args[0] == "render template"
        assert "enhanced_query" not in result

    def test_method_reports_both_steps(self):
        hits = [self._hit(self._REQUEST_HIT, 0.40, 0.42)]
        result, _ = self._run("reqeust ctx", hits)
        assert result["query"] == "reqeust ctx"
        assert result["enhancement_method"] == "ABBREVIATION+TYPO"

    def test_corrected_word_passes_overlap_gate(self):
        # Low vector score and no raw-query word in the hit: only the
        # correction ("request") links the query to the Request class.
        hits = [self._hit(self._REQUEST_HIT, 0.40, 0.42)]
        result, _ = self._run("reqeust", hits)
        assert result["status"] == "ok"

    def test_nonsense_query_still_no_confident_match(self):
        hits = [self._hit(self._REQUEST_HIT, 0.40, 0.10)]
        result, _ = self._run("xyzzy qwerty", hits)
        assert result["status"] == "no_confident_match"