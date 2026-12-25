# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Real MCP server for CogniRepo — stdio transport, works with Claude Desktop
and any stdio MCP client.
"""
# pylint: disable=duplicate-code
import asyncio
import contextlib
import json
import logging
import os
import shlex
import threading
import time
from functools import wraps
from mcp.server.fastmcp import FastMCP

from core.config.logging import setup_logging, new_trace_id
from core.config.version import __version__ as _APP_VERSION
from data.memory.circuit_breaker import get_breaker, CircuitOpenError
from core.config.lock import LockTimeout, busy_message

setup_logging()
logger = logging.getLogger(__name__)

from interface.tools.store_memory import store_memory as _store_memory
from interface.tools.retrieve_memory import retrieve_memory as _retrieve_memory
from interface.tools.context_pack import context_pack as _context_pack
from interface.tools.semantic_search_code import semantic_search_code as _semantic_search_code
from interface.tools.dependency_graph import dependency_graph as _dependency_graph
from interface.tools.explain_change import explain_change as _explain_change
from intelligence.precedent_check import check_precedent as _check_precedent
from intelligence.retrieval.docs_search import search_docs as _search_docs
from data.memory.episodic_memory import log_event, search_episodes
from data.memory.learning_store import get_learning_store
from data.memory.embeddings import evict_model
from interface.server.learning_middleware import intercept_after_store, intercept_after_episode
from interface.server.idle_manager import get_idle_manager
from interface.server import client_session as _cs_mod

_CONFLICT_OVERLAP_THRESHOLD = 0.35  # word-overlap ratio that triggers conflict warning

# ── concurrency gate ──────────────────────────────────────────────────────────
# Limits simultaneous heavy tool ops (embedding + FAISS) to avoid RSS spikes.
# Queue depth = semaphore count; calls block up to _TOOL_ACQUIRE_TIMEOUT seconds.
_TOOL_MAX_CONCURRENT = int(os.environ.get("COGNIREPO_CB_MAX_CONCURRENT", "2"))
_TOOL_ACQUIRE_TIMEOUT = float(os.environ.get("COGNIREPO_CB_ACQUIRE_TIMEOUT_SEC", "10"))
_TOOL_SEMAPHORE = threading.BoundedSemaphore(_TOOL_MAX_CONCURRENT)

mcp = FastMCP("cognirepo")


class RepoPathError(ValueError):
    """Raised when an MCP tool receives a repo_path outside the allowed roots."""

    HINT = "Run 'cognirepo init' in that repository to register it in ~/.cognirepo/repos.json."

    def __init__(self, repo_path: str, reason: str, hint: str | None = None):
        super().__init__(reason)
        self.repo_path = repo_path
        self.reason = reason
        self.hint = hint or self.HINT

    def to_dict(self) -> dict:
        return {
            "error": self.reason,
            "code": "invalid_repo_path",
            "repo_path": self.repo_path,
            "hint": self.hint,
        }


def _is_within_root(real_target: str, real_root: str) -> bool:
    try:
        return os.path.commonpath([real_target, real_root]) == real_root
    except ValueError:
        return False


def _allowed_repo_roots() -> list[str]:
    """Return canonicalized allowed repository roots: the server's own project
    directory plus every directory registered in ~/.cognirepo/repos.json."""
    from core.config import repo_registry  # pylint: disable=import-outside-toplevel

    roots: list[str] = []
    seen: set[str] = set()

    def _add(candidate: str | None) -> None:
        if not candidate or not isinstance(candidate, str):
            return
        real = os.path.realpath(os.path.abspath(os.path.expanduser(candidate)))
        if os.path.isdir(real) and real not in seen:
            seen.add(real)
            roots.append(real)

    _add(_server_repo_root())
    for row in repo_registry.load():
        _add(row.get("path"))
    return roots


def _resolve_allowed_repo_path(repo_path: str) -> tuple[str, str]:
    """Validate *repo_path* against the allowed-roots policy (#361).

    Resolves symlinks with ``os.path.realpath`` and verifies that the target is
    an existing directory equal to or inside either the server's own project
    directory or a repository registered in ``~/.cognirepo/repos.json``.

    Returns ``(real_target, matched_root)`` on success, or raises
    :class:`RepoPathError` before any store access or side effect.
    """
    if not isinstance(repo_path, str) or not repo_path.strip():
        raise RepoPathError(str(repo_path), "repo_path must be a non-empty directory path.")

    real_target = os.path.realpath(os.path.abspath(os.path.expanduser(repo_path)))
    if not os.path.isdir(real_target):
        raise RepoPathError(
            repo_path,
            f"repo_path does not exist or is not a directory: {repo_path}",
        )

    matches = [root for root in _allowed_repo_roots() if _is_within_root(real_target, root)]
    if not matches:
        raise RepoPathError(
            repo_path,
            f"repo_path is outside allowed repositories (must be the server project or registered in ~/.cognirepo/repos.json): {repo_path}",
        )
    # Prefer the most specific (deepest) matching root.
    matched_root = max(matches, key=len)
    return real_target, matched_root


_raw_mcp_tool = mcp.tool


def _validated_mcp_tool(*dargs, **dkwargs):
    """Wrap every registered MCP tool so RepoPathError always returns the shared error dict."""
    raw_decorator = _raw_mcp_tool(*dargs, **dkwargs)

    def _decorate(fn):
        @wraps(fn)
        def _wrapped(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except RepoPathError as exc:
                return exc.to_dict()

        return raw_decorator(_wrapped)

    return _decorate


mcp.tool = _validated_mcp_tool  # type: ignore[method-assign]

# ── lazy singletons for graph + indexer ──────────────────────────────────────
_GRAPH = None  # pylint: disable=invalid-name
_INDEXER = None  # pylint: disable=invalid-name
_SINGLETON_LOCK = threading.Lock()

# ── MCP session tracking ──────────────────────────────────────────────────────
# One session is created per server process; tool calls are appended as
# user/assistant exchange pairs so get_session_history() reflects MCP usage.
_MCP_SESSION: dict | None = None  # pylint: disable=invalid-name
_SESSION_LOCK = threading.Lock()


def _get_mcp_session() -> dict | None:
    return _MCP_SESSION


def _init_mcp_session() -> None:
    """Create a new session for this server process (called once at startup)."""
    global _MCP_SESSION  # pylint: disable=global-statement
    try:
        from intelligence.orchestrator.session import create_session  # pylint: disable=import-outside-toplevel
        with _SESSION_LOCK:
            _MCP_SESSION = create_session(model="mcp-server")
        logger.debug("MCP session created: %s", _MCP_SESSION["session_id"])
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning("MCP session init failed (non-fatal): %s", exc)


def _record_mcp_tool_call(tool_name: str, query_summary: str, result_summary: str) -> None:
    """Append a tool call as an exchange to the MCP session (best-effort)."""
    global _MCP_SESSION  # pylint: disable=global-statement
    cs = _cs_mod.CURRENT.get()
    if (cs.mcp_session if cs is not None else _MCP_SESSION) is None:
        return
    try:
        from intelligence.orchestrator.session import append_exchange  # pylint: disable=import-outside-toplevel
        with _SESSION_LOCK:
            if cs is not None:        # a shared worker: this client's own log, not the process-wide one
                cs.mcp_session = append_exchange(
                    cs.mcp_session, user_msg=f"[tool:{tool_name}] {query_summary}"[:500],
                    assistant_msg=result_summary[:500])
            else:
                _MCP_SESSION = append_exchange(
                    _MCP_SESSION,
                    user_msg=f"[tool:{tool_name}] {query_summary}"[:500],
                    assistant_msg=result_summary[:500],
                )
    except Exception as exc:  # pylint: disable=broad-except
        logger.debug("MCP session append failed (non-fatal): %s", exc)


def _get_graph():
    """Lazily load KnowledgeGraph (double-checked locking for thread safety).

    Revalidates against graph.pkl on every call — see _get_indexer().
    """
    global _GRAPH  # pylint: disable=global-statement
    if _GRAPH is None:
        with _SINGLETON_LOCK:
            if _GRAPH is None:
                from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
                _GRAPH = KnowledgeGraph()
                return _GRAPH
    if not _backend_is_current(_GRAPH):
        # storage.graph_backend changed under a running server (console toggle / `graph migrate`): follow it on
        # the next call rather than keep reading, and saving to, the store that was just migrated away from.
        with _SINGLETON_LOCK:
            if not _backend_is_current(_GRAPH):
                from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
                _GRAPH = KnowledgeGraph()
                if _INDEXER is not None:
                    _INDEXER.graph = _GRAPH
                return _GRAPH
    _revalidate(_GRAPH)
    return _GRAPH


def _backend_is_current(graph) -> bool:
    try:
        from data.graph.backend import is_current  # pylint: disable=import-outside-toplevel
        return is_current(graph)
    except Exception:  # pylint: disable=broad-except
        return True


def _revalidate(obj) -> bool:
    """Call obj.reload_if_changed(), swallowing any failure.

    A transient stat/read error must degrade to "serve what we have" rather
    than failing the tool call outright.
    """
    try:
        return bool(obj.reload_if_changed())
    except Exception as exc:  # pylint: disable=broad-except
        logger.debug("singleton revalidation failed (serving cached state): %s", exc)
        return False


def _get_indexer():
    """Lazily load ASTIndexer (double-checked locking for thread safety).

    Revalidates the singleton against ast_index.json's (mtime, size) on every
    call. The watcher reindexes in a *separate process*, so nothing in this
    process ever learned that the index had moved on: symbol lookups stayed
    frozen at server-start state for the life of the session while graph_stats
    read the file mtime directly and reported the index as fresh. Revalidating
    here (one os.stat when nothing changed) is the single choke point both
    lookup_symbol and the retrieval layer already go through. See COGNIREPO-D-A.
    """
    global _INDEXER  # pylint: disable=global-statement
    if _INDEXER is None:
        # Initialize graph BEFORE acquiring _SINGLETON_LOCK to avoid self-deadlock:
        # _get_graph() also acquires _SINGLETON_LOCK internally; since it's a non-reentrant
        # Lock, calling it while already holding the lock would deadlock on cold start.
        graph = _get_graph()
        with _SINGLETON_LOCK:
            if _INDEXER is None:
                from intelligence.indexer.ast_indexer import ASTIndexer  # pylint: disable=import-outside-toplevel
                _INDEXER = ASTIndexer(graph)
                _INDEXER.load()
                return _INDEXER
    # Graph first (it revalidates itself): the indexer holds a reference to it,
    # and a reindex writes both files, so refreshing them together keeps the
    # pair consistent.
    _get_graph()
    _revalidate(_INDEXER)
    return _INDEXER


def _evict_singletons() -> None:
    """Release graph and indexer singletons so they reload on next use."""
    global _GRAPH, _INDEXER  # pylint: disable=global-statement
    with _SINGLETON_LOCK:
        if _GRAPH is not None or _INDEXER is not None:
            # ASTIndexer.lookup_symbol/lookup_word are @lru_cache'd on the class,
            # so every cached entry holds a strong ref to `self`. Dropping the
            # module global alone leaves the whole index reachable — the eviction
            # freed nothing. Clear the caches first.
            try:
                from intelligence.indexer.ast_indexer import ASTIndexer  # pylint: disable=import-outside-toplevel
                ASTIndexer.lookup_symbol.cache_clear()
                ASTIndexer.lookup_word.cache_clear()
            except Exception:  # pylint: disable=broad-except
                pass
            _GRAPH = None
            _INDEXER = None
            logger.info("idle: graph and indexer evicted from memory")


def _behaviour_enabled() -> bool:
    """Return True only if user opted in to behaviour tracking in config.json."""
    try:
        from core.config.paths import get_path  # pylint: disable=import-outside-toplevel
        import json as _json  # pylint: disable=import-outside-toplevel
        with open(get_path("config.json"), encoding="utf-8") as _f:
            return bool(_json.load(_f).get("behaviour_tracking", False))
    except Exception:  # pylint: disable=broad-except
        return False


def _index_is_stale() -> bool | None:
    """Return True if git HEAD has advanced past the last-indexed commit SHA.

    Returns None when the comparison is inconclusive (not a git repo, or no
    SHA recorded yet). Callers should fall back to age-based staleness in
    that case — previously the False return silently suppressed the
    auto-reindex trigger even when the index was hours old.
    """
    try:
        import subprocess as _sp  # pylint: disable=import-outside-toplevel
        from core.config.paths import get_path as _gp  # pylint: disable=import-outside-toplevel
        head = _sp.check_output(
            ["git", "rev-parse", "HEAD"], text=True, stderr=_sp.DEVNULL
        ).strip()
        last_indexed_path = _gp("index/last_indexed.json")
        if not os.path.exists(last_indexed_path):
            return None  # no SHA stored yet — inconclusive
        with open(last_indexed_path, encoding="utf-8") as _f:
            import json as _j  # pylint: disable=import-outside-toplevel
            return _j.load(_f).get("commit_sha") != head
    except Exception:  # pylint: disable=broad-except
        return None


def _watcher_alive() -> bool:
    """True if a watcher process is currently running for this repo.

    Reads the heartbeat file (.cognirepo/watchers/heartbeat), which
    run_watcher_with_crash_guard() refreshes every 30 s for BOTH the
    `cognirepo watch` daemon and the in-process auto-watcher that `serve`
    starts. Falls back to the per-PID registry.

    This previously read `.cognirepo/watcher.pid` — a path nothing in the
    codebase has ever written (the daemon registers under
    .cognirepo/watchers/<pid>.json via daemon._pid_file). The function
    therefore always returned False, which silently disabled the
    "a live watcher means the index is not stale" guard in graph_stats and
    let it spawn a competing `index-repo --changed-only` process against a
    repo an active watcher was already writing. See COGNIREPO-D16.
    """
    try:
        from interface.cli.daemon import (  # pylint: disable=import-outside-toplevel
            _HEARTBEAT_STALE_THRESHOLD,
            _is_alive,
            is_watcher_running_for_path,
            read_heartbeat_for_path,
        )
        from core.config.paths import get_cognirepo_dir  # pylint: disable=import-outside-toplevel

        repo_root = os.path.dirname(os.path.abspath(get_cognirepo_dir()))
        # Path-scoped: a serve/watch process rooted at a *different* tree can
        # stamp this repo's heartbeat file, which previously read as liveness
        # for a watcher that was never watching us. See COGNIREPO-D-C.
        hb = read_heartbeat_for_path(repo_root)
        if hb:
            pid = int(hb.get("pid", -1))
            if _is_alive(pid):
                import datetime as _dt  # pylint: disable=import-outside-toplevel
                raw = str(hb.get("timestamp", "")).rstrip("Z")
                # write_heartbeat() stamps a naive UTC isoformat + "Z".
                beat = _dt.datetime.fromisoformat(raw).replace(tzinfo=_dt.timezone.utc)
                age = (_dt.datetime.now(_dt.timezone.utc) - beat).total_seconds()
                if age < _HEARTBEAT_STALE_THRESHOLD:
                    return True

        # Heartbeat missing/stale/foreign — fall back to the PID registry,
        # which also prunes dead entries as a side effect.
        return is_watcher_running_for_path(repo_root) is not None
    except Exception:  # pylint: disable=broad-except
        return False


_REINDEX_LOCK_ORPHAN_S = 30 * 60  # locks older than 30 min are considered orphaned


def _spawn_background_reindex(lock_path: str) -> bool:
    """Atomically acquire the reindex lock and spawn a background reindex.

    Returns True if the reindex subprocess was launched. Uses open(..., "x")
    so two concurrent tool calls cannot both acquire the lock, and clears
    orphaned locks left behind by a crashed reindex.
    """
    try:
        import subprocess as _sp  # pylint: disable=import-outside-toplevel
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
        if os.path.exists(lock_path):
            try:
                if time.time() - os.path.getmtime(lock_path) > _REINDEX_LOCK_ORPHAN_S:
                    os.remove(lock_path)  # orphaned lock — a reindex never takes 30 min lock-held
                else:
                    return False  # reindex already in flight
            except OSError:
                return False
        try:
            with open(lock_path, "x", encoding="utf-8"):
                pass
        except FileExistsError:
            return False  # lost the race to another caller
        _sp.Popen(
            ["cognirepo", "index-repo", "--changed-only", "--no-watch",
             "--remove-lock", lock_path],
            stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, close_fds=True,
        )
        return True
    except Exception:  # pylint: disable=broad-except
        return False


@contextlib.contextmanager
def _repo_ctx(repo_path: str | None):
    """
    Context manager that scopes one tool call to a specific repository.

    - repo_path=None  → yields (None, None, None); caller uses module-level singletons
                         and the server's configured cognirepo dir (no change in behaviour).
    - repo_path=<dir> → validates *repo_path* against the allowed-roots policy
                         (server's own project or registered in ~/.cognirepo/repos.json
                         after os.path.realpath), resolves storage via
                         get_cognirepo_dir_for_repo(), sets _CTX_DIR (thread-safe
                         ContextVar), loads fresh KnowledgeGraph + ASTIndexer for that
                         repo, yields (resolved_repo_path, graph, indexer).
                         Singletons are never mutated, preventing cross-repo leaks.
    """
    if repo_path is None:
        yield None, None, None
        return

    from core.config.paths import _CTX_DIR, get_cognirepo_dir_for_repo  # pylint: disable=import-outside-toplevel
    real_target, matched_root = _resolve_allowed_repo_path(repo_path)
    store_root = real_target if os.path.isdir(os.path.join(real_target, ".cognirepo")) else matched_root
    target_dir = get_cognirepo_dir_for_repo(store_root)
    token = _CTX_DIR.set(target_dir)
    try:
        from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
        from intelligence.indexer.ast_indexer import ASTIndexer  # pylint: disable=import-outside-toplevel
        g = KnowledgeGraph()
        idx = ASTIndexer(g)
        idx.load()
        yield store_root, g, idx
    finally:
        _CTX_DIR.reset(token)


# ── idle resource manager — evict heavy objects after TTL of inactivity ───────
_idle = get_idle_manager()
_idle.register_evict(evict_model)
_idle.register_evict(_evict_singletons)


# ── auto-store helpers ────────────────────────────────────────────────────────

def _extract_auto_store_text(tool_name: str, result) -> str:
    """
    Extract a storable text summary from a tool result.
    Returns empty string if the result has nothing worth storing.
    """
    try:
        if tool_name == "context_pack" and isinstance(result, dict):
            sections = result.get("sections", [])
            parts = [
                s.get("content", "")
                for s in sections
                if float(s.get("score", 0)) > 0.5 and s.get("content")
            ]
            return "\n\n".join(parts[:5])

        if tool_name == "semantic_search_code" and isinstance(result, list):
            parts = [
                f"{r.get('type','FUNCTION')} {r.get('name','')} in {r.get('file','')}:{r.get('line','')}"
                for r in result if r.get("name")
            ]
            return "\n".join(parts)

        if tool_name == "search_docs" and isinstance(result, list):
            parts = [r.get("snippet") or r.get("text") or "" for r in result if r]
            return "\n\n".join(p for p in parts if p)

        if tool_name == "who_calls" and isinstance(result, list):
            if not result:
                return ""
            callers = [r.get("caller", "") for r in result if r.get("caller")]
            return f"callers: {', '.join(callers[:20])}"

        if tool_name == "subgraph" and isinstance(result, dict):
            nodes = result.get("nodes", [])
            if not nodes:
                return ""
            node_strs = [f"{n.get('type','?')}:{n.get('node_id','')}" for n in nodes[:20]]
            return "subgraph nodes: " + ", ".join(node_strs)

        if tool_name == "dependency_graph" and isinstance(result, dict):
            parts = []
            for key in ("imports", "imported_by", "dependencies"):
                items = result.get(key, [])
                if items:
                    parts.append(f"{key}: {', '.join(str(i) for i in items[:15])}")
            return "\n".join(parts)

        if tool_name == "explain_change" and isinstance(result, dict):
            return result.get("explanation") or result.get("summary") or str(result)

    except Exception:  # pylint: disable=broad-except
        pass
    return ""


def _auto_store_hook(tool_name: str, result) -> None:
    """
    Best-effort auto-store for high-value tool results.
    Runs after the tool returns; never raises; never blocks the caller.
    """
    try:
        text = _extract_auto_store_text(tool_name, result)
        if not text:
            return
        from data.memory.auto_store import AutoStore  # pylint: disable=import-outside-toplevel
        importance = AutoStore.importance_for(tool_name, result)
        AutoStore().store_if_novel(text, source_tool=tool_name, importance=importance)
    except Exception:  # pylint: disable=broad-except
        pass  # auto-store is always best-effort


def _section_hit_key(section: dict) -> str:
    """The ``file::name`` key of the code symbol a context_pack section shows, or ``""``.

    A section names its place as ``file:line``; doc, memory and episodic sections are not symbols.
    """
    if section.get("bucket") != "code":
        return ""
    file, _, line = str(section.get("source", "")).rpartition(":")
    if not file or not line.isdigit():
        return ""
    from data.graph.graph_utils import behaviour_key  # pylint: disable=import-outside-toplevel
    for sym in _get_indexer().index_data.get("files", {}).get(file, {}).get("symbols", []):
        if sym.get("start_line") == int(line):
            return behaviour_key(sym["name"], file)
    return ""


def _targets_other_repo(repo_path: str | None) -> bool:
    """True when *repo_path* reads a store other than this server's own."""
    if repo_path is None:
        return False
    from core.config.paths import get_cognirepo_dir, get_cognirepo_dir_for_repo  # pylint: disable=import-outside-toplevel
    real_target, matched_root = _resolve_allowed_repo_path(repo_path)
    store_root = real_target if os.path.isdir(os.path.join(real_target, ".cognirepo")) else matched_root
    return os.path.realpath(get_cognirepo_dir_for_repo(store_root)) != os.path.realpath(get_cognirepo_dir())


def _behaviour_record_query(query: str, result, repo_path: str | None = None) -> None:
    """Best-effort behaviour tracking for retrieval calls. Never raises.

    Hits from another repository (*repo_path*) are not counted: their file::name keys would
    enter this repo's hot symbols and boost an unrelated file of the same path.
    """
    if not _behaviour_enabled():
        return
    try:
        if _targets_other_repo(repo_path):
            result = []
        import uuid as _uuid  # pylint: disable=import-outside-toplevel
        from data.graph.behaviour_tracker import BehaviourTracker  # pylint: disable=import-outside-toplevel
        from core.vector_db.local_vector_db import LocalVectorDB as _LVDB  # pylint: disable=import-outside-toplevel
        g = _get_graph()
        bt = BehaviourTracker(g, db_adapter=_LVDB(), store_fn=_store_memory)
        symbols: list[str] = []
        if isinstance(result, list):
            from data.graph.graph_utils import behaviour_key  # pylint: disable=import-outside-toplevel
            symbols = [behaviour_key(r.get("name", ""), r.get("file", "")) for r in result if isinstance(r, dict)]
        elif isinstance(result, dict):
            symbols = [_section_hit_key(sec) for sec in result.get("sections", []) if isinstance(sec, dict)]
        symbols = list(dict.fromkeys(s for s in symbols if s))     # one call counts a hit once
        qid = str(_uuid.uuid4())[:8]
        bt.record_query(qid, query, symbols)
        # Auto-feedback in MCP-only workflow: treat high-confidence results as useful
        # so symbol_weights accumulate even without a file watcher.
        high_conf_sections = []
        if isinstance(result, dict):
            high_conf_sections = [
                s for s in result.get("sections", [])
                if float(s.get("score", 0)) > 0.5
            ]
        elif isinstance(result, list):
            high_conf_sections = [r for r in result if isinstance(r, dict) and float(r.get("score", r.get("final_score", 0))) > 0.5]
        if high_conf_sections and symbols:
            bt.record_feedback(qid, useful=True)
        patterns = bt.data.get("interaction_style", {}).get("query_patterns", [])
        if len(patterns) % BehaviourTracker._STYLE_SUMMARIZE_EVERY == 0 and patterns:
            bt.summarize_interaction_style()
        bt.save()
    except Exception:  # pylint: disable=broad-except
        pass


_EMPTY_GRAPH_WARNING = {
    "warning": "Graph is empty. Run 'cognirepo index-repo .' first.",
    "results": [],
}


def _graph_is_empty() -> bool:
    return _get_graph().node_count() == 0


def _annotate_with_symbol(repo_list: list[dict], symbol: str) -> list[dict]:
    """For each repo entry, add symbol_locations if the symbol exists there."""
    from core.config.paths import _CTX_DIR, get_cognirepo_dir_for_repo  # pylint: disable=import-outside-toplevel
    for entry in repo_list:
        repo_path = entry.get("repo", "")
        if not repo_path or not os.path.isdir(repo_path):
            continue
        cognirepo_dir = get_cognirepo_dir_for_repo(repo_path)
        if not os.path.isdir(cognirepo_dir):
            continue
        token = _CTX_DIR.set(cognirepo_dir)
        try:
            from intelligence.indexer.ast_indexer import ASTIndexer  # pylint: disable=import-outside-toplevel
            from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
            idx = ASTIndexer(KnowledgeGraph())
            idx.load()
            locs = idx.lookup_symbol(symbol)
            if locs:
                entry["symbol_locations"] = [
                    {"file": l["file"], "line": l["line"]} for l in locs
                ]
        except Exception:  # pylint: disable=broad-except
            pass
        finally:
            _CTX_DIR.reset(token)
    return repo_list


def _events_summarize(kwargs: dict) -> str:
    try:
        from core.events import summarize_args  # pylint: disable=import-outside-toplevel
        return summarize_args(kwargs)
    except Exception:  # pylint: disable=broad-except
        return ""


_MCP_CLIENT: str | None = None  # MCP initialize clientInfo.name; one client per stdio process
_SESSION_ENDED = False
_CLIENT_ANNOUNCED = False
_CALL_COUNT = 0                 # tool.start + tool.shed this process emitted: the session's final call_count


def _client_name() -> str | None:
    """The connected client's ``clientInfo.name`` (e.g. ``claude-code``), cached once known.

    Only readable while a request is being handled, so it resolves on the first tool call.
    """
    global _MCP_CLIENT  # pylint: disable=global-statement
    cs = _cs_mod.CURRENT.get()
    if cs is not None:
        return cs.client
    if _MCP_CLIENT is None:
        try:
            info = mcp._mcp_server.request_context.session.client_params.clientInfo  # pylint: disable=protected-access
            _MCP_CLIENT = " ".join(str(info.name).split())[:64] or None
        except Exception:  # pylint: disable=broad-except
            pass
    return _MCP_CLIENT


def _emit_tool_event(type_: str, tool_name: str, trace_id: str | None = None, **fields) -> None:
    """Best-effort live event for the Engram console (#207). Never raises, never blocks a tool call."""
    try:
        from core import events  # pylint: disable=import-outside-toplevel
        global _CALL_COUNT  # pylint: disable=global-statement
        cs = _cs_mod.CURRENT.get()
        sid = cs.session_id if cs is not None else (_MCP_SESSION or {}).get("session_id")
        if type_ in ("tool.start", "tool.shed"):
            if cs is not None:
                with cs.lock:
                    cs.call_count += 1
            else:
                _CALL_COUNT += 1
        events.emit(type_, tool=tool_name, trace_id=trace_id, session_id=sid, client=_client_name(), **fields)
    except Exception:  # pylint: disable=broad-except
        pass


def _emit_session_event(type_: str) -> None:
    """``session.start`` / ``session.end`` for the console's active-vs-closed view (#208). Best-effort."""
    global _SESSION_ENDED  # pylint: disable=global-statement
    try:
        cs = _cs_mod.CURRENT.get()
        sid = cs.session_id if cs is not None else (_MCP_SESSION or {}).get("session_id")
        if not sid:
            return
        client = cs.client if cs is not None else _MCP_CLIENT
        calls = cs.call_count if cs is not None else _CALL_COUNT
        if type_ == "session.end":
            if (cs.ended if cs is not None else _SESSION_ENDED):
                return
            if cs is not None:
                cs.ended = True
            else:
                _SESSION_ENDED = True
        from core import events  # pylint: disable=import-outside-toplevel
        fields: dict = {}
        if type_ == "session.start":
            try:
                import psutil  # pylint: disable=import-outside-toplevel
                fields["proc_start"] = psutil.Process().create_time()   # tells a reused pid from this process
            except Exception:  # pylint: disable=broad-except
                pass
        events.emit(type_, session_id=sid, client=client, pid=os.getpid(), **fields)
        from datetime import datetime, timezone  # pylint: disable=import-outside-toplevel
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        store = events._default_store()  # pylint: disable=protected-access
        if type_ == "session.start":
            events.record_session(store, sid, client=client, pid=os.getpid(), started=now,
                                  proc_start=fields.get("proc_start"))
        else:
            events.record_session(store, sid, client=client, closed_at=now, last_activity=now,
                                  call_count=calls)
    except Exception:  # pylint: disable=broad-except
        pass


def _announce_client() -> None:
    """Learn the connected client's name now (at the first ``tools/list``) instead of at the first tool call,
    and tell the console: a ``session.client`` event plus the sessions sidecar. Idempotent, never raises."""
    global _CLIENT_ANNOUNCED  # pylint: disable=global-statement
    try:
        cs = _cs_mod.CURRENT.get()
        name = _client_name()
        sid = cs.session_id if cs is not None else (_MCP_SESSION or {}).get("session_id")
        if (cs.announced if cs is not None else _CLIENT_ANNOUNCED) or not name or not sid:
            return
        if cs is not None:
            cs.announced = True
        else:
            _CLIENT_ANNOUNCED = True
        from core import events  # pylint: disable=import-outside-toplevel
        events.emit("session.client", session_id=sid, client=name, pid=os.getpid())
        events.record_session(events._default_store(), sid, client=name)  # pylint: disable=protected-access
    except Exception:  # pylint: disable=broad-except
        pass


def _wrap_list_tools_for_client() -> bool:
    """Hook ``tools/list`` (sent right after ``initialize``) so the client name is known at connect time.
    Returns False — leaving behaviour unchanged — if the SDK does not expose the handler this way."""
    try:
        from mcp import types as _types  # pylint: disable=import-outside-toplevel
        handlers = mcp._mcp_server.request_handlers  # pylint: disable=protected-access
        orig = handlers.get(_types.ListToolsRequest)
        if orig is None or getattr(orig, "_cognirepo_client_hook", False):
            return orig is not None

        async def _hooked(req):  # noqa: ANN001, ANN202
            _announce_client()
            return await orig(req)

        _hooked._cognirepo_client_hook = True  # type: ignore[attr-defined]
        handlers[_types.ListToolsRequest] = _hooked
        return True
    except Exception:  # pylint: disable=broad-except
        return False


def _store_busy_result(tool_name: str, exc: LockTimeout) -> dict:
    """Return the same retryable response for traced and lightweight write tools."""
    logger.warning("mcp.tool.store_busy tool=%s lock=%s", tool_name,
                   getattr(exc, "lock_path", None) or getattr(exc, "lock_file", "?"))
    return {"error": busy_message(exc), "busy": True, "retryable": True, "tool": tool_name}


def _result_count(result: list) -> int:
    """Matches in a list result. A hint-only entry reports a miss, so it is not one."""
    return sum(1 for r in result if not (isinstance(r, dict) and set(r) == {"hint"}))


def _traced(tool_name: str, fn, *args, **kwargs):
    """
    Run a tool function with:
      1. Circuit-breaker check  — shed load when RSS or storage is over limit
      2. Concurrency gate       — serialise up to _TOOL_MAX_CONCURRENT calls;
                                  extra callers queue (block) for up to
                                  _TOOL_ACQUIRE_TIMEOUT seconds before giving up
      3. Trace logging
    """
    _idle.touch()  # reset idle timer on every tool invocation

    # ── circuit breaker ──────────────────────────────────────────────────────
    try:
        get_breaker().check()
    except CircuitOpenError as exc:
        logger.warning("mcp.tool.shed_load tool=%s reason=%s", tool_name, exc)
        _emit_tool_event("tool.shed", tool_name, reason="circuit_open")
        return {"error": str(exc), "shed": True}

    # ── concurrency gate ─────────────────────────────────────────────────────
    acquired = _TOOL_SEMAPHORE.acquire(blocking=True, timeout=_TOOL_ACQUIRE_TIMEOUT)
    if not acquired:
        msg = (
            f"[cognirepo] tool '{tool_name}' timed out waiting for a slot "
            f"(max_concurrent={_TOOL_MAX_CONCURRENT}, "
            f"timeout={_TOOL_ACQUIRE_TIMEOUT:.0f}s). "
            "Retry in a moment or increase COGNIREPO_CB_MAX_CONCURRENT."
        )
        logger.warning("mcp.tool.congestion tool=%s", tool_name)
        _emit_tool_event("tool.shed", tool_name, reason="congestion")
        return {"error": msg, "shed": True}

    tid = new_trace_id()
    logger.info("mcp.tool.start", extra={"tool": tool_name, "trace_id": tid})
    _t0 = time.monotonic()
    _emit_tool_event("tool.start", tool_name, tid, args_summary=_events_summarize(kwargs))
    try:
        result = fn(*args, **kwargs)
        logger.info("mcp.tool.end", extra={"tool": tool_name, "status": "ok"})
        get_breaker().record_success()
        # Record tool call in the MCP session for get_session_history() visibility
        _query = kwargs.get("query") or kwargs.get("name") or kwargs.get("text") or kwargs.get("function_name") or ""
        _result_summary = (
            f"status={result.get('status','ok')} tokens={result.get('token_count','')} "
            f"sections={len(result.get('sections', []))}"
            if isinstance(result, dict) else f"{_result_count(result)} results"
            if isinstance(result, list) else "done"
        )
        _record_mcp_tool_call(tool_name, str(_query)[:200], _result_summary)
        _emit_tool_event("tool.end", tool_name, tid, dur_ms=int((time.monotonic() - _t0) * 1000),
                         result_summary=_result_summary)
        return result
    except RepoPathError:
        raise
    except LockTimeout as exc:
        # Another process held a store lock longer than we were willing to wait (StoreBusy from
        # store_lock(), or a raw filelock.Timeout from a lock that has not been moved onto it). Not a
        # crash and not data loss: nothing was written under the lock we could not take. Tell the
        # agent plainly that it can retry, instead of a filelock traceback (COGNIREPO-141).
        _emit_tool_event("tool.error", tool_name, tid, dur_ms=int((time.monotonic() - _t0) * 1000),
                         error="StoreBusy", retryable=True)
        return _store_busy_result(tool_name, exc)
    except Exception as exc:
        logger.exception("mcp.tool.error", extra={"tool": tool_name})
        _emit_tool_event("tool.error", tool_name, tid, dur_ms=int((time.monotonic() - _t0) * 1000),
                         error=type(exc).__name__)    # the class only: a message may carry user data
        raise
    finally:
        _TOOL_SEMAPHORE.release()


def _handles_store_busy(fn):
    """Handle lock contention without adding concurrency gates to lightweight writes."""
    @wraps(fn)
    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except LockTimeout as exc:
            return _store_busy_result(fn.__name__, exc)

    return wrapped


@mcp.tool()
def store_memory(text: str, source: str = "", repo_path: str | None = None) -> dict:
    """
    Store a semantic memory. A non-empty `conflicts` list means a similar memory exists:
    replace it with supersede_learning.
    """
    with _repo_ctx(repo_path):
        result = _traced("store_memory", _store_memory, text, source)
        if not result.get("error"):          # a shed / busy result stored nothing: don't record it as stored
            intercept_after_store(text, source=source)
        # conflicts are already detected against the vector DB in _store_memory and
        # include the ChromaDB document id needed by supersede_learning.
        # Normalise field name (conflict_type → type) for API consistency.
        result["conflicts"] = [
            {
                "id": c.get("id", ""),
                "text": c.get("text", ""),
                "type": c.get("conflict_type", c.get("type", "semantic_overlap")),
            }
            for c in result.get("conflicts", [])
        ]
    return result


@mcp.tool()
@_handles_store_busy
def supersede_learning(
    old_id: str,
    new_text: str,
    learning_type: str = "fact",
    repo_path: str | None = None,
) -> dict:
    """
    Replace a wrong memory. old_id: ID from store_memory's conflicts list.
    """
    with _repo_ctx(repo_path):
        # ChromaDB IDs are numeric strings ("0", "42", …).  Verify the old
        # entry exists in the vector DB before removing it and storing a replacement.
        found_old = False
        new_chroma_id = ""
        try:
            from core.vector_db.factory import get_vector_adapter as _gva  # pylint: disable=import-outside-toplevel
            from data.memory.semantic_memory import SemanticMemory as _SM  # pylint: disable=import-outside-toplevel
            _db = _gva()
            numeric_id = int(old_id)
            if _db.exists(numeric_id):
                _db.remove([numeric_id])
                found_old = True
                _sm = _SM()
                _sm.store(new_text)
                new_chroma_id = str(_sm.db._next_id - 1)
        except LockTimeout:
            # A busy vector store is retryable, not a missing learning-store ID.
            raise
        except Exception:  # pylint: disable=broad-except
            # Not a numeric vector ID — fall through to learning-store path.
            pass

        if not found_old:
            # Fallback: try learning-store supersede (for structured learnings).
            from data.memory.learning_store import get_learning_store as _gls  # pylint: disable=import-outside-toplevel
            ls_result = _gls().supersede_learning(old_id, new_text, learning_type)
            return ls_result

    return {"found_old": found_old, "new_id": new_chroma_id}


@mcp.tool()
def retrieve_memory(query: str, top_k: int = 5, include_org: bool = False, repo_path: str | None = None,
                    include_archived: bool = False) -> list:
    """
    Top-k memories most similar to the query. include_org also queries sibling repos.
    include_archived adds keyword hits from `prune --archive`.
    """
    with _repo_ctx(repo_path):
        results = _traced("retrieve_memory", _retrieve_memory, query, top_k)

        if include_org:
            from intelligence.retrieval.cross_repo import CrossRepoRouter  # pylint: disable=import-outside-toplevel
            router = CrossRepoRouter()
            org_results = router.query_org_memories(query, top_k=top_k)
            results.extend(org_results)
            results.sort(key=lambda x: x.get("final_score", x.get("score", 0.0)), reverse=True)
            results = results[:top_k]

        if include_archived:
            from data.memory.memory_archive import search_archived_memories  # pylint: disable=import-outside-toplevel
            results = results + search_archived_memories(query, top_k)

        if not results:
            try:
                from core.config.paths import get_path  # pylint: disable=import-outside-toplevel
                from core.vector_db.chroma_adapter import chroma_had_prior_memories  # pylint: disable=import-outside-toplevel
                _chroma_path = get_path("vector_db/chroma")
                if chroma_had_prior_memories(_chroma_path):
                    _chroma_empty = not os.path.exists(os.path.join(_chroma_path, "chroma.sqlite3"))
                    if not _chroma_empty:
                        import chromadb as _chromadb  # pylint: disable=import-outside-toplevel
                        _c = _chromadb.PersistentClient(path=_chroma_path)
                        _chroma_empty = _c.get_or_create_collection("cognirepo").count() == 0
                    if _chroma_empty:
                        results = [{
                            "warning": (
                                f"ChromaDB semantic store at {_chroma_path} is missing or empty "
                                "(0 vectors), although memories were previously stored here."
                            ),
                            "hint": (
                                "Restore vector_db/chroma from backup; without a backup, "
                                "store memories again with: cognirepo store-memory"
                            ),
                        }]
            except Exception:  # pylint: disable=broad-except
                pass

        try:
            from interface.tools.context_pack import save_query_context  # pylint: disable=import-outside-toplevel
            save_query_context(query, tool="retrieve_memory", repo_root=repo_path)
        except Exception:  # pylint: disable=broad-except
            pass
    return results


@mcp.tool()
@_handles_store_busy
def record_decision(
    summary: str,
    rationale: str = "",
    affected_files: list | None = None,
    repo_path: str | None = None,
) -> dict:
    """
    Record a non-obvious decision or bug root-cause (the WHY). Skip routine changes.
    """
    with _repo_ctx(repo_path):
        log_event(
            event=f"decision: {summary}",
            metadata={
                "type": "decision",
                "summary": summary,
                "rationale": rationale,
                "affected_files": affected_files or [],
            },
        )
    return {"stored": True, "searchable_via": "episodic_search"}


@mcp.tool()
def org_search(query: str, top_k: int = 5) -> list:
    """
    FALLBACK: use org_wide_search first; this text-matches org repos when that returns nothing.
    """
    from intelligence.retrieval.cross_repo import CrossRepoRouter  # pylint: disable=import-outside-toplevel
    router = CrossRepoRouter()
    return router.query_org_memories(query, top_k=top_k)


@mcp.tool()
def org_wide_search(query: str, top_k: int = 5) -> dict:
    """
    Default cross-repo search across ALL registered repos. Check repos_skipped in the
    result if a service is missing. Fallback: org_search.
    """
    from intelligence.retrieval.cross_repo import CrossRepoRouter  # pylint: disable=import-outside-toplevel
    router = CrossRepoRouter()
    results, meta = router.query_all_org_repos(query, top_k=top_k, return_meta=True)
    return {
        "results": results,
        "count": len(results),
        "repos_searched": meta.get("repos_searched", []),
        "repos_skipped": meta.get("repos_skipped", []),
    }


@mcp.tool()
def cross_repo_search(query: str, scope: str = "project", top_k: int = 5) -> dict:
    """
    Search sibling repos' memories. scope: "project" (default) or "org" (broad, use sparingly).
    """
    from intelligence.retrieval.cross_repo import CrossRepoRouter  # pylint: disable=import-outside-toplevel
    router = CrossRepoRouter()
    if scope == "project":
        results = router.query_project_memories(query, top_k=top_k)
    else:
        results = router.query_org_memories(query, top_k=top_k)
    return {
        "scope": scope,
        "results": results,
        "project": router._project_name,
        "org": router.org_name,
        "sibling_count": len(router.get_sibling_repos()),
    }


@mcp.tool()
def list_org_context() -> dict:
    """Show org, project and sibling repos of the current repo. Call first for cross-repo questions."""
    from intelligence.retrieval.cross_repo import CrossRepoRouter  # pylint: disable=import-outside-toplevel
    from data.graph.org_graph import get_org_graph  # pylint: disable=import-outside-toplevel
    router = CrossRepoRouter()
    summary = router.get_context_summary()

    # Enrich sibling repos with service metadata stored on OrgGraph nodes
    try:
        og = get_org_graph()
        enriched = []
        for repo_path in summary.get("sibling_repos", []):
            abs_path = os.path.abspath(repo_path)
            node_data = og.G.nodes.get(abs_path, {})
            entry: dict = {"path": repo_path, "name": os.path.basename(repo_path)}
            for key in ("service_type", "port", "api_base_url"):
                if key in node_data:
                    entry[key] = node_data[key]
            enriched.append(entry)
        summary["sibling_repos"] = enriched

        # Add child services (only populated when this is an orchestrator/parent repo)
        _SERVICE_KEYS = ("service_type", "port", "api_base_url", "name")
        child_paths = og.get_children(os.path.abspath("."))
        child_repos = []
        for cp in child_paths:
            nd = og.G.nodes.get(cp, {})
            entry = {"path": cp, "name": os.path.basename(cp)}
            for k in _SERVICE_KEYS:
                if k in nd:
                    entry[k] = nd[k]
            child_repos.append(entry)
        if child_repos:
            summary["child_repos"] = child_repos
    except Exception:  # pylint: disable=broad-except
        pass  # fall back to plain list if org graph unavailable

    return summary


@mcp.tool()
def org_dependencies(depth: int = 2) -> dict:
    """
    Inter-repo dependency graph (dependencies and dependents) up to `depth` hops.
    """
    from intelligence.retrieval.cross_repo import CrossRepoRouter  # pylint: disable=import-outside-toplevel
    from data.graph.org_graph import get_org_graph  # pylint: disable=import-outside-toplevel

    router = CrossRepoRouter()
    og = get_org_graph()
    current = os.path.abspath(".")

    deps = og.get_dependencies(current, depth=depth)
    dependents = og.get_dependents(current, depth=depth)

    result = {
        "current_repo": current,
        "current_repo_name": os.path.basename(current),
        "organization": router.org_name,
        "direct_dependencies": [d for d in deps if d["depth"] == 1],
        "transitive_dependencies": [d for d in deps if d["depth"] > 1],
        "direct_dependents": [d for d in dependents if d["depth"] == 1],
        "transitive_dependents": [d for d in dependents if d["depth"] > 1],
    }

    # ── parent rollup ─────────────────────────────────────────────────────
    # When called from an org parent, the parent's own edges are only
    # CHILD_OF — the CALLS_API topology lives on the children. Roll those
    # edges up so the parent view shows the actual service call chain
    # (e.g. client → npci-service → bank-service) instead of a flat list.
    try:
        service_topology: list[dict] = []
        for child in og.get_children(current):
            for _, nb, ed in og.G.out_edges(child, data=True):
                if ed.get("kind") != "CALLS_API" or ed.get("direction") != "forward":
                    continue
                entry = {
                    "src": os.path.basename(child),
                    "dst": os.path.basename(nb),
                    "kind": "CALLS_API",
                    "auto": ed.get("auto", False),
                }
                for _k in ("caller_fn", "caller_file", "endpoint_pattern", "endpoint_fn"):
                    if _k in ed:
                        entry[_k] = ed[_k]
                service_topology.append(entry)
        if service_topology:
            result["service_topology"] = service_topology
    except Exception:  # pylint: disable=broad-except
        pass

    return result


@mcp.tool()
@_handles_store_busy
def link_repos(
    src_repo: str,
    dst_repo: str,
    relationship: str = "imports",
    note: str = "",
    service_type: str = "",
    port: int = 0,
    api_base_url: str = "",
) -> dict:
    """
    Record a dependency between two repos in the org graph. Call when you find that one repo imports or calls another. Only for repos registered via cognirepo init.
    relationship: imports | calls_api | shares_schema | discovered | child_of src_repo, dst_repo: absolute paths. service_type (optional): rest_api | grpc | worker | frontend | library.
    """
    src_repo, _ = _resolve_allowed_repo_path(src_repo)
    dst_repo, _ = _resolve_allowed_repo_path(dst_repo)
    from data.graph.org_graph import get_org_graph, invalidate_org_graph  # pylint: disable=import-outside-toplevel
    kind_map = {
        "imports": "IMPORTS",
        "calls_api": "CALLS_API",
        "shares_schema": "SHARES_SCHEMA",
        "discovered": "DISCOVERED",
        "child_of": "CHILD_OF",
    }
    kind = kind_map.get(relationship.lower(), "DISCOVERED")
    invalidate_org_graph()  # a cached graph would restore edges removed by another process
    og = get_org_graph()
    og.link_repos(src_repo, dst_repo, kind=kind, note=note)
    # Store microservice metadata on the destination node (must be after link_repos adds the node)
    svc_meta: dict = {}
    if service_type:
        svc_meta["service_type"] = service_type
    if port:
        svc_meta["port"] = port
    if api_base_url:
        svc_meta["api_base_url"] = api_base_url
    if svc_meta:
        abs_dst = os.path.abspath(dst_repo)
        if abs_dst in og.G.nodes:
            og.G.nodes[abs_dst].update(svc_meta)
    og.save()
    invalidate_org_graph()
    return {"linked": True, "edge": {"src": src_repo, "dst": dst_repo, "kind": kind}}


def _resolve_repo_for_symbol(symbol: str, og) -> str | None:
    """Return the repo path that contains `symbol`, by searching each registered repo's
    AST index.

    Search order: leaf (child) repos first, then orchestrators.  This prevents an
    orchestrator whose FAISS index was built from the root directory (and thus contains
    all children's symbols) from shadowing the real owner.
    """
    from core.config.paths import _CTX_DIR, get_cognirepo_dir_for_repo  # pylint: disable=import-outside-toplevel
    from intelligence.indexer.ast_indexer import ASTIndexer  # pylint: disable=import-outside-toplevel
    from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel

    sym_lower = symbol.lower()

    all_repos = og.list_repos()
    # Separate orchestrators (role="orchestrator") from leaf repos so children are checked first.
    def _is_orchestrator(rp: str) -> bool:
        return og.G.nodes.get(rp, {}).get("role") == "orchestrator"

    ordered = [r for r in all_repos if not _is_orchestrator(r)] + \
              [r for r in all_repos if     _is_orchestrator(r)]

    for repo_path in ordered:
        if not os.path.isdir(repo_path):
            continue
        cognirepo_dir = get_cognirepo_dir_for_repo(repo_path)
        if not os.path.isdir(cognirepo_dir):
            continue
        tok = _CTX_DIR.set(cognirepo_dir)
        try:
            kg = KnowledgeGraph()
            idx = ASTIndexer(graph=kg)
            idx.load()
            for entry in (idx.faiss_meta or []):
                name = entry.get("name", "")
                fp   = entry.get("file", "")
                if sym_lower in name.lower() or sym_lower in fp.lower():
                    return repo_path
        except Exception:  # pylint: disable=broad-except
            pass
        finally:
            _CTX_DIR.reset(tok)
    return None


@mcp.tool()
def cross_repo_traverse(
    symbol: str | None = None,
    start_repo: str | None = None,
    direction: str = "both",
    depth: int = 2,
) -> dict:
    """
    Walk the org dependency graph from start_repo (or the repo owning `symbol`).
    direction: "dependencies" | "dependents" | "both".
    """
    from data.graph.org_graph import get_org_graph  # pylint: disable=import-outside-toplevel

    og = get_org_graph()
    if start_repo:
        current = os.path.abspath(start_repo)
    elif symbol:
        # Auto-resolve: find which registered repo owns this symbol.
        # Avoids always defaulting to CWD (parent orchestrator) when the symbol
        # lives in a child service.
        current = _resolve_repo_for_symbol(symbol, og) or os.path.abspath(".")
    else:
        current = os.path.abspath(".")

    result: dict = {
        "start_repo": current,
        "start_repo_name": os.path.basename(current),
        "direction": direction,
        "depth": depth,
    }

    _MAX_REPOS = 100

    if direction in ("dependencies", "both"):
        deps = og.get_dependencies(current, depth=depth)
        if symbol:
            deps = _annotate_with_symbol(deps, symbol)
        result["dependencies"] = deps[:_MAX_REPOS]
        if len(deps) > _MAX_REPOS:
            result["dependencies_truncated"] = True

    if direction in ("dependents", "both"):
        dependents = og.get_dependents(current, depth=depth)
        if symbol:
            dependents = _annotate_with_symbol(dependents, symbol)
        result["dependents"] = dependents[:_MAX_REPOS]
        if len(dependents) > _MAX_REPOS:
            result["dependents_truncated"] = True

    if symbol:
        result["symbol"] = symbol

    return result


_UNSUPPORTED_HINT_MIN_SHARE = 0.25
_unsupported_hint_cache: dict[str, str | None] = {}


def _unsupported_language_hint(root: str | None) -> str | None:
    """Return a hint if the repository has a meaningful share of unsupported code languages."""
    if not root or not os.path.isdir(root):
        return None
    cache_key = os.path.realpath(root)
    if cache_key in _unsupported_hint_cache:
        return _unsupported_hint_cache[cache_key]

    from intelligence.indexer.ast_indexer import _effective_skip_dirs  # pylint: disable=import-outside-toplevel
    from intelligence.indexer.language_registry import (  # pylint: disable=import-outside-toplevel
        known_extensions,
        supported_language_labels,
        unsupported_language_label,
    )

    known = set(known_extensions())
    skip_dirs = _effective_skip_dirs()
    supported_count = 0
    unsupported_count = 0
    found: set[str] = set()

    for _dirpath, dirnames, filenames in os.walk(cache_key):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        for fname in filenames:
            _, ext = os.path.splitext(fname)
            if not ext:
                continue
            if ext in known:
                supported_count += 1
            else:
                label = unsupported_language_label(ext)
                if label is not None:
                    unsupported_count += 1
                    found.add(label)

    total_code = supported_count + unsupported_count
    if not found or (supported_count > 0 and unsupported_count / total_code < _UNSUPPORTED_HINT_MIN_SHARE):
        _unsupported_hint_cache[cache_key] = None
        return None

    supported = supported_language_labels()
    langs = ", ".join(sorted(found))
    hint = f"{langs} is not indexed (supported: {', '.join(supported)})"
    _unsupported_hint_cache[cache_key] = hint
    return hint


def _server_repo_root() -> str | None:
    """Root of the repo the server was started for; None when its store is not a local .cognirepo/."""
    from core.config.paths import get_cognirepo_dir  # pylint: disable=import-outside-toplevel

    store = os.path.abspath(get_cognirepo_dir())
    if os.path.basename(store) != ".cognirepo":
        return None
    root = os.path.dirname(store)
    # ~/.cognirepo is the global store, not a repo: walking $HOME would stall the call.
    return None if os.path.realpath(root) == os.path.realpath(os.path.expanduser("~")) else root


def _lookup_miss(name: str, root: str | None, index_empty: bool) -> list:
    """
    The result for a symbol that was not found: one hint entry, never a bare [].

    An empty list reads as "this symbol does not exist"; the usual cause is a missing
    index, a file the index has not seen yet, or a language it does not parse.

    root is the caller's repo_path, None for the server's own repo. Call this outside
    _repo_ctx(): behaviour tracking loads the server's graph singleton, which would
    otherwise be bound to that repo.
    """
    _behaviour_record_query(name, [])
    command = f"cognirepo index-repo {shlex.quote(root) if root else '.'}"
    if index_empty:
        hint = f"The index is empty, so this lookup cannot tell whether {name!r} exists. Run: {command}"
    else:
        hint = f"No definition found for: {name!r}. If it is in a new or changed file, run: {command}"
    # index-repo reads `git ls-files`, so an untracked new file needs `git add` first.
    hint += " (in a git repository, `git add` new files first or they are skipped)."
    unsupported = _unsupported_language_hint(root or _server_repo_root())
    if unsupported:
        hint += f" Also, {unsupported}."
    return [{"hint": hint}]


@mcp.tool()
def lookup_symbol(name: str, include_org: bool = False, repo_path: str | None = None) -> list:
    """
    Where a symbol is defined or called. Exact names only; use semantic_search_code
    for concepts.
    """
    with _repo_ctx(repo_path) as (_root, _, idx):
        if idx is None:
            idx = _get_indexer()
        # Symbols come from the AST index, not the graph (which is empty after --no-graph).
        index_empty = not idx.index_data.get("files")
        locations = [] if index_empty else idx.lookup_symbol(name)
        if not locations and not index_empty:
            try:
                from intelligence.indexer.on_demand import expand_on_access_for_symbol  # pylint: disable=import-outside-toplevel
                if expand_on_access_for_symbol(name, _root, idx):
                    locations = idx.lookup_symbol(name)
            except Exception:  # pylint: disable=broad-except
                pass
        result = []
        # the index names a method by its bare name, so `Class.method` and a padded name match on that
        bare_names = {name.strip(), name.strip().rpartition(".")[2]}
        for loc in locations:
            file_path = loc["file"]
            line = loc["line"]
            sym_type = "UNKNOWN"
            file_data = idx.index_data["files"].get(file_path, {})
            for sym in file_data.get("symbols", []):
                if sym["name"] in bare_names and sym["start_line"] == line:
                    sym_type = sym["type"]
                    break
            result.append({"file": file_path, "line": line, "type": sym_type, "repo": "local"})

        if include_org:
            from intelligence.retrieval.cross_repo import CrossRepoRouter  # pylint: disable=import-outside-toplevel
            from intelligence.indexer.ast_indexer import ASTIndexer  # pylint: disable=import-outside-toplevel
            from core.config.paths import _CTX_DIR, get_cognirepo_dir_for_repo  # pylint: disable=import-outside-toplevel

            router = CrossRepoRouter()
            for repo in router.get_sibling_repos():
                cognirepo_dir = get_cognirepo_dir_for_repo(repo)
                if not os.path.isdir(cognirepo_dir):
                    continue
                sib_token = _CTX_DIR.set(cognirepo_dir)
                try:
                    from data.graph.knowledge_graph import KnowledgeGraph as _KG  # pylint: disable=import-outside-toplevel
                    sib_indexer = ASTIndexer(_KG())
                    sib_indexer.load()
                    sib_locs = sib_indexer.lookup_symbol(name)
                    for sl in sib_locs:
                        sl["repo"] = os.path.basename(repo)
                        result.append(sl)
                except Exception:  # pylint: disable=broad-except
                    pass
                finally:
                    _CTX_DIR.reset(sib_token)

    if not result:
        return _lookup_miss(name, _root, index_empty)

    # an exact definition hit counts, under the key the ranking looks up (#577)
    bare = name.strip().rpartition(".")[2]
    _behaviour_record_query(name, [{"name": bare, "file": r["file"], "score": 1.0}
                                   for r in result if r.get("repo") == "local"], repo_path)
    return result


@mcp.tool()
def search_token(word: str, repo_path: str | None = None) -> dict:
    """
    Word search across symbol names, docstrings and comments.
    """
    with _repo_ctx(repo_path) as (_root, _g, idx):
        if idx is None:
            idx = _get_indexer()
        locations = idx.lookup_word(word.lower().strip())
    if not locations:
        return {"results": [], "count": 0, "word": word}
    return {"results": locations, "count": len(locations), "word": word}


def _who_calls_dynamic_fallback(function_name: str, repo_root: str | None = None) -> list[dict]:
    """
    Grep fallback for callers not captured in the call graph.

    Three search patterns:
    1. String-literal dynamic dispatch: "fn_name" / 'fn_name' next to scheduler/signal keywords
    2. Go receiver method calls: .fn_name( in .go files
    3. General function calls: fn_name( in any source file (broader net)
    """
    import subprocess  # pylint: disable=import-outside-toplevel
    import re as _re  # pylint: disable=import-outside-toplevel

    repo_root = repo_root or os.environ.get("COGNIREPO_ROOT", os.getcwd())
    results = []
    seen_locs: set[str] = set()

    def _add_result(fpath: str, lineno_s: str, code: str, found_via: str) -> None:
        loc_key = f"{fpath}:{lineno_s}"
        if loc_key in seen_locs:
            return
        seen_locs.add(loc_key)
        try:
            rel_path = os.path.relpath(fpath, repo_root)
        except ValueError:
            rel_path = fpath
        results.append({
            "caller": f"{found_via}::{rel_path}:{lineno_s}",
            "file": rel_path,
            "line": int(lineno_s),
            "code_snippet": code.strip()[:120],
            "found_via": found_via,
        })

    try:
        # ── Pattern 1: dynamic dispatch (Python/JS/TS string argument patterns) ─
        proc = subprocess.run(  # nosec B603
            ["grep", "-rn", "--include=*.py", "--include=*.js", "--include=*.ts",
             function_name, repo_root],
            capture_output=True, text=True, timeout=10,
        )
        for line in proc.stdout.splitlines():
            parts = line.split(":", 2)
            if len(parts) < 3:
                continue
            fpath, lineno_s, code = parts
            if (f"def {function_name}" in code or f"class {function_name}" in code):
                continue
            if (function_name in code and
                    (f'"{function_name}"' in code or f"'{function_name}'" in code or
                     any(kw in code for kw in ["add_job", "connect", "route", "task",
                                               "signal", "register", "handler", "callback"]))):
                _add_result(fpath, lineno_s, code, "dynamic_dispatch_fallback")

        # ── Pattern 2: Go receiver method calls — .fn_name( ────────────────────
        go_pattern = rf"\.{_re.escape(function_name)}\s*\("
        proc_go = subprocess.run(  # nosec B603
            ["grep", "-rn", "-E", "--include=*.go", go_pattern, repo_root],
            capture_output=True, text=True, timeout=10,
        )
        for line in proc_go.stdout.splitlines():
            parts = line.split(":", 2)
            if len(parts) < 3:
                continue
            fpath, lineno_s, code = parts
            # Skip the definition line itself
            if f"func " in code and function_name in code:
                continue
            _add_result(fpath, lineno_s, code, "go_receiver_fallback")

        # ── Pattern 3: Java/Kotlin method calls — .fn_name( ────────────────────
        proc_jvm = subprocess.run(  # nosec B603
            ["grep", "-rn", "-E", "--include=*.java", "--include=*.kt",
             rf"\.{_re.escape(function_name)}\s*\(", repo_root],
            capture_output=True, text=True, timeout=10,
        )
        for line in proc_jvm.stdout.splitlines():
            parts = line.split(":", 2)
            if len(parts) < 3:
                continue
            fpath, lineno_s, code = parts
            _add_result(fpath, lineno_s, code, "jvm_method_fallback")

    except Exception as _exc:  # pylint: disable=broad-except
        import logging as _logging  # pylint: disable=import-outside-toplevel
        _logging.getLogger(__name__).warning("who_calls grep fallback failed: %s", _exc)
    return results


def _exclude_indexed_callers(matches: list[dict], callers: list[dict], indexer) -> list[dict]:
    """Drop text matches within a caller already represented by the graph."""
    from data.graph.graph_utils import node_id_from_symbol_record  # pylint: disable=import-outside-toplevel

    match_files = {match["file"] for match in matches}
    if not any(caller["file"] in match_files for caller in callers):
        return matches
    try:
        indexed_files = (indexer if indexer is not None else _get_indexer()).index_data.get("files", {})
    except Exception as exc:  # pylint: disable=broad-except
        logger.debug("who_calls: caller ranges unavailable: %s", exc)
        indexed_files = {}
    ranges: dict[str, list[tuple[int, int]]] = {}
    for caller in callers:
        file_path, start = caller["file"], caller["line"]
        if file_path not in match_files:
            continue
        symbols = indexed_files.get(file_path, {}).get("symbols", [])
        end = next(
            (symbol.get("end_line", start) for symbol in symbols
             if symbol.get("start_line") == start
             and node_id_from_symbol_record(symbol, file_path) == caller["caller"]),
            start,
        )
        ranges.setdefault(file_path, []).append((start, end))
    return [
        match for match in matches
        if not any(start <= match["line"] <= end for start, end in ranges.get(match["file"], []))
    ]


@mcp.tool()
def who_calls(function_name: str, repo_path: str | None = None) -> dict:
    """
    Return graph callers and `possible_callers` from ambiguous names or text scans.
    Expensive on large graphs.
    """
    max_callers = 50
    possible_caller_note = "Review possible_callers before treating the function as unused."
    with _repo_ctx(repo_path) as (repo_root, g, idx):
        if g is None:
            if _graph_is_empty():
                logger.info("who_calls: graph empty, returning empty dict")
                return {
                    "local_callers": [], "cross_repo_callers": [], "possible_callers": [],
                    "truncated": False,
                }
            g = _get_graph()
        else:
            if g.node_count() == 0:
                logger.info("who_calls: graph empty for repo_path, returning empty dict")
                return {
                    "local_callers": [], "cross_repo_callers": [], "possible_callers": [],
                    "truncated": False,
                }

        from data.graph.knowledge_graph import EdgeType  # pylint: disable=import-outside-toplevel

        # After stub resolution, callers may have been moved to real file-qualified
        # nodes (e.g. "utils/auth.py::verify_token") or remain as "symbol::verify_token".
        # Search both to catch either case.
        callee_node = f"symbol::{function_name}"
        _real_callee: str | None = None
        has_stub = g.node_exists(callee_node)
        owner, _, member = function_name.rpartition(".")
        _candidates = []
        bare_nodes = []
        if not has_stub or owner:
            for node in g.node_ids():
                if node.endswith(f"::{function_name}") and not node.startswith("symbol::"):
                    _candidates.append(node)
                elif owner and member and node.endswith(f"::{member}"):
                    bare_nodes.append(node)
        if not has_stub:
            if _candidates:
                _real_callee = _candidates[0]
            else:
                fallback = _who_calls_dynamic_fallback(function_name, repo_root)
                response = {
                    "local_callers": [],
                    "cross_repo_callers": [],
                    "possible_callers": fallback[:max_callers],
                    "truncated": len(fallback) > max_callers,
                }
                if fallback:
                    response["coverage_note"] = possible_caller_note
                return response

        from intelligence.indexer import tombstones as _tomb  # pylint: disable=import-outside-toplevel
        _gone = _tomb.hidden()      # deleted, not yet purged (COGNIREPO-169)

        def _collect_callers(node: str, found_via: str) -> list[dict]:
            callers: list[dict] = []
            for caller in g.successors(node):
                edge_data = g.edge_data(node, caller) or {}
                if edge_data.get("rel") == EdgeType.CALLS:
                    node_data = g.node_attrs(caller)
                    if node_data.get("file", "") in _gone:
                        continue
                    callers.append({
                        "caller": caller,
                        "file": node_data.get("file", ""),
                        "line": node_data.get("line", -1),
                        "source": found_via,
                    })
            return callers

        _search_node = _real_callee or callee_node
        result = _collect_callers(_search_node, "graph")

        if not result:
            # Legacy direction: predecessors with CALLED_BY
            for caller in g.predecessors(_search_node):
                edge_data = g.edge_data(caller, _search_node) or {}
                if edge_data.get("rel") == EdgeType.CALLED_BY:
                    node_data = g.node_attrs(caller)
                    if node_data.get("file", "") in _gone:
                        continue
                    result.append({
                        "caller": caller,
                        "file": node_data.get("file", ""),
                        "line": node_data.get("line", -1),
                        "source": "graph_legacy",
                    })
        possible_callers: list[dict] = []
        stub = g.node_attrs(callee_node) if _real_callee is None else {}
        ambiguous = stub.get("ambiguous", False)
        candidate_files = stub.get("candidates", [])
        if has_stub and not ambiguous:
            # Incremental indexing can create a call stub without resolving its name.
            if idx is None:
                idx = _get_indexer()
            definitions = idx.index_data.get("reverse_index", {}).get(function_name, [])
            candidate_files = [file for file, _ in definitions if file not in _gone]
            ambiguous = len(candidate_files) > 1
            # A new call or inheritance edge can recreate the stub while older
            # calls still point at the unique definition in an unchanged file.
            if len(candidate_files) == 1:
                real_node = f"{candidate_files[0]}::{function_name}"
                if g.node_exists(real_node):
                    seen = {c["caller"] for c in result}
                    result.extend(c for c in _collect_callers(real_node, "graph")
                                  if c["caller"] not in seen)
        if ambiguous:
            # Stub edges match the name only. Edges to a concrete definition can stay confirmed.
            stub_callers, result = result, []
            for cand_file in candidate_files[:3]:
                real_node = f"{cand_file}::{function_name}"
                result.extend(_collect_callers(real_node, "graph_resolved_ambiguous"))
            resolved_ids = {caller["caller"] for caller in result}
            for caller in stub_callers:
                if caller["caller"] not in resolved_ids:
                    caller.pop("source")
                    caller["found_via"] = "ambiguous_name"
                    possible_callers.append(caller)

        # JS/TS calls such as this.onClick() are indexed without the receiver.
        # The bare name may still be a stub or resolve to a same-named function.
        js_extensions = (".js", ".jsx", ".ts", ".tsx")
        target_files = (g.node_attrs(n).get("file", "") for n in _candidates)
        if bare_nodes and any(f.endswith(js_extensions) and f not in _gone for f in target_files):
            seen = {c["caller"] for c in result + possible_callers}
            for node in bare_nodes:
                for caller in _collect_callers(node, "name_only"):
                    if caller["caller"] in seen or not caller["file"].endswith(js_extensions):
                        continue
                    seen.add(caller["caller"])
                    caller["found_via"] = caller.pop("source")
                    possible_callers.append(caller)

        if len(result) <= 2:
            fallback = _who_calls_dynamic_fallback(function_name, repo_root)
            possible_callers.extend(_exclude_indexed_callers(fallback, result + possible_callers, idx))

        if not result and not possible_callers:
            note = (
                f"No callers found for '{function_name}' in graph or via grep fallback. "
                "For Go receiver methods, ensure the repo is indexed: "
                "cognirepo index-repo . — then retry."
            )
            if stub.get("unresolved"):
                note = (
                    f"'{function_name}' is called in some files but the definition "
                    "was not found in the index. Re-run 'cognirepo index-repo .' to resolve."
                )
            return {
                "local_callers": [],
                "cross_repo_callers": [],
                "possible_callers": [],
                "truncated": False,
                "note": note,
                "found_via": "stub_unresolved" if stub.get("unresolved") else "not_found",
            }

        # Cross-repo: check dependent services for callers of this function
        cross_repo_callers: list[dict] = []
        try:
            from data.graph.org_graph import get_org_graph  # pylint: disable=import-outside-toplevel
            from core.config.paths import _CTX_DIR, get_cognirepo_dir_for_repo  # pylint: disable=import-outside-toplevel
            og = get_org_graph()
            current = os.path.abspath(repo_root or ".")
            dependents = og.get_dependents(current, depth=1)
            for dep in dependents:
                dep_repo = dep["repo"]
                cog_dir = get_cognirepo_dir_for_repo(dep_repo)
                if not os.path.isdir(cog_dir):
                    continue
                token = _CTX_DIR.set(cog_dir)
                try:
                    from intelligence.indexer.ast_indexer import ASTIndexer  # pylint: disable=import-outside-toplevel
                    from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
                    sib_idx = ASTIndexer(KnowledgeGraph())
                    sib_idx.load()
                    for loc in sib_idx.lookup_symbol(function_name):
                        cross_repo_callers.append({
                            "caller": function_name,
                            "repo": dep_repo,
                            "repo_name": os.path.basename(dep_repo),
                            "file": loc["file"],
                            "line": loc["line"],
                            "source": "cross_repo",
                        })
                except Exception:  # pylint: disable=broad-except
                    pass
                finally:
                    _CTX_DIR.reset(token)
        except Exception:  # pylint: disable=broad-except
            pass

        _auto_store_hook("who_calls", result)

    final = {
        "local_callers": result[:max_callers],
        "cross_repo_callers": cross_repo_callers[:max_callers],
        "possible_callers": possible_callers[:max_callers],
        "truncated": max(len(result), len(cross_repo_callers), len(possible_callers)) > max_callers,
    }
    if possible_callers:
        final["coverage_note"] = possible_caller_note
    elif 0 < len(result) <= 2:
        final["coverage_note"] = (
            "Static call graph returned few callers. Dynamic/interface dispatch call sites "
            "may still be missing — verify critical callers."
        )
    _behaviour_record_query(function_name, final, repo_path)
    return final


@mcp.tool()
def find_symbol_path(
    from_symbol: str,
    to_symbol: str,
    from_repo: str = "",
    to_repo: str = "",
) -> dict:
    """
    Shortest call-graph path between two symbols, crossing services via the org graph.
    from_repo / to_repo: absolute paths (auto-detected if omitted).
    """
    from data.graph.cross_service_path import find_symbol_path as _find_path  # pylint: disable=import-outside-toplevel
    from intelligence.indexer.ast_indexer import ASTIndexer as _ASTIndexer  # pylint: disable=import-outside-toplevel
    from intelligence.retrieval.cross_repo import CrossRepoRouter as _CrossRepoRouter  # pylint: disable=import-outside-toplevel
    resolved_from = _resolve_allowed_repo_path(from_repo)[0] if from_repo else None
    resolved_to = _resolve_allowed_repo_path(to_repo)[0] if to_repo else None
    return _find_path(
        from_symbol=from_symbol,
        to_symbol=to_symbol,
        from_repo=resolved_from,
        to_repo=resolved_to,
        indexer_factory=_ASTIndexer,
        router_factory=_CrossRepoRouter,
    )


@mcp.tool()
def get_service_endpoints(repo_path: str = "") -> dict:
    """Return a service's HTTP and gRPC endpoints."""
    from intelligence.indexer.endpoint_scanner import load_endpoint_registry  # pylint: disable=import-outside-toplevel
    from core.config.paths import _CTX_DIR, get_cognirepo_dir_for_repo  # pylint: disable=import-outside-toplevel

    if repo_path:
        real_target, matched_root = _resolve_allowed_repo_path(repo_path)
        _target = real_target if os.path.isdir(os.path.join(real_target, ".cognirepo")) else matched_root
    else:
        _target = os.getcwd()
    try:
        _sib_dir = get_cognirepo_dir_for_repo(_target)
        _token = _CTX_DIR.set(_sib_dir)
        try:
            registry = load_endpoint_registry(_target)
        finally:
            _CTX_DIR.reset(_token)
    except Exception:  # pylint: disable=broad-except
        registry = {}
    eps = registry.get("endpoints", [])
    result = {"endpoints": eps, "count": len(eps), "repo": os.path.basename(_target)}
    # Languages with no endpoint scanner (#552): a 0 there means "not scanned", not "none".
    if registry.get("unsupported_languages"):
        result["unsupported_languages"] = registry["unsupported_languages"]
    return result


@mcp.tool()
def subgraph(entity: str, depth: int = 2, repo_path: str | None = None) -> dict:
    """Return the graph neighbourhood of a concept or symbol."""
    with _repo_ctx(repo_path) as (_root, g, _idx):
        if g is None:
            if _graph_is_empty():
                return _EMPTY_GRAPH_WARNING
            g = _get_graph()
        else:
            if g.node_count() == 0:
                return _EMPTY_GRAPH_WARNING
        _MAX_NODES, _MAX_EDGES = 200, 500
        _MAX_RESPONSE_CHARS = 30_000
        candidates = [entity, f"symbol::{entity}", f"concept::{entity.lower()}"]
        # Case-insensitive suffix scan: collect ALL '::<entity>' matches and rank
        # by degree so file-qualified keys like 'pkg/server/handler.go::GenericAPIServer'
        # resolve even when the bare/symbol:: forms don't exist.
        entity_lower = entity.lower()
        fuzzy_candidates = sorted(
            (
                n for n in g.node_ids()
                if n.lower().endswith(f"::{entity_lower}") or n.lower() == entity_lower
            ),
            key=g.degree,
            reverse=True,
        )
        for candidate in candidates + fuzzy_candidates:
            if g.node_exists(candidate):
                result = g.subgraph_around(
                    candidate, radius=depth,
                    max_nodes=_MAX_NODES, max_edges=_MAX_EDGES,
                )
                if candidate != entity:
                    result["resolved_to"] = candidate
                # Serialized-size cap: trim node/edge lists until the JSON
                # payload is reasonable for an MCP response (~30k chars).
                try:
                    while (
                        len(json.dumps(result, default=str)) > _MAX_RESPONSE_CHARS
                        and (result.get("nodes") or result.get("edges"))
                    ):
                        if result.get("edges"):
                            result["edges"] = result["edges"][: max(len(result["edges"]) // 2, 0) ]
                        if result.get("nodes") and len(json.dumps(result, default=str)) > _MAX_RESPONSE_CHARS:
                            result["nodes"] = result["nodes"][: max(len(result["nodes"]) // 2, 0) ]
                        result["truncated"] = True
                        if not result.get("nodes") and not result.get("edges"):
                            break
                except (TypeError, ValueError):
                    pass
                _auto_store_hook("subgraph", result)
                return result
    return {
        "nodes": [], "edges": [],
        "status": "not_found",
        "hint": (
            f"Symbol '{entity}' not found in the knowledge graph. "
            f"Try lookup_symbol('{entity}') first to find the exact indexed name. "
            f"The graph uses 'symbol::name' prefixes internally — "
            f"e.g. subgraph('symbol::{entity}') or subgraph('concept::{entity.lower()}')."
        ),
    }


@mcp.tool()
def episodic_search(
    query: str,
    limit: int = 10,
    include_archived: bool = False,
    repo_path: str | None = None,
) -> list:
    """
    Past episodic events matching a keyword query. include_archived adds rotated-out events.
    """
    with _repo_ctx(repo_path):
        result = search_episodes(query, limit, include_archived)
        try:
            from interface.tools.context_pack import save_query_context  # pylint: disable=import-outside-toplevel
            save_query_context(query, tool="episodic_search", repo_root=repo_path)
        except Exception:  # pylint: disable=broad-except
            pass
    _behaviour_record_query(query, result, repo_path)
    return result


@mcp.tool()
@_handles_store_busy
def log_episode(
    event: str,
    metadata: dict | None = None,
    repo_path: str | None = None,
) -> dict:
    """
    Log an episodic event. For decisions use record_decision.
    """
    with _repo_ctx(repo_path):
        log_event(event=event, metadata=metadata or None)
    intercept_after_episode(event, metadata=metadata or {})
    return {"logged": True}


@mcp.tool()
def graph_stats(repo_path: str | None = None) -> dict:
    """Return a health summary of the current graph state."""
    with _repo_ctx(repo_path) as (_root, g, _idx):
        if g is None:
            g = _get_graph()
        stats = g.stats()
        from core.config.paths import get_cognirepo_dir  # pylint: disable=import-outside-toplevel
        integrity_root = _root or os.path.dirname(os.path.abspath(get_cognirepo_dir()))
        integrity = g.integrity_report(integrity_root)
        from data.graph.knowledge_graph import PYTHON_BUILTINS  # pylint: disable=import-outside-toplevel
        concept_nodes = [
            n for n, d in g.nodes_with_data()
            if d.get("type") == "CONCEPT" and n.split("::")[-1] not in PYTHON_BUILTINS
        ]
        top_concepts = sorted(concept_nodes, key=g.degree, reverse=True)[:5]
        last_indexed = None
        full_indexed_at = None
        index_age_minutes = None
        index_stale = None
        # Resolved inside _repo_ctx so a repo_path-scoped call reads THAT
        # repo's heartbeat, not the server's default .cognirepo dir.
        watcher_alive = _watcher_alive()
        from core.config.paths import get_path  # pylint: disable=import-outside-toplevel
        ast_index_path = get_path("index/ast_index.json")
        index_error = None
        _idx = None
        if os.path.exists(ast_index_path):
            try:
                with open(ast_index_path, encoding="utf-8") as f:
                    _idx = json.load(f)
                if not isinstance(_idx, dict):
                    raise ValueError("not a JSON object")
            except (OSError, ValueError) as exc:
                # #499: unreadable bytes raise UnicodeDecodeError (a ValueError). Report it and keep
                # the rest of the stats; never touch the file (a reader must not mutate a store).
                index_error = (
                    f"{ast_index_path} could not be read ({type(exc).__name__}); "
                    "run `cognirepo index-repo .` to rebuild it."
                )
                logger.warning("%s", index_error)
                _idx = None
        if _idx is not None:
            # `indexed_at` is now stamped by every ASTIndexer.save(), so it
            # tracks the same event as index_age_minutes (the file mtime).
            # Before COGNIREPO-D14 it only moved on a full index_repo(), so
            # this dict could report last_indexed="2h ago" alongside
            # index_age_minutes=0 — two clocks in one payload.
            # `full_indexed_at` carries the last complete sweep separately.
            last_indexed = _idx.get("indexed_at")
            full_indexed_at = _idx.get("full_indexed_at")
            try:
                import datetime as _dt  # pylint: disable=import-outside-toplevel
                mtime = os.path.getmtime(ast_index_path)
                age_s = time.time() - mtime
                index_age_minutes = int(age_s // 60)
                # Stale if >60 min old; only a LIVE watcher suppresses staleness
                index_stale = index_age_minutes > 60 and not watcher_alive
                # Age says stale, but if git HEAD still matches the last
                # indexed SHA the CONTENT is current — reporting stale + not
                # triggering a reindex read as contradictory to agents.
                if index_stale and _index_is_stale() is False:
                    index_stale = False
            except Exception:  # pylint: disable=broad-except
                pass
    stale_reindexing_triggered = False
    if index_stale:
        try:
            # SHA moved (True) or comparison inconclusive (None) → reindex.
            # (index_stale is already False when HEAD matches the last SHA.)
            if _index_is_stale() is not False:
                stale_reindexing_triggered = _spawn_background_reindex(
                    get_path("index/reindex.lock")
                )
        except Exception:  # pylint: disable=broad-except
            pass
    return {
        "node_count": stats["nodes"],
        "edge_count": stats["edges"],
        "top_concepts": top_concepts,
        "last_indexed": last_indexed,
        "full_indexed_at": full_indexed_at,
        "index_age_minutes": index_age_minutes,
        "index_stale": index_stale,
        "stale_reindexing_triggered": stale_reindexing_triggered,
        "watcher_alive": watcher_alive,
        "integrity": integrity,
        **({"index_error": index_error} if index_error else {}),
    }


@mcp.tool()
def semantic_search_code(
    query: str,
    top_k: int = 5,
    language: str | None = None,
    repo_path: str | None = None,
) -> list:
    """
    Semantic search over code symbols. language filters. Not for exact strings; use search_token.
    """
    with _repo_ctx(repo_path):
        result = _traced("semantic_search_code", _semantic_search_code, query=query, top_k=top_k, language=language)
        _auto_store_hook("semantic_search_code", result)
    _behaviour_record_query(query, result, repo_path)
    return result


@mcp.tool()
def search_docs(query: str, top_k: int = 5, repo_path: str | None = None) -> dict:
    """
    Semantic search over indexed docs (*.md, *.rst, *.txt). For code use semantic_search_code.
    """
    with _repo_ctx(repo_path):
        result = _traced("search_docs", _search_docs, query=query)
        if isinstance(result, list):
            result = result[:top_k]
        try:
            from interface.tools.context_pack import save_query_context  # pylint: disable=import-outside-toplevel
            save_query_context(query, tool="search_docs", repo_root=repo_path)
        except Exception:  # pylint: disable=broad-except
            pass
    if isinstance(result, dict):
        return result
    out: dict = {"results": result, "count": len(result)}
    if not result:
        out["status"] = "no_doc_matches"
        out["hint"] = (
            "No documentation matched. If this repo has docs, the doc index may "
            "be empty — run `cognirepo index-repo .` to populate it."
        )
    return out


@mcp.tool()
def dependency_graph(
    module: str,
    direction: str = "both",
    depth: int = 2,
    repo_path: str | None = None,
) -> dict:
    """
    Import relationships for a module. direction: "imports" | "imported_by" | "both".
    """
    with _repo_ctx(repo_path):
        result = _dependency_graph(module=module, direction=direction, depth=depth)
        _auto_store_hook("dependency_graph", result)
    return result


@mcp.tool()
def explain_change(
    target: str,
    since: str = "7d",
    max_commits: int = 10,
    repo_path: str | None = None,
) -> dict:
    """Explain recent changes to a file or function from git history and episodic memory."""
    with _repo_ctx(repo_path):
        result = _explain_change(target=target, since=since, max_commits=max_commits)
        _auto_store_hook("explain_change", result)
    return result


@mcp.tool()
def check_precedent(instruction: str, repo_path: str | None = None) -> dict:
    """
    Before a non-trivial change, check it against recorded decisions and CLAUDE.md
    invariants. Advisory only. Returns {"conflicts": [...], "advisory": true}.

    repo_path: optional absolute path to the target repository.
    """
    with _repo_ctx(repo_path):
        return _check_precedent(instruction)


@mcp.tool()
def architecture_overview(scope: str = "root", repo_path: str | None = None) -> str | dict:
    """Retrieve pre-computed architectural summaries. scope: 'root', a directory or a file path."""
    scope = (scope or "").strip() or "root"
    with _repo_ctx(repo_path):
        from core.config.paths import get_path  # pylint: disable=import-outside-toplevel
        summary_path = get_path("index/summaries.json")
        if not os.path.exists(summary_path):
            return "Summaries not found. Ask the user to run 'cognirepo summarize' first."

        with open(summary_path, "r", encoding="utf-8") as f:
            data = json.load(f)

    if scope == "root":
        return data.get("repo", "No repository summary available.")
    if scope in data.get("directories", {}):
        return data["directories"][scope]
    if scope in data.get("files", {}):
        return data["files"][scope]
    return f"No summary found for scope: {scope}"


@mcp.tool()
def context_pack(
    query: str,
    max_tokens: int = 2000,
    include_episodic: bool = True,
    include_symbols: bool = True,
    window_lines: int = 15,
    file: str = "",
    repo_path: str | None = None,
) -> dict:
    """
    Pack relevant code and episodic context into at most max_tokens (positive).
    Call BEFORE reading source files; skip for files under 50 lines.

    file: relative path to scope retrieval. repo_path: absolute path of the target repo.
    """
    with _repo_ctx(repo_path) as (repo_root, _g, _idx):
        result = _traced(
            "context_pack",
            _context_pack,
            query=query,
            max_tokens=max_tokens,
            include_episodic=include_episodic,
            include_symbols=include_symbols,
            window_lines=window_lines,
            file=file,
            repo_root=repo_root,
        )
        _auto_store_hook("context_pack", result)
    _behaviour_record_query(query, result, repo_path)
    return result


@mcp.tool()
def get_session_history(limit: int = 10, repo_path: str | None = None) -> list:
    """Return recent conversation session exchanges."""
    with _repo_ctx(repo_path):
        from data.memory.timeline import _list_session_files, parse_session_file  # pylint: disable=import-outside-toplevel
        session_files = sorted(_list_session_files(), key=os.path.getmtime, reverse=True)
        results = []
        for sf in session_files[:limit]:
            parsed = parse_session_file(sf)
            if parsed is not None:
                results.append(parsed)
    return results


def _target_repo_path(repo_path: str | None) -> str:
    """Return the resolved target repository root, defaulting to CWD."""
    return os.path.abspath(repo_path) if repo_path else os.getcwd()


@mcp.tool()
def get_agent_bootstrap(repo_path: str | None = None) -> dict:
    """
    One-call session bootstrap for agents: repo, architecture summary, hot symbols, last focus, user framing, mood, error patterns, index health and recent timeline. Replaces get_session_brief, get_last_context, get_user_profile and get_error_patterns. Call ONCE at session start; use those tools only for full detail.
    repo_path: optional absolute path.
    """
    target_root = _target_repo_path(repo_path)
    default_repo_name = os.path.basename(target_root)

    with _repo_ctx(repo_path):
        # ── index health ──────────────────────────────────────────────────────
        try:
            idx = _get_indexer()
            files_data = idx.index_data.get("files", {})
            symbol_count = sum(len(fd.get("symbols", [])) for fd in files_data.values())
            file_count = len(files_data)
            index_status = "ok" if file_count > 0 else "empty"
        except Exception:  # pylint: disable=broad-except
            symbol_count, file_count, index_status = 0, 0, "unavailable"

        # ── staleness check: spawn background reindex if HEAD has moved ───────
        if index_status in ("ok", "empty"):
            try:
                from core.config.paths import get_path as _gp_lock  # pylint: disable=import-outside-toplevel
                _sha_stale = _index_is_stale()
                if _sha_stale is None:
                    # SHA comparison inconclusive — fall back to mtime age
                    try:
                        _ast_p = _gp_lock("index/ast_index.json")
                        _sha_stale = (
                            os.path.exists(_ast_p)
                            and (time.time() - os.path.getmtime(_ast_p)) > 3600
                            and not _watcher_alive()
                        )
                    except OSError:
                        _sha_stale = False
                if _sha_stale and _spawn_background_reindex(_gp_lock("index/reindex.lock")):
                    index_status = "reindexing"
            except Exception:  # pylint: disable=broad-except
                pass

        # ── architecture summary ──────────────────────────────────────────────
        architecture = ""
        try:
            from core.config.paths import get_path as _gp  # pylint: disable=import-outside-toplevel
            summary_path = _gp("index/summaries.json")
            if os.path.exists(summary_path):
                with open(summary_path, encoding="utf-8") as _f:
                    architecture = json.load(_f).get("repo", "")[:600]
        except Exception:  # pylint: disable=broad-except
            pass

        # ── repo name ─────────────────────────────────────────────────────────
        try:
            from core.config.paths import get_path as _gp2  # pylint: disable=import-outside-toplevel
            cfg_path = _gp2("config.json")
            with open(cfg_path, encoding="utf-8") as _f:
                repo_name = json.load(_f).get("project_name") or default_repo_name
        except Exception:  # pylint: disable=broad-except
            repo_name = default_repo_name

        # ── hot symbols from behaviour tracker ────────────────────────────────
        hot_symbols: list[str] = []
        framing: dict = {}
        error_patterns: list = []
        mood: dict = {"state": "neutral", "evidence": [], "suggested_adaptation": ""}
        if _behaviour_enabled():
            try:
                from data.graph.behaviour_tracker import BehaviourTracker  # pylint: disable=import-outside-toplevel
                g = _get_graph()
                bt = BehaviourTracker(g, store_fn=_store_memory)
                sw = bt.data.get("symbol_weights", {})
                # only code symbols: old installs also hold labels such as "ast" or "memory" (#577)
                top = sorted((kv for kv in sw.items() if "::" in kv[0]),
                             key=lambda x: x[1].get("hit_count", 0), reverse=True)[:8]
                hot_symbols = [sym for sym, _ in top]
                profile = bt.get_user_profile()
                framing = {
                    "depth": profile.get("depth_preference", "unknown"),
                    "vocabulary": profile.get("top_terminology", [])[:8],
                    "hints": profile.get("framing_hints", ""),
                }
                if profile.get("explicit_preferences"):     # absent when none, so the payload is unchanged (COG-62)
                    framing["preferences"] = profile["explicit_preferences"]
                error_patterns = bt.get_error_patterns(min_count=1)[:3]
                mood = profile.get("mood", mood)
            except Exception:  # pylint: disable=broad-except
                pass

        # ── last context (hot files from last session) ────────────────────────
        last_focus: dict = {}
        try:
            ctx_path = os.path.join(
                os.path.expanduser("~"), ".cognirepo", repo_name, "last_context.json"
            )
            if os.path.exists(ctx_path):
                with open(ctx_path, encoding="utf-8") as _f:
                    lc = json.load(_f)
                secs = lc.get("sections", [])
                last_focus = {
                    "files": list(dict.fromkeys(s.get("file", "") for s in secs if s.get("file")))[:5],
                    "query": lc.get("query", ""),
                    "agent": lc.get("agent", ""),
                }
        except Exception:  # pylint: disable=broad-except
            pass

        # ── recent timeline digest (COGNIREPO-204) ──────────────────────────────
        # 5-entry digest folded into bootstrap's existing output rather than a new
        # MCP tool — 0 manifest tokens vs. ~140 for a standalone get_timeline
        # (measured on the PR), replacing what would otherwise be a 3-call stitch
        # (get_session_history + episodic_search + get_error_patterns).
        recent_timeline: list = []
        try:
            from data.memory.timeline import merge as _timeline_merge  # pylint: disable=import-outside-toplevel
            recent_timeline = _timeline_merge(since="7d", limit=5)
        except Exception:  # pylint: disable=broad-except
            pass

        # ── decision-coverage nudge (COGNIREPO-205) ─────────────────────────────
        # Agents that never call record_decision leave the timeline's decision
        # count at 0 even as episodes pile up — nudge once that gap is clear,
        # rather than relying on CLAUDE.md instructions alone.
        decision_nudge = ""
        consolidation_candidates: list = []
        try:
            from data.memory.timeline import merge as _nudge_merge, rollup as _nudge_rollup  # pylint: disable=import-outside-toplevel
            _counts = _nudge_rollup(_nudge_merge(since="30d", limit=200))["counts"]
            if _counts.get("decision", 0) == 0 and _counts.get("episode", 0) >= 5:
                # COGNIREPO-702: extend the threshold-only nudge with actual content-aware
                # evidence — which topics are recurring, not just "you have zero decisions".
                # Never calls record_decision itself; only proposes.
                from data.memory.episodic_memory import find_consolidation_candidates  # pylint: disable=import-outside-toplevel
                consolidation_candidates = find_consolidation_candidates(since="30d")
                if consolidation_candidates:
                    decision_nudge = (
                        f"{len(consolidation_candidates)} recurring topic(s) never promoted to "
                        "a decision — see consolidation_candidates"
                    )
                else:
                    decision_nudge = "no decisions recorded yet — use record_decision for architectural choices"
        except Exception:  # pylint: disable=broad-except
            pass

        # ── child services (orchestrator repos only) ──────────────────────────
        child_services: list[dict] = []
        try:
            from data.graph.org_graph import get_org_graph as _gog  # pylint: disable=import-outside-toplevel
            _og = _gog()
            _children = _og.get_children(os.path.realpath(target_root))
            for _cp in _children:
                _nd = _og.G.nodes.get(_cp, {})
                _entry: dict = {"name": os.path.basename(_cp), "path": _cp}
                for _k in ("service_type", "port", "api_base_url"):
                    if _k in _nd:
                        _entry[_k] = _nd[_k]
                # Check if this child has been indexed
                try:
                    from core.config.paths import get_cognirepo_dir_for_repo as _gcdr  # pylint: disable=import-outside-toplevel
                    _entry["indexed"] = os.path.exists(
                        os.path.join(_gcdr(_cp), "index", "ast_index.json")
                    )
                except Exception:  # pylint: disable=broad-except
                    pass
                child_services.append(_entry)
        except Exception:  # pylint: disable=broad-except
            pass

    result: dict = {
        "repo": repo_name,
        "architecture": architecture,
        "hot_symbols": hot_symbols,
        "last_focus": last_focus,
        "framing": framing,
        "mood": mood,
        "error_patterns": error_patterns,
        "index_health": {"symbols": symbol_count, "files": file_count, "status": index_status},
        "recent_timeline": recent_timeline,
    }
    if child_services:
        result["child_services"] = child_services
    if decision_nudge:
        result["decision_nudge"] = decision_nudge
    if consolidation_candidates:
        result["consolidation_candidates"] = consolidation_candidates
    return result


@mcp.tool()
def get_last_context(repo_path: str | None = None) -> dict:
    """
    Last context_pack snapshot, to resume the previous agent's work. Call at session start.
    """
    default_repo_name = os.path.basename(_target_repo_path(repo_path))
    with _repo_ctx(repo_path):
        try:
            from core.config.paths import get_path as _gp  # pylint: disable=import-outside-toplevel
            config_path = _gp("config.json")
            if not os.path.exists(config_path):
                return {"status": "no_context", "reason": "repo not initialized"}
            with open(config_path, encoding="utf-8") as f:
                cfg = json.load(f)
            repo_name = cfg.get("project_name") or default_repo_name
            ctx_path = os.path.join(
                os.path.expanduser("~"), ".cognirepo", repo_name, "last_context.json"
            )
            if not os.path.exists(ctx_path):
                return {"status": "no_context", "reason": "no previous session found"}
            with open(ctx_path, encoding="utf-8") as f:
                data = json.load(f)
            return data
        except (OSError, json.JSONDecodeError) as exc:
            return {"status": "error", "reason": str(exc)}


@mcp.tool()
def get_session_brief(repo_path: str | None = None) -> dict:
    """
    Session orientation: architecture, entry points, decisions, hot symbols, index health.
    Call once at session start.
    """
    with _repo_ctx(repo_path):
        from interface.tools.prime_session import prime_session  # pylint: disable=import-outside-toplevel
        return prime_session()


@mcp.tool()
def generate_insights(since: str = "90d", repo_path: str | None = None) -> dict:
    """
    Generate the repo insights HTML report. Returns a path: surface it, do not
    reconstruct the report.
    """
    from datetime import datetime, timezone  # pylint: disable=import-outside-toplevel
    from intelligence.orchestrator.insights_collector import collect  # pylint: disable=import-outside-toplevel
    from interface.tools import insights as _insights_tool  # pylint: disable=import-outside-toplevel
    from interface.tools.git_utils import validate_since  # pylint: disable=import-outside-toplevel

    if repo_path is not None:
        real_target, matched_root = _resolve_allowed_repo_path(repo_path)
        target = real_target if os.path.isdir(os.path.join(real_target, ".cognirepo")) else matched_root
    else:
        target = os.getcwd()
    validated_since = validate_since(since)
    model = collect(target, since=validated_since)
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    result = _insights_tool.generate(model, target, now)
    with _repo_ctx(repo_path):
        log_event("insights generated", {"path": result["path"], "sections": result["sections"]})
    return {
        "status": "ok",
        "path": result["path"],
        "sections": result["sections"],
        "updated_at": result["updated_at"],
    }


_CAVEMAN_SUGGESTION_SAMPLE = 10
_CAVEMAN_SUGGESTION_MIN_SAMPLES = 5
_CAVEMAN_SUGGESTION_QUICK_RATIO = 0.8


def _maybe_add_caveman_suggestion(profile: dict, bt) -> None:
    """
    One-line, dismissible suggestion (COGNIREPO-403) after sustained QUICK-tier usage —
    NEVER auto-enables the persona; classify() scores retrieval queries, not generations,
    so this is advisory only, surfaced in the profile payload for the user/agent to act on.
    Lives here rather than in BehaviourTracker to avoid an upward data -> intelligence
    import (same reasoning as the injected store_fn callback — see COGNIREPO-105).
    """
    if profile.get("active_persona") == "caveman":
        return
    if bt.get_preferences().get("persona_suggestion_dismissed") == "true":
        return
    recent = bt.data.get("interaction_style", {}).get("query_patterns", [])[-_CAVEMAN_SUGGESTION_SAMPLE:]
    if len(recent) < _CAVEMAN_SUGGESTION_MIN_SAMPLES:
        return
    try:
        from intelligence.orchestrator.classifier import classify  # pylint: disable=import-outside-toplevel
        quick_count = sum(1 for q in recent if classify(q).tier == "QUICK")
    except Exception:  # pylint: disable=broad-except
        return
    if quick_count / len(recent) >= _CAVEMAN_SUGGESTION_QUICK_RATIO:
        profile["persona_suggestion"] = (
            f"{quick_count}/{len(recent)} recent queries were quick lookups — try "
            'persona=caveman for terser answers (opt-in: record_user_preference('
            '"persona", "caveman")). Dismiss: record_user_preference('
            '"persona_suggestion_dismissed", "true").'
        )


@mcp.tool()
def get_user_profile(repo_path: str | None = None) -> dict:
    """
    Return the user's interaction-style profile (depth, vocabulary, code focus, framing hints, mood) so you can adapt responses. Call at session start. Precedence: explicit user request > persona > framing_hints/mood. If a persona is set, the payload adds active_persona and persona_behavior (caveman also adds output_contract); follow them.
    repo_path: optional absolute path.
    """
    with _repo_ctx(repo_path) as (_root, g, _idx):
        if g is None:
            g = _get_graph()
        if not _behaviour_enabled():
            return {"behaviour_tracking": "disabled", "hint": "Enable in .cognirepo/config.json: behaviour_tracking=true"}
        from data.graph.behaviour_tracker import BehaviourTracker  # pylint: disable=import-outside-toplevel
        bt = BehaviourTracker(g, store_fn=_store_memory)
        profile = bt.get_user_profile()
        _maybe_add_caveman_suggestion(profile, bt)
    return profile


@mcp.tool()
@_handles_store_busy
def record_user_preference(
    preference_key: str,
    preference_value: str,
    context: str = "",
    repo_path: str | None = None,
) -> dict:
    """
Store a durable user preference, query-rewrite correction or persona choice. Call when the user corrects your interpretation, states a repeated preference ("always show code first"), or clarifies what a query means in this codebase. Not for one-off answers.

preference_key:
- any label: a plain preference, e.g. ("response_format", "code-first"). Read back via get_user_profile.
- "query_rewrite": preference_value = the wrong phrasing, context = what the user actually means.
- "persona": only when the user explicitly asks. Values: mentor | pair | caveman | none (clears). Unknown values return {"recorded": false, "error": ...}.
    """
    with _repo_ctx(repo_path) as (_root, g, _idx):
        if g is None:
            g = _get_graph()
        if not _behaviour_enabled():
            return {"recorded": False, "behaviour_tracking": "disabled", "hint": "Enable in .cognirepo/config.json: behaviour_tracking=true"}
        from data.graph.behaviour_tracker import BehaviourTracker  # pylint: disable=import-outside-toplevel
        bt = BehaviourTracker(g, store_fn=_store_memory)
        if preference_key == "query_rewrite":
            return bt.record_query_rewrite(preference_value, context or preference_value)
        return bt.record_user_preference(preference_key, preference_value)


@mcp.tool()
def get_error_patterns(min_count: int = 1, repo_path: str | None = None) -> list:
    """
    Recurring errors with prevention hints. min_count: minimum occurrences.
    """
    with _repo_ctx(repo_path) as (_root, g, _idx):
        if g is None:
            g = _get_graph()
        if not _behaviour_enabled():
            return [{"behaviour_tracking": "disabled", "hint": "Enable in .cognirepo/config.json: behaviour_tracking=true"}]
        from data.graph.behaviour_tracker import BehaviourTracker  # pylint: disable=import-outside-toplevel
        bt = BehaviourTracker(g, store_fn=_store_memory)
    return bt.get_error_patterns(min_count=min_count)


@mcp.tool()
@_handles_store_busy
def record_error(
    error_type: str,
    message: str = "",
    file_path: str = "",
    query_context: str = "",
    repo_path: str | None = None,
) -> dict:
    """
    Record an error so future sessions avoid it. Returns a prevention hint.
    """
    with _repo_ctx(repo_path) as (_root, g, _idx):
        if g is None:
            g = _get_graph()
        if not _behaviour_enabled():
            return {"recorded": False, "behaviour_tracking": "disabled", "hint": "Enable in .cognirepo/config.json: behaviour_tracking=true"}
        from data.graph.behaviour_tracker import BehaviourTracker  # pylint: disable=import-outside-toplevel
        bt = BehaviourTracker(g, store_fn=_store_memory)
        bt.record_error(
            error_type=error_type,
            file_path=file_path,
            message=message,
            query_context=query_context,
        )
        bt.save()
        patterns = bt.get_error_patterns()
        hint = next(
            (p["prevention_hint"] for p in patterns if p["error_type"] == error_type),
            "Track root cause and add a guard at the call site.",
        )
    return {"recorded": True, "error_type": error_type, "prevention_hint": hint}


def _clean_tool_description(raw: str | None) -> str:
    """First paragraph of a tool's docstring, whitespace-collapsed to one line."""
    if not raw:
        return ""
    first_para = raw.strip().split("\n\n")[0]
    return " ".join(first_para.split())


def _clean_tool_schema(schema: dict) -> dict:
    """
    Normalize FastMCP's pydantic-derived inputSchema to the compact convention
    used across manifest.json/glama.json: drop 'title' keys, flatten
    Optional[X] 'anyOf' unions to a plain {type, default}, and always include
    an explicit 'required' list (even when empty).
    """
    schema = json.loads(json.dumps(schema))  # deep copy, drop non-JSON artifacts
    schema.pop("title", None)
    for prop in schema.get("properties", {}).values():
        prop.pop("title", None)
        if "anyOf" in prop:
            non_null = [t for t in prop["anyOf"] if t.get("type") != "null"]
            if non_null:
                prop.update(non_null[0])
            prop.pop("anyOf", None)
    schema.setdefault("required", [])
    return schema


def _build_manifest() -> dict:
    """
    Return the tool-schema manifest so non-MCP clients can read it.

    Single source of truth: introspects the live FastMCP tool registry
    (the @mcp.tool()-decorated functions above) rather than a hand-maintained
    copy, so a tool's signature/docstring is the only place its schema is
    written. See scripts/gen_tool_specs.py for the generator that also syncs
    glama.json and openai_tools.json from this same manifest.
    """
    tools = asyncio.run(mcp.list_tools())
    return {
        "name": "cognirepo",
        "version": _APP_VERSION,
        "transport": "stdio",
        "tools": [
            {
                "name": t.name,
                "description": _clean_tool_description(t.description),
                "parameters": _clean_tool_schema(t.inputSchema),
            }
            for t in sorted(tools, key=lambda tool: tool.name)
        ],
    }


def _write_manifest() -> None:
    manifest_path = os.path.join(os.path.dirname(__file__), "manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(_build_manifest(), f, indent=2)


# Set of tool names registered via @mcp.tool() — used by cognirepo doctor for schema validation.
_REGISTERED_TOOLS: set[str] = {
    "store_memory", "retrieve_memory", "record_decision", "org_search", "org_dependencies",
    "architecture_overview", "lookup_symbol", "context_pack", "who_calls",
    "search_docs", "log_episode", "subgraph", "explain_change",
    "graph_stats", "get_session_history", "get_last_context", "get_session_brief",
    "semantic_search_code", "search_token", "dependency_graph", "cross_repo_search",
    "cross_repo_traverse", "episodic_search", "org_wide_search", "list_org_context",
    "get_user_profile", "record_error", "get_error_patterns", "link_repos",
    "record_user_preference", "supersede_learning", "get_agent_bootstrap",
    "find_symbol_path", "get_service_endpoints", "generate_insights", "check_precedent",
}


def _prepare_runtime(project_dir: str | None = None) -> None:
    """Everything a server process needs before it can serve a repo: ``.env``, the repo's storage directory, the
    lease-based watcher, the opt-in prune scheduler, the repo registry entry and the tool manifest. Shared by
    ``run_server`` (one stdio client) and the daemon's repo worker (many clients)."""
    from dotenv import load_dotenv, find_dotenv  # pylint: disable=import-outside-toplevel
    # usecwd=True: resolve .env from the project directory, not this source file
    load_dotenv(find_dotenv(usecwd=True))
    if project_dir:
        from core.config.paths import (  # pylint: disable=import-outside-toplevel
            set_cognirepo_dir, get_cognirepo_dir_for_repo,
        )
        abs_dir = os.path.abspath(project_dir)
        if not os.path.isdir(abs_dir):
            raise SystemExit(f"cognirepo serve: project-dir not found: {abs_dir}")
        # Resolve correctly: use local .cognirepo/ if present, else global fallback.
        resolved_dir = get_cognirepo_dir_for_repo(abs_dir)
        set_cognirepo_dir(resolved_dir)
        # Discard any singleton loaded before the dir was set.
        _evict_singletons()
        logger.info("run_server: project_dir=%s resolved_cognirepo=%s", abs_dir, resolved_dir)
    # Started in a subdirectory of a repo whose store was found upward (COG-92): serve that repo from
    # its root, as git does. The index's paths are relative to the root, so the watcher's catch-up
    # rooted at the subdirectory would see nearly every indexed file as deleted and remove it from the
    # repo's index; git- and file-reading tools resolve relative paths from the cwd too. One process
    # serves one repo (the daemon worker also chdirs to its repo), so moving the cwd is safe.
    from core.config.paths import get_cognirepo_dir, repo_root_for  # pylint: disable=import-outside-toplevel
    _start = os.path.abspath(project_dir) if project_dir else os.getcwd()
    repo_root = repo_root_for(_start, get_cognirepo_dir())
    if repo_root != _start:
        logger.info("run_server: %s is inside the repo at %s; serving from the repo root", _start, repo_root)
        os.chdir(repo_root)
    # ── auto-start file watcher (background daemon, keeps index fresh) ────────
    try:
        _watch_cfg: dict = {}
        from core.config.paths import get_path as _get_path  # pylint: disable=import-outside-toplevel
        _cfg_path = _get_path("config.json")
        if os.path.exists(_cfg_path):
            with open(_cfg_path, encoding="utf-8") as _wf:
                _watch_cfg = json.load(_wf).get("watch", {})
        if _watch_cfg.get("auto_enabled", True):
            from interface.cli.main import _start_watcher_bg  # pylint: disable=import-outside-toplevel
            _start_watcher_bg(repo_root)
    except Exception:  # pylint: disable=broad-except
        pass  # watcher is best-effort — never block server startup
    try:  # opt-in (prune.auto_enabled); one prune per interval across processes, archiving (ops/cron/scheduler.py)
        from ops.cron.scheduler import start_auto_prune_scheduler  # pylint: disable=import-outside-toplevel
        start_auto_prune_scheduler()
    except Exception:  # pylint: disable=broad-except
        pass  # never block server startup
    try:  # so `GET /api/v1/repos` lists every repo an agent actually uses (#210); never blocks startup
        from core.config.repo_registry import register_if_initialised  # pylint: disable=import-outside-toplevel
        register_if_initialised(repo_root)
    except Exception:  # pylint: disable=broad-except
        pass

    _write_manifest()


def _start_background_services() -> None:
    """Embedding-model pre-warm and the memory watchdog (#98). Best-effort; shared by server and worker."""
    import threading as _threading  # pylint: disable=import-outside-toplevel

    # Pre-warm embedding model in background — reduces first-query latency from ~6s to ~0s
    def _prewarm():
        try:
            from data.memory.embeddings import encode_with_timeout  # pylint: disable=import-outside-toplevel
            encode_with_timeout("warmup", timeout=60)
        except Exception:  # pylint: disable=broad-except
            pass
    _threading.Thread(target=_prewarm, daemon=True, name="cognirepo-prewarm").start()

    # Degrade (evict + shed load) instead of growing until the kernel OOM-kills us (#98).
    try:
        from interface.server.memory_watchdog import start_memory_watchdog  # pylint: disable=import-outside-toplevel
        start_memory_watchdog([_idle.force_evict])
    except Exception:  # pylint: disable=broad-except
        logger.exception("memory watchdog failed to start")


def run_server(project_dir: str | None = None) -> None:
    """
    Entry point called by the CLI — writes manifest then starts stdio MCP server.

    Parameters
    ----------
    project_dir
        Lock this server instance to a specific project directory.
        When provided, all tools will read/write storage inside *project_dir*.
        When None, defaults to the current working directory (or global storage).

    Project isolation
    -----------------
    Each project should run its own cognirepo MCP server instance.
    Storage defaults to ``~/.cognirepo/storage/<project_hash>/`` to ensure
    isolation between projects even when started without flags.
    """
    from core.config.headless import is_headless  # pylint: disable=import-outside-toplevel
    if is_headless():  # an agent CogniRepo launched headless must not reach CogniRepo again (#88)
        logger.info("COGNIREPO_HEADLESS set: not starting the MCP server")
        return
    _prepare_runtime(project_dir)
    _init_mcp_session()
    import atexit as _atexit  # pylint: disable=import-outside-toplevel
    _emit_session_event("session.start")
    _wrap_list_tools_for_client()
    _atexit.register(_emit_session_event, "session.end")  # covers exits that skip the finally below
    _start_background_services()

    try:
        mcp.run(transport="stdio")
    finally:
        _emit_session_event("session.end")


if __name__ == "__main__":
    run_server()
