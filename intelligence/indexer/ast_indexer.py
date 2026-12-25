# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
AST indexer — walks a repo, extracts symbols from any supported language,
embeds them into a FAISS index, and builds a reverse index (symbol → [(file, line)]).

Parser strategy:
  - tree-sitter  (preferred): consistent API across 40+ languages via grammar packages.
                               Install grammars with:  pip install cognirepo[languages]
  - stdlib ast   (fallback):  Python-only, used automatically when tree-sitter-python
                               is not installed.  Zero extra deps.

FAISS index type: IndexIDMap2(IndexFlatL2(384))
  — unlike semantic.index (IndexFlatL2) this supports remove_ids() so
    individual files can be cleanly re-indexed without a full rebuild.

Persistence:
  .cognirepo/index/ast_index.json     — full index + reverse_index dict
  .cognirepo/index/ast.index          — FAISS index
  .cognirepo/index/ast_metadata.json  — parallel metadata list (faiss_id → record)
"""
from __future__ import annotations

import ast
import copy
import functools
import hashlib
import json
import logging
import os
import platform
import re
import subprocess
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import faiss
import numpy as np
import warnings

from core.config.atomic import atomic_json_dump, atomic_path
from core.config.generation import GenerationStore
from core.config.lock import StoreBusy
from core.config.safe_read import StoreUnreadableError, quarantine_if_stably_corrupt, read_retry
from data.graph.knowledge_graph import KnowledgeGraph, NodeType, EdgeType
from data.graph.journal import JournalBusy
from data.graph.graph_utils import make_node_id, node_id_from_symbol_record
from intelligence.indexer.index_utils import SymbolTable, build_symbol_table_from_index
from intelligence.indexer.language_registry import (
    _get_language,
    is_supported,
    known_extensions,
    lang_label,
    lang_name,
)
from data.memory.embeddings import get_model

log = logging.getLogger(__name__)

from core.config.paths import get_path
from intelligence.indexer import tombstones as _tombstones

def _ast_index_file() -> str:
    return get_path("index/ast_index.json")

def _ast_faiss_file() -> str:
    return get_path("index/ast.index")

def _ast_meta_file() -> str:
    return get_path("index/ast_metadata.json")

def _manifest_file() -> str:
    return get_path("index/manifest.json")


def _visible(locations: list[dict]) -> list[dict]:
    """Drop locations in files tombstoned by a deletion (COGNIREPO-169)."""
    gone = _tombstones.hidden()
    return [loc for loc in locations if loc["file"] not in gone] if gone else locations


def _ast_gen_store() -> GenerationStore:
    """The generation store holding the AST group (COGNIREPO-140)."""
    return GenerationStore(get_path("index/ast.gen"))


def drop_foreign_code_graph(graph, repo_root: "str | None" = None, persist: bool = False) -> int:
    """Before a full index, drop what a copied `.cognirepo/` brought along (#558).

    Called from :meth:`ASTIndexer.index_repo` once the graph journal (if any) is held and
    before ``repo_root`` is overwritten, so every full index (``index-repo``, ``cognirepo
    init`` re-indexing, setup) runs it and a run refused with ``JournalBusy`` changes
    nothing. A fresh indexer does not know the old store's files, so it never removes their
    graph nodes; without this, `who_calls`/`subgraph` keep naming the other repo's files and
    the copy can no longer be detected once ``repo_root`` names this repo. The Tier 2 queue
    (``pending_tier2.json``, absolute paths into the other repo) is deleted too, or the next
    Tier 2 pass would index that repo's files into this store. Memories, episodes and
    learnings are not code nodes and are kept.

    Nothing is dropped when the old index already names *repo_root*. With *persist* (no
    journal records the removal), the graph is saved at once, so ``--no-graph`` runs that
    never save the graph still leave the foreign nodes off disk. Returns the number of
    removed nodes.
    """
    import sys  # pylint: disable=import-outside-toplevel
    from core.config.paths import get_cognirepo_dir, pending_tier2_path  # pylint: disable=import-outside-toplevel
    from intelligence.indexer.store_origin import foreign_store_warning  # pylint: disable=import-outside-toplevel
    try:
        with open(_group_paths()[0], encoding="utf-8") as fh:
            old_index = json.load(fh)
    except (OSError, ValueError):
        return 0
    if not isinstance(old_index, dict) or not foreign_store_warning(old_index, get_cognirepo_dir()):
        return 0
    recorded = old_index.get("repo_root") or ""
    if repo_root and os.path.realpath(recorded) == os.path.realpath(repo_root):
        return 0  # the old index already names the directory being indexed
    try:
        os.remove(pending_tier2_path())
    except FileNotFoundError:
        pass
    except OSError as exc:
        log.warning("could not remove the copied store's Tier 2 queue: %s", exc)
    if graph is None or not hasattr(graph, "remove_code_nodes"):
        return 0
    removed = graph.remove_code_nodes()
    if removed:
        if persist:
            graph.save()
        print(
            f"  This .cognirepo/ was indexed in {recorded}: removed its code "
            f"graph ({removed} nodes) before rebuilding. Memories and learnings copied with it "
            "are kept; delete .cognirepo/ and run cognirepo init for a clean store.",
            file=sys.stderr,
        )
    return removed


def _group_paths() -> tuple[str, str, str]:
    """(ast_index.json, ast.index, ast_metadata.json) of ONE generation — the one CURRENT names.

    The three files are only mutually consistent within a single generation, so a reader must
    take all of them from the same place (see ``GenerationStore.resolve`` for when the flat
    ``index/`` files are used instead).
    """
    got = _ast_gen_store().resolve({
        "ast_index.json": _ast_index_file(),
        "ast.index": _ast_faiss_file(),
        "ast_metadata.json": _ast_meta_file(),
    })
    return got["ast_index.json"], got["ast.index"], got["ast_metadata.json"]


#: how long the Tier-2 queue file lock is waited for before StoreBusy (write/trim, and the initial read)
_QUEUE_LOCK_WAIT = 10.0
_QUEUE_READ_WAIT = 30.0


def _store_lock_or_null():
    """Return the cross-process store lock, or a no-op context if unavailable.

    store_lock() hard-raises ImportError when filelock is missing. filelock is
    a declared dependency, but save() runs on the watcher's hot path where a
    hard failure loses the whole batch — so a minimal install degrades to
    unlocked writes with a warning instead of crashing the watcher.
    """
    try:
        from core.config.lock import store_lock  # pylint: disable=import-outside-toplevel
        return store_lock()
    except ImportError:
        log.warning(
            "filelock unavailable — index writes are NOT protected against "
            "concurrent processes. Run: pip install filelock"
        )
        import contextlib  # pylint: disable=import-outside-toplevel
        return contextlib.nullcontext()

_SKIP_DIRS: frozenset[str] = frozenset({
    # Version control
    ".git", ".svn", ".hg",
    # Python
    "venv", ".venv", "env", "__pycache__", ".eggs", ".tox",
    ".nox", ".pytest_cache", ".mypy_cache", "htmlcov", "site-packages",
    # Node / JS / TS
    "node_modules", ".next", ".nuxt", ".svelte-kit",
    ".turbo", ".parcel-cache", ".cache", "storybook-static",
    # Java / Kotlin / Gradle
    ".gradle", "gradle", "out", "classes", "generated", "generated-sources", "gen",
    ".idea",
    # C# / .NET (MSBuild intermediate output is full of generated *.cs)
    "obj", ".vs",
    # Go / Kubernetes
    # NOTE: "staging" is deliberately NOT skipped — in Kubernetes-style repos
    # staging/ holds real first-party source (k8s.io/apiserver etc.). Repos that
    # use staging/ as a build artifact dir can re-add it via config.json:
    #   {"indexing": {"skip_dirs": ["staging"]}}
    "vendor", "_vendor", "third_party", "_output", "_artifacts",
    # Swift / iOS (CocoaPods, SwiftPM, Carthage, Xcode build output)
    "Pods", ".build", "Carthage", "DerivedData",
    # Bazel
    "bazel-bin", "bazel-out", "bazel-testlogs", "bazel-genfiles",
    # General build
    "dist", "build", "target", "bin",
    # CogniRepo internal
    ".cognirepo",
    # Misc generated / temp
    "tmp", "temp", "logs", ".terraform", ".serverless", "__mocks__",
    "coverage", "zz_generated",
})

# Maximum file size to index (bytes). Files larger than this are skipped.
_MAX_FILE_BYTES: int = 300_000  # 300 KB

# Threshold above which a large-repo embed warning is printed.
_LARGE_REPO_FILE_THRESHOLD: int = 3_000

# Extensions where embedding adds little value (config/data files).
# AST symbol index is still built; only FAISS embedding is skipped.
_NO_EMBED_EXTS: frozenset[str] = frozenset({".yaml", ".yml", ".sh", ".bash", ".toml", ".ini", ".cfg"})

# Above this many source files, switch to lightweight graph mode (only high-weight symbols).
# Users can override with index_repo(skip_graph=True) to disable graph entirely.
_AUTO_SKIP_GRAPH_THRESHOLD: int = 10_000

# Minimum crawl weight for a symbol to be included in the graph in lite-graph mode.
# 1.0 = direct entry-point reachable, 0.75 = hop-2 reachable, 0.5 = git-tracked indirect.
# At 0.75 only direct + hop-2 symbols appear, keeping graph to ~1k–5k nodes on large repos.
_LITE_GRAPH_WEIGHT_MIN: float = 0.75

# Tiered indexing: Tier 1 covers high-weight files (fast bootstrap for large repos).
# Tier 2 covers everything else in a background pass.
_TIER1_WEIGHT_MIN: float = 0.5    # Tier 1: all BFS-reachable files (direct + indirect imports)
_LARGE_REPO_TIER_THRESHOLD: int = _AUTO_SKIP_GRAPH_THRESHOLD  # same boundary as lite-graph

# SIMILAR_TO edges: FAISS k-NN over already-embedded symbol vectors, post-index.
# Cosine derived from the same "1 - l2_distance/2" convention hybrid.py/local_vector_db.py
# use for unit-normalized fastembed vectors.
_SIMILARITY_COSINE_THRESHOLD: float = 0.80
_SIMILARITY_MAX_PER_NODE: int = 5
# Above this many candidate symbols, similarity edges are off by default (O(n log n) k-NN
# search cost) unless config.json explicitly opts in — see _similarity_gate_enabled().
_SIMILARITY_SYMBOL_CEILING: int = 20_000



# Directories skipped for git-tracked files (COG-132). `git ls-files` already says what the
# project owns, so only third-party dependency trees and VCS/internal dirs are dropped. Names
# like bin/, build/, logs/, env/ or gen/ hold first-party source in real repos (celery/bin,
# moby api/types/build), so they stay indexed; committed build output such as dist/ can be
# excluded per repo with `indexing.skip_dirs`. Repos without git use the full _SKIP_DIRS.
_GIT_TRACKED_SKIP_DIRS: frozenset[str] = frozenset({
    ".git", ".svn", ".hg", ".cognirepo",
    "vendor", "third_party", "node_modules", "site-packages",
    "Pods", "Carthage", "venv", ".venv",
    "__pypackages__", "bower_components", "jspm_packages", "_vendor",
})


def _effective_skip_dirs(git_tracked: bool = False) -> frozenset[str]:
    """Return the skip set adjusted by .cognirepo/config.json.

    ``git_tracked=True`` starts from the narrower _GIT_TRACKED_SKIP_DIRS (see above);
    otherwise from _SKIP_DIRS.

    config.json → "indexing": {
        "skip_dirs":   [...],   # extra dirs to skip (merged with defaults)
        "unskip_dirs": [...]    # default-skipped dirs to index anyway
    }
    """
    base = _GIT_TRACKED_SKIP_DIRS if git_tracked else _SKIP_DIRS
    try:
        with open(get_path("config.json"), encoding="utf-8") as _f:
            _cfg = json.load(_f)
        _indexing = _cfg.get("indexing", {})
        extra: list[str] = _indexing.get("skip_dirs", [])
        unskip: list[str] = _indexing.get("unskip_dirs", [])
        if extra or unskip:
            return (base | frozenset(extra)) - frozenset(unskip)
    except Exception:  # pylint: disable=broad-except
        pass
    return base


def _effective_max_file_bytes() -> int:
    """Return max file bytes from config, or module default."""
    try:
        with open(get_path("config.json"), encoding="utf-8") as _f:
            _cfg = json.load(_f)
        return int(_cfg.get("indexing", {}).get("max_file_bytes", _MAX_FILE_BYTES))
    except Exception:  # pylint: disable=broad-except
        return _MAX_FILE_BYTES

def _journal_settings() -> tuple[bool, int, float, float]:
    """(enabled, flush_ops, flush_secs, writer_wait_secs) for the KnowledgeGraph journal.

    ``indexing.writer_wait_secs`` (default 0 = refuse immediately) is how long a second
    ``index-repo`` queues behind the process holding the graph writer lease (#137).

    config.json → {"indexing": {"graph_journal": true, "graph_journal_flush_files": 200,
    "graph_journal_flush_secs": 30}}.  flush_files is converted to an op budget
    (~25 graph ops per file) so the flush trigger tracks work done, not just file count.
    """
    try:
        with open(get_path("config.json"), encoding="utf-8") as _f:
            _idx = json.load(_f).get("indexing", {})
    except Exception:  # pylint: disable=broad-except
        _idx = {}
    enabled = bool(_idx.get("graph_journal", True))
    try:
        files = max(1, int(_idx.get("graph_journal_flush_files", 200)))
        secs = float(_idx.get("graph_journal_flush_secs", 30))
        wait = max(0.0, float(_idx.get("writer_wait_secs", 0)))
    except (TypeError, ValueError):
        files, secs, wait = 200, 30.0, 0.0
    return enabled, files * 25, secs, wait

# tree-sitter node types that represent named functions / methods
_TS_FUNCTION_TYPES = frozenset({
    "function_definition",        # Python, C++
    "function_declaration",       # JS, TS, Java, Go, C
    "function_item",              # Rust
    "local_function_statement",   # C# local functions
    "method_declaration",         # Java, C#
    "method_definition",          # JS/TS class methods
    "function_expression",        # JS assigned function
    "arrow_function",             # JS/TS arrow functions
    "method_signature",           # TS interface methods
    "function_signature",         # TS ambient/overload signatures
    "init_declaration",           # Swift init()
    "deinit_declaration",         # Swift deinit (no `name` field — see _walk_ts)
    "protocol_function_declaration",  # Swift protocol requirements
})

# tree-sitter node types that represent named classes / types
_TS_CLASS_TYPES = frozenset({
    "class_definition",           # Python
    "protocol_declaration",       # Swift (class/struct/enum/actor/extension use class_declaration)
    "class_declaration",          # Java, JS, TS
    "abstract_class_declaration", # TypeScript abstract classes
    "class_specifier",            # C++
    "struct_item",                # Rust
    "struct_declaration",         # C#
    "record_declaration",         # C# records (also Java 16+ records)
    "interface_declaration",      # Java, TS
    "type_alias_declaration",     # TypeScript type aliases
    "trait_declaration",          # PHP traits
    "enum_declaration",           # TypeScript / Java enums
    "type_spec",                  # Go: type Foo struct{...} / type Bar interface{...}
                                  # (name field lives on type_spec, not type_declaration)
})

# Per-language node types, keyed by language_registry.lang_name().  Kept out of the
# shared sets above because their names collide with other grammars' nodes — Ruby's
# `class`/`module` would otherwise also match JS class expressions and TS `module` blocks.
_TS_LANG_FUNCTION_TYPES: dict[str, frozenset[str]] = {
    "ruby": frozenset({"method", "singleton_method"}),  # def foo / def self.foo
    # Kotlin `constructor(…)` / `init { … }` — unnamed, see _KEYWORD_NAMED_FUNCTIONS
    "kotlin": frozenset({"secondary_constructor", "anonymous_initializer"}),
    # C# constructors / finalizers — renamed in _walk_ts so they don't share the class's node id
    "csharp": frozenset({"constructor_declaration", "destructor_declaration"}),
    # Java constructors (regular and record compact) — renamed in _walk_ts like C#
    "java": frozenset({"constructor_declaration", "compact_constructor_declaration"}),
}
_TS_LANG_CLASS_TYPES: dict[str, frozenset[str]] = {
    "rust": frozenset({"trait_item", "enum_item", "union_item"}),
    "ruby": frozenset({"class", "module"}),
    # Kotlin class/interface/enum/data class use class_declaration (shared set)
    "kotlin": frozenset({"object_declaration", "companion_object"}),
    # C++ struct/enum definitions and type aliases; see _ts_class_names for what counts as one
    "cpp": frozenset({"struct_specifier", "enum_specifier", "alias_declaration", "type_definition"}),
}

# Function nodes with no `name` field, named after their keyword token instead.
_KEYWORD_NAMED_FUNCTIONS: dict[str, str] = {
    "deinit_declaration": "deinit",          # Swift deinit { … }
    "secondary_constructor": "constructor",  # Kotlin constructor(x: Int) { … }
    "anonymous_initializer": "init",         # Kotlin init { … }
}

# Member symbols whose name is the same in every type (`constructor`, `init`, `Companion`).
# Graph node ids are `file::name`, so two classes in one file would share one node; these are
# prefixed with the enclosing type (`Service.constructor`) to keep them apart.
_OWNER_QUALIFIED_FUNCTIONS = frozenset({
    "secondary_constructor", "anonymous_initializer",  # Kotlin
    "constructor_declaration",                         # C#, Java
    "compact_constructor_declaration",                 # Java records
})


# ── utility ───────────────────────────────────────────────────────────────────

def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _now() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def _git_head(repo_root: str | None = None) -> str:
    """Return the current git HEAD SHA, or 'unknown' if not in a git repo."""
    try:
        cmd = ["git", "rev-parse", "HEAD"]
        if repo_root:
            cmd = ["git", "-C", repo_root, "rev-parse", "HEAD"]
        return subprocess.check_output(cmd, stderr=subprocess.DEVNULL).decode().strip()
    except Exception:  # pylint: disable=broad-except
        return "unknown"


def _sha256_file(path: str) -> str:
    """Return SHA-256 hex digest of a file, or empty string if file absent."""
    if not os.path.exists(path):
        return ""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_manifest(repo_root: str | None = None, symbol_count: int = 0, file_count: int = 0,
                    git_commit: str | None = None, *, group_dir: str | None = None,
                    vector_count: int | None = None) -> None:
    """
    Write .cognirepo/index/manifest.json after a successful index run.

    ``git_commit``: pass it when the caller already resolved it. ``ASTIndexer.save`` does this
    BEFORE taking the store lock — ``git rev-parse`` is a subprocess that can be slow (large repo,
    network filesystem) or hang, and it must not run while every other process waits on the lock
    (COGNIREPO-141). When omitted it is resolved here, as before.

    The manifest ties the index state to a git commit SHA and records
    platform metadata so architecture mismatches can be detected on load.
    Run `cognirepo verify-index` to check integrity at any time.

    ``group_dir``: write into (and checksum the files of) that generation directory instead of
    the flat ``index/`` files — ``ASTIndexer.save`` does this so the manifest is part of the
    atomically published group (COGNIREPO-140).
    """
    def _p(name: str, flat: str) -> str:
        return os.path.join(group_dir, name) if group_dir else flat

    manifest = {
        "git_commit": git_commit if git_commit is not None else _git_head(repo_root),
        "indexed_at": _now(),
        "cognirepo_version": _cognirepo_version(),
        "platform": {
            "arch": platform.machine(),
            "python": platform.python_version(),
            "faiss": faiss.__version__,
        },
        "index_checksums": {
            "ast_index.json": _sha256_file(_p("ast_index.json", _ast_index_file())),
            "ast.index":      _sha256_file(_p("ast.index", _ast_faiss_file())),
            "ast_metadata.json": _sha256_file(_p("ast_metadata.json", _ast_meta_file())),
        },
        "source_file_count": file_count,
        "symbol_count": symbol_count,
    }
    if vector_count is not None:     # vectors in ast.index; exposed as cognirepo_index_vectors (#212)
        manifest["vector_count"] = vector_count
    try:
        atomic_json_dump(_p("manifest.json", _manifest_file()), manifest, indent=2)
    except OSError as exc:
        log.warning("Could not write index manifest: %s", exc)


def _cognirepo_version() -> str:
    try:
        from importlib.metadata import version  # pylint: disable=import-outside-toplevel
        return version("cognirepo")
    except Exception:  # pylint: disable=broad-except
        return "dev"


def _check_platform_compat(manifest: dict) -> bool:
    """
    Return False if the index was built on a different arch or FAISS version.
    A False result means the binary index is likely unusable on this machine.
    """
    recorded = manifest.get("platform", {})
    return (
        recorded.get("arch", "") == platform.machine()
        and recorded.get("faiss", "") == faiss.__version__
    )


# ── word reverse-index helpers ────────────────────────────────────────────────

_STOP_WORDS: frozenset[str] = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "into", "are",
    "not", "has", "was", "its", "use", "used", "using", "can", "will",
    "when", "then", "else", "pass", "none", "true", "false", "self",
    "cls", "args", "kwargs", "def", "class", "return", "import",
    "raise", "yield", "async", "await", "lambda",
})

_PYTHON_BUILTINS: frozenset[str] = frozenset({
    "int", "str", "list", "dict", "set", "tuple", "bool", "float",
    "bytes", "type", "len", "range", "print", "input", "open",
    "super", "object", "property", "staticmethod", "classmethod",
    "isinstance", "issubclass", "hasattr", "getattr", "setattr",
    "enumerate", "zip", "map", "filter", "sorted", "reversed",
    "min", "max", "sum", "abs", "round", "any", "all", "next", "iter",
})

import re as _re_tok  # pylint: disable=wrong-import-position


def _tokenize_identifier(name: str) -> list[str]:
    """Split camelCase / snake_case / PascalCase identifiers into lowercase tokens."""
    # Insert boundary before uppercase letters (camelCase / PascalCase)
    spaced = _re_tok.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    # Split on underscores, hyphens, dots, digits
    parts = _re_tok.split(r"[_\-\.\d\s]+", spaced)
    return [p.lower() for p in parts if len(p) >= 3]


def _tokenize_text(text: str) -> list[str]:
    """Tokenize free-form text (docstring / comment / identifier) into filtered words."""
    # Split on whitespace + punctuation
    raw = _re_tok.split(r"[\s\.,;:\"'()\[\]{}<>|=+\-*/%@!?\\`~^&]+", text)
    tokens: list[str] = []
    for tok in raw:
        for word in _tokenize_identifier(tok) or ([tok.lower()] if len(tok) >= 3 else []):
            if (
                len(word) >= 3
                and word not in _STOP_WORDS
                and word not in _PYTHON_BUILTINS
                and word.isalpha()
            ):
                tokens.append(word)
    return tokens


# ── semantic edge purpose extraction ─────────────────────────────────────────

# Verb prefixes that hint at the call's purpose
_PURPOSE_VERBS: dict[str, str] = {
    "get": "fetches", "fetch": "fetches", "load": "loads", "read": "reads",
    "set": "sets", "put": "stores", "save": "saves", "write": "writes",
    "store": "stores", "cache": "caches",
    "validate": "validates", "verify": "verifies", "check": "checks",
    "assert": "asserts", "ensure": "ensures",
    "send": "sends", "emit": "emits", "publish": "publishes", "notify": "notifies",
    "log": "logs", "record": "records", "track": "tracks",
    "parse": "parses", "decode": "decodes", "encode": "encodes",
    "build": "builds", "create": "creates", "make": "makes", "init": "initializes",
    "update": "updates", "patch": "patches", "merge": "merges",
    "delete": "deletes", "remove": "removes", "clean": "cleans",
    "handle": "handles", "process": "processes", "run": "runs",
    "start": "starts", "stop": "stops", "close": "closes",
    "convert": "converts", "transform": "transforms", "format": "formats",
    "extract": "extracts", "filter": "filters", "sort": "sorts",
    "compute": "computes", "calculate": "calculates",
}


def _extract_call_purpose(callee_name: str, caller_doc: str = "") -> str:
    """Infer a human-readable purpose label for a caller→callee edge.

    Strategy (in order):
    1. Check caller docstring for the callee name + surrounding context
    2. Match callee name's leading verb against _PURPOSE_VERBS
    3. Default: "calls"
    """
    # Docstring hint: look for "call[s] X to <purpose>" patterns
    if caller_doc and callee_name in caller_doc:
        import re as _r  # pylint: disable=import-outside-toplevel
        m = _r.search(
            rf"\b{_r.escape(callee_name)}\b.*?\bto\s+(\w+)", caller_doc, _r.IGNORECASE
        )
        if m:
            verb = m.group(1).lower()
            if verb in _PURPOSE_VERBS:
                return _PURPOSE_VERBS[verb]
            if len(verb) >= 4:
                return verb  # use the raw verb from docstring

    # Verb prefix from callee name (snake_case or camelCase)
    parts = _re_tok.split(r"[_]", callee_name)
    if parts:
        leading = parts[0].lower()
        if leading in _PURPOSE_VERBS:
            return _PURPOSE_VERBS[leading]
        # camelCase fallback: get_TokenX → "get"
        cam = _re_tok.match(r"[a-z]+", callee_name)
        if cam:
            verb = cam.group(0).lower()
            if verb in _PURPOSE_VERBS:
                return _PURPOSE_VERBS[verb]

    return "calls"


# ── tree-sitter extraction helpers ────────────────────────────────────────────

def _ts_text(node, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8", errors="ignore")


def _ts_docstring(node, source: bytes, ext: str) -> str:
    """Extract docstring from a function/class node (Python tree-sitter only)."""
    if lang_name(ext) != "python":
        return ""
    body = node.child_by_field_name("body")
    if body is None:
        return ""
    for child in body.children:
        if child.type == "expression_statement":
            for sub in child.children:
                if sub.type in ("string", "concatenated_string"):
                    raw = _ts_text(sub, source).strip("\"'").strip()
                    return raw[:300]
            break
    return ""


# Ruby callees that are language/runtime machinery rather than user symbols.
_RUBY_NON_SYMBOL_CALLS = frozenset({"class", "new"})
_CPP_NAME_WRAPPERS = ("qualified_identifier", "template_function", "template_method")
_CPP_NAMED_CASTS = frozenset({"static_cast", "dynamic_cast", "reinterpret_cast", "const_cast"})


def _fieldless_callee(node):
    """Callee of a Swift / Kotlin call_expression, which has no field names.

    Only accept the node shapes tree-sitter-swift / tree-sitter-kotlin actually produce for
    a callee so this fallback can't misfire on another grammar (or grammar version) that
    reaches the shared `call_expression` branch without a `function`/`name` field.
    """
    first = node.named_children[0] if node.named_children else None
    if first is None:
        return None
    if first.type in ("simple_identifier", "navigation_expression"):  # Swift, Kotlin a.b()
        return first
    # Kotlin `foo(x)` / `foo { … }`: a bare identifier is only a callee when followed by
    # Kotlin's call suffix (value_arguments / trailing lambda).
    if first.type == "identifier" and any(
        c.type in ("value_arguments", "annotated_lambda") for c in node.children
    ):
        return first
    return None


def _ts_collect_calls(node, source: bytes, out: list, depth: int = 0,
                      skip_types: tuple[str, ...] = ()) -> None:
    """Recursively collect function-call names from a tree-sitter subtree.

    COGNIREPO-203: the previous cap of 12 was too shallow for real code — a Go method
    body wrapping an if-statement around `append(x, Struct{Field: recv.Method()})`
    alone reaches depth 12-13 before the innermost call node is even visited, silently
    dropping it. 60 comfortably covers realistic nesting while still bounding
    pathological/generated input.
    """
    if depth > 60:
        return
    if node.type == "call":          # Python, Ruby
        fn = node.child_by_field_name("function")
        if fn:
            attr = fn.child_by_field_name("attribute")
            if attr:
                out.append(_ts_text(attr, source))
            elif fn.type == "identifier":
                out.append(_ts_text(fn, source))
        else:
            # Ruby: `foo(x)` / `recv.foo(x)` / `Mod::foo` — callee is the `method` field.
            # `self.class.x` / `Foo.new` would record `class` / `new`, which can never
            # resolve to a user symbol, so skip them.
            meth = node.child_by_field_name("method")
            if meth and meth.type in ("identifier", "constant"):
                meth_name = _ts_text(meth, source)
                if meth_name not in _RUBY_NON_SYMBOL_CALLS:
                    out.append(meth_name)
    elif node.type == "call_expression":  # JS / Java / Go
        fn = (
            node.child_by_field_name("function")
            or node.child_by_field_name("name")
            or _fieldless_callee(node)  # Swift / Kotlin: no field names
        )
        if fn is not None and fn.type == "generic_function":  # Rust: Foo::bar::<T>()
            fn = fn.child_by_field_name("function")
        if fn:
            prop = (
                fn.child_by_field_name("property")  # JS/TS: obj.prop()
                or fn.child_by_field_name("field")  # Go selector_expression: obj.Field()
            )
            if fn.type == "scoped_identifier":  # Rust: Self::g(), a::b::c()
                # Keep new: Rust constructors are ordinary user-defined functions.
                prop = fn.child_by_field_name("name")
            if prop is None and fn.type == "navigation_expression":
                suffix = fn.child_by_field_name("suffix")
                if suffix is not None:  # Swift: obj.method()
                    prop = suffix.child_by_field_name("suffix")
                else:  # Kotlin: obj.method() / obj?.method() — member is the last child
                    last = fn.named_children[-1] if fn.named_children else None
                    prop = last if last is not None and last.type == "identifier" else None
            name_node = prop if prop else fn
            # C++: ns::Box<int>::build<T>() nests scope and template wrappers.
            while name_node is not None and name_node.type in _CPP_NAME_WRAPPERS:
                name_node = name_node.child_by_field_name("name")
            if name_node is not None and name_node.type in (
                "identifier", "property_identifier", "field_identifier", "simple_identifier"
            ):
                method_name = _ts_text(name_node, source)
                # C++ named casts parse as template calls. Still visit their arguments.
                if fn.type != "template_function" or method_name not in _CPP_NAMED_CASTS:
                    out.append(method_name)
                # For Go selector_expression, also record "receiver::method" so
                # who_calls() can match type-specific receiver calls.
                if fn.type == "selector_expression":
                    obj_node = fn.child_by_field_name("operand")
                    if obj_node and obj_node.type == "identifier":
                        receiver_type = _ts_text(obj_node, source)
                        if receiver_type and receiver_type[0].isupper():
                            out.append(f"{receiver_type}::{method_name}")
    elif node.type in ("method_invocation",          # Java
                       "member_call_expression",     # PHP: $obj->foo()
                       "scoped_call_expression",     # PHP: Foo::bar()
                       "function_call_expression"):  # PHP: foo()
        name_node = node.child_by_field_name("name") or node.child_by_field_name("function")
        if name_node is not None and name_node.type == "qualified_name":
            # PHP: `\Foo\bar()` / `Foo\bar()` — record the trailing `name`
            name_node = _php_last_name(name_node)
        if name_node and name_node.type in ("identifier", "name"):
            out.append(_ts_text(name_node, source))
    elif node.type == "invocation_expression":  # C#: Foo() / obj.Foo() / Foo<T>()
        fn = node.child_by_field_name("function")
        if fn is not None and fn.type == "conditional_access_expression":
            # grammar <0.25: `a?.Foo()` — the callee is the trailing member_binding_expression
            binding = fn.named_children[-1] if fn.named_children else None
            fn = binding if binding is not None and binding.type == "member_binding_expression" else None
        # grammar >=0.25 nests the invocation inside the conditional access, so `.Foo` is the callee itself
        if fn is not None and fn.type == "member_binding_expression":
            fn = fn.child_by_field_name("name")
        if fn is not None and fn.type == "member_access_expression":
            fn = fn.child_by_field_name("name")
        if fn is not None and fn.type == "generic_name":
            fn = next((c for c in fn.children if c.type == "identifier"), None)
        if fn is not None and fn.type == "identifier":
            out.append(_ts_text(fn, source))
    for child in node.children:
        if child.type not in skip_types:
            _ts_collect_calls(child, source, out, depth + 1, skip_types)


def _ts_decorators(parent_node, source: bytes) -> list[str]:
    """Extract decorator names from a decorated_definition parent node.

    In tree-sitter, decorators are siblings of the function/class under a
    `decorated_definition` wrapper, not children of the function node itself.
    Pass the `decorated_definition` node (or any node that may have decorator children).
    """
    decs: list[str] = []
    for child in parent_node.children:
        if child.type == "decorator":
            for sub in child.children:
                if sub.type != "@":
                    decs.append(_ts_text(sub, source).split("(")[0].strip())
                    break
    return decs


# COGNIREPO-203: plugin-registry / dynamic-dispatch heuristics (README.md:626).
# Annotation-only — these never fabricate CALLS edges, only flag a symbol as reachable
# via a mechanism the static call graph can't see (framework registration, subclass
# hooks), so who_calls callers can be cross-checked against dispatch:"dynamic" instead
# of trusting an empty/short static caller list at face value.
_DYNAMIC_DISPATCH_DECORATOR_TAILS = frozenset({"task", "shared_task"})  # celery-style


def _detect_dynamic_dispatch(name: str, decorators: list[str], calls: list[str]) -> bool:
    if name == "__init_subclass__":
        return True
    for dec in decorators:
        tail = dec.rsplit(".", 1)[-1]
        if tail in _DYNAMIC_DISPATCH_DECORATOR_TAILS:
            return True
    return "register" in calls


def _php_last_name(node):
    """Return the trailing `name` of a PHP `qualified_name` (`\\Ns\\E` → `E`)."""
    names = [c for c in node.named_children if c.type == "name"]
    return names[-1] if names else None


def _php_type_names(clause, source: bytes) -> list[str]:
    """Simple names listed in a PHP extends/implements/use clause.

    Namespaced names are reduced to their last segment so INHERITS edges resolve
    to the symbol by simple name.
    """
    out: list[str] = []
    for c in clause.named_children:
        if c.type == "qualified_name":
            c = _php_last_name(c)
        if c is not None and c.type == "name":
            out.append(_ts_text(c, source))
    return out


def _ts_bases(node, source: bytes) -> list[str]:
    """Extract base class names from a class tree-sitter node."""
    bases: list[str] = []
    # PHP: `class Foo extends Bar implements I, K { use T; }` — parent in base_clause,
    # interfaces in class_interface_clause, traits in a body-level use_declaration.
    for child in node.children:
        if child.type in ("base_clause", "class_interface_clause"):
            bases.extend(_php_type_names(child, source))
        elif child.type == "declaration_list":
            for member in child.named_children:
                if member.type == "use_declaration":
                    bases.extend(_php_type_names(member, source))
    # Python: argument_list child of class_definition
    arg_list = (
        node.child_by_field_name("superclasses")
        or node.child_by_field_name("bases")
        or node.child_by_field_name("superclass")  # Ruby: class Foo < Bar
    )
    if arg_list is None:
        # fallback: find argument_list or base_list child
        for child in node.children:
            if child.type in ("argument_list", "base_list", "type_list"):
                arg_list = child
                break
    if arg_list:
        for child in arg_list.children:
            if child.type in ("identifier", "type_identifier", "attribute",
                              "constant", "scope_resolution"):  # Ruby: Bar / Mod::Bar
                name = _ts_text(child, source)
                if child.type == "scope_resolution":
                    # Ruby `Auth::Base` → `Base`: call stubs resolve by simple name,
                    # mirroring the Python path's dotted-base normalisation.
                    name = name.rsplit("::", 1)[-1]
                if name not in ("object", "ABC", "Enum", "IntEnum", ",", "(", ")"):
                    bases.append(name)
    # Swift: `class Foo: Bar, Proto` — one inheritance_specifier child per parent
    for child in node.children:
        if child.type == "inheritance_specifier":
            parent = child.child_by_field_name("inherits_from")
            if parent:
                bases.append(_ts_text(parent, source))
        elif child.type == "delegation_specifiers":
            bases.extend(_kotlin_supertypes(child, source))
    return bases


def _kotlin_supertypes(specs, source: bytes) -> list[str]:
    """Simple names in a Kotlin `: Base(), Iface, Other by impl` supertype list.

    The type sits in a user_type directly, under constructor_invocation (`Base()`) or under
    explicit_delegation (`Iface by impl`). Qualified names (`a.b.Base`) are reduced to their
    last segment and type arguments dropped, so INHERITS edges resolve by simple name.
    """
    out: list[str] = []
    for spec in specs.named_children:
        node = spec.named_children[0] if spec.named_children else None
        if node is not None and node.type in ("constructor_invocation", "explicit_delegation"):
            node = node.named_children[0] if node.named_children else None
        if node is None or node.type != "user_type":
            continue
        idents = [c for c in node.named_children if c.type == "identifier"]
        if idents:
            out.append(_ts_text(idents[-1], source))
    return out


def _enclosing_type_name(node, source: bytes, lang: str) -> "str | None":
    """Name of the nearest enclosing class-like declaration, or None at top level."""
    lang_types = _TS_LANG_CLASS_TYPES.get(lang, frozenset())
    parent = node.parent
    while parent is not None:
        if parent.type in _TS_CLASS_TYPES or parent.type in lang_types:
            name = parent.child_by_field_name("name")
            if name is not None and not name.is_missing:
                return _ts_text(name, source)
        parent = parent.parent
    return None


def _owner_qualified(node, source: bytes, lang: str, name: str) -> str:
    """`Owner.name` for a member of a named type, else `name` unchanged."""
    owner = _enclosing_type_name(node, source, lang)
    return f"{owner}.{name}" if owner else name


def _function_symbol(name: str, node, calls: list[str], *, docstring: str = "",
                     decorators: "list[str] | None" = None, tags: "list[str] | None" = None,
                     dispatch: "str | None" = None, span: "tuple | None" = None) -> dict:
    """The FUNCTION symbol record every tree-sitter path emits. *span* is an optional
    (start_node, end_node) pair when the symbol covers only part of *node*."""
    first, last = span if span is not None else (node, node)
    return {
        "name": name,
        "type": "FUNCTION",
        "start_line": first.start_point[0] + 1,
        "end_line": last.end_point[0] + 1,
        "docstring": docstring,
        "decorators": decorators or [],
        "tags": tags or [],
        "calls": list(dict.fromkeys(calls)),
        "bases": [],
        "faiss_id": -1,
        "dispatch": dispatch,
    }


def _swift_property_symbols(node, source: bytes, lang: str) -> list[dict]:
    """FUNCTION symbols for Swift computed properties and properties with observers.

    `var x: Int { calc() }`, `get { … } set { … }` and `willSet { … } didSet { … }` become one
    symbol per property, named `Owner.x` (bare `x` at top level) and carrying the calls from
    every accessor — the same way a Python `@property` is a FUNCTION symbol. The owner prefix
    keeps ubiquitous names (SwiftUI's `body`, `description`) of different types in one file on
    separate `file::name` graph nodes. A multi-binding declaration (`var a: Int { … }, b: Int
    { … }`) lists its bindings as flat siblings, each `name` followed by its own accessors.
    Stored properties without accessors, and local computed variables inside a function body
    (whose calls already belong to that function), produce nothing.
    """
    if node.parent is not None and node.parent.type == "statements":
        return []
    bindings: list[tuple] = []  # (pattern node, [accessor nodes])
    for i, child in enumerate(node.children):
        field = node.field_name_for_child(i)
        if field == "name":
            bindings.append((child, []))
        elif bindings and (field == "computed_value" or child.type == "willset_didset_block"):
            bindings[-1][1].append(child)
    symbols: list[dict] = []
    for pattern, accessors in bindings:
        name_node = pattern.child_by_field_name("bound_identifier")
        if name_node is None or not accessors:
            continue
        calls: list[str] = []
        for accessor in accessors:
            _ts_collect_calls(accessor, source, calls)
        name = _owner_qualified(node, source, lang, _ts_text(name_node, source))
        symbols.append(_function_symbol(name, node, calls, tags=["property"],
                                        span=(pattern, accessors[-1])))
    return symbols


def _csharp_property_symbols(node, source: bytes, lang: str) -> list[dict]:
    """FUNCTION symbol for a C# property whose accessors have bodies.

    `int X { get { return Load(); } set { Store(value); } }`, `int X { get => Get(); }` and
    expression-bodied `int X => Calc();` become one symbol named `Owner.X`, carrying the calls
    from every accessor — the same way a Python `@property` is a FUNCTION symbol. The owner
    prefix matters: in the idiomatic `public Customer Customer { get … }` the bare name would
    share the CLASS `Customer`'s `file::name` node. Auto-properties (`{ get; set; }`) have no
    bodies and produce nothing; calls in an initialiser (`= Make();`) are not attributed, like
    field initialisers.
    """
    name_node = node.child_by_field_name("name")
    bodies = []
    value = node.child_by_field_name("value")
    if value is not None and value.type == "arrow_expression_clause":
        bodies.append(value)
    accessors = node.child_by_field_name("accessors")
    if accessors is not None:
        for acc in accessors.named_children:
            body = acc.child_by_field_name("body") if acc.type == "accessor_declaration" else None
            if body is not None:
                bodies.append(body)
    if name_node is None or not bodies:
        return []
    calls: list[str] = []
    for body in bodies:
        _ts_collect_calls(body, source, calls)
    name = _owner_qualified(node, source, lang, _ts_text(name_node, source))
    return [_function_symbol(name, node, calls, tags=["property"])]


def _kotlin_property_symbols(node, source: bytes, lang: str) -> list[dict]:
    """FUNCTION symbol for a Kotlin property whose getter or setter has a body (#522).

    `val total: Int get() = sum()` and `var name = "" set(value) { validate(value) }` become one
    symbol named `Owner.name` (bare `name` at top level), tagged `property` and carrying the
    calls from both accessors, as Swift computed properties and C# accessors do. Stored
    properties and bodiless accessors (`private set`) produce nothing, and calls in the
    initialiser (`= make()`) or a delegate (`by lazy { … }`) are not attributed, like field
    initialisers in the other languages.
    """
    decl = next((c for c in node.named_children if c.type == "variable_declaration"), None)
    name_node = next((c for c in decl.named_children if c.type == "identifier"), None) if decl else None
    bodies = [body for acc in node.named_children if acc.type in ("getter", "setter")
              for body in acc.named_children if body.type == "function_body"]
    if name_node is None or not bodies:
        return []
    calls: list[str] = []
    for body in bodies:
        _ts_collect_calls(body, source, calls)
    name = _owner_qualified(node, source, lang, _ts_text(name_node, source))
    return [_function_symbol(name, node, calls, tags=["property"])]


# lang → builder for `property_declaration` nodes that should become FUNCTION symbols
_PROPERTY_SYMBOL_BUILDERS = {
    "swift": _swift_property_symbols,
    "csharp": _csharp_property_symbols,
    "kotlin": _kotlin_property_symbols,
}


def _ts_cpp_error_function_declarator(node):
    """Return the first `function_declarator` inside an ERROR child before `body`."""
    body = node.child_by_field_name("body")
    for child in node.children:
        if body is not None and child.start_byte >= body.start_byte:
            break
        if child.type == "ERROR":
            for sub in child.named_children:
                if sub.type == "function_declarator":
                    return sub
    return None


def _ts_cpp_declarator_name(declarator, *, require_function: bool = True):
    """Unwrap a C++ declarator to its unqualified name node.

    When *require_function* is True, return None unless the declarator contains
    a `function_declarator` (preventing macro tokens or misparsed class names
    from being treated as function definitions).
    """
    seen_fn = False
    while declarator is not None and not declarator.is_missing:
        if declarator.type == "function_declarator":
            seen_fn = True
            declarator = declarator.child_by_field_name("declarator")
            continue
        if declarator.type in ("identifier", "field_identifier", "operator_name"):
            return declarator if (seen_fn or not require_function) else None
        if declarator.type in _CPP_NAME_WRAPPERS:
            declarator = declarator.child_by_field_name("name")
            continue
        err_fn = _ts_cpp_error_function_declarator(declarator)
        if err_fn is not None:
            declarator = err_fn
            continue
        if declarator.type in ("reference_declarator", "parenthesized_declarator"):
            # These grammar nodes wrap the declarator without a named field.
            declarator = next(
                (child for child in declarator.named_children if not child.is_extra),
                None,
            )
        else:
            declarator = declarator.child_by_field_name("declarator")
    return None


def _ts_cpp_preceding_missing_semi_name(node, source: bytes):
    """Recover the function name when a trailing macro splits a C++ signature
    into a declaration with a missing `;` followed by a macro `function_definition`."""
    if node.child_by_field_name("body") is None:
        return None
    if any(child.type == "field_initializer_list" for child in node.children):
        return None
    prev = node.prev_named_sibling
    while prev is not None and prev.type == "comment":
        prev = prev.prev_named_sibling
    if prev is None:
        return None
    if prev.type == "labeled_statement":
        prev = next(
            (child for child in reversed(prev.named_children) if child.type == "declaration"),
            None,
        )
    if prev is None or prev.type not in ("declaration", "field_declaration"):
        return None
    if not any(child.is_missing and child.type == ";" for child in prev.children):
        return None
    decl_type = prev.child_by_field_name("type")
    if decl_type is None or _ts_text(decl_type, source) == "explicit":
        return None
    return _ts_cpp_declarator_name(prev.child_by_field_name("declarator"))


def _ts_cpp_macro_class_name(node, source: bytes):
    """Recover the class name when leading annotation macros make tree-sitter-cpp
    parse `class MACRO Name ... { ... }` as a `function_definition`."""
    type_node = node.child_by_field_name("type")
    body = node.child_by_field_name("body")
    if (
        type_node is None
        or type_node.type != "class_specifier"
        or type_node.child_by_field_name("body") is not None
        or body is None
    ):
        return None
    # A real function returning `class Foo` (e.g. `class Foo make() {}`) has a
    # `function_declarator` in its declarator or header ERROR node.
    if _ts_cpp_error_function_declarator(node) is not None:
        return None
    if _ts_cpp_declarator_name(node.child_by_field_name("declarator")) is not None:
        return None

    # Walk header leaf tokens between `class MACRO` and `{`, skipping balanced
    # macro argument lists `(...)` and stopping at `<`, `final`, or `:`.
    leaves: list = []

    def _collect_leaves(cur) -> None:
        if cur.is_missing or cur.type == "comment":
            return
        if cur.end_byte <= type_node.end_byte or cur.start_byte >= body.start_byte:
            return
        if cur.child_count == 0:
            leaves.append(cur)
            return
        for child in cur.children:
            _collect_leaves(child)

    _collect_leaves(node)
    paren_depth = 0
    candidate = None
    for leaf in leaves:
        tok = _ts_text(leaf, source)
        if tok == "(":
            paren_depth += 1
            continue
        if tok == ")":
            paren_depth = max(0, paren_depth - 1)
            continue
        if paren_depth > 0:
            continue
        if tok in (":", "<", "final"):
            break
        if leaf.type in ("identifier", "type_identifier", "field_identifier"):
            candidate = leaf
    return candidate


def _ts_cpp_function_name(node, source: bytes):
    """Find the unqualified name in a C++ function definition's declarator."""
    if node.child_by_field_name("type") is None:
        # In particular, a constructor would otherwise share its class's graph ID;
        # only recover when preceded by a split header declaration missing `;`.
        return _ts_cpp_preceding_missing_semi_name(node, source)

    err_fn = _ts_cpp_error_function_declarator(node)
    if err_fn is not None:
        name = _ts_cpp_declarator_name(err_fn)
        if name is not None:
            return name

    name = _ts_cpp_declarator_name(node.child_by_field_name("declarator"))
    if name is not None:
        return name

    # Multiple trailing macros (e.g. `void g() MACRO1 MACRO2 {}`) parse as a
    # `function_definition` whose `type` and `declarator` are macro tokens
    # (no `function_declarator`), preceded by the real header with a missing `;`.
    return _ts_cpp_preceding_missing_semi_name(node, source)


def _ts_cpp_init_declarator_function(node, source: bytes):
    """Recover a C++ method parsed as a `declaration` with `init_declarator` +
    `initializer_list` (occurs right after `public:` inside a macro-annotated class)."""
    decl_type = node.child_by_field_name("type")
    if decl_type is None or _ts_text(decl_type, source) == "explicit":
        return None, None
    init_decl = node.child_by_field_name("declarator")
    if init_decl is None or init_decl.type != "init_declarator":
        return None, None
    value = init_decl.child_by_field_name("value")
    if value is None or value.type != "initializer_list":
        return None, None
    err_fn = _ts_cpp_error_function_declarator(node)
    name = _ts_cpp_declarator_name(err_fn) if err_fn is not None else None
    if name is None:
        name = _ts_cpp_declarator_name(init_decl.child_by_field_name("declarator"))
    return (name, value) if name is not None else (None, None)


def _ts_cpp_typedef_name(declarator):
    """The name a typedef declarator introduces, never a parameter name or an array bound."""
    while declarator is not None and not declarator.is_missing:
        if declarator.type == "type_identifier":
            return declarator
        inner = declarator.child_by_field_name("declarator")
        if inner is None and declarator.type in ("parenthesized_declarator", "attributed_declarator",
                                                 "pointer_declarator", "reference_declarator"):
            inner = next((c for c in declarator.named_children if c.type != "attribute_declaration"), None)
        declarator = inner
    return None


def _ts_class_names(node, source: bytes, lang: str):
    """Yield the names introduced by a class or type declaration."""
    if lang == "cpp":
        if node.type == "type_definition":
            # A single typedef can declare several names, e.g. typedef int A, *B.
            tag = node.child_by_field_name("type")
            tag_name = None
            if tag is not None and tag.child_by_field_name("body") is not None:
                tag_name = tag.child_by_field_name("name")
            own = _ts_text(tag_name, source) if tag_name is not None else None
            for declarator in node.children_by_field_name("declarator"):
                name = _ts_cpp_typedef_name(declarator)
                # `typedef struct Node {...} Node;` is one type: the struct already yields it
                if name is not None and _ts_text(name, source) != own:
                    yield _ts_text(name, source)
            return
        # Without a body these are a use, a forward declaration or an annotation macro, not a definition.
        if node.type in ("class_specifier", "struct_specifier", "enum_specifier") \
                and node.child_by_field_name("body") is None:
            return

    name = node.child_by_field_name("name")
    if name is not None and not name.is_missing:
        yield _ts_text(name, source)
    elif node.type == "companion_object":
        # Kotlin's implicit name for an unnamed companion object, qualified by its class
        yield _owner_qualified(node, source, lang, "Companion")


def _js_field_name(node, source: bytes, lang: str) -> str | None:
    """Qualify the field with its own class, even inside another class."""
    # The JavaScript grammar uses "property" and both TypeScript grammars use "name".
    field = node.child_by_field_name("property" if lang == "javascript" else "name")
    if field is None or field.is_missing or node.parent.type != "class_body":
        return None
    owner = node.parent.parent
    name = owner.child_by_field_name("name")
    if name is None and owner.parent.type == "variable_declarator":
        # const Button = class { ... }
        name = owner.parent.child_by_field_name("name")
    if name is None or name.is_missing:
        return None
    return f"{_ts_text(name, source)}.{_ts_text(field, source)}"


def _walk_ts(node, source: bytes, ext: str, out: list, _parent_decs: "list[str] | None" = None) -> None:
    """Walk a tree-sitter tree and append symbol dicts to *out*."""
    # `decorated_definition` wraps a decorator list + the actual function/class.
    # Collect decorators here and pass them down to the inner definition node.
    if node.type == "decorated_definition":
        decs = _ts_decorators(node, source)
        for child in node.children:
            if child.type not in ("decorator",):
                _walk_ts(child, source, ext, out, _parent_decs=decs)
        return

    lang = lang_name(ext)
    prop_builder = _PROPERTY_SYMBOL_BUILDERS.get(lang) if node.type == "property_declaration" else None
    if prop_builder is not None:
        out.extend(prop_builder(node, source, lang))
    elif node.type in _TS_FUNCTION_TYPES or node.type in _TS_LANG_FUNCTION_TYPES.get(lang, ()):
        is_cpp_definition = lang == "cpp" and node.type == "function_definition"
        macro_cls_node = _ts_cpp_macro_class_name(node, source) if is_cpp_definition else None
        if macro_cls_node is not None:
            cls_name = _ts_text(macro_cls_node, source)
            cls_decs = _parent_decs or []
            out.append({
                "name": cls_name,
                "type": "CLASS",
                "start_line": node.start_point[0] + 1,
                "end_line": node.end_point[0] + 1,
                "docstring": "",
                "decorators": cls_decs,
                "tags": [],
                "calls": [],
                "dispatch": "dynamic" if _detect_dynamic_dispatch(cls_name, cls_decs, []) else None,
                "bases": [],
                "faiss_id": -1,
            })
        else:
            name_node = (
                _ts_cpp_function_name(node, source)
                if is_cpp_definition
                else node.child_by_field_name("name")
            )
            if name_node is None and node.type in _KEYWORD_NAMED_FUNCTIONS:
                # Swift `deinit` / Kotlin `constructor` / `init` have no name field; use the
                # keyword token
                keyword = _KEYWORD_NAMED_FUNCTIONS[node.type]
                name_node = next((c for c in node.children if c.type == keyword), None)
            if name_node is not None and name_node.is_missing:
                # zero-width node inserted by error recovery (e.g. tree-sitter-kotlin on
                # constructs it can't parse) — never emit a symbol with an empty name
                name_node = None
            # arrow functions assigned to a variable: capture parent's name via caller
            if name_node is None and node.type == "arrow_function":
                for child in node.children:
                    _walk_ts(child, source, ext, out)
                return
            if name_node:
                calls: list[str] = []
                _ts_collect_calls(node, source, calls)
                fn_name = _ts_text(name_node, source)
                if node.type in ("constructor_declaration", "compact_constructor_declaration"):
                    fn_name = "constructor"  # C#/Java: its `name` is the type name (= the CLASS node id)
                elif node.type == "destructor_declaration":
                    fn_name = f"~{fn_name}"  # C# finalizer, named as declared: `~Svc`
                if node.type in _OWNER_QUALIFIED_FUNCTIONS:
                    fn_name = _owner_qualified(node, source, lang, fn_name)
                fn_decs = _parent_decs or []
                fn_calls = list(dict.fromkeys(calls))
                out.append(_function_symbol(
                    fn_name, node, fn_calls,
                    docstring=_ts_docstring(node, source, ext),
                    decorators=fn_decs,
                    dispatch="dynamic" if _detect_dynamic_dispatch(fn_name, fn_decs, fn_calls) else None,
                    # A leading annotation macro can start the C++ definition above its name.
                    span=(name_node, node) if is_cpp_definition else None,
                ))
    elif node.type in _TS_CLASS_TYPES or node.type in _TS_LANG_CLASS_TYPES.get(lang, ()):
        for cls_name in _ts_class_names(node, source, lang):
            if not cls_name:
                continue
            cls_decs = _parent_decs or []
            out.append({
                "name": cls_name,
                "type": "CLASS",
                "start_line": node.start_point[0] + 1,
                "end_line": node.end_point[0] + 1,
                "docstring": _ts_docstring(node, source, ext),
                "decorators": cls_decs,
                "tags": [],
                "calls": [],
                "dispatch": "dynamic" if _detect_dynamic_dispatch(cls_name, cls_decs, []) else None,
                "bases": _ts_bases(node, source),
                "faiss_id": -1,
            })
    elif lang == "cpp" and node.type == "declaration":
        name_node, init_body = _ts_cpp_init_declarator_function(node, source)
        if name_node is not None:
            calls = []
            _ts_collect_calls(init_body, source, calls)
            fn_name = _ts_text(name_node, source)
            fn_calls = list(dict.fromkeys(calls))
            out.append(_function_symbol(
                fn_name, node, fn_calls,
                dispatch="dynamic" if _detect_dynamic_dispatch(fn_name, [], fn_calls) else None,
                span=(name_node, init_body),
            ))
    elif node.type in ("public_field_definition", "field_definition") and lang in (
        "typescript", "tsx", "javascript"
    ):
        value = node.child_by_field_name("value")
        if value is not None and value.type in ("arrow_function", "function_expression"):
            name = _js_field_name(node, source, lang)
            if name:
                calls = []
                # Nested declarations own their calls. Inline callbacks still belong here.
                _ts_collect_calls(value, source, calls, skip_types=(
                    "function_declaration", "class_declaration", "class", "abstract_class_declaration",
                ))
                out.append(_function_symbol(name, node, calls))
                # Keep nested definitions, but skip the expression's own internal name.
                for child in value.named_children:
                    _walk_ts(child, source, ext, out)
                return
    # Variable assignment with arrow function: const foo = (x) => ...
    elif node.type in ("lexical_declaration", "variable_declaration"):
        for child in node.children:
            if child.type in ("variable_declarator",):
                vname = child.child_by_field_name("name")
                vval = child.child_by_field_name("value")
                if vname and vval and vval.type in ("arrow_function", "function_expression"):
                    calls: list[str] = []
                    _ts_collect_calls(vval, source, calls)
                    out.append({
                        "name": _ts_text(vname, source),
                        "type": "FUNCTION",
                        "start_line": node.start_point[0] + 1,
                        "end_line": node.end_point[0] + 1,
                        "docstring": "",
                        "decorators": [],
                        "tags": ["arrow"],
                        "calls": list(dict.fromkeys(calls)),
                        "bases": [],
                        "faiss_id": -1,
                    })
                    return  # don't recurse further — already captured
    for child in node.children:
        _walk_ts(child, source, ext, out)


def _extract_symbols_ts(tree, source: bytes, ext: str) -> list[dict]:
    """Extract symbols from a tree-sitter parse tree."""
    out: list[dict] = []
    _walk_ts(tree.root_node, source, ext, out)
    out.sort(key=lambda s: s["start_line"])
    return out


# ── import extraction (Python) ────────────────────────────────────────────────

# A cheap pre-filter, not a parser: one import statement, with its parenthesised or continued lines.
_PY_IMPORT_STATEMENT = re.compile(
    r"^[ \t]*(?:from|import)\b(?:\\\r?\n|[^\n(])*(?:\([^)]*\))?", re.MULTILINE
)


def _extract_imports_py(tree: ast.AST) -> list[dict]:
    """Extract top-level import statements from a Python AST.

    Returns list of dicts: {module, alias, line, relative}.
    relative=True means it's a relative import (from . import X).
    """
    imports: list[dict] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append({
                    "module": alias.name,
                    "alias": alias.asname or alias.name.split(".")[-1],
                    "line": node.lineno,
                    "relative": False,
                })
        elif isinstance(node, ast.ImportFrom):
            level_dots = "." * (node.level or 0)
            if node.module:
                imports.append({
                    "module": level_dots + node.module,
                    "alias": node.module.split(".")[-1],
                    "line": node.lineno,
                    "relative": (node.level or 0) > 0,
                    "names": [item.name for item in node.names if item.name != "*"],
                })
            elif node.level:
                # bare relative: `from . import X, Y` — emit one entry per name
                for alias in node.names:
                    imports.append({
                        "module": level_dots + alias.name,
                        "alias": alias.asname or alias.name,
                        "line": node.lineno,
                        "relative": True,
                    })
    return imports


def _matches_import_case(repo_root: str, candidate: str) -> bool:
    """Check directory names too: pkg/Tools/__init__.py may really be pkg/tools/."""
    directory = repo_root
    try:
        for part in Path(candidate).parts:
            if part not in os.listdir(directory):
                return False
            directory = os.path.join(directory, part)
    except OSError:
        return False  # Skip this candidate, not the rest of the file's imports.
    return True


def _resolve_import_to_file(
    module: str,
    current_file: str,
    repo_root: str,
    tracked_files: "set[str] | None" = None,
    skip_dirs: "frozenset[str] | None" = None,
    *,
    require_exact_case: bool = False,
) -> "str | None":
    """Attempt to resolve a Python import module name to a local file path.

    Returns a repo-relative path string, or None if not resolvable locally or
    if the resolved path sits under a skipped dependency directory (e.g.
    ``vendor/``, ``_vendor/``, ``third_party/``).
    """
    module_clean = module.lstrip(".")
    level = len(module) - len(module_clean)
    if not module:
        return None

    active_skip = _effective_skip_dirs(git_tracked=True) if skip_dirs is None else skip_dirs
    parts = module_clean.split(".") if module_clean else []
    # In the usual src layout, src is the import root, not a package.
    src_is_root = not os.path.isfile(os.path.join(repo_root, "src", "__init__.py"))
    if level:
        package = current_file.replace("\\", "/").split("/")[:-1]
        max_level = len(package)
        if src_is_root and package[:1] == ["src"]:
            max_level -= 1
        elif os.path.isfile(os.path.join(repo_root, "__init__.py")):
            max_level += 1  # the indexed root is itself a package
        if level > max_level:
            return None
        parts = package[:len(package) - level + 1] + parts
    candidates = ["/".join([*parts, "__init__.py"])]
    if module_clean:  # only dots name the package itself, which is always a directory
        candidates.insert(0, "/".join(parts) + ".py")
    if not level and src_is_root:
        candidates += [f"src/{candidate}" for candidate in candidates]
    for candidate in candidates:
        norm_candidate = candidate.replace("\\", "/")
        if not _filter_skip_dirs({norm_candidate}, active_skip):
            continue
        abs_path = os.path.join(repo_root, candidate)
        if os.path.isfile(abs_path):
            if require_exact_case and not _matches_import_case(repo_root, candidate):
                continue
            if tracked_files is None or candidate in tracked_files:
                return candidate
    return None


# ── import extraction (Go) ─────────────────────────────────────────────────────

_GO_MODULE_CACHE: "dict[str, str | None]" = {}


def _go_module_name(repo_root: str) -> "str | None":
    """Read the `module <path>` line from go.mod at the repo root (cached per root)."""
    if repo_root in _GO_MODULE_CACHE:
        return _GO_MODULE_CACHE[repo_root]
    mod_name = None
    try:
        with open(os.path.join(repo_root, "go.mod"), encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("module "):
                    mod_name = line[len("module "):].strip()
                    break
    except OSError:
        pass
    _GO_MODULE_CACHE[repo_root] = mod_name
    return mod_name


def _extract_imports_go(tree, source: bytes) -> list[dict]:
    """Extract import_spec paths from a Go tree-sitter tree.

    Returns list of dicts: {module, alias, line}. module is the raw import path
    (e.g. "github.com/foo/bar/pkg/util"); alias is the local package name/alias.
    """
    imports: list[dict] = []

    def _walk(node) -> None:
        if node.type == "import_spec":
            path_node = node.child_by_field_name("path")
            if path_node:
                raw = _ts_text(path_node, source).strip('"')
                name_node = node.child_by_field_name("name")
                alias = _ts_text(name_node, source) if name_node else raw.rsplit("/", 1)[-1]
                imports.append({"module": raw, "alias": alias, "line": node.start_point[0] + 1})
            return  # import_spec has no nested import_specs
        for child in node.children:
            _walk(child)

    _walk(tree.root_node)
    return imports


def _resolve_go_import_to_file(module: str, repo_root: str) -> "str | None":
    """Resolve a Go import path to a representative local .go file.

    Go packages are directories, not files — CogniRepo's IMPORTS edges are FILE→FILE,
    so this picks the first non-test .go file (sorted) in the resolved package
    directory as a stand-in for "this file imports that package". Only resolves
    imports that belong to this repo's own module (per go.mod); stdlib/third-party
    imports return None (nothing to link to locally), matching the Python resolver's
    best-effort, local-only behaviour.
    """
    mod_name = _go_module_name(repo_root)
    if not mod_name or not (module == mod_name or module.startswith(mod_name + "/")):
        return None
    rel_dir = module[len(mod_name):].lstrip("/")
    abs_dir = os.path.join(repo_root, rel_dir) if rel_dir else repo_root
    if not os.path.isdir(abs_dir):
        return None
    try:
        go_files = sorted(
            f for f in os.listdir(abs_dir)
            if f.endswith(".go") and not f.endswith("_test.go")
        )
    except OSError:
        return None
    if not go_files:
        return None
    candidate = os.path.join(rel_dir, go_files[0]) if rel_dir else go_files[0]
    return candidate.replace(os.sep, "/")


# ── stdlib-ast extraction (Python fallback) ───────────────────────────────────

def _extract_decorators(node: ast.AST) -> list[str]:
    """Extract decorator text from a function/class node."""
    decorators: list[str] = []
    for dec in getattr(node, "decorator_list", []):
        try:
            if hasattr(ast, "unparse"):
                decorators.append(ast.unparse(dec))
            elif isinstance(dec, ast.Call):
                func_part = ""
                if isinstance(dec.func, ast.Attribute):
                    func_part = dec.func.attr
                elif isinstance(dec.func, ast.Name):
                    func_part = dec.func.id
                arg_part = ""
                if dec.args:
                    a = dec.args[0]
                    if isinstance(a, ast.Constant):
                        arg_part = repr(a.value)
                decorators.append(f"{func_part}({arg_part})" if arg_part else func_part)
            elif isinstance(dec, ast.Attribute):
                decorators.append(dec.attr)
            elif isinstance(dec, ast.Name):
                decorators.append(dec.id)
        except Exception:  # pylint: disable=broad-except
            pass
    return decorators


def _extract_calls(node: ast.AST) -> list[str]:
    """Extract called function names from a node."""
    calls: list[str] = []
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            func = child.func
            if isinstance(func, ast.Name):
                calls.append(func.id)
            elif isinstance(func, ast.Attribute):
                calls.append(func.attr)
    return list(dict.fromkeys(calls))


def _dynamic_dispatch_tags(node: ast.AST) -> list[str]:
    """
    Detect dynamic registration patterns:
    scheduler.add_job(fn_name, ...) → extract fn_name as a dynamic caller edge.
    Returns list of function names registered dynamically.
    """
    _DISPATCHER_NAMES = frozenset({
        "add_job", "add_task", "connect", "register", "on", "handler",
        "task", "route", "signal_connect", "subscribe", "listen",
    })
    registered: list[str] = []
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        # Check if the call is a known dispatcher
        func = child.func
        func_name = ""
        if isinstance(func, ast.Attribute):
            func_name = func.attr
        elif isinstance(func, ast.Name):
            func_name = func.id
        if func_name not in _DISPATCHER_NAMES:
            continue
        # Extract first positional argument if it's a Name (function reference)
        for arg in child.args:
            if isinstance(arg, ast.Name):
                registered.append(arg.id)
            elif isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                registered.append(arg.value)
    return list(dict.fromkeys(registered))


def _extract_symbols_py(tree: ast.AST, _file_path: str) -> list[dict]:
    """
    Walk a Python stdlib AST and collect:
    - FunctionDef / AsyncFunctionDef (including dunders, properties)
    - ClassDef
    - Module/class-level assignments → CONSTANT / VARIABLE
    - Annotated assignments → TYPED_FIELD
    - Lambda assignments → LAMBDA

    Used when tree-sitter-python is not installed.
    """
    symbols: list[dict] = []

    # ── 1. functions and classes ───────────────────────────────────────────────
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            sym_type = "FUNCTION"
            decorators = _extract_decorators(node)

            # Tag special function variants
            tags: list[str] = []
            for dec in decorators:
                if dec in ("property", "property.setter", "property.deleter"):
                    tags.append("property")
                elif dec == "staticmethod":
                    tags.append("staticmethod")
                elif dec == "classmethod":
                    tags.append("classmethod")
            if node.name.startswith("__") and node.name.endswith("__"):
                tags.append("dunder")

            docstring = ast.get_docstring(node) or ""
            end_line = getattr(node, "end_lineno", node.lineno)
            calls = _extract_calls(node)

            # Dynamic dispatch detection: find functions registered via add_job etc.
            dyn_targets = _dynamic_dispatch_tags(node)

            symbols.append({
                "name": node.name,
                "type": sym_type,
                "start_line": node.lineno,
                "end_line": end_line,
                "docstring": docstring[:300],
                "calls": calls,
                "decorators": decorators,
                "tags": tags,
                "dynamic_registers": dyn_targets,
                "faiss_id": -1,
                "dispatch": "dynamic" if _detect_dynamic_dispatch(node.name, decorators, calls) else None,
            })

        elif isinstance(node, ast.ClassDef):
            docstring = ast.get_docstring(node) or ""
            end_line = getattr(node, "end_lineno", node.lineno)
            # Extract base class names for INHERITS edges
            bases: list[str] = []
            for base in node.bases:
                if isinstance(base, ast.Name):
                    bases.append(base.id)
                elif isinstance(base, ast.Attribute):
                    bases.append(base.attr)
            symbols.append({
                "name": node.name,
                "type": "CLASS",
                "start_line": node.lineno,
                "end_line": end_line,
                "docstring": docstring[:300],
                "calls": [],
                "decorators": _extract_decorators(node),
                "tags": [],
                "dynamic_registers": [],
                "bases": bases,
                "faiss_id": -1,
                "dispatch": "dynamic" if _detect_dynamic_dispatch(node.name, _extract_decorators(node), []) else None,
            })

    # ── 2. module / class-level assignments → CONSTANT / VARIABLE ────────────
    # We only want top-level and class-body assignments, not local variables
    def _collect_assignments(body_nodes: list) -> None:
        for node in body_nodes:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        name = target.id
                        # Skip private double-underscore vars and temp names
                        if name.startswith("__") and name.endswith("__"):
                            continue
                        sym_type = "CONSTANT" if name.isupper() else "VARIABLE"
                        # Try to extract value as string
                        val_str = ""
                        try:
                            if hasattr(ast, "unparse"):
                                val_str = ast.unparse(node.value)[:80]
                        except Exception:  # pylint: disable=broad-except
                            pass
                        symbols.append({
                            "name": name,
                            "type": sym_type,
                            "start_line": node.lineno,
                            "end_line": getattr(node, "end_lineno", node.lineno),
                            "docstring": val_str,
                            "calls": [],
                            "decorators": [],
                            "tags": [],
                            "dynamic_registers": [],
                            "faiss_id": -1,
                        })
                    # Lambda assignments: x = lambda ...:
                    if (len(node.targets) == 1 and
                            isinstance(node.targets[0], ast.Name) and
                            isinstance(node.value, ast.Lambda)):
                        lname = node.targets[0].id
                        symbols.append({
                            "name": lname,
                            "type": "LAMBDA",
                            "start_line": node.lineno,
                            "end_line": getattr(node, "end_lineno", node.lineno),
                            "docstring": "",
                            "calls": _extract_calls(node.value),
                            "decorators": [],
                            "tags": ["lambda"],
                            "dynamic_registers": [],
                            "faiss_id": -1,
                        })

            elif isinstance(node, ast.AnnAssign):
                # Typed class fields: name: Type = value
                if isinstance(node.target, ast.Name):
                    name = node.target.id
                    ann_str = ""
                    try:
                        if hasattr(ast, "unparse"):
                            ann_str = ast.unparse(node.annotation)[:60]
                    except Exception:  # pylint: disable=broad-except
                        pass
                    symbols.append({
                        "name": name,
                        "type": "TYPED_FIELD",
                        "start_line": node.lineno,
                        "end_line": getattr(node, "end_lineno", node.lineno),
                        "docstring": f"type: {ann_str}",
                        "calls": [],
                        "decorators": [],
                        "tags": ["typed_field"],
                        "dynamic_registers": [],
                        "faiss_id": -1,
                    })

            elif isinstance(node, ast.ClassDef):
                # Recurse into class body for class-level assignments
                _collect_assignments(node.body)

    _collect_assignments(getattr(tree, "body", []))

    # Deduplicate by (name, start_line): prefer LAMBDA > CONSTANT/VARIABLE
    # (the lambda block runs after the assignment block on the same node,
    # so the CONSTANT/VARIABLE entry is added first — we must overwrite it).
    dedup_map: dict[tuple, dict] = {}
    _TYPE_PRIO = {"LAMBDA": 2, "TYPED_FIELD": 1}
    for sym in symbols:
        key = (sym["name"], sym["start_line"])
        existing = dedup_map.get(key)
        if existing is None or _TYPE_PRIO.get(sym["type"], 0) > _TYPE_PRIO.get(existing["type"], 0):
            dedup_map[key] = sym
    deduped = list(dedup_map.values())

    deduped.sort(key=lambda s: s["start_line"])
    return deduped


# ── main indexer class ────────────────────────────────────────────────────────

def _find_entry_points(tracked: "set[str]") -> "list[str]":
    """Return likely entry-point files from the tracked set, ordered by priority.

    Supports Python, Go, Rust, JS/TS, Java, and Ruby conventions.
    For Go repos (Kubernetes-style): cmd/*/main.go are the canonical entry points.
    """
    found: list[str] = []
    seen: set[str] = set()

    def _add(f: str) -> None:
        if f not in seen:
            seen.add(f)
            found.append(f)

    # ── priority name matches (any depth) ─────────────────────────────────────
    _PRIORITY_NAMES = {
        # Python
        "__main__.py", "main.py", "app.py", "manage.py",
        "run.py", "server.py", "cli.py", "start.py", "wsgi.py", "asgi.py",
        # Go — prefer cmd/*/main.go pattern; also bare main.go
        "main.go",
        # Rust
        "main.rs",
        # JS / TS
        "index.js", "index.ts", "index.mjs", "server.js", "server.ts",
        "app.js", "app.ts", "main.js", "main.ts",
        # Java
        "Main.java", "Application.java", "App.java",
        # Ruby
        "main.rb", "app.rb", "config.ru",
    }
    for f in sorted(tracked):
        if Path(f).name in _PRIORITY_NAMES:
            _add(f)

    # ── Go: prefer cmd/*/main.go (Kubernetes / multi-binary pattern) ──────────
    cmd_mains = sorted(f for f in tracked if _re_tok.search(r"^cmd/[^/]+/main\.go$", f))
    for f in cmd_mains:
        _add(f)

    # ── Python fallback: top-level .py files ──────────────────────────────────
    if not found:
        for f in sorted(tracked):
            if "/" not in f and f.endswith(".py"):
                _add(f)

    # ── JS/TS fallback: package.json main/bin resolution ──────────────────────
    if not found:
        for f in sorted(tracked):
            if Path(f).name == "package.json":
                try:
                    import json as _json  # pylint: disable=import-outside-toplevel
                    data = _json.loads(Path(f).read_text(errors="ignore"))
                    main_rel = data.get("main") or data.get("bin")
                    if isinstance(main_rel, str) and main_rel in tracked:
                        _add(main_rel)
                except Exception:  # pylint: disable=broad-except
                    pass

    return found


def _expand_from_entry_points(
    entry_points: "list[str]",
    tracked: "set[str]",
    repo_root: str,
) -> "dict[str, float]":
    """BFS from entry points following Python imports within the tracked file set.

    Returns a dict mapping rel_path → index_weight:
      - 1.0  : entry points and files reachable within 1 hop
      - 0.75 : reachable at hop 2
      - 0.5  : reachable at hop 3+ (diminishing returns; still core dependency)

    Non-Python files in the tracked set are not BFS-reachable via imports;
    callers assign them a separate weight (typically 0.5).
    """
    import ast as _ast  # local to avoid polluting module namespace

    # Map: dotted-module-path → rel_file_path for all tracked .py files
    py_files = {f for f in tracked if f.endswith(".py")}
    module_map: "dict[str, str]" = {}
    for f in py_files:
        parts = Path(f).with_suffix("").parts
        module_map[".".join(parts)] = f
        if parts and parts[-1] == "__init__":
            module_map[".".join(parts[:-1])] = f

    def _resolve(module: str, current_file: str) -> "list[str]":
        candidates = []
        if module in module_map:
            candidates.append(module_map[module])
        for key, val in module_map.items():
            if key == module or key.startswith(module + "."):
                if val not in candidates:
                    candidates.append(val)
                break
        return candidates

    def _hop_weight(hop: int) -> float:
        if hop <= 1:
            return 1.0
        if hop == 2:
            return 0.75
        return 0.5

    # BFS with hop tracking — queue items are (rel_path, hop_depth)
    weights: "dict[str, float]" = {}
    for ep in entry_points:
        weights[ep] = 1.0
    from collections import deque as _deque  # pylint: disable=import-outside-toplevel
    queue: "_deque[tuple[str, int]]" = _deque([(ep, 0) for ep in entry_points])

    while queue:
        current, hop = queue.popleft()
        abs_path = os.path.join(repo_root, current)
        if not os.path.isfile(abs_path):
            continue
        try:
            source = Path(abs_path).read_bytes()
            tree = _ast.parse(source.decode("utf-8", errors="ignore"), filename=abs_path)
        except Exception:  # pylint: disable=broad-except
            continue

        next_hop = hop + 1
        next_weight = _hop_weight(next_hop)

        for node in _ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, _ast.Import):
                for alias in node.names:
                    targets.extend(_resolve(alias.name, current))
            elif isinstance(node, _ast.ImportFrom):
                mod = node.module or ""
                level = node.level or 0
                if level == 0 and mod:
                    targets.extend(_resolve(mod, current))
                elif level > 0:
                    # relative import: `from . import X` or `from .pkg import Y`
                    pkg_parts = Path(current).parent.parts
                    back = max(0, level - 1)
                    base_parts = pkg_parts[:len(pkg_parts) - back] if back < len(pkg_parts) else ()
                    if mod:
                        full = ".".join((*base_parts, mod))
                        targets.extend(_resolve(full, current))
                    else:
                        # bare `from . import X, Y` — resolve each name
                        for alias in node.names:
                            full = ".".join((*base_parts, alias.name))
                            targets.extend(_resolve(full, current))

            for target in targets:
                existing_w = weights.get(target, -1.0)
                if next_weight > existing_w:
                    weights[target] = next_weight
                    queue.append((target, next_hop))

    return weights


def _git_tracked_files(repo_root: str) -> "set[str] | None":
    try:
        proc = subprocess.run(
            ["git", "-C", repo_root, "ls-files", "--recurse-submodules", "-z"],
            capture_output=True, timeout=15,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    out = proc.stdout.decode("utf-8", "surrogateescape")
    paths = {entry for entry in out.split("\0") if entry}
    return paths if paths else None


def _filter_skip_dirs(paths: "set[str]", skip_dirs: "frozenset[str]") -> "set[str]":
    """Drop git-tracked paths that sit under any directory named in *skip_dirs*.

    Mirrors the non-git ``os.walk`` pruning (directory components only, never the
    filename), so a tracked ``vendor/x.py`` is skipped exactly like an untracked one.
    Opt back in per directory name with ``indexing.unskip_dirs`` in config.json.
    """
    return {p for p in paths if not any(part in skip_dirs for part in p.split("/")[:-1])}


class ASTIndexer:
    """
    Index a multi-language repo: extract symbols → embed → FAISS + reverse index.

    Supported languages depend on installed grammar packages
    (pip install cognirepo[languages]).  Python is always supported via
    the stdlib-ast fallback even without the tree-sitter-python grammar.
    """

    def __init__(
        self,
        graph: KnowledgeGraph,
        *,
        progress_factory: Callable[[str, str, int], Any] | None = None,
    ) -> None:
        self.graph = graph
        # Interface-layer callback (interface.tools.bg_progress.TaskProgress) for
        # Tier-2 indexing progress, injected by callers to keep this module free
        # of upward `intelligence → interface` imports — see COGNIREPO-105.
        self._progress_factory = progress_factory
        self._model = None  # lazy: loaded only when embedding is actually performed
        self.faiss_index: faiss.Index | None = None
        self.faiss_meta: list[dict] = []
        self.index_data: dict = {
            "version": 2,
            "indexed_at": _now(),
            "repo_root": "",
            "files": {},
            "reverse_index": {},
            "word_reverse_index": {},
            "faiss_index_file": _ast_faiss_file(),
            "total_symbols": 0,
        }
        self._loaded = False
        # (mtime_ns, size) of ast_index.json as of the last load()/save().
        # None means "never synced with disk". See reload_if_changed().
        self._disk_stamp: tuple[int, int] | None = None
        # Absolute path this instance is synced against. get_path() is
        # ContextVar-scoped (_CTX_DIR), so the same call inside a
        # `_repo_ctx(other_repo)` block resolves to a different repo's index —
        # recording it lets reload_if_changed() refuse a cross-repo reload.
        self._disk_path: str | None = None
        # Files whose record THIS instance changed since it last synced with disk
        # ("set" = indexed/updated, "del" = removed). save() uses it to rebase onto a
        # newer on-disk index instead of overwriting it (COGNIREPO-139).
        self._dirty_files: dict[str, str] = {}

    # ── disk freshness ────────────────────────────────────────────────────────

    @staticmethod
    def _stat_stamp(path: str) -> tuple[int, int] | None:
        """Return (mtime_ns, size) for *path*, or None if it does not exist."""
        try:
            st = os.stat(path)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def reload_if_changed(self) -> bool:
        """Re-read the index from disk when another process has rewritten it.

        Long-lived readers — chiefly the MCP server, which holds ASTIndexer as
        a module-level singleton for the life of the process — otherwise serve
        whatever was on disk at startup forever. The watcher runs in a separate
        process, so its in-process ``lookup_symbol.cache_clear()`` calls never
        reach the server: after a rename or a symbol deletion the server kept
        answering from the pre-edit reverse_index while ``graph_stats`` read the
        file mtime directly and reported ``index_age_minutes: 0``, certifying
        the stale answer as fresh. See COGNIREPO-D-A.

        Returns True if a reload actually happened. Cheap when nothing changed:
        one os.stat() against ast_index.json.
        """
        if not self._loaded:
            return False
        path = _ast_index_file()
        if self._disk_path is not None and path != self._disk_path:
            # Called while a _repo_ctx() has repointed get_path() at another
            # repo. Reloading here would silently swap this instance's contents
            # for a different repository's index.
            log.debug(
                "reload_if_changed: path context changed (%s != %s) — skipping",
                path, self._disk_path,
            )
            return False
        current = self._stat_stamp(path)
        if current == self._disk_stamp:
            return False
        log.debug(
            "ast_index.json changed on disk (%s -> %s) — reloading",
            self._disk_stamp, current,
        )
        if self._dirty():
            # Unsaved local edits: a plain load() would discard them. Rebase them onto the new
            # on-disk state instead (they are written out by the next save()).
            with _store_lock_or_null():
                self._rebase_onto_disk_locked()
        else:
            self.load()
        # lru_cache lives on the class, so this clears entries for every
        # instance — required, since the cached lists are pre-reload paths.
        type(self).lookup_symbol.cache_clear()
        type(self).lookup_word.cache_clear()
        return True

    # ── embedding model (lazy) ────────────────────────────────────────────────

    @property
    def model(self):
        if self._model is None:
            self._model = get_model()
        return self._model

    @model.setter
    def model(self, value):
        self._model = value

    # ── FAISS lifecycle ───────────────────────────────────────────────────────

    def _ensure_faiss(self) -> None:
        if self.faiss_index is None:
            inner = faiss.IndexFlatL2(384)
            self.faiss_index = faiss.IndexIDMap2(inner)

    # ── parsing dispatch ──────────────────────────────────────────────────────

    def _parse_file(self, abs_path: str, ext: str) -> list[dict]:
        """
        Parse one file and return raw symbol dicts.

        Strategy:
          1. Try tree-sitter (if grammar available for this extension).
          2. Fall back to stdlib ast for Python files.
          3. Return [] for anything else.
        """
        source = Path(abs_path).read_bytes()
        lang = _get_language(ext)

        if lang is not None:
            try:
                from tree_sitter import Parser  # pylint: disable=import-outside-toplevel
                parser = Parser(lang)
                tree = parser.parse(source)
                if tree.root_node.has_error:
                    # error recovery can silently drop declarations (e.g. tree-sitter-kotlin on
                    # enum entries with bodies), so a half-parsed file is otherwise invisible
                    log.debug("[parse-errors] %s: grammar reported errors; symbols may be missing",
                              abs_path)
                ts_symbols = _extract_symbols_ts(tree, source, ext)
                if ext != ".py":
                    return ts_symbols
                # For Python: merge tree-sitter (FUNCTION/CLASS) with stdlib-ast
                # (CONSTANT/VARIABLE/TYPED_FIELD/LAMBDA) — each covers what the
                # other misses.
                try:
                    import warnings as _w  # pylint: disable=import-outside-toplevel
                    with _w.catch_warnings():
                        _w.simplefilter("ignore", SyntaxWarning)
                        tree_py = ast.parse(
                            source.decode("utf-8", errors="ignore"),
                            filename=abs_path,
                        )
                    py_symbols = _extract_symbols_py(tree_py, abs_path)
                except SyntaxError:
                    py_symbols = []
                # Keep tree-sitter FUNCTION/CLASS (richer call data);
                # add stdlib-ast symbols that tree-sitter never emits.
                ts_types = {"FUNCTION", "CLASS"}
                ts_names_lines: set[tuple] = {
                    (s["name"], s["start_line"]) for s in ts_symbols
                }
                extras = [
                    s for s in py_symbols
                    if s["type"] not in ts_types
                    and (s["name"], s["start_line"]) not in ts_names_lines
                ]
                return ts_symbols + extras
            except Exception as exc:  # pylint: disable=broad-except
                log.debug("tree-sitter parse failed for %s: %s", abs_path, exc)
                if ext != ".py":
                    return []
                # fall through to stdlib ast for Python

        if ext == ".py":
            try:
                import warnings as _w  # pylint: disable=import-outside-toplevel
                with _w.catch_warnings():
                    _w.simplefilter("ignore", SyntaxWarning)
                    tree_py = ast.parse(
                        source.decode("utf-8", errors="ignore"),
                        filename=abs_path,
                    )
                return _extract_symbols_py(tree_py, abs_path)
            except SyntaxError:
                return []

        return []

    # ── public API ────────────────────────────────────────────────────────────

    def _batch_embed_pending(self, batch_size: int | None = None) -> None:
        """Embed the deferred texts and add them to FAISS, a window at a time.

        Texts go to the model in small bounded batches (``embedding.batch_size``, see
        :func:`data.memory.embeddings.embed_many`) because fastembed's own default of 256 peaked at ~5 GB on a
        10k-symbol repo (#98/#105). Each window's vectors are added to FAISS before the next window starts, so if
        embedding stops part-way (circuit breaker open, model error) the work already done is kept, the remaining
        symbols keep ``faiss_id == -1`` exactly as with ``--no-embed``, and they stay in ``_pending_embeds`` for a
        later flush to retry.
        """
        pending = getattr(self, "_pending_embeds", [])
        if not pending:
            return
        from data.memory.embeddings import embed_batch_size, embed_many  # pylint: disable=import-outside-toplevel
        size = batch_size or embed_batch_size()
        total = len(pending)
        print(f"  Embedding {total:,} texts in batches of {size}…")
        window = max(size, 512)
        done = 0
        try:
            from tqdm import tqdm  # pylint: disable=import-outside-toplevel
            with tqdm(total=total, desc="Embedding", unit="vec", dynamic_ncols=True) as bar:
                while self._pending_embeds:
                    chunk = self._pending_embeds[:window]
                    vecs = embed_many(self.model, [p[0] for p in chunk], batch_size=size, progress=bar.update)
                    for vec, (_, meta, sym) in zip(vecs, chunk):
                        faiss_id = len(self.faiss_meta)
                        self.faiss_index.add_with_ids(
                            np.array([vec], dtype="float32"),
                            np.array([faiss_id], dtype=np.int64),
                        )
                        self.faiss_meta.append(meta)
                        if sym is not None:
                            sym["faiss_id"] = faiss_id
                    del self._pending_embeds[:len(chunk)]
                    done += len(chunk)
        except Exception as exc:  # pylint: disable=broad-except
            log.warning("Batch encode failed (%s) — %d of %d symbols embedded", exc, done, total)
            print(f"  ⚠  Embedding stopped after {done:,} of {total:,} symbols ({type(exc).__name__}: {str(exc)[:120]}). "
                  "The rest were indexed without vectors (symbol lookup and the graph are complete); re-run "
                  "`cognirepo index-repo .` once memory is free to embed them.")

    def index_repo(
        self,
        repo_root: str,
        embed: bool = True,
        skip_graph: bool | None = None,
        tier: "int | str | None" = None,
    ) -> dict:
        """Index *repo_root*, journaling graph mutations to disk as they happen.

        Thin wrapper over :meth:`_index_repo_impl` (see there for parameters). With
        ``indexing.graph_journal`` on (default) graph mutations are flushed to
        ``graph.journal`` every N files / T seconds so an interrupted run — or a failed
        final ``kg.save()`` — loses at most the last unflushed segment (COGNIREPO-109).
        """
        journaling = False
        enabled, flush_ops, flush_secs, wait = _journal_settings()
        if enabled:
            try:
                self.graph.begin_journal(flush_ops, flush_secs, wait=wait)
                journaling = True
            except JournalBusy:
                raise  # another indexer owns the graph: refuse, don't race it (#137)
            except Exception as exc:  # pylint: disable=broad-except
                log.debug("graph journal disabled for this run: %s", exc)
        try:
            # Once the journal is held (a refused run must change nothing) and before
            # anything records this repo as repo_root: a store copied from another repo
            # loses that repo's code graph and Tier 2 queue on every full-index path (#558).
            drop_foreign_code_graph(self.graph, repo_root, persist=not journaling)
            return self._index_repo_impl(repo_root, embed, skip_graph, tier)
        finally:
            if journaling:
                try:
                    self.graph.end_journal()
                except Exception as exc:  # pylint: disable=broad-except
                    log.warning("graph journal final flush failed: %s", exc)

    def _index_repo_impl(
        self,
        repo_root: str,
        embed: bool = True,
        skip_graph: bool | None = None,
        tier: "int | str | None" = None,
    ) -> dict:
        """
        Walk *repo_root*, index every supported file (skipping _SKIP_DIRS),
        build the reverse index, and save everything to disk.
        Returns a summary dict with per-language file counts.

        Parameters
        ----------
        embed : If False, skip FAISS embedding (AST/symbol index + graph only).
                Faster for CI or when only symbol lookup is needed.
        skip_graph : If True, skip knowledge-graph node/edge building entirely.
                     Defaults to auto (True when source files > _AUTO_SKIP_GRAPH_THRESHOLD).
                     Prevents OOM on very large repos (e.g. kubernetes at 23k files → 2.9 GB).
        tier : Tiered indexing for large repos (>_LARGE_REPO_TIER_THRESHOLD files):
               None  → auto: Tier 1 for large repos, full index for small repos.
               1     → Tier 1 only: index w≥0.75 files (fast, ~5 min for large repos).
               2     → Tier 2 only: index w<0.75 files from pending_tier2.json queue.
               "all" → index everything regardless of size (current small-repo behaviour).
        """
        self._embed_enabled = embed  # pylint: disable=attribute-defined-outside-init
        # Batch mode: defer all model.encode() calls; flush once at the end
        # for a 20-50x speedup on large repos.
        self._batch_mode = embed  # pylint: disable=attribute-defined-outside-init
        self._pending_embeds: list = []  # pylint: disable=attribute-defined-outside-init
        self._skip_graph: bool = False  # pylint: disable=attribute-defined-outside-init
        self._graph_weight_min: float = 0.0  # pylint: disable=attribute-defined-outside-init
        self._ensure_faiss()
        repo_root = os.path.abspath(repo_root)
        self.index_data["repo_root"] = repo_root
        self.index_data["indexed_at"] = _now()
        # `indexed_at` is refreshed by every save() (including the watcher's
        # incremental path); `full_indexed_at` marks only a complete
        # index_repo() sweep, so agents can still tell "everything was
        # rebuilt" from "one file was touched". See COGNIREPO-D14.
        self.index_data["full_indexed_at"] = self.index_data["indexed_at"]

        skip_dirs = _effective_skip_dirs()

        # ── git-first + entry-point file discovery ──────────────────────────────
        _git_root = os.path.join(repo_root, ".git")
        _tracked: "set[str] | None" = None
        # file_weights: rel_path → index weight (1.0 direct, 0.75 hop-2, 0.5 indirect)
        _file_weights: "dict[str, float]" = {}
        if os.path.exists(_git_root):
            _tracked = _git_tracked_files(repo_root)
            if _tracked is not None:
                # git ls-files returns vendored/generated files too; re-apply the
                # dependency-dir rule (COG-28 / #308); only dependency dirs, see COG-132.
                _tracked = _filter_skip_dirs(_tracked, _effective_skip_dirs(git_tracked=True))
                _entries = _find_entry_points(_tracked)
                if _entries:
                    _bfs_weights = _expand_from_entry_points(_entries, _tracked, repo_root)
                    _non_py = {f for f in _tracked if not f.endswith(".py")}
                    # Non-Python files: git-tracked but not import-reachable → weight 0.5
                    _file_weights = {**{f: 0.5 for f in _non_py}, **_bfs_weights}
                    # Git-tracked Python files NOT reached by BFS → weight 0.5
                    for f in _tracked:
                        if f not in _file_weights:
                            _file_weights[f] = 0.5
                    _tracked = set(_file_weights.keys())
                    _direct = sum(1 for w in _bfs_weights.values() if w >= 1.0)
                    print(
                        f"  Git repo + weighted crawl: {len(_tracked)} file(s) — "
                        f"{_direct} direct (w=1.0), "
                        f"{len(_tracked) - _direct} indirect (w≤0.75) "
                        f"from {len(_entries)} entry point(s) "
                        f"({', '.join(Path(e).name for e in _entries[:3])}"
                        f"{'...' if len(_entries) > 3 else ''})"
                    )
                else:
                    _file_weights = {f: 0.5 for f in _tracked}
                    print(f"  Git repo detected — indexing {len(_tracked)} tracked file(s) (no entry points, all w=0.5).")

        # ── large-repo warning (embed pass only) ────────────────────────────────
        if _tracked is not None:
            _n_candidates = sum(1 for f in _tracked if is_supported(Path(f)))
        else:
            _n_candidates = 0
            for _dp, _dns, _fns in os.walk(repo_root):
                _dns[:] = [d for d in _dns if d not in skip_dirs]
                _n_candidates += sum(1 for f in _fns if is_supported(Path(f)))

        if embed and _n_candidates > _LARGE_REPO_FILE_THRESHOLD:
            print(
                f"  ⚠  Large repo detected ({_n_candidates} source files). "
                "First-run tip: use --no-embed for a faster symbol-only index, "
                "then run index-repo again to add embeddings."
            )

        # Graph mode selection for large repos.
        # skip_graph=True  → no graph at all (--no-graph flag).
        # skip_graph=None  → auto: lite-graph (w≥0.75 only) for large repos, full graph for small.
        # skip_graph=False → force full graph regardless of size (risks OOM).
        if skip_graph is True:
            self._skip_graph = True  # pylint: disable=attribute-defined-outside-init
            self._graph_weight_min = 1.1  # effectively blocks all nodes  # pylint: disable=attribute-defined-outside-init
        elif skip_graph is False:
            self._skip_graph = False  # pylint: disable=attribute-defined-outside-init
            self._graph_weight_min = 0.0  # pylint: disable=attribute-defined-outside-init
        else:
            # Auto mode: lite-graph for large repos
            if _n_candidates > _AUTO_SKIP_GRAPH_THRESHOLD:
                self._skip_graph = False  # pylint: disable=attribute-defined-outside-init
                self._graph_weight_min = _LITE_GRAPH_WEIGHT_MIN  # pylint: disable=attribute-defined-outside-init
                print(
                    f"  ℹ  Large repo ({_n_candidates} files): lightweight graph mode — "
                    f"only symbols with weight≥{_LITE_GRAPH_WEIGHT_MIN} (direct + hop-2 reachable). "
                    "Use --no-graph to disable entirely, or skip_graph=False to force full graph."
                )
            else:
                self._skip_graph = False  # pylint: disable=attribute-defined-outside-init
                self._graph_weight_min = 0.0  # pylint: disable=attribute-defined-outside-init

        lang_file_counts: dict[str, int] = defaultdict(int)
        skipped_exts: set[str] = set()
        total_files = 0

        _skip_noise = {
            ".md", ".txt", ".json", ".toml",
            ".cfg", ".ini", ".lock", ".gitignore", ".env",
            ".png", ".jpg", ".gif", ".svg", ".ico",
            ".whl", ".zip", ".tar", ".gz",
        }

        # ── Tiered indexing: resolve effective tier ───────────────────────────
        # tier=None → auto: Tier 1 for large repos (≥threshold), full for small.
        # tier=1    → Tier 1 only (w≥0.5, all BFS-reachable). Queues truly unvisited files.
        # tier=2    → Tier 2 only: reads pending_tier2.json, processes unvisited files.
        # tier="all"→ full index regardless of size.
        _is_large_repo = _n_candidates >= _LARGE_REPO_TIER_THRESHOLD
        if tier is None:
            _effective_tier: "int | str" = 1 if _is_large_repo else "all"
        else:
            _effective_tier = tier

        # Tier 2: read the pending queue instead of walking the repo
        if _effective_tier == 2:
            return self._index_tier2(repo_root, embed)

        from tqdm import tqdm  # pylint: disable=import-outside-toplevel

        # For large repos in auto Tier 1: skip embedding (30-min bottleneck for 150k+ vectors).
        # AST symbol lookup works immediately. Tier 2 background pass handles embeddings.
        _embed_deferred = False
        _effective_embed = embed
        if _is_large_repo and _effective_tier == 1 and embed:
            _effective_embed = False
            _embed_deferred = True
            print(
                "  ℹ  Large repo: FAISS embedding deferred to Tier 2 background. "
                "Symbol lookup (AST index) works immediately. "
                "Run 'cognirepo index-repo . --tier 2"
                + (" --no-graph" if self._skip_graph else "")
                + "' to add semantic embeddings."
            )
        self._embed_enabled = _effective_embed  # pylint: disable=attribute-defined-outside-init

        # Build the file list: apply tier filter if Tier 1
        _tier2_pending: list[dict] = []  # files deferred for background Tier 2

        if _tracked is not None:
            _sorted_tracked = sorted(_tracked)
            _pbar = tqdm(_sorted_tracked, desc="Indexing files", unit="file", dynamic_ncols=True)
            for rel_path in _pbar:
                abs_path = os.path.join(repo_root, rel_path)
                if not os.path.isfile(abs_path):
                    continue
                ext = Path(rel_path).suffix
                if not is_supported(Path(rel_path)):
                    if ext and ext not in _skip_noise:
                        skipped_exts.add(ext)
                    continue
                _w = _file_weights.get(rel_path, 0.5)
                # Tier 1: defer low-weight files to pending_tier2 queue
                if _effective_tier == 1 and _w < _TIER1_WEIGHT_MIN:
                    _tier2_pending.append({"rel_path": rel_path, "abs_path": abs_path, "weight": _w})
                    continue
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", SyntaxWarning)
                        self.index_file(rel_path, abs_path, weight=_w)
                    lang_file_counts[lang_label(ext)] += 1
                    total_files += 1
                    _pbar.set_postfix({"file": Path(rel_path).name[:30]}, refresh=False)
                except Exception as exc:  # pylint: disable=broad-except
                    log.debug("  [skip] %s: %s", rel_path, exc)
        else:
            _all_files: list[tuple[str, str]] = []
            for dirpath, dirnames, filenames in os.walk(repo_root):
                dirnames[:] = [d for d in dirnames if d not in skip_dirs]
                for fname in filenames:
                    ext = Path(fname).suffix
                    if not is_supported(Path(fname)):
                        if ext and ext not in _skip_noise:
                            skipped_exts.add(ext)
                        continue
                    abs_path = os.path.join(dirpath, fname)
                    rel_path = os.path.relpath(abs_path, repo_root)
                    _all_files.append((rel_path, abs_path))
            _pbar = tqdm(_all_files, desc="Indexing files", unit="file", dynamic_ncols=True)
            for rel_path, abs_path in _pbar:
                ext = Path(rel_path).suffix
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", SyntaxWarning)
                        self.index_file(rel_path, abs_path, weight=1.0)
                    lang_file_counts[lang_label(ext)] += 1
                    total_files += 1
                    _pbar.set_postfix({"file": Path(rel_path).name[:30]}, refresh=False)
                except Exception as exc:  # pylint: disable=broad-except
                    log.debug("  [skip] %s: %s", rel_path, exc)

        # Write pending_tier2.json if Tier 1 deferred any files, or if embeddings deferred
        if _tier2_pending or _embed_deferred:
            self._write_pending_tier2(repo_root, _tier2_pending, embed_pending=_embed_deferred)

        # ── flush deferred batch embeddings ──────────────────────────────────
        if _effective_embed:
            self._batch_embed_pending()
        self._batch_mode = False  # pylint: disable=attribute-defined-outside-init
        self.__dict__.pop("_new_python_files", None)  # every importer was just read

        self._build_reverse_index()
        # Resolve symbol:: stub nodes to real file-qualified nodes where unambiguous.
        _similarity_edges = 0
        _entry_point_dispatch = 0
        if not getattr(self, "_skip_graph", False):
            self._resolve_call_stubs()
            try:
                _similarity_edges = self._build_similarity_edges()
            except Exception as _exc:  # pylint: disable=broad-except
                log.warning("SIMILAR_TO edge pass failed (graph still valid): %s", _exc)
            try:
                _entry_point_dispatch = self._apply_entry_points_dispatch()
            except Exception as _exc:  # pylint: disable=broad-except
                log.warning("entry_points dispatch pass failed (graph still valid): %s", _exc)
            # A full walk finished: this graph is a valid base for incremental runs
            # (--files, --changed-only, the watcher). COGNIREPO-122.
            self.graph.mark_complete()
        total_symbols = sum(
            len(f.get("symbols", [])) for f in self.index_data["files"].values()
        )
        self.index_data["total_symbols"] = total_symbols
        # Drop metadata records for symbols that were renamed away or deleted
        # since the last full index. Only safe here, where every faiss_id in
        # index_data is about to be rewritten anyway. See COGNIREPO-D-B.
        try:
            _compaction = self.compact_faiss()
            if _compaction.get("compacted"):
                _b, _a = _compaction["before"], _compaction["after"]
                print(
                    f"  FAISS compaction: {_b['retained']} → {_a['retained']} "
                    f"metadata records ({_b['dead']} stale dropped)"
                )
        except Exception as _exc:  # pylint: disable=broad-except
            log.warning("compact_faiss failed (index still valid): %s", _exc)
        self.save()

        # ── summary output ────────────────────────────────────────────────────
        print(f"Indexed {total_symbols} symbols across {total_files} files")
        if lang_file_counts:
            parts = " · ".join(
                f"{label}: {n} {'file' if n == 1 else 'files'}"
                for label, n in sorted(lang_file_counts.items())
            )
            print(f"  {parts}")
        if skipped_exts:
            skipped_str = ", ".join(sorted(skipped_exts))
            missing_grammars = sorted(skipped_exts.intersection(known_extensions()))
            hint = f" (install cognirepo[languages] for {', '.join(missing_grammars)})" if missing_grammars else ""
            print(f"  Unsupported extensions skipped: {skipped_str}{hint}")

        if _tier2_pending:
            print(
                f"  ℹ  Tier 1 complete ({total_files} files, {total_symbols} symbols). "
                f"Tier 2: {len(_tier2_pending)} low-weight files queued for background indexing. "
                "Run: cognirepo index-repo . --tier 2"
                + (" --no-graph" if self._skip_graph else "")
            )
        if _similarity_edges:
            print(f"  SIMILAR_TO edges: {_similarity_edges}")
        if _entry_point_dispatch:
            print(f"  dispatch:dynamic (entry_points): {_entry_point_dispatch}")

        # NOTE: doc ingestion deliberately does NOT run here. Every entry point
        # (cli/main.py index-repo Stage 3, cli/init_project.py, init-all) invokes
        # DocIngester itself, AFTER free_large_objects(). Running it inside
        # index_repo ingested every chunk TWICE (duplicate doc hits in
        # search_docs) and executed at peak RSS — observed as a native
        # segfault at the end of a large-repo tier-2 run.

        return {
            "files": total_files,
            "symbols": total_symbols,
            "languages": dict(lang_file_counts),
            "skipped_extensions": sorted(skipped_exts),
            "tier2_queued": len(_tier2_pending),
            "similarity_edges": _similarity_edges,
            "entry_point_dispatch": _entry_point_dispatch,
        }

    def indexed_file_count(self) -> int:
        """Number of files recorded in the (loaded) AST index — 0 if none."""
        return len(self.index_data.get("files", {}))

    def _set_import_edges(self, file_node: str, targets: set[str]) -> None:
        """Make *targets* the only files that *file_node* has IMPORTS edges to.

        A full index reuses the saved graph, so an import that was deleted, or resolved to
        another file by an older version, would otherwise stay. Two files share one edge and
        ``add_edge`` keeps an existing ``rel``, so a CO_OCCURS edge is replaced, not updated.
        """
        for other in self.graph.successors(file_node):
            is_import = (self.graph.edge_data(file_node, other) or {}).get("rel") == EdgeType.IMPORTS
            if is_import != (other in targets):
                self.graph.remove_edge(file_node, other)
        for target in sorted(targets):
            if not self.graph.has_edge(file_node, target):
                self.graph.add_node(target, NodeType.FILE)
                self.graph.add_edge(file_node, target, EdgeType.IMPORTS)

    def _index_python_imports(self, rel_path: str, abs_path: str) -> None:
        """Replace the IMPORTS edges of one Python file with what its import statements say."""
        try:
            source = Path(abs_path).read_bytes().decode("utf-8", errors="ignore")
            imports = _extract_imports_py(ast.parse(source, filename=abs_path))
            repo_root = self.index_data.get("repo_root") or os.getcwd()
            targets: set[str] = set()
            for imp in imports:
                target = _resolve_import_to_file(imp["module"], rel_path, repo_root)
                if not target and imp["relative"] and "names" not in imp:
                    # `from . import name`: not a submodule, so the package defines it.
                    dots = len(imp["module"]) - len(imp["module"].lstrip("."))
                    target = _resolve_import_to_file("." * dots, rel_path, repo_root)
                if target:
                    targets.add(target)
                # A from-import can name submodules as well as package attributes.
                if imp.get("names") and (not target or os.path.basename(target) == "__init__.py"):
                    for name in imp["names"]:
                        # A re-exported Config is not necessarily the submodule config.py.
                        child = _resolve_import_to_file(
                            f"{imp['module']}.{name}", rel_path, repo_root, require_exact_case=True,
                        )
                        if child:
                            targets.add(child)
            targets.discard(rel_path)
            self._set_import_edges(
                make_node_id("FILE", rel_path), {make_node_id("FILE", t) for t in targets}
            )
        except (SyntaxError, ValueError, OSError):
            pass  # best-effort

    def link_importers_of_new_files(self) -> None:
        """Re-read the imports of unchanged files that may name a Python file added since the last call.

        IMPORTS edges are stored while the importing file is parsed. An importer saved before the
        file existed, or one whose target was removed and restored, would otherwise miss its edge
        until a full index. Call once per incremental batch: it reads every indexed Python file,
        but parses only those with an import statement that names a new file.
        """
        new = self.__dict__.pop("_new_python_files", set())
        if not new or getattr(self, "_skip_graph", False):
            return
        names: set[str] = set()
        for rel_path in new:
            path = Path(rel_path)
            names.add(path.parent.name if path.name == "__init__.py" else path.stem)
        new_package = any(Path(rel_path).name == "__init__.py" for rel_path in new)
        repo_root = self.index_data.get("repo_root") or os.getcwd()
        for rel_path in self.index_data["files"]:
            if not rel_path.endswith(".py") or rel_path in new:
                continue
            abs_path = os.path.join(repo_root, rel_path)
            try:
                source = Path(abs_path).read_bytes().decode("utf-8", errors="ignore")
            except OSError:
                continue
            for statement in _PY_IMPORT_STATEMENT.findall(source):
                # Dots alone (`from . import x`) can also name a new package.
                if names.intersection(re.findall(r"\w+", statement)) or (
                    new_package and re.match(r"\s*from\s*\.", statement)
                ):
                    self._index_python_imports(rel_path, abs_path)
                    break

    def index_file(self, rel_path: str, abs_path: str | None = None, weight: float = 1.0) -> dict:
        """
        Index one file. Skips if sha256 matches existing entry or file > max_file_bytes.

        weight: crawl weight assigned by index_repo (1.0 = directly reachable from
                entry points, 0.75 = hop-2, 0.5 = git-tracked but not import-reachable).
                Stored in each symbol record, FAISS meta, and graph node so retrieval
                can boost core symbols over peripheral ones.

        Returns the file record dict.
        """
        ext = Path(rel_path).suffix
        if not is_supported(Path(rel_path)):
            return {}

        norm_rel = rel_path.replace("\\", "/")
        if not _filter_skip_dirs({norm_rel}, _effective_skip_dirs(git_tracked=True)):
            log.debug("[skip-dir] %s sits under a skipped directory", rel_path)
            return {}

        self.graph.maybe_flush()  # no-op unless index_repo() started a journal
        self._ensure_faiss()
        if abs_path is None:
            abs_path = rel_path
        if rel_path in _tombstones.hidden() and os.path.exists(abs_path):
            _tombstones.clear([rel_path])   # reappeared inside the grace window (COGNIREPO-169)

        # ── per-file size guard (T7) ──────────────────────────────────────────
        try:
            if os.path.getsize(abs_path) > _effective_max_file_bytes():
                log.debug("[skip-large] %s exceeds max_file_bytes limit", rel_path)
                return {}
        except OSError:
            pass

        sha = _sha256(abs_path)
        existing = self.index_data["files"].get(rel_path, {})
        if existing.get("sha256") == sha:
            return existing  # unchanged — skip

        raw_symbols = self._parse_file(abs_path, ext)

        # remove stale graph nodes so deleted/renamed symbols don't linger. Not when the graph
        # is disabled (--no-graph): nothing should be written to it, not even removals.
        if existing and not getattr(self, "_skip_graph", False):
            self.graph.remove_file_nodes(rel_path, keep_importers=True)

        # remove old FAISS entries for this file
        old_ids = [
            s["faiss_id"] for s in existing.get("symbols", [])
            if s.get("faiss_id", -1) >= 0
        ]
        if old_ids and self.faiss_index is not None:
            try:
                self.faiss_index.remove_ids(np.array(old_ids, dtype=np.int64))
            except Exception:  # pylint: disable=broad-except
                pass

        # embed + add to FAISS (skipped when embed=False / --no-embed / config/data ext)
        embed_enabled = (getattr(self, "_embed_enabled", True) and ext not in _NO_EMBED_EXTS
                         and not getattr(self, "_embed_broken", False))

        # Pre-read source lines once per file for body-snippet enrichment
        _src_lines: list[str] = []
        if embed_enabled:
            try:
                with open(abs_path, encoding="utf-8", errors="replace") as _sf:
                    _src_lines = _sf.readlines()
            except OSError:
                pass

        for sym in raw_symbols:
            sym["weight"] = weight  # crawl weight for retrieval scoring
            sym["faiss_id"] = -1   # filled by _batch_embed_pending() or inline below

            if embed_enabled:
                # Enriched embed text: type + name + decorators + docstring +
                # first 3 body lines (signature context) + top callees
                dec_str = " ".join(sym.get("decorators", []))
                calls_str = ", ".join(sym.get("calls", [])[:3])
                body_snippet = ""
                if _src_lines:
                    start = sym.get("start_line", 1)
                    end = min(start + 3, sym.get("end_line", start + 3))
                    snippet_lines = _src_lines[start - 1 : end]
                    body_snippet = " ".join(l.strip() for l in snippet_lines if l.strip())[:200]
                embed_text = " ".join(filter(None, [
                    sym["type"], sym["name"], dec_str,
                    sym.get("docstring", ""), body_snippet,
                    f"calls: {calls_str}" if calls_str else "",
                ]))
                meta = {
                    "name": sym["name"], "type": sym["type"],
                    "file": rel_path, "start_line": sym["start_line"],
                    "docstring": sym.get("docstring", ""),
                    "decorators": sym.get("decorators", []),
                    "source": "symbol", "weight": weight,
                }
                if getattr(self, "_batch_mode", False):
                    # Defer encoding — accumulate for batch encode in index_repo
                    self._pending_embeds.append((embed_text, meta, sym))  # type: ignore[attr-defined]
                else:
                    # Embedding is an enhancement: when it cannot run (fastembed missing, model not
                    # downloadable, OOM) the file must still get its AST and graph update. Letting the
                    # error escape here left the file with NO graph nodes — they were removed above and
                    # never re-added — and an incremental run then saved that loss. The symbol keeps
                    # faiss_id -1, exactly as with --no-embed; stop trying for this indexer so a slow
                    # failure (model download timeout) is paid once, not per symbol.
                    try:
                        vec = next(iter(self.model.embed([embed_text]))).astype("float32")
                        faiss_id = len(self.faiss_meta)
                        self.faiss_index.add_with_ids(
                            np.array([vec], dtype="float32"),
                            np.array([faiss_id], dtype=np.int64),
                        )
                        self.faiss_meta.append(meta)
                        sym["faiss_id"] = faiss_id
                    except Exception as exc:  # pylint: disable=broad-except
                        self._embed_broken = True  # pylint: disable=attribute-defined-outside-init
                        embed_enabled = False
                        log.warning("embedding unavailable (%s: %s): indexing without vectors for %s; "
                                    "the AST index and graph are still updated", type(exc).__name__,
                                    str(exc)[:120], rel_path)

            # knowledge graph — full population weight-filtered for large repos to prevent OOM
            # (lite-graph mode, see skip_graph=None handling above): rich attrs (weight,
            # dispatch) and the CONCEPT/RELATES_TO dynamic-dispatch annotation are real memory
            # cost and stay gated on weight, same as before.
            #
            # But even a below-threshold symbol still gets a MINIMAL node (type/file/line, no
            # weight/dispatch — a few dict keys, not an embedding or FAISS entry) and its
            # DEFINED_IN edge to the FILE node — COGNIREPO-500-D01. Without this, a low-weight
            # symbol only entered the graph at all if a *separate*, unconditional pass (the
            # call-graph edge loop below) happened to reference it as a caller/callee, and even
            # then with zero attrs (networkx auto-creates edge endpoints bare) and no DEFINED_IN
            # edge — so intelligence/retrieval/hybrid.py's _reachable_files() (COGNIREPO-501)
            # could never connect it to its own file, let alone same-file siblings. Measured on
            # cognirepo_test_repo/advanced/{moby,kubernetes}: 77-81% of nodes were attr-less for
            # exactly this reason, over-fragmenting independence grouping on large repos.
            _graph_min = getattr(self, "_graph_weight_min", 0.0)
            if not getattr(self, "_skip_graph", False):
                file_node = make_node_id("FILE", rel_path)
                sym_node = node_id_from_symbol_record(sym, rel_path)
                self.graph.add_node(file_node, NodeType.FILE, weight=weight)
                if weight >= _graph_min:
                    node_attrs = {"file": rel_path, "line": sym["start_line"], "weight": weight}
                    if sym.get("dispatch") == "dynamic":
                        node_attrs["dispatch"] = "dynamic"
                    self.graph.add_node(sym_node, sym["type"], **node_attrs)
                    self.graph.add_edge(sym_node, file_node, EdgeType.DEFINED_IN)
                    if sym.get("dispatch") == "dynamic":
                        dispatch_node = make_node_id("CONCEPT", "dynamic_dispatch")
                        self.graph.add_node(dispatch_node, NodeType.CONCEPT)
                        self.graph.add_edge(sym_node, dispatch_node, EdgeType.RELATES_TO)
                else:
                    self.graph.add_node(sym_node, sym["type"], file=rel_path, line=sym["start_line"])
                    self.graph.add_edge(sym_node, file_node, EdgeType.DEFINED_IN)

        # ── file-level summary embedding ──────────────────────────────────────
        if embed_enabled and raw_symbols:
            fn_names = [s["name"] for s in raw_symbols if s["type"] == "FUNCTION"][:8]
            cls_names = [s["name"] for s in raw_symbols if s["type"] == "CLASS"][:4]
            _first_doc = next(
                (s.get("docstring", "") for s in raw_symbols
                 if s.get("docstring") and s["type"] in ("FUNCTION", "CLASS")),
                "",
            )
            file_embed_text = " ".join(filter(None, [
                "FILE", os.path.basename(rel_path),
                os.path.splitext(os.path.basename(rel_path))[0].replace("_", " "),
                _first_doc[:120] if _first_doc else "",
                f"functions: {', '.join(fn_names)}" if fn_names else "",
                f"classes: {', '.join(cls_names)}" if cls_names else "",
            ]))
            file_meta = {
                "name": os.path.basename(rel_path), "type": "FILE",
                "file": rel_path, "start_line": 1,
                "docstring": _first_doc[:120],
                "source": "file_summary", "weight": weight,
            }
            if getattr(self, "_batch_mode", False):
                self._pending_embeds.append((file_embed_text, file_meta, None))  # type: ignore[attr-defined]
            else:
                try:
                    _fvec = next(iter(self.model.embed([file_embed_text]))).astype("float32")
                    _fid = len(self.faiss_meta)
                    self.faiss_index.add_with_ids(
                        np.array([_fvec], dtype="float32"),
                        np.array([_fid], dtype=np.int64),
                    )
                    self.faiss_meta.append(file_meta)
                except Exception:  # pylint: disable=broad-except
                    pass

        # --no-graph (#452/COG-31): the per-file call/inheritance/import edge passes below
        # are unconditional writes into the graph; skip them entirely when the graph is off.
        if not getattr(self, "_skip_graph", False):
            # call-graph edges — bidirectional, with semantic purpose labels
            for sym in raw_symbols:
                caller_node = node_id_from_symbol_record(sym, rel_path)
                caller_doc = sym.get("docstring", "") or ""
                for callee_name in sym.get("calls", []):
                    callee_node = f"symbol::{callee_name}"
                    purpose = _extract_call_purpose(callee_name, caller_doc)
                    self.graph.add_node(callee_node, NodeType.CONCEPT)
                    self.graph.add_edge(caller_node, callee_node, EdgeType.CALLED_BY, purpose=purpose)
                    self.graph.add_edge(callee_node, caller_node, EdgeType.CALLS)

            # inheritance edges — CLASS → base class
            for sym in raw_symbols:
                if sym["type"] == "CLASS":
                    sym_node = node_id_from_symbol_record(sym, rel_path)
                    for base_name in sym.get("bases", []):
                        if base_name in ("object", "ABC", "Enum", "IntEnum"):
                            continue  # skip stdlib noise
                        base_node = f"symbol::{base_name}"
                        self.graph.add_node(base_node, NodeType.CONCEPT)
                        self.graph.add_edge(sym_node, base_node, EdgeType.INHERITS)

            # import edges — current file → imported local file
            if ext == ".py":
                self._index_python_imports(rel_path, abs_path)
                if not existing:
                    self.__dict__.setdefault("_new_python_files", set()).add(rel_path)
            elif ext == ".go":
                try:
                    _go_lang = _get_language(ext)
                    if _go_lang is not None:
                        from tree_sitter import Parser as _Parser  # pylint: disable=import-outside-toplevel
                        _go_source = Path(abs_path).read_bytes()
                        _go_tree = _Parser(_go_lang).parse(_go_source)
                        _imports = _extract_imports_go(_go_tree, _go_source)
                        _repo_root = self.index_data.get("repo_root") or os.getcwd()
                        file_node = make_node_id("FILE", rel_path)
                        _active_skip = _effective_skip_dirs(git_tracked=True)
                        for imp in _imports:
                            _target = _resolve_go_import_to_file(imp["module"], _repo_root)
                            if (
                                _target
                                and _target != rel_path
                                and _filter_skip_dirs({_target.replace("\\", "/")}, _active_skip)
                            ):
                                target_node = make_node_id("FILE", _target)
                                self.graph.add_node(target_node, NodeType.FILE)
                                self.graph.add_edge(file_node, target_node, EdgeType.IMPORTS)
                except OSError:
                    pass  # best-effort

        file_record = {
            "indexed_at": _now(),
            "sha256": sha,
            "language": lang_label(ext),
            "weight": weight,
            "symbols": raw_symbols,
        }
        self.index_data["files"][rel_path] = file_record
        self._dirty()[rel_path] = "set"

        # incrementally update reverse_index for this file only
        rev = self.index_data.setdefault("reverse_index", {})
        # remove old entries pointing to this file
        for name, locations in list(rev.items()):
            rev[name] = [loc for loc in locations if loc[0] != rel_path]
            if not rev[name]:
                del rev[name]
        # add new entries
        for sym in raw_symbols:
            entry = [rel_path, sym["start_line"]]
            rev.setdefault(sym["name"], [])
            if entry not in rev[sym["name"]]:
                rev[sym["name"]].append(entry)
        # incrementally update word_reverse_index for this file
        wrev = self.index_data.setdefault("word_reverse_index", {})
        for word, locs in list(wrev.items()):
            wrev[word] = [loc for loc in locs if loc[0] != rel_path]
            if not wrev[word]:
                del wrev[word]
        for sym in raw_symbols:
            line = sym["start_line"]
            for text in [sym.get("name", ""), sym.get("docstring", "") or "", sym.get("inline_comment", "") or ""]:
                for word in _tokenize_text(text):
                    entry = [rel_path, line]
                    wrev.setdefault(word, [])
                    if entry not in wrev[word]:
                        wrev[word].append(entry)

        # invalidate lookup caches so stale results are not served
        type(self).lookup_symbol.cache_clear()
        type(self).lookup_word.cache_clear()

        return file_record

    def _resolve_call_stubs(self, names: set[str] | None = None) -> None:
        """
        Second-pass stub resolution: for each ``symbol::fn`` node, look up fn in
        the complete reverse_index.  When exactly one definition exists, redirect
        all call edges to the real ``file::fn`` node and remove the stub.  When
        multiple definitions exist (ambiguous), keep the stub and tag it
        ``ambiguous=True``.  Unresolved stubs (no definition found) are tagged
        ``unresolved=True`` so ``who_calls`` can still surface them.

        names: when given, only reconcile ``symbol::{n}`` for ``n in names``
        instead of scanning every stub node in the graph — used by the
        watcher's incremental ``flush()`` to keep per-save cost proportional
        to the batch size rather than the whole graph (COGNIREPO-D10). The
        full-reindex path (`index_repo()`) keeps calling this with no
        argument to sweep everything.

        Must be called AFTER ``_build_reverse_index()`` so the index is complete.
        Skipped when the graph is empty (graph indexing was disabled).
        """
        from data.graph.knowledge_graph import EdgeType, NodeType  # pylint: disable=import-outside-toplevel

        if getattr(self, "_skip_graph", False):
            return
        if self.graph.node_count() == 0:
            return

        rev = self.index_data.get("reverse_index", {})
        if names is not None:
            stub_nodes = [
                f"symbol::{n}" for n in names if self.graph.node_exists(f"symbol::{n}")
            ]
        else:
            stub_nodes = [n for n in list(self.graph.node_ids()) if n.startswith("symbol::")]

        for stub in stub_nodes:
            fn_name = stub[len("symbol::"):]
            locations = rev.get(fn_name, [])

            if len(locations) == 1:
                # Unambiguous — redirect edges to the real node
                file_path, line = locations[0][0], locations[0][1]
                real_node = f"{file_path}::{fn_name}"
                if not self.graph.node_exists(real_node):
                    self.graph.add_node(real_node, NodeType.FUNCTION,
                                        file=file_path, line=line)
                # Redirect outgoing edges (CALLS → callers)
                for successor in list(self.graph.successors(stub)):
                    if not self.graph.has_edge(real_node, successor):
                        self.graph.copy_edge(stub, successor, real_node, successor)
                # Redirect incoming edges (CALLED_BY from callers)
                for predecessor in list(self.graph.predecessors(stub)):
                    if not self.graph.has_edge(predecessor, real_node):
                        self.graph.copy_edge(predecessor, stub, predecessor, real_node)
                self.graph.remove_node(stub)

            elif len(locations) > 1:
                self.graph.set_node_attrs(
                    stub, ambiguous=True, candidates=[loc[0] for loc in locations],
                )

            else:
                self.graph.set_node_attrs(stub, unresolved=True)

    def _similarity_gate_enabled(self, candidate_count: int) -> bool:
        """config.json → {"indexing": {"similarity_edges": true|false}}.

        Default: enabled below _SIMILARITY_SYMBOL_CEILING candidate symbols, off above
        it (k-NN search cost scales with candidate count). Explicit config value wins
        either way.
        """
        try:
            with open(get_path("config.json"), encoding="utf-8") as f:
                cfg = json.load(f)
            gate = cfg.get("indexing", {}).get("similarity_edges")
            if gate is not None:
                return bool(gate)
        except Exception:  # pylint: disable=broad-except
            pass
        return candidate_count < _SIMILARITY_SYMBOL_CEILING

    def _build_similarity_edges(self) -> int:
        """Post-index pass (COGNIREPO-202): FAISS k-NN over already-embedded FUNCTION/CLASS
        symbol vectors, adding a SIMILAR_TO edge (both directions, like the CALLS/CALLED_BY
        pair) between near-duplicate symbols in *different* files — same-file pairs are
        already related via DEFINED_IN. Skipped entirely when the graph is empty (graph
        indexing disabled) or the config gate is off.

        Must run AFTER _batch_embed_pending() (faiss_index/faiss_meta populated) and
        _resolve_call_stubs() (real symbol nodes exist, not just stubs).
        """
        if self.graph.node_count() == 0 or self.faiss_index is None or self.faiss_index.ntotal == 0:
            return 0

        candidates = [
            (fid, m) for fid, m in enumerate(self.faiss_meta)
            if m.get("source") == "symbol" and m.get("type") in (NodeType.FUNCTION, NodeType.CLASS)
        ]
        if len(candidates) < 2 or not self._similarity_gate_enabled(len(candidates)):
            return 0

        k = min(_SIMILARITY_MAX_PER_NODE + 1, self.faiss_index.ntotal)  # +1: self is always nearest
        out_degree: dict[str, int] = {}
        edges_added = 0

        for fid, meta in candidates:
            node_id = make_node_id(meta["type"], meta["name"], meta["file"])
            if not self.graph.node_exists(node_id) or out_degree.get(node_id, 0) >= _SIMILARITY_MAX_PER_NODE:
                continue
            try:
                vec = self.faiss_index.reconstruct(int(fid)).reshape(1, -1)
            except RuntimeError:
                continue  # id was removed/never added — skip rather than crash the index pass
            distances, ids = self.faiss_index.search(vec, k)

            for dist, cand_fid in zip(distances[0], ids[0]):
                if out_degree.get(node_id, 0) >= _SIMILARITY_MAX_PER_NODE:
                    break
                if cand_fid < 0 or cand_fid == fid or cand_fid >= len(self.faiss_meta):
                    continue
                cand_meta = self.faiss_meta[cand_fid]
                if cand_meta.get("source") != "symbol" or cand_meta.get("type") not in (NodeType.FUNCTION, NodeType.CLASS):
                    continue
                if cand_meta["file"] == meta["file"]:
                    continue  # DEFINED_IN already relates same-file symbols
                cosine = max(0.0, 1.0 - float(dist) / 2.0)
                if cosine < _SIMILARITY_COSINE_THRESHOLD:
                    continue
                cand_node_id = make_node_id(cand_meta["type"], cand_meta["name"], cand_meta["file"])
                if cand_node_id == node_id or not self.graph.node_exists(cand_node_id):
                    continue
                if out_degree.get(cand_node_id, 0) >= _SIMILARITY_MAX_PER_NODE:
                    continue
                if not self.graph.has_edge(node_id, cand_node_id):
                    self.graph.add_edge(node_id, cand_node_id, EdgeType.SIMILAR_TO, weight=cosine)
                    out_degree[node_id] = out_degree.get(node_id, 0) + 1
                    edges_added += 1
                if not self.graph.has_edge(cand_node_id, node_id):
                    self.graph.add_edge(cand_node_id, node_id, EdgeType.SIMILAR_TO, weight=cosine)
                    out_degree[cand_node_id] = out_degree.get(cand_node_id, 0) + 1
                    edges_added += 1

        return edges_added

    def _apply_entry_points_dispatch(self) -> int:
        """Post-index pass (COGNIREPO-203): tag symbols referenced by a packaging
        entry-point (PEP 621 `[project.entry-points.*]` in pyproject.toml, or
        `[options.entry_points]` in setup.cfg) as dispatch:"dynamic" — these are
        invoked by name lookup at runtime (plugin loaders, console_scripts) rather
        than a visible call site, so the static call graph can never find their
        caller. Best-effort name match only (target's last dotted component vs.
        symbol name) — does not verify the module path, matching the same
        local-only, best-effort spirit as `_resolve_import_to_file`.
        """
        repo_root = self.index_data.get("repo_root") or os.getcwd()
        targets: "set[str]" = set()

        pyproject = os.path.join(repo_root, "pyproject.toml")
        if os.path.isfile(pyproject):
            try:
                import tomllib  # pylint: disable=import-outside-toplevel
                with open(pyproject, "rb") as f:
                    data = tomllib.load(f)
                for group in data.get("project", {}).get("entry-points", {}).values():
                    for value in group.values():
                        if ":" in value:
                            targets.add(value.split(":")[-1].split(".")[-1].strip())
            except Exception:  # pylint: disable=broad-except
                pass

        setup_cfg = os.path.join(repo_root, "setup.cfg")
        if os.path.isfile(setup_cfg):
            try:
                import configparser  # pylint: disable=import-outside-toplevel
                cp = configparser.ConfigParser()
                cp.read(setup_cfg)
                for section in cp.sections():
                    if section == "options.entry_points" or section.startswith("options.entry_points."):
                        for _key, value in cp.items(section):
                            for line in value.splitlines():
                                line = line.strip()
                                if "=" in line:
                                    _, target = line.split("=", 1)
                                    target = target.strip()
                                    if ":" in target:
                                        targets.add(target.split(":")[-1].split(".")[-1].strip())
            except Exception:  # pylint: disable=broad-except
                pass

        if not targets:
            return 0

        tagged = 0
        dispatch_node = make_node_id("CONCEPT", "dynamic_dispatch")
        for node_id, data in list(self.graph.nodes_with_data()):
            if data.get("type") not in (NodeType.FUNCTION, NodeType.CLASS):
                continue
            name = node_id.rsplit("::", 1)[-1]
            if name in targets and data.get("dispatch") != "dynamic":
                self.graph.set_node_attrs(node_id, dispatch="dynamic")
                self.graph.add_node(dispatch_node, NodeType.CONCEPT)
                self.graph.add_edge(node_id, dispatch_node, EdgeType.RELATES_TO)
                tagged += 1
        return tagged

    # ── kept for ASTIndexer API compatibility ─────────────────────────────────

    def _extract_symbols(self, tree: ast.AST, file_path: str) -> list[dict]:
        """Stdlib-ast extraction (kept for backward compat with callers)."""
        return _extract_symbols_py(tree, file_path)

    def _build_reverse_index(self) -> None:
        """Build reverse_index: symbol_name → [[file, line], ...]."""
        rev: dict[str, list] = {}
        for file_path, file_data in self.index_data["files"].items():
            for sym in file_data.get("symbols", []):
                name = sym["name"]
                entry = [file_path, sym["start_line"]]
                rev.setdefault(name, [])
                if entry not in rev[name]:
                    rev[name].append(entry)
        self.index_data["reverse_index"] = rev
        # Build word reverse index from all symbols
        self._build_word_reverse_index()
        # invalidate lookup cache so fresh results are served
        type(self).lookup_symbol.cache_clear()
        type(self).lookup_word.cache_clear()

    def _build_word_reverse_index(self) -> None:
        """Build word_reverse_index: word → [[file, line], ...].

        Tokenizes all symbol names, docstrings, and inline comments so
        that non-symbol words (e.g. 'background', 'validate') are findable
        even when they aren't standalone function/class names.

        Token extraction:
          - camelCase → ["camel", "case"]
          - snake_case → ["snake", "case"]
          - docstring words (first 200 chars)
          - inline comment words

        Filtered: stop-words, words < 3 chars, Python builtins.
        """
        import re as _re  # pylint: disable=import-outside-toplevel
        word_idx: dict[str, list] = {}

        for file_path, file_data in self.index_data["files"].items():
            for sym in file_data.get("symbols", []):
                line = sym["start_line"]
                name = sym.get("name", "")
                doc = sym.get("docstring", "") or ""
                comment = sym.get("inline_comment", "") or ""

                # Collect all text sources for this symbol
                sources = [name, doc[:200], comment[:120]]
                for text in sources:
                    for word in _tokenize_text(text):
                        entry = [file_path, line]
                        word_idx.setdefault(word, [])
                        if entry not in word_idx[word]:
                            word_idx[word].append(entry)

        self.index_data["word_reverse_index"] = word_idx

    # ── tiered indexing helpers ───────────────────────────────────────────────

    def _write_pending_tier2(
        self, repo_root: str, pending: "list[dict]", embed_pending: bool = False
    ) -> None:
        """Write the Tier 2 pending queue to disk (thread-safe via filelock)."""
        import json as _json  # pylint: disable=import-outside-toplevel
        from core.config.paths import pending_tier2_path  # pylint: disable=import-outside-toplevel
        try:
            from core.config.lock import store_lock as _sl  # pylint: disable=import-outside-toplevel
            _lock = _sl(timeout=_QUEUE_LOCK_WAIT, lock_path=pending_tier2_path() + ".lock")
            with _lock:
                atomic_json_dump(
                    pending_tier2_path(),
                    {
                        "repo_root": repo_root,
                        "files": pending,
                        "embed_pending": embed_pending,
                        "total_queued": len(pending),
                    },
                    indent=2,
                )
        except StoreBusy:
            raise   # a lost queue means the Tier-2 files are never indexed: fail loudly, don't warn and carry on
        except Exception as _exc:  # pylint: disable=broad-except
            log.warning("Could not write pending_tier2.json: %s", _exc)

    def _repopulate_embeds_from_index(self) -> None:
        """
        Rebuild _pending_embeds from the existing in-memory AST index.
        Called by Tier 2 when embedding was deferred in Tier 1 (large repos).
        """
        self._pending_embeds = []  # pylint: disable=attribute-defined-outside-init
        for rel_path, file_data in self.index_data.get("files", {}).items():
            for sym in file_data.get("symbols", []):
                name = sym.get("name", "")
                doc = sym.get("docstring", "")
                embed_text = f"{name} {doc}".strip() if doc else name
                meta = {
                    "file": rel_path, "name": name, "line": sym.get("start_line", 0),
                    "type": sym.get("type", ""), "source": "symbol",
                }
                self._pending_embeds.append((embed_text, meta, sym))
            # File-level embed
            file_embed_text = f"file {rel_path}"
            file_meta = {"file": rel_path, "name": rel_path, "line": 0, "type": "FILE", "source": "file"}
            self._pending_embeds.append((file_embed_text, file_meta, None))

    def _index_tier2(self, repo_root: str, embed: bool) -> dict:
        """
        Process the Tier 2 pending queue (low-weight files not indexed in Tier 1).
        Reads pending_tier2.json, indexes in batches of 500, updates progress file.
        """
        # Load existing Tier 1 AST index first — without this, self.save() at the end
        # would overwrite the Tier 1 data with an empty dict (fresh subprocess has no index).
        self.load()

        import json as _json  # pylint: disable=import-outside-toplevel
        from core.config.paths import pending_tier2_path, tier2_progress_path  # pylint: disable=import-outside-toplevel
        from tqdm import tqdm  # pylint: disable=import-outside-toplevel

        _queue_path = pending_tier2_path()
        if not os.path.exists(_queue_path):
            print("  Tier 2: no pending queue found. Run Tier 1 first: cognirepo index-repo . --tier 1")
            return {"files": 0, "symbols": 0, "languages": {}, "skipped_extensions": [], "tier2_queued": 0}

        try:
            from core.config.lock import store_lock as _sl  # pylint: disable=import-outside-toplevel
            _lock = _sl(timeout=_QUEUE_READ_WAIT, lock_path=_queue_path + ".lock")
            with _lock:
                with open(_queue_path, encoding="utf-8") as _f:
                    _data = _json.load(_f)
        except StoreBusy:
            raise   # "0 files" would read as "nothing to do"; it means "could not read the queue"
        except Exception as _exc:  # pylint: disable=broad-except
            log.error("Tier 2: failed to read pending queue: %s", _exc)
            return {"files": 0, "symbols": 0, "languages": {}, "skipped_extensions": [], "tier2_queued": 0}

        _pending: list[dict] = _data.get("files", [])
        _embed_pending: bool = _data.get("embed_pending", False)
        _batch_size = 500
        lang_file_counts: dict[str, int] = defaultdict(int)
        total_files = 0
        skipped_exts: set[str] = set()
        _remaining = list(_pending)

        # If embedding was deferred in Tier 1 (large repo), embed all already-indexed files first.
        if _embed_pending and embed:
            print("  Tier 2: running deferred FAISS embedding for already-indexed files…")
            self._repopulate_embeds_from_index()
            self._batch_embed_pending()
            _data["embed_pending"] = False
            try:
                with _sl(timeout=_QUEUE_LOCK_WAIT, lock_path=_queue_path + ".lock"):
                    atomic_json_dump(_queue_path, _data, indent=2)
            except Exception:  # pylint: disable=broad-except
                pass   # progress bookkeeping: idempotent, redone next run

        print(f"  Tier 2: processing {len(_pending)} queued files in batches of {_batch_size}…")
        _pbar = tqdm(_pending, desc="Tier 2 indexing", unit="file", dynamic_ncols=True)

        # edge: set up progress tracker — failure falls back to tqdm-only silently
        _t2_prog = None
        try:
            if self._progress_factory is not None:
                import time as _t2time  # pylint: disable=import-outside-toplevel
                _t2_prog = self._progress_factory(
                    f"tier2_index_{int(_t2time.time())}", "Tier 2 indexing", len(_pending)
                )
        except Exception:  # pylint: disable=broad-except
            pass

        for _idx_t2, _entry in enumerate(_pbar):
            rel_path = _entry["rel_path"]
            abs_path = _entry["abs_path"]
            _w = _entry.get("weight", 0.5)
            ext = Path(rel_path).suffix
            if not os.path.isfile(abs_path):
                _remaining = [e for e in _remaining if e["rel_path"] != rel_path]
                continue
            # edge: stop check — failure is ignored, loop continues
            try:
                if _t2_prog is not None and _t2_prog.should_stop():
                    log.info("Tier 2 indexing stopped by user request.")
                    break
            except Exception:  # pylint: disable=broad-except
                pass

            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", SyntaxWarning)
                    self.index_file(rel_path, abs_path, weight=_w)
                lang_file_counts[lang_label(ext)] += 1
                total_files += 1
                _pbar.set_postfix({"file": Path(rel_path).name[:30]}, refresh=False)
            except Exception as _exc:  # pylint: disable=broad-except
                log.debug("  [tier2-skip] %s: %s", rel_path, _exc)
            finally:
                _remaining = [e for e in _remaining if e["rel_path"] != rel_path]

            # edge: update progress tracker — failure never interrupts indexing
            try:
                if _t2_prog is not None:
                    _t2_prog.update(_idx_t2 + 1, Path(rel_path).name[:30])
            except Exception:  # pylint: disable=broad-except
                pass

            # Flush batch and write progress every _batch_size files
            if total_files % _batch_size == 0:
                if embed:
                    self._batch_embed_pending()
                self._build_reverse_index()
                self.save()
                try:
                    with _sl(timeout=_QUEUE_LOCK_WAIT, lock_path=_queue_path + ".lock"):
                        atomic_json_dump(
                            _queue_path,
                            {"repo_root": repo_root, "files": _remaining, "embed_pending": False},
                            indent=2,
                        )
                    atomic_json_dump(
                        tier2_progress_path(),
                        {"processed": total_files, "remaining": len(_remaining)},
                        indent=2,
                    )
                except Exception:  # pylint: disable=broad-except
                    pass

        if embed:
            self._batch_embed_pending()
        self._batch_mode = False  # pylint: disable=attribute-defined-outside-init
        self._build_reverse_index()
        total_symbols = sum(len(f.get("symbols", [])) for f in self.index_data["files"].values())
        self.index_data["total_symbols"] = total_symbols
        self.save()

        # Clear the queue when done
        try:
            os.remove(_queue_path)
            _prog = tier2_progress_path()
            if os.path.exists(_prog):
                os.remove(_prog)
        except OSError:
            pass

        # edge: mark progress complete — failure is irrelevant, task is done
        try:
            if _t2_prog is not None:
                _t2_prog.complete()
        except Exception:  # pylint: disable=broad-except
            pass

        print(f"  Tier 2 complete: {total_files} additional files indexed.")
        return {
            "files": total_files, "symbols": total_symbols,
            "languages": dict(lang_file_counts),
            "skipped_extensions": sorted(skipped_exts), "tier2_queued": 0,
        }

    # ── lookup ────────────────────────────────────────────────────────────────

    @functools.lru_cache(maxsize=512)
    def _lookup_symbol_cached(self, symbol_name: str) -> list[dict]:
        entries = self.index_data.get("reverse_index", {}).get(symbol_name, [])
        return [{"file": f, "line": l} for f, l in entries]

    def lookup_symbol(self, symbol_name: str) -> list[dict]:
        """O(1) reverse-index lookup. Returns [{'file': str, 'line': int}].

        Files tombstoned by a deletion (COGNIREPO-169) are filtered out on every call, outside
        the cache, so a deletion made by another process hides at once without a reload.

        Surrounding whitespace is ignored. A dotted name with no entry of its own
        (``Flask.make_response``) falls back to its last segment, kept only where a class named
        by the segment before it encloses the definition, so ``Other.make_response`` finds
        nothing rather than Flask's method.
        """
        name = symbol_name.strip()
        locations = _visible(self._lookup_symbol_cached(name))
        owner, dot, member = name.rpartition(".")
        if locations or not dot or not member:
            return locations
        owner = owner.rpartition(".")[2]
        return [
            loc for loc in _visible(self._lookup_symbol_cached(member))
            if owner and self._enclosed_by_class(loc, owner)
        ]

    def _enclosed_by_class(self, location: dict, class_name: str) -> bool:
        """Whether a class called *class_name* in the location's file spans its line."""
        symbols = self.index_data.get("files", {}).get(location["file"], {}).get("symbols", [])
        return any(
            sym.get("type") == "CLASS" and sym.get("name") == class_name
            and sym.get("start_line", 0) <= location["line"] <= sym.get("end_line", 0)
            for sym in symbols
        )

    lookup_symbol.cache_clear = _lookup_symbol_cached.cache_clear   # type: ignore[attr-defined]
    lookup_symbol.cache_info = _lookup_symbol_cached.cache_info     # type: ignore[attr-defined]

    @functools.lru_cache(maxsize=512)
    def _lookup_word_cached(self, word: str) -> list[dict]:
        """Word-level reverse-index lookup.

        Returns [{'file': str, 'line': int}] for all occurrences of *word*
        in symbol names, docstrings, and inline comments.  Sorted by
        file path for deterministic output.

        Falls back to lookup_symbol() if no word-index entry found, so
        callers can use this as the single lookup entry point.
        """
        word_lower = word.lower()
        entries = self.index_data.get("word_reverse_index", {}).get(word_lower, [])
        if not entries:
            # fallback: exact symbol name match (unfiltered: the caller filters)
            return self._lookup_symbol_cached(word)
        results = [{"file": f, "line": l} for f, l in entries]
        results.sort(key=lambda x: x["file"])
        return results

    def lookup_word(self, word: str) -> list[dict]:
        """Word-level lookup with tombstoned files filtered out (see ``lookup_symbol``)."""
        return _visible(self._lookup_word_cached(word))

    lookup_word.cache_clear = _lookup_word_cached.cache_clear   # type: ignore[attr-defined]
    lookup_word.cache_info = _lookup_word_cached.cache_info     # type: ignore[attr-defined]

    def faiss_meta_stats(self) -> dict:
        """Report live-vs-retained FAISS metadata records.

        ``faiss_meta`` is positional: ``faiss_id`` IS the list index, and
        ``semantic_search_code`` resolves a hit as ``faiss_meta[fid]``. That
        makes the list append-only — entries for renamed-away or deleted
        symbols cannot be popped without renumbering every id after them, so
        they accumulate on every reindex. The vectors are removed (via
        ``remove_ids``) so the dead records are unreachable, not incorrect, but
        they grow ast_metadata.json without bound. See COGNIREPO-D-B.
        """
        live = {
            s["faiss_id"]
            for f in self.index_data.get("files", {}).values()
            for s in f.get("symbols", [])
            if s.get("faiss_id", -1) >= 0
        }
        retained = len(self.faiss_meta)
        # Count only ids that actually address a retained record. A symbol can
        # carry a faiss_id past the end of the list (a dangling reference left
        # by a partial write); counting it as live would mask real dead records.
        addressable = {fid for fid in live if 0 <= fid < retained}
        dead = retained - len(addressable)
        dangling = len(live) - len(addressable)
        ntotal = int(self.faiss_index.ntotal) if self.faiss_index is not None else 0
        return {
            "live": len(addressable),
            "retained": retained,
            "ntotal": ntotal,
            "dead": dead,
            "dangling": dangling,
            "dead_ratio": round(dead / retained, 4) if retained else 0.0,
        }

    def compact_if_dead(self, threshold: int = 25) -> bool:
        """``compact_faiss()`` once ``threshold`` dead/dangling metadata rows have piled up.

        Compaction reconstructs every live vector, so it is gated rather than run on each save.
        Used by ``index-repo --files`` after a tombstone purge (the watcher has its own gate).
        """
        stats = self.faiss_meta_stats()
        if stats["dead"] + stats["dangling"] < threshold:
            return False
        self.compact_faiss()
        return True

    def compact_faiss(self) -> dict:
        """Rebuild the FAISS index + metadata keeping only live symbol records.

        Renumbers ``faiss_id`` densely from 0 and rewrites each symbol's
        ``faiss_id`` in ``index_data`` so the positional invariant
        ``faiss_meta[fid]`` still holds. Vectors are recovered with
        ``reconstruct()`` — IndexIDMap2 stores them, so no re-embedding is
        needed and compaction costs no model time.

        Returns the before/after stats. A no-op (and cheap) when nothing is dead.
        """
        before = self.faiss_meta_stats()
        if self.faiss_index is None or (before["dead"] == 0 and before["dangling"] == 0):
            return {"before": before, "after": before, "compacted": False}

        # old_id -> the symbol dicts that point at it (usually exactly one)
        holders: dict[int, list[dict]] = {}
        for file_data in self.index_data.get("files", {}).values():
            for sym in file_data.get("symbols", []):
                fid = sym.get("faiss_id", -1)
                if fid >= 0:
                    holders.setdefault(int(fid), []).append(sym)

        inner = faiss.IndexFlatL2(384)
        new_index = faiss.IndexIDMap2(inner)
        new_meta: list[dict] = []
        dropped = 0

        for old_id in sorted(holders):
            if old_id >= len(self.faiss_meta):
                # Dangling: addresses past the end of the metadata list.
                for sym in holders[old_id]:
                    sym["faiss_id"] = -1
                dropped += 1
                continue
            try:
                vec = self.faiss_index.reconstruct(int(old_id))
            except Exception:  # pylint: disable=broad-except
                # Vector already removed (remove_ids) but a symbol still cites
                # the id — drop the reference rather than carry a dangling one.
                for sym in holders[old_id]:
                    sym["faiss_id"] = -1
                dropped += 1
                continue
            new_id = len(new_meta)
            new_index.add_with_ids(
                np.array([vec], dtype="float32"),
                np.array([new_id], dtype=np.int64),
            )
            new_meta.append(self.faiss_meta[old_id])
            for sym in holders[old_id]:
                sym["faiss_id"] = new_id

        self.faiss_index = new_index
        self.faiss_meta = new_meta
        after = self.faiss_meta_stats()
        log.info(
            "compact_faiss: %d -> %d metadata records (%d dangling id(s) cleared)",
            before["retained"], after["retained"], dropped,
        )
        return {"before": before, "after": after, "compacted": True, "dropped": dropped}

    def _dirty(self) -> dict:
        """The dirty-file map (created lazily: some callers build an indexer via ``__new__``)."""
        return self.__dict__.setdefault("_dirty_files", {})

    def remove_file(self, rel_path: str) -> set[str]:
        """Remove one file from every store this indexer owns (in memory; the caller saves).

        FAISS vectors (symbols and the file summary), graph nodes and edges, and the
        ``index_data["files"]`` record go; ``note_file_removed`` makes rebase-on-save delete the
        file from a newer on-disk copy too. Returns the symbol names the file defined, for scoped
        call-stub resolution. Shared by the watcher and ``index-repo --files`` so they cannot drift.
        """
        existing = self.index_data.get("files", {}).get(rel_path, {})
        names = {s["name"] for s in existing.get("symbols", [])}
        ids = {s["faiss_id"] for s in existing.get("symbols", []) if s.get("faiss_id", -1) >= 0}
        ids |= {i for i, m in enumerate(getattr(self, "faiss_meta", []))
                if m.get("source") == "file_summary" and m.get("file") == rel_path}
        if ids and self.faiss_index is not None:
            try:
                self.faiss_index.remove_ids(np.array(sorted(ids), dtype=np.int64))
            except Exception as exc:  # pylint: disable=broad-except
                log.warning("FAISS remove_ids failed for %s: %s", rel_path, exc)
        if not getattr(self, "_skip_graph", False):
            self.graph.remove_file_nodes(rel_path)
        self.index_data.get("files", {}).pop(rel_path, None)
        self.note_file_removed(rel_path)
        return names

    def purge_tombstones(self, *, grace: "float | None" = None, root: "str | None" = None) -> set[str]:
        """Purge tombstoned files whose grace window has passed (COGNIREPO-169). Caller saves.

        A tombstone whose file is back on disk is cleared instead (it was an atomic save or a
        branch switch). Returns the symbol names removed, for call-stub resolution. Call ``finish_tombstones()`` after saving.
        """
        names: set[str] = set()
        purged: list[str] = []
        revived: list[str] = []
        base = root or self.index_data.get("repo_root") or os.getcwd()
        for rel in _tombstones.expired(grace):
            if os.path.exists(os.path.join(base, rel)):
                revived.append(rel)
                continue
            names |= self.remove_file(rel)
            purged.append(rel)
        if purged or revived:
            self._build_reverse_index()
            self.index_data["total_symbols"] = sum(
                len(f.get("symbols", [])) for f in self.index_data.get("files", {}).values()
            )
        if names:
            self._resolve_call_stubs(names=names)
        # Cleared by finish_tombstones() AFTER the caller saves: if the save fails the tombstone
        # must survive, or the half-purged file would be served again.
        self.__dict__.setdefault("_tombstones_done", []).extend(purged + revived)
        return names

    def finish_tombstones(self) -> None:
        """Drop the tombstones ``purge_tombstones`` handled; call once the stores are saved."""
        done = self.__dict__.pop("_tombstones_done", [])
        _tombstones.clear(done)

    def note_file_removed(self, rel_path: str) -> None:
        """Record that ``rel_path`` was removed from this instance's index (for rebase-on-save)."""
        self._dirty()[rel_path] = "del"

    def get_symbol_table(self, file_path: str) -> SymbolTable:
        """Return a SymbolTable for bisect-based line-range queries."""
        return build_symbol_table_from_index(file_path, self.index_data)

    def free_large_objects(self) -> None:
        """Free FAISS index, AST symbol dicts, and pending embeds from RAM.

        Call after save() completes and before kg.save() to reduce RSS peak
        on large repos. Frees ~400–700 MB that would otherwise cause the
        circuit breaker to fire during graph serialization.
        """
        import gc  # pylint: disable=import-outside-toplevel
        self.faiss_index = None
        self.faiss_meta = []
        self.index_data = {
            "files": {}, "reverse_index": {},
            "repo_root": self.index_data.get("repo_root", ""),
            "indexed_at": self.index_data.get("indexed_at", ""),
            "full_indexed_at": self.index_data.get("full_indexed_at", ""),
        }
        self._pending_embeds = []  # pylint: disable=attribute-defined-outside-init
        gc.collect()

    # ── persistence ───────────────────────────────────────────────────────────

    @staticmethod
    def _atomic_json_dump(obj, path: str) -> None:
        """Write JSON to a unique tmp file then os.replace() into place.

        The tmp filename MUST be unique per writer. A deterministic
        `path + ".tmp"` is shared by every concurrent writer — two watcher
        flush threads, a second `cognirepo serve`, or the background
        `index-repo --changed-only` that graph_stats spawns — which produced
        two distinct failures (COGNIREPO-D13):

          1. loud: writer B's os.replace() raises FileNotFoundError because
             writer A already renamed the shared tmp away;
          2. silent: writer B's open(tmp, "w") truncates the file A is
             mid-json.dump() into, and A then fsyncs and promotes a partial
             JSON into place — the "parse error at char 73M on a
             large-monorepo ast_index.json" this function was written to fix.

        mkstemp() in the destination directory gives every writer its own
        scratch file, so the only shared operation is the atomic rename. The
        recipe now lives in core/config/atomic.py (COGNIREPO-134).
        Callers that need the *group* of index files to be mutually
        consistent must additionally hold store_lock() — see save().
        """
        atomic_json_dump(path, obj, indent=2)

    #: scratch files younger than this may belong to a live writer (COGNIREPO-135)
    _STALE_TMP_MIN_AGE_SECS = 600

    @staticmethod
    def _sweep_stale_tmp(path: str, min_age: float = 600) -> None:
        """Delete orphaned `<path>.*.tmp` scratch files left by a crashed write.

        _atomic_json_dump() cleans up its own tmp on failure, but a SIGKILL
        or power loss mid-write can still strand one. Also removes the legacy
        fixed-name `<path>.tmp` from before D13.

        Only files older than ``min_age`` seconds are removed: a younger one may be a
        live writer's scratch file, and deleting it makes that writer's os.replace()
        raise FileNotFoundError (COGNIREPO-135). load() calls this under store_lock.
        """
        directory = os.path.dirname(path) or "."
        base = os.path.basename(path)
        try:
            entries = os.listdir(directory)
        except OSError:
            return
        now = time.time()
        for name in entries:
            if name == base + ".tmp" or (name.startswith(base + ".") and name.endswith(".tmp")):
                full = os.path.join(directory, name)
                try:
                    if now - os.stat(full).st_mtime < min_age:
                        continue
                    os.unlink(full)
                    log.debug("removed orphaned index scratch file %s", name)
                except OSError:
                    pass

    def _sweep_stale_tmp_locked(self) -> None:
        """Sweep old scratch files, but only if store_lock is free right now (never block a
        reader on a writer, never delete anything unlocked)."""
        try:
            from core.config.lock import store_lock  # pylint: disable=import-outside-toplevel
            from filelock import Timeout  # pylint: disable=import-outside-toplevel
            with store_lock(timeout=0):
                self._sweep_stale_tmp(_ast_index_file(), self._STALE_TMP_MIN_AGE_SECS)
                self._sweep_stale_tmp(_ast_meta_file(), self._STALE_TMP_MIN_AGE_SECS)
        except (ImportError, Timeout, OSError):
            pass  # lock busy or unavailable: skip — the sweep is housekeeping, not correctness

    @staticmethod
    def _read_json_or_default(path: str, default):
        """Read JSON without touching the file. Returns ``(value, error)``.

        A reader must never rename or overwrite an unreadable file (COGNIREPO-135): the
        failure may be a concurrent writer. Retries briefly; on persistent failure returns
        ``(default, StoreUnreadableError)`` so the caller can refuse to persist the default.
        """
        def _read():
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        try:
            return read_retry(path, _read), None
        except StoreUnreadableError as exc:
            log.warning("%s is unreadable (%s); using an empty value in memory and leaving "
                        "the file untouched.", os.path.basename(path), exc.reason)
            return default, exc

    def _resolve_load_errors(self) -> None:
        """Writer-side gate, called by save() under store_lock.

        Refuses to overwrite a store that failed to load: the in-memory fallback is empty and
        saving it would destroy a file that was merely unreadable (concurrent writer, partial
        read). Only a file that stays unreadable AND unchanged is quarantined (bytes kept in
        ``<file>.corrupt-<ts>``), after which the fresh state may be written. A FAISS binary
        built for another platform is moved to ``.stale`` here — by the writer, not on load.
        """
        errors = getattr(self, "_load_errors", None) or {}
        for path, exc in list(errors.items()):
            if path.endswith(".index"):
                def _readable(p=path) -> bool:
                    try:
                        faiss.read_index(p)
                        return True
                    except Exception:  # pylint: disable=broad-except
                        return False
            else:
                def _readable(p=path) -> bool:
                    try:
                        with open(p, encoding="utf-8") as f:
                            json.load(f)
                        return True
                    except Exception:  # pylint: disable=broad-except
                        return False
            if _readable():
                raise StoreUnreadableError(
                    path, "store failed to load but is readable now (transient) — reload and retry")
            if quarantine_if_stably_corrupt(path, _readable) is None:
                raise exc
            del errors[path]
        if getattr(self, "_faiss_platform_mismatch", False):
            if os.path.exists(_ast_faiss_file()):
                try:
                    os.replace(_ast_faiss_file(), _ast_faiss_file() + ".stale")
                except OSError:
                    pass
            self._faiss_platform_mismatch = False

    def save(self) -> None:
        """Persist AST index, FAISS index, and metadata to disk.
        Also writes manifest.json with git SHA, platform info, and checksums
        so `cognirepo verify-index` can detect staleness or corruption later.

        Holds store_lock() across the whole group (ast_index.json, ast.index,
        ast_metadata.json, manifest.json). Per-file atomic renames alone are
        not enough: without the lock, two processes can interleave their four
        renames and leave manifest.json's checksums describing a different
        ast_index.json than the one on disk, so `verify-index` reports
        corruption that never actually happened. KnowledgeGraph.save() has
        always taken this lock; ASTIndexer.save() did not. See COGNIREPO-D13.
        """
        # Resolved BEFORE the lock: a subprocess must not run while other processes wait on it.
        # (If another writer moved HEAD in between, the manifest still records the HEAD that was
        # current when this save began - which is what the index we are writing was built from.)
        git_commit = _git_head(self.index_data.get("repo_root") or None)
        with _store_lock_or_null():
            self._resolve_load_errors()
            os.makedirs(os.path.dirname(_ast_index_file()), exist_ok=True)
            # COGNIREPO-139: another process (index-repo, a second watcher) may have saved since
            # we last synced. Writing our private copy would silently drop its files, so rebase
            # our own changes onto what is on disk first (the graph does the same in its save()).
            if self._is_stale_vs_disk():
                self._rebase_onto_disk_locked()
            # Stamp every persist, not just full index_repo() runs. Without
            # this the watcher's incremental path leaves `indexed_at` frozen
            # at the last full index while the file mtime advances, so
            # graph_stats reported "last indexed 2h ago" and
            # "index_age_minutes: 0" in the same payload. See COGNIREPO-D14.
            self.index_data["indexed_at"] = _now()
            self._ensure_faiss()
            repo_root = self.index_data.get("repo_root") or None
            file_count = len(self.index_data.get("files", {}))
            symbol_count = self.index_data.get("total_symbols", len(self.faiss_meta))

            # COGNIREPO-140: publish the four files as ONE generation. Per-file atomic renames
            # left a window in which a lock-free reader paired the new ast_index.json with the
            # old ast.index / ast_metadata.json and recorded that as current. The manifest is
            # written into the generation too, so it always describes the files beside it.
            _ast_gen_store().publish(
                {
                    "ast_index.json": lambda p: self._atomic_json_dump(self.index_data, p),
                    "ast.index": lambda p: faiss.write_index(self.faiss_index, p),
                    "ast_metadata.json": lambda p: self._atomic_json_dump(self.faiss_meta, p),
                },
                finalize=lambda d: _write_manifest(
                    repo_root=repo_root, symbol_count=symbol_count, file_count=file_count,
                    git_commit=git_commit, group_dir=d,
                    vector_count=int(self.faiss_index.ntotal) if self.faiss_index is not None else 0),
                mirror={
                    "ast_index.json": _ast_index_file(),
                    "ast.index": _ast_faiss_file(),
                    "ast_metadata.json": _ast_meta_file(),
                    "manifest.json": _manifest_file(),
                },
            )

            # Adopt our own write as the freshness baseline so reload_if_changed()
            # doesn't bounce the writer's in-memory state back off disk.
            self._disk_stamp = self._stat_stamp(_ast_index_file())
            self._disk_path = _ast_index_file()
            self._dirty().clear()

    def _is_stale_vs_disk(self) -> bool:
        """True if ast_index.json was rewritten by someone else since this instance last synced."""
        if not getattr(self, "_loaded", False) and getattr(self, "_disk_stamp", None) is None:
            return False                 # never synced: a fresh build, not a stale copy
        disk_path = getattr(self, "_disk_path", None)
        if disk_path is not None and disk_path != _ast_index_file():
            return False                 # repointed at another repo by _repo_ctx()
        current = self._stat_stamp(_ast_index_file())
        return current is not None and current != getattr(self, "_disk_stamp", None)

    def _rebase_onto_disk_locked(self) -> None:
        """Re-apply this instance's per-file changes onto the newer on-disk index. Caller holds the lock.

        Compare-and-swap, then redo (the same idea as ``KnowledgeGraph.save()``): load the current
        disk state, then for every file THIS instance changed (``_dirty_files``) replace that
        file's record — and its vectors — in the disk state. Files only the other writer touched
        are kept untouched, so both writers' work survives.

        FAISS ids are positional (``faiss_id`` is the ``faiss_meta`` index) but the store is an
        ``IndexIDMap2`` that never reuses an id, so a transplanted vector simply gets the next id
        (``len(meta)``) in the disk state and its symbol records are renumbered to match. Vectors
        are read back out of this instance's index with ``reconstruct`` — no re-embedding.
        Limits: a ``compact_faiss()`` done on the stale copy is discarded (the next one redoes it),
        and if either side has an unusable FAISS binary the vectors of dirty files are dropped
        (``faiss_id = -1``) rather than mixed.
        """
        fresh = ASTIndexer(graph=self.graph)
        fresh.load()
        fresh._resolve_load_errors()  # pylint: disable=protected-access  # quarantine/raise exactly as save() does

        dirty = dict(self._dirty())
        files = fresh.index_data.setdefault("files", {})
        fresh._ensure_faiss()  # pylint: disable=protected-access
        new_index, new_meta = fresh.faiss_index, list(fresh.faiss_meta)
        vectors_ok = (
            new_index is not None and self.faiss_index is not None
            and not getattr(self, "_faiss_platform_mismatch", False)
            and not getattr(fresh, "_faiss_platform_mismatch", False)
        )

        def _summary_ids(meta: list, rels: set) -> dict:
            """file -> every file-summary vector id recorded for it (oldest first)."""
            out: dict = {}
            for fid, m in enumerate(meta):
                if m.get("source") == "file_summary" and m.get("file") in rels:
                    out.setdefault(m["file"], []).append(fid)
            return out

        rels = set(dirty)
        mine_summary = _summary_ids(self.faiss_meta, rels) if vectors_ok else {}
        theirs_summary = _summary_ids(new_meta, rels) if vectors_ok else {}

        def _vector(fid: int):
            try:
                return self.faiss_index.reconstruct(int(fid)).reshape(1, -1)
            except Exception:  # pylint: disable=broad-except   # removed / out of range
                return None

        def _transplant(meta_rec: dict, fid: int) -> int:
            vec = _vector(fid) if vectors_ok and 0 <= fid < len(self.faiss_meta) else None
            if vec is None:
                return -1
            new_id = len(new_meta)
            new_index.add_with_ids(vec.astype("float32"), np.array([new_id], dtype=np.int64))
            new_meta.append(meta_rec)
            return new_id

        for rel, op in dirty.items():
            old = files.get(rel) or {}
            stale_ids = [s["faiss_id"] for s in old.get("symbols", []) if s.get("faiss_id", -1) >= 0]
            # index_file() never removed a file's previous summary vector, so there can be several;
            # the replaced file must not keep any of them live.
            stale_ids.extend(theirs_summary.get(rel, []))
            if stale_ids and vectors_ok:
                try:
                    new_index.remove_ids(np.array(stale_ids, dtype=np.int64))
                except Exception:  # pylint: disable=broad-except
                    pass
            mine = self.index_data.get("files", {}).get(rel)
            if op == "del" or mine is None:
                files.pop(rel, None)
                continue
            rec = copy.deepcopy(mine)
            for sym in rec.get("symbols", []):
                fid = sym.get("faiss_id", -1)
                sym["faiss_id"] = (
                    _transplant(self.faiss_meta[fid], fid)
                    if fid >= 0 and fid < len(self.faiss_meta) else -1
                )
            if rel in mine_summary:                         # newest summary only
                _transplant(self.faiss_meta[mine_summary[rel][-1]], mine_summary[rel][-1])
            files[rel] = rec

        if vectors_ok and getattr(new_index, "d", None) == getattr(self.faiss_index, "d", None):
            n_before = len(new_meta)
            try:        # an enrichment: never let it abort the save
                self._carry_local_vectors(files, rels, new_index, new_meta)
            except Exception as exc:  # pylint: disable=broad-except
                log.warning("ast index rebase: could not carry locally embedded vectors (%s)", exc)
                try:                                          # undo: meta must stay aligned with the index
                    new_index.remove_ids(np.arange(n_before, len(new_meta), dtype=np.int64))
                except Exception:  # pylint: disable=broad-except
                    pass
                del new_meta[n_before:]
                for rec in files.values():
                    for sym in rec.get("symbols", []):
                        if sym.get("faiss_id", -1) >= n_before:
                            sym["faiss_id"] = -1

        merged = fresh.index_data
        merged["indexed_at"] = self.index_data.get("indexed_at", merged.get("indexed_at"))
        for key in ("repo_root", "full_indexed_at"):
            if not merged.get(key) and self.index_data.get(key):
                merged[key] = self.index_data[key]
        log.info("ast index rebased onto newer on-disk state (%d locally changed file(s) re-applied)", len(dirty))
        self.index_data = merged
        self.faiss_index, self.faiss_meta = new_index, new_meta
        self._build_reverse_index()
        self.index_data["total_symbols"] = sum(
            len(f.get("symbols", [])) for f in self.index_data["files"].values()
        )
        self._disk_stamp = fresh._disk_stamp  # pylint: disable=protected-access

    def _carry_local_vectors(self, files: dict, skip_rels: set, new_index, new_meta: list) -> int:
        """Carry vectors this instance holds for UNCHANGED files that the on-disk state lacks (COG-133).

        Tier 2 embedding and the file-summary job each add vectors to files they never mark dirty,
        so when the other one saved first, the dirty-file rebase dropped them and nothing retried.
        A vector is carried only when the file is byte-identical on both sides (same ``sha256``
        and symbol list) and the disk state has no live vector for it: a symbol whose ``faiss_id``
        is unset or dead, or a ``file``/``file_summary`` vector with no live counterpart. Disk
        vectors always win, files in *skip_rels* were already re-applied by the caller, and files
        the other writer changed or removed are left alone, so nothing stale is resurrected.
        Returns the number of vectors carried; ids are appended to *new_meta* in order.
        """
        try:
            live = set(faiss.vector_to_array(new_index.id_map).tolist())
        except Exception:  # pylint: disable=broad-except
            log.debug("ast index rebase: cannot list live vector ids; not carrying local vectors")
            return 0                # cannot tell which disk vectors are live: carry nothing rather than guess
        theirs_keys = {(m.get("source"), m.get("file")) for i, m in enumerate(new_meta)
                       if i in live and m.get("source") in ("file", "file_summary")}
        pending: list = []        # (new_id, vector) in new_meta order

        def _take(meta_rec: dict, fid: int) -> int:
            try:
                vec = self.faiss_index.reconstruct(int(fid)).reshape(1, -1)
            except Exception:  # pylint: disable=broad-except   # removed / out of range
                return -1
            new_id = len(new_meta)
            new_meta.append(meta_rec)
            pending.append((new_id, vec))
            return new_id

        mine_files = self.index_data.get("files", {})
        symbol_ids: set = set()
        for rel, mine in mine_files.items():
            symbol_ids.update(s.get("faiss_id", -1) for s in mine.get("symbols", []))
        for rel, mine in mine_files.items():
            theirs = files.get(rel)
            if rel in skip_rels or theirs is None or not mine.get("sha256") \
                    or theirs.get("sha256") != mine.get("sha256"):
                continue
            m_syms, t_syms = mine.get("symbols", []), theirs.get("symbols", [])
            if len(m_syms) != len(t_syms):
                continue
            for m_sym, t_sym in zip(m_syms, t_syms):
                m_fid, t_fid = m_sym.get("faiss_id", -1), t_sym.get("faiss_id", -1)
                if not 0 <= m_fid < len(self.faiss_meta) or m_sym.get("name") != t_sym.get("name"):
                    continue
                if 0 <= t_fid < len(new_meta) and t_fid in live:
                    continue
                new_id = _take(self.faiss_meta[m_fid], m_fid)
                if new_id >= 0:
                    t_sym["faiss_id"] = new_id
        newest: dict = {}                       # (source, file) -> newest local vector id
        for fid, m in enumerate(self.faiss_meta):
            if m.get("source") in ("file", "file_summary") and fid not in symbol_ids:
                newest[(m["source"], m.get("file"))] = fid
        for (source, rel), fid in newest.items():
            theirs, mine = files.get(rel), mine_files.get(rel)
            if (rel in skip_rels or theirs is None or mine is None or (source, rel) in theirs_keys
                    or not mine.get("sha256") or theirs.get("sha256") != mine.get("sha256")):
                continue
            _take(self.faiss_meta[fid], fid)
        if pending:
            new_index.add_with_ids(
                np.vstack([v for _, v in pending]).astype("float32"),
                np.array([i for i, _ in pending], dtype=np.int64),
            )
            log.info("ast index rebase carried %d locally embedded vector(s) the disk state lacked", len(pending))
        return len(pending)

    def load(self) -> None:
        """Load existing index from disk. Silently does nothing if not present.

        Checks manifest.json for platform compatibility before loading the
        FAISS binary.  If the binary was built on a different arch or FAISS
        version, a warning is logged and the stale binary is renamed to
        .stale so it is not used.  The caller should trigger a re-index.
        """
        # Platform compat check: read manifest before loading FAISS binary
        if os.path.exists(_manifest_file()):
            try:
                with open(_manifest_file(), encoding="utf-8") as f:
                    manifest = json.load(f)
                if not _check_platform_compat(manifest):
                    recorded = manifest.get("platform", {})
                    log.warning(
                        "Index was built on %s/%s but running on %s/%s. "
                        "The FAISS binary is not portable — skipping load. "
                        "Re-run `cognirepo index-repo .` to rebuild.",
                        recorded.get("arch"), recorded.get("faiss"),
                        platform.machine(), faiss.__version__,
                    )
                    # Do NOT rename the binary here: load() runs in readers (MCP server) too.
                    # The next save() — a writer, under store_lock — moves it to .stale.
                    self._faiss_platform_mismatch = True  # pylint: disable=attribute-defined-outside-init
                    self._ensure_faiss()
                    self._loaded = True
                    self._disk_stamp = self._stat_stamp(_ast_index_file())
                    self._disk_path = _ast_index_file()
                    return
            except (OSError, json.JSONDecodeError):
                pass  # manifest absent or unreadable — proceed normally

        # Sample the stamp BEFORE reading. If a writer lands mid-load we adopt
        # the older stamp and reload_if_changed() picks up the newer file on the
        # next call, rather than caching a half-read state as current.
        stamp = self._stat_stamp(_ast_index_file())
        self._disk_path = _ast_index_file()

        # Clear scratch files stranded by a hard kill mid-write (COGNIREPO-D13) — only old
        # ones, and only while holding the lock (never delete a live writer's scratch file).
        self._sweep_stale_tmp_locked()

        # COGNIREPO-135: loading never renames or rewrites anything. Failures are recorded
        # and save() decides (see _resolve_load_errors).
        self._load_errors: dict[str, StoreUnreadableError] = {}  # pylint: disable=attribute-defined-outside-init
        # COGNIREPO-140: all three files come from one generation (a snapshot), never a mix.
        idx_path, faiss_path, meta_path = _group_paths()
        if os.path.exists(idx_path):
            loaded, err = self._read_json_or_default(idx_path, None)
            if err is not None:
                self._load_errors[idx_path] = err
            elif loaded is not None:
                self.index_data = loaded
        if os.path.exists(faiss_path):
            try:
                self.faiss_index = read_retry(
                    faiss_path, lambda: faiss.read_index(faiss_path),
                    retry_on=(Exception,),
                )
            except StoreUnreadableError as exc:
                log.warning(
                    "ast.index could not be loaded (%s). Starting with an empty in-memory "
                    "index; the file is left untouched. Re-run `cognirepo index-repo .` "
                    "to rebuild.", exc.reason,
                )
                self._load_errors[faiss_path] = exc
                self._ensure_faiss()
        else:
            self._ensure_faiss()
        if os.path.exists(meta_path):
            meta, err = self._read_json_or_default(meta_path, [])
            if err is not None:
                self._load_errors[meta_path] = err
            self.faiss_meta = meta
        self._loaded = True
        self._dirty().clear()
        self._disk_stamp = stamp
