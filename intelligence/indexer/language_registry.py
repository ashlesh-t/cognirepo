# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Language registry for the CogniRepo multi-language AST indexer.

Maps file extensions to tree-sitter grammar packages.  Grammars are
optional — install them with:

    pip install 'cognirepo[languages]'

Python files have an additional stdlib-ast fallback so CogniRepo always
indexes Python even without the tree-sitter-python grammar package.
"""
from __future__ import annotations

import importlib
import logging
from pathlib import Path

log = logging.getLogger(__name__)

# extension → tree-sitter grammar package name
_GRAMMAR_MAP: dict[str, str] = {
    ".py":   "tree_sitter_python",
    ".js":   "tree_sitter_javascript",
    ".jsx":  "tree_sitter_javascript",
    ".ts":   "tree_sitter_typescript",
    ".tsx":  "tree_sitter_typescript",
    ".java": "tree_sitter_java",
    ".cpp":  "tree_sitter_cpp",
    ".cc":   "tree_sitter_cpp",
    ".h":    "tree_sitter_cpp",
    ".hpp":  "tree_sitter_cpp",
    ".cs":   "tree_sitter_c_sharp",
    ".go":   "tree_sitter_go",
    ".rs":   "tree_sitter_rust",
    ".rb":   "tree_sitter_ruby",
    ".sh":   "tree_sitter_bash",
    ".bash": "tree_sitter_bash",
    ".php":  "tree_sitter_php",
    ".yml":  "tree_sitter_yaml",
    ".yaml": "tree_sitter_yaml",
    ".swift": "tree_sitter_swift",
    ".kt":   "tree_sitter_kotlin",
    ".kts":  "tree_sitter_kotlin",
}

# Some grammar packages expose multiple language() functions instead of
# the standard single language() function.  Map ext → (package, func_name).
_GRAMMAR_FUNC_OVERRIDE: dict[str, tuple[str, str]] = {
    ".ts":  ("tree_sitter_typescript", "language_typescript"),
    ".tsx": ("tree_sitter_typescript", "language_tsx"),
    ".php": ("tree_sitter_php", "language_php"),  # language_php_only() rejects inline HTML
}

# Human-readable language labels (used in index-repo summary output)
_LANG_LABELS: dict[str, str] = {
    ".py":   "Python",
    ".js":   "JavaScript",
    ".ts":   "TypeScript",
    ".jsx":  "JavaScript",
    ".tsx":  "TypeScript",
    ".java": "Java",
    ".cpp":  "C++",
    ".cc":   "C++",
    ".h":    "C++",
    ".hpp":  "C++",
    ".cs":   "C#",
    ".go":   "Go",
    ".rs":   "Rust",
    ".rb":   "Ruby",
    ".sh":   "Shell",
    ".bash": "Shell",
    ".php":  "PHP",
    ".pyi":  "Python",
    ".yml":  "YAML",
    ".yaml": "YAML",
    ".swift": "Swift",
    ".kt":   "Kotlin",
    ".kts":  "Kotlin",
}

# Language identifiers used internally (e.g. for docstring extraction heuristics)
_LANG_NAMES: dict[str, str] = {
    ".py":   "python",
    ".js":   "javascript",
    ".jsx":  "javascript",
    ".ts":   "typescript",
    ".tsx":  "tsx",
    ".java": "java",
    ".cpp":  "cpp",
    ".cc":   "cpp",
    ".h":    "cpp",
    ".hpp":  "cpp",
    ".cs":   "csharp",
    ".go":   "go",
    ".rs":   "rust",
    ".rb":   "ruby",
    ".sh":   "bash",
    ".bash": "bash",
    ".php":  "php",
    ".pyi":  "python",
    ".yml":  "yaml",
    ".yaml": "yaml",
    ".swift": "swift",
    ".kt":   "kotlin",
    ".kts":  "kotlin",
}

# Python can be indexed via stdlib ast even without tree-sitter-python
_PYTHON_FALLBACK_EXTS: frozenset[str] = frozenset({".py", ".pyi"})

# Unambiguous code extensions without a CogniRepo grammar mapping.
# Filtered against _GRAMMAR_MAP and _PYTHON_FALLBACK_EXTS at lookup time so
# adding/removing a grammar never drifts.
_UNSUPPORTED_LANG_LABELS: dict[str, str] = {
    ".c": "C",
    ".clj": "Clojure",
    ".dart": "Dart",
    ".erl": "Erlang",
    ".ex": "Elixir",
    ".exs": "Elixir",
    ".groovy": "Groovy",
    ".hs": "Haskell",
    ".jl": "Julia",
    ".lua": "Lua",
    ".mm": "Objective-C++",
    ".nim": "Nim",
    ".scala": "Scala",
    ".sol": "Solidity",
    ".zig": "Zig",
}

# Module level cache: ext → Language object or None
_lang_cache: dict[str, object] = {}
_TS_AVAILABLE: bool | None = None  # pylint: disable=invalid-name  # lazy: None = unchecked


def _tree_sitter_available() -> bool:
    global _TS_AVAILABLE  # pylint: disable=global-statement
    if _TS_AVAILABLE is None:
        try:
            importlib.import_module("tree_sitter")
            _TS_AVAILABLE = True
        except ImportError:
            _TS_AVAILABLE = False
    return _TS_AVAILABLE



def _get_language(ext: str):
    """
    Return a tree_sitter.Language for *ext*, or None if:
      - the extension is unknown, or
      - the grammar package is not installed, or
      - tree-sitter itself is not installed.

    Results are cached so each grammar is loaded at most once per process.
    """
    if ext in _lang_cache:
        return _lang_cache[ext]

    if not _tree_sitter_available():
        _lang_cache[ext] = None
        return None

    pkg = _GRAMMAR_MAP.get(ext)
    if not pkg:
        _lang_cache[ext] = None
        return None

    try:
        from tree_sitter import Language  # pylint: disable=import-outside-toplevel
        override = _GRAMMAR_FUNC_OVERRIDE.get(ext)
        if override:
            pkg_name, func_name = override
            mod = importlib.import_module(pkg_name)
            lang = Language(getattr(mod, func_name)())
        else:
            mod = importlib.import_module(pkg)
            lang = Language(mod.language())
        _lang_cache[ext] = lang
        return lang
    except ImportError:
        log.debug(
            "Grammar package '%s' not installed — %s files will be skipped "
            "(run: pip install 'cognirepo[languages]')",
            pkg, ext,
        )
    except Exception as exc:  # pylint: disable=broad-except
        log.debug("Failed to load grammar for '%s': %s", ext, exc)

    _lang_cache[ext] = None
    return None


# ── public API ────────────────────────────────────────────────────────────────

def supported_extensions() -> list[str]:
    """
    Return the list of file extensions for which a grammar package is
    currently installed.  Always includes .py (stdlib fallback).
    """
    result = list(_PYTHON_FALLBACK_EXTS)
    for ext in _GRAMMAR_MAP:
        if ext in _PYTHON_FALLBACK_EXTS:
            continue
        if _get_language(ext) is not None:
            result.append(ext)
    return result


def known_extensions() -> list[str]:
    """
    Return every extension CogniRepo has a grammar mapping for, whether or not
    the grammar package is installed.  Use this for artifacts that outlive the
    current environment (e.g. the post-commit hook filter); use
    supported_extensions() for what can be parsed right now.
    """
    return list(dict.fromkeys([*_PYTHON_FALLBACK_EXTS, *_GRAMMAR_MAP]))


def is_supported(path: "Path | str") -> bool:
    """
    Return True if *path* can be indexed — either a grammar is installed
    or a stdlib fallback exists (Python).
    """
    suffix = Path(path).suffix
    return _get_language(suffix) is not None or suffix in _PYTHON_FALLBACK_EXTS


def lang_label(ext: str) -> str:
    """Return the human-readable label for an extension (e.g. '.java' → 'Java')."""
    return _LANG_LABELS.get(ext, ext.lstrip(".").upper())


def supported_language_labels() -> list[str]:
    """Return the sorted list of unique human-readable supported language labels."""
    return sorted(set(_LANG_LABELS.values()))


def unsupported_language_label(ext: str) -> str | None:
    """Return the language label for a known unsupported code extension, else None."""
    if ext in _GRAMMAR_MAP or ext in _PYTHON_FALLBACK_EXTS:
        return None
    return _UNSUPPORTED_LANG_LABELS.get(ext)


def lang_name(ext: str) -> str:
    """Return the internal language name for an extension (e.g. '.py' → 'python')."""
    return _LANG_NAMES.get(ext, ext.lstrip("."))


def clear_cache() -> None:
    """Reset the language cache (useful in tests that monkeypatch importlib)."""
    _lang_cache.clear()
    global _TS_AVAILABLE  # pylint: disable=global-statement
    _TS_AVAILABLE = None
