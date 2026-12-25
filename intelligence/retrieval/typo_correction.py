# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Typo correction for retrieval queries (#505).

A query such as ``reqeust ctx`` or ``blueprnt registration`` has words that
appear nowhere in the code, so BM25 and the AST lookups find nothing for them.

``correct_typos`` compares each query word with the words of the indexed
symbol and file names (the *vocabulary*). A word that is close to exactly one
best vocabulary word (edit distance up to 2) gets that word appended. The
original text is kept as is, and a query without typos is returned unchanged.

A word is never corrected when it is spelled correctly: when it is in the
vocabulary, is a common English word (``does``, ``where``), is a known
abbreviation, or appears in the index's docstrings and comments
(``word_reverse_index``). Only names are candidates, so ordinary English is
left alone (review of #541).

``index_vocabulary`` reads both word sets from the AST index file and caches
them, keyed on the file's path and stamp, so the index is read again only
after it changes.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Iterable

from intelligence.retrieval.abbreviations import ABBREVIATIONS, _words

log = logging.getLogger(__name__)

# Shorter words have too many close neighbours: "get" is one edit from "set",
# "let" and "net". Only words this long are corrected.
MIN_WORD_LEN = 4

# Common English words that are spelled correctly but are rarely identifiers.
# "does" is one edit from "docs", "with" from "width": never correct these.
COMMON_WORDS = frozenset({
    "about", "above", "across", "after", "again", "against", "also", "always", "another",
    "anything", "around", "because", "been", "before", "being", "below", "best", "better",
    "between", "both", "call", "called", "calls", "come", "could", "does", "doing", "done",
    "down", "during", "each", "else", "even", "every", "everything", "explain", "find",
    "first", "from", "give", "goes", "going", "good", "happen", "happens", "have", "having",
    "help", "here", "into", "just", "know", "last", "like", "look", "made", "make", "makes",
    "many", "more", "most", "much", "must", "need", "needs", "never", "next", "only", "other",
    "over", "part", "same", "says", "should", "show", "shows", "some", "something", "such",
    "take", "tell", "than", "that", "their", "them", "then", "there", "these", "they", "thing",
    "things", "this", "those", "through", "under", "until", "used", "uses", "using", "very",
    "want", "wants", "were", "what", "when", "where", "which", "while", "will", "with",
    "within", "without", "work", "works", "working", "would", "your",
})


def _max_distance(word: str) -> int:
    """Edits allowed for *word*: 1 for short words, 2 from 7 letters up."""
    return 1 if len(word) < 7 else 2


def edit_distance(a: str, b: str, limit: int = 2) -> int:
    """Damerau-Levenshtein distance between *a* and *b* (a swap of two letters counts as 1).

    Stops early and returns ``limit + 1`` once the distance is known to be
    larger than *limit*.
    """
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev_prev: list[int] = []
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev_prev[j - 2] + 1)
        if min(cur) > limit:
            return limit + 1
        prev_prev, prev = prev, cur
    return prev[len(b)]


def build_vocabulary(names: Iterable[str]) -> set[str]:
    """Lower-cased words of symbol and file names, split like the query is."""
    vocab: set[str] = set()
    for name in names:
        vocab.update(w for w in _words(name) if len(w) >= MIN_WORD_LEN)
    return vocab


def _may_be_typo(
    word: str, vocabulary: Iterable[str] = (), known_words: Iterable[str] = (),
) -> bool:
    """True when *word* is long enough and not a word we know is spelled correctly."""
    return (
        len(word) >= MIN_WORD_LEN
        and word not in COMMON_WORDS
        and word not in ABBREVIATIONS
        and word not in vocabulary
        and word not in known_words
    )


def has_typo_candidates(query: str) -> bool:
    """True when *query* has a word that could be a typo. Needs no index.

    Lets callers skip loading the vocabulary for queries such as
    ``how does it work`` that only contain short or common words.
    """
    return any(_may_be_typo(word) for word in _words(query))


