
# SPDX-FileCopyrightText: 2026 Chiraag PS
# SPDX-License-Identifier: MIT

import os
import re
import subprocess
import tomllib
from pathlib import Path

_VERSION_RE = re.compile(r"\bv0\.(?:\d+(?:\.\d+)?|x)\b")
_TIER_RE = re.compile(r"\b(?:FAST|BALANCED|DEEP)\b")
_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")

_SKIP_SECTION_RE = re.compile(
    r"\b(?:migrat\w*|history|changelog)\b", re.IGNORECASE
)
_HISTORY_LINE_RE = re.compile(
    r"\b(?:version history|historical|benchmark findings)\b",
    re.IGNORECASE,
)
_SKIP_LINE_RE = re.compile(
    r"\b(?:migrat\w*|release-readiness checks)\b", re.IGNORECASE
)

_SKIP_DIRS = {
    ".git", ".venv", "venv", "env", "node_modules",
    "__pycache__", "build", "dist", "coverage",
    ".pytest_cache", "jira",
}

_SKIP_FILES = {
    "changelog.md",
    "release_checklist.md",
    "completed_tasks.md",
}


def _find_source_root(start):
    """Find a CogniRepo source checkout above the current directory."""
    for candidate in (start, *start.parents):
        if not (
            (candidate / "pyproject.toml").is_file()
            and (candidate / "interface" / "cli" / "main.py").is_file()
        ):
            continue

        try:
            with (candidate / "pyproject.toml").open("rb") as stream:
                project = tomllib.load(stream).get("project", {})
        except (OSError, tomllib.TOMLDecodeError):
            continue

        if project.get("name") == "cognirepo":
            return candidate

    return None


def _tracked_markdown_files(root):
    """Return tracked Markdown files, or None when Git is unavailable."""
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--", "*.md"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except (OSError, subprocess.CalledProcessError):
        return None

    files = []
    for item in result.stdout.split(b"\0"):
        if not item:
            continue
        path = root / Path(os.fsdecode(item))
        if path.is_file():
            files.append(path)

    return sorted(files, key=lambda path: path.relative_to(root).as_posix().lower())


def _walk_markdown_files(root):
    """Walk Markdown files for explicit test roots."""
    files = []

    for current, directories, filenames in os.walk(root):
        directories[:] = sorted(
            name for name in directories
            if name.lower() not in _SKIP_DIRS and not name.startswith(".")
        )

        for filename in filenames:
            if Path(filename).suffix.lower() == ".md":
                files.append(Path(current) / filename)

    return sorted(
        files, key=lambda path: path.relative_to(root).as_posix().lower()
    )


def _skip_file(relative):
    parts = [part.lower() for part in relative.parts]

    if relative.name.lower() in _SKIP_FILES:
        return True

    if any(part in _SKIP_DIRS for part in parts):
        return True

    if parts[:2] == ["docs", "planning"]:
        return True

    return any("migrat" in part for part in parts)


def _scan_file(path, relative):
    violations = []
    skipped_level = None
    fence_char = None
    fence_length = 0

    content = path.read_text(
        encoding="utf-8-sig", errors="replace"
    ).splitlines()

    for number, line in enumerate(content, 1):
        fence = _FENCE_RE.match(line)

        if fence:
            marker = fence.group(1)

            if fence_char is None:
                fence_char = marker[0]
                fence_length = len(marker)
            elif (
                marker[0] == fence_char
                and len(marker) >= fence_length
                and not line[fence.end():].strip()
            ):
                fence_char = None
                fence_length = 0

            continue

        # Code comments must not be interpreted as Markdown headings.
        heading = _HEADING_RE.match(line) if fence_char is None else None

        if heading:
            level = len(heading.group(1))

            if skipped_level is not None and level <= skipped_level:
                skipped_level = None

            if _SKIP_SECTION_RE.search(heading.group(2)):
                skipped_level = level

        if skipped_level is not None:
            continue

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

        for match in _TIER_RE.finditer(line):
            violations.append(
                f"{relative.as_posix()}:{number}: "
                f"legacy tier name '{match.group()}'"
            )

    return violations


def run_release_checks(root=None):
    """Return violations, or None outside a Git-backed source checkout."""
    if root is None:
        root = _find_source_root(Path.cwd().resolve())

        if root is None:
            return None

        markdown_files = _tracked_markdown_files(root)

        if markdown_files is None:
            return None
    else:
        root = Path(root).resolve()
        markdown_files = _walk_markdown_files(root)

    violations = []

    for path in markdown_files:
        relative = path.relative_to(root)

        if _skip_file(relative):
            continue

        violations.extend(_scan_file(path, relative))

    def sort_key(item):
        parts = item.split(":", 2)
        return parts[0].lower(), int(parts[1]), parts[2]

    return sorted(violations, key=sort_key)
