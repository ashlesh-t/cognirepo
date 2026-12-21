# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tests/test_typo_correction.py — typo correction before retrieval (#505).
"""
from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from intelligence.retrieval import typo_correction
from intelligence.retrieval.typo_correction import (
    build_vocabulary,
    clear_vocabulary_cache,
    correct_typos,
    edit_distance,
    has_typo_candidates,
    index_vocabulary,
    typo_corrections,
)

# Names as they appear in a flask AST index: symbols and file paths.
FLASK_NAMES = [
    "Request", "RequestContext", "request_context", "Blueprint", "register_blueprint",
    "render_template", "AppContext", "app_context", "Flask", "url_for",
    "src/flask/blueprints.py", "src/flask/ctx.py", "src/flask/templating.py",
    "SecureCookieSessionInterface", "docs/patterns/sessions.rst", "docs/index.rst",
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


class TestCorrectlySpelledWords:
    """Review of #541: ordinary English is never "corrected" into an identifier word."""

    @pytest.mark.parametrize(
        "query",
        [
            "how does session handling work",   # "does" is one edit from "docs"
            "where is the request context created",
            "what happens with the secure cookie",
            "explain how blueprints register their routes",
        ],
    )
    def test_natural_language_clean_query_is_unchanged(self, query):
        assert correct_typos(query, VOCAB) == query

    def test_common_words_are_never_candidates(self):
        assert typo_corrections("does with where", VOCAB | {"docs", "width", "there"}) == []

    def test_words_from_docstrings_count_as_spelled_correctly(self):
        # "werkzeug" is only in docstrings (word_reverse_index); "werkzeugs" is a symbol word.
        assert correct_typos("werkzeug", {"werkzeugs"}) == "werkzeug werkzeugs"
        assert correct_typos("werkzeug", {"werkzeugs"}, known_words={"werkzeug"}) == "werkzeug"


class TestMaxEdits:
    def test_two_edit_guess_is_dropped_with_max_edits_1(self):
        # "cooking" is 2 edits from "cookie": fine for retrieval, too loose for the no-match gate.
        assert correct_typos("cooking", VOCAB) == "cooking cookie"
        assert correct_typos("cooking", VOCAB, max_edits=1) == "cooking"

    def test_one_edit_typo_still_corrected_with_max_edits_1(self):
        assert correct_typos("reqeust", VOCAB, max_edits=1) == "reqeust request"


class TestHasTypoCandidates:
    @pytest.mark.parametrize("query", ["how does it work", "ctx cfg", "", "get the app"])
    def test_only_short_common_or_abbreviated_words(self, query):
        assert not has_typo_candidates(query)

    @pytest.mark.parametrize("query", ["reqeust ctx", "blueprnt", "how does session work"])
    def test_query_with_a_possible_typo(self, query):
        assert has_typo_candidates(query)