def typo_corrections(
    query: str,
    vocabulary: set[str] | frozenset[str],
    known_words: set[str] | frozenset[str] = frozenset(),
    max_edits: int = 2,
) -> list[str]:
    """Vocabulary words for the misspelt words in *query*, in query order, without duplicates.

    A word is left alone when it is shorter than ``MIN_WORD_LEN``, in the
    vocabulary or *known_words*, a common English word, a known abbreviation,
    or has two or more equally close candidates (a guess there would add
    noise). *max_edits* lowers the allowed distance, for example to 1 where a
    wrong guess costs more (the no-match gate in ``context_pack``).
    """
    if not vocabulary:
        return []
    words = _words(query)
    present = set(words)
    corrections: list[str] = []
    for word in words:
        if not _may_be_typo(word, vocabulary, known_words):
            continue
        limit = min(_max_distance(word), max_edits)
        best: list[str] = []
        best_distance = limit + 1
        for candidate in vocabulary:
            distance = edit_distance(word, candidate, limit)
            if distance < best_distance:
                best, best_distance = [candidate], distance
            elif distance == best_distance <= limit:
                best.append(candidate)
        if len(best) == 1 and best[0] not in present:
            present.add(best[0])
            corrections.append(best[0])
    return corrections


def correct_typos(
    query: str,
    vocabulary: set[str] | frozenset[str],
    known_words: set[str] | frozenset[str] = frozenset(),
    max_edits: int = 2,
) -> str:
    """Return *query* with the corrected spelling of each misspelt word appended.

    ``"reqeust ctx"`` becomes ``"reqeust ctx request"`` when ``request`` is in
    the vocabulary. The original query text always comes first and is never
    altered.
    """
    corrections = typo_corrections(query, vocabulary, known_words, max_edits)
    if not corrections:
        return query
    return f"{query} {' '.join(corrections)}"


# ── vocabulary from the AST index, cached ─────────────────────────────────────

_EMPTY: tuple[frozenset[str], frozenset[str]] = (frozenset(), frozenset())
# One entry only: the latest index file read, as (path, (mtime_ns, size), words). Each re-index
# writes a new generation file, so keying by path would keep every old generation in memory.
_cache: tuple[str, tuple[int, int], tuple[frozenset[str], frozenset[str]]] | None = None
_cache_lock = threading.Lock()


def _index_file() -> str:
    """Path of the current ``ast_index.json`` (the one ``ASTIndexer.load`` reads)."""
    from intelligence.indexer.ast_indexer import _group_paths  # pylint: disable=import-outside-toplevel
    return _group_paths()[0]


def _read_vocabulary(path: str) -> tuple[frozenset[str], frozenset[str]]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    names = [*data.get("reverse_index", {}), *data.get("files", {})]
    vocabulary = frozenset(build_vocabulary(names))
    known_words = frozenset(w.lower() for w in data.get("word_reverse_index", {}))
    return vocabulary, known_words


def index_vocabulary() -> tuple[frozenset[str], frozenset[str]]:
    """``(vocabulary, known_words)`` of the current repo's AST index.

    *vocabulary* holds the words of symbol and file names, the only words a
    typo is corrected to. *known_words* holds the words of docstrings and
    comments, which count as correctly spelled. The file is read once and
    kept until its path, modification time or size changes; only the latest
    file's words are kept, so memory stays flat however often the repo is
    re-indexed. Returns two
    empty sets when there is no index or it cannot be read, which turns typo
    correction off instead of failing the query.
    """
    global _cache  # pylint: disable=global-statement
    try:
        path = _index_file()
        st = os.stat(path)
    except (OSError, ImportError):
        return _EMPTY
    stamp = (st.st_mtime_ns, st.st_size)
    with _cache_lock:
        hit = _cache
        if hit is not None and hit[0] == path and hit[1] == stamp:
            return hit[2]
    try:
        words = _read_vocabulary(path)
    except (OSError, ValueError, AttributeError) as exc:
        log.debug("typo correction off: %s could not be read (%s)", path, exc)
        return _EMPTY
    with _cache_lock:
        _cache = (path, stamp, words)   # replaces the previous generation's entry
    return words


def clear_vocabulary_cache() -> None:
    """Forget the cached vocabulary (for tests)."""
    global _cache  # pylint: disable=global-statement
    with _cache_lock:
        _cache = None