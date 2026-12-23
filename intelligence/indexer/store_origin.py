# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
"""
indexer/store_origin.py
Detect a `.cognirepo/` store that was copied from another repository (COG-109).

The AST index records the directory it indexed (`repo_root`), but a moved repo
must keep working, so a different path alone is not enough: the store only
counts as foreign when most of the files it indexed are also missing here.
"""
from __future__ import annotations

import os

# Enough files to tell a moved repo from a copied store without walking a big index.
_SAMPLE = 50


def foreign_store_warning(index_data: dict, cognirepo_dir: str) -> str | None:
    """Return a warning if the AST index in *cognirepo_dir* belongs to another repo.

    *index_data* is the loaded `ast_index.json`. Returns None when the store
    matches this repository, when it cannot tell (no recorded root, no files,
    a global store with no project directory, or a store chosen with
    ``COGNIREPO_DIR``, which may live outside the repo),
    or when the repo was moved and its indexed files are still here.
    """
    recorded = index_data.get("repo_root") or ""
    files = index_data.get("files") or {}
    if not recorded or not files:
        return None
    if os.path.basename(os.path.normpath(cognirepo_dir)) != ".cognirepo":
        return None  # global store: there is no project directory to compare with
    from core.config.paths import store_from_env  # pylint: disable=import-outside-toplevel
    if store_from_env(cognirepo_dir):
        return None  # chosen with COGNIREPO_DIR: the store's parent need not be the repo
    here = os.path.realpath(os.path.dirname(os.path.normpath(cognirepo_dir)))
    indexed = os.path.realpath(recorded)
    if indexed == here or indexed.startswith(here + os.sep):
        return None  # this repo, or a subdirectory of it indexed with `index-repo <dir>`

    sample = sorted(files)[:_SAMPLE]
    present = max(
        sum(1 for rel in sample if os.path.exists(os.path.join(base, rel)))
        for base in _moved_roots(here, indexed)
    )
    if present * 2 >= len(sample):
        return None  # the repo was moved: its files are still here
    return (
        f"This .cognirepo/ was indexed in {recorded}, and {len(sample) - present} of "
        f"{len(sample)} indexed files checked are not in {here}. It looks copied from "
        "another repository, so results may name files that do not exist here. "
        "Run: cognirepo index-repo . to rebuild the index and code graph for this "
        "repository (memories and learnings copied with the store are kept)."
    )


def _moved_roots(here: str, indexed: str) -> list[str]:
    """Where the indexed directory would be now if the repo was moved to *here*.

    `index-repo <subdir>` records the subdirectory and stores paths relative to it, so
    after a move the files sit under a trailing part of the recorded path: an index of
    `/old/repo/src` moved to `/new/repo` is looked up in `/new/repo` and `/new/repo/src`
    (and deeper tails, while those directories exist).
    """
    roots = [here]
    parts = [p for p in indexed.split(os.sep) if p]
    for depth in range(1, len(parts)):
        candidate = os.path.join(here, *parts[-depth:])
        if os.path.isdir(candidate):
            roots.append(candidate)
    return roots
