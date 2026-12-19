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
symbol and file names. A word that is not in that vocabulary, but is close to
exactly one best word in it (edit distance up to 2), gets that word appended.
The original text is kept as is, and a query without typos is returned
unchanged.
"""
from __future__ import annotations

from collections.abc import Iterable

from intelligence.retrieval.abbreviations import ABBREVIATIONS, _words

# Shorter words have too many close neighbours: "get" is one edit from "set",
# "let" and "net". Only words this long are corrected.
MIN_WORD_LEN = 4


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


def typo_corrections(query: str, vocabulary: set[str]) -> list[str]:
    """Vocabulary words for the misspelt words in *query*, in query order, without duplicates.

    A word is left alone when it is in the vocabulary, is shorter than
    ``MIN_WORD_LEN``, is a known abbreviation, or has two or more equally
    close candidates (a guess there would add noise).
    """
    if not vocabulary:
        return []
    words = _words(query)
    present = set(words)
    corrections: list[str] = []
    for word in words:
        if len(word) < MIN_WORD_LEN or word in vocabulary or word in ABBREVIATIONS:
            continue
        limit = _max_distance(word)
        best: list[str] = []
        best_distance = limit + 1
        for candidate in vocabulary:
            distance = edit_distance(word, candidate, limit)
            if distance < best_distance:
                best, best_distance = [candidate], distance
            elif distance == best_distance and distance <= limit:
                best.append(candidate)
        if len(best) == 1 and best[0] not in present:
            present.add(best[0])
            corrections.append(best[0])
    return corrections


def correct_typos(query: str, vocabulary: set[str]) -> str:
    """Return *query* with the corrected spelling of each misspelt word appended.

    ``"reqeust ctx"`` becomes ``"reqeust ctx request"`` when ``request`` is in
    the vocabulary. The original query text always comes first and is never
    altered.
    """
    corrections = typo_corrections(query, vocabulary)
    if not corrections:
        return query
    return f"{query} {' '.join(corrections)}"