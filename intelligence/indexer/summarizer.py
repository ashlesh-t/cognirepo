# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Hierarchical Summarization Engine — 100% local, zero API calls.

Builds a structured summary tree from the existing AST index:
  - Level 1: File summaries  (symbols + docstrings already in ast_index.json)
  - Level 2: Directory summaries  (rolled up from children)
  - Level 3: Repository summary   (rolled up from directories)

Each summary is also embedded into FAISS so `architecture_overview` queries
hit the same vector index as code symbols — no separate search path needed.

No LLM. No API key. Runs in < 1 second on most repos.
"""
import json
import os
import logging
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable
from core.config.atomic import atomic_json_dump

logger = logging.getLogger(__name__)

# Path fragment patterns that identify test/benchmark/example code.
# Symbols whose source file contains any of these substrings are excluded
# from "key classes/functions" rankings so noise like WideDeepModel or
# TestBoilerplate don't surface as architecture-level symbols.
_TEST_PATH_PATTERNS = (
    "/test/", "/tests/", "_test.", "_test/",
    "/bench/", "/benchmark/", "/benchmarks/",
    "/example/", "/examples/",
    "/fixture/", "/fixtures/",
    "/mock/", "/mocks/",
    "/stub/", "/stubs/",
    "test_", "bench_",
)

# Name prefixes/suffixes that mark a class or function as test/mock infrastructure.
# Checked at the symbol level so TestBoilerplate in lib/utils.py is still filtered.
_TEST_NAME_PREFIXES = ("Test", "test_", "Mock", "Stub", "Fake", "Fixture", "Benchmark")
_TEST_NAME_SUFFIXES = ("Test", "_test", "Mock", "Tests")
# Common test base classes — if a class inherits from one of these it's a test class.
_TEST_BASE_CLASSES = frozenset({"TestCase", "unittest.TestCase", "SimpleTestCase",
                                 "TransactionTestCase", "LiveServerTestCase"})


def _normalize_scope_prefix(scope: str, project_root: str = ".") -> str:
    """Resolve and validate a scope directory against project_root.

    Returns '' when scope resolves to project_root itself (e.g. '.'),
    or a forward-slash prefix ending with '/' (e.g. 'pkg/sub/').
    Raises ValueError if the path escapes project_root or is not an existing
    directory.
    """
    root_real = os.path.realpath(project_root)
    scope_path = scope.replace("\\", os.sep)
    candidate = (
        scope_path
        if os.path.isabs(scope_path)
        else os.path.join(root_real, scope_path)
    )
    target_real = os.path.realpath(candidate)

    try:
        common_root = os.path.commonpath([root_real, target_real])
        within_root = os.path.normcase(common_root) == os.path.normcase(root_real)
    except ValueError:
        # Different drives on Windows
        within_root = False

    if not within_root:
        raise ValueError(f"Scope '{scope}' is outside repository root '{project_root}'.")
    if not os.path.isdir(target_real):
        raise ValueError(f"Scope '{scope}' is not an existing directory.")

    rel = os.path.relpath(target_real, root_real).replace("\\", "/")
    return "" if rel == "." else f"{rel.strip('/')}/"


def _is_test_path(rel_path: str) -> bool:
    """Return True if rel_path looks like a test/benchmark/example file."""
    p = rel_path.replace("\\", "/").lower()
    # Catch _test.go and _test.py style files (Go/Python test conventions)
    if p.endswith("_test.go") or p.endswith("_test.py"):
        return True
    return any(pat in p for pat in _TEST_PATH_PATTERNS)


def _is_test_symbol(name: str, sym: dict | None = None) -> bool:
    """Return True if a symbol name or its bases mark it as test/mock code."""
    if any(name.startswith(p) for p in _TEST_NAME_PREFIXES):
        return True
    if any(name.endswith(s) for s in _TEST_NAME_SUFFIXES):
        return True
    # Check inherited base classes (Python unittest-style)
    if sym:
        bases = sym.get("bases", [])
        if isinstance(bases, list) and any(b in _TEST_BASE_CLASSES for b in bases):
            return True
    return False


def _first_sentence(text: str) -> str:
    """Extract the first meaningful sentence from a docstring."""
    if not text:
        return ""
    # strip triple-quote noise
    text = text.strip().strip('"\'').strip()
    # take up to first period or newline
    for sep in (".\n", "\n\n", ". ", "\n"):
        idx = text.find(sep)
        if 0 < idx < 200:
            return text[: idx + 1].strip()
    return text[:160].strip()


def _build_file_summary(rel_path: str, file_data: dict) -> dict:
    """Build a structured summary for one file from its AST record.

    Returns a dict with: path, language, classes, functions, constants,
    purpose (from first docstring), line_count, symbol_count.
    """
    symbols = file_data.get("symbols", [])
    language = file_data.get("language", "unknown")

    classes: list[str] = []
    functions: list[str] = []
    constants: list[str] = []
    purpose = ""

    for sym in symbols:
        stype = sym.get("type", "")
        name = sym.get("name", "")
        doc = sym.get("docstring", "") or ""

        if stype == "CLASS":
            # Exclude test/mock/fixture classes by name and base class
            if not _is_test_symbol(name, sym):
                classes.append(name)
                if not purpose:
                    purpose = _first_sentence(doc)
        elif stype == "FUNCTION":
            # skip dunders for the summary (keep API surface clean)
            if not (name.startswith("__") and name.endswith("__")):
                if not _is_test_symbol(name):
                    functions.append(name)
            if not purpose:
                purpose = _first_sentence(doc)
        elif stype in ("CONSTANT", "VARIABLE"):
            if name.isupper():  # only module-level constants
                constants.append(name)

    # line count approximation from last symbol
    line_count = 0
    if symbols:
        line_count = max(s.get("end_line", 0) for s in symbols)

    return {
        "path": rel_path,
        "language": language,
        "purpose": purpose,
        "classes": classes[:10],
        "functions": functions[:15],
        "constants": constants[:8],
        "symbol_count": len(symbols),
        "line_count": line_count,
        # human-readable one-liner for architecture_overview output
        "summary": _format_file_oneliner(rel_path, purpose, classes, functions),
    }


def _format_file_oneliner(
    rel_path: str,
    purpose: str,
    classes: list[str],
    functions: list[str],
) -> str:
    parts = [f"`{rel_path}`"]
    if purpose:
        parts.append(f"— {purpose}")
    if classes:
        parts.append(f"  Classes: {', '.join(classes[:5])}")
    if functions:
        parts.append(f"  Functions: {', '.join(functions[:8])}")
    return " ".join(parts)


def _build_dir_summary(rel_dir: str, child_file_summaries: list[dict]) -> dict:
    """Roll up file summaries into a directory-level summary."""
    all_classes: list[str] = []
    all_functions: list[str] = []
    file_count = len(child_file_summaries)
    languages: dict[str, int] = defaultdict(int)

    source_files = [fs for fs in child_file_summaries if not _is_test_path(fs.get("path", ""))]
    # Fall back to all files only if directory is entirely test code (e.g. tests/)
    ranking_files = source_files if source_files else child_file_summaries

    for fs in ranking_files:
        all_classes.extend(fs.get("classes", []))
        all_functions.extend(fs.get("functions", []))
    for fs in child_file_summaries:
        lang = fs.get("language", "")
        if lang and lang != "unknown":
            languages[lang] += 1

    top_classes = list(dict.fromkeys(all_classes))[:10]
    top_functions = list(dict.fromkeys(all_functions))[:15]
    dominant_lang = max(languages, key=languages.get) if languages else "unknown"

    label = rel_dir if rel_dir else "<root>"
    summary_parts = [f"`{label}/`", f"{file_count} file(s)"]
    if top_classes:
        summary_parts.append(f"Classes: {', '.join(top_classes[:5])}")
    if top_functions:
        summary_parts.append(f"Functions: {', '.join(top_functions[:8])}")

    return {
        "path": rel_dir,
        "file_count": file_count,
        "dominant_language": dominant_lang,
        "top_classes": top_classes,
        "top_functions": top_functions,
        "summary": " | ".join(summary_parts),
    }


def _build_repo_summary(repo_name: str, dir_summaries: list[dict], file_summaries: list[dict]) -> str:
    """Build the top-level repository summary string."""
    total_files = sum(d.get("file_count", 0) for d in dir_summaries)
    total_symbols = sum(f.get("symbol_count", 0) for f in file_summaries)

    # Collect classes/functions from non-test directories first.
    # Fall back to all dirs only if the repo is entirely test code.
    # Vendored third-party trees are never "key packages" of THIS repo —
    # without the filter, vendor/grpc and vendor/otel were reported as
    # top packages on Go repos.
    def _is_vendored(path: str) -> bool:
        parts = path.replace("\\", "/").split("/")
        return any(p in ("vendor", "third_party", "node_modules") for p in parts)

    source_dirs = [
        d for d in dir_summaries
        if not _is_test_path((d.get("path") or "") + "/")
        and not _is_vendored(d.get("path") or "")
    ]
    ranking_dirs = source_dirs if source_dirs else dir_summaries

    all_classes: list[str] = []
    all_functions: list[str] = []
    for d in ranking_dirs:
        all_classes.extend(d.get("top_classes", []))
        all_functions.extend(d.get("top_functions", []))

    top_classes = list(dict.fromkeys(all_classes))[:12]
    top_functions = list(dict.fromkeys(all_functions))[:15]
    top_dirs = [
        d["path"] for d in dir_summaries
        if d["path"] and not _is_vendored(d["path"])
    ][:8]

    lines = [
        f"Repository: {repo_name}",
        f"  {total_files} source files | {total_symbols} symbols",
    ]
    if top_dirs:
        lines.append(f"  Top packages: {', '.join(top_dirs)}")
    if top_classes:
        lines.append(f"  Key classes: {', '.join(top_classes[:8])}")
    if top_functions:
        lines.append(f"  Key functions: {', '.join(top_functions[:10])}")

    return "\n".join(lines)


class SummarizationEngine:
    def __init__(
        self,
        project_root: str = ".",
        *,
        progress_factory: Callable[[str, str, int], Any] | None = None,
        launch_progress_ui_fn: Callable[[], None] | None = None,
    ):
        self.project_root = os.path.abspath(project_root)
        # Interface-layer callbacks (interface.tools.bg_progress.TaskProgress /
        # launch_progress_ui) injected by callers to keep this module free of
        # upward `intelligence → interface` imports — see COGNIREPO-105.
        self._progress_factory = progress_factory
        self._launch_progress_ui_fn = launch_progress_ui_fn

    def summarize_file(
        self,
        rel_path: str,
        file_data: dict | None = None,
    ) -> dict:
        """Build a structured summary dict for one file.

        file_data: pre-loaded record from ast_index.json.
        If None, loads the indexer from disk (standalone use only).
        """
        if file_data is None:
            from intelligence.indexer.ast_indexer import ASTIndexer  # pylint: disable=import-outside-toplevel
            from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
            kg = KnowledgeGraph()
            indexer = ASTIndexer(graph=kg)
            indexer.load()
            file_data = indexer.index_data.get("files", {}).get(rel_path, {})
        return _build_file_summary(rel_path, file_data or {})

    # Repos with more files than this threshold skip inline summary embedding
    # and queue it as a background Tier-2 pass instead, to avoid blocking init
    # for 5-10+ minutes on large repos.
    _EMBED_INLINE_THRESHOLD = 2000

    def run_full_summarization(self, scope: str | None = None, embed: bool = True) -> dict:
        """
        Build the full summary tree from the local AST index.

        scope: optional directory prefix to restrict summarization (e.g. "pkg/").
               When provided, only files whose path starts with scope are processed.
               Existing summaries.json entries outside the scope are preserved.
        embed: embed file summaries into FAISS.  Automatically set to False for
               repos above _EMBED_INLINE_THRESHOLD files — a background pass is
               launched instead so init doesn't block for 5-10+ minutes.

        No LLM calls. No API key required. Pure local from ast_index.json.
        Also embeds file summary text into FAISS so architecture queries
        land in the same vector index as code symbols.

        Stores result in .cognirepo/index/summaries.json.
        """
        from intelligence.indexer.ast_indexer import ASTIndexer  # pylint: disable=import-outside-toplevel
        from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel

        # Load once — shared across all files
        kg = KnowledgeGraph()
        indexer = ASTIndexer(graph=kg)
        indexer.load()

        all_files = indexer.index_data.get("files", {})
        scope_prefix = (
            _normalize_scope_prefix(scope, self.project_root)
            if scope is not None
            else None
        )
        if not all_files:
            logger.warning("No indexed files — run 'cognirepo index-repo .' first.")
            return {"repo": "", "directories": {}, "files": {}}

        # Apply scope filter if requested
        if scope_prefix is not None:
            if scope_prefix:
                all_files = {
                    k: v
                    for k, v in all_files.items()
                    if k.replace("\\", "/").startswith(scope_prefix)
                }
            if not all_files:
                logger.warning("No indexed files under scope '%s'. Check the path.", scope)
                return {"repo": "", "directories": {}, "files": {}}
            print(f"Summarizing {len(all_files)} files under scope '{scope}'…")
        else:
            print(f"Building summaries for {len(all_files)} indexed files (local, no API)…")
        try:
            from tqdm import tqdm as _tqdm  # pylint: disable=import-outside-toplevel
        except ImportError:
            _tqdm = None

        def _maybe_tqdm(iterable, **kwargs):
            return _tqdm(iterable, **kwargs) if _tqdm else iterable

        # ── Level 1: file summaries ───────────────────────────────────────────
        file_summaries: dict[str, dict] = {}
        for rel_path, file_data in _maybe_tqdm(
            all_files.items(), desc="File summaries", unit="file", dynamic_ncols=True
        ):
            fs = _build_file_summary(rel_path, file_data)
            if fs["symbol_count"] > 0:
                file_summaries[rel_path] = fs

        # ── Level 2: directory summaries ─────────────────────────────────────
        # Group files by their immediate parent directory
        dir_to_files: dict[str, list[dict]] = defaultdict(list)
        for rel_path, fs in file_summaries.items():
            parent = str(Path(rel_path).parent)
            if parent == ".":
                parent = ""
            dir_to_files[parent].append(fs)

        dir_summaries: dict[str, dict] = {}
        for rel_dir, child_files in _maybe_tqdm(
            dir_to_files.items(), desc="Dir summaries", unit="dir", dynamic_ncols=True
        ):
            dir_summaries[rel_dir] = _build_dir_summary(rel_dir, child_files)

        # ── Level 3: repo summary ─────────────────────────────────────────────
        # Sort directories by non-test source file count descending so that the
        # repo-level summary reflects real source packages, not shell/build dirs.
        sorted_dir_summaries = sorted(
            dir_summaries.values(),
            key=lambda d: sum(
                1 for fp in file_summaries
                if fp.startswith((d["path"] + "/") if d["path"] else "")
                and not _is_test_path(fp)
            ),
            reverse=True,
        )
        repo_name = os.path.basename(self.project_root)
        repo_summary = _build_repo_summary(
            repo_name,
            sorted_dir_summaries,
            list(file_summaries.values()),
        )

        # ── Embed file summaries into FAISS for semantic search ───────────────
        # For large repos, skip inline embedding (blocks 5-10+ min) and queue
        # a Tier-2 background pass instead.
        n_files = len(file_summaries)
        _do_embed = embed and n_files <= self._EMBED_INLINE_THRESHOLD
        if embed and not _do_embed:
            print(
                f"  ℹ  {n_files:,} files: summary embedding deferred to background "
                f"(threshold {self._EMBED_INLINE_THRESHOLD:,}). "
                "Run 'cognirepo index-repo . --tier 2' to embed now."
            )
            # Launch background embed process + progress UI (each in its own guard)
            try:
                import subprocess as _sp  # pylint: disable=import-outside-toplevel
                import sys as _sys  # pylint: disable=import-outside-toplevel
                from pathlib import Path as _Path  # pylint: disable=import-outside-toplevel
                _bin_dir = _Path(_sys.executable).parent
                _colocated = _bin_dir / "cognirepo"
                _cogcmd = str(_colocated) if _colocated.exists() else "cognirepo"
                _sp.Popen(
                    [_cogcmd, "summarize", "--embed-only"],
                    stdout=_sp.DEVNULL, stderr=_sp.DEVNULL,
                    start_new_session=True,
                )
            except Exception:  # pylint: disable=broad-except
                pass
            # edge: launch progress window (failure never blocks summarization)
            try:
                if self._launch_progress_ui_fn is not None:
                    self._launch_progress_ui_fn()
            except Exception:  # pylint: disable=broad-except
                pass
        if _do_embed:
            self._embed_summaries(indexer, file_summaries)

        result = {
            "repo": repo_summary,
            "directories": {k: v["summary"] for k, v in dir_summaries.items()},
            "files": {k: v["summary"] for k, v in file_summaries.items()},
            # Full structured data (for tooling that wants more detail)
            "_structured": {
                "files": file_summaries,
                "directories": dir_summaries,
            },
        }

        save_path = os.path.join(self.project_root, ".cognirepo", "index", "summaries.json")
        atomic_json_dump(save_path, result, indent=2)

        print(
            f"  Done: {len(file_summaries)} files, "
            f"{len(dir_summaries)} directories. "
            f"Saved to .cognirepo/index/summaries.json"
        )
        return result

    def _embed_summaries(self, indexer, file_summaries: dict[str, dict]) -> None:
        """Embed file summary text into the AST FAISS index.

        This makes `semantic_search_code` and `context_pack` able to match
        architecture questions (e.g. "where is auth handled?") to the right
        files via the existing vector index — no separate summary search path.

        Progress is reported via TaskProgress (edge-transaction guard: any failure
        in the progress layer is silently swallowed; the embedding loop itself is
        never interrupted by a progress-tracking error).
        """
        try:
            import numpy as np  # pylint: disable=import-outside-toplevel
            from data.memory.embeddings import get_model  # pylint: disable=import-outside-toplevel

            model = get_model()
            indexer._ensure_faiss()

            items = list(file_summaries.items())
            total = len(items)

            # ── edge 1: set up progress tracker (failure → bare tqdm/silent) ──
            _prog = None
            try:
                if self._progress_factory is not None:
                    import time as _time  # pylint: disable=import-outside-toplevel
                    _task_id = f"embed_summaries_{int(_time.time())}"
                    _prog = self._progress_factory(_task_id, "Embedding summaries", total)
            except Exception:  # pylint: disable=broad-except
                pass  # progress UI unavailable — continue without it

            # ── edge 2: tqdm terminal bar (independent of progress UI) ─────────
            try:
                from tqdm import tqdm as _tqdm  # pylint: disable=import-outside-toplevel
                _embed_iter = _tqdm(items, desc="Embedding summaries",
                                    unit="file", dynamic_ncols=True)
            except ImportError:
                _embed_iter = iter(items)

            for idx, (rel_path, fs) in enumerate(_embed_iter):
                # ── edge 3: check stop signal (failure → continue) ────────────
                try:
                    if _prog is not None and _prog.should_stop():
                        logger.info("Summary embedding stopped by user request.")
                        break
                except Exception:  # pylint: disable=broad-except
                    pass

                # ── core embedding logic (unchanged) ──────────────────────────
                parts = ["FILE_SUMMARY", os.path.basename(rel_path)]
                if fs.get("purpose"):
                    parts.append(fs["purpose"])
                if fs.get("classes"):
                    parts.append(f"classes: {' '.join(fs['classes'][:6])}")
                if fs.get("functions"):
                    parts.append(f"functions: {' '.join(fs['functions'][:8])}")
                embed_text = " ".join(parts)

                vec = next(iter(model.embed([embed_text]))).astype("float32")
                faiss_id = len(indexer.faiss_meta)
                import faiss as _faiss  # pylint: disable=import-outside-toplevel
                import numpy as _np  # pylint: disable=import-outside-toplevel
                indexer.faiss_index.add_with_ids(
                    _np.array([vec], dtype="float32"),
                    _np.array([faiss_id], dtype=_np.int64),
                )
                indexer.faiss_meta.append({
                    "name": os.path.basename(rel_path),
                    "type": "FILE_SUMMARY",
                    "file": rel_path,
                    "start_line": 1,
                    "docstring": fs.get("purpose", ""),
                    "source": "file_summary",
                })

                # ── edge 4: update progress (failure → continue) ──────────────
                try:
                    if _prog is not None:
                        _prog.update(idx + 1)
                except Exception:  # pylint: disable=broad-except
                    pass

            # Save updated FAISS index and metadata
            indexer.save()
            logger.debug("Embedded %d file summaries into FAISS.", len(file_summaries))

            # ── edge 5: mark complete (failure → irrelevant, task is done) ────
            try:
                if _prog is not None:
                    _prog.complete()
            except Exception:  # pylint: disable=broad-except
                pass

        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("Summary embedding skipped: %s", exc)
