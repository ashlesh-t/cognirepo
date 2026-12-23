# SPDX-FileCopyrightText: 2026 Ashlesh T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
data/memory/memory_archive.py — read back memories that `prune --archive` moved out (#557).

`cognirepo prune --archive` writes the pruned semantic memories to
``archive/pruned_<ts>.json`` (encrypted when ``storage.encrypt`` is on). Their
vectors are gone, so archived entries are matched by keyword overlap with the
query, not by similarity. Every hit is tagged ``"archived": True``.
"""
from __future__ import annotations

import glob
import json
import logging
import os
import re

log = logging.getLogger(__name__)

_WORD = re.compile(r"\w+")


def _tokens(text: str) -> set[str]:
    return {t for t in _WORD.findall(text.lower()) if len(t) > 1}


def _archive_files() -> list[str]:
    from core.config.paths import get_path  # pylint: disable=import-outside-toplevel
    # Newest first: the timestamp in the name sorts the same way as the time it was written.
    return sorted(glob.glob(os.path.join(get_path("archive"), "pruned_*.json")), reverse=True)


def load_archived_memories() -> list[dict]:
    """Every archived memory entry, newest archive first. Unreadable files are skipped with a log line."""
    from core.security.store_crypto import decode_store  # pylint: disable=import-outside-toplevel
    entries: list[dict] = []
    for path in _archive_files():
        try:
            with open(path, "rb") as fh:
                data = json.loads(decode_store(fh.read(), path))
        except Exception as exc:  # pylint: disable=broad-except
            log.warning("memory archive %s could not be read: %s", os.path.basename(path), exc)
            continue
        if isinstance(data, list):
            entries.extend(e for e in data if isinstance(e, dict) and e.get("text"))
    return entries


def search_archived_memories(query: str, limit: int = 5) -> list[dict]:
    """Archived memories that share words with *query*, best match first.

    ``score`` is the share of the query's words found in the memory (0 to 1).
    Entries with no word in common are left out.
    """
    wanted = _tokens(query)
    if not wanted or limit <= 0:
        return []
    scored = []
    for order, entry in enumerate(load_archived_memories()):
        overlap = len(wanted & _tokens(str(entry["text"])))
        if overlap:
            scored.append((overlap / len(wanted), order, entry))
    scored.sort(key=lambda item: (-item[0], item[1]))
    results = []
    for score, _order, entry in scored[:limit]:
        hit = {k: v for k, v in entry.items() if k != "faiss_row"}
        hit.update(archived=True, score=round(score, 4))
        hit.setdefault("source", "memory")
        results.append(hit)
    return results
