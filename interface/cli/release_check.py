# SPDX-FileCopyrightText: 2026 Chiraag PS
# SPDX-License-Identifier: MIT

import os
import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]

_VERSION_RE = re.compile(r"\bv0\.(?:\d+(?:\.\d+)?|x)\b")
_TIER_RE = re.compile(r"\b(?:FAST|BALANCED|DEEP)\b")

_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_SKIP_SECTION_RE = re.compile(
    r"\b(?:migrat\w*|history|changelog)\b", re.IGNORECASE
)
_HISTORY_LINE_RE = re.compile(
    r"\b(?:version history|historical|benchmark findings)\b",
    re.IGNORECASE,
)
_SKIP_LINE_RE = re.compile(
    r"\b(?:migrat\w*|release-readiness checks)\b",
    re.IGNORECASE,
)

_SKIP_DIRS = {
    ".git", ".venv", "venv", "node_modules",
    "__pycache__", "build", "dist", "coverage",
    ".pytest_cache", "jira",
}

_SKIP_FILES = {
    "changelog.md",
    "release_checklist.md",
}


def _skip_file(relative):
    parts = [part.lower() for part in relative.parts]

    if relative.name.lower() in _SKIP_FILES:
        return True

    if parts[:2] == ["docs", "planning"]:
        return True

    if any("migrat" in part for part in parts):
        return True

    return False


def _scan_file(path, relative):
    violations = []
    skipped_level = None

    for number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), 1
    ):
        heading = _HEADING_RE.match(line)

        if heading:
            level = len(heading.group(1))

            if skipped_level is not None and level <= skipped_level:
                skipped_level = None

            if _SKIP_SECTION_RE.search(heading.group(2)):
                skipped_level = level

        if skipped_level is not None:
            continue

        # Ignore historical versions, but still check deprecated tiers.
        skip_version = (
            _HISTORY_LINE_RE.search(line)
            or _SKIP_LINE_RE.search(line)
        )

        if not skip_version:
            for match in _VERSION_RE.finditer(line):
                violations.append(
                    f"{relative.as_posix()}:{number}: "
                    f"legacy version reference '{match.group()}'"
                )

        # Tier names are case-sensitive whole-word matches.
        for match in _TIER_RE.finditer(line):
            violations.append(
                f"{relative.as_posix()}:{number}: "
                f"legacy tier name '{match.group()}'"
            )

    return violations


def run_release_checks(root=None):
    """Return documentation violations as file:line messages."""
    root = Path(root).resolve() if root is not None else _REPO_ROOT
    violations = []

    for current, directories, filenames in os.walk(root):
        directories[:] = sorted(
            name for name in directories
            if name.lower() not in _SKIP_DIRS and not name.startswith(".")
        )

        for filename in sorted(filenames):
            if Path(filename).suffix.lower() != ".md":
                continue

            path = Path(current) / filename
            relative = path.relative_to(root)

            if _skip_file(relative):
                continue

            violations.extend(_scan_file(path, relative))

    def sort_key(item):
        parts = item.split(":", 2)
        return parts[0].lower(), int(parts[1]), parts[2]

    return sorted(violations, key=sort_key)
