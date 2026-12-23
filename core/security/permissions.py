# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Which of the user's private state paths other users on the machine can read (#352).

Files that hold queries and memories are written 0600 in 0700 directories. Installs from before that
fix still have 0644/0755 ones; they are tightened the next time CogniRepo writes them, and
``cognirepo doctor`` lists the rest through :func:`loose_private_paths`. Read-only: it never changes a mode.
"""
from __future__ import annotations

import glob
import os

from core.config.atomic import PRIVATE_DIR_MODE, PRIVATE_FILE_MODE


def _candidates() -> list[tuple[str, int]]:
    from core.config.paths import get_global_dir, get_path  # pylint: disable=import-outside-toplevel
    home = get_global_dir()
    paths: list[tuple[str, int]] = [
        (home, PRIVATE_DIR_MODE),
        (os.path.join(home, "ui"), PRIVATE_DIR_MODE),
        (os.path.join(home, "orgs.json"), PRIVATE_FILE_MODE),
    ]
    for ctx in glob.glob(os.path.join(glob.escape(home), "*", "last_context.json")):
        paths.append((os.path.dirname(ctx), PRIVATE_DIR_MODE))
        paths.append((ctx, PRIVATE_FILE_MODE))
    for rel in ("memory/episodic.json", "memory/semantic_metadata.json"):
        try:
            paths.append((get_path(rel), PRIVATE_FILE_MODE))
        except Exception:  # pylint: disable=broad-except
            pass
    return paths


def loose_private_paths() -> list[tuple[str, int, int]]:
    """``(path, current_mode, wanted_mode)`` for each existing private path that group or others can access."""
    loose: list[tuple[str, int, int]] = []
    seen: set[str] = set()
    for path, wanted in _candidates():
        if path in seen:
            continue
        seen.add(path)
        try:
            mode = os.stat(path).st_mode & 0o777
        except OSError:
            continue
        if mode & 0o077:
            loose.append((path, mode, wanted))
    return loose
