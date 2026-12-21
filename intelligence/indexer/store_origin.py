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
    or a global store with no project directory), or when the repo was moved
    and its indexed files are still here.
    """
    recorded = index_data.get("repo_root") or ""
    files = index_data.get("files") or {}
    if not recorded or not files:
        return None
    if os.path.basename(os.path.normpath(cognirepo_dir)) != ".cognirepo":
        return None  # global store: there is no project directory to compare with
    here = os.path.realpath(os.path.dirname(os.path.normpath(cognirepo_dir)))
    indexed = os.path.realpath(recorded)
    if indexed == here or indexed.startswith(here + os.sep):
        return None  # this repo, or a subdirectory of it indexed with `index-repo <dir>`

    sample = sorted(files)[:_SAMPLE]
    present = sum(1 for rel in sample if os.path.exists(os.path.join(here, rel)))
    if present * 2 >= len(sample):
        return None  # the repo was moved: its files are still here
    return (
        f"This .cognirepo/ was indexed in {recorded}, and {len(sample) - present} of "
        f"{len(sample)} indexed files checked are not in {here}. It looks copied from "
        "another repository, so results may name files that do not exist here. "
        "Run: cognirepo index-repo . to rebuild it for this repository."
    )
