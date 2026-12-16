# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""The repo's persisted ``--no-graph`` choice (COG-31 / #452).

A full index run with ``--no-graph`` (``index-repo`` or ``init``) sets
``indexing.graph_disabled`` in the repo's ``config.json``; a full index without
the flag clears it again. Incremental runs (``--files`` / ``--changed-only``)
and the watcher read it so a repo that deliberately has no graph keeps its AST
index fresh without writing one.
"""
from __future__ import annotations

import json
import os

from core.config.paths import get_cognirepo_dir
from core.config.store_settings import SettingsError, set_value

SECTION = "indexing"
KEY = "graph_disabled"


def graph_disabled(store: str | None = None) -> bool:
    """True when *store* (a ``.cognirepo`` directory; default: this repo's) has
    ``indexing.graph_disabled: true``. An unreadable or missing config means the graph is on."""
    path = os.path.join(store or get_cognirepo_dir(), "config.json")
    try:
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        return False
    indexing = cfg.get(SECTION) if isinstance(cfg, dict) else None
    return isinstance(indexing, dict) and indexing.get(KEY) is True


def set_graph_disabled(disabled: bool, store: str | None = None) -> None:
    """Persist the choice. Best effort: a repo with no config yet has nothing to record it in."""
    try:
        set_value(store or get_cognirepo_dir(), SECTION, KEY, bool(disabled))
    except SettingsError:
        pass
