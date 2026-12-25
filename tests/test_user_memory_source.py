# pylint: disable=missing-docstring, import-outside-toplevel, protected-access
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""A memory stored with a custom ``source`` is still the user's memory (COG-53)."""
from unittest.mock import MagicMock

import numpy as np
import pytest

from core.vector_db.adapter import is_user_memory
from core.vector_db.local_vector_db import LocalVectorDB
from intelligence.retrieval.hybrid import HybridRetriever


@pytest.mark.parametrize("source", ["memory", "debug", "claude", "my-notes"])
def test_custom_sources_are_user_memories(source):
    assert is_user_memory(source)


@pytest.mark.parametrize("source", [
    "init_doc", "auto_discovery", "interaction_style", "session_seed", "benchmark",
    "file_summary", "symbol", "git:log", "git:release-notes", "README.md", "docs/a.rst",
])
def test_automatic_and_doc_sources_are_not(source):
    assert not is_user_memory(source)


def test_local_search_filters_to_user_memories(tmp_path, monkeypatch):
    monkeypatch.setenv("COGNIREPO_DIR", str(tmp_path / ".cognirepo"))
    db = LocalVectorDB()
    vector = np.zeros(384, dtype="float32")
    db.add(vector, "a doc chunk", 0.6, source="docs/a.md")
    db.add(vector, "Fixed: the cookie bug", 0.8, source="debug")
    found = db.search_with_scores(vector, 5, user_memories=True)
    assert [r["text"] for r in found] == ["Fixed: the cookie bug"]


def test_custom_source_is_searched_and_boosted():
    retriever = HybridRetriever.__new__(HybridRetriever)
    retriever.db = MagicMock()
    retriever.db.count.return_value = 500
    doc = {"text": "a doc chunk", "source": "docs/a.md", "l2_distance": 1.2}
    memory = {"text": "Fixed: cookie bug", "source": "debug", "l2_distance": 1.1}
    retriever.db.search_with_scores.side_effect = \
        lambda vector, k, source=None, user_memories=False: [memory] if user_memories else [doc]
    found = retriever._vector_retrieve(np.zeros(384, dtype="float32"), 30)
    assert [c["text"] for c in found] == ["a doc chunk", "Fixed: cookie bug"]

    retriever.weights = {"vector": 0.5, "graph": 0.3, "behaviour": 0.2}
    retriever.decay_half_life_days = 30.0
    retriever._graph_score = lambda c, entities: 0.0
    scored = {c["text"]: c["final_score"] for c in retriever._score_candidates(found, [], {})}
    assert scored["Fixed: cookie bug"] == pytest.approx(0.45 * 0.7 + 0.9 * 0.3, abs=1e-3)