class TestIndexVocabulary:
    """The vocabulary is read from ast_index.json once and cached until the file changes."""

    @pytest.fixture
    def index_file(self, tmp_path, monkeypatch):
        path = tmp_path / "ast_index.json"
        monkeypatch.setattr(typo_correction, "_index_file", lambda: str(path))
        clear_vocabulary_cache()
        yield path
        clear_vocabulary_cache()

    @staticmethod
    def _write(path, symbols, docstring_words=()):
        path.write_text(json.dumps({
            "files": {"src/flask/ctx.py": {}},
            "reverse_index": {name: [] for name in symbols},
            "word_reverse_index": {word: [] for word in docstring_words},
        }), encoding="utf-8")

    def test_reads_symbol_file_and_docstring_words(self, index_file):
        self._write(index_file, ["RequestContext"], ["werkzeug"])
        vocabulary, known_words = index_vocabulary()
        assert {"request", "context", "flask"} <= vocabulary
        assert "werkzeug" in known_words

    def test_reads_the_file_once_while_it_is_unchanged(self, index_file):
        self._write(index_file, ["RequestContext"])
        with patch.object(typo_correction, "_read_vocabulary",
                          wraps=typo_correction._read_vocabulary) as read:
            first = index_vocabulary()
            second = index_vocabulary()
        assert first == second
        assert read.call_count == 1

    def test_reads_again_after_the_index_changes(self, index_file):
        self._write(index_file, ["RequestContext"])
        assert "blueprint" not in index_vocabulary()[0]
        self._write(index_file, ["RequestContext", "Blueprint"])
        assert "blueprint" in index_vocabulary()[0]

    def test_keeps_only_the_latest_index_generation(self, index_file, tmp_path, monkeypatch):
        """Each re-index writes a new generation file: only the latest one's words stay in memory."""
        generations = [tmp_path / f"ast_index.{n}.json" for n in range(5)]
        for n, path in enumerate(generations):
            self._write(path, ["RequestContext", f"Gen{n}Widget"])
            monkeypatch.setattr(typo_correction, "_index_file", lambda path=path: str(path))
            assert f"gen{n}" in index_vocabulary()[0]
        cached_path, _, _ = typo_correction._cache
        assert cached_path == str(generations[-1])

    def test_reads_an_older_generation_again_after_switching_back(self, index_file, tmp_path, monkeypatch):
        old, new = tmp_path / "ast_index.1.json", tmp_path / "ast_index.2.json"
        self._write(old, ["Blueprint"])
        self._write(new, ["RequestContext"])
        with patch.object(typo_correction, "_read_vocabulary",
                          wraps=typo_correction._read_vocabulary) as read:
            for path in (old, new, old):
                monkeypatch.setattr(typo_correction, "_index_file", lambda path=path: str(path))
                index_vocabulary()
        assert read.call_count == 3
        assert "blueprint" in index_vocabulary()[0]

    def test_missing_or_broken_index_turns_correction_off(self, index_file):
        assert index_vocabulary() == (frozenset(), frozenset())
        index_file.write_text("{not json", encoding="utf-8")
        assert index_vocabulary() == (frozenset(), frozenset())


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
                patch(f"{mod}.index_vocabulary", return_value=(VOCAB, frozenset())) as vocab, \
                patch(f"{mod}.hybrid_retrieve", return_value=hits) as retrieve, \
                patch(f"{mod}.episodic_bm25_filter", return_value=[]):
            return context_pack(query), retrieve, vocab

    def test_retrieval_query_includes_correction(self):
        _, retrieve, _ = self._run("reqeust ctx", [])
        assert retrieve.call_args.args[0] == "reqeust ctx context request"

    def test_clean_query_reaches_retrieval_unchanged(self):
        result, retrieve, _ = self._run("render template", [])
        assert retrieve.call_args.args[0] == "render template"
        assert "enhanced_query" not in result

    def test_method_reports_both_steps(self):
        hits = [self._hit(self._REQUEST_HIT, 0.40, 0.42)]
        result, _, _ = self._run("reqeust ctx", hits)
        assert result["query"] == "reqeust ctx"
        assert result["enhancement_method"] == "ABBREVIATION+TYPO"

    def test_corrected_word_passes_overlap_gate(self):
        # Low vector score and no raw-query word in the hit: only the
        # correction ("request") links the query to the Request class.
        hits = [self._hit(self._REQUEST_HIT, 0.40, 0.42)]
        result, _, _ = self._run("reqeust", hits)
        assert result["status"] == "ok"

    def test_nonsense_query_still_no_confident_match(self):
        hits = [self._hit(self._REQUEST_HIT, 0.40, 0.10)]
        result, _, _ = self._run("xyzzy qwerty", hits)
        assert result["status"] == "no_confident_match"

    def test_off_topic_word_near_a_code_word_still_no_confident_match(self):
        # Review of #541: "cooking" is 2 edits from "cookie". The hit mentions cookies, but
        # only a 1-edit correction may count as overlap, so this stays a no-match.
        text = "CLASS SecureCookieSessionInterface in src/flask/sessions.py:290 — cookie"
        hits = [self._hit(text, 0.40, 0.10)]
        result, retrieve, _ = self._run("cooking recipe", hits)
        assert result["status"] == "no_confident_match"
        assert "cookie" in retrieve.call_args.args[0]  # retrieval may still use the guess

    def test_natural_language_query_reaches_retrieval_unchanged(self):
        result, retrieve, _ = self._run("how does session handling work", [])
        assert retrieve.call_args.args[0] == "how does session handling work"
        assert "enhanced_query" not in result

    def test_vocabulary_not_loaded_without_possible_typos(self):
        _, _, vocab = self._run("how does it work", [])
        vocab.assert_not_called()