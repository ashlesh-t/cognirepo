# pylint: disable=missing-docstring, import-outside-toplevel, protected-access
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""A stored memory is found even when the approximate search misses it (COG-53)."""
from unittest.mock import MagicMock

import numpy as np

from intelligence.retrieval.hybrid import HybridRetriever


def test_memories_are_searched_on_their_own_too():
    retriever = HybridRetriever.__new__(HybridRetriever)
    retriever.db = MagicMock()
    retriever.db.count.return_value = 500
    doc = {"text": "a doc chunk", "source": "docs/a.md", "l2_distance": 1.2}
    memory = {"text": "Decision: use blueprints", "source": "memory", "l2_distance": 1.1}
    retriever.db.search_with_scores.side_effect = \
        lambda vector, k, source=None, user_memories=False: [memory] if user_memories else [doc]
    found = retriever._vector_retrieve(np.zeros(384, dtype="float32"), 30)
    assert [c["text"] for c in found] == ["a doc chunk", "Decision: use blueprints"]
