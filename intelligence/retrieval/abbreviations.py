# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Abbreviation expansion for retrieval queries (#504).

Developers often type the short form of a word ("tmpl rendering", "load cfg")
while the code they want spells it out (``render_template``, ``config``). The
embedding model and BM25 both treat ``tmpl`` and ``template`` as unrelated
tokens, so the expected file can be missed.

``expand_abbreviations`` appends the full word for every known abbreviation in
the query. The original text is kept as is, so a real symbol named ``ctx`` still
matches, and a query without abbreviations is returned unchanged.
"""
from __future__ import annotations

import re

# Short form -> full word(s). Keep this list to abbreviations that are common
# across codebases and unambiguous; a wrong expansion adds noise to every query.
ABBREVIATIONS: dict[str, tuple[str, ...]] = {
    "ctx": ("context",),
    "tmpl": ("template",),
    "tpl": ("template",),
    "cfg": ("config",),
    "conf": ("config",),
    "req": ("request",),
    "resp": ("response",),
    "msg": ("message",),
    "err": ("error",),
    "env": ("environment",),
}

_WORD = re.compile(r"[A-Za-z0-9]+")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def _words(text: str) -> list[str]:
    """Lower-cased words of *text* in order, splitting camelCase, snake_case and punctuation."""
    out: list[str] = []
    for chunk in _WORD.findall(text):
        out.extend(part.lower() for part in _CAMEL_BOUNDARY.sub(" ", chunk).split())
    return out


def abbreviation_expansions(query: str) -> list[str]:
    """Full words for the abbreviations in *query*, in query order, without duplicates.

    A full word already present in the query is not added again.
    """
    words = _words(query)
    present = set(words)
    expansions: list[str] = []
    for word in words:
        for full in ABBREVIATIONS.get(word, ()):
            if full not in present:
                present.add(full)
                expansions.append(full)
    return expansions


def expand_abbreviations(query: str) -> str:
    """Return *query* with the full form of each known abbreviation appended.

    ``"tmpl rendering"`` becomes ``"tmpl rendering template"``. The original
    query text always comes first and is never altered.
    """
    expansions = abbreviation_expansions(query)
    if not expansions:
        return query
    return f"{query} {' '.join(expansions)}"