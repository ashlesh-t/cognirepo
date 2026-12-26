# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tools/context_pack.py — budget-pack retrieved code/episodic context into a
token-bounded block that Claude can inject directly into its next prompt.

Steps:
  1. hybrid_retrieve(query, top_k=20) → ranked candidates
  2. Confidence gates: if no code hit clears _MIN_CODE_CONFIDENCE, or no query
     word appears in any code hit and the best vector score is below
     _MIN_VECTOR_CONFIDENCE, return a structured failure
     (``no_confident_match``) — never return noise for a code query.
  3. For each hit with a file:line source, extract a window of ±window_lines
  4. Optionally include episodic hits (episodic_bm25_filter)
  5. Pack sections greedily into max_tokens using tiktoken (cl100k_base)
  6. Return structured dict with query, token_count, sections[], truncated flag
  7. If autosave_context enabled, write to ~/.cognirepo/<repo>/last_context.json
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Optional

from core.config.atomic import atomic_json_dump, ensure_private_dir, PRIVATE_FILE_MODE
from core.config.lock import store_lock
from core.vector_db.adapter import is_user_memory
from intelligence.retrieval.hybrid import hybrid_retrieve, episodic_bm25_filter, is_index_cold, MAX_QUERY_LEN
from intelligence.retrieval.abbreviations import expand_abbreviations
from intelligence.retrieval.typo_correction import (
    correct_typos, has_typo_candidates, index_vocabulary,
)
from intelligence.retrieval.query_enhancer import enhance_query

_logger = logging.getLogger(__name__)

try:
    import tiktoken as _tiktoken
    _ENC = _tiktoken.get_encoding("cl100k_base")
    _TIKTOKEN_OK = True
except ImportError:
    _ENC = None  # type: ignore[assignment]
    _TIKTOKEN_OK = False
except Exception:  # pylint: disable=broad-except
    _ENC = None  # type: ignore[assignment]
    _TIKTOKEN_OK = False


def _count_tokens(text: str) -> int:
    if not _TIKTOKEN_OK or _ENC is None:
        # Graceful fallback: ~4 chars per token (cl100k_base average)
        import logging as _logging  # pylint: disable=import-outside-toplevel
        _logging.getLogger(__name__).warning(
            "tiktoken not available — using char/4 token estimate. "
            "Run: pip install tiktoken"
        )
        return max(1, len(text) // 4)
    return len(_ENC.encode_ordinary(text))

# ── confidence gate ────────────────────────────────────────────────────────────
# Minimum final_score for a code hit to be considered confident.
# Set to 0.20 (down from 0.25) because all-MiniLM-L6-v2 scores are inherently
# lower than larger models, and the cold-graph renormalization in hybrid.py now
# avoids halving scores on fresh indices. 0.20 still rejects pure README noise
# (scores ~0.10–0.15) while passing genuine code matches (scores ~0.25–0.60).
_MIN_CODE_CONFIDENCE: float = float(os.environ.get("COGNIREPO_MIN_CONFIDENCE", "0.20"))

# Lexical-overlap gate (#355). Scores alone cannot separate gibberish from real
# queries (they overlap: gibberish tops out near 0.46 final / 0.40 vector, real
# queries go down to 0.34 / 0.22), but a query word shared with a code hit is a
# strong signal. A query with no word in common with any code hit AND a top
# vector_score below this value is reported as no_confident_match.
_MIN_VECTOR_CONFIDENCE: float = float(os.environ.get("COGNIREPO_MIN_VECTOR_CONFIDENCE", "0.45"))

# Relative noise gate: sections scoring below this fraction of the best hit in
# their bucket are dropped from the pack (they're BM25/semantic stragglers, not
# genuine matches). 0.5 keeps close runners-up while cutting tail noise.
_REL_NOISE_RATIO: float = float(os.environ.get("COGNIREPO_REL_NOISE_RATIO", "0.5"))

# Intent keywords: queries with these words get doc_index results in addition to code_index
_DOC_INTENT_PATTERN = re.compile(
    r"\b(how does|overview|architecture|what is|explain|describe|why does|design|"
    r"purpose|history|background|changelog|readme|documentation)\b",
    re.IGNORECASE,
)



def _safe_abs_path(file_path: str, repo_root: str) -> str | None:
    """Resolve file_path against repo_root, refusing anything that escapes it
    (symlink or ../ traversal). Returns the resolved absolute path, or None."""
    abs_path = (
        file_path if os.path.isabs(file_path)
        else os.path.join(repo_root, file_path)
    )
    real_abs = os.path.realpath(abs_path)
    real_root = os.path.realpath(repo_root)
    if not real_abs.startswith(real_root + os.sep) and real_abs != real_root:
        return None
    return real_abs


def _read_window(file_path: str, center_line: int, window_lines: int, repo_root: str | None = None) -> str:
    """
    Read ±window_lines around center_line from file_path.
    Returns the extracted text, or empty string if the file is unreadable.
    """
    repo_root = repo_root or os.environ.get("COGNIREPO_ROOT", os.getcwd())
    real_abs = _safe_abs_path(file_path, repo_root)
    if not real_abs:
        return ""
    try:
        lines = Path(real_abs).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    start = max(0, center_line - window_lines - 1)
    end = min(len(lines), center_line + window_lines)
    return "\n".join(lines[start:end])


# ── delegation hints (COGNIREPO-502) ────────────────────────────────────────────
# ≤3 TODO/FIXME lines per independence group, grepped at pack time from the hit
# files ONLY — no indexer/index-schema changes (Discovery §2: "pack-time grep over
# HIT FILES ONLY keeps the index schema unchanged").
_TODO_PATTERN = re.compile(r"\b(TODO|FIXME)\b")
_MAX_TODOS_PER_GROUP = 3
_MAX_TODO_LINE_LEN = 160


def _scan_todos(files: list[str], repo_root: str) -> list[dict]:
    """Grep the given files (already-retrieved hit files, not a repo-wide scan) for
    TODO/FIXME lines. Stops at _MAX_TODOS_PER_GROUP total across all files."""
    out: list[dict] = []
    for fpath in files:
        if len(out) >= _MAX_TODOS_PER_GROUP:
            break
        real_abs = _safe_abs_path(fpath, repo_root)
        if not real_abs:
            continue
        try:
            lines = Path(real_abs).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for lineno, line in enumerate(lines, start=1):
            if len(out) >= _MAX_TODOS_PER_GROUP:
                break
            if _TODO_PATTERN.search(line):
                out.append({"file": fpath, "line": lineno, "text": line.strip()[:_MAX_TODO_LINE_LEN]})
    return out


_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_WORD = re.compile(r"[A-Za-z0-9]+")
# Words too common to count as evidence that a query matches a code hit.
_OVERLAP_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "what", "which", "where",
    "when", "how", "does", "are", "was", "has", "have", "not", "can", "into", "use",
    "used", "get", "set", "all", "any", "find", "show", "give", "about", "return", "returns",
})


def _words(text: str) -> set[str]:
    """Lower-cased words of *text*, splitting camelCase, snake_case and punctuation."""
    out: set[str] = set()
    for chunk in _WORD.findall(text):
        for part in _CAMEL_BOUNDARY.sub(" ", chunk).split():
            out.add(part.lower())
    return out


def _query_overlaps_hits(query: str, hits: list[dict], min_words: int = 1) -> bool:
    """True when *min_words* meaningful query words appear together in one hit's text."""
    q_words = {w for w in _words(query) if len(w) >= 3 and w not in _OVERLAP_STOPWORDS}
    if not q_words:
        return False
    need = min(min_words, len(q_words))
    return any(len(q_words & _words(hit.get("text", ""))) >= need for hit in hits)


def _symbols_not_embedded() -> bool:
    """True when the last index holds symbols but no symbol vectors (``--no-embed``)."""
    try:
        from core.config.paths import get_path  # pylint: disable=import-outside-toplevel
        with open(get_path("index/manifest.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)
        return manifest.get("vector_count") == 0 and manifest.get("symbol_count", 0) > 0
    except (OSError, ValueError, AttributeError):
        return False


def _is_doc_query(query: str) -> bool:
    """Return True when the query intent is architecture/overview/documentation."""
    return bool(_DOC_INTENT_PATTERN.search(query))


#: last_context.json is a best-effort handoff snapshot: never wait long for it (a tool call must not
#: stall because a sibling agent is writing the same file) - skip the snapshot instead.
_LAST_CONTEXT_LOCK_TIMEOUT = 2.0


def _last_context_lock(save_dir: str):
    """Lock for ``~/.cognirepo/<repo>/last_context.json``.

    The file lives under $HOME and is shared by every agent process of the same-named project, so it
    needs its OWN lock next to it. It used to take the repo-local ``.cognirepo/cognirepo.lock``,
    which two checkouts with the same project name do not share (no mutual exclusion at all) and
    which made a snapshot write wait behind unrelated index/graph saves (COGNIREPO-141).
    """
    return store_lock(timeout=_LAST_CONTEXT_LOCK_TIMEOUT, lock_path=os.path.join(save_dir, ".last_context.lock"))


def _resolve_repo_name(cfg: dict, repo_root: str | None = None) -> str:
    """Return configured project_name or fall back to target repo directory name."""
    target = os.path.abspath(repo_root) if repo_root else os.getcwd()
    return cfg.get("project_name") or os.path.basename(target)


def _autosave_context(result: dict, repo_root: str | None = None) -> None:
    """Write context_pack result to ~/.cognirepo/<repo>/last_context.json (best-effort)."""
    try:
        from core.config.paths import get_path  # pylint: disable=import-outside-toplevel
        import datetime  # pylint: disable=import-outside-toplevel
        config_path = get_path("config.json")
        if not os.path.exists(config_path):
            return
        with open(config_path, encoding="utf-8") as f:
            cfg = json.load(f)
        if not cfg.get("autosave_context", True):
            return
        repo_name = _resolve_repo_name(cfg, repo_root)
        # Cross-agent handoff path: intentionally outside .cognirepo/ so sibling agents can read it
        save_dir = os.path.join(os.path.expanduser("~"), ".cognirepo", repo_name)
        ensure_private_dir(save_dir)   # ~/.cognirepo/<repo>/ holds the last query: 0700 (#352)
        org_graph_summary = None
        try:
            from data.graph.org_graph import get_org_graph  # pylint: disable=import-outside-toplevel
            org_graph_summary = get_org_graph().summary()
        except Exception:  # pylint: disable=broad-except
            pass
        out = {
            "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "agent": "cognirepo",
            "repo": repo_name,
            "org_graph_summary": org_graph_summary,
            **result,
        }
        with _last_context_lock(save_dir):
            atomic_json_dump(os.path.join(save_dir, "last_context.json"), out, indent=2, fsync=False, mode=PRIVATE_FILE_MODE)  # best-effort autosave
    except Exception:  # pylint: disable=broad-except
        pass  # autosave is always best-effort


def save_query_context(
    query: str,
    tool: str = "search",
    repo_root: str | None = None,
) -> None:
    """
    Write a minimal query snapshot to last_context.json for cross-session handoff.

    Called by search_docs, retrieve_memory, and episodic_search so that any
    meaningful query populates last_focus.query — not just context_pack() calls.

    If a richer snapshot (with sections) already exists from this session's
    context_pack() call, it is kept and only the query field is updated so
    the file context is not lost.
    """
    try:
        from core.config.paths import get_path  # pylint: disable=import-outside-toplevel
        import datetime  # pylint: disable=import-outside-toplevel
        config_path = get_path("config.json")
        if not os.path.exists(config_path):
            return
        with open(config_path, encoding="utf-8") as f:
            cfg = json.load(f)
        if not cfg.get("autosave_context", True):
            return
        repo_name = _resolve_repo_name(cfg, repo_root)
        save_dir = os.path.join(os.path.expanduser("~"), ".cognirepo", repo_name)
        ensure_private_dir(save_dir)   # ~/.cognirepo/<repo>/ holds the last query: 0700 (#352)
        ctx_path = os.path.join(save_dir, "last_context.json")

        # Read-modify-write: the existing snapshot is read INSIDE the lock. Reading it before the
        # lock let two agents each start from the same old file and the later write silently drop
        # the other's fields (sections from a concurrent context_pack()).
        with _last_context_lock(save_dir):
            # Load existing snapshot; keep richer sections if already written by context_pack
            existing: dict = {}
            if os.path.exists(ctx_path):
                try:
                    with open(ctx_path, encoding="utf-8") as f:
                        existing = json.load(f)
                except Exception:  # pylint: disable=broad-except
                    existing = {}

            out = {
                **existing,
                "query": query,
                "tool": tool,
                "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "agent": existing.get("agent", "cognirepo"),
                "repo": existing.get("repo", repo_name),
                # Preserve sections from context_pack if present; default to empty
                "sections": existing.get("sections", []),
            }
            atomic_json_dump(ctx_path, out, indent=2, fsync=False, mode=PRIVATE_FILE_MODE)  # best-effort autosave
    except Exception:  # pylint: disable=broad-except
        pass


def context_pack(
    query: str,
    max_tokens: int = 2000,
    include_episodic: bool = True,
    include_symbols: bool = True,
    window_lines: int = 15,
    file: str = "",
    repo_root: str | None = None,
) -> dict:
    """
    Pack the most relevant code/episodic context into a token-bounded block.
    Call this BEFORE reading any source file to avoid wasting tokens on raw file reads.
    Query is auto-enhanced using your interaction history before retrieval.

    Parameters
    ----------
    query          : Natural-language question or intent
    max_tokens     : Positive token budget for the combined output (default 2000)
    include_episodic: Whether to include episodic memory hits
    include_symbols : Whether to include AST/symbol hits with file windows
    window_lines   : Lines of code context above/below each hit
    file           : Optional file path — returns full file-scoped context

    Returns
    -------
    Always returns all 5 base keys:
    {
        "query": str,
        "status": "ok" | "no_confident_match" | "index_empty",
        "token_count": int,
        "sections": [{"type", "source", "score", "content"}, ...],
        "truncated": bool
    }

    On no confident match, additionally includes:
        "best_score": float,
        "suggestion": str

    On index_empty, additionally includes:
        "suggestion": str

    Optional keys when query enhancement fires:
        "enhanced_query": str,
        "enhancement_method": str

    Optional key when the packed code hits span ≥2 structurally-independent groups
    (COGNIREPO-501 component_id — no shared IMPORTS/CALLS/CALLED_BY/DEFINED_IN path):
    dropped first if it would blow the token budget, absent entirely when there's
    only one group (or grouping is integrity-gated off).
        "delegation_hints": [
            {"group": "g0", "files": [...], "reason": "no shared import/call path",
             "todos": [{"file": ..., "line": ..., "text": ...}, ...]}  # optional, ≤3
        ]
    """
    if max_tokens <= 0:
        raise ValueError("max_tokens must be greater than zero.")

    # ── file-mode: return all indexed context for a specific file ────────────
    if file:
        return _file_mode_context(file, max_tokens, window_lines, repo_root=repo_root)

    if not query or not query.strip():
        raise ValueError("Query must not be empty.")

    if len(query) > MAX_QUERY_LEN:
        raise ValueError(
            f"Query too long ({len(query):,} chars > {MAX_QUERY_LEN:,}). "
            "Truncate or set COGNIREPO_MAX_QUERY_LEN env var."
        )

    sections: list[dict] = []
    token_budget = max_tokens
    truncated = False
    _cold_index = False
    code_groups: dict[str, set[str]] = {}  # component_id -> file paths actually packed (COGNIREPO-502)

    # ── 0. pre-call query enhancement ────────────────────────────────────────
    _enhanced = None
    try:
        from data.graph.behaviour_tracker import BehaviourTracker  # pylint: disable=import-outside-toplevel
        from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
        from interface.tools.store_memory import store_memory  # pylint: disable=import-outside-toplevel
        _bt = BehaviourTracker(KnowledgeGraph(), store_fn=store_memory)
        _enhanced = enhance_query(query, _bt)
        retrieval_query = _enhanced.text
    except Exception:  # pylint: disable=broad-except
        retrieval_query = query
    # Expand common abbreviations (ctx, tmpl, cfg, ...) so "tmpl rendering" also
    # finds render_template (#504). The original words stay in the query.
    retrieval_query = expand_abbreviations(retrieval_query)
    _abbrev_expanded = retrieval_query != (_enhanced.text if _enhanced else query)
    # Append the likely spelling of misspelt words ("reqeust" -> "request"),
    # matched against the indexed symbol and file names (#505).
    # The vocabulary is cached and only read when some word could be a typo.
    _vocabulary, _known_words = (
        index_vocabulary() if include_symbols and has_typo_candidates(retrieval_query)
        else (frozenset(), frozenset())
    )
    _before_typos = retrieval_query
    retrieval_query = correct_typos(retrieval_query, _vocabulary, _known_words)
    _typo_corrected = retrieval_query != _before_typos

    # ── 1. hybrid retrieval (semantic + AST) — two-bucket architecture ──────
    _retrieval_mode = "hybrid"
    _no_vectors = False
    if include_symbols:
        candidates = hybrid_retrieve(retrieval_query, top_k=20)

        _cold_index = not candidates and is_index_cold()

        # Two-bucket split: code_index vs doc_index
        # code_hits: AST symbols (source == "ast") — always returned for code queries
        # other_hits: semantic memory, docs — returned only for doc-intent queries
        code_hits = [c for c in candidates if c.get("source") == "ast"]
        other_hits = [c for c in candidates if c.get("source") != "ast"]

        # ── confidence gate ────────────────────────────────────────────────
        # If no code hit clears the threshold, return structured failure.
        # This prevents README noise from being returned for code queries.
        best_score = max((c.get("final_score", 0.0) for c in code_hits), default=0.0)
        doc_intent = _is_doc_query(query)

        # ── lexical-overlap gate (#355) ────────────────────────────────────
        # Runs before the BM25 boost so a nonsense query is never "boosted".
        # With no code hit at all, doc and memory hits pass the same gate (#561). Prose matches a stray
        # word easily, so they need two query words in one of them.
        # Without symbol vectors a code query gets only unrelated doc snippets (COG-140): drop those,
        # but keep what the user stored, and say why there is no code.
        _no_vectors = not code_hits and not doc_intent and _symbols_not_embedded()
        if _no_vectors:
            _fixed_query = correct_typos(expand_abbreviations(query), _vocabulary, _known_words, max_edits=1)
            other_hits = [
                c for c in other_hits
                if is_user_memory(c.get("source", "memory"))
                and (c.get("vector_score", 0.0) >= _MIN_VECTOR_CONFIDENCE
                     or _query_overlaps_hits(_fixed_query, [c], min_words=2))
            ]

        gated_hits = code_hits or other_hits
        _gibberish = (
            not _no_vectors
            and bool(gated_hits)
            and not doc_intent
            and max((c.get("vector_score", 0.0) for c in gated_hits), default=0.0) < _MIN_VECTOR_CONFIDENCE
            # Only 1-edit corrections count here: a 2-edit guess ("cooking" -> "cookie") must
            # not turn an off-topic query into a match.
            and not _query_overlaps_hits(
                correct_typos(expand_abbreviations(query), _vocabulary, _known_words, max_edits=1),
                gated_hits,
                min_words=1 if code_hits else 2,
            )
        )
        if _gibberish:
            result = {
                "query": query,
                "status": "no_confident_match",
                "token_count": 0,
                "sections": [],
                "truncated": False,
                "best_score": round(best_score, 4),
                "suggestion": (
                    "no query word appears in any retrieved code; try a symbol name or "
                    "different keywords, or fall back to grep."
                ),
            }
            _autosave_context(result, repo_root=repo_root)
            return result

        # ── BM25 boost: re-rank when FAISS confidence is in the low-confidence gap ──
        # When best_score is in the 0.20–0.35 range, always attempt a BM25 re-rank
        # and take the MAX of the BM25 and FAISS scores. Previously this only fired
        # when BM25 beat FAISS — but BM25 scores are never stored in final_score
        # under normal hybrid flow (BM25 is only used in bm25_fallback mode), so the
        # condition was almost never true. Now we re-rank unconditionally in the gap.
        _BM25_BOOST_THRESHOLD = 0.35
        if code_hits and _MIN_CODE_CONFIDENCE <= best_score < _BM25_BOOST_THRESHOLD:
            for c in code_hits:
                bm25_s = c.get("bm25_score", 0.0)
                faiss_s = c.get("vector_score", c.get("final_score", 0.0))
                if bm25_s > 0:
                    # Mix BM25 and FAISS, then take the max with the existing score
                    blended = 0.7 * bm25_s + 0.3 * faiss_s
                    c["final_score"] = max(c.get("final_score", 0.0), blended)
            code_hits.sort(key=lambda x: x.get("final_score", 0.0), reverse=True)
            best_score = max((c.get("final_score", 0.0) for c in code_hits), default=0.0)
            _retrieval_mode = "bm25_boosted"

        if code_hits and best_score < _MIN_CODE_CONFIDENCE and not doc_intent:
            # No confident code hit — check if any semantic hit is better
            best_semantic = max(
                (c.get("final_score", 0.0) for c in other_hits),
                default=0.0,
            )
            if best_semantic < _MIN_CODE_CONFIDENCE:
                result = {
                    "query": query,
                    "status": "no_confident_match",
                    "token_count": 0,
                    "sections": [],
                    "truncated": False,
                    "best_score": round(max(best_score, best_semantic), 4),
                    "suggestion": (
                        "run `cognirepo index-repo .` or use a more specific symbol name. "
                        "If the repo is freshly initialised, try `cognirepo seed --from-git` first."
                    ),
                }
                _autosave_context(result, repo_root=repo_root)
                return result

        # For doc-intent queries, allow other_hits up to 40% budget
        # For code queries, cap other_hits at 20%
        # With no code to make room for, the stored memories may use the whole budget.
        doc_cap = max_tokens if _no_vectors else int(max_tokens * (0.40 if doc_intent else 0.20))
        doc_spent = 0

        def _process_candidate(cand: dict, is_code: bool) -> bool:
            """Append one candidate to sections. Returns False when budget is spent."""
            nonlocal token_budget, doc_spent, truncated

            text = cand.get("text", "")
            score = cand.get("final_score", 0.0)
            source_label = cand.get("source", "semantic")

            file_ref: Optional[str] = None
            window_text: Optional[str] = None

            if source_label == "ast" and " in " in text:
                # format: "FUNCTION foo in src/bar.py:42 — docstring"
                try:
                    location_part = text.split(" in ", 1)[1].split(" — ")[0]
                    if ":" in location_part:
                        fpath, lineno_str = location_part.rsplit(":", 1)
                        lineno = int(lineno_str)
                        window_text = _read_window(fpath, lineno, window_lines, repo_root)
                        file_ref = f"{fpath}:{lineno}"
                except (ValueError, IndexError):
                    pass

            content = window_text if window_text else text
            tok = _count_tokens(content)

            if tok > token_budget:
                if window_text:
                    lines = window_text.splitlines()
                    while lines and _count_tokens("\n".join(lines)) > token_budget:
                        lines.pop()
                    content = "\n".join(lines)
                    tok = _count_tokens(content)

            if tok > token_budget:
                truncated = True
                return False

            if not is_code:
                if doc_spent + tok > doc_cap:
                    return True  # skip this doc hit but keep iterating
                doc_spent += tok

            # Label code vs doc hits for agent routing
            hit_type = "symbol" if source_label == "ast" else "doc_hit"
            sections.append({
                "type": hit_type,
                "source": file_ref or "memory",
                "score": round(score, 4),
                "content": content,
                "bucket": "code" if source_label == "ast" else "doc",
            })
            token_budget -= tok

            # COGNIREPO-502: track which independence group (hybrid.py's component_id)
            # each packed code hit belongs to, for the delegation_hints pass below.
            if is_code and file_ref:
                comp_id = cand.get("component_id")
                if comp_id:
                    code_groups.setdefault(comp_id, set()).add(file_ref.rsplit(":", 1)[0])

            return True

        # ── relative-score noise gate ──────────────────────────────────────
        # A pack where the top hit scores 0.60 should not carry along 0.15
        # BM25 stragglers — they read as authoritative context but are noise
        # (observed: 6 of 10 irrelevant sections on broad queries). Keep only
        # hits within _REL_NOISE_RATIO of the best hit in the same bucket.
        if code_hits and best_score > 0:
            _rel_floor = best_score * _REL_NOISE_RATIO
            code_hits = [c for c in code_hits if c.get("final_score", 0.0) >= _rel_floor]
        if other_hits:
            _best_other = max((c.get("final_score", 0.0) for c in other_hits), default=0.0)
            if _best_other > 0:
                _rel_floor_o = _best_other * _REL_NOISE_RATIO
                other_hits = [c for c in other_hits if c.get("final_score", 0.0) >= _rel_floor_o]

        for cand in code_hits:
            if not _process_candidate(cand, is_code=True):
                break
        for cand in other_hits:
            if token_budget <= 0:
                truncated = True
                break
            _process_candidate(cand, is_code=False)

    # ── 2. episodic hits ─────────────────────────────────────────────────────
    if include_episodic and token_budget > 0:
        try:
            ep_hits = episodic_bm25_filter(query, top_k=5)
            for ep in ep_hits:
                event_text = ep.get("event", "")
                if _no_vectors and not _query_overlaps_hits(query, [{"text": event_text}], min_words=2):
                    continue
                metadata = ep.get("metadata", {})
                meta_str = "; ".join(f"{k}={v}" for k, v in metadata.items())
                content = f"{event_text}" + (f" [{meta_str}]" if meta_str else "")
                tok = _count_tokens(content)
                if tok > token_budget:
                    truncated = True
                    break
                sections.append({
                    "type": "episodic",
                    "source": ep.get("time", ""),
                    "score": 0.0,
                    "content": content,
                    "bucket": "episodic",
                })
                token_budget -= tok
        except Exception as exc:  # pylint: disable=broad-except
            _logger.warning("episodic BM25 query failed: %s", exc)

    # ── 3. delegation hints (COGNIREPO-502) ─────────────────────────────────
    # Only when ≥2 independence groups exist among the packed code hits — absent
    # (not an empty list) otherwise, so AC1's "connected fixture -> key ABSENT"
    # holds without a separate on/off flag. Counted LAST against max_tokens and
    # dropped FIRST on overflow — core sections above are never touched for this.
    delegation_hints: list[dict] | None = None
    if len(code_groups) >= 2:
        _hint_root = repo_root or os.environ.get("COGNIREPO_ROOT", os.getcwd())
        candidate_hints = []
        for comp_id in sorted(code_groups):
            files = sorted(code_groups[comp_id])
            entry: dict = {"group": comp_id, "files": files, "reason": "no shared import/call path"}
            todos = _scan_todos(files, _hint_root)
            if todos:
                entry["todos"] = todos
            candidate_hints.append(entry)
        hint_tokens = _count_tokens(json.dumps(candidate_hints))
        if hint_tokens <= token_budget:
            delegation_hints = candidate_hints
            token_budget -= hint_tokens
        # else: tight budget — drop hints entirely, core content stays intact (AC3)

    total_tokens = max_tokens - token_budget
    result: dict = {
        "query": query,
        "status": "ok",
        "token_count": total_tokens,
        "sections": sections,
        "truncated": truncated,
    }
    if _retrieval_mode != "hybrid":
        result["retrieval_mode"] = _retrieval_mode
    if _enhanced and _enhanced.was_enhanced:
        result["enhanced_query"] = _enhanced.text
        result["enhancement_method"] = _enhanced.method
    _local_methods = [
        m for m, used in (("ABBREVIATION", _abbrev_expanded), ("TYPO", _typo_corrected)) if used
    ]
    if _local_methods:
        result["enhanced_query"] = retrieval_query
        if _enhanced and _enhanced.was_enhanced:
            _local_methods.insert(0, _enhanced.method)
        result["enhancement_method"] = "+".join(_local_methods)
    if include_symbols and _cold_index and not sections:
        result["status"] = "index_empty"
        result["suggestion"] = "run `cognirepo index-repo .` first"
    if _no_vectors:
        if not sections:
            result["status"] = "no_confident_match"
            result["best_score"] = 0.0
        result["suggestion"] = (
            "symbols are not embedded in this index; run `cognirepo index-repo .` (without "
            "--no-embed), or use lookup_symbol with an exact name."
        )
    if delegation_hints:
        result["delegation_hints"] = delegation_hints
    _autosave_context(result, repo_root=repo_root)
    return result


def _file_mode_context(file_path: str, max_tokens: int, window_lines: int, repo_root: str | None = None) -> dict:
    """Return all indexed context for a specific file (Cursor-style file mode)."""
    from intelligence.indexer.ast_indexer import ASTIndexer  # pylint: disable=import-outside-toplevel
    from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel

    sections = []
    token_budget = max_tokens

    try:
        indexer = ASTIndexer(KnowledgeGraph())
        indexer.load()
        # Normalize path
        rel_path = file_path
        if os.path.isabs(file_path):
            _root = repo_root or os.environ.get("COGNIREPO_ROOT", os.getcwd())
            rel_path = os.path.relpath(file_path, _root)

        file_data = indexer.index_data.get("files", {}).get(rel_path, {})
        symbols = file_data.get("symbols", [])

        for sym in symbols:
            content = _read_window(rel_path, sym["start_line"], window_lines, repo_root)
            if not content:
                continue
            tok = _count_tokens(content)
            if tok > token_budget:
                break
            sections.append({
                "type": "symbol",
                "source": f"{rel_path}:{sym['start_line']}",
                "score": 1.0,
                "content": content,
                "bucket": "code",
                "symbol_name": sym["name"],
                "symbol_type": sym["type"],
            })
            token_budget -= tok
    except Exception as exc:  # pylint: disable=broad-except
        _logger.warning("_file_mode_context failed: %s", exc)

    result = {
        "query": f"file:{file_path}",
        "token_count": max_tokens - token_budget,
        "sections": sections,
        "truncated": token_budget <= 0,
    }
    _autosave_context(result, repo_root=repo_root)
    return result


if __name__ == "__main__":
    import sys

    q = " ".join(sys.argv[1:]) or "authentication logic"
    _result = context_pack(q)
    print(json.dumps(_result, indent=2))
