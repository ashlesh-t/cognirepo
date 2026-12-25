# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Main entry point for the cognirepo CLI.

Every command calls the tools in-process — no server is required. (An earlier
``--via-api`` / ``--api-url`` mode that routed commands through a REST API was
removed along with that API.)
"""
import argparse
import datetime
import json
import logging
import os
import shlex
import signal
import sys
import time
import traceback

logger = logging.getLogger(__name__)
log = logger  # legacy alias — some handlers reference `log`

from core.config.safe_read import StoreUnreadableError
from core.config.atomic import atomic_json_dump, atomic_path
from core.config.logging import setup_logging
setup_logging()

from interface.cli.init_project import init_project


from core.config.paths import get_path


# ── helpers ──────────────────────────────────────────────────────────────────


def _stdout_supports_ansi() -> bool:
    """Return whether stdout should use ANSI terminal sequences."""
    return (
        hasattr(sys.stdout, "isatty") and sys.stdout.isatty()
        and os.environ.get("TERM", "xterm") != "dumb"
        and os.environ.get("NO_COLOR") is None
    )


def _flush_and_stop_observer(obs) -> None:
    """Flush any pending debounced watcher events, then stop/join the observer.

    COGNIREPO-D05: create_watcher() sets observer._cognirepo_handler so any
    file change still sitting in the debounce window at shutdown gets flushed
    (indexed/graph-saved) instead of silently dropped.
    """
    handler = getattr(obs, "_cognirepo_handler", None)
    if handler is not None:
        handler.flush()
    obs.stop()
    obs.join()


def _print_results(results):
    if isinstance(results, list):
        for r in results:
            if isinstance(r, dict):
                print(r.get("text", r))
                if "importance" in r:
                    print("  importance:", r["importance"])
                if r.get("archived"):
                    print("  archived: yes (moved out by prune --archive)")
            else:
                print(r)
    else:
        print(json.dumps(results, indent=2))


def _print_search_results(results: list) -> None:
    """Display search-docs results with file path + context snippet."""
    if not results:
        return
    current_path = None
    for r in results:
        if isinstance(r, dict):
            path = r.get("path", "")
            line = r.get("line", "")
            context = r.get("context", "")
            if path != current_path:
                current_path = path
                print(f"\n{path}")
                print("─" * max(len(path), 4))
            print(f"  Line {line}:")
            for ln in context.splitlines():
                print(f"    {ln}")
        else:
            print(r)


def _log_error_to_file(exc: Exception, context: str = "") -> str:
    """
    Write a timestamped exception traceback to ``.cognirepo/errors/<date>.log``.
    Returns the log file path for display to the user. Never raises.
    """
    try:
        error_dir = get_path("errors")
        os.makedirs(error_dir, exist_ok=True)
        date_str = datetime.date.today().isoformat()
        log_path = os.path.join(error_dir, f"{date_str}.log")
        ts = datetime.datetime.now().isoformat(timespec="seconds")
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"\n[{ts}]")
            if context:
                fh.write(f" {context}")
            fh.write(f"\n{traceback.format_exc()}\n{'─' * 60}\n")
        return log_path
    except Exception:  # pylint: disable=broad-except
        return error_dir


# ── command implementations (direct) ─────────────────────────────────────────

def _exit_store_unreadable(exc: StoreUnreadableError) -> None:
    """One-line error and exit 1 for a store that cannot be read; nothing was written."""
    print(f"cognirepo: nothing was written. {exc}", file=sys.stderr)
    sys.exit(1)


def _exit_empty_text(what: str, example: str) -> None:
    """Usage error (exit 2): empty text is never stored or searched; nothing was written."""
    print(f"cognirepo: {what} is empty. Run: {example}", file=sys.stderr)
    sys.exit(2)


def _direct_store(text, source, global_scope=False):
    """Call store_memory tool directly."""
    from data.memory.user_memory import record_action  # pylint: disable=import-outside-toplevel
    if global_scope:
        from data.memory.user_memory import set_preference  # pylint: disable=import-outside-toplevel
        set_preference(f"memory:{hash(text) & 0xFFFFFF}", {"text": text, "source": source})
        record_action("store-global")
        return {"status": "stored", "text": text, "source": source, "scope": "global"}
    from interface.tools.store_memory import store_memory  # pylint: disable=import-outside-toplevel
    record_action("store")
    return store_memory(text, source)


def _direct_retrieve(query, top_k, global_scope=False, include_archived=False):
    """Call retrieve_memory tool directly."""
    from data.memory.user_memory import record_action  # pylint: disable=import-outside-toplevel
    if global_scope:
        from data.memory.user_memory import list_preferences  # pylint: disable=import-outside-toplevel
        record_action("retrieve-global")
        prefs = list_preferences()
        # Simple keyword match over global preferences
        q = query.lower()
        results = []
        for key, val in prefs.items():
            if key.startswith("memory:") and isinstance(val, dict):
                text = val.get("text", "")
                if any(w in text.lower() for w in q.split()):
                    results.append({"text": text, "source": val.get("source", ""), "scope": "global"})
        return results[:top_k]
    from interface.tools.retrieve_memory import retrieve_memory  # pylint: disable=import-outside-toplevel
    record_action("retrieve")
    return retrieve_memory(query, top_k, include_archived=include_archived)


def _direct_search(query):
    """Call search_docs tool directly."""
    from intelligence.retrieval.docs_search import search_docs  # pylint: disable=import-outside-toplevel
    return search_docs(query)


def _behaviour_tracking_on() -> bool:
    """The repo's opt-in that gates every user-profile tool (mirrors mcp_server._behaviour_enabled)."""
    from core.config.paths import get_cognirepo_dir  # pylint: disable=import-outside-toplevel
    try:
        with open(os.path.join(get_cognirepo_dir(), "config.json"), encoding="utf-8") as f:
            return bool(json.load(f).get("behaviour_tracking", False))
    except Exception:  # pylint: disable=broad-except
        return False


def _cmd_verify_index(verbose: bool = False) -> int:
    """
    Verify AST index integrity against manifest.json.

    Exit codes:
      0 — index is OK and matches the current git HEAD
      1 — index is STALE (source changed since last index) or CORRUPTED, or the
          working tree has uncommitted edits to indexed sources newer than the
          index (DIRTY)
      2 — manifest not found (run `cognirepo index-repo .` first)
    """
    # pylint: disable=import-outside-toplevel
    from intelligence.indexer.ast_indexer import (
        _manifest_file, _ast_index_file, _ast_faiss_file, _ast_meta_file,
        _sha256_file, _check_platform_compat,
    )

    manifest_path = _manifest_file()
    if not os.path.exists(manifest_path):
        print("verify-index: manifest.json not found.")
        print("  Run `cognirepo index-repo .` to build the index and manifest.")
        return 2

    try:
        with open(manifest_path, encoding="utf-8") as f:
            manifest = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"verify-index: could not read manifest.json — {exc}")
        return 1

    issues = 0

    # ── Platform compatibility ─────────────────────────────────────────────
    if not _check_platform_compat(manifest):
        recorded = manifest.get("platform", {})
        import platform as _platform  # pylint: disable=import-outside-toplevel
        import faiss as _faiss  # pylint: disable=import-outside-toplevel
        print(
            f"  PLATFORM MISMATCH  index built on arch={recorded.get('arch')} "
            f"faiss={recorded.get('faiss')} but running on "
            f"arch={_platform.machine()} faiss={_faiss.__version__}"
        )
        print("  → Re-run `cognirepo index-repo .` to rebuild for this platform.")
        issues += 1

    # ── Checksum verification ──────────────────────────────────────────────
    stored_checksums = manifest.get("index_checksums", {})
    file_map = {
        "ast_index.json":    _ast_index_file(),
        "ast.index":         _ast_faiss_file(),
        "ast_metadata.json": _ast_meta_file(),
    }
    corrupted = []
    for fname, fpath in file_map.items():
        expected = stored_checksums.get(fname, "")
        actual = _sha256_file(fpath)
        if not actual:
            corrupted.append(f"  MISSING        {fname}")
        elif actual != expected:
            corrupted.append(f"  CORRUPTED      {fname}  (checksum mismatch)")

    for msg in corrupted:
        print(msg)
    if corrupted:
        print("  → Re-run `cognirepo index-repo .` to rebuild.")
        issues += len(corrupted)

    # ── Git staleness check ────────────────────────────────────────────────
    if not corrupted:
        manifest_commit = manifest.get("git_commit", "unknown")
        try:
            import subprocess as _sp  # pylint: disable=import-outside-toplevel
            current_commit = _sp.check_output(
                ["git", "rev-parse", "HEAD"], stderr=_sp.DEVNULL
            ).decode().strip()
            if manifest_commit == "unknown" or current_commit == "unknown":
                print(f"  OK             index at commit {manifest_commit[:12]} (git unavailable for comparison)")
            elif current_commit == manifest_commit:
                sym_count = manifest.get("symbol_count", "?")
                file_count = manifest.get("source_file_count", "?")
                indexed_at = manifest.get("indexed_at", "?")
                print(
                    f"  OK             {sym_count} symbols · {file_count} files · "
                    f"commit {manifest_commit[:12]} · indexed {indexed_at}"
                )
            else:
                # count how many commits behind
                try:
                    behind = _sp.check_output(
                        ["git", "rev-list", "--count", f"{manifest_commit}..HEAD"],
                        stderr=_sp.DEVNULL,
                    ).decode().strip()
                    behind_str = f"{behind} commit(s) behind"
                except Exception:  # pylint: disable=broad-except
                    behind_str = "HEAD has moved"
                print(
                    f"  STALE          index at commit {manifest_commit[:12]}, "
                    f"current HEAD is {current_commit[:12]} ({behind_str})"
                )
                print("  → Re-run `cognirepo index-repo .` to update.")
                issues += 1
        except Exception:  # pylint: disable=broad-except
            print(f"  OK             index at commit {manifest_commit[:12]} (no git to compare)")

    # ── Working-tree staleness (uncommitted edits to indexed sources) ──────
    if not corrupted:
        dirty = _check_working_tree_dirty(manifest)
        if dirty:
            print(
                f"  DIRTY          {len(dirty)} uncommitted indexed source file(s) "
                "newer than index"
            )
            shown = dirty if verbose else dirty[:5]
            for p in shown:
                print(f"                   {p}")
            if not verbose and len(dirty) > 5:
                print(f"                   ... and {len(dirty) - 5} more (use -v to list all)")
            print("  → Re-run `cognirepo index-repo .` to update, or commit/stash the edits.")
            issues += 1

    return 1 if issues else 0


def _cmd_graph_restore(apply: bool = False, force: bool = False) -> int:
    """List quarantined graph files and restore the best recoverable one (COGNIREPO-118).

    Dry-run unless ``--apply``. The quarantined file is copied, never moved or deleted.
    """
    # pylint: disable=import-outside-toplevel
    from data.graph import quarantine as gq
    items = gq.list_quarantined()
    if not items:
        print("graph restore: no quarantined graph files.")
        return 0
    print(f"graph restore: {len(items)} quarantined file(s):")
    for q in items:
        print(f"  {q.describe()}")
    outcome, chosen, message = gq.restore(apply=apply, force=force)
    if outcome in ("none-recoverable", "graph-present"):
        print(f"\ngraph restore: {message}")
        return 1
    if outcome == "dry-run":
        print(f"\nDry run — {message} Re-run with --apply to restore.")
        return 0
    from data.graph.knowledge_graph import journal_file_exists
    print(f"\ngraph restore: {message}")
    if journal_file_exists():
        print("  Note: graph.journal exists and will be replayed on top of the restored graph.")
    return 0


def _graph_ctx() -> tuple[str, str]:
    from core.config.paths import get_cognirepo_dir, get_path  # pylint: disable=import-outside-toplevel
    return os.path.dirname(os.path.abspath(get_path(""))), str(get_cognirepo_dir())


def _cmd_graph_backend(as_json: bool = False) -> int:
    """Show the graph backend in force, what each file holds and which backend to prefer (read-only)."""
    from interface.ui import graph_backend as ui_gb  # pylint: disable=import-outside-toplevel
    repo_root, store = _graph_ctx()
    st = ui_gb.state(repo_root, store)
    if as_json:
        print(json.dumps(st))
        return 0
    rec = st["recommendation"]
    print(f"Graph backend in use: {st['active']}" + (f"  (configured: {st['configured']})" if st["configured"] != st["active"] else ""))
    if st["note"]:
        print(f"  note: {st['note']}")
    if st["env_override"]:
        print(f"  COGNIREPO_GRAPH_BACKEND={st['env_override']} is set in this environment and overrides the config file")
    for name in ("networkx", "sqlite"):
        f = st["files"][name]
        size = f"{f['bytes'] / 1e6:.1f} MB" if f["exists"] else "-"
        print(f"  {name:9} {'present' if f['exists'] else 'absent':8} {size}")
    if st["nodes"] is not None:
        print(f"  graph: {st['nodes']:,} nodes, {st['edges']:,} edges · {st['sessions']} cognirepo process(es) attached")
    print(f"Recommendation: {rec['use']} ({rec['confidence']})")
    for reason in rec["reasons"]:
        print(f"  - {reason}")
    if st["stale_note"]:
        print(f"WARNING: {st['stale_note']}")
    other = st["switch_to"]
    if st["can_toggle"]:
        print(f"Switch: cognirepo graph migrate --to {other}" + ("" if st["switch_needs_migration"] else "   (the other store is up to date)"))
    else:
        print(f"Switching is blocked: {st['toggle_blocker']}")
    return 0


def _cmd_graph_migrate(to: str, dry_run: bool = False, replace: bool = False, stop_watcher: bool = False,
                       as_json: bool = False) -> int:
    """Copy the graph to the other backend, verify it, switch the setting. Exit: 0 ok, 75 busy, 2 refused, 1 failed."""
    from data.graph import migrate as mg  # pylint: disable=import-outside-toplevel
    repo_root, _store = _graph_ctx()

    def out(obj: dict) -> None:
        if as_json:
            print(json.dumps(obj), flush=True)
        else:
            phase = obj.get("phase")
            if phase:
                print(f"  {phase}" + (f" {obj['done']:,}/{obj['total']:,}" if obj.get("total") else ""), flush=True)

    def fail(code: str, message: str, rc: int = 2) -> int:
        out({"result": "error", "code": code, "message": message})
        if not as_json:
            print(f"graph migrate: {message} [{code}]", file=sys.stderr)
        return rc

    try:
        info = mg.plan(to)
    except mg.MigrationError as exc:
        return fail(exc.code, exc.message)
    if dry_run:
        if as_json:
            out({"result": "plan", **info})
        else:
            print(f"Would move the graph {info['from']} -> {info['to']}"
                  + (f": {info['nodes']:,} nodes, {info['edges']:,} edges" if info["nodes"] is not None else ""))
            if info["ram_mb"]:
                print(f"  memory needed during the copy: about {info['ram_mb']:,} MB")
            if info["moves_aside"]:
                print(f"  would set aside (needs --replace): {', '.join(info['moves_aside'])}")
            if info["blockers"]:
                print(f"  blocked: {', '.join(info['blockers'])}")
            print("  nothing was changed")
        return 2 if info["blockers"] else 0

    from interface.cli import daemon as cli_daemon  # pylint: disable=import-outside-toplevel
    watcher = cli_daemon.is_watcher_running_for_path(repo_root)
    if watcher and watcher.get("kind") == "embedded":
        watcher = None          # lives inside an agent's server; it follows the switch itself on its next batch
    if watcher and watcher.get("pid") == os.getpid():
        watcher = None          # never mistake this process for the watcher
    if watcher:
        if not stop_watcher:
            return fail("watcher_running", "a background watcher is running for this repo; re-run with "
                        "--stop-watcher (it is restarted afterwards) or stop it first")
        if cli_daemon.stop_watcher_and_wait(str(watcher["pid"])) not in ("stopped", "killed", "not_found"):
            return fail("watcher_not_stopped", "the background watcher would not stop; nothing was changed", 1)
    try:
        summary = mg.migrate(to, replace=replace, progress=out)
    except mg.MigrationError as exc:
        _restart_watcher(repo_root, watcher)
        return fail(exc.code, exc.message, 75 if exc.code == "busy" else 2 if exc.code in (
            "target_exists", "encryption_on", "no_source", "bad_target") else 1)
    except Exception as exc:  # pylint: disable=broad-except
        _restart_watcher(repo_root, watcher)
        return fail("migrate_failed", f"{type(exc).__name__}: {str(exc)[:300]}", 1)
    _restart_watcher(repo_root, watcher)
    out({"result": "ok", "summary": summary})
    if not as_json:
        print(f"Moved {summary['nodes']:,} nodes / {summary['edges']:,} edges to {to} in {summary['seconds']}s; "
              f"setting switched. Previous files are kept: {', '.join(summary['kept']) or 'the source was not modified'}.")
        if summary.get("env_override"):
            print(f"  note: COGNIREPO_GRAPH_BACKEND={summary['env_override']} is set here and still overrides the config")
    return 0


def _restart_watcher(repo_root: str, was_running: dict | None) -> None:
    """Start the background watcher again if migrate had stopped one (best effort)."""
    if not was_running:
        return
    import subprocess  # pylint: disable=import-outside-toplevel
    try:
        subprocess.run([sys.executable, "-m", "interface.cli.main", "watch", "--path", repo_root, "--ensure-running"],  # nosec B603
                       cwd=repo_root, check=False, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        pass


def _cmd_graph_prune_quarantine(days: float, apply: bool = False) -> int:
    """Retention for quarantined graphs: remove only the genuinely unreadable ones older than ``days``."""
    # pylint: disable=import-outside-toplevel
    from data.graph import quarantine as gq
    eligible, removed = gq.prune_corrupt(days=days, apply=apply)
    skipped = [q for q in gq.list_quarantined() if q.status != "corrupt"]
    if skipped:
        print(f"graph prune-quarantine: keeping {len(skipped)} file(s) that are recoverable or locked "
              "(never removed).")
    if not eligible:
        print(f"graph prune-quarantine: nothing unreadable and older than {days:g} day(s).")
        return 0
    for q in eligible:
        print(f"  {q.describe()}")
    if not apply:
        print(f"\nDry run — {len(eligible)} file(s) would be removed. Re-run with --apply.")
        return 0
    print(f"\nRemoved {len(removed)} of {len(eligible)} file(s).")
    return 0 if len(removed) == len(eligible) else 1


def _cmd_graph_repair(apply: bool = False) -> int:
    """
    Prune dangling file nodes (and their symbols) from the knowledge graph.

    Dry-run by default — reports what integrity_report() found without
    mutating the graph. --apply removes them via remove_file_nodes(), which
    redirects any live call/inherit edges onto an unresolved CONCEPT stub
    rather than dropping them. It also drops degree-0 ``symbol::<name>`` stubs
    (dead leftovers of deleted symbols — COGNIREPO-128); other edge-free
    CONCEPT nodes are left alone. See COGNIREPO-201.
    """
    # pylint: disable=import-outside-toplevel
    from data.graph.knowledge_graph import KnowledgeGraph

    kg = KnowledgeGraph()
    repo_root = os.path.dirname(os.path.abspath(get_path("")))
    report = kg.integrity_report(repo_root)
    dangling = report["dangling_files"]
    stubs = report.get("orphan_stubs", [])

    if not dangling and not stubs:
        print("graph repair: no dangling file nodes found.")
        return 0

    if dangling:
        print(f"graph repair: {len(dangling)} dangling file path(s) found:")
        for f in dangling:
            print(f"  {f}")
    if stubs:
        print(f"graph repair: {len(stubs)} orphan symbol stub(s) (degree 0) found:")
        for s in stubs[:10]:
            print(f"  {s}")
        if len(stubs) > 10:
            print(f"  … and {len(stubs) - 10} more")

    if not apply:
        print("\nDry run — no changes made. Re-run with --apply to prune.")
        return 0

    removed_total = 0
    for f in dangling:
        removed_total += len(kg.remove_file_nodes(f))
    # after the file removals: they can orphan further stubs, and old graphs carry leftovers
    stubs_removed = len(kg.remove_orphan_stubs())
    kg.save()
    if dangling:
        print(f"\nRemoved {removed_total} node(s) across {len(dangling)} dangling file path(s).")
    if stubs_removed:
        print(f"Removed {stubs_removed} orphan symbol stub(s).")
    return 0


def _check_working_tree_dirty(manifest: dict) -> list[str]:
    """
    Return the list of indexed source paths with uncommitted working-tree changes.

    Authoritative signal is `git status --porcelain` — any tracked/untracked
    supported path it reports is dirty *unconditionally*, independent of file
    mtime. This matters because a live `cognirepo watch`/`serve` process
    re-indexes each mutation immediately, stamping the manifest's `indexed_at`
    to "now" on every save — so an mtime-vs-indexed_at comparison is always
    defeated by the very watcher activity it's meant to catch (COGNIREPO-D11).

    Falls back to a repo-wide mtime-vs-indexed_at scan only when git itself is
    unavailable (non-git directory), since porcelain has no equivalent there.
    Returns an empty list (degrades gracefully) if neither signal is usable.
    """
    from intelligence.indexer.language_registry import is_supported  # pylint: disable=import-outside-toplevel
    import subprocess as _sp  # pylint: disable=import-outside-toplevel

    try:
        status_out = _sp.check_output(
            ["git", "status", "--porcelain"], stderr=_sp.DEVNULL
        ).decode()
    except Exception:  # pylint: disable=broad-except
        # Non-git directory (or git unavailable) — fall back to a repo-wide
        # mtime scan against indexed_at, the only signal available here.
        # manifest.json has no per-file listing, so read it from ast_index.json.
        try:
            from datetime import datetime as _datetime  # pylint: disable=import-outside-toplevel
            from intelligence.indexer.ast_indexer import _ast_index_file  # pylint: disable=import-outside-toplevel

            indexed_at_ts = _datetime.fromisoformat(manifest.get("indexed_at", "")).timestamp()
            with open(_ast_index_file(), encoding="utf-8") as f:
                indexed_files = json.load(f).get("files", {})
            dirty = []
            for rel_path in indexed_files:
                if os.path.exists(rel_path) and os.path.getmtime(rel_path) > indexed_at_ts + 2:
                    dirty.append(rel_path)
            return dirty
        except Exception:  # pylint: disable=broad-except
            return []  # unparsable indexed_at or unreadable index — degrade gracefully

    dirty = []
    for line in status_out.splitlines():
        rel_path = line[3:].strip()
        if " -> " in rel_path:  # renamed entries: "old -> new"
            rel_path = rel_path.split(" -> ", 1)[1]
        if not is_supported(rel_path) or not os.path.exists(rel_path):
            continue
        dirty.append(rel_path)
    return dirty


def _cmd_coverage() -> int:
    """
    Show per-directory symbol counts from the AST index.

    Useful for spotting directories that were silently skipped during indexing
    (e.g. backend/, routes/, data/).  Prints a table and warns on zero-symbol dirs.

    Language-agnostic: detects source directories by the presence of any supported
    language file (.py, .js, .ts, .go, .java, .rs, .cpp, etc.), not just Python
    __init__.py files.

    Exit codes:
      0 — all top-level source directories have at least one symbol
      1 — one or more source directories have 0 symbols (likely missed)
    """
    from core.config.paths import get_path  # pylint: disable=import-outside-toplevel

    ast_index_path = get_path("index/ast_index.json")
    if not os.path.exists(ast_index_path):
        print("coverage: no AST index found — run `cognirepo index-repo .` first.")
        return 1

    try:
        with open(ast_index_path, encoding="utf-8") as f:
            index_data = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"coverage: could not read ast_index.json — {exc}")
        return 1

    files: dict = index_data.get("files", {})

    # Aggregate symbol counts per top-level directory
    dir_counts: dict[str, int] = {}
    for rel_path, file_info in files.items():
        parts = rel_path.replace("\\", "/").split("/")
        top = parts[0] if len(parts) > 1 else "."
        sym_count = len(file_info.get("symbols", []))
        dir_counts[top] = dir_counts.get(top, 0) + sym_count

    if not dir_counts:
        print("coverage: index is empty — run `cognirepo index-repo .`")
        return 1

    # Language-agnostic scan: find top-level dirs with source files not yet in index
    from pathlib import Path as _Path  # pylint: disable=import-outside-toplevel
    from intelligence.indexer.language_registry import supported_extensions as _supported_exts  # pylint: disable=import-outside-toplevel
    _src_exts = set(_supported_exts())
    _skip = {"venv", ".venv", "env", "node_modules", "dist", "build", "target",
             "bin", ".gradle", "vendor", ".tox", ".eggs", "__pycache__", "coverage"}
    cwd = os.getcwd()
    for entry in sorted(os.listdir(cwd)):
        full = os.path.join(cwd, entry)
        if (
            not os.path.isdir(full)
            or entry.startswith((".", "_"))
            or entry in _skip
            or entry in dir_counts
        ):
            continue
        # Shallow walk: check if any supported source file exists anywhere under this dir
        _has_sources = False
        for _dp, _dns, _fns in os.walk(full):
            _dns[:] = [d for d in _dns if d not in _skip and not d.startswith(".")]
            if any(_Path(f).suffix in _src_exts for f in _fns):
                _has_sources = True
                break
        if _has_sources:
            dir_counts[entry] = 0  # real gap: has code but 0 indexed symbols

    col_w = max(len(d) for d in dir_counts) + 2
    print(f"\n  {'Directory':<{col_w}} {'Symbols':>8}  Status")
    print("  " + "─" * (col_w + 18))

    missing = 0
    for directory in sorted(dir_counts):
        count = dir_counts[directory]
        if count == 0:
            status = "⚠  no symbols — re-run cognirepo index-repo ."
            missing += 1
        else:
            status = "✓"
        print(f"  {directory + '/':<{col_w}} {count:>8}  {status}")

    total = sum(dir_counts.values())
    print(f"\n  Total: {total} symbols across {len(files)} files\n")

    if missing:
        print(
            f"  {missing} director{'y' if missing == 1 else 'ies'} with 0 symbols. "
            "Re-index with: cognirepo index-repo .\n"
        )
        return 1
    return 0


def _warn_if_foreign_store(index_data: dict) -> None:
    """Warn on stderr when the local .cognirepo/ was copied from another repo (#558)."""
    from intelligence.indexer.store_origin import foreign_store_warning  # pylint: disable=import-outside-toplevel
    from core.config.paths import get_cognirepo_dir  # pylint: disable=import-outside-toplevel
    warning = foreign_store_warning(index_data, get_cognirepo_dir())
    if warning:
        print(f"Warning: {warning}", file=sys.stderr)


def _cmd_doctor(verbose: bool = False, release_check: bool = False, as_json: bool = False) -> int:
    """
    Run system health checks. Returns exit code 0 (all pass) or 1 (any fail).
    """
    # pylint: disable=too-many-locals, too-many-branches, too-many-statements
    # pylint: disable=too-many-return-statements
    # pylint: disable=import-outside-toplevel
    import importlib  # pylint: disable=import-outside-toplevel

    # ── version ───────────────────────────────────────────────────────────────
    from interface.cli import __version__ as _ver  # pylint: disable=import-outside-toplevel

    if not as_json:
        print(f"CogniRepo doctor — v{_ver}\n")

    issues = 0    # errors \u2192 exit 2
    warnings = 0  # warnings \u2192 exit 1
    _results: list[dict] = []

    def _ok(msg: str) -> None:
        _results.append({"status": "ok", "message": msg})
        if not as_json:
            print(f"  \u2713  {msg}")

    def _fail(msg: str, hint: str = "") -> None:
        _results.append({"status": "fail", "message": msg, "hint": hint})
        if not as_json:
            print(f"  \u2717  {msg}")
            if hint:
                print(f"       {hint}")

    def _warn(msg: str, hint: str = "") -> None:
        nonlocal warnings
        warnings += 1
        _results.append({"status": "warn", "message": msg, "hint": hint})
        if not as_json:
            print(f"  \u26a0  {msg}")
            if hint:
                print(f"       {hint}")

    # ── Check 1: config ───────────────────────────────────────────────────────
    nonlocal_config: dict = {}
    try:
        _cfg_path = get_path("config.json")
        _cognirepo_dir = get_path("")
        if not os.path.isdir(_cognirepo_dir):
            raise FileNotFoundError(f"{_cognirepo_dir} not found")
        if not os.path.exists(_cfg_path):
            raise FileNotFoundError("config.json missing")
        with open(_cfg_path, encoding="utf-8") as _f:
            nonlocal_config = json.load(_f)
        _pname = nonlocal_config.get("project_name", "unknown")
        _ok(f"Storage — valid · project: {_pname}")
        if verbose:
            print(f"       {os.path.abspath(_cfg_path)}")
    except Exception as exc:  # pylint: disable=broad-except
        _fail(f"Storage — {exc}", "Run: cognirepo init")
        issues += 1

    # ── Check 2: ChromaDB (semantic text store) ───────────────────────────────
    _chroma_path = get_path("vector_db/chroma")
    if os.path.isdir(_chroma_path):
        try:
            import chromadb as _chromadb  # pylint: disable=import-outside-toplevel
            _client = _chromadb.PersistentClient(path=_chroma_path)
            _col = _client.get_or_create_collection("cognirepo")
            _chroma_count = _col.count()
            _prior_memories = False
            try:
                from core.vector_db.chroma_adapter import chroma_had_prior_memories  # pylint: disable=import-outside-toplevel
                _prior_memories = chroma_had_prior_memories(_chroma_path)
            except Exception:  # pylint: disable=broad-except
                pass
            if _chroma_count == 0 and _prior_memories:
                _warn(
                    "ChromaDB (semantic text) — 0 vectors (store was missing or emptied after memories were previously stored)",
                    "Restore vector_db/chroma from backup; without a backup, store memories again with: cognirepo store-memory",
                )
            else:
                _chroma_hint = " (run: cognirepo store-memory or cognirepo seed)" if _chroma_count == 0 else ""
                _ok(f"ChromaDB (semantic text) — {_chroma_count} vectors{_chroma_hint}")
            if verbose:
                print(f"       {os.path.abspath(_chroma_path)}")
        except Exception as exc:  # pylint: disable=broad-except
            _fail(f"ChromaDB (semantic text) — {exc}", "Run: pip install chromadb")
            issues += 1
    else:
        _prior_memories = False
        try:
            from core.vector_db.chroma_adapter import chroma_had_prior_memories  # pylint: disable=import-outside-toplevel
            _prior_memories = chroma_had_prior_memories(_chroma_path)
        except Exception:  # pylint: disable=broad-except
            pass
        if _prior_memories:
            _warn(
                "ChromaDB (semantic text) — not found (0 vectors; store is missing after memories were previously stored)",
                "Restore vector_db/chroma from backup; without a backup, store memories again with: cognirepo store-memory",
            )
        else:
            _warn(
                "ChromaDB (semantic text) — not found (0 vectors)",
                "Run: cognirepo init  to create the collection",
            )

    # ── Check 3: Knowledge graph ──────────────────────────────────────────────
    try:
        from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
        _kg = KnowledgeGraph()
        _nodes = _kg.node_count()
        _edges = _kg.edge_count()
        from data.graph import backend as _gb  # pylint: disable=import-outside-toplevel
        _res = _gb.resolve()
        _how = ""
        if _res.backend == _gb.SQLITE:
            _sq = get_path("graph/graph.sqlite")
            _how = f" [sqlite, {(os.path.getsize(_sq) if os.path.exists(_sq) else 0) / 1e6:.1f} MB]"
        _ok(f"Knowledge graph — {_nodes:,} nodes · {_edges:,} edges{_how}")
        if _res.note:
            _warn(f"Graph backend — {_res.requested!r} requested but {_res.backend!r} in use: {_res.note}",
                  "Set storage.encrypt to false to use the SQLite graph, or leave it as is")
        _stale = _gb.switch_note()
        if _stale:
            _warn(f"Graph backend — {_stale}")
        if _res.backend == _gb.NETWORKX and not _res.note and isinstance(_nodes, int):
            _rec = _gb.recommend(_nodes, 0, False)
            if _rec.use == _gb.SQLITE:
                _ok(f"Graph backend — {_nodes:,} nodes: the SQLite backend would use far less memory per process. "
                    "See `cognirepo graph backend` (or the console's Controls page)")
        if verbose:
            _gpath = get_path("graph/graph.sqlite" if _res.backend == _gb.SQLITE else "graph/graph.pkl")
            print(f"       {os.path.abspath(_gpath)}")

        # ── Check 3a: Knowledge graph integrity (COGNIREPO-201) ────────────────
        _repo_root = os.path.dirname(os.path.abspath(get_path("")))
        _integrity = _kg.integrity_report(_repo_root)
        _n_orphans = len(_integrity["orphans"])
        _n_dangling = len(_integrity["dangling_files"])
        _n_stubs = len(_integrity.get("orphan_stubs", []))
        if _n_orphans == 0 and _n_dangling == 0 and _n_stubs == 0:
            _ok("Graph integrity — 0 orphans · 0 dangling files")
        else:
            _warn(
                f"Graph integrity — {_n_orphans} orphan node(s), "
                f"{_n_dangling} dangling file(s)"
                + (f", {_n_stubs} orphan symbol stub(s)" if _n_stubs else ""),
                "Run: cognirepo graph repair --apply",
            )
    except Exception as exc:  # pylint: disable=broad-except
        _fail(f"Knowledge graph — {exc}", "Run: cognirepo index-repo .")
        issues += 1

    # ── Check 4: FAISS (AST indexing) ────────────────────────────────────────
    _ast_path = get_path("index/ast_index.json")
    _index_dir = os.path.dirname(_ast_path)
    _corrupt_ast_faiss = False
    _faiss_candidates: list[tuple[str, int | None, bool]] = []
    _seen_idx: set[str] = set()

    # Probe the active reader path first (handles generation dirs such as index/ast.gen/gen-N/)
    try:
        from intelligence.indexer.ast_indexer import _group_paths  # pylint: disable=import-outside-toplevel
        _active_ast_idx = _group_paths()[1]
        if os.path.exists(_active_ast_idx):
            _norm = os.path.realpath(_active_ast_idx)
            _seen_idx.add(_norm)
            _faiss_candidates.append((_active_ast_idx, 384, True))
    except Exception:  # pylint: disable=broad-except
        pass

    if os.path.isdir(_index_dir):
        for _fname in sorted(os.listdir(_index_dir)):
            if _fname.endswith(".index"):
                _fpath = os.path.join(_index_dir, _fname)
                _norm = os.path.realpath(_fpath)
                if _norm not in _seen_idx:
                    _seen_idx.add(_norm)
                    _is_ast = _fname == "ast.index"
                    _exp_dim = 384 if _is_ast else None
                    _faiss_candidates.append((_fpath, _exp_dim, _is_ast))
    _semantic_idx = get_path("vector_db/semantic.index")
    if os.path.exists(_semantic_idx):
        _norm = os.path.realpath(_semantic_idx)
        if _norm not in _seen_idx:
            _seen_idx.add(_norm)
            _faiss_candidates.append((_semantic_idx, None, False))

    for _idx_path, _exp_dim, _is_ast in _faiss_candidates:
        _ok_idx, _idx_detail = _probe_faiss_index(_idx_path, expected_dim=_exp_dim)
        if not _ok_idx:
            _is_gen_path = "ast.gen" in os.path.normpath(_idx_path).split(os.sep)
            _fix_hint = (
                "Run: cognirepo index-repo ."
                if _is_gen_path
                else "Run: cognirepo doctor --fix"
            )
            _fail(
                f"FAISS index ({os.path.basename(_idx_path)}) — {_idx_detail}",
                _fix_hint,
            )
            issues += 1
            if _is_ast:
                _corrupt_ast_faiss = True

    if os.path.exists(_ast_path):
        try:
            with open(_ast_path, encoding="utf-8") as _af:
                _ast_data = json.load(_af)
            _ast_files = _ast_data.get("files", {})
            _sym_count = sum(len(v.get("symbols", [])) for v in _ast_files.values())
            from intelligence.indexer.store_origin import foreign_store_warning  # pylint: disable=import-outside-toplevel
            from core.config.paths import get_cognirepo_dir as _store_dir  # pylint: disable=import-outside-toplevel
            _foreign = foreign_store_warning(_ast_data, _store_dir())
            if _foreign:
                _warn(f"AST index — {_foreign.rsplit(' Run: ', 1)[0]}", "Run: cognirepo index-repo .")
            if _sym_count == 0 and len(_ast_files) > 0:
                _warn(
                    f"FAISS (AST indexing) — {len(_ast_files)} files indexed but 0 symbols parsed."
                    " Queries will return empty results.",
                    "Run: cognirepo index-repo .; then run cognirepo doctor --verbose for details",
                )
            elif _sym_count == 0:
                _warn("FAISS (AST indexing) — file exists but contains no symbols.",
                      "Run: cognirepo index-repo .")
            elif not _corrupt_ast_faiss:
                _ok(f"FAISS (AST indexing) — {_sym_count:,} symbols across {len(_ast_files)} files")
            if verbose:
                print(f"       {os.path.abspath(_ast_path)}")
        except Exception as exc:  # pylint: disable=broad-except
            _fail(f"FAISS (AST indexing) — {exc}", "Run: cognirepo index-repo .")
            issues += 1
    elif not _corrupt_ast_faiss:
        _warn(
            "FAISS (AST indexing) — 0 symbols (index not built yet)",
            "Run: cognirepo index-repo .  to index the codebase",
        )

    # ── Check 4a: AST index staleness ────────────────────────────────────────
    if os.path.exists(_ast_path):
        try:
            _ast_age_h = (time.time() - os.path.getmtime(_ast_path)) / 3600
            if _ast_age_h > 24:
                _warn(
                    f"FAISS (AST indexing) — last updated {_ast_age_h:.0f}h ago (may be stale)",
                    "Run: cognirepo index-repo . to refresh",
                )
        except OSError:
            pass

    # ── Check 4b: Index integrity manifest ───────────────────────────────────
    try:
        import platform as _plat  # pylint: disable=import-outside-toplevel
        _mf = get_path("index/manifest.json")
        if os.path.exists(_mf):
            with open(_mf, encoding="utf-8") as _mfh:
                _mdata = json.load(_mfh)
            _mcommit = _mdata.get("git_commit", "unknown")[:12]
            _mindexed = _mdata.get("indexed_at", "?")
            _mplatform = _mdata.get("platform", {})
            # Inline platform compat check — no private-function import needed
            _arch_ok = _mplatform.get("arch", "") == _plat.machine()
            try:
                import faiss as _faiss  # pylint: disable=import-outside-toplevel
                _faiss_ok = _mplatform.get("faiss", "") == _faiss.__version__
            except ImportError:
                _faiss_ok = True  # can't check without faiss
            if not (_arch_ok and _faiss_ok):
                _fail(
                    f"Index manifest — platform mismatch "
                    f"(built on {_mplatform.get('arch')}/{_mplatform.get('faiss')})",
                    "Re-run: cognirepo index-repo .",
                )
                issues += 1
            else:
                _sym = _mdata.get("symbol_count", "?")
                _ok(f"Index manifest — commit {_mcommit} · {_sym} symbols · {_mindexed}")
                if verbose:
                    print(f"       {os.path.abspath(_mf)}")
        else:
            # Not a hard failure — manifest is generated by index-repo, not init
            if verbose:
                print("  ○  Index manifest — not found (run: cognirepo index-repo .)")
    except Exception as exc:  # pylint: disable=broad-except
        if verbose:
            print(f"  ○  Index manifest — skipped ({exc})")

    # ── Check 4b: optional per-user daemon (#116) ─────────────────────────────
    try:
        from interface.daemon import client as _dc, paths as _dp
        if _dp.setting("enabled") and not _dp.SUPPORTED:
            _warn("Daemon — daemon.enabled is set but this platform has no Unix sockets; serving in-process")
        elif _dp.enabled() or _dc.status() is not None:
            _dst = _dc.status()
            if _dst is None:
                _ok("Daemon — enabled · not running yet (the first `cognirepo serve` starts it)")
            else:
                _ok(f"Daemon — cognirepod {_dst['version']} · pid {_dst['pid']} · {len(_dst['workers'])} repo worker(s)")
                if _dst["version"] != _ver:
                    _warn(f"Daemon — running {_dst['version']} but this CLI is {_ver}",
                          "Run: cognirepo daemon restart")
    except Exception as exc:  # pylint: disable=broad-except
        if verbose:
            print(f"  ○  Daemon — skipped ({exc})")

    # ── Check 4c: Working-tree staleness (uncommitted edits) ─────────────────
    # Shares _check_working_tree_dirty with `verify-index` (COGNIREPO-D11) so
    # doctor surfaces the same finding instead of missing it entirely.
    try:
        _mf2 = get_path("index/manifest.json")
        if os.path.exists(_mf2):
            with open(_mf2, encoding="utf-8") as _mfh2:
                _mdata2 = json.load(_mfh2)
            _dirty = _check_working_tree_dirty(_mdata2)
            if _dirty:
                _warn(
                    f"Working tree — {len(_dirty)} uncommitted indexed source file(s) "
                    "(index may be stale)",
                    "Run: cognirepo verify-index  for details",
                )
    except Exception as exc:  # pylint: disable=broad-except
        if verbose:
            print(f"  ○  Working-tree staleness — skipped ({exc})")

    # ── Check 5: Episodic log (lightweight — no decrypt attempt) ─────────────
    _ep_path = get_path("memory/episodic.json")
    if os.path.exists(_ep_path):
        try:
            with open(_ep_path, "rb") as _ef:
                _ep_raw = _ef.read()
            try:
                _ep_data = json.loads(_ep_raw)
                _ok(f"Episodic log — {len(_ep_data)} events")
            except json.JSONDecodeError:
                # File may be encrypted — that's fine, report as healthy
                _ok("Episodic log — encrypted (use retrieve-memory to query)")
            if verbose:
                print(f"       {os.path.abspath(_ep_path)}")
        except Exception as exc:  # pylint: disable=broad-except
            _fail(f"Episodic log — {exc}", "Run: cognirepo init")
            issues += 1
    else:
        _fail("Episodic log — not found", "Run: cognirepo init")
        issues += 1

    # ── Check 6: Language support matrix ─────────────────────────────────────
    try:
        from intelligence.indexer.language_registry import _GRAMMAR_MAP, _get_language, clear_cache  # pylint: disable=import-outside-toplevel
        clear_cache()
        # canonical per-language check: one representative ext per language
        _lang_checks = [
            ("Python",     ".py"),
            ("TypeScript", ".ts"),
            ("Swift",      ".swift"),
            ("Kotlin",     ".kt"),
            ("JavaScript", ".js"),
            ("Go",         ".go"),
            ("Rust",       ".rs"),
            ("Ruby",       ".rb"),
            ("Java",       ".java"),
            ("C#",         ".cs"),
            ("C++",        ".cpp"),
            ("PHP",        ".php"),
        ]
        _supported_langs: list[str] = []
        _missing_langs: list[tuple[str, str]] = []  # (lang, install_hint)
        _pkg_hints = {
            ".ts":   "tree-sitter-typescript",
            ".swift": "tree-sitter-swift",
            ".kt":   "tree-sitter-kotlin",
            ".js":   "tree-sitter-javascript",
            ".go":   "tree-sitter-go",
            ".rs":   "tree-sitter-rust",
            ".rb":   "tree-sitter-ruby",
            ".java": "tree-sitter-java",
            ".cs":   "tree-sitter-c-sharp",
            ".cpp":  "tree-sitter-cpp",
            ".php":  "tree-sitter-php",
        }
        for _lang_name, _ext in _lang_checks:
            if _ext == ".py":
                _supported_langs.append(_lang_name)  # always available via stdlib
            elif _get_language(_ext) is not None:
                _supported_langs.append(_lang_name)
            else:
                _missing_langs.append((_lang_name, _pkg_hints.get(_ext, "")))

        _ok(f"Language support — indexable: {', '.join(_supported_langs)}")
        # A missing grammar is only a problem when this repo has files in that language: a
        # Python-only project needs none of them, so it must not be warned about all eleven.
        _ext_by_lang = dict(_lang_checks)
        _repo_exts = _doctor_repo_extensions(os.getcwd()) if _missing_langs else set()
        _needed = [(n, p) for n, p in _missing_langs if _ext_by_lang[n] in _repo_exts]
        _unneeded = [n for n, _p in _missing_langs if _ext_by_lang[n] not in _repo_exts]
        if _needed:
            _warn(
                "Language support — grammar not installed for "
                + ", ".join(n for n, _p in _needed)
                + " (files of these languages in this repo are not indexed)",
                "Run: pip install 'cognirepo[languages]'  (or only: pip install "
                + " ".join(p for _n, p in _needed if p) + ")",
            )
        if _unneeded and verbose:
            print(f"  \u25cb  Language support — no grammar for {', '.join(_unneeded)} "
                  "(no such files in this repo)")
    except Exception as exc:  # pylint: disable=broad-except
        _ok(f"Language support — Python (built-in) [{exc}]")

    # Model API keys, agent CLIs and cached model lists are not checked: nothing calls a model (#269), so a missing
    # key is not a problem and must not turn a healthy install into a warning.

    # ── Check 8: Daemon heartbeat ─────────────────────────────────────────────
    try:
        from interface.cli.daemon import (  # pylint: disable=import-outside-toplevel
            heartbeat_age_seconds_for_path,
            read_heartbeat,
            read_heartbeat_for_path,
            _is_alive,
        )
        from core.config.paths import get_cognirepo_dir as _gcd_hb  # pylint: disable=import-outside-toplevel
        _repo_root_hb = os.path.dirname(os.path.abspath(_gcd_hb()))
        # Only credit a heartbeat that names this repo — doctor used to report
        # liveness (and the wrong PID) for a daemon watching another tree that
        # happened to own the slot. See COGNIREPO-D-C.
        _hb_age = heartbeat_age_seconds_for_path(_repo_root_hb)
        _hb = read_heartbeat_for_path(_repo_root_hb)
        if _hb_age is None:
            _foreign_hb = read_heartbeat()
            if _foreign_hb:
                _warn(
                    f"Daemon heartbeat — held by PID {_foreign_hb.get('pid', '?')} "
                    f"watching {_foreign_hb.get('path', '?')}, not this repo",
                    "Start a watcher here with: cognirepo watch .",
                )
            else:
                _ok("Daemon heartbeat — no watcher running (optional; start with: cognirepo watch .)")
        else:
            _pid = _hb.get("pid", -1) if _hb else -1
            if not _is_alive(_pid):
                # Stale heartbeat file from a previous run — clean it up silently
                try:
                    from interface.cli.daemon import _heartbeat_file  # pylint: disable=import-outside-toplevel
                    _heartbeat_file().unlink(missing_ok=True)
                except Exception:  # pylint: disable=broad-except
                    pass
                _ok("Daemon heartbeat — no watcher running (optional; start with: cognirepo watch .)")
            elif _hb_age < 60:
                _ok(f"Daemon heartbeat — OK (last beat: {_hb_age:.0f}s ago, PID {_pid})")
            elif _hb_age < 120:
                _ok(f"Daemon heartbeat — slow ({_hb_age:.0f}s since last beat)")
            else:
                _warn(f"Daemon heartbeat — slow ({_hb_age:.0f}s since last beat)")
    except Exception as exc:  # pylint: disable=broad-except
        _ok(f"Daemon heartbeat — skipped ({exc})")

    # ── Check 9: Circuit breaker ──────────────────────────────────────────────
    try:
        from data.memory.circuit_breaker import get_breaker  # pylint: disable=import-outside-toplevel
        import psutil  # pylint: disable=import-outside-toplevel
        _cb = get_breaker()
        _rss_mb = psutil.Process().memory_info().rss / 1024 / 1024
        # Probe-based CB: get limit from first RSSProbe if present
        _limit_mb = None
        for _probe in getattr(_cb, "_probes", []):
            _limit_mb = getattr(_probe, "_limit_mb", None) or getattr(_probe, "limit_mb", None)
            if _limit_mb:
                break
        if _limit_mb:
            _ok(f"Circuit breaker — {_cb.state} (RSS: {_rss_mb:.0f} MB / {_limit_mb:.0f} MB limit)")
        else:
            _ok(f"Circuit breaker — {_cb.state} (RSS: {_rss_mb:.0f} MB)")
    except Exception:  # pylint: disable=broad-except
        _ok("Circuit breaker — OK")

    # ── Check 10: BM25 backend (always shown) ────────────────────────────────
    try:
        from core._bm25 import BACKEND  # pylint: disable=import-outside-toplevel
        _ok(f"BM25 backend — {BACKEND}")
    except Exception as exc:  # pylint: disable=broad-except
        _fail(f"BM25 backend — {exc}")
        issues += 1

    # ── Check 11: Venv pollution in index ────────────────────────────────────
    _ast_path_check = get_path("index/ast_index.json")
    if os.path.exists(_ast_path_check):
        try:
            with open(_ast_path_check, encoding="utf-8") as _af2:
                _ast_check = json.load(_af2)
            _polluted = [
                f for f in _ast_check.get("files", {})
                if any(s in f for s in ("/venv/", "/.venv/", "/node_modules/", "/site-packages/"))
            ]
            if _polluted:
                _warn(
                    f"Index pollution — {len(_polluted)} venv/node_modules path(s) in AST index",
                    "Run: rm -rf .cognirepo/index/ && cognirepo index-repo .",
                )
            else:
                _ok("Index pollution — none (no venv/node_modules paths)")
        except Exception:  # pylint: disable=broad-except
            pass

    # ── Check 12: Required packages importable ────────────────────────────────
    for _pkg_name, _pkg_install in [
        ("filelock", "pip install filelock"),
        ("tiktoken", "pip install tiktoken"),
    ]:
        try:
            __import__(_pkg_name)
            _ok(f"Package — {_pkg_name} importable")
        except ImportError:
            _fail(f"Package — {_pkg_name} not installed", _pkg_install)
            issues += 1

    # ── Check 13: fastembed importable ───────────────────────────────────────
    try:
        import fastembed as _fe  # pylint: disable=import-outside-toplevel
        _fe_ver = getattr(_fe, "__version__", "unknown")
        _ok(f"fastembed — v{_fe_ver} importable")
        # Check 13b (#501): is the model itself cached? Looks at the disk only, never downloads.
        from data.memory.embeddings import (  # pylint: disable=import-outside-toplevel
            EMBED_MODEL_NAME, embedding_cache_dir, find_cached_model,
        )
        _model_path = find_cached_model()
        if _model_path:
            _ok(f"Embedding model — {EMBED_MODEL_NAME} cached in {embedding_cache_dir()}")
        else:
            _warn(
                f"Embedding model — {EMBED_MODEL_NAME} not cached in {embedding_cache_dir()}",
                "It is downloaded (~90 MB) on first use. Offline, set FASTEMBED_CACHE_PATH "
                "to a directory that already holds it.",
            )
    except ImportError:
        _fail(
            "fastembed — not installed",
            "Run: pip install fastembed",
        )
        issues += 1

    # ── Check 14: MCP tool schemas valid ─────────────────────────────────────
    try:
        from interface.server import mcp_server as _mcp_mod  # pylint: disable=import-outside-toplevel
        _required_tools = [
            "store_memory", "retrieve_memory", "record_decision",
            "context_pack", "semantic_search_code", "search_token",
            "lookup_symbol", "who_calls", "subgraph", "dependency_graph", "graph_stats",
            "episodic_search", "log_episode",
            "architecture_overview", "explain_change",
            "get_session_brief", "get_last_context", "get_session_history",
            "cross_repo_search", "org_dependencies", "cross_repo_traverse",
            "org_wide_search", "org_search", "list_org_context", "link_repos",
            "search_docs",
            "get_user_profile", "record_error", "get_error_patterns",
            "record_user_preference", "supersede_learning", "get_agent_bootstrap",
            "find_symbol_path", "get_service_endpoints",
            "generate_insights", "check_precedent",
        ]
        _registered = getattr(_mcp_mod, "_REGISTERED_TOOLS", None)
        if _registered is not None:
            _missing_tools = [t for t in _required_tools if t not in _registered]
            if _missing_tools:
                _warn(
                    f"MCP tools — {len(_missing_tools)} expected tool(s) not registered: "
                    f"{', '.join(_missing_tools)}",
                )
            else:
                _ok(f"MCP tools — all {len(_registered)} tools registered")
        else:
            _ok("MCP tools — server module importable (tool list not exposed)")
    except Exception as exc:  # pylint: disable=broad-except
        _warn(f"MCP tools — could not verify schemas ({exc})")

    # ── Check 15: summaries.json exists (prime_session / architecture_overview) ─
    from core.config.paths import get_path as _get_path  # pylint: disable=import-outside-toplevel,redefined-outer-name
    _summaries_file = _get_path("index/summaries.json")
    if os.path.exists(_summaries_file):
        _ok(f"summaries.json — found")
    else:
        _warn(
            "summaries.json missing — architecture_overview / prime_session will return empty. "
            "Run: cognirepo index-repo ."
        )

    # ── Check 16: behaviour hook script exists at expected path ─────────────
    _bh_path_ok = False
    try:
        _settings_path = ".claude/settings.json"
        if os.path.exists(_settings_path):
            with open(_settings_path, encoding="utf-8") as _sf:
                _settings_data = json.load(_sf)
            _hooks = _settings_data.get("hooks", {})
            for _hook_events in _hooks.values():
                for _hook_entry in (_hook_events if isinstance(_hook_events, list) else []):
                    _cmd = _hook_entry.get("command", "") if isinstance(_hook_entry, dict) else ""
                    if "behaviour_hook.py" in _cmd:
                        # Extract the path from the command string
                        _parts = _cmd.split()
                        for _part in _parts:
                            if _part.endswith("behaviour_hook.py"):
                                if os.path.exists(_part):
                                    _ok(f"Behaviour hook — script found at {_part}")
                                else:
                                    _warn(
                                        f"Behaviour hook — script NOT found: {_part}",
                                        "Re-run: cognirepo setup",
                                    )
                                _bh_path_ok = True
                                break
        if not _bh_path_ok and verbose:
            print("  ○  Behaviour hook — not configured (run: cognirepo setup)")
    except Exception as _exc:  # pylint: disable=broad-except
        logger.debug("doctor: behaviour hook check failed: %s", _exc)

    # ── Check 17: org member repos have valid indexes ────────────────────────
    try:
        from data.graph.org_graph import get_org_graph as _get_og  # pylint: disable=import-outside-toplevel
        from core.config.paths import get_cognirepo_dir_for_repo as _gcdr  # pylint: disable=import-outside-toplevel
        _og2 = _get_og()
        _org_repos = _og2.list_repos() if _og2 else []
        _current_repo = os.path.realpath(os.getcwd())
        for _org_repo in _org_repos:
            if os.path.realpath(_org_repo) == _current_repo:
                continue
            _cog_dir = _gcdr(_org_repo)
            _ast_idx = os.path.join(_cog_dir, "index", "ast_index.json")
            _repo_label = os.path.basename(_org_repo)
            if not os.path.exists(_ast_idx):
                _warn(
                    f"Org member '{_repo_label}' — index not found at {_cog_dir}",
                    f"Run: cd {_org_repo} && cognirepo index-repo .",
                )
            elif verbose:
                _ok(f"Org member '{_repo_label}' — index found")
    except Exception as _exc:  # pylint: disable=broad-except
        logger.debug("doctor: org member check failed: %s", _exc)

    # ── Check 18: AST index JSON validity ────────────────────────────────────
    # A truncated/corrupt ast_index.json (observed on large monorepos before
    # writes were made atomic) breaks summarize and degrades retrieval.
    try:
        _ast_check_path = get_path("index/ast_index.json")
        if os.path.exists(_ast_check_path):
            try:
                with open(_ast_check_path, encoding="utf-8") as _af:
                    json.load(_af)
                if verbose:
                    _ok("AST index — valid JSON")
            except (json.JSONDecodeError, UnicodeDecodeError):
                _fail(
                    "AST index — ast_index.json is corrupt",
                    "Run: cognirepo index-repo . (the corrupt file will be replaced)",
                )
                issues += 1
    except Exception as _exc:  # pylint: disable=broad-except
        logger.debug("doctor: AST validity check failed: %s", _exc)

    # ── Check 19: doc index populated ────────────────────────────────────────
    try:
        _md_present = any(
            f.endswith((".md", ".rst"))
            for f in os.listdir(".")
            if os.path.isfile(f)
        )
        # Prefer DocIngester's backend-agnostic receipt. Counting rows in
        # memory/semantic_metadata.json only works for the local FAISS backend;
        # with vector_backend="chroma" (the `cognirepo init` default) the chunks
        # live in ChromaDB and that file stays "[]", so this check reported 0
        # doc chunks on every chroma project no matter how often you reindexed.
        # See COGNIREPO-D-F.
        _doc_chunks = 0
        _receipt_p = get_path("index/doc_ingest.json")
        if os.path.exists(_receipt_p):
            try:
                with open(_receipt_p, encoding="utf-8") as _rf:
                    _doc_chunks = int(json.load(_rf).get("chunks", 0))
            except Exception:  # pylint: disable=broad-except
                _doc_chunks = 0
        if _doc_chunks == 0:
            # Fallback for indexes built before the receipt existed.
            _meta_p = get_path("memory/semantic_metadata.json")
            if os.path.exists(_meta_p):
                try:
                    with open(_meta_p, encoding="utf-8") as _mf:
                        _doc_chunks = sum(
                            1 for _e in json.load(_mf)
                            if str(_e.get("source", "")).endswith((".md", ".rst"))
                            or _e.get("source") in ("doc", "init_doc")
                        )
                except Exception:  # pylint: disable=broad-except
                    _doc_chunks = -1  # encrypted or unreadable — skip silently
        if _md_present and _doc_chunks == 0:
            _warn(
                "Doc search — repo has docs but no doc chunks are indexed",
                "Run: cognirepo index-repo . (triggers DocIngester)",
            )
        elif verbose and _doc_chunks > 0:
            _ok(f"Doc search — {_doc_chunks} doc chunk(s) indexed")
    except Exception as _exc:  # pylint: disable=broad-except
        logger.debug("doctor: doc index check failed: %s", _exc)

    # ── Check 20: org CALLS_API wiring present for registered children ──────
    try:
        from data.graph.org_graph import get_org_graph as _get_og3  # pylint: disable=import-outside-toplevel
        _og3 = _get_og3()
        _children3 = _og3.get_children(os.path.abspath(".")) if _og3 else []
        if _children3:
            _calls_api_edges = sum(
                1 for _c in _children3
                for _, _nb, _ed in _og3.G.out_edges(_c, data=True)
                if _ed.get("kind") == "CALLS_API"
            )
            if _calls_api_edges == 0:
                _warn(
                    f"Org graph — {len(_children3)} child service(s) registered but "
                    "no CALLS_API edges wired",
                    "Run: cognirepo org rewire (after indexing each child)",
                )
            elif verbose:
                _ok(f"Org graph — {_calls_api_edges} CALLS_API edge(s) across children")
    except Exception as _exc:  # pylint: disable=broad-except
        logger.debug("doctor: org CALLS_API check failed: %s", _exc)

    # ── Check 21: quarantined knowledge-graph files ──────────────────────────
    # A graph.pkl the loader could not read is set aside as graph.pkl.corrupt-<unix_ts> instead of
    # being overwritten. They are NOT all corrupt (COGNIREPO-118): pre-#97 code quarantined intact
    # encrypted graphs whenever keyring was missing. Inspect each with the current key and say which
    # can be restored, which are merely locked, and which are really corrupt.
    try:
        from data.graph import quarantine as _gq  # pylint: disable=import-outside-toplevel
        from data.graph import backend as _gb2  # pylint: disable=import-outside-toplevel
        # graph.pkl quarantines concern the pickle backend only; the SQLite graph has its own .corrupt-* handling
        _items = _gq.list_quarantined() if _gb2.resolve().backend == _gb2.NETWORKX else []
        if _items:
            _rec = [q for q in _items if q.status == "recoverable"]
            _locked = [q for q in _items if q.status == "locked"]
            _bad = [q for q in _items if q.status == "corrupt"]
            _live_path = get_path("graph/graph.pkl")
            # a readable graph.pkl means the quarantines are history, not a loss: restoring an older
            # (possibly much larger, different-era) graph over a current one is the user's call
            _live = os.path.exists(_live_path) and _gq.inspect(_live_path).status == "recoverable"

            def _names(qs):
                shown = ", ".join(q.name for q in qs[:5])
                return shown + (f" (+{len(qs) - 5} more)" if len(qs) > 5 else "")

            if _rec and not _live:
                _best = _gq.best_candidate(_items)
                _warn(
                    f"Knowledge graph — graph.pkl is missing or unreadable, and {len(_rec)} quarantined "
                    f"file(s) hold a RECOVERABLE graph (best: {_best.name}, {_best.nodes} nodes): "
                    f"{_names(_rec)}",
                    "Restore it: cognirepo graph restore --apply",
                )
            elif _rec and verbose:
                _ok(f"Knowledge graph — graph.pkl is healthy; {len(_rec)} older recoverable quarantine(s) "
                    f"kept ({_names(_rec)}). `cognirepo graph restore` lists them.")
            if _locked:
                _warn(
                    f"Knowledge graph — {len(_locked)} quarantined file(s) are encrypted and cannot be "
                    f"read by this interpreter (not corrupt; do not delete): {_names(_locked)}",
                    "Install the security extras here (pipx inject cognirepo keyring cryptography), "
                    "then re-run doctor",
                )
            if _bad:
                _warn(
                    f"Knowledge graph — {len(_bad)} quarantined file(s) are genuinely unreadable: "
                    f"{_names(_bad)}",
                    f"Remove the old ones: cognirepo graph prune-quarantine --apply "
                    f"(keeps the last {_gq.DEFAULT_RETENTION_DAYS} days)",
                )
        elif verbose:
            _ok("Knowledge graph — no quarantined files")
    except Exception as _exc:  # pylint: disable=broad-except
        logger.debug("doctor: graph quarantine check failed: %s", _exc)

    # ── Deleted files hidden but never purged (COGNIREPO-169) ─────────────────
    try:
        from intelligence.indexer import tombstones as _tomb  # pylint: disable=import-outside-toplevel
        _stuck = _tomb.expired(grace=max(_tomb.grace_secs() * 5, 300))
        if _stuck:
            _warn(
                f"Index — {len(_stuck)} deleted file(s) are hidden but were never purged "
                f"({', '.join(_stuck[:3])}); the purge runs on the next hook, watcher flush or index-repo",
                "Run: cognirepo index-repo --changed-only",
            )
        elif verbose:
            _ok("Index — no deleted files awaiting purge")
    except Exception as _exc:  # pylint: disable=broad-except
        logger.debug("doctor: tombstone check failed: %s", _exc)

    # ── Check 22: encryption enabled but keyring/cryptography missing ────────
    # Hooks and MCP servers may run under a different interpreter (e.g. a pipx
    # venv) than the one that wrote the encrypted store. Without these two
    # packages every encrypted store is unreadable there (COGNIREPO-97).
    try:
        from core.security import get_storage_config  # pylint: disable=import-outside-toplevel
        if get_storage_config()[0]:
            _missing_sec = []
            for _pkg in ("cryptography", "keyring"):
                try:
                    importlib.import_module(_pkg)
                except ImportError:
                    _missing_sec.append(_pkg)
            if _missing_sec:
                _fail(
                    f"Encryption is on but {', '.join(_missing_sec)} not importable "
                    f"in {sys.executable}",
                    "Run: pipx inject cognirepo keyring cryptography  "
                    "(or: pip install 'cognirepo[security]')",
                )
                issues += 1
            elif verbose:
                _ok("Encryption — keyring + cryptography available")
            from core.security.coverage import unencrypted_stores  # pylint: disable=import-outside-toplevel
            _gaps = sorted(unencrypted_stores())
            _warn(
                f"Encryption does not cover {len(_gaps)} stores: " + ", ".join(_gaps[:4])
                + (", …" if len(_gaps) > 4 else ""),
                "The default Chroma memory store is among them — use disk encryption for it. "
                "Full table: SECURITY.md#encryption-at-rest",
            )
    except Exception as _exc:  # pylint: disable=broad-except
        logger.debug("doctor: encryption deps check failed: %s", _exc)

    # ── Check 22a: stale cognirepo processes (COGNIREPO-119) ─────────────────
    # Watchers/indexers whose directory was deleted, or one-shot commands running for hours, hold
    # memory for days without anyone noticing (80 `init` processes, ~3 GB, were found this way).
    try:
        from interface.cli import proc_scan as _ps  # pylint: disable=import-outside-toplevel
        _stale = _ps.find_stale(_ps.scan())
        if _stale:
            _msg, _hint = _ps.describe(_stale)
            _warn(_msg, _hint)
    except Exception as _exc:  # pylint: disable=broad-except
        logger.debug("doctor: stale process scan failed: %s", _exc)

    # ── Check 22b: the `cognirepo` on PATH (COGNIREPO-124) ───────────────────
    # Check 22 above inspects the interpreter RUNNING doctor. Hooks, MCP clients and cron run
    # the `cognirepo` found on PATH — often a pipx venv — which can lack keyring/cryptography,
    # have no usable keyring backend, or be a stale snapshot of an older working tree.
    try:
        from core.security import get_storage_config as _gsc  # pylint: disable=import-outside-toplevel
        from interface.cli import install_probe as _ip  # pylint: disable=import-outside-toplevel
        from pathlib import Path as _P  # pylint: disable=import-outside-toplevel
        _encrypt_on = bool(_gsc()[0])
        _ours_main = os.path.abspath(__file__)
        _root = _P(__file__).resolve().parent.parent.parent
        _src_root = str(_root) if (_root / "pyproject.toml").exists() else None
        _cli_py = _ip.resolve_cli_interpreter()
        _targets: list[tuple[str, str, bool, bool]] = []   # (label, python, check_modules, check_stale)
        if _encrypt_on:
            _targets.append(("this interpreter", sys.executable, False, False))
        if _cli_py and not _ip.same_interpreter(_cli_py, sys.executable):
            _targets.append(("`cognirepo` on PATH", _cli_py, True, True))
        elif _cli_py is None and verbose:
            print("  ○  PATH cognirepo — not found or not a script; interpreter unknown")
        for _label, _py, _mods, _stale in _targets:
            _probe = _ip.probe_interpreter(_py)
            for _f in _ip.diagnose(
                _probe, label=_label, python=_py, encrypt=_encrypt_on, check_modules=_mods,
                ours_path=_ours_main, ours_sha=_ip.file_sha256(_ours_main), ours_version=_ver,
                source_root=_src_root, check_stale=_stale,
            ):
                if _f.level == "fail":
                    _fail(_f.message, _f.hint)
                    issues += 1
                elif _f.level == "warn":
                    _warn(_f.message, _f.hint)
                elif verbose:
                    _ok(_f.message)
    except Exception as _exc:  # pylint: disable=broad-except
        logger.debug("doctor: PATH install check failed: %s", _exc)

    # ── Check 22c: the post-commit hook's last run (COGNIREPO-123) ───────────
    # The hook used to discard all output, so a broken install (e.g. a pipx venv without keyring)
    # failed every run silently for days. It now records each run; surface a failure here.
    try:
        from interface.cli import hook_status as _hs  # pylint: disable=import-outside-toplevel
        from core.config.paths import get_cognirepo_dir as _gcd, get_global_dir as _ggd  # pylint: disable=import-outside-toplevel
        _run = _hs.read_last_run(_gcd(), _ggd())
        if _run is not None:
            if _run.ok:
                if verbose:
                    _ok(f"Post-commit hook — {_run.describe()}")
            else:
                _warn(
                    f"Post-commit hook — {_run.describe()}",
                    f"Full output: {_run.log_path} — fix it, then run: cognirepo index-repo --changed-only",
                )
        _git_dir = _find_git_dir()
        if _git_dir is not None:
            for _ev in _HOOK_EVENTS:
                _hook_path = _git_dir / "hooks" / _ev
                if _hook_path.exists() and _hs.hook_is_outdated(
                        _hook_path.read_text(encoding="utf-8", errors="replace"),
                        _hook_block(_ev), _HOOK_SENTINEL_START):
                    _warn(
                        f"{_ev} hook — the installed block is outdated (older ones discarded "
                        "errors or missed newer languages)",
                        "Run: cognirepo install-hooks",
                    )
            _missing = [e for e in _HOOK_EVENTS
                        if not (_git_dir / "hooks" / e).exists()]
            if (_git_dir / "hooks" / "post-commit").exists() and _missing:
                _warn(
                    f"Git hooks — not installed: {', '.join(_missing)} (the index goes stale after "
                    "a branch switch, pull or rebase)",
                    "Run: cognirepo install-hooks",
                )
    except Exception as _exc:  # pylint: disable=broad-except
        logger.debug("doctor: post-commit hook check failed: %s", _exc)

    # ── Check 23: package importable from a neutral cwd ──────────────────────
    # A stale editable install (e.g. left over from the pre-restructure layout)
    # only resolves `interface`/`data`/`core` when cwd is the repo root, so
    # `cognirepo serve` launched by an MCP client dies at import (#100).
    try:
        import subprocess as _sp  # pylint: disable=import-outside-toplevel
        import tempfile as _tf  # pylint: disable=import-outside-toplevel
        _probe_code = (
            "import importlib.util, sys\n"
            "try:\n"
            "    ok = importlib.util.find_spec('interface.server.mcp_server') is not None\n"
            "except ImportError:\n"
            "    ok = False\n"
            "sys.exit(0 if ok else 1)\n"
        )
        _env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        with _tf.TemporaryDirectory() as _neutral:
            _r = _sp.run(
                [sys.executable, "-c", _probe_code],
                cwd=_neutral, env=_env, capture_output=True, timeout=30, check=False,
            )
        if _r.returncode != 0:
            _fail(
                "Install — interface.server.mcp_server is not importable outside the "
                "repo directory (stale editable install?); `cognirepo serve` will fail "
                "with CONNECTION_CLOSED",
                _reinstall_hint(),
            )
            issues += 1
        elif verbose:
            _ok("Install — MCP server module importable from a neutral directory")
    except Exception as _exc:  # pylint: disable=broad-except
        logger.debug("doctor: install importability check failed: %s", _exc)

    # ── Check 24: installed metadata version vs source tree ──────────────────
    try:
        from importlib.metadata import version as _meta_version  # pylint: disable=import-outside-toplevel
        _installed = _meta_version("cognirepo")
        if _installed != _ver and _ver != "0.0.0+unknown":
            _warn(
                f"Install — installed metadata says v{_installed} but the code is v{_ver}",
                _reinstall_hint(),
            )
        elif verbose:
            _ok(f"Install — metadata version matches ({_ver})")
    except Exception as _exc:  # pylint: disable=broad-except
        logger.debug("doctor: metadata version check failed: %s", _exc)

    # ── Check 25: private state readable by other users (#352) ───────────────
    try:
        from core.security.permissions import loose_private_paths  # pylint: disable=import-outside-toplevel
        _loose = loose_private_paths()
        if _loose:
            _shown = " ".join(shlex.quote(p) for p, _m, _w in _loose[:8])
            _warn(
                f"Permissions — {len(_loose)} private path(s) can be read by other users on this machine "
                f"(e.g. {os.path.basename(_loose[0][0])} is {oct(_loose[0][1])[2:]})",
                f"Run: chmod go-rwx {_shown}"
                + (" ..." if len(_loose) > 8 else "")
                + "  (CogniRepo also tightens each one the next time it writes it)",
            )
        elif verbose:
            _ok("Permissions — private state is user-only")
    except Exception as _exc:  # pylint: disable=broad-except
        logger.debug("doctor: permissions check failed: %s", _exc)

    # ── Check N: AI tool MCP configs (informational, not failures) ───────────
    _tool_checks = [
        ("Claude Code", ".claude/settings.json", "mcpServers"),
        ("Gemini CLI",  ".gemini/settings.json", "mcpServers"),
        ("Cursor",      ".cursor/mcp.json",       "mcpServers"),
        ("VS Code",     ".vscode/mcp.json",        "servers"),
    ]
    _any_tool_configured = False
    for _tool_name, _tool_path, _tool_key in _tool_checks:
        if os.path.exists(_tool_path):
            try:
                with open(_tool_path, encoding="utf-8") as _tf:
                    _tool_cfg = json.load(_tf)
                _entries = _tool_cfg.get(_tool_key, {})
                _cognirepo_entries = [k for k in _entries if "cognirepo" in k.lower()]
                if _cognirepo_entries:
                    _ok(f"{_tool_name} — configured ({', '.join(_cognirepo_entries)})")
                    _any_tool_configured = True
                else:
                    _ok(f"{_tool_name} — {_tool_path} exists but no cognirepo entry")
            except (json.JSONDecodeError, OSError):
                _ok(f"{_tool_name} — {_tool_path} exists (unreadable)")
        elif verbose:
            print(f"  ○  {_tool_name} — not configured (run: cognirepo init)")

    if not _any_tool_configured:
        # Informational only: CogniRepo is fully usable from the CLI without an agent, and a
        # missing config is not a fault in the install (#305 follow-up).
        _results.append({
            "status": "info",
            "message": "AI tools — no agent MCP config in this repo",
            "hint": "Optional: run cognirepo init and select your AI tools to wire one up",
        })
        if not as_json:
            print("  \u25cb  AI tools \u2014 no agent MCP config in this repo "
                  "(optional; run: cognirepo init to add one)")

    # ── Optional verbose extras ───────────────────────────────────────────────
    if verbose:
        print("\n  Optional components:")
        for _pkg, _label in [
            ("cryptography", "cryptography (encryption at rest)"),
            ("keyring", "keyring (OS keychain)"),
        ]:
            try:
                importlib.import_module(_pkg)
                print(f"  \u25cb  {_label}: installed")
            except ImportError:
                print(f"  \u25cb  {_label}: not installed (pip install cognirepo[security])")

    # ── Release-readiness checks (opt-in) ────────────────────────────────────
    if release_check:
        print("\n  Release checks:")
        try:
            from interface.cli.release_check import run_release_checks  # pylint: disable=import-outside-toplevel
            _rc_violations = run_release_checks()

            if _rc_violations is None:
                print("  ○  Docs — not applicable (run from a CogniRepo source checkout)")
            elif not _rc_violations:
                _ok("Docs — no legacy version refs or old tier names found")
            else:
                for _v in _rc_violations:
                    _fail(f"Release: {_v}")
                issues += len(_rc_violations)

        except Exception as _exc:  # pylint: disable=broad-except
            _fail(f"Release check failed to run: {_exc}")
            issues += 1

    # ── Summary ───────────────────────────────────────────────────────────────
    if as_json:
        print(json.dumps({
            "version": _ver, "errors": issues, "warnings": warnings, "checks": _results,
        }, indent=2))
    elif issues == 0 and warnings == 0:
        print("\n  All checks passed.")
    elif issues == 0:
        print(f"\n  {warnings} warning(s). No errors.")
    else:
        print(f"\n  {issues} error(s), {warnings} warning(s).")

    # Exit code contract: 0=healthy, 1=warnings only, 2=any error
    if issues > 0:
        return 2
    if warnings > 0:
        return 1
    return 0


def _doctor_repo_extensions(root: str, limit: int = 50000) -> "set[str]":
    """File extensions present in the repo at *root* (lower-case, with the dot).

    Tracked files from git when available (same source the indexer uses), else a bounded walk that
    prunes the usual dependency/VCS directories. Used by ``doctor`` to warn only about grammars the
    repo actually needs.
    """
    from intelligence.indexer.ast_indexer import _git_tracked_files  # pylint: disable=import-outside-toplevel
    paths = _git_tracked_files(root)
    if paths is None:
        paths = set()
        _prune = {".git", ".cognirepo", "node_modules", "venv", ".venv", "__pycache__", "dist", "build"}
        for _dp, _dn, _fn in os.walk(root):
            _dn[:] = [d for d in _dn if d not in _prune]
            paths.update(_fn)
            if len(paths) >= limit:
                break
    return {os.path.splitext(p)[1].lower() for p in paths if os.path.splitext(p)[1]}


def _cmd_status() -> None:
    """
    Show live retrieval signal weights, warm-up progress, and index age.
    P1-A: Cold-start transparency — users know immediately what is/isn't working.
    """
    print("\n  CogniRepo Status\n  " + "─" * 40)
    try:
        from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
        from data.graph.behaviour_tracker import BehaviourTracker  # pylint: disable=import-outside-toplevel
        from intelligence.retrieval.hybrid import _load_weights  # pylint: disable=import-outside-toplevel
        from interface.tools.store_memory import store_memory  # pylint: disable=import-outside-toplevel

        weights = _load_weights()
        kg = KnowledgeGraph()
        bt = BehaviourTracker(kg, store_fn=store_memory)

        g_nodes = kg.node_count()
        g_edges = kg.edge_count()
        b_count = len(bt.data.get("symbol_weights", {}))

        # Index age
        try:
            with open(get_path("index/ast_index.json"), encoding="utf-8") as f:
                idx = json.load(f)
            indexed_at = idx.get("indexed_at", "unknown")
            symbol_count = idx.get("total_symbols", 0)
            file_count = len(idx.get("files", {}))
        except (OSError, json.JSONDecodeError):
            indexed_at = "not indexed"
            symbol_count = 0
            file_count = 0

        # Signal weights
        print(f"  Retrieval weights:")
        print(f"    vector     : {weights.get('vector', 0.5):.2f}  (always active)")
        g_label = f"{weights.get('graph', 0.3):.2f}  ({'warm' if g_nodes > 10 else 'COLD — run cognirepo index-repo .'})"
        b_label = f"{weights.get('behaviour', 0.2):.2f}  ({'warm' if b_count > 50 else f'calibrating ({b_count}/50 queries)'})"
        print(f"    graph      : {g_label}")
        print(f"    behaviour  : {b_label}")

        # Index health
        print(f"\n  Index health:")
        print(f"    symbols    : {symbol_count} across {file_count} files")
        print(f"    graph      : {g_nodes:,} nodes · {g_edges:,} edges")
        print(f"    last indexed: {indexed_at}")

        # Tier 2 progress
        try:
            _t2_path = get_path("index/pending_tier2.json")
            _t2_prog_path = get_path("index/tier2_progress.json")
            if os.path.exists(_t2_path):
                with open(_t2_path, encoding="utf-8") as _t2f:
                    _t2_data = json.load(_t2f)
                _t2_remaining = len(_t2_data.get("files", []))
                _t2_total = _t2_data.get("total_queued", _t2_remaining)
                _t2_done = _t2_total - _t2_remaining
                print(f"\n  Tier 2 background indexing:")
                print(f"    queued   : {_t2_total:,} files total")
                print(f"    indexed  : {_t2_done:,} ({100*_t2_done//_t2_total if _t2_total else 0}%)")
                print(f"    remaining: {_t2_remaining:,}")
                if os.path.exists(_t2_prog_path):
                    with open(_t2_prog_path, encoding="utf-8") as _tpf:
                        _tp = json.load(_tpf)
                    _eta = _tp.get("eta_seconds")
                    if _eta:
                        _eta_min = int(_eta // 60)
                        print(f"    ETA      : ~{_eta_min} min")
                if _t2_remaining > 0:
                    print("    Run: cognirepo index-repo . --tier 2  (to run Tier 2 manually)")
        except Exception:  # pylint: disable=broad-except
            pass

        # Cold-start guidance
        if g_nodes <= 10:
            print("\n  Currently running: pure vector search (graph cold)")
            print("  Fix: cognirepo index-repo .  (rebuilds graph nodes from codebase)")
        elif b_count < 50:
            print(f"\n  Behaviour warm-up: {b_count}/50 queries needed")
        else:
            print("\n  Status: fully warm (all signals active)")

        # ── memory health ─────────────────────────────────────────────────────
        print("\n  Memory health:")
        try:
            from data.memory.episodic_memory import _load as _ep_load, _get_max_events  # pylint: disable=import-outside-toplevel
            ep_data    = _ep_load()
            ep_count   = len(ep_data)
            ep_cap     = _get_max_events()
            cap_pct    = ep_count / ep_cap * 100 if ep_cap > 0 else 0
            cap_label  = ""
            if cap_pct >= 80:
                cap_label = f"  ⚠  {cap_pct:.0f}% of cap ({ep_cap:,}) — rotation imminent"
            elif cap_pct >= 50:
                cap_label = f"  ({cap_pct:.0f}% of cap)"
            print(f"    episodic events : {ep_count:,}{cap_label}")
            archive_path = get_path("memory/episodic_archive.json")
            if os.path.exists(archive_path):
                arch_kb = os.path.getsize(archive_path) / 1024
                print(f"    episodic archive: {arch_kb:.1f} KB")
        except Exception:  # pylint: disable=broad-except
            print("    episodic events : (unavailable)")

        try:
            sem_meta = get_path("memory/semantic_metadata.json")
            if os.path.exists(sem_meta):
                with open(sem_meta, "rb") as _smf:
                    _sm_raw = _smf.read()
                try:
                    _cfg_path2 = get_path("config.json")
                    with open(_cfg_path2, encoding="utf-8") as _cfg2f:
                        _cfg2 = json.load(_cfg2f)
                    if _cfg2.get("storage", {}).get("encrypt") or _sm_raw.startswith(b"gAAAA"):
                        from core.security.encryption import get_or_create_key, decrypt_bytes  # pylint: disable=import-outside-toplevel
                        _project_id = _cfg2.get("project_id", "")
                        _sm_raw = decrypt_bytes(_sm_raw, get_or_create_key(_project_id))
                except Exception:  # pylint: disable=broad-except
                    pass  # not encrypted or key unavailable — try raw
                _sm_data = json.loads(_sm_raw)
                sm_count = len(_sm_data)
                sm_kb    = os.path.getsize(sem_meta) / 1024
                print(f"    semantic memories: {sm_count:,} entries ({sm_kb:.1f} KB)")
            else:
                print("    semantic memories: 0 (not yet stored)")
        except Exception:  # pylint: disable=broad-except
            print("    semantic memories: (unavailable)")

    except Exception as exc:  # pylint: disable=broad-except
        print(f"  Error reading status: {exc}")
    print()


def _cmd_index_progress(interval: float = 1.0, once: bool = False) -> None:
    """
    Live terminal view of background indexing progress.

    Polls .cognirepo/bg_tasks/*.json (active background tasks) and
    index/pending_tier2.json (tier-2 queue) every `interval` seconds,
    refreshing the display in an ANSI-capable terminal. Ctrl-C exits cleanly.
    """
    import time  # pylint: disable=import-outside-toplevel
    from pathlib import Path  # pylint: disable=import-outside-toplevel

    try:
        from core.config.paths import get_path  # pylint: disable=import-outside-toplevel
        bg_dir = Path(get_path("bg_tasks"))
        t2_path = Path(get_path("index/pending_tier2.json"))
        t2_prog = Path(get_path("index/tier2_progress.json"))
    except Exception as exc:  # pylint: disable=broad-except
        print(f"  index-progress: could not resolve .cognirepo paths — {exc}")
        return

    use_ansi = _stdout_supports_ansi()

    def ansi(sequence: str) -> str:
        return sequence if use_ansi else ""

    _CLEAR = ansi("\033[2J\033[H")  # clear screen + cursor home
    _BOLD  = ansi("\033[1m")
    _RST   = ansi("\033[0m")
    _GRN   = ansi("\033[32m")
    _YLW   = ansi("\033[33m")
    _CYN   = ansi("\033[36m")
    _DIM   = ansi("\033[2m")

    def _bar(pct: float, width: int = 30) -> str:
        filled = int(pct / 100 * width)
        return f"[{_GRN}{'█' * filled}{_RST}{'░' * (width - filled)}]"

    def _eta_str(current: int, total: int, started_at: str) -> str:
        try:
            elapsed = time.time() - time.mktime(
                time.strptime(started_at, "%Y-%m-%dT%H:%M:%SZ")
            )
            if current <= 0 or elapsed <= 0:
                return ""
            rate = current / elapsed
            remaining = (total - current) / rate
            m, s = divmod(int(remaining), 60)
            return f"~{m}m {s:02d}s" if m else f"~{s}s"
        except Exception:  # pylint: disable=broad-except
            return ""

    def _render() -> tuple[str, bool]:
        """Return (rendered_string, any_active)."""
        lines: list[str] = []
        lines.append(f"{_BOLD}  CogniRepo — Index Progress{_RST}  {_DIM}(Ctrl-C to exit){_RST}")
        lines.append("  " + "─" * 52)

        any_active = False

        # ── Active background tasks ──────────────────────────────────────────
        tasks: list[dict] = []
        if bg_dir.exists():
            for p in sorted(bg_dir.glob("*.json")):
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    data["_path"] = str(p)
                    tasks.append(data)
                except Exception:  # pylint: disable=broad-except
                    pass

        if tasks:
            lines.append(f"\n  {_BOLD}Active tasks:{_RST}")
            for t in tasks:
                name    = t.get("name", t.get("task_id", "unknown"))
                total   = t.get("total", 1) or 1
                current = t.get("current", 0)
                status  = t.get("status", "running")
                started = t.get("started_at", "")
                pct     = current / total * 100

                if status == "done":
                    lines.append(f"    {_GRN}✓{_RST}  {name}  {_DIM}complete{_RST}")
                else:
                    any_active = True
                    eta = _eta_str(current, total, started)
                    eta_str = f"  {_CYN}{eta}{_RST}" if eta else ""
                    lines.append(
                        f"    {_bar(pct)}  {pct:5.1f}%  {name}"
                    )
                    lines.append(
                        f"         {current:,} / {total:,}{eta_str}"
                        + (f"  {_DIM}{t.get('message','')}{_RST}" if t.get("message") else "")
                    )
        else:
            lines.append(f"  {_DIM}No active background tasks.{_RST}")

        # ── Tier-2 queue ─────────────────────────────────────────────────────
        lines.append(f"\n  {_BOLD}Tier-2 FAISS embedding queue:{_RST}")
        if t2_path.exists():
            try:
                t2_data     = json.loads(t2_path.read_text(encoding="utf-8"))
                t2_files    = t2_data.get("files", [])
                t2_remaining = len(t2_files)
                t2_total    = t2_data.get("total_queued", t2_remaining)
                t2_done     = t2_total - t2_remaining
                pct         = t2_done / t2_total * 100 if t2_total else 100.0

                lines.append(f"    {_bar(pct)}  {pct:5.1f}%")
                lines.append(f"    {t2_done:,} / {t2_total:,} files embedded")

                embed_pending = t2_data.get("embed_pending", False)
                if t2_remaining > 0 or embed_pending:
                    any_active = True
                    # ETA from progress file
                    if t2_prog.exists():
                        try:
                            tp = json.loads(t2_prog.read_text(encoding="utf-8"))
                            eta_s = tp.get("eta_seconds")
                            if eta_s:
                                m, s = divmod(int(eta_s), 60)
                                h, m = divmod(m, 60)
                                eta_label = (f"{h}h {m:02d}m" if h else f"{m}m {s:02d}s") if m else f"{s}s"
                                lines.append(f"    ETA: {_CYN}{eta_label}{_RST}")
                        except Exception:  # pylint: disable=broad-except
                            pass
                    if t2_remaining > 0:
                        lines.append(
                            f"    {_YLW}⚠  {t2_remaining:,} files pending —"
                            f" run: cognirepo index-repo . --tier 2{_RST}"
                        )
                    else:
                        lines.append(
                            f"    {_YLW}⚠  FAISS embeddings deferred —"
                            f" run: cognirepo index-repo . --tier 2{_RST}"
                        )
                else:
                    lines.append(f"    {_GRN}✓  All files embedded.{_RST}")
            except Exception:  # pylint: disable=broad-except
                lines.append(f"    {_DIM}(could not parse pending_tier2.json){_RST}")
        else:
            lines.append(f"    {_GRN}✓  No pending Tier-2 work.{_RST}")

        lines.append("")
        return "\n".join(lines), any_active

    try:
        while True:
            rendered, any_active = _render()
            print(_CLEAR + rendered)

            if once or not any_active:
                if not any_active:
                    print("  All indexing complete.\n")
                break
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\n  Stopped.\n")


def _cmd_setup(no_index: bool = False, targets: list | None = None) -> None:
    """
    One-command onboarding: runs the wizard directly (no subprocess) so that
    ServiceCandidate objects and wizard config can flow into init_project() and
    _auto_setup_child_repos() without serialization.
    """
    from interface.cli.wizard import run_wizard  # pylint: disable=import-outside-toplevel
    from interface.cli.init_project import init_project, _auto_setup_child_repos  # pylint: disable=import-outside-toplevel

    parent_path = os.path.abspath(os.getcwd())

    # ── 1. Run wizard (loops until confirmed) ────────────────────────────────
    wizard_cfg: dict | None = None
    try:
        while wizard_cfg is None:
            wizard_cfg = run_wizard()
    except KeyboardInterrupt:
        # Ctrl-C is a cancel, not an answer (#276). The wizard only asks: init_project() below is what writes,
        # so nothing in this repo has been touched yet.
        print("\n  Setup cancelled. Nothing was changed in this repo.")
        sys.exit(130)

    if targets is not None:
        wizard_cfg["mcp_targets"] = targets

    child_repos       = wizard_cfg.pop("child_repos", [])
    rejected_repos    = wizard_cfg.pop("rejected_repos", [])
    orchestrator_mode = wizard_cfg.pop("orchestrator_mode", False)

    # ── 2. Init + index parent repo ──────────────────────────────────────────
    try:
        summary, kg, indexer = init_project(
            interactive=False,
            non_interactive=True,
            no_index=no_index,  # orchestrators index their own source (docker-compose, docs, etc.)
            project_name=wizard_cfg.get("project_name", os.path.basename(parent_path)),
            org=wizard_cfg.get("org"),
            project=wizard_cfg.get("project"),
            encrypt=wizard_cfg.get("encrypt"),  # None = not asked, so a re-run keeps the saved value (#280)
            # vector_backend is not asked either: a new repo gets chroma, an existing one keeps its own
            mcp_targets=wizard_cfg.get("mcp_targets", []),
            autosave_context=wizard_cfg.get("autosave_context"),
            behaviour_tracking=wizard_cfg.get("behaviour_tracking"),
            tier=wizard_cfg.get("tier"),
        )
    except KeyboardInterrupt:
        print("\n  Setup cancelled.")
        sys.exit(130)
    except Exception as exc:  # pylint: disable=broad-except
        print(f"  ✗ init failed: {exc}")
        sys.exit(1)

    # ── 2b. No changelog file or git tags found — offer to seed release notes ──
    if sys.stdin.isatty():
        try:
            from intelligence.indexer.doc_ingester import DocIngester  # pylint: disable=import-outside-toplevel
            if not DocIngester(parent_path).has_changelog_source():
                print("\n  No CHANGELOG file or git release tags found.")
                _notes = input(
                    "  Paste release notes to seed context (optional, Enter to skip): "
                ).strip()
                if _notes:
                    from data.memory.learning_store import ProjectLearningStore  # pylint: disable=import-outside-toplevel
                    ProjectLearningStore().store_learning(
                        learning_type="documentation",
                        text=_notes[:2000],
                        context_summary="from user-provided release notes",
                        tags=["auto-seeded", "changelog"],
                    )
                    print("  ✓  Release notes stored.")
        except Exception:  # pylint: disable=broad-except
            pass  # non-fatal — changelog seeding is best-effort

    # ── 3. Orchestrator: doc-seed parent (no AST index of source) ────────────
    if orchestrator_mode:
        from interface.cli.init_project import _seed_learnings_from_docs  # pylint: disable=import-outside-toplevel
        try:
            from intelligence.indexer.doc_ingester import run_ingest_subprocess  # pylint: disable=import-outside-toplevel
            run_ingest_subprocess(parent_path)
        except Exception:  # pylint: disable=broad-except
            pass
        _seed_learnings_from_docs(parent_path)

        # Register parent in org graph as hub
        try:
            from data.graph.org_graph import get_org_graph  # pylint: disable=import-outside-toplevel
            og = get_org_graph()
            og.add_repo(parent_path, metadata={"role": "orchestrator"})
            og.save()
        except Exception:  # pylint: disable=broad-except
            pass

    # ── 4. Auto-setup child repos ─────────────────────────────────────────────
    if child_repos:
        _auto_setup_child_repos(
            children           = child_repos,
            parent_path        = parent_path,
            org                = wizard_cfg.get("org"),
            encrypt            = wizard_cfg.get("encrypt", False),
            mcp_targets        = wizard_cfg.get("mcp_targets", []),
            autosave_context   = wizard_cfg.get("autosave_context", True),
            behaviour_tracking = wizard_cfg.get("behaviour_tracking", False),
            parent_name        = wizard_cfg.get("project_name", os.path.basename(parent_path)),
            rejected           = rejected_repos,
        )

    # ── 5. Write Claude Code behaviour hooks ─────────────────────────────────
    _claude_dir = os.path.join(parent_path, ".claude")
    if os.path.isdir(_claude_dir):
        try:
            _write_claude_hooks(_claude_dir, parent_path)
            print("  ✓  Behaviour hooks wired (.claude/settings.json)")
        except Exception as _hook_exc:  # pylint: disable=broad-except
            print(f"  ⚠  Behaviour hooks skipped: {_hook_exc}")

    # ── 6. Post-setup health check ────────────────────────────────────────────
    print("\n  Running health check …\n")
    _cmd_doctor()

    # ── 7. Optional follow-up steps (recommended for best quality) ────────────
    if sys.stdin.isatty():
        print("\n" + "─" * 60)
        print("  Two optional steps improve query quality significantly:\n")
        print("  [1] Re-run the repo index now?")
        print("      (recommended — ensures context_pack accuracy is optimal)")
        _ans1 = input("      [Y/n]: ").strip().lower()
        if _ans1 not in ("n", "no"):
            print("  Indexing … (this may take 30–120 s for large repos)\n")
            try:
                from intelligence.indexer.ast_indexer import ASTIndexer  # pylint: disable=import-outside-toplevel
                from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
                from interface.tools.bg_progress import TaskProgress  # pylint: disable=import-outside-toplevel
                _kg = KnowledgeGraph()
                _idx = ASTIndexer(graph=_kg, progress_factory=TaskProgress)
                from data.graph.journal import JournalBusy  # pylint: disable=import-outside-toplevel
                try:
                    _idx.index_repo(parent_path)
                except JournalBusy as _busy:  # COGNIREPO-137
                    print(f"  ✗ {_busy}", file=sys.stderr)
                    sys.exit(1)
                print("  ✓  Re-index complete.")

                # ── Tier-2 prompt for large repos ─────────────────────────────
                _t2_queue_path = get_path("index/pending_tier2.json")
                if os.path.exists(_t2_queue_path):
                    try:
                        import json as _jt2  # pylint: disable=import-outside-toplevel
                        with open(_t2_queue_path, encoding="utf-8") as _t2f:
                            _t2d = _jt2.load(_t2f)
                        _t2_file_count = len(_t2d.get("files", []))
                        _t2_embed_pending = _t2d.get("embed_pending", False)
                        _t2_total = _t2d.get("total_queued", _t2_file_count)
                        if _t2_file_count > 0 or _t2_embed_pending:
                            _what = []
                            if _t2_file_count > 0:
                                _what.append(f"{_t2_file_count:,} low-weight files")
                            if _t2_embed_pending:
                                _what.append("FAISS embeddings")
                            print(f"\n  ℹ  Large repo detected — {' + '.join(_what)} deferred to Tier 2.")
                            print("     Tier 2 adds full semantic search coverage.")
                            print("\n  What would you like to do?\n")
                            print("    [1] Run Tier 2 now      (blocks until complete — best quality)")
                            print("    [2] Run in background   (daemon; monitor with: cognirepo index-progress)")
                            print("    [3] Skip                (run later: cognirepo index-repo . --tier 2)")
                            _t2_ans = input("\n  Choice [1/2/3]: ").strip()

                            if _t2_ans == "1":
                                print("\n  Running Tier 2 … (use Ctrl-C to interrupt)\n")
                                import subprocess as _sp_t2  # pylint: disable=import-outside-toplevel
                                _sp_t2.run(
                                    [sys.executable, "-m", "interface.cli.main",
                                     "index-repo", parent_path, "--tier", "2", "--no-watch"],
                                    check=False,
                                )
                                print("  ✓  Tier 2 complete.")

                            elif _t2_ans == "2":
                                import subprocess as _sp_bg  # pylint: disable=import-outside-toplevel
                                _sp_bg.Popen(
                                    [sys.executable, "-m", "interface.cli.main",
                                     "index-repo", parent_path, "--tier", "2", "--no-watch"],
                                    stdout=_sp_bg.DEVNULL, stderr=_sp_bg.DEVNULL,
                                    start_new_session=True,
                                )
                                print("  ✓  Tier 2 started in background.")
                                print("     Monitor: cognirepo index-progress")

                            else:
                                print("  Skipped. Run later: cognirepo index-repo . --tier 2")
                    except Exception:  # pylint: disable=broad-except
                        pass  # non-fatal — user can always run tier 2 manually

            except Exception as _reindex_exc:  # pylint: disable=broad-except
                print(f"  ⚠  Re-index failed: {_reindex_exc}")
                print("     Run manually: cognirepo index-repo .")

        print()
        print("  [2] Generate a session brief now?")
        print("      (recommended — run cognirepo prime to see architecture + hot symbols)")
        _ans2 = input("      [Y/n]: ").strip().lower()
        if _ans2 not in ("n", "no"):
            try:
                _cmd_prime()
            except Exception as _prime_exc:  # pylint: disable=broad-except
                print(f"  ⚠  prime failed: {_prime_exc}")
                print("     Run manually: cognirepo prime")

        print()
        print("  Tip: run `cognirepo summarize` (local, no API key) to generate")
        print("       detailed architecture summaries for architecture_overview.")
        print("─" * 60 + "\n")


def _write_claude_hooks(claude_dir: str, project_dir: str) -> None:
    """Write UserPromptSubmit + PostToolUse hooks into .claude/settings.json.

    Idempotent — existing hooks are preserved; cognirepo entries are added or
    updated in-place without touching other entries.
    """
    settings_path = os.path.join(claude_dir, "settings.json")
    cfg: dict = {}
    if os.path.isfile(settings_path):
        with open(settings_path, encoding="utf-8") as _f:
            try:
                cfg = json.load(_f)
            except json.JSONDecodeError:
                cfg = {}

    python_exe = sys.executable  # use the same Python that's running cognirepo

    # Resolve hook scripts via __file__ of this module (cli/main.py).
    # tools/ is always a sibling of cli/ — works for editable AND pipx installs:
    #   editable → <repo_root>/cli/main.py  →  <repo_root>/tools/
    #   pipx/pip → site-packages/cli/main.py → site-packages/tools/
    # We intentionally do NOT use `import tools` here because the child service's
    # own tools/ directory can shadow the cognirepo package when CWD is inside it.
    _own_dir   = os.path.dirname(os.path.abspath(__file__))        # …/cli/
    _pkg_tools = os.path.normpath(os.path.join(_own_dir, "..", "tools"))
    if not os.path.isfile(os.path.join(_pkg_tools, "behaviour_hook.py")):
        # Pipx layout puts cli/ and tools/ both under site-packages — already handled.
        # Genuine fallback: last-resort importlib lookup, then project_dir (legacy).
        try:
            import importlib.util as _ilu  # pylint: disable=import-outside-toplevel
            _spec = _ilu.find_spec("interface.tools.behaviour_hook")
            if _spec and _spec.origin:
                _pkg_tools = os.path.dirname(_spec.origin)
            else:
                raise ImportError
        except Exception:  # pylint: disable=broad-except
            _pkg_tools = os.path.join(project_dir, "tools")
    _bh_script = os.path.join(_pkg_tools, "behaviour_hook.py")
    _sm_script = os.path.join(_pkg_tools, "sync_claude_memory.py")

    hooks_cfg = cfg.setdefault("hooks", {})

    # UserPromptSubmit — behaviour profile tracking
    # Remove any stale entries that mention behaviour_hook.py with a wrong path,
    # then write a single canonical entry with the current resolved path.
    _uph_raw = hooks_cfg.get("UserPromptSubmit", [])
    _uph_clean = [e for e in _uph_raw if "behaviour_hook.py" not in str(e)]
    _bh_cmd = f"{python_exe} {_bh_script} {project_dir}"
    _uph_entry = {"hooks": [{"type": "command", "command": _bh_cmd}]}
    _uph_clean.append(_uph_entry)
    hooks_cfg["UserPromptSubmit"] = _uph_clean

    # PostToolUse(Write) — sync Claude memory files into semantic store
    # Same dedup: drop stale sync_claude_memory.py entries, keep one canonical.
    _ptuh_raw = hooks_cfg.get("PostToolUse", [])
    _ptuh_clean = [e for e in _ptuh_raw if "sync_claude_memory.py" not in str(e)]
    _sm_cmd = f"{python_exe} {_sm_script}"
    _ptuh_entry = {"matcher": "Write", "hooks": [{"type": "command", "command": _sm_cmd}]}
    _ptuh_clean.append(_ptuh_entry)
    hooks_cfg["PostToolUse"] = _ptuh_clean

    with open(settings_path, "w", encoding="utf-8") as _f:
        json.dump(cfg, _f, indent=2)


def _find_claude_desktop_config() -> str | None:
    """Return path to Claude Desktop config if it exists, else None."""
    candidates = [
        os.path.expanduser("~/.config/claude/claude_desktop_config.json"),
        os.path.expanduser("~/Library/Application Support/Claude/claude_desktop_config.json"),
        os.path.expandvars(r"%APPDATA%\Claude\claude_desktop_config.json"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def _write_cursor_rules(rules_dir: str) -> None:
    """Write .cursor/rules/cognirepo.mdc with tool routing rules."""
    content = """\
---
description: CogniRepo tool routing rules — use before native file exploration
globs: ["**/*.py", "**/*.ts", "**/*.js", "**/*.go", "**/*.rs", "**/*.java"]
alwaysApply: true
---

# CogniRepo Tool Routing

CogniRepo MCP tools are available. Use them before native file exploration.
Most effective on codebases ≥ 15K LOC.

## Session start (call in this order every session)

1. `get_session_brief` — project architecture, hot symbols, index health
2. `get_last_context` — resume where previous agent left off (cross-agent handoff)
3. `get_user_profile` — user's interaction style; apply `framing_hints` to ALL responses
4. `get_error_patterns` — past recurring errors; do not repeat them

## Tool routing

| Task | Call first |
|------|-----------|
| Find where a function lives | `lookup_symbol` |
| Understand code or query | `context_pack` |
| Find callers of a function | `who_calls` |
| Past decisions or bugs | `episodic_search` |
| Architecture overview | `architecture_overview` |
| Exact string/token search | `search_token` |
| Cross-repo search | `cross_repo_search` |
| Log a decision (WHY non-obvious) | `record_decision` |
| User states a preference | `record_user_preference` |

## Behaviour

Call `record_user_preference` IMMEDIATELY when user says "I prefer...", "always use...", or "never do...".
Call `record_decision` when a non-trivial architectural or implementation choice is made.
Apply `framing_hints` from `get_user_profile()` to every response.
When user's request conflicts with their past pattern, ask ONE clarifying question first.

## Fallback rules

If `context_pack` returns `status: "no_confident_match"` or `status: "index_empty"`:
fall back to grep / file read directly.

## NEVER

**NEVER** read files >100 lines without calling `context_pack` first.
**NEVER** assume where a symbol lives — call `lookup_symbol` first.
**NEVER** use file search/grep for semantic queries — use `semantic_search_code`.
"""
    out = os.path.join(rules_dir, "cognirepo.mdc")
    with open(out, "w", encoding="utf-8") as f:
        f.write(content)


def _cmd_ask_local(query: str, verbose: bool = False, top_k: int = 5) -> None:
    """
    Answer a natural-language query entirely from the local index. ``ask`` is local-only by design (#269):
    CogniRepo supplies context to the AI agent you already use, it does not call a model itself, so there is no
    API key, provider or agent CLI to configure.

    Uses the QUICK-tier local resolver: symbol lookup, call graph, file listing, graph stats, recent history, and
    docs FAISS search. A question it cannot answer prints a pointer to the MCP tools on stderr and exits 1, so a
    script or an agent can tell "answered" from "no local answer" (it used to exit 0 either way, #275). A missing
    question is a usage error (exit 2).
    """
    if not query:
        print("Usage: cognirepo ask <question>\n"
              "Example: cognirepo ask 'where is context_pack?'\n"
              "         cognirepo ask 'who calls hybrid_retrieve'\n"
              "         cognirepo ask 'list files'", file=sys.stderr)
        sys.exit(2)

    try:
        from intelligence.orchestrator.classifier import classify  # pylint: disable=import-outside-toplevel
        from intelligence.orchestrator.context_builder import build as build_context  # pylint: disable=import-outside-toplevel
        from intelligence.orchestrator.router import try_local_resolve  # pylint: disable=import-outside-toplevel
    except ImportError:
        # Fallback when orchestrator is unavailable: use context_pack directly
        from interface.tools.context_pack import context_pack  # pylint: disable=import-outside-toplevel
        result = context_pack(query, max_tokens=1000, include_episodic=False)
        if result.get("status") in ("no_confident_match", "index_empty"):
            print("No local match found. Run `cognirepo index-repo .` first.", file=sys.stderr)
            sys.exit(1)
        for s in result.get("sections", [])[:top_k]:
            print(f"[{s.get('source', '')}]\n{s.get('content', '')}\n")
        return

    clf = classify(query)
    if verbose:
        print(f"  tier={clf.tier}  score={clf.score:.1f}")

    # Build a minimal context bundle (no episode retrieval — local only)
    try:
        from interface.server.mcp_server import _write_manifest  # pylint: disable=import-outside-toplevel
        bundle = build_context(
            query, top_k=top_k, episode_limit=0, tier="STANDARD",
            manifest_writer=_write_manifest,
        )
    except Exception:  # pylint: disable=broad-except
        bundle = None

    answer = try_local_resolve(query, bundle, top_k=top_k)

    if answer is not None:
        print(answer)
        return

    # The local resolver has no confident answer: say so on stderr, exit 1, and point at the MCP tools
    print(
        f"No local answer (tier: {clf.tier}). `cognirepo ask` answers from the local index only and never calls "
        "a model.\n"
        "\nYour AI agent can answer this with the CogniRepo MCP tools:\n"
        "  • context_pack(\"" + query[:60] + "\")  — retrieves the relevant code\n"
        "  • episodic_search(\"" + query[:40] + "\")  — searches past decisions\n"
        "  • lookup_symbol(\"name\") / who_calls(\"name\")  — exact lookups",
        file=sys.stderr,
    )
    sys.exit(1)


def _cmd_insights(since: str = "90d") -> None:
    """Generate/update the repo insights HTML report — thin wrapper over
    insights_collector.collect() + interface.tools.insights.generate()."""
    from datetime import datetime, timezone  # pylint: disable=import-outside-toplevel
    from intelligence.orchestrator.insights_collector import collect  # pylint: disable=import-outside-toplevel
    from interface.tools import insights as _insights_tool  # pylint: disable=import-outside-toplevel

    repo_root = os.getcwd()
    model = collect(repo_root, since=since)
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    result = _insights_tool.generate(model, repo_root, now)
    print(f"Insights report written: {result['path']}")
    print(f"  sections: {', '.join(result['sections'])}")
    print(f"  updated: {result['updated_at']}")


def _cmd_encrypt_stores(decrypt: bool = False, dry_run: bool = False) -> int:
    """Verified in-place (de)encryption of every encrypted store. Exit 1 on any failure."""
    from core.security import get_storage_config  # pylint: disable=import-outside-toplevel
    from core.security.migrate import migrate  # pylint: disable=import-outside-toplevel
    enabled = get_storage_config()[0]
    if not decrypt and not enabled:
        print("storage.encrypt is off in .cognirepo/config.json, so the next save would write these stores "
              'back as plaintext. Set "storage": {"encrypt": true} in that file (see docs/CONFIGURATION.md), '
              "then run: cognirepo encrypt-stores")
        return 1
    if decrypt and enabled:
        print("note: storage.encrypt is still on, so the next save will re-encrypt these stores.")
    results = migrate(decrypt=decrypt, dry_run=dry_run)
    for r in results:
        print(f"  {r.action:<10} {r.path}" + (f"  ({r.detail})" if r.detail else ""))
    if not results:
        print("  nothing to migrate")
    return 1 if any(r.action in ("failed", "skipped") for r in results) else 0


def _cmd_keys_prune(delete: bool = False, assume_yes: bool = False, ids: "list[str] | None" = None) -> int:
    """List (and with --delete remove) keychain entries left by deleted projects (#560).

    Dry run by default. A key is removed only when every store recorded for it is certainly gone;
    a store that is only unreachable (unplugged drive, unmounted share, unreadable folder) keeps its
    key out of a bulk delete, and ids without a record are removed only when named with --id.
    Exit 1 on a refusal, an unknown id, an unanswerable prompt or a failure.
    """
    from core.security import key_owners  # pylint: disable=import-outside-toplevel
    try:
        candidates = key_owners.find_candidates()
        unrecorded = key_owners.find_unrecorded()
    except ImportError as exc:
        print(str(exc))
        return 1
    except Exception as exc:  # pylint: disable=broad-except
        print(f"could not read the keychain: {exc}")
        return 1
    orphans = [c for c in candidates if not c.unreachable]
    unreachable = [c for c in candidates if c.unreachable]

    warned: list[str] = []
    if ids:
        targets = []
        problems = 0
        for key_id in dict.fromkeys(ids):
            reason = key_owners.refusal(key_id)
            if reason:
                print(f"  kept       {key_id}  ({reason})")
                problems += 1
            else:
                try:
                    present = key_owners.has_entry(key_id)
                except Exception as exc:  # pylint: disable=broad-except
                    print(f"could not read the keychain: {exc}")
                    return 1
                if not present:
                    print(f"  not found  {key_id}  (no such entry in the keychain; check the id)")
                    problems += 1
                    continue
                targets.append(key_id)
                if key_owners.unreachable_stores(key_id):
                    warned.append(key_id)
        if problems:
            return 1
    else:
        targets = [o.key_id for o in orphans]

    for o in orphans:
        print(f"  orphaned   {o.key_id}  (store gone: {', '.join(o.stores)})")
    for o in unreachable:
        print(f"  unreachable {o.key_id}  (cannot confirm the store is gone: {', '.join(o.stores)}; "
              "a drive or share may be unmounted. Kept by --delete; remove only with --id)")
    if unrecorded is None:
        print("  this keyring backend cannot list its entries, so keys made before owners were recorded "
              "are not shown; remove one by name with --id")
    else:
        for key_id in unrecorded:
            print(f"  unknown    {key_id}  (no owner on record; remove only with --id if you are sure "
                  "its project is gone)")
    if not candidates and not unrecorded:
        print("  no orphaned keys")
    if not targets:
        return 0
    caution = (" Data encrypted with a removed key can never be read again. A project that was moved "
               "must be opened at its new path first, or its key looks orphaned.")
    if warned:
        caution += (f" {len(warned)} of them belong to a store that may only be unreachable "
                    "(a drive or share not mounted): mount it first if it still exists.")
    if not delete:
        print(f"\n{len(targets)} key(s) can be removed. Run with --delete to remove them.{caution}")
        return 0
    if not assume_yes:
        try:
            answer = input(f"Remove {len(targets)} key(s) from the keychain?{caution} [y/N] ").strip().lower()
        except EOFError:
            print("\nnothing removed: no terminal to confirm; add --yes to remove without asking")
            return 1
        if answer not in ("y", "yes"):
            print("nothing removed")
            return 0
    failed = 0
    for key_id in targets:
        try:
            key_owners.delete_key(key_id)
            print(f"  removed    {key_id}")
        except Exception as exc:  # pylint: disable=broad-except
            failed += 1
            print(f"  failed     {key_id}  ({exc})")
    return 1 if failed else 0


def _cmd_prime(as_json: bool = False) -> None:
    """Generate a session brief for agent bootstrap — thin wrapper over prime_session()."""
    from interface.tools.prime_session import prime_session  # pylint: disable=import-outside-toplevel
    brief = prime_session()

    if as_json:
        print(json.dumps(brief, indent=2))
        return

    # ── human-readable output ─────────────────────────────────────────────────
    print(f"\n  CogniRepo Session Brief — {brief['repo']} — {brief['generated_at'][:10]}\n")

    if brief["architecture"]:
        print("  Architecture (top concepts):")
        for a in brief["architecture"]:
            print(f"    • {a['text'][:100]}")

    if brief["entry_points"]:
        print("\n  Entry points (top by call frequency):")
        for ep in brief["entry_points"]:
            print(f"    • {ep['symbol']} (called {ep['call_count']}x)")

    if brief["recent_decisions"]:
        print("\n  Recent decisions:")
        for d in brief["recent_decisions"]:
            print(f"    [{d['type']}] {d['text'][:100]}")

    if brief["hot_symbols"]:
        print("\n  Hot symbols (7 days):")
        for s in brief["hot_symbols"]:
            print(f"    • {s['symbol']} ({s['score']:.1f})")

    h = brief["index_health"]
    print(f"\n  Index health: {h.get('symbols', 0)} symbols · {h.get('files', 0)} files")
    print(f"  Last indexed: {h.get('last_indexed', 'unknown')}")

    print("\n  Known blind spots:")
    for bs in brief["known_blind_spots"]:
        print(f"    ⚠  {bs}")
    print()


def _cmd_doctor_resources(as_json: bool = False) -> int:
    """`cognirepo doctor --resources`: processes, store sizes and set-aside files (COGNIREPO-121)."""
    # pylint: disable=import-outside-toplevel
    from interface.cli import resources
    report = resources.collect(os.path.abspath(get_path("")))
    print(json.dumps(report, indent=2) if as_json else resources.render(report))
    return 0


def _probe_faiss_index(
    index_path: str,
    expected_dim: int | None = None,
) -> tuple[bool, str]:
    """
    Read-only integrity probe for a FAISS `.index` file (header + dimension check).
    Returns `(is_healthy, detail_message)` without mutating or repairing files.
    """
    try:
        import faiss  # pylint: disable=import-outside-toplevel
    except ImportError:
        return True, "faiss not installed"

    try:
        idx = faiss.read_index(index_path)
    except Exception as exc:  # pylint: disable=broad-except
        return False, f"CORRUPT ({exc})"

    actual_dim = getattr(idx, "d", expected_dim)
    if expected_dim is not None and actual_dim != expected_dim:
        return False, f"DIMENSION MISMATCH ({actual_dim} != {expected_dim})"
    ntotal = getattr(idx, "ntotal", 0)
    return True, f"OK ({ntotal} vectors, dim={actual_dim})"


def _cmd_doctor_fix() -> int:
    """
    P2-B: Auto-fix top 2 failure modes:
    1. FAISS index corruption → delete and rebuild
    2. Embedding dimension mismatch → detect from metadata, reindex
    Returns exit code.
    """
    print("CogniRepo doctor --fix\n")
    fixes_applied = 0

    # ── Fix 1: FAISS semantic index ──────────────────────────────────────────
    faiss_path = get_path("vector_db/semantic.index")
    if os.path.exists(faiss_path):
        try:
            import faiss  # pylint: disable=import-outside-toplevel
            _idx = faiss.read_index(faiss_path)
            print(f"  ✓  FAISS semantic index — OK ({_idx.ntotal} vectors)")
        except Exception as exc:  # pylint: disable=broad-except
            print(f"  ✗  FAISS semantic index — CORRUPT ({exc})")
            print("     Deleting stale index and rebuilding...")
            try:
                stale = faiss_path + ".stale"
                os.rename(faiss_path, stale)
                import faiss  # pylint: disable=import-outside-toplevel,reimported
                _new = faiss.IndexFlatL2(384)
                with atomic_path(faiss_path) as _tmp:
                    faiss.write_index(_new, _tmp)
                print(f"     Fixed — empty index created at {faiss_path}")
                print(f"     Run `cognirepo index-repo .` to rebuild embeddings")
                fixes_applied += 1
            except Exception as fix_exc:  # pylint: disable=broad-except
                print(f"     Auto-fix failed: {fix_exc}")

    # ── Fix 2: AST FAISS index corruption / dimension mismatch ───────────────
    ast_faiss_path = get_path("index/ast.index")
    ast_meta_path = get_path("index/ast_metadata.json")
    if os.path.exists(ast_faiss_path):
        try:
            import faiss  # pylint: disable=import-outside-toplevel,reimported
            _ast_idx = faiss.read_index(ast_faiss_path)
            # Check dimension matches expected (384 for all-MiniLM-L6-v2)
            expected_dim = 384
            actual_dim = getattr(_ast_idx, "d", expected_dim)
            if actual_dim != expected_dim:
                print(f"  ✗  AST FAISS index — DIMENSION MISMATCH ({actual_dim} != {expected_dim})")
                print(f"     Renaming stale index and scheduling reindex...")
                os.rename(ast_faiss_path, ast_faiss_path + ".stale")
                if os.path.exists(ast_meta_path):
                    os.rename(ast_meta_path, ast_meta_path + ".stale")
                print("     Fixed — run `cognirepo index-repo .` to rebuild")
                fixes_applied += 1
            else:
                print(f"  ✓  AST FAISS index — OK ({_ast_idx.ntotal} vectors, dim={actual_dim})")
        except Exception as exc:  # pylint: disable=broad-except
            print(f"  ✗  AST FAISS index — CORRUPT ({exc})")
            try:
                os.rename(ast_faiss_path, ast_faiss_path + ".stale")
                print("     Renamed stale index — run `cognirepo index-repo .` to rebuild")
                fixes_applied += 1
            except OSError:
                pass

    if fixes_applied == 0:
        print("\n  No fixable issues found. Run `cognirepo doctor` for full health check.")
    else:
        print(f"\n  Applied {fixes_applied} fix(es). Run `cognirepo index-repo .` to rebuild index.")

    return 0


def _print_ready_summary(summary: dict | None = None) -> None:
    """Print the 'You're ready!' end-of-init summary."""
    print("\n" + "─" * 60)
    print("  You're ready! CogniRepo is set up.\n")

    print("  MCP tools Claude can now call:")
    tools = [
        ("context_pack",     "Token-efficient code context (saves 15–25% tokens)"),
        ("lookup_symbol",    "O(1) symbol lookup across the whole codebase"),
        ("who_calls",        "Impact analysis — find all callers of a function"),
        ("subgraph",         "Knowledge graph neighbourhood for any module"),
        ("retrieve_memory",  "Semantic search over stored decisions and notes"),
        ("search_docs",      "Full-text search across all .md documentation"),
        ("store_memory",     "Persist insights for future sessions"),
        ("log_episode",      "Record milestones and decisions to the event log"),
    ]
    for name, desc in tools:
        print(f"    • {name:<20} {desc}")

    if summary:
        files  = summary.get("files_indexed", summary.get("files", 0))
        syms   = summary.get("symbols", 0)
        print(f"\n  Index stats: {files} files · {syms} symbols")
        # rough token reduction estimate: ~200 tokens saved per retrieval vs raw read
        est_reduction = min(int(syms * 0.15), 5000)
        if est_reduction > 0:
            print(f"  Estimated token reduction: ~{est_reduction} tokens/query")

    print("\n  Next steps:")
    print("    cognirepo doctor          — check system health")
    print("    cognirepo index-repo .    — (re)index this repo for best query quality")
    print("    cognirepo prime           — session bootstrap: architecture + hot symbols")
    print("    cognirepo summarize       — generate architecture summaries (local, no API key)")
    print("    cognirepo retrieve-memory — search your stored context")
    print("    cognirepo store-memory    — save a new insight")
    print("─" * 60 + "\n")


def _maybe_tip_index_repo() -> None:
    """Print an index-repo tip when the graph is empty (cold-start hint)."""
    try:
        from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
        if KnowledgeGraph().node_count() == 0:
            print("Tip: run 'cognirepo index-repo .' to enable graph-based retrieval.")
    except Exception:  # pylint: disable=broad-except
        pass


def _direct_log(event, metadata):
    """Log an episodic event directly."""
    from data.memory.episodic_memory import log_event  # pylint: disable=import-outside-toplevel
    log_event(event, metadata)
    return {"status": "logged", "event": event}


def _direct_history(limit):
    """Fetch episodic history directly."""
    from data.memory.episodic_memory import get_history  # pylint: disable=import-outside-toplevel
    return get_history(limit)


def _require_complete_base_graph(kg, indexer, mode: str) -> None:
    """Exit(2) unless ``kg`` is a safe base for an incremental save (COGNIREPO-122).

    ``--files`` / ``--changed-only`` rewrite graph.pkl from whatever graph they loaded. If
    that graph is missing/quarantined/a fragment they would publish a tiny graph as the
    whole graph (observed: 41,327 nodes -> 1,122 -> 2). Refuse instead, and say how to fix it.
    """
    try:
        indexer.load()  # AST index → file count for the fragment check (no-op if absent)
    except Exception as exc:  # pylint: disable=broad-except
        log.debug("index-repo %s: AST index not loadable: %s", mode, exc)
    ok, reason = kg.incremental_base_status(indexer.indexed_file_count())
    if ok:
        return
    print(
        f"  ✗ index-repo {mode}: not updating the graph — {reason}.\n"
        "    An incremental run must not replace a full graph with a fragment.\n"
        "    Run `cognirepo index-repo .` (full) once to build a base graph; later "
        "incremental runs and the watcher then work as usual.",
        file=sys.stderr,
    )
    sys.exit(2)


def _enter_index_target(args) -> "str | None":
    """Run ``index-repo <path>`` as if it had been started inside ``<path>``.

    The store and every relative path are resolved from the current directory, so indexing another
    path from here would replace this repo's index with that one's. Returns the directory entered,
    or None when ``<path>`` is the current directory.
    """
    target = os.path.abspath(args.path)
    if not os.path.isdir(target):
        print(f"Error: index-repo: not a directory: {target}. "
              "Run: cognirepo index-repo . (inside your repo) or cognirepo index-repo /path/to/repo", file=sys.stderr)
        _remove_lock_file(args.remove_lock)
        sys.exit(1)
    if os.path.samefile(target, os.getcwd()):
        return None
    # Paths given relative to the caller's directory must keep pointing at the same place.
    if args.remove_lock:
        args.remove_lock = os.path.abspath(args.remove_lock)
    if os.environ.get("COGNIREPO_DIR"):
        os.environ["COGNIREPO_DIR"] = os.path.abspath(os.environ["COGNIREPO_DIR"])
    os.chdir(target)
    args.path = "."
    return target


def _enter_watch_target(args) -> "str | None":
    """Run ``watch`` as if it had been started inside the requested repo."""
    target = os.path.abspath(args.path)
    if not os.path.isdir(target):
        print(f"Error: watch: not a directory: {args.path}", file=sys.stderr)
        sys.exit(1)
    if os.path.samefile(target, os.getcwd()):
        return None
    if os.environ.get("COGNIREPO_DIR"):
        os.environ["COGNIREPO_DIR"] = os.path.abspath(os.environ["COGNIREPO_DIR"])
    os.chdir(target)
    args.path = "."
    return target


def _remove_lock_file(path: "str | None") -> None:
    """Best-effort removal of the ``--remove-lock`` sentinel file."""
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


class _ProgressFile:
    """Best-effort ``{"done", "total"}`` for ``cognirepo ui``'s index service. Inert unless
    ``COGNIREPO_PROGRESS_FILE`` names a file; a write failure never affects the run."""

    def __init__(self, path: "str | None", total: int) -> None:
        self.path, self.total, self._last = path, total, 0.0
        self.tick(0, force=True)

    def tick(self, done: int, force: bool = False) -> None:
        if not self.path or (not force and time.monotonic() - self._last < 0.25):
            return
        self._last = time.monotonic()
        try:
            from core.config.atomic import atomic_json_dump  # pylint: disable=import-outside-toplevel
            atomic_json_dump(self.path, {"done": done, "total": self.total}, fsync=False)
        except Exception:  # pylint: disable=broad-except
            self.path = None


def _incremental_index(files: "list[str]", mode: str, embed: bool) -> int:
    """Re-index *files* and persist everything that changed (COGNIREPO-154).

    Shared by ``index-repo --files`` (the post-commit hook) and ``--changed-only``.
    Previously both only saved the graph, so the AST index / FAISS / manifest never
    learned about hook-indexed files: ``who_calls`` saw new code while
    ``lookup_symbol`` / ``context_pack`` did not.

    Order matters:
      1. the COGNIREPO-122 guard runs first (it also loads the existing AST index, so
         ``indexer.save()`` below writes the full index, not just these files);
      2. ``indexer.save()`` — AST index + FAISS + manifest under ``store_lock``;
      3. ``kg.save()``.
    Returns ``(indexed, failed)``: the number of files indexed, and ``(path, reason)`` for each file whose
    indexing raised. A failure never aborts the batch (the rest is still saved), but it is no longer
    silent: the callers report it and exit non-zero.
    """
    from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
    from intelligence.indexer.ast_indexer import ASTIndexer  # pylint: disable=import-outside-toplevel
    from core.config.graph_mode import graph_disabled  # pylint: disable=import-outside-toplevel
    kg = KnowledgeGraph()
    indexer = ASTIndexer(graph=kg)
    graph_off = graph_disabled()
    indexer._skip_graph = graph_off  # pylint: disable=protected-access
    if graph_off:
        # --no-graph left no base graph on purpose (COG-31): skip the complete-graph guard,
        # still load the existing AST index so save() rewrites it whole, not just these files.
        try:
            indexer.load()
        except Exception as exc:  # pylint: disable=broad-except
            log.debug("index-repo %s: AST index not loadable: %s", mode, exc)
    else:
        _require_complete_base_graph(kg, indexer, mode)
    # Without this index_file() embeds inline and loads the model on every run.
    indexer._embed_enabled = embed  # pylint: disable=protected-access
    indexed = 0
    failed: list[tuple[str, str]] = []
    touched: set[str] = set()
    # A listed path that is gone from disk is a deletion (COGNIREPO-169): hide it at once,
    # purge it once the grace window passes (a delete+create "atomic save" never gets purged).
    deleted = [r for r in files if not os.path.exists(os.path.abspath(r))]
    files = [r for r in files if r not in deleted]
    # The same dependency dirs a full index skips (COG-135): a tracked vendor/x.py stays out.
    from intelligence.indexer.ast_indexer import _effective_skip_dirs, _filter_skip_dirs  # pylint: disable=import-outside-toplevel
    skip = _effective_skip_dirs(git_tracked=os.path.exists(".git"))
    by_rel = {os.path.relpath(os.path.abspath(r)).replace(os.sep, "/"): r for r in files}
    wanted = _filter_skip_dirs(set(by_rel), skip)
    files = [r for rel, r in by_rel.items() if rel in wanted]
    from intelligence.indexer import tombstones  # pylint: disable=import-outside-toplevel
    tombstones.mark(r for r in deleted if r in indexer.index_data.get("files", {}))
    progress = _ProgressFile(os.environ.get("COGNIREPO_PROGRESS_FILE"), len(files))   # set by the UI only (#211)
    for done, rel in enumerate(files):
        progress.tick(done)
        old = indexer.index_data.get("files", {}).get(rel, {}).get("symbols", [])
        touched |= {s["name"] for s in old}
        try:
            record = indexer.index_file(rel, os.path.abspath(rel))
        except Exception as exc:  # pylint: disable=broad-except
            log.warning("index-repo %s: could not index %s: %s", mode, rel, exc)
            failed.append((rel, f"{type(exc).__name__}: {str(exc)[:120]}"))
            continue
        touched |= {s["name"] for s in (record or {}).get("symbols", [])}
        indexed += 1
    progress.tick(len(files), force=True)
    purged = indexer.purge_tombstones(root=os.getcwd())   # tombstones past the grace window
    touched |= purged
    if purged:
        try:
            indexer.compact_if_dead()    # purge leaves dead ast_metadata rows; reclaim them (#169)
        except Exception as exc:  # pylint: disable=broad-except
            log.debug("index-repo %s: compact_faiss skipped: %s", mode, exc)
    # Same post-batch bookkeeping as the watcher's flush (file_watcher.py).
    indexer.link_importers_of_new_files()
    indexer._build_reverse_index()  # pylint: disable=protected-access
    if touched and not graph_off:
        indexer._resolve_call_stubs(names=touched)  # pylint: disable=protected-access
    indexer.index_data["total_symbols"] = sum(
        len(f.get("symbols", [])) for f in indexer.index_data["files"].values()
    )
    indexer.save()
    if not graph_off:
        kg.save()
    indexer.finish_tombstones()
    return indexed, failed


def _report_incremental_failures(failed: "list[tuple[str, str]]") -> int:
    """Print why files were not indexed; returns the process exit code (1 if any failed, else 0)."""
    if not failed:
        return 0
    print(f"  ✗ {len(failed)} file(s) could not be indexed:", file=sys.stderr)
    for rel, reason in failed[:10]:
        print(f"    {rel}: {reason}", file=sys.stderr)
    if len(failed) > 10:
        print(f"    … and {len(failed) - 10} more", file=sys.stderr)
    return 1


def _org_path_error(path: str) -> str | None:
    """Why `path` can't be an org repo path, or None if it is fine."""
    abs_path = os.path.abspath(path)
    if not os.path.exists(abs_path):
        return f"Path does not exist: {abs_path}"
    if not os.path.isdir(abs_path):
        return f"Path is not a directory: {abs_path}"
    return None

def _peak_rss_kb() -> int:
    """This process's peak resident set in KB, or 0 if it cannot be read. ``resource`` is POSIX-only (importing
    it aborted every full ``index-repo`` on Windows); ``ru_maxrss`` is KB on Linux and bytes on macOS."""
    try:
        import resource  # pylint: disable=import-outside-toplevel
        peak = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        return peak // 1024 if sys.platform == "darwin" else peak
    except ImportError:
        pass
    try:
        import psutil  # pylint: disable=import-outside-toplevel
        mem = psutil.Process().memory_info()
        return int(getattr(mem, "peak_wset", mem.rss)) // 1024        # Windows exposes the true peak
    except Exception:  # pylint: disable=broad-except
        return 0


def _direct_index(path, embed: bool = True, skip_graph: bool | None = None, tier: "int | str | None" = None, auto: bool = False):
    """Index a repository directly. Exits with code 1 if *path* does not exist.

    *auto* marks an unattended full run (the git hook's >1000-file path). Such a run
    honours the persisted ``--no-graph`` choice instead of silently clearing it and
    rebuilding the graph the user disabled (COG-31 / #452)."""
    # Raise CB limit before indexing so graph.pkl save doesn't OOM on large repos.
    # User env overrides still work (setdefault only writes when unset).
    os.environ.setdefault("COGNIREPO_CB_RSS_LIMIT_MB", "4000")
    abs_path = os.path.abspath(path)
    if not os.path.isdir(abs_path):
        print(
            f"Error: Directory does not exist: {abs_path}",
            file=sys.stderr,
        )
        sys.exit(1)
    from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
    from intelligence.indexer.ast_indexer import ASTIndexer  # pylint: disable=import-outside-toplevel
    from interface.tools.bg_progress import TaskProgress  # pylint: disable=import-outside-toplevel
    kg = KnowledgeGraph()
    indexer = ASTIndexer(graph=kg, progress_factory=TaskProgress)

    rss_before = _peak_rss_kb()
    t0 = time.time()
    # COG-31 (#452): an automatic (hook) full run honours the persisted --no-graph choice
    # instead of silently rebuilding the graph the user disabled. Must happen before the
    # walk so the indexer never adds graph nodes.
    from core.config.graph_mode import graph_disabled  # pylint: disable=import-outside-toplevel
    if auto and skip_graph is None and graph_disabled():
        skip_graph = True
    from data.graph.journal import JournalBusy  # pylint: disable=import-outside-toplevel
    try:
        summary = indexer.index_repo(abs_path, embed=embed, skip_graph=skip_graph, tier=tier)
    except JournalBusy as busy:
        # Another index-repo owns the graph writer lease (COGNIREPO-137). Racing it would
        # interleave two indexers over the same stores — refuse instead.
        print(f"  ✗ {busy}", file=sys.stderr)
        sys.exit(1)
    # COG-31 (#452): record whether this full run disabled the graph, so incremental runs
    # (--files / --changed-only) and the watcher honour the choice instead of rejecting updates
    # or saving a stray fragment. A later explicit full run without --no-graph turns it back on;
    # an automatic (hook) run keeps the persisted choice instead of silently clearing it.
    from core.config.graph_mode import set_graph_disabled  # pylint: disable=import-outside-toplevel
    set_graph_disabled(skip_graph is True)
    # COG-31 (#452): a full run that disables the graph must not leave a stale code graph on
    # disk for tools to read. Drop the code nodes (keep non-code data) so queries see it absent.
    if skip_graph is True:
        try:
            if kg.remove_code_nodes():
                kg.save()
        except Exception as _stale_exc:  # pylint: disable=broad-except
            log.warning("index-repo: stale graph not invalidated: %s", _stale_exc)
    # A full walk rebuilt the index from disk: deletions it already dropped need no tombstone (#169).
    from intelligence.indexer import tombstones as _tomb  # pylint: disable=import-outside-toplevel
    _tomb.clear([p for p in _tomb.load() if p not in indexer.index_data.get("files", {})])
    elapsed = time.time() - t0
    rss_after = _peak_rss_kb()

    # Free large in-memory objects (FAISS index, AST dicts, pending embeds) before
    # serializing the graph — reduces RSS by ~400–700 MB on large repos.
    indexer.free_large_objects()
    # The cached embedding model (~2 GB resident: ONNX session + tokenizer) is not
    # needed again until stage 2 (summarizer) below, which tolerates the ~2-5s
    # reload. Evicting it here was the gap that let kg.save() trip the circuit
    # breaker on medium/large repos even after the 4000 MB self-raise above
    # (COGNIREPO-107 — confirmed live: celery, 10,668 embedded symbols, peaked
    # at 5276 MB at save time with the model still resident).
    if embed:
        from data.memory.embeddings import evict_model  # pylint: disable=import-outside-toplevel
        evict_model()

    def _save_graph() -> bool:
        """Try kg.save(); on a circuit-breaker trip, wait out its cooldown and
        retry once (the breaker's own HALF_OPEN semantics — nothing previously
        acted on the "will retry in 30s" it logs). Returns whether it saved."""
        from data.memory.circuit_breaker import get_breaker  # pylint: disable=import-outside-toplevel
        for _attempt in range(2):
            try:
                kg.save()
                return True
            except Exception as _kg_exc:  # pylint: disable=broad-except
                _exc_name = type(_kg_exc).__name__
                if "CircuitOpen" not in _exc_name and "CircuitBreaker" not in _exc_name:
                    raise
                if _attempt == 0:
                    time.sleep(get_breaker().cooldown + 1)
        return False

    # --no-graph (#452/COG-31): with skip_graph=True nothing was ever added to the graph,
    # so there is nothing to serialize — writing an empty graph.pkl would break the
    # acceptance criterion "no graph.pkl / journal / stats is created".
    _graph_committed = True if skip_graph is True else _save_graph()
    if not _graph_committed:
        from data.graph import backend as _gb3  # pylint: disable=import-outside-toplevel
        if _gb3.resolve().backend == _gb3.SQLITE:
            print(
                "  ⚠  Knowledge graph could not be committed to graph.sqlite. Batches committed "
                "during this run are kept; anything after the last commit is not. AST index and "
                "embeddings are intact. Re-run `cognirepo index-repo .` once the database is free."
            )
        else:
            from data.graph.knowledge_graph import journal_file_exists  # pylint: disable=import-outside-toplevel
            _journal_note = (
                "Graph data up to the last journal flush is preserved in "
                ".cognirepo/graph/graph.journal and is replayed automatically on the next "
                "load (anything after the last flush, or after a journal error, is not); "
                if journal_file_exists()
                else "No graph journal exists, so graph data from this run was not preserved; "
            )
            print(
                "  ⚠  Knowledge graph not saved to graph.pkl (memory limit hit, retried once). "
                + _journal_note
                + "AST index and embeddings are intact. "
                "Re-run with --no-graph to disable graph, or set "
                "COGNIREPO_CB_RSS_LIMIT_MB=6000 to raise the memory limit."
            )

    # ── Stage 2: file-summary vectors (summarizer → FAISS) ───────────────────
    if embed:
        try:
            from intelligence.indexer.summarizer import SummarizationEngine  # pylint: disable=import-outside-toplevel
            from interface.tools.bg_progress import TaskProgress, launch_progress_ui  # pylint: disable=import-outside-toplevel
            _engine = SummarizationEngine(
                progress_factory=TaskProgress, launch_progress_ui_fn=launch_progress_ui,
            )
            _sum_result = _engine.run_full_summarization()
            _n_sum = len(_sum_result.get("files", {}))
            if _n_sum > 0:
                print(f"  Summaries embedded: {_n_sum} file-level vectors added")
        except Exception:  # pylint: disable=broad-except
            pass  # best-effort — never block indexing

    # ── Stage 3: documentation chunks → semantic store ───────────────────────
    # Runs in a FRESH subprocess: after a large tier-2 embed pass the parent's
    # native heaps (ONNX/FAISS) are fragmented enough that in-process ingestion
    # was observed to segfault at the very end of the run.
    try:
        from intelligence.indexer.doc_ingester import run_ingest_subprocess  # pylint: disable=import-outside-toplevel
        _ing_result = run_ingest_subprocess(abs_path)
        _n_chunks = _ing_result.get("chunks", 0)
        if _n_chunks > 0:
            print(f"  Doc ingestion: {_n_chunks} chunks from {_ing_result.get('files', 0)} file(s)")
        elif _ing_result.get("error"):
            print(f"  ⚠  Doc ingestion incomplete ({_ing_result['error']}) — doc search may be sparse; re-run: cognirepo index-repo .")
    except Exception:  # pylint: disable=broad-except
        pass  # best-effort

    # ── Stage 4: seed LearningStore from README/docs sections ────────────────
    try:
        from interface.cli.init_project import _seed_learnings_from_docs  # pylint: disable=import-outside-toplevel
        _n_learned = _seed_learnings_from_docs(abs_path)
        if _n_learned > 0:
            print(f"  Learnings seeded: {_n_learned} doc sections stored")
    except Exception:  # pylint: disable=broad-except
        pass  # best-effort

    # ── Stage 5: inter-repo dependency edges (only if org is configured) ─────
    try:
        from core.config.orgs import get_repo_org  # pylint: disable=import-outside-toplevel
        _org_name = get_repo_org(abs_path)
        if _org_name:
            from intelligence.indexer.inter_repo_indexer import build_org_graph_for_org  # pylint: disable=import-outside-toplevel
            _n_edges = build_org_graph_for_org(_org_name)
            if _n_edges > 0:
                print(f"  Inter-repo: {_n_edges} dependency edge(s) added to OrgGraph")
    except Exception:  # pylint: disable=broad-except
        pass  # best-effort

    # ── Stage 6: endpoint registry + HTTP call scanner ───────────────────────
    if tier != 2:  # skip during background Tier 2 pass
        try:
            from intelligence.indexer.endpoint_scanner import scan_endpoints  # pylint: disable=import-outside-toplevel
            from core.config.paths import _CTX_DIR, get_cognirepo_dir_for_repo  # pylint: disable=import-outside-toplevel
            _sib_dir = get_cognirepo_dir_for_repo(abs_path)
            _ep_token = _CTX_DIR.set(_sib_dir)
            try:
                _ep_result = scan_endpoints(abs_path)
                _n_ep = _ep_result.get("count", 0)
                if _n_ep > 0:
                    print(f"  Endpoints: {_n_ep} HTTP route(s) registered")
            finally:
                _CTX_DIR.reset(_ep_token)
        except Exception:  # pylint: disable=broad-except
            pass

        try:
            from intelligence.indexer.http_call_scanner import scan_http_calls, wire_cross_service_edges  # pylint: disable=import-outside-toplevel
            from intelligence.retrieval.cross_repo import CrossRepoRouter  # pylint: disable=import-outside-toplevel
            from core.config.paths import _CTX_DIR, get_cognirepo_dir_for_repo  # pylint: disable=import-outside-toplevel
            _sib_dir = get_cognirepo_dir_for_repo(abs_path)
            _hc_token = _CTX_DIR.set(_sib_dir)
            try:
                _hc_result = scan_http_calls(abs_path)
                _n_hc = _hc_result.get("count", 0)
                if _n_hc > 0:
                    _router = CrossRepoRouter()
                    _siblings = _router.get_sibling_repos()
                    _n_edges = wire_cross_service_edges(abs_path, _siblings, kg)
                    if _n_edges > 0:
                        print(f"  Cross-service: {_n_edges} CALLS_API edge(s) wired")
            finally:
                _CTX_DIR.reset(_hc_token)
        except Exception:  # pylint: disable=broad-except
            pass

        # ── reverse rewire: siblings indexed BEFORE this repo could not see ──
        # its endpoints.json (it didn't exist yet), so their npci→bank style
        # CALLS_API edges were silently dropped. Now that this repo's endpoints
        # are written, re-wire each already-indexed sibling against it.
        try:
            from intelligence.indexer.http_call_scanner import wire_cross_service_edges as _wire_sib  # pylint: disable=import-outside-toplevel
            from intelligence.retrieval.cross_repo import CrossRepoRouter as _CRR  # pylint: disable=import-outside-toplevel
            from core.config.paths import _CTX_DIR, get_cognirepo_dir_for_repo  # pylint: disable=import-outside-toplevel
            _rev_edges = 0
            for _sib in _CRR().get_sibling_repos():
                _sib_abs = os.path.abspath(_sib)
                if _sib_abs == abs_path:
                    continue
                _sib_cog = get_cognirepo_dir_for_repo(_sib_abs)
                if not os.path.exists(os.path.join(_sib_cog, "index", "http_calls.json")):
                    continue
                _sib_token = _CTX_DIR.set(_sib_cog)
                try:
                    _rev_edges += _wire_sib(_sib_abs, [abs_path])
                finally:
                    _CTX_DIR.reset(_sib_token)
            if _rev_edges > 0:
                print(f"  Cross-service: {_rev_edges} CALLS_API edge(s) wired from siblings")
        except Exception:  # pylint: disable=broad-except
            pass

    peak_rss_mb = (rss_after - rss_before) / 1024     # _peak_rss_kb() is in KB on every platform
    peak_rss_mb = max(0, round(peak_rss_mb, 1))

    try:
        _sym = summary.get("symbols", summary.get("reverse_index", 0))
        n_symbols = _sym if isinstance(_sym, int) else len(_sym)
        n_files = summary.get("files_indexed", summary.get("files", 0))
        if not isinstance(n_files, int):
            n_files = len(n_files)
    except TypeError:
        n_symbols = summary.get("total_symbols", 0)
        n_files = 0
    print(
        f"Index complete: {n_symbols:,} symbols across {n_files:,} files "
        f"in {elapsed:.1f}s (peak RSS delta: {peak_rss_mb} MB)"
    )

    # Persist timing to benchmark history for trend tracking
    try:
        from interface.tools.benchmark import _save_to_history as _bsave  # pylint: disable=import-outside-toplevel
        from datetime import datetime, timezone  # pylint: disable=import-outside-toplevel
        _bsave({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "index_build_s": round(elapsed, 2),
            "index_peak_rss_mb": peak_rss_mb,
            "index_symbols": n_symbols,
            "index_files": n_files,
        })
    except Exception:  # pylint: disable=broad-except
        pass  # non-fatal

    try:
        from data.memory.episodic_memory import log_event as _log_index_event  # pylint: disable=import-outside-toplevel
        _log_index_event(
            f"index-repo completed: {n_symbols:,} symbols across {n_files:,} files",
            metadata={
                "type": "index_event",
                "symbols": n_symbols,
                "files": n_files,
                "elapsed_s": round(elapsed, 2),
            },
        )
    except Exception:  # pylint: disable=broad-except
        pass  # non-fatal — indexing already succeeded

    _write_last_indexed_sha(abs_path)

    # Auto-launch Tier 2 background if pending queue exists (files or embed deferred).
    # Only for non-Tier-2 runs to avoid infinite subprocess loops.
    if tier != 2:
        try:
            import json as _j2  # pylint: disable=import-outside-toplevel
            _t2_queue = get_path("index/pending_tier2.json")
            if os.path.exists(_t2_queue):
                with open(_t2_queue, encoding="utf-8") as _t2f:
                    _t2_data = _j2.load(_t2f)
                _t2_count = len(_t2_data.get("files", []))
                _embed_pending = _t2_data.get("embed_pending", False)
                if _t2_count > 0 or _embed_pending:
                    import subprocess as _sp2  # pylint: disable=import-outside-toplevel
                    _sp2.Popen(
                        [sys.executable, "-m", "interface.cli.main",
                         "index-repo", abs_path, "--tier", "2", "--no-watch"]
                        + (["--no-graph"] if skip_graph is True else []),
                        stdout=_sp2.DEVNULL, stderr=_sp2.DEVNULL,
                        start_new_session=True,
                    )
                    _what2 = []
                    if _t2_count > 0:
                        _what2.append(f"{_t2_count:,} files")
                    if _embed_pending:
                        _what2.append("FAISS embeddings")
                    print(f"  Tier 2: {' + '.join(_what2)} queued — background pass started.")
        except Exception:  # pylint: disable=broad-except
            pass

    return {
        "status": "indexed",
        "path": abs_path,
        "index_build_s": round(elapsed, 2),
        "index_peak_rss_mb": peak_rss_mb,
        **summary,
    }, kg, indexer


def _write_last_indexed_sha(repo_path: str) -> None:
    """Store the current git HEAD SHA to .cognirepo/index/last_indexed.json."""
    import subprocess as _sp  # pylint: disable=import-outside-toplevel
    from datetime import datetime, timezone  # pylint: disable=import-outside-toplevel
    try:
        sha = _sp.check_output(
            ["git", "rev-parse", "HEAD"], cwd=repo_path, text=True, stderr=_sp.DEVNULL
        ).strip()
        path = get_path("index/last_indexed.json")
        atomic_json_dump(
            path, {"commit_sha": sha, "indexed_at": datetime.now(timezone.utc).isoformat()},
            indent=None, fsync=False,  # hint file: atomic, no fsync
        )
    except Exception:  # pylint: disable=broad-except
        pass  # non-git repos silently skip


def _last_indexed_commit(repo_path: str) -> "str | None":
    """The commit the index was last built from, or ``None`` when nothing usable is recorded.

    ``index/last_indexed.json`` is preferred: the CLI writes it only after a full index or a
    ``--changed-only`` run that dropped no files, so it is the last *successfully* indexed
    commit. ``index/manifest.json`` is the fallback for stores that never wrote it; every AST
    save (full runs, ``--files``, ``--changed-only``, the watcher) stamps ``git_commit`` with
    HEAD when the save began, including partial/failed incremental runs, so it must not
    override a successful-run record or a failed file would never be retried.

    The value must still resolve here: after a rebase the recorded commit may be unreachable, and
    diffing against it would describe a history the caller is no longer on.
    """
    import subprocess as _sp  # pylint: disable=import-outside-toplevel
    for sub_path, key in (
        ("index/last_indexed.json", "commit_sha"),
        ("index/manifest.json", "git_commit"),
    ):
        try:
            with open(get_path(sub_path), encoding="utf-8") as fh:
                recorded = str(json.load(fh).get(key) or "").strip()
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        if not recorded or recorded == "unknown":
            continue
        try:
            sha = _sp.check_output(
                ["git", "rev-parse", "--verify", "--quiet", f"{recorded}^{{commit}}"],
                cwd=repo_path, text=True, stderr=_sp.DEVNULL,
            ).strip()
        except (_sp.CalledProcessError, FileNotFoundError):
            continue
        if sha:
            return sha
    return None


def _is_ancestor(ancestor: str, descendant: str, repo_path: str) -> bool:
    """True if *ancestor* is reachable from *descendant* (``git merge-base --is-ancestor``)."""
    import subprocess as _sp  # pylint: disable=import-outside-toplevel
    try:
        return _sp.run(
            ["git", "merge-base", "--is-ancestor", ancestor, descendant],
            cwd=repo_path, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, check=False,
        ).returncode == 0
    except FileNotFoundError:
        return False


def _git_name_only(*args: str, repo_path: str) -> "list[str]":
    """Run ``git <args>`` and return its NUL-separated file names (relative to *repo_path*)."""
    import subprocess as _sp  # pylint: disable=import-outside-toplevel
    out = _sp.check_output(["git", *args], cwd=repo_path, stderr=_sp.DEVNULL)
    return [f for f in out.decode("utf-8", "surrogateescape").split("\0") if f]


def _watcher_service_argv(repo: str) -> "list[str]":
    """Command a service manager runs: ``watch --serve`` in the foreground, no fork."""
    import shutil  # pylint: disable=import-outside-toplevel
    exe = shutil.which("cognirepo")
    base = [exe] if exe else [sys.executable, "-m", "interface.cli.main"]
    return [*base, "watch", "--path", repo, "--serve"]


def _cmd_watch_autostart(repo: str, state: str) -> int:
    """``watch --autostart on|off`` (#146). One service per repo; both directions idempotent."""
    from interface.ui.autostart import AutostartError, backend, unit_name_for_repo  # pylint: disable=import-outside-toplevel
    name = unit_name_for_repo(repo)
    try:
        mod = backend()
        if state == "off":
            if mod.uninstall(name):
                print(f"[cognirepo] Autostart removed ({name}); the service and its watcher are stopped.")
            else:
                print("[cognirepo] Autostart was not enabled for this repo; nothing to remove.")
            return 0
        # A watcher started by hand / by init holds the repo lease, so the service's `watch --serve`
        # would find it taken, exit 0 and (Restart=on-failure) never be retried. Hand over to the
        # service: stop that one (flushes its edits) and let the service take the lease. An embedded
        # watcher belongs to a live `serve` session and is left alone.
        from interface.cli.daemon import is_watcher_running_for_path, stop_watcher_and_wait  # pylint: disable=import-outside-toplevel
        held = is_watcher_running_for_path(repo)
        if held and held.get("kind") != "embedded":
            print(f"[cognirepo] Handing the repo over to the service: stopping watcher PID {held['pid']} first...")
            stop_watcher_and_wait(str(held["pid"]))
        where = mod.install(name, _watcher_service_argv(repo), repo, f"CogniRepo file watcher for {repo}")
    except AutostartError as exc:
        print(f"[cognirepo] Could not change autostart: {exc}", file=sys.stderr)
        return 1
    print(f"[cognirepo] Autostart enabled ({where}). The watcher now starts at login, is restarted "
          "if it crashes, and re-indexes whatever changed while it was down.\n"
          "  Remove with: cognirepo watch --autostart off")
    return 0


def _start_watcher(path: str, kg=None, indexer=None, daemon: bool = False) -> None:
    """Start the file watcher, in this process or as a separate detached process (``daemon=True``).

    ``daemon=True`` spawns a fresh ``watch --foreground`` process (COGNIREPO-127). That process loads
    the graph and index from DISK, so ``kg`` / ``indexer`` are not used by it and may be omitted; what
    matters is that the caller has persisted everything before calling (see the guard below).
    Otherwise the watcher runs here with ``kg`` / ``indexer`` and registers this process (the lease
    holder, COGNIREPO-138), so ``list`` / ``watch --status`` / the singleton check / ``--stop`` see it.
    The crash guard removes the registration on exit (COGNIREPO-125).
    """
    import os  # pylint: disable=import-outside-toplevel

    abs_path = os.path.abspath(path)

    if daemon and os.environ.get("COGNIREPO_NO_WATCHER"):
        print("[cognirepo] COGNIREPO_NO_WATCHER is set — not starting a background watcher.")
        return

    # ── TASK-009: Singleton enforcement ──────────────────────────────────────
    from interface.cli.daemon import is_watcher_running_for_path  # pylint: disable=import-outside-toplevel
    existing = is_watcher_running_for_path(abs_path)
    if existing:
        print(
            f"[cognirepo] Daemon already running for this path "
            f"(PID {existing['pid']}, name: {existing['name']}). "
            f"Use 'cognirepo list' to inspect or 'cognirepo list -n {existing['pid']} --stop' to stop."
        )
        return

    ts = int(time.time())
    session_id = f"watch_{ts}"

    if daemon:
        from interface.cli.daemon import (  # pylint: disable=import-outside-toplevel
            WatcherSpawnError, spawn_detached_watcher, is_watcher_running_for_path as _running,
        )
        from pathlib import Path  # pylint: disable=import-outside-toplevel

        cognirepo_dir = Path(get_path(""))
        cognirepo_dir.mkdir(parents=True, exist_ok=True)
        log_path = str(cognirepo_dir / "watchers" / f"{session_id}.log")
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)

        # The new process reads the graph and index from DISK, not from this process (the old fork
        # shared our memory). Everything must therefore be persisted before it starts, or the
        # watcher would begin on a stale or partial index with nothing to say so. index-repo / init
        # save the AST index, FAISS and manifest inside index_repo() and the graph right after; the
        # only gap is a graph with ops that never reached disk (a failed save), so close it here.
        if kg is not None and getattr(kg, "_pending", None):
            try:
                kg.save()
            except Exception as exc:  # pylint: disable=broad-except
                print(f"[cognirepo] Warning: the graph has unsaved changes ({exc}); the background "
                      "watcher will start from what is on disk.", file=sys.stderr)

        name = f"watcher-{Path(abs_path).name}-{ts}"
        # COGNIREPO-127: a FRESH process, not a fork of this one. It loads its own graph/index and
        # registers itself once it holds the per-repo lease (COGNIREPO-138), so report what actually
        # happened. A cold start loads the graph and index first, so say that this may take a while.
        print("[cognirepo] Starting the background watcher (loading the graph and index, up to 30s)...")
        try:
            proc = spawn_detached_watcher(abs_path, log_path)
        except WatcherSpawnError as exc:
            print(f"[cognirepo] Error: {exc}", file=sys.stderr)
            return
        deadline = time.monotonic() + 30.0
        holder, exit_code = None, None
        while True:
            holder = _running(abs_path)
            exit_code = proc.poll()
            if holder is not None or exit_code is not None or time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        if holder is not None and holder.get("pid") == proc.pid:
            print(f"[cognirepo] Watcher started in background (PID {proc.pid})")
            print(f"[cognirepo] Name : {holder.get('name', name)}")
            print(f"[cognirepo] Log  : {log_path}")
            print(f"[cognirepo] View : cognirepo list -n {proc.pid} --view")
        elif holder is not None:
            print(f"[cognirepo] A watcher is already running for this path (PID {holder['pid']}); "
                  "the new one exited without starting.")
        elif exit_code is not None:
            print(f"[cognirepo] The watcher process exited with code {exit_code} before it registered "
                  f"- see the log: {log_path}", file=sys.stderr)
            try:
                with open(log_path, encoding="utf-8", errors="replace") as fh:
                    tail = [ln.rstrip() for ln in fh.readlines()[-3:] if ln.strip()]
                for ln in tail:
                    print(f"[cognirepo]   | {ln}", file=sys.stderr)
            except OSError:
                pass
        else:
            print(f"[cognirepo] The watcher (PID {proc.pid}) is still starting after 30s and has not "
                  f"registered yet - check the log: {log_path}", file=sys.stderr)
        return

    # imported here, not above: the daemon branch returns before needing any of it
    from data.graph.behaviour_tracker import BehaviourTracker  # pylint: disable=import-outside-toplevel
    from intelligence.indexer.file_watcher import create_watcher  # pylint: disable=import-outside-toplevel
    from interface.tools.store_memory import store_memory  # pylint: disable=import-outside-toplevel
    from pathlib import Path as _Path  # pylint: disable=import-outside-toplevel
    registration = {
        "name": f"watcher-{_Path(abs_path).name}-{ts}",
        # a detached watcher (spawn_detached_watcher) tells us where its log is
        "log": os.environ.get("COGNIREPO_WATCHER_LOG") or "stderr (foreground)",
    }

    behaviour = BehaviourTracker(graph=kg, store_fn=store_memory)

    # ── TASK-008: Crash-recovery loop ─────────────────────────────────────────
    from interface.cli.daemon import run_watcher_with_crash_guard  # pylint: disable=import-outside-toplevel

    if not daemon:
        print(f"Watching {abs_path} for changes. Ctrl+C to stop.")

    def _make_observer():
        return create_watcher(abs_path, indexer, kg, behaviour, session_id, catch_up_on_start=True)

    def _stop_observer(obs):
        _flush_and_stop_observer(obs)

    def _stop(signum, frame):  # pylint: disable=unused-argument
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _stop)

    ran = run_watcher_with_crash_guard(
        create_fn=_make_observer,
        stop_fn=_stop_observer,
        watcher_path=abs_path,
        session_id=session_id,
        registration=registration,
    )
    if not daemon:
        print("[watcher] stopped." if ran else "[watcher] not started: another watcher holds this repo.")


def _start_watcher_bg(path: str) -> None:
    """
    Start the file watcher as a daemon thread — no kg/indexer required upfront.
    Loads them lazily inside the thread. Safe to call from REPL/MCP server startup.

    COGNIREPO-138: one watcher per repo, however many `serve` sessions run. Every session starts
    this thread, but only the one that holds the repo's watcher lease loads the graph/index and
    observes; the rest stand by cheaply (nothing loaded) and take over if the holder dies.
    """
    abs_path = os.path.abspath(path)
    if os.environ.get("COGNIREPO_NO_WATCHER"):
        return

    def _run():
        try:
            from interface.cli.daemon import wait_for_watcher_lease  # pylint: disable=import-outside-toplevel
            lease = wait_for_watcher_lease(abs_path)   # blocks (standby) until we may watch
            if lease is None:
                return
            from data.graph.knowledge_graph import KnowledgeGraph as _KG    # pylint: disable=import-outside-toplevel
            from intelligence.indexer.ast_indexer import ASTIndexer as _AI          # pylint: disable=import-outside-toplevel
            from data.graph.behaviour_tracker import BehaviourTracker as _BT # pylint: disable=import-outside-toplevel
            from intelligence.indexer.file_watcher import create_watcher             # pylint: disable=import-outside-toplevel
            from interface.cli.daemon import run_watcher_with_crash_guard         # pylint: disable=import-outside-toplevel
            import time as _time                                         # pylint: disable=import-outside-toplevel
            _kg = _KG()
            _indexer = _AI(graph=_kg)
            _indexer.load()
            _bt = _BT(graph=_kg)
            _session_id = f"watch_auto_{int(_time.time())}"

            def _make():
                return create_watcher(abs_path, _indexer, _kg, _bt, _session_id, catch_up_on_start=True)

            def _stop(obs):
                _flush_and_stop_observer(obs)

            run_watcher_with_crash_guard(
                create_fn=_make,
                stop_fn=_stop,
                watcher_path=abs_path,
                session_id=_session_id,
                lease=lease,
                registration={
                    "name": f"serve-watcher-{os.path.basename(abs_path)}-{os.getpid()}",
                    "log": f"in-process (serve pid {os.getpid()})",
                    "kind": "embedded",
                },
            )
        except Exception:  # pylint: disable=broad-except
            pass  # watcher is best-effort

    import threading as _threading  # pylint: disable=import-outside-toplevel
    _t = _threading.Thread(target=_run, daemon=True, name="cognirepo-auto-watcher")
    _t.start()


def _test_connection(provider: str) -> dict:
    """Make a minimal API call to verify connectivity and credentials."""
    from intelligence.orchestrator.model_adapters.errors import ModelCallError  # pylint: disable=import-outside-toplevel
    query = "ping"
    system = "Reply with one word."
    manifest: list = []

    try:
        if provider == "anthropic":
            from intelligence.orchestrator.model_adapters import anthropic_adapter  # pylint: disable=import-outside-toplevel
            resp = anthropic_adapter.call(query, system, manifest, max_tokens=10)
        elif provider == "gemini":
            from intelligence.orchestrator.model_adapters import gemini_adapter  # pylint: disable=import-outside-toplevel
            resp = gemini_adapter.call(query, system, manifest, max_tokens=10)
        elif provider == "grok":
            from intelligence.orchestrator.model_adapters import grok_adapter  # pylint: disable=import-outside-toplevel
            resp = grok_adapter.call(query, system, manifest, max_tokens=10)
        elif provider == "openai":
            from intelligence.orchestrator.model_adapters import openai_adapter as oa  # pylint: disable=import-outside-toplevel
            resp = oa.call(query, system, manifest, max_tokens=10)
        elif provider == "gateway":
            from intelligence.orchestrator.classifier import resolve_model  # pylint: disable=import-outside-toplevel
            from intelligence.orchestrator.model_adapters import gateway_adapter  # pylint: disable=import-outside-toplevel
            # a gateway has no default model: a pin or a discovered one under `prefer` (else the adapter says what to set)
            resp = gateway_adapter.call(query, system, manifest, max_tokens=10,
                                        model_id=resolve_model("gateway", "STANDARD", ""))
        else:
            return {
                "status": "error", "provider": provider,
                "error": f"Unknown provider '{provider}'"
            }
        return {
            "status": "ok",
            "provider": provider,
            "model": resp.model,
            "response": resp.text[:120],
        }
    except ModelCallError as exc:
        return {
            "status": "error",
            "provider": provider,
            "http_status": exc.status_code,
            "error": exc.message,
        }
    except Exception as exc:  # pylint: disable=broad-except
        return {"status": "error", "provider": provider, "error": str(exc)}


def _cmd_sessions(limit: int = 20) -> None:
    """Print a table of recent sessions."""
    from intelligence.orchestrator.session import list_sessions, current_session_id  # pylint: disable=import-outside-toplevel
    sessions = list_sessions(limit=limit)
    if not sessions:
        print("No sessions found. A session is recorded when an AI agent uses the CogniRepo MCP server.")
        return
    cur = current_session_id()
    print(f"{'ID':8}  {'CREATED':19}  {'EX':>2}  FIRST QUERY")
    print("-" * 72)
    for s in sessions:
        sid = s["session_id"]
        short_id = sid[:8]
        created = s.get("created_at", "")[:19].replace("T", " ")
        msgs = s.get("messages", [])
        exchanges = len(msgs) // 2
        first_q = next((m["content"] for m in msgs if m["role"] == "user"), "(empty)")
        first_q = first_q[:42] + "…" if len(first_q) > 43 else first_q
        marker = " ← current" if sid == cur else ""
        print(f"{short_id}  {created}  {exchanges:>2}x  \"{first_q}\"{marker}")


def _reinstall_hint() -> str:
    """Command that repairs a broken/stale cognirepo install for this checkout."""
    from pathlib import Path  # pylint: disable=import-outside-toplevel
    root = Path(__file__).resolve().parent.parent.parent
    if (root / "pyproject.toml").exists():
        return f"Run: {sys.executable} -m pip install -e {root}"
    return "Run: pipx reinstall cognirepo   (or: pip install --force-reinstall cognirepo)"


# ── main ──────────────────────────────────────────────────────────────────────

def _print_help() -> None:
    """Print a rich, formatted help screen for cognirepo."""
    from interface.cli import __version__ as _ver  # pylint: disable=import-outside-toplevel

    _C  = "\033[36m"    # cyan
    _G  = "\033[32m"    # green
    _Y  = "\033[33m"    # yellow
    _D  = "\033[2m"     # dim
    _B  = "\033[1m"     # bold
    _R  = "\033[0m"     # reset

    use_color = _stdout_supports_ansi()

    def c(*codes_then_text):
        text = codes_then_text[-1]
        if not use_color:
            return text
        codes = "".join(codes_then_text[:-1])
        return f"{codes}{text}{_R}"

    W = 62  # inner box width

    def _hdr(title):
        print(f"\n  {c(_C, _B, title)}")
        print(f"  {'─' * W}")

    def _row(cmd, desc, indent=4):
        col = 22
        pad = " " * indent
        cmd_s = c(_G, cmd)
        # Visible-width padding (cmd has ANSI codes that don't count toward width)
        spaces = " " * max(1, col - len(cmd))
        print(f"  {pad}{cmd_s}{spaces}{c(_D, desc)}")

    def _flag(flag, desc):
        col = 22
        spaces = " " * max(1, col - len(flag))
        print(f"    {c(_Y, flag)}{spaces}{c(_D, desc)}")

    # ── header ────────────────────────────────────────────────────────────────
    print()
    print(f"  ┌{'─' * (W + 2)}┐")
    _title = f"CogniRepo  v{_ver}"
    _sub   = "Local Cognitive Infrastructure for AI Agents"
    print(f"  │ {c(_C, _B, _title)}{' ' * (W - len(_title) + 1)}│")
    print(f"  │ {c(_D, _sub)}{' ' * (W - len(_sub) + 1)}│")
    print(f"  └{'─' * (W + 2)}┘")

    # ── usage ─────────────────────────────────────────────────────────────────
    print(f"\n  {c(_B, 'USAGE')}")
    print(f"  {'─' * W}")
    print(f"    {c(_G, 'cognirepo')} {c(_Y, '<command>')} {c(_D, '[options]')}")

    # ── Setup & Index ─────────────────────────────────────────────────────────
    _hdr("SETUP & INDEX")
    _row("init",               "Interactive wizard — scaffold .cognirepo/ + MCP config")
    _row("index-repo [path]",  "AST-index a codebase for symbol lookup & graph")
    _row("seed",               "Seed behaviour graph from recent git log")
    _row("mcp-setup",          "Re-run MCP integration (Claude / Gemini)")

    # ── Memory ────────────────────────────────────────────────────────────────
    _hdr("MEMORY")
    _row("store-memory <txt>",      "Save semantic memory to FAISS index")
    _row("store-memory --global",   "Save to ~/.cognirepo/ user store (cross-project)")
    _row("retrieve-memory <q>",     "Similarity search over stored memories")
    _row("retrieve-memory --global","Search ~/.cognirepo/ user store")
    _row("user-prefs",              "View/set global user preferences and behaviour")
    _row("log-episode <event>",     "Append an event to the episodic log")
    _row("history",                 "Print recent episodic events")
    _row("episodic-search <q>",     "Keyword search in episodic event history")
    _row("prune",                   "Remove low-score / stale memories")

    # ── Search & Code ─────────────────────────────────────────────────────────
    _hdr("SEARCH & CODE")
    _row("search-docs <q>",   "Full-text search in all .md files with snippets")
    _row("lookup-symbol <n>", "Find where a function/class is defined (file:line)")
    _row("who-calls <fn>",    "Trace callers of a function in the call graph")
    _row("subgraph <entity>", "Show knowledge-graph neighbourhood for an entity")
    _row("graph-stats",       "Node/edge count and health of the knowledge graph")
    _row("graph repair",      "Prune dangling file nodes from the graph (--apply to write)")

    # ── AI Query ──────────────────────────────────────────────────────────────
    _hdr("AI QUERY")
    _row("ask <query>",       "Answer a question from the local index (no model, no API key)")
    _row("summarize",         "Generate hierarchical architecture summaries (L1–L3) from the AST index (local)")
    _row("sessions",          "List recent conversation sessions")
    _row("test-connection",   "(deprecated) Verify API key & connectivity per provider")

    # ── Servers ───────────────────────────────────────────────────────────────
    _hdr("SERVERS")
    _row("serve",             "Start MCP stdio server (used by Claude Code)")
    _row("watch",             "Manage background file-watcher daemon")
    _row("metrics",           "Serve Prometheus /metrics endpoint (port 9090)")
    _row("ui",                "Open the local-only control API + Engram console (127.0.0.1)")
    _row("repos",             "List / add / scan the repos the console can show")
    _row("daemon",            "Manage the optional per-user daemon (cognirepod)")
    _row("export-spec",       "Export OpenAI/Cursor tool specs to adapters/")

    # ── System ────────────────────────────────────────────────────────────────
    _hdr("SYSTEM")
    _row("prime",             "Generate session brief for AI agent bootstrap")
    _row("status",            "Show live retrieval signal weights and index health")
    _row("doctor",            "Full installation health check")
    _row("benchmark",         "Run quantitative value benchmarks")
    _row("migrate-config",    "Rename deprecated tier names in .cognirepo/config.json")
    _row("setup-env",         "(deprecated) Interactive wizard to set and verify API keys")
    _row("org",               "Manage local repository organizations (cross-repo context)")
    _row("org link-repos",   "Declare dependency edge between two repos in org graph")
    _row("org unlink-repos", "Remove a dependency edge between two repos")
    _row("org graph",        "Print org-level bidirectional dependency graph")
    _row("list",              "List / inspect / stop running watcher daemons")
    _row("install-hooks",      "Install git hooks (commit/checkout/merge/rebase) for incremental reindex")
    _row("uninstall-hooks",    "Remove the cognirepo git hook blocks")
    _row("update-directives",  "Regenerate agent directive files from latest templates")

    # ── Global flags ──────────────────────────────────────────────────────────
    print(f"\n  {c(_B, 'GLOBAL FLAGS')}")
    print(f"  {'─' * W}")
    _flag("--verbose, -v",    "Verbose output (where supported)")
    _flag("-h, --help",       "Show this help screen")

    # ── footer ────────────────────────────────────────────────────────────────
    print(f"\n  {c(_D, 'Run')} {c(_G, 'cognirepo <command> --help')} {c(_D, 'for command-specific options.')}")
    print(f"  {c(_D, 'Docs:')} {c(_C, 'github.com/ashlesh-t/cognirepo')}")
    print()


def _find_git_dir() -> "Path | None":
    """Walk up from cwd to find .git/ directory. Returns its Path or None."""
    from pathlib import Path  # pylint: disable=import-outside-toplevel
    here = Path.cwd()
    for parent in [here, *here.parents]:
        if (parent / ".git").is_dir():
            return parent / ".git"
    return None


_HOOK_SENTINEL_START = "# >>> cognirepo-hook-start <<<"
_HOOK_SENTINEL_END   = "# >>> cognirepo-hook-end <<<"
_HOOK_EVENTS = ("post-commit", "post-checkout", "post-merge", "post-rewrite")
_HOOK_FULL_REINDEX_FILES = 1000   # a bigger change runs a full index-repo, not a giant argv


def _hook_ext_regex() -> str:
    """ERE matching every extension the language registry knows (COGNIREPO-154).

    Derived from ``language_registry.known_extensions()`` — not the installed subset —
    so a hook written today still fires after a grammar is installed later, and adding
    a language to the registry can't silently leave the hook behind again.
    """
    from intelligence.indexer.language_registry import known_extensions  # pylint: disable=import-outside-toplevel
    exts = sorted(e.lstrip(".") for e in known_extensions())
    return "\\.(" + "|".join(exts) + ")$"


def _hook_block(event: str = "post-commit") -> str:
    """The hook body for ``event`` between the cognirepo sentinels.

    ``--no-embed``: the hook runs on every commit, and embedding would load the ~2 GB
    model each time. The AST index + graph are what lookup_symbol/who_calls need; vectors
    catch up on the next full ``index-repo``.

    COGNIREPO-123: output is no longer discarded (``2>/dev/null``). Everything is appended to
    ``<store>/hook.log`` (rotated at 256 KiB, one ``.1`` kept) and the outcome of the run is
    written to ``<store>/hook.last`` (ts / exit / files) for ``doctor`` and ``get_session_brief``.
    All of it is plain shell on purpose: the failure being reported may be that ``cognirepo``
    itself does not start (command not found, an import error), so a ``cognirepo`` subcommand
    could not be trusted to record it. ``--root`` makes a repo's very first commit visible to
    ``diff-tree`` (it lists nothing for a root commit without it). The store is ``.cognirepo`` in the repo root, else
    ``$COGNIREPO_DIR``, else ``~/.cognirepo``. Still backgrounded: the commit is never delayed.

    ``post-checkout`` / ``post-merge`` / ``post-rewrite`` (branch switch, pull/merge, rebase) keep
    the index in step with the files on disk: ``index-repo --files`` over what changed between the
    two commits, deletions included (they are tombstoned, COGNIREPO-169). A change touching more
    than ``_HOOK_FULL_REINDEX_FILES`` files runs a full ``index-repo`` instead of a huge argument
    list. A file checkout (``git checkout -- f``) is not a branch switch and is ignored.
    """
    if event == "post-commit":
        compute = (
            "changed=$(git diff-tree --root --no-commit-id -r --name-only HEAD \\\n"
            f"  | grep -E '{_hook_ext_regex()}')\n"
        )
    else:
        if event == "post-checkout":
            # $1 old HEAD, $2 new HEAD, $3 1 = branch checkout, 0 = file checkout
            cond = "[ \"$3\" = 1 ] && [ \"$1\" != \"$2\" ]"
            span = "\"$1\" \"$2\""
        elif event == "post-merge":
            cond = "true"
            span = "ORIG_HEAD HEAD"
        else:   # post-rewrite: $1 is "rebase" or "amend"; amend already ran post-commit
            cond = "[ \"$1\" = rebase ]"
            span = "ORIG_HEAD HEAD"
        # No `exit` here: the block may sit in a hook that has the user's own commands after it.
        compute = (
            "changed=\n"
            f"if {cond}; then\n"
            f"  changed=$(git diff --name-only --no-renames {span} 2>/dev/null \\\n"
            f"    | grep -E '{_hook_ext_regex()}')\n"
            "fi\n"
        )
    run = (
        "if [ \"$(echo \"$changed\" | wc -w | tr -d ' ')\" -gt " + str(_HOOK_FULL_REINDEX_FILES) + " ]; then\n"
        "        cognirepo index-repo . --no-watch --no-embed --auto 2>&1\n"
        "      else\n"
        "        cognirepo index-repo --files $changed --no-watch --no-embed 2>&1\n"
        "      fi\n"
    )
    return (
        _HOOK_SENTINEL_START + "\n"
        + compute
        + "if [ -n \"$changed\" ]; then\n"
        "  (\n"
        "    d=.cognirepo; [ -d \"$d\" ] || d=\"${COGNIREPO_DIR:-$HOME/.cognirepo}\"\n"
        "    mkdir -p \"$d\" 2>/dev/null\n"
        "    log=\"$d/hook.log\"\n"
        "    if [ -f \"$log\" ] && [ \"$(wc -c < \"$log\" | tr -d ' ')\" -gt 262144 ]; then mv -f \"$log\" \"$log.1\"; fi\n"
        "    {\n"
        f"      echo \"--- $(date -u +%Y-%m-%dT%H:%M:%SZ) {event} $(git rev-parse --short HEAD 2>/dev/null)\"\n"
        f"      {run}"
        "      rc=$?\n"
        "      echo \"exit=$rc\"\n"
        "    } >> \"$log\" 2>&1\n"
        "    printf 'ts=%s\\nexit=%s\\nfiles=%s\\n' \"$(date -u +%Y-%m-%dT%H:%M:%SZ)\" \"$rc\" "
        "\"$(echo \"$changed\" | wc -w | tr -d ' ')\" > \"$d/hook.last\"\n"
        "  ) &\n"
        "fi\n"
        + _HOOK_SENTINEL_END + "\n"
    )


def _cmd_repos(args) -> int:
    """``cognirepo repos list|add|scan`` — manage the registry behind ``GET /api/v1/repos`` (#210)."""
    from core.config import repo_registry  # pylint: disable=import-outside-toplevel
    cmd = getattr(args, "repos_command", None) or "list"
    if cmd == "list":
        rows = repo_registry.known_repos()
        if not rows:
            print("No repos registered yet. Run `cognirepo init` in a repo, or `cognirepo repos scan --root DIR`.")
        for row in rows:
            print(f"{row['path']}\t{'org' if row.get('source') == 'org' else 'registered'}\t{row.get('last_seen', '-')}")
        return 0
    if cmd == "add":
        path = os.path.abspath(args.path)
        if not os.path.isdir(path):
            print(f"repos add: not a directory: {path}. Run: cognirepo repos add /path/to/repo", file=sys.stderr)
            return 1
        path = repo_registry.root_of(path)
        if not repo_registry.is_initialised(path):
            print(f"repos add: {path} has no CogniRepo store (run `cognirepo init` there first).", file=sys.stderr)
            return 1
        repo_registry.register_repo(path)
        print(f"registered {path}")
        return 0
    if cmd == "scan":
        root = os.path.abspath(args.root)
        if not os.path.isdir(root):
            print(f"repos scan: not a directory: {root}", file=sys.stderr)
            return 1
        found = repo_registry.scan(root, depth=max(0, min(int(args.depth), 8)))
        for path in found:
            if not args.dry_run:
                repo_registry.register_repo(path)
            print(("would register " if args.dry_run else "registered ") + path)
        print(f"{len(found)} repo(s) found under {root}")
        return 0
    return 2


def _cmd_agents(args) -> int:
    """``cognirepo agents list|enable|disable|probe`` — agent CLIs usable as routing backends."""
    from intelligence.orchestrator import provider_status as ps  # pylint: disable=import-outside-toplevel
    cmd = getattr(args, "agents_command", None) or "list"
    if cmd == "enable":
        ok, msg = ps.enable_agent(args.name, accept_terms_risk=args.accept_terms_risk)
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    if cmd == "disable":
        ok, msg = ps.disable_agent(args.name)
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    if cmd == "probe":
        names = [args.name] if args.name else [n for n, c in ps.cli_settings().items() if c.get("enabled")]
        if not names:
            print("No agent CLI is enabled. Run `cognirepo agents enable <name>` first.", file=sys.stderr)
            return 1
        code = 0
        for name in names:
            ready, detail = ps.probe_agent(name, timeout=args.timeout)
            print(f"{name}: {'ready' if ready else 'NOT ready' if ready is False else 'inconclusive'} — {detail}")
            code = code or (0 if ready else 1)
        return code
    if cmd != "list":
        return 2
    rows = ps.detect_cli_agents()
    if getattr(args, "json", False):
        print(json.dumps([r.to_dict() for r in rows], indent=2))
        return 0
    ready_txt = {True: "yes", False: "no", None: "unknown"}
    print(f"{'AGENT':<8} {'INSTALLED':<10} {'ENABLED':<8} {'READY':<8} VERSION")
    for r in rows:
        print(f"{r.name:<8} {'yes' if r.installed else 'no':<10} {'yes' if r.enabled else 'no':<8} "
              f"{ready_txt[r.ready] if r.installed else '-':<8} {r.version or '-'}")
    if any(r.installed for r in rows):
        print("\nOnly enabled CLIs are used for routing (`cognirepo agents enable <name>`). "
              "Listing made no model call and spent no quota.")
    else:
        print("\nNo agent CLI found on PATH.")
    return 0


def _cmd_models(args) -> int:
    """``cognirepo models refresh|list|clear`` — opt-in model discovery. Only ``refresh`` uses the network."""
    from intelligence.orchestrator import model_discovery as md  # pylint: disable=import-outside-toplevel
    from intelligence.orchestrator.classifier import default_model_for, resolve_model  # pylint: disable=import-outside-toplevel
    cmd = getattr(args, "models_command", None) or "list"
    provider = getattr(args, "provider", None)
    if cmd == "clear":
        ok = md.clear_cache(provider)
        print(f"Cleared cached models for {provider or 'all providers'}." if ok else "Could not update the cache.")
        return 0 if ok else 1
    if cmd == "refresh":
        try:
            with open(get_path("config.json"), encoding="utf-8") as fh:
                tiers = (json.load(fh).get("model_overrides") or {}).get("tiers") or {}
        except Exception:  # pylint: disable=broad-except
            tiers = {}
        report = md.refresh([provider] if provider else None, timeout=args.timeout, tier_overrides=tiers)
        for name, r in report.items():
            line = f"{name:<10} {r['status']:<9}"
            print(line + (f" {r['count']} models ({r['detail']})" if r["status"] == "ok" else f" {r['detail']}"))
        if not any(r["status"] != "no_key" for r in report.values()):
            print("No API key set for any provider; nothing to refresh.", file=sys.stderr)
            return 1
        return 0 if all(r["status"] in ("ok", "no_key") for r in report.values()) else 1
    if cmd != "list":
        return 2
    out: dict = {}
    for name in ([provider] if provider else md.PROVIDERS):
        entry = md.load_entry(name)
        if entry is None:
            continue
        fresh = md.entry_is_fresh(name, entry)
        if not fresh and not getattr(args, "stale", False):
            continue
        effective = {}
        for tier in ("STANDARD", "COMPLEX", "EXPERT"):
            base = default_model_for(name, tier)
            chosen = resolve_model(name, tier, base) if fresh else base
            effective[tier] = {"model": chosen,
                               "source": "discovered" if chosen != base else ("default" if chosen else "none")}
        out[name] = {"fetched_at": entry.get("fetched_at"), "fresh": fresh, "models": entry["models"],
                     "denied": entry.get("denied", []), "effective": effective}
    if getattr(args, "json", False):
        print(json.dumps(out, indent=2))
        return 0
    if not out:
        print("No cached models. Run `cognirepo models refresh` (needs an API key; it is the only network call).")
        return 0
    for name, info in out.items():
        print(f"{name}  fetched {info['fetched_at']}  {'fresh' if info['fresh'] else 'STALE (ignored)'}")
        for row in info["models"]:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                continue  # hand-edited cache: skip a malformed row rather than traceback
            mark = "  denied" if row["id"] in info["denied"] else ""
            print(f"  {row['id']:<44} {row.get('tier') or 'unassigned':<10}{mark}")
        print("  would use: " + ", ".join(f"{t} -> {v['model'] or 'no model'} ({v['source']})"
                                          for t, v in info["effective"].items()))
        if name == "gateway" and any(not v["model"] for v in info["effective"].values()):
            print("  a gateway lists every vendor, so no model is picked on its own: set COGNIREPO_GATEWAY_PREFER to an id "
                  "prefix (e.g. anthropic/) or pin one under model_overrides.pin.gateway.<TIER> in .cognirepo/config.json")
    return 0


def _cmd_install_hooks() -> int:
    """Write the git hooks that keep the index in step with the files on disk.

    ``post-commit`` reindexes what a commit changed; ``post-checkout`` / ``post-merge`` /
    ``post-rewrite`` do the same after a branch switch, pull/merge or rebase, so the index does
    not stay on the previous branch's files.
    """
    import re  # pylint: disable=import-outside-toplevel
    git_dir = _find_git_dir()
    if git_dir is None:
        print("install-hooks: not a git repository (no .git/ found).")
        return 1
    hooks_dir = git_dir / "hooks"
    hooks_dir.mkdir(exist_ok=True)
    for event in _HOOK_EVENTS:
        hook_file = hooks_dir / event
        block = _hook_block(event)
        if hook_file.exists():
            content = hook_file.read_text(encoding="utf-8")
            if _HOOK_SENTINEL_START in content:
                if block in content:
                    print(f"install-hooks: cognirepo block already present in {event}.")
                    continue
                # An older block (e.g. a stale extension list) — replace it in place so
                # re-running install-hooks picks up new languages (COGNIREPO-154).
                content = re.sub(
                    re.escape(_HOOK_SENTINEL_START) + r".*?" + re.escape(_HOOK_SENTINEL_END) + r"\n?",
                    lambda _m, _b=block: _b,
                    content,
                    flags=re.DOTALL,
                )
                hook_file.write_text(content, encoding="utf-8")
                print(f"install-hooks: updated cognirepo block in {hook_file}")
                continue
            hook_file.write_text(content.rstrip("\n") + "\n\n" + block, encoding="utf-8")
        else:
            hook_file.write_text("#!/bin/sh\n" + block, encoding="utf-8")
        hook_file.chmod(0o755)
        print(f"install-hooks: wrote {event} hook → {hook_file}")
    return 0


def _cmd_uninstall_hooks() -> int:
    """Remove the cognirepo block from every hook ``install-hooks`` writes."""
    import re as _re  # pylint: disable=import-outside-toplevel
    git_dir = _find_git_dir()
    if git_dir is None:
        print("uninstall-hooks: not a git repository.")
        return 1
    found = False
    for event in _HOOK_EVENTS:
        hook_file = git_dir / "hooks" / event
        if not hook_file.exists():
            continue
        content = hook_file.read_text(encoding="utf-8")
        if _HOOK_SENTINEL_START not in content:
            continue
        found = True
        # Remove block between sentinels (inclusive)
        cleaned = _re.sub(
            r"\n*" + _re.escape(_HOOK_SENTINEL_START) + r".*?" + _re.escape(_HOOK_SENTINEL_END) + r"\n?",
            "",
            content,
            flags=_re.DOTALL,
        ).rstrip("\n") + "\n"
        if cleaned.strip() in ("", "#!/bin/sh"):
            hook_file.unlink()
            print(f"uninstall-hooks: removed {event} hook entirely ({hook_file})")
        else:
            hook_file.write_text(cleaned, encoding="utf-8")
            print(f"uninstall-hooks: removed cognirepo block from {hook_file}")
    if not found:
        print("uninstall-hooks: cognirepo block not found.")
    return 0


def _cmd_update_directives() -> int:
    """Regenerate all agent directive files from the current STD_PROMPTS templates.

    Detects which agents are present in the project and re-runs setup_mcp for each,
    refreshing CLAUDE.md, COGNIREPO.md, .cursor/rules/cognirepo.mdc, and
    .github/copilot-instructions.md with the latest template content. The user's own text in the
    Markdown files is kept.
    """
    import shutil  # pylint: disable=import-outside-toplevel
    from pathlib import Path  # pylint: disable=import-outside-toplevel
    from interface.cli.init_project import setup_mcp  # pylint: disable=import-outside-toplevel
    from core.config.paths import get_cognirepo_dir  # pylint: disable=import-outside-toplevel

    cwd = os.getcwd()

    # Load project name from config if available
    project_name = os.path.basename(cwd)
    try:
        cfg_path = os.path.join(get_cognirepo_dir(), "config.json")
        with open(cfg_path, encoding="utf-8") as _f:
            _cfg = json.load(_f)
        project_name = _cfg.get("project_name", project_name)
    except Exception:  # pylint: disable=broad-except
        pass

    # Detect which agents are present
    agents: list[str] = []
    if shutil.which("claude") or Path(cwd).joinpath(".claude").exists():
        agents.append("claude")
    if shutil.which("gemini") or Path(cwd).joinpath(".gemini").exists():
        agents.append("gemini")
    if Path(cwd).joinpath(".cursor").exists():
        agents.append("cursor")
    if Path(cwd).joinpath(".github").exists():
        agents.append("copilot")
    if Path(cwd).joinpath(".vscode").exists():
        agents.append("vscode")

    if not agents:
        # Default: regenerate claude (always useful) and any that have existing dirs
        agents = ["claude"]

    print(f"update-directives: regenerating for agents: {', '.join(agents)}")
    setup_mcp(agents, project_name=project_name, project_path=cwd)
    print("update-directives: done.")
    return 0


# ── list helpers ──────────────────────────────────────────────────────────────

def _cmd_list_mcp() -> None:
    """Print MCP server registrations from all known config locations."""
    from interface.tools.agent_clients import MCP_SOURCES  # pylint: disable=import-outside-toplevel
    found_any = False
    for label, path, key in [(lbl, os.path.expanduser(p), k) for lbl, p, k, _client in MCP_SOURCES
                             if lbl != "Gemini CLI ~/.gemini/settings.json"]:
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            servers = data.get(key, {})
            if not servers:
                continue
            print(f"\n{label}:")
            for name, entry in servers.items():
                cmd = entry.get("command", "")
                args_str = " ".join(str(a) for a in entry.get("args", []))
                print(f"  {name}: {cmd} {args_str}")
            found_any = True
        except (json.JSONDecodeError, OSError):
            pass
    if not found_any:
        print("No MCP server registrations found. Run: cognirepo init")


def _cmd_list_orgs() -> None:
    """Show all orgs with repos and projects, flagging missing paths."""
    from core.config.orgs import list_orgs  # pylint: disable=import-outside-toplevel
    orgs = list_orgs()
    if not orgs:
        print("No organizations found. Run: cognirepo org create <name>")
        return
    for org_name, data in orgs.items():
        org_id = data.get("id", "no-id")
        print(f"\nOrg: {org_name}  (id: {org_id})")
        for repo in data.get("repos", []):
            status = "ok" if os.path.isdir(repo) else "MISSING"
            print(f"  [{status}] {repo}")
        for proj_name, proj in data.get("projects", {}).items():
            desc = f"  — {proj['description']}" if proj.get("description") else ""
            print(f"  project: {proj_name}{desc}")
            for repo in proj.get("repos", []):
                status = "ok" if os.path.isdir(repo) else "MISSING"
                print(f"    [{status}] {repo}")


# ── delete helpers ────────────────────────────────────────────────────────────

def _strip_cognirepo_from_json(path: str, key: str) -> None:
    """Remove cognirepo MCP entries from a JSON config file."""
    if not os.path.exists(path):
        return
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        servers = data.get(key, {})
        to_remove = [k for k in servers if "cognirepo" in k.lower()]
        if to_remove:
            for k in to_remove:
                del servers[k]
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            print(f"  Removed cognirepo entries from {path}")
    except (json.JSONDecodeError, OSError):
        pass


def _remove_all_mcp_entries(repo_paths) -> None:
    """Strip cognirepo MCP server entries from all config files in given repos + global."""
    per_repo_configs = [
        (".mcp.json",              "mcpServers"),
        (".claude/settings.json",  "mcpServers"),
        (".cursor/mcp.json",       "mcpServers"),
        (".vscode/mcp.json",       "servers"),
    ]
    for repo in repo_paths:
        for rel, key in per_repo_configs:
            _strip_cognirepo_from_json(os.path.join(repo, rel), key)
    _strip_cognirepo_from_json(os.path.expanduser("~/.claude.json"), "mcpServers")


def _cmd_delete(args) -> None:
    """Handle the `cognirepo delete` command in all its modes."""
    import shutil  # pylint: disable=import-outside-toplevel
    import pathlib  # pylint: disable=import-outside-toplevel
    from core.config.orgs import (  # pylint: disable=import-outside-toplevel
        delete_org,
        delete_project,
        list_orgs,
        unlink_repo_from_all_orgs,
    )
    from core.config.paths import get_global_dir  # pylint: disable=import-outside-toplevel

    def _confirm(msg: str) -> bool:
        if args.yes:
            return True
        try:
            ans = input(f"{msg} [y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return False
        return ans in ("y", "yes")

    # ── --all: delete everything ──────────────────────────────────────────────
    if args.all:
        # Step 1: filesystem scan — find every .cognirepo/ under ~
        # Skip common noise dirs to keep scan fast.
        _SKIP_DIRS = {
            "node_modules", ".git", "__pycache__", ".tox", ".mypy_cache",
            "venv", ".venv", "env", ".env", "dist", "build", ".cache",
        }
        print("Scanning for .cognirepo directories under ~ …")
        found_dirs: list[str] = []
        scan_root = os.path.expanduser("~")
        for dirpath, dirnames, _ in os.walk(scan_root, topdown=True):
            # Collect .cognirepo hits before pruning.
            if ".cognirepo" in dirnames:
                found_dirs.append(os.path.join(dirpath, ".cognirepo"))
            # Prune traversal: skip noise dirs AND don't descend into .cognirepo itself.
            dirnames[:] = [
                d for d in dirnames
                if d not in _SKIP_DIRS and d != ".cognirepo"
            ]

        from core.config.paths import get_global_dir  # pylint: disable=import-outside-toplevel
        global_dir = get_global_dir()
        if os.path.isdir(global_dir) and global_dir not in found_dirs:
            found_dirs.append(global_dir)

        if not found_dirs:
            print("No .cognirepo directories found.")
        else:
            print(f"\nFound {len(found_dirs)} .cognirepo location(s):")
            for d in found_dirs:
                print(f"  {d}")

        if not _confirm(
            f"\nThis will delete all {len(found_dirs)} .cognirepo dirs above, "
            "~/.cognirepo/ global store, and all cognirepo MCP config entries. Continue?"
        ):
            print("Aborted.")
            return

        # Collect parent dirs for MCP config cleanup.
        all_repos: set = set(os.path.dirname(d) for d in found_dirs
                             if os.path.basename(d) == ".cognirepo")

        for d in found_dirs:
            shutil.rmtree(d, ignore_errors=True)
            print(f"  Deleted {d}")

        # global_dir may already be deleted above; rmtree is idempotent via ignore_errors
        if os.path.isdir(global_dir):
            shutil.rmtree(global_dir, ignore_errors=True)
            print(f"  Deleted {global_dir}")

        _remove_all_mcp_entries(all_repos)
        print("All CogniRepo traces removed.")
        return

    # ── --org: delete org + all its projects ─────────────────────────────────
    if args.org:
        org_name = args.org
        orgs = list_orgs()
        if org_name not in orgs:
            print(f"Org '{org_name}' not found.")
            return
        if not _confirm(f"Delete org '{org_name}' and all its shared memory paths?"):
            print("Aborted.")
            return
        # Remove the registry entry under the lock first, then delete folders
        # after it is released (a failed rmtree must not keep the entry alive).
        shared_paths = delete_org(org_name)
        for smp in shared_paths:
            p = pathlib.Path(smp).expanduser()
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
                print(f"  Deleted {p}")
        print(f"Deleted org '{org_name}' from orgs.json.")
        return

    # ── named project ─────────────────────────────────────────────────────────
    if args.project_name:
        project_org = None
        for org_name, org_data in list_orgs().items():
            if args.project_name in org_data.get("projects", {}):
                project_org = org_name
                break
        if project_org is None:
            print(f"Project '{args.project_name}' not found in any org.")
            return
        if not _confirm(
            f"Delete shared memory for project '{project_org}/{args.project_name}' "
            "and unlink all repos?"
        ):
            print("Aborted.")
            return
        # Remove the registry entry under the lock first, then delete the folder
        # after it is released (a failed rmtree must not keep the entry alive).
        # Scope the delete to the org we prompted for, so a project that moved
        # (or a same-named project in another org) is never removed by mistake.
        org_name, shared_paths = delete_project(args.project_name, project_org)
        if org_name is None:
            print(
                f"Project '{args.project_name}' not found in org '{project_org}'."
            )
            return
        for smp in shared_paths:
            p = pathlib.Path(smp).expanduser()
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
                print(f"  Deleted {p}")
        print(f"Deleted project '{org_name}/{args.project_name}' from orgs.json.")
        return

    # ── no args: delete local .cognirepo/ + unlink from all orgs ─────────────
    cwd = os.getcwd()
    local_dir = os.path.join(cwd, ".cognirepo")
    if os.path.isdir(local_dir):
        if not _confirm(f"Delete {local_dir} and unlink from all orgs?"):
            print("Aborted.")
            return
        shutil.rmtree(local_dir, ignore_errors=True)
        print(f"  Deleted {local_dir}")
    else:
        print(f"No local .cognirepo/ found in {cwd}.")

    abs_cwd = os.path.abspath(cwd)
    if unlink_repo_from_all_orgs(abs_cwd):
        print(f"  Unlinked {abs_cwd} from orgs.json.")


from core.config.lock import LockTimeout, busy_message  # noqa: E402  (module-level so main() can name them)

#: These treat the current directory as the repo root: they must not resolve to a parent repo's store from a
#: subdirectory (COG-92).
_CWD_ONLY_COMMANDS = frozenset({"init", "setup", "index-repo", "watch", "insights", "ui", "daemon"})

#: These do not move to the repo root. ``serve`` moves itself (it has ``--project-dir``), ``export-spec`` writes
#: into the current directory (#304), ``delete`` removes ``./.cognirepo``, and ``org`` / ``repos`` take repo paths.
_KEEP_CWD_COMMANDS = _CWD_ONLY_COMMANDS | {"serve", "export-spec", "delete", "org", "repos"}


def _enter_repo_root(args) -> None:
    """Run a command that found an enclosing repo's store from that repo's root, like git does (COG-92).

    Finding the store is not enough: index keys and ``git status`` paths are relative to the directory that
    holds it, so anything that walks, writes or names "the repo" through the cwd has to start there. A no-op
    for a ``COGNIREPO_DIR`` / global store. Paths the user typed stay relative to where they typed them.
    """
    from core.config.paths import get_cognirepo_dir, repo_root_for  # pylint: disable=import-outside-toplevel
    start = os.getcwd()
    root = repo_root_for(start, get_cognirepo_dir())
    if root == start:
        return
    if getattr(args, "scope", None):  # summarize --scope
        args.scope = os.path.abspath(args.scope.replace("\\", os.sep))
    if args.command == "seed" and args.path != ".":
        args.path = os.path.abspath(args.path)
    if args.command == "benchmark" and os.environ.get("COGNIREPO_DIR"):
        # Keep a relative store such as ../.cognirepo anchored to the caller's directory.
        os.environ["COGNIREPO_DIR"] = os.path.abspath(os.environ["COGNIREPO_DIR"])
    os.chdir(root)

#: Commands that only exist to configure or test calling a model. `cognirepo ask` answers from the local index and
#: no longer routes to a model (#269), so nothing uses their output; they are scheduled for removal.
_MODEL_STACK_COMMANDS = frozenset({"models", "agents", "test-connection", "setup-env"})
_MODEL_STACK_DEPRECATION = (
    "note: `cognirepo {cmd}` is deprecated since 2.6.0 and will be removed in a later release. CogniRepo does not call a "
    "model itself: `cognirepo ask` answers from the local index, so model API keys, agent-CLI backends and "
    "model lists are no longer used by anything."
)


def _positive_int(value: str) -> int:
    """Parse a positive integer for an argparse option."""
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid int value: {value!r}") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _valid_since(value: str) -> str:
    """Validate a positive time window or ISO date for --since."""
    from interface.tools.git_utils import validate_since  # pylint: disable=import-outside-toplevel

    try:
        return validate_since(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def main():
    """CLI entry point — parse args and route to commands."""
    # pylint: disable=too-many-locals, too-many-branches, too-many-statements
    # pylint: disable=too-many-return-statements
    # pylint: disable=import-outside-toplevel
    # A legacy console code page (Windows cp1252, a piped stdout) cannot encode the arrows and check marks the
    # CLI prints, and the resulting UnicodeEncodeError aborted `init` and `index-repo`. Substitute instead of
    # crashing; UTF-8 terminals are unaffected. (Reconfiguring only the error handler leaves JSON-RPC alone.)
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
    from data.memory.embeddings import EmbeddingModelUnavailable
    try:
        _main()
    except EmbeddingModelUnavailable as exc:
        # no cached model and no network: one actionable line instead of fastembed's traceback (#500)
        print(f"cognirepo: {exc}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nInterrupted, closing gracefully.")
        # 130 = 128 + SIGINT, what a shell reports for an interrupted command. Exit 0 told `cmd && next` and CI
        # that an interrupted command had succeeded (#276). Commands that stop on Ctrl-C by design (`watch`, the
        # daemon, the metrics server) handle it themselves and never get here.
        sys.exit(130)
    except LockTimeout as exc:
        # another cognirepo process holds a store lock: a retryable condition, not a crash
        print(f"cognirepo: {busy_message(exc)}", file=sys.stderr)
        sys.exit(75)  # EX_TEMPFAIL


def _main():
    from dotenv import load_dotenv, find_dotenv
    # usecwd=True: resolve .env from the USER'S project directory upward.
    # The default resolves relative to this source file — which loaded the
    # cognirepo package checkout's own .env for every command on the machine
    # (and never the project's .env for pip installs).
    load_dotenv(find_dotenv(usecwd=True))

    # Show custom help if -h/--help is the first argument (before argparse runs)
    if len(sys.argv) == 1 or (len(sys.argv) == 2 and sys.argv[1] in ("-h", "--help")):
        _print_help()
        sys.exit(0)

    parser = argparse.ArgumentParser(
        prog="cognirepo",
        add_help=False,             # we handle -h ourselves via _print_help()
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    # global flags
    parser.add_argument(
        "-h", "--help",
        action="store_true",
        default=False,
        help="Show help and exit.",
    )
    from interface.cli import __version__ as _cli_version  # pylint: disable=import-outside-toplevel
    parser.add_argument(
        "-V", "--version",
        action="version",
        version=f"%(prog)s {_cli_version}",
        help="Show version and exit.",
    )
    sub = parser.add_subparsers(dest="command")

    # init
    p_init = sub.add_parser("init", help="Scaffold .cognirepo/ and config")
    p_init.add_argument(
        "--no-index",
        action="store_true",
        default=False,
        help="Skip the index-repo prompt (useful for scripting).",
    )
    p_init.add_argument(
        "--no-graph",
        action="store_true",
        default=False,
        help=(
            "Disable knowledge-graph building entirely. "
            "For repos >10k files, a lightweight graph (entry-point symbols only, w≥0.75) "
            "is built automatically — use --no-graph to disable even that."
        ),
    )
    p_init.add_argument(
        "--daemon", "-d",
        action="store_true",
        default=False,
        help="Run the file watcher in the background as a daemon.",
    )
    p_init.add_argument(
        "--non-interactive",
        action="store_true",
        default=False,
        help="Use all defaults without prompting (for CI/scripted setup).",
    )
    p_init.add_argument(
        "--parent-repo",
        default=None,
        metavar="PATH",
        help="Link this repo as a child of the given parent repo path in the org graph.",
    )
    p_init.add_argument(
        "--no-link",
        action="store_true",
        default=False,
        help="Skip org graph linking (standalone repo, no parent).",
    )
    p_init.add_argument(
        "--service-type",
        default=None,
        metavar="TYPE",
        help="Microservice type: rest_api | grpc | worker | frontend | library | other.",
    )
    p_init.add_argument(
        "--port",
        type=int,
        default=None,
        metavar="PORT",
        help="Port this service listens on (stored in org graph metadata).",
    )
    p_init.add_argument(
        "--api-base-url",
        default=None,
        metavar="URL",
        help="Base URL or path prefix for this service's API (e.g. /api/v1).",
    )

    # serve
    p_serve = sub.add_parser("serve", help="Start the MCP stdio server")
    p_serve.add_argument(
        "--project-dir",
        nargs="?",
        const=".",
        default=None,
        metavar="DIR",
        help=(
            "Lock this MCP server instance to a specific project directory. "
            "All tools read/write storage inside DIR. "
            "Omit to use current directory (or global storage if not found). "
            "Required when Claude has multiple projects open simultaneously "
            "so each connector sees only its own data."
        ),
    )

    # store-memory
    p_store = sub.add_parser("store-memory", help="Save a semantic memory")
    p_store.add_argument("text")
    p_store.add_argument("--source", default="", help="Origin label")
    p_store.add_argument("--global", dest="global_scope", action="store_true",
                         help="Save to ~/.cognirepo/ user store (cross-project)")

    # retrieve-memory
    p_ret = sub.add_parser("retrieve-memory", help="Semantic similarity search")
    p_ret.add_argument("query")
    p_ret.add_argument("--top-k", type=_positive_int, default=5,
                       help="Maximum result count (positive integer, default %(default)s)")
    p_ret.add_argument("--global", dest="global_scope", action="store_true",
                       help="Search ~/.cognirepo/ user store instead of project store")
    p_ret.add_argument("--include-archived", action="store_true",
                       help="Also list memories moved out by `prune --archive` (keyword match, "
                            "marked archived)")

    # user-prefs
    p_prefs = sub.add_parser("user-prefs", help="View/set global user preferences (~/.cognirepo/)")
    p_prefs.add_argument("--set", nargs=2, metavar=("KEY", "VALUE"),
                         help="Set a preference: --set key value")
    p_prefs.add_argument("--behaviour", action="store_true",
                         help="Show auto-tracked behaviour pattern counts")

    # search-docs
    p_search = sub.add_parser("search-docs", help="Full-text search in .md docs")
    p_search.add_argument("query")

    # log-episode
    p_log = sub.add_parser("log-episode", help="Append an episodic event")
    p_log.add_argument("event")
    p_log.add_argument("--meta", default="{}", metavar="JSON",
                       help="JSON metadata object (default: {})")

    # history
    p_hist = sub.add_parser("history", help="Print recent episodic events")
    p_hist.add_argument("--limit", type=int, default=20)

    # ── graph / symbol queries (COGNIREPO-D-D) ────────────────────────────────
    # These six were advertised in the CLI banner but never registered, so every
    # one of them exited 2 with "invalid choice". They dispatch to the exact
    # functions the MCP tools use, so CLI and MCP cannot drift.
    p_epi = sub.add_parser("episodic-search", help="Keyword search in episodic event history")
    p_epi.add_argument("query")
    p_epi.add_argument("--limit", type=int, default=10)

    p_lsym = sub.add_parser("lookup-symbol", help="Find where a function/class is defined")
    p_lsym.add_argument("name")
    p_lsym.add_argument("--include-org", action="store_true",
                        help="Also search sibling repos in the same organization")

    p_who = sub.add_parser("who-calls", help="Trace callers of a function in the call graph")
    p_who.add_argument("function")

    p_sub = sub.add_parser("subgraph", help="Knowledge-graph neighbourhood for an entity")
    p_sub.add_argument("entity")
    p_sub.add_argument("--depth", type=int, default=2)

    sub.add_parser("graph-stats", help="Node/edge count and health of the knowledge graph")

    # graph (COGNIREPO-201) — integrity maintenance, separate from graph-stats above
    p_graph = sub.add_parser("graph", help="Knowledge-graph integrity maintenance")
    graph_sub = p_graph.add_subparsers(dest="graph_command")
    p_graph_repair = graph_sub.add_parser(
        "repair",
        help="Prune dangling file nodes from the knowledge graph (dry-run by default)",
    )
    p_graph_repair.add_argument(
        "--apply", action="store_true",
        help="Actually prune (default: dry-run report only)",
    )
    p_graph_restore = graph_sub.add_parser(
        "restore",
        help="List quarantined graph files and restore the best recoverable one (dry-run by default)",
    )
    p_graph_restore.add_argument("--apply", action="store_true", help="Actually restore")
    p_graph_restore.add_argument(
        "--force", action="store_true",
        help="Replace a graph.pkl that is itself readable (it is kept as graph.pkl.replaced-<ts>)",
    )
    p_graph_backend = graph_sub.add_parser(
        "backend",
        help="Show which graph store is in use (networkx pickle or SQLite), why, and which one to prefer",
    )
    p_graph_backend.add_argument("--json", action="store_true", help="Machine-readable output")
    p_graph_migrate = graph_sub.add_parser(
        "migrate",
        help="Move the knowledge graph between the networkx and SQLite backends (either way) and switch to it",
    )
    p_graph_migrate.add_argument("--to", required=True, choices=["networkx", "sqlite"],
                                 help="Backend to move the graph to")
    p_graph_migrate.add_argument("--dry-run", action="store_true",
                                 help="Show what would happen (sizes, memory, what is set aside); change nothing")
    p_graph_migrate.add_argument("--replace", action="store_true",
                                 help="Set an existing graph of the target backend aside (.replaced-<ts>) and replace it")
    p_graph_migrate.add_argument("--stop-watcher", action="store_true",
                                 help="Stop this repo's background watcher during the copy and restart it afterwards")
    p_graph_migrate.add_argument("--json", action="store_true", help="JSON progress lines and a JSON result")
    p_graph_prune = graph_sub.add_parser(
        "prune-quarantine",
        help="Remove quarantined graph files that are genuinely unreadable and old (dry-run by default)",
    )
    p_graph_prune.add_argument("--days", type=float, default=30.0,
                               help="Keep unreadable quarantines newer than this many days (default 30)")
    p_graph_prune.add_argument("--apply", action="store_true", help="Actually remove")

    p_mcpset = sub.add_parser("mcp-setup", help="Re-run MCP integration (Claude / Gemini / Cursor)")
    p_mcpset.add_argument("--target", action="append", dest="targets",
                          choices=["claude", "gemini", "cursor", "vscode"],
                          help="Repeatable; defaults to claude")
    p_mcpset.add_argument("--global", dest="global_scope", action="store_true",
                          help="Also register the server user-wide, not just this project")

    # index-repo
    p_idx = sub.add_parser("index-repo", help="AST-index a codebase for hybrid retrieval")
    p_idx.add_argument(
        "path", nargs="?", default=".",
        help="Repo root to index (default: current dir). Uses that directory's .cognirepo/"
    )
    p_idx.add_argument(
        "--no-embed",
        action="store_true",
        default=False,
        help="Skip FAISS embedding (AST/symbol index only). Faster; useful in CI or first-pass indexing.",
    )
    p_idx.add_argument(
        "--no-graph",
        action="store_true",
        default=False,
        help=(
            "Disable knowledge-graph building entirely. "
            "For repos >10k files, a lightweight graph (w≥0.75 symbols only) is built by default. "
            "Use --no-graph to skip graph completely (slightly faster, lower peak RAM)."
        ),
    )
    p_idx.add_argument(
        "--auto",
        action="store_true",
        default=False,
        help=argparse.SUPPRESS,
    )
    p_idx.add_argument(
        "--no-watch",
        action="store_true",
        default=False,
        help="Exit immediately after indexing without starting the file watcher (useful in CI).",
    )
    p_idx.add_argument(
        "--daemon", "-d",
        action="store_true",
        default=False,
        help="Run the file watcher in the background as a daemon.",
    )
    p_idx.add_argument(
        "--files",
        nargs="+",
        metavar="FILE",
        default=None,
        help=(
            "Re-index specific files only (absolute paths, or relative to PATH). "
            "Skips full repo walk — useful for git hooks and CI incremental runs."
        ),
    )
    p_idx.add_argument(
        "--changed-only",
        action="store_true",
        default=False,
        help=(
            "Re-index everything changed since the last index: uncommitted edits "
            "(git diff --name-only HEAD + untracked files) plus every file touched by "
            "commits made after the commit recorded by the last successful index "
            "(index/last_indexed.json commit_sha, else index/manifest.json git_commit). "
            "When that commit is missing, no longer resolves, or is not an ancestor of "
            "HEAD, and no source file changed in the working tree, the last commit is "
            "used (HEAD~1..HEAD). Ideal for post-commit hooks."
        ),
    )
    p_idx.add_argument(
        "--tier",
        choices=["1", "2", "all"],
        default=None,
        metavar="TIER",
        help=(
            "Indexing tier: '1' = high-weight files only (fast bootstrap, queues rest); "
            "'2' = resume background Tier 2 pass; 'all' = full index regardless of size. "
            "Default: auto (tiered for large repos ≥10k files, full for small)."
        ),
    )
    p_idx.add_argument(
        "--remove-lock",
        metavar="LOCK_PATH",
        default=None,
        help="Delete the file at LOCK_PATH after indexing (used by background reindex to release the lock).",
    )

    # benchmark
    p_bench = sub.add_parser("benchmark", help="Run quantitative value benchmarks")
    p_bench.add_argument("--json", action="store_true", help="Output raw JSON instead of report")
    p_bench.add_argument("--compare", action="store_true", help="Compare with previous run")

    # migrate-config
    p_migrate = sub.add_parser(
        "migrate-config",
        help="Rename deprecated tier names in .cognirepo/config.json (FAST→STANDARD etc.)",
    )
    p_migrate.add_argument(
        "--dry-run", action="store_true",
        help="Preview changes without writing anything",
    )

    # export-spec
    sub.add_parser("export-spec", help="Export OpenAI/Cursor tool specs to adapters/")

    # prune
    p_prune = sub.add_parser("prune", help="Prune low-score memories")
    p_prune.add_argument("--dry-run", action="store_true")
    p_prune.add_argument("--aggressive", action="store_true")
    p_prune.add_argument("--archive", action="store_true")
    p_prune.add_argument("--threshold", type=float, default=None)
    p_prune.add_argument("--verbose", action="store_true")
    p_prune.add_argument("--json", action="store_true",
                         help="Print the summary as one JSON line (the last line of output); used by the console")

    # seed
    p_seed = sub.add_parser("seed", help="Seed behaviour tracker and learning store from git log")
    p_seed.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Show which files/symbols would be seeded without writing anything.",
    )
    p_seed.add_argument(
        "--path",
        default=".",
        metavar="DIR",
        help="Repo root to read git history from (default: current dir).",
    )
    p_seed.add_argument(
        "--from-git",
        action="store_true",
        default=False,
        help="Also parse commit messages (fix:/decision:/breaking:) and ADR files into learning store.",
    )
    p_seed.add_argument(
        "--comments",
        action="store_true",
        default=False,
        help="Also scan source files for FIXME/HACK/NOTE comments (slow on large repos).",
    )

    # test-connection
    p_tc = sub.add_parser("test-connection", help="Verify API key and connectivity for a provider")
    p_tc.add_argument(
        "--provider",
        default=None,
        choices=["anthropic", "gemini", "grok", "openai", "gateway"],
        metavar="PROVIDER",
        help="Provider to test: anthropic | gemini | grok | openai | gateway. "
             "Omit to test all configured providers.",
    )

    # ask — local index only, by design (#269): no model, no API key. Exit 1 when the index has no answer.
    p_ask = sub.add_parser(
        "ask",
        help="Ask your codebase a natural-language question (answered from the local index only: no model, no API key)",
    )
    p_ask.add_argument("query", nargs="?", help="Natural language query")
    p_ask.add_argument("--verbose", "-v", action="store_true", help="Show the classifier tier and score")
    p_ask.add_argument("--top-k", type=_positive_int, default=5,
                       help="Maximum number of symbol locations or callers to show (default: 5)")

    # sessions — list recent conversations
    p_sess = sub.add_parser("sessions", help="List recent conversation sessions")
    p_sess.add_argument("--limit", type=int, default=20, help="Max sessions to show (default: 20)")

    # watch — standalone watcher management (--status, --ensure-running)
    p_watch_cmd = sub.add_parser("watch", help="Manage the background file-watcher daemon")
    p_watch_cmd.add_argument(
        "--status",
        action="store_true",
        default=False,
        help="Print daemon status: PID, heartbeat age, last reindex.",
    )
    p_watch_cmd.add_argument(
        "--ensure-running",
        action="store_true",
        default=False,
        help="Start the watcher if it is not running or its heartbeat is stale (> 60s).",
    )
    p_watch_cmd.add_argument(
        "--foreground", "--serve", "--daemon-foreground",
        dest="foreground",
        action="store_true",
        default=False,
        help="Run the watcher in the foreground under the crash guard (for systemd/launchd). "
             "Registers itself, logs to stderr, stops cleanly on SIGTERM. "
             "(--daemon-foreground is the name older generated units use.)",
    )
    p_watch_cmd.add_argument(
        "--autostart",
        choices=("on", "off"),
        default=None,
        help="on: install a per-repo user service (systemd / launchd / Task Scheduler) that runs "
             "'watch --serve' at login and restarts it after a crash; off: remove it. Idempotent.",
    )
    p_watch_cmd.add_argument(
        "--path",
        default=".",
        metavar="DIR",
        help="Repo root to watch (default: current dir).",
    )

    # verify-index — check index integrity against manifest
    p_verify_index = sub.add_parser(
        "verify-index",
        help="Verify that the AST index is fresh and untampered (checks manifest.json)",
    )
    p_verify_index.add_argument(
        "--verbose", "-v",
        action="store_true",
        default=False,
        help="List all dirty indexed files, not just the first 5.",
    )

    # coverage — show per-directory symbol counts
    sub.add_parser(
        "coverage",
        help="Show per-directory symbol counts; warn on unindexed Python packages",
    )

    # summarize — generate hierarchical architectural summaries (Level 1-3)
    p_summarize = sub.add_parser(
        "summarize",
        help="Generate hierarchical architectural summaries (Level 1-3) from the AST index (local, no LLM)",
    )
    p_summarize.add_argument(
        "--scope",
        metavar="DIR",
        default=None,
        help="Restrict summarization to files under this directory prefix (e.g. 'pkg/').",
    )
    p_summarize.add_argument(
        "--embed-only",
        action="store_true",
        default=False,
        help="Skip text summarization; only embed existing summaries.json into FAISS. "
             "Used automatically by the background pass for large repos.",
    )

    # doctor — environment health check
    p_doctor = sub.add_parser("doctor", help="Check CogniRepo installation health")
    p_doctor.add_argument(
        "--verbose", "-v",
        action="store_true",
        default=False,
        help="Show all checks including optional components.",
    )
    p_doctor.add_argument(
        "--release-check",
        action="store_true",
        default=False,
        help="Also run release-readiness checks (v0.x refs, old tier names in docs).",
    )
    p_doctor.add_argument(
        "--fix",
        action="store_true",
        default=False,
        help="Auto-fix top 2 failure modes: FAISS corruption → rebuild, dimension mismatch → reindex.",
    )
    p_doctor.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Output diagnostics as JSON (machine-readable).",
    )
    p_doctor.add_argument(
        "--resources",
        action="store_true",
        default=False,
        help="Show where memory and disk go instead of the health checks: cognirepo processes (RSS, "
             "age, stale), size of each .cognirepo subdirectory, and set-aside/left-over files. "
             "Read-only. Combine with --json.",
    )

    # prime — session bootstrap command (I2)
    p_prime = sub.add_parser("prime", help="Generate a session brief for agent bootstrap")
    p_prime.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Output raw JSON instead of human-readable brief.",
    )

    # encrypt-stores — explicit, verified (de)encryption of the JSON stores (#186)
    p_encstores = sub.add_parser(
        "encrypt-stores",
        help="Encrypt (or --decrypt) this repo's stores, learnings and project memory now, verifying every file first",
    )
    p_encstores.add_argument("--decrypt", action="store_true", default=False,
                             help="Write the stores back as plaintext (needs the key).")
    p_encstores.add_argument("--dry-run", action="store_true", default=False,
                             help="Show what would change without writing.")

    # keys — keychain entries left behind by deleted projects (#560)
    p_keys = sub.add_parser("keys", help="Manage encryption keys in the OS keychain")
    keys_sub = p_keys.add_subparsers(dest="keys_command")
    p_keys_prune = keys_sub.add_parser(
        "prune", help="List keys whose project store is gone; --delete removes them after confirmation")
    p_keys_prune.add_argument("--delete", action="store_true", default=False,
                              help="Remove the listed orphaned keys (asks first).")
    p_keys_prune.add_argument("--yes", action="store_true", default=False,
                              help="With --delete: do not ask for confirmation.")
    p_keys_prune.add_argument("--id", dest="ids", action="append", metavar="KEY_ID",
                              help="Remove only this key id (repeatable); also how to remove a key "
                                   "made before owners were recorded.")

    # insights — repo-history HTML report (COGNIREPO-300)
    p_insights = sub.add_parser("insights", help="Generate/update the repo insights HTML report")
    p_insights.add_argument("--since", default="90d", type=_valid_since, help="History window, e.g. 90d, 12w, 6m, 1y, or YYYY-MM-DD (default: 90d)")

    # status — show live signal weights and cold-start progress (P1-A)
    sub.add_parser("status", help="Show live retrieval signal weights and index health")

    # index-progress — live terminal view of background indexing / Tier-2 queue
    p_iprog = sub.add_parser(
        "index-progress",
        help="Live terminal view of background indexing and Tier-2 FAISS embedding progress",
    )
    p_iprog.add_argument(
        "--interval", type=float, default=1.0, metavar="SECS",
        help="Refresh interval in seconds (default: 1.0)",
    )
    p_iprog.add_argument(
        "--once", action="store_true",
        help="Print once and exit instead of refreshing continuously",
    )

    # org — local organization management (cross-repo context)
    p_org = sub.add_parser("org", help="Manage local repository organizations (cross-repo context)")
    org_sub = p_org.add_subparsers(dest="org_command")

    p_org_create = org_sub.add_parser("create", help="Create a new local organization")
    p_org_create.add_argument("name", help="Name of the organization")

    p_org_list = org_sub.add_parser("list", help="List all local organizations and member repos")

    p_org_link = org_sub.add_parser("link", help="Link a repository to an organization")
    p_org_link.add_argument("org_name", help="Organization name")
    p_org_link.add_argument("path", nargs="?", default=".", help="Repo path (default: current)")

    p_org_unlink = org_sub.add_parser("unlink", help="Unlink a repository from an organization")
    p_org_unlink.add_argument("org_name", help="Organization name")
    p_org_unlink.add_argument("path", nargs="?", default=".", help="Repo path (default: current)")

    p_org_link_repos = org_sub.add_parser(
        "link-repos",
        help="Declare a dependency edge between two repos in the org graph",
    )
    p_org_link_repos.add_argument("repo_a", help="Source repo path (depends on B)")
    p_org_link_repos.add_argument("repo_b", help="Destination repo path (depended on)")
    p_org_link_repos.add_argument(
        "--type", dest="edge_type", default="IMPORTS",
        choices=["IMPORTS", "CALLS_API", "SHARES_SCHEMA"],
        help="Edge kind (default: IMPORTS)",
    )

    p_org_unlink_repos = org_sub.add_parser(
        "unlink-repos",
        help="Remove a dependency edge between two repos in the org graph",
    )
    p_org_unlink_repos.add_argument("repo_a", help="Source repo path")
    p_org_unlink_repos.add_argument("repo_b", help="Destination repo path")
    p_org_unlink_repos.add_argument(
        "--type", dest="edge_type", default=None,
        choices=["IMPORTS", "CALLS_API", "SHARES_SCHEMA"],
        help="Only remove this edge kind (default: any)",
    )

    p_org_graph = org_sub.add_parser("graph", help="Print the org dependency graph")
    p_org_graph.add_argument("--json", action="store_true", help="Output as JSON")

    org_sub.add_parser(
        "rewire",
        help="Re-run cross-service CALLS_API detection for every indexed repo "
             "in the org (repairs edges missed by indexing-order)",
    )

    # org project subcommands
    p_org_proj = org_sub.add_parser("project", help="Manage projects within an organization")
    proj_sub = p_org_proj.add_subparsers(dest="project_command")

    p_proj_create = proj_sub.add_parser("create", help="Create a project in an org")
    p_proj_create.add_argument("org", help="Organization name")
    p_proj_create.add_argument("project", help="Project name")
    p_proj_create.add_argument("--description", default="", help="Project description")

    p_proj_list = proj_sub.add_parser("list", help="List projects in an org")
    p_proj_list.add_argument("org", help="Organization name")

    p_proj_link = proj_sub.add_parser("link", help="Link a repo to a project")
    p_proj_link.add_argument("org", help="Organization name")
    p_proj_link.add_argument("project", help="Project name")
    p_proj_link.add_argument("path", nargs="?", default=".", help="Repo path (default: current)")

    p_proj_unlink = proj_sub.add_parser("unlink", help="Unlink a repo from a project")
    p_proj_unlink.add_argument("org", help="Organization name")
    p_proj_unlink.add_argument("project", help="Project name")
    p_proj_unlink.add_argument("path", nargs="?", default=".", help="Repo path (default: current)")

    # setup — one-command onboarding (init + index + MCP config)
    p_setup = sub.add_parser(
        "setup",
        help="One-command onboarding: init, index, and configure MCP for Claude/Cursor/VS Code",
    )
    p_setup.add_argument(
        "--no-index", action="store_true", default=False,
        help="Skip indexing (scaffold .cognirepo/ only)",
    )
    p_setup.add_argument(
        "--targets", nargs="*", default=None,
        help="MCP targets to configure: claude cursor vscode (auto-detected if omitted)",
    )

    # setup-env — interactive API key wizard
    p_setup_env = sub.add_parser(
        "setup-env",
        help="Interactive wizard to set and verify API keys",
    )
    p_setup_env.add_argument(
        "--skip-verify", action="store_true", default=False,
        help="Write keys but skip API verification calls (useful in CI with real keys)",
    )
    p_setup_env.add_argument(
        "--non-interactive", action="store_true", default=False,
        help="Skip wizard entirely (for scripted environments)",
    )

    # metrics — standalone Prometheus metrics HTTP server
    p_metrics = sub.add_parser(
        "metrics",
        help="Serve Prometheus /metrics on a standalone HTTP port (for MCP-only deployments)",
    )
    p_metrics.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_metrics.add_argument("--port", type=int, default=9090, help="Port to listen on (default: 9090)")

    # daemon — the optional per-user daemon (#116)
    p_daemon = sub.add_parser("daemon", help="Manage the optional per-user daemon (cognirepod)")
    daemon_sub = p_daemon.add_subparsers(dest="daemon_command")
    daemon_sub.add_parser("start", help="Start the daemon now (otherwise the first `serve` starts it)")
    daemon_sub.add_parser("stop", help="Stop the daemon and its repo workers")
    daemon_sub.add_parser("restart", help="Stop, then start the daemon")
    p_daemon_status = daemon_sub.add_parser("status", help="Show the daemon and its repo workers")
    p_daemon_status.add_argument("--json", action="store_true", default=False, help="Machine-readable output")

    # repos — the global registry behind GET /api/v1/repos (#210)
    p_repos = sub.add_parser("repos", help="List, add or scan the repos the control API / console can show")
    repos_sub = p_repos.add_subparsers(dest="repos_command")
    repos_sub.add_parser("list", help="Registered repos (and org-linked ones), most recently used first")
    p_repos_add = repos_sub.add_parser("add", help="Register one initialised repo")
    p_repos_add.add_argument("path", help="Repo root (must contain .cognirepo/config.json)")
    p_repos_scan = repos_sub.add_parser(
        "scan", help="Find initialised repos under a directory and register them (opt-in; nothing scans by default)")
    p_repos_scan.add_argument("--root", required=True, help="Directory to search under")
    p_repos_scan.add_argument("--depth", type=int, default=3, help="How many levels down to look (default 3)")
    p_repos_scan.add_argument("--dry-run", action="store_true", default=False, help="Only list what would be registered")

    # agents — installed agent CLIs usable as routing backends (#87/#88)
    p_agents = sub.add_parser("agents", help="Show which agent CLIs (claude, codex, gemini) are installed and usable as backends")
    agents_sub = p_agents.add_subparsers(dest="agents_command")
    p_agents_list = agents_sub.add_parser("list", help="Installed / enabled / ready state of each agent CLI (local only)")
    p_agents_list.add_argument("--json", action="store_true", default=False, help="Machine-readable output")
    p_agents_enable = agents_sub.add_parser(
        "enable", help="Use an installed agent CLI as a routing backend (spends your subscription quota)")
    p_agents_enable.add_argument("name", choices=("claude", "codex", "gemini"), help="Agent CLI to enable")
    p_agents_enable.add_argument(
        "--accept-terms-risk", action="store_true", default=False,
        help="Required for CLIs whose vendor terms are reported to restrict third-party use of a consumer login")
    p_agents_disable = agents_sub.add_parser("disable", help="Stop using an agent CLI as a routing backend")
    p_agents_disable.add_argument("name", choices=("claude", "codex", "gemini"), help="Agent CLI to disable")
    p_agents_probe = agents_sub.add_parser(
        "probe", help="Make one tiny real call to enabled agent CLIs to check they are logged in (spends a few tokens)")
    p_agents_probe.add_argument("name", nargs="?", choices=("claude", "codex", "gemini"),
                                help="Agent CLI to probe (default: every enabled one)")
    p_agents_probe.add_argument("--timeout", type=float, default=60.0, help="Seconds to wait per CLI (default 60)")

    # models — which models each configured API key can use (#87/#88), opt-in and on demand
    p_models = sub.add_parser("models", help="Check which models your API keys can use (opt-in; the only network call)")
    models_sub = p_models.add_subparsers(dest="models_command")
    _prov = ("anthropic", "openai", "gemini", "grok", "gateway")
    p_models_refresh = models_sub.add_parser("refresh", help="Ask each provider with a key which models it offers; cache the result")
    p_models_refresh.add_argument("--provider", choices=_prov, default=None, help="Only this provider")
    p_models_refresh.add_argument("--timeout", type=float, default=5.0, help="Seconds per request (default 5; 8 s overall cap)")
    p_models_list = models_sub.add_parser("list", help="Cached models, their tiers and the model each tier would use")
    p_models_list.add_argument("--provider", choices=_prov, default=None, help="Only this provider")
    p_models_list.add_argument("--stale", action="store_true", default=False, help="Also show cache entries that are out of date")
    p_models_list.add_argument("--json", action="store_true", default=False, help="Machine-readable output")
    p_models_clear = models_sub.add_parser("clear", help="Forget the cached model lists (defaults apply again)")
    p_models_clear.add_argument("--provider", choices=_prov, default=None, help="Only this provider")

    # ui — local-only control API + console (COGNIREPO-129)
    p_ui = sub.add_parser("ui", help="Start the local-only control API and open the Engram console")
    p_ui.add_argument("--host", default="127.0.0.1",
                      help="Bind address (default 127.0.0.1; non-loopback is refused without --unsafe-bind)")
    p_ui.add_argument("--port", type=int, default=None, help="Port (default 8731, or a free port if busy)")
    p_ui.add_argument("--no-open", action="store_true", default=False, help="Do not open a browser")
    p_ui.add_argument("--serve", action="store_true", default=False,
                      help="Run the server in the foreground (used internally and by autostart)")
    p_ui.add_argument("--stop", action="store_true", default=False, help="Stop the running UI server")
    p_ui.add_argument("--autostart", choices=("on", "off"), default=None,
                      help="Enable/disable starting the console at login (systemd --user / launchd / Task Scheduler). "
                           "Always loopback-only. Opt-in; off by default.")
    p_ui.add_argument("--no-console-fetch", action="store_true", default=False,
                      help="Do not clone the console from git if it is missing (air-gapped use)")
    p_ui.add_argument("--update", action="store_true", default=False,
                      help="Fetch the latest console build from git, verify it and swap it in (keeps the previous "
                           "build for --rollback). Never runs automatically.")
    p_ui.add_argument("--check", action="store_true", default=False,
                      help="With --update: only report the available console version")
    p_ui.add_argument("--rollback", action="store_true", default=False,
                      help="With --update: restore the previous console build")
    p_ui.add_argument("--unsafe-bind", action="store_true", default=False,
                      help="DANGEROUS: allow a non-loopback bind address")
    p_ui.add_argument("--allow-origin", action="append", default=None, metavar="ORIGIN",
                      help="Extra exact Origin allowed (e.g. http://127.0.0.1:5173). Never a wildcard.")

    # list — process / daemon management
    p_list = sub.add_parser("list", help="List MCP servers, orgs, and running daemons")
    p_list.add_argument(
        "-p", "--processes",
        action="store_true",
        default=False,
        help="List all running watcher daemon processes.",
    )
    p_list.add_argument(
        "-n", "--name",
        default=None,
        metavar="PID_OR_NAME",
        help="Select a daemon by PID or name (use with --view or --stop).",
    )
    p_list.add_argument(
        "--view",
        action="store_true",
        default=False,
        help="Interactively tail the log of the daemon selected with -n.",
    )
    p_list.add_argument(
        "--stop",
        action="store_true",
        default=False,
        help="Send SIGTERM to the daemon selected with -n.",
    )
    p_list.add_argument(
        "--org",
        action="store_true",
        default=False,
        help="Show all organizations, repos, and projects from orgs.json.",
    )
    p_list.add_argument(
        "--mcp",
        action="store_true",
        default=False,
        help="List registered MCP servers from .mcp.json and global configs.",
    )

    # delete command
    p_del = sub.add_parser(
        "delete",
        help="Remove CogniRepo data: local .cognirepo/, org entries, global state",
    )
    p_del.add_argument(
        "project_name",
        nargs="?",
        default=None,
        metavar="PROJECT_NAME",
        help="Delete shared memory for named project and unlink all its repos.",
    )
    p_del.add_argument(
        "--org",
        default=None,
        metavar="ORG_NAME",
        help="Delete org + all its projects + all shared memory paths.",
    )
    p_del.add_argument(
        "--all",
        action="store_true",
        default=False,
        help="Delete ALL cognirepo traces system-wide (irreversible).",
    )
    p_del.add_argument(
        "-y", "--yes",
        action="store_true",
        default=False,
        help="Skip confirmation prompt.",
    )

    # install-hooks / uninstall-hooks / update-directives
    sub.add_parser("install-hooks", help="Install git hooks (commit/checkout/merge/rebase) for incremental reindex")
    sub.add_parser("uninstall-hooks", help="Remove the cognirepo git hook blocks")
    sub.add_parser(
        "update-directives",
        help="Regenerate CLAUDE.md / GEMINI.md / .cursor/rules from latest templates",
    )

    args = parser.parse_args()

    if getattr(args, "help", False):
        _print_help()
        sys.exit(0)

    if args.command is None:
        _print_help()  # piped stdin used to be routed to a model (dead code since the CLI refactor); ask is local-only
        sys.exit(0)

    if args.command in _MODEL_STACK_COMMANDS:
        print(_MODEL_STACK_DEPRECATION.format(cmd=args.command), file=sys.stderr)

    # These treat the current directory as the repo root: they must not resolve to a parent repo's
    # store from a subdirectory (COG-92). Every other command finds the repo's store like git does.
    if args.command in _CWD_ONLY_COMMANDS:
        from core.config.paths import set_upward_search  # pylint: disable=import-outside-toplevel
        set_upward_search(False)

    # Before the init guard, so that it checks the store of the repo being indexed.
    _entered = (
        _enter_index_target(args) if args.command == "index-repo"
        else _enter_watch_target(args) if args.command == "watch"
        else None
    )
    _where = _entered or "this directory"
    _init_cmd = f"cd {shlex.quote(_entered)} && cognirepo init" if _entered else "cognirepo init"

    # ── init guard: require .cognirepo/config.json for all storage commands ──
    _INIT_EXEMPT = {"init", "setup", "doctor", "migrate-config", "setup-env", "metrics",
                    "list", "delete", "ui", "repos", "daemon", "agents", "models", "keys", None}
    if args.command not in _INIT_EXEMPT:
        import pathlib  # pylint: disable=import-outside-toplevel
        from core.config.paths import get_path  # pylint: disable=import-outside-toplevel
        _cfg = pathlib.Path(get_path("config.json"))
        if not _cfg.exists():
            # Interactive TTY: ask user if they want to use global cognirepo.
            if sys.stdin.isatty() and args.command != "serve":
                print(f"No .cognirepo/ found in {_where}.", file=sys.stderr)
                try:
                    _ans = input("Use global cognirepo? (y/n) [y]: ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    _ans = "n"
                if _ans in ("n", "no"):
                    print(f"Run:  {_init_cmd}", file=sys.stderr)
                    sys.exit(1)
                # else: fall through — get_cognirepo_dir() auto-resolves global storage
            elif args.command != "serve":
                print(
                    f"No .cognirepo/ found in {_where}.\n"
                    f"Run:  {_init_cmd}\n\n"
                    "To use a global store instead: set COGNIREPO_DIR env var.",
                    file=sys.stderr,
                )
                sys.exit(1)

    if args.command not in _KEEP_CWD_COMMANDS:
        _enter_repo_root(args)

    # ── non-routable commands ──────────────────────────────────────────────
    if args.command == "setup":
        _cmd_setup(
            no_index=getattr(args, "no_index", False),
            targets=getattr(args, "targets", None),
        )
        sys.exit(0)

    if args.command == "setup-env":
        from interface.cli.env_wizard import EnvWizard  # pylint: disable=import-outside-toplevel
        wizard = EnvWizard(
            non_interactive=getattr(args, "non_interactive", False),
        )
        wizard.run(skip_verify=getattr(args, "skip_verify", False))
        sys.exit(0)

    if args.command == "metrics":
        from core.metrics import metrics_available  # pylint: disable=import-outside-toplevel
        if not metrics_available():
            # Fail here rather than binding the port and answering 501 on every scrape:
            # a running server that never has metrics reads as healthy to a supervisor.
            print(
                "cognirepo metrics needs the optional Prometheus client.\n"
                "Install it with:  pip install 'cognirepo[metrics]'",
                file=sys.stderr,
            )
            sys.exit(1)
        from interface.cli.metrics_server import run_metrics_server  # pylint: disable=import-outside-toplevel
        run_metrics_server(host=args.host, port=args.port)
        sys.exit(0)

    if args.command == "ui":
        from core.config.repo_registry import register_if_initialised  # pylint: disable=import-outside-toplevel
        register_if_initialised(os.getcwd())  # #210: best-effort; an uninitialised directory is not recorded
        from interface.ui.cli import run_ui  # pylint: disable=import-outside-toplevel
        sys.exit(run_ui(args))

    if args.command == "index-repo":
        from core.config.repo_registry import register_repo  # pylint: disable=import-outside-toplevel
        register_repo(getattr(args, "path", None) or os.getcwd())  # #210: global repo registry, best-effort

    if args.command == "init":
        _parent_arg = getattr(args, "parent_repo", None)
        if _parent_arg:
            _perr = _org_path_error(_parent_arg)
            if _perr is None and os.path.realpath(_parent_arg) == os.path.realpath(os.getcwd()):
                _perr = "a repo cannot be its own parent."
            if _perr:
                print(f"Error: {_perr}", file=sys.stderr)
                sys.exit(1)
        # interactive=True runs the wizard; --no-index or --non-interactive skips it
        non_interactive = getattr(args, "non_interactive", False)
        interactive = not args.no_index and not non_interactive and sys.stdin.isatty()
        try:
            summary, kg, indexer = init_project(
                no_index=args.no_index,
                interactive=interactive,
                non_interactive=non_interactive,
                no_graph=getattr(args, "no_graph", False),
            )
        except PermissionError as exc:  # e.g. a read-only HOME (#332)
            print(
                f"Error: permission denied: {exc.filename}. "
                "Make that location writable (or set HOME to a writable directory), "
                "then run `cognirepo init` again.",
                file=sys.stderr,
            )
            sys.exit(1)
        from core.config.repo_registry import register_repo  # pylint: disable=import-outside-toplevel
        register_repo(os.getcwd())  # #210: after init, so the store resolves to the new .cognirepo/
        if kg is not None:
            _start_watcher(".", kg, indexer, daemon=True)

        # Opt-in always-on watcher (#146): asked only on a terminal, default No, never in scripted mode.
        if not non_interactive and sys.stdin.isatty():
            print(
                "\nStart the watcher automatically at login and restart it if it crashes?\n"
                "(a per-repo user service; remove any time with `cognirepo watch --autostart off`) (y/N): ",
                end="", flush=True,
            )
            try:
                _auto = input().strip().lower() in ("y", "yes")
            except EOFError:
                _auto = False
            if _auto:
                _cmd_watch_autostart(os.path.abspath("."), "on")

        # ── org graph: register this repo ────────────────────────────────────────
        _no_link = getattr(args, "no_link", False)
        _parent_repo = getattr(args, "parent_repo", None)
        if not _no_link:
            try:
                from data.graph.org_graph import get_org_graph  # pylint: disable=import-outside-toplevel
                _og = get_org_graph()
                _cwd = str(__import__("pathlib").Path.cwd().resolve())

                if _parent_repo is None and not non_interactive and sys.stdin.isatty():
                    # Interactive prompt for parent repo linking
                    print(
                        "\nIs this repo a sub-service or microservice of another repo?\n"
                        "Enter the parent repo's absolute path (or press Enter to skip): ",
                        end="", flush=True,
                    )
                    try:
                        _parent_repo = input().strip() or None
                    except EOFError:
                        _parent_repo = None

                # Build microservice metadata from CLI flags
                _svc_meta: dict = {}
                _svc_type = getattr(args, "service_type", None)
                _svc_port = getattr(args, "port", None)
                _svc_url = getattr(args, "api_base_url", None)
                if not _svc_port:
                    try:
                        from interface.cli.init_project import _detect_service_port  # pylint: disable=import-outside-toplevel
                        _svc_port = _detect_service_port(_cwd)
                    except Exception:  # pylint: disable=broad-except
                        pass
                if _svc_type:
                    _svc_meta["service_type"] = _svc_type
                if _svc_port:
                    _svc_meta["port"] = _svc_port
                if _svc_url:
                    _svc_meta["api_base_url"] = _svc_url

                if _parent_repo and os.path.isdir(_parent_repo):
                    _parent_repo = os.path.abspath(_parent_repo)
                    _og.add_repo(_cwd, parent_path=_parent_repo, metadata=_svc_meta or None)
                    _svc_label = f" [{_svc_type}]" if _svc_type else ""
                    print(f"[cognirepo] Linked{_svc_label} as child of: {_parent_repo}")
                else:
                    _og.add_repo(_cwd, metadata=_svc_meta or None)
                _og.save()
            except Exception:  # pylint: disable=broad-except
                pass

        _print_ready_summary(summary)
        # Best-effort: install git hook so future commits trigger incremental reindex
        try:
            _cmd_install_hooks()
        except Exception:  # pylint: disable=broad-except
            pass

        # ── post-init: status + doctor + green banner ─────────────────────────
        print("\n" + "─" * 60)
        print("Post-init check — status:")
        try:
            _cmd_status()
        except Exception:  # pylint: disable=broad-except
            pass

        print("\nPost-init check — doctor:")
        try:
            _cmd_doctor(verbose=False)
        except Exception:  # pylint: disable=broad-except
            pass

        _GREEN = "\033[92m"
        _BOLD  = "\033[1m"
        _RESET = "\033[0m"
        print(f"\n{_GREEN}{_BOLD}✓ cognirepo init successful{_RESET}\n")
        sys.exit(0)

    if args.command == "serve":
        from core.config.headless import is_headless  # pylint: disable=import-outside-toplevel
        if is_headless():  # also covers the daemon proxy path below (#88)
            print("cognirepo serve: COGNIREPO_HEADLESS is set; not serving.", file=sys.stderr)
            sys.exit(0)
        # Opt-in daemon (#116): when `daemon.enabled`, serve through the repo worker with a thin proxy (no tool
        # modules imported here). Any failure BEFORE stdio is taken over falls through to the in-process server.
        try:
            from interface.daemon.proxy import run_proxy  # pylint: disable=import-outside-toplevel
            if run_proxy(getattr(args, "project_dir", None)):
                return
        except Exception as exc:  # pylint: disable=broad-except
            print(f"cognirepo serve: daemon unavailable ({exc}); serving in-process", file=sys.stderr)
        try:
            from interface.server.mcp_server import run_server  # pylint: disable=import-outside-toplevel
        except ImportError as exc:
            # MCP clients only report CONNECTION_CLOSED; stderr is where they (and
            # `claude --debug`) look for the reason (#100).
            print(
                f"cognirepo serve: cannot import the MCP server: {exc}\n"
                f"  interpreter: {sys.executable}\n"
                f"  {_reinstall_hint()}\n"
                "  Then run: cognirepo doctor",
                file=sys.stderr,
            )
            sys.exit(1)
        run_server(project_dir=getattr(args, "project_dir", None))
        return

    if args.command == "index-repo":
        # ── git-aware changed-only reindex ───────────────────────────────────
        if getattr(args, "changed_only", False):
            import subprocess as _sp  # pylint: disable=import-outside-toplevel
            from intelligence.indexer.language_registry import supported_extensions  # pylint: disable=import-outside-toplevel
            _supported_exts = set(supported_extensions())  # COGNIREPO-154: one source of truth
            _remove_lock = getattr(args, "remove_lock", None)
            _repo = os.path.abspath(getattr(args, "path", "."))
            try:
                try:
                    # staged + unstaged changes relative to HEAD. --no-renames: with rename detection
                    # (git's default) a `git mv` lists only the NEW path, so the old path's symbols
                    # were never tombstoned (COG-34). Now it is one deletion plus one addition.
                    # --relative keeps paths relative to the indexed directory (not the git
                    # top-level) when PATH is a subdirectory.
                    _diff = _git_name_only(
                        "diff", "--no-renames", "--relative", "--name-only", "-z", "HEAD",
                        repo_path=_repo,
                    )
                    # untracked files (new files not yet committed); already relative to _repo
                    _untracked = _git_name_only(
                        "ls-files", "--others", "--exclude-standard", "-z", repo_path=_repo,
                    )
                    _head = _sp.check_output(
                        ["git", "rev-parse", "HEAD"], cwd=_repo, text=True, stderr=_sp.DEVNULL,
                    ).strip()
                except (_sp.CalledProcessError, FileNotFoundError):
                    # COGNIREPO-155: fail honestly — no silent "fallback", no last-indexed sha.
                    print(
                        "Error: index-repo --changed-only: cannot list changed files via git "
                        "(not a git repo, no commits yet, or git missing). Nothing was indexed.\n"
                        "  Run `cognirepo index-repo .` for a full reindex.",
                        file=sys.stderr,
                    )
                    sys.exit(1)
                # Source files touched in the working tree. Untracked non-source files (README, the
                # store's own .gitignore) must not count as "dirty" here, or the post-commit case
                # below would never be reached.
                _worktree = [f for f in _diff + _untracked if os.path.splitext(f)[1] in _supported_exts]
                # COG-156: the post-commit case. Right after `git commit` the working tree is clean,
                # so `git diff HEAD` lists nothing — diff against the commit the index was last built
                # from instead. With no usable recorded commit and no working-tree source changes, fall
                # back to the last commit (`HEAD~1..HEAD`, or the root commit's files).
                _committed: list[str] = []
                _base = _last_indexed_commit(_repo)
                try:
                    if _base == _head:
                        pass  # index already records HEAD; only working-tree edits are new
                    elif _base and _is_ancestor(_base, _head, _repo):
                        _committed = _git_name_only(
                            "diff", "--no-renames", "--relative", "--name-only", "-z",
                            f"{_base}..HEAD", repo_path=_repo,
                        )
                    elif not _worktree:
                        try:
                            _committed = _git_name_only(
                                "diff", "--no-renames", "--relative", "--name-only", "-z",
                                "HEAD~1", "HEAD", repo_path=_repo,
                            )
                        except _sp.CalledProcessError:
                            # Root commit: `HEAD~1` does not exist; diff-tree --root lists its files.
                            _committed = _git_name_only(
                                "diff-tree", "--root", "--no-renames", "--relative",
                                "--no-commit-id", "-r", "--name-only", "-z",
                                "HEAD", repo_path=_repo,
                            )
                except (_sp.CalledProcessError, FileNotFoundError):
                    _committed = []  # base commit gone (shallow clone / GC) — index what we can
                # De-duplicate: a file committed and then edited again appears in both sets.
                _paths = list(dict.fromkeys(_diff + _untracked + _committed))
                _changed = [
                    f for f in _paths
                    if f and os.path.splitext(f)[1] in _supported_exts and os.path.isfile(f)
                ]
                # Files deleted since HEAD (COGNIREPO-169): handed over as paths that are not on disk.
                _deleted = [
                    f for f in _paths
                    if f and os.path.splitext(f)[1] in _supported_exts and not os.path.exists(f)
                ]
                if _changed or _deleted:
                    _indexed, _failed = _incremental_index(_changed + _deleted, "--changed-only", embed=not args.no_embed)
                    print(f"Re-indexed {_indexed} changed file(s): {', '.join(_changed[:5])}"
                          + (" …" if len(_changed) > 5 else ""))
                else:
                    _failed = []
                    print("No changed files detected.")
                _rc = _report_incremental_failures(_failed)
                if _rc == 0:    # a run that dropped files must not record this commit as fully indexed
                    _write_last_indexed_sha(os.path.abspath(getattr(args, "path", ".")))
            finally:
                _remove_lock_file(_remove_lock)
            if _rc:
                sys.exit(_rc)
            return

        # ── selective reindex (--files) ──────────────────────────────────────
        if getattr(args, "files", None):
            try:
                # Paths that no longer exist are deletions: _incremental_index tombstones them (#169).
                _files = [f for f in args.files if not os.path.isdir(os.path.abspath(f))]
                _indexed, _failed = _incremental_index(_files, "--files", embed=not args.no_embed)
                print(f"Re-indexed {_indexed} file(s).")
                _rc = _report_incremental_failures(_failed)
                if _rc:
                    sys.exit(_rc)
            finally:
                _remove_lock_file(getattr(args, "remove_lock", None))
            return
        # ── full repo walk ────────────────────────────────────────────────────
        # COG-134: the sentinel goes however the run ends, and before the watcher starts.
        try:
            try:
                _skip_graph_arg = True if args.no_graph else None
                _tier_arg = getattr(args, "tier", None)
                if _tier_arg is not None:
                    _tier_arg = int(_tier_arg) if _tier_arg.isdigit() else _tier_arg
                summary, kg, indexer = _direct_index(
                    args.path, embed=not args.no_embed,
                    skip_graph=_skip_graph_arg, tier=_tier_arg,
                    auto=getattr(args, "auto", False),
                )
            except Exception as exc:  # pylint: disable=broad-except
                log_path = _log_error_to_file(exc, context=f"index-repo {args.path}")
                print(
                    f"Error: indexing failed — {exc}\n"
                    f"Details logged to {log_path}",
                    file=sys.stderr,
                )
                sys.exit(1)
            _print_results(summary)
            _cmd_coverage()
        finally:
            _remove_lock_file(getattr(args, "remove_lock", None))
        if not args.no_watch:
            _start_watcher(args.path, kg, indexer, daemon=args.daemon)
        return

    if args.command == "benchmark":
        from interface.tools.benchmark import run_and_report  # pylint: disable=import-outside-toplevel
        run_and_report(as_json=args.json, compare=args.compare)
        return

    if args.command == "migrate-config":
        from interface.cli.migrate_config import run_migrate_config  # pylint: disable=import-outside-toplevel
        sys.exit(run_migrate_config(dry_run=getattr(args, "dry_run", False)))

    if args.command == "export-spec":
        from interface.adapters.openai_spec import export  # pylint: disable=import-outside-toplevel
        paths = export()
        # Also write openai_tools.json to stdout so `cognirepo export-spec > /tmp/spec.json` works
        if paths.get("openai_tools"):
            with open(paths["openai_tools"], encoding="utf-8") as _f:
                json.dump(json.load(_f), sys.stdout, indent=2)
            sys.stdout.write("\n")
        return

    if args.command == "prune":
        from ops.cron.prune_memory import prune  # pylint: disable=import-outside-toplevel
        from ops.cron.prune_memory import AGGRESSIVE_THRESHOLD, DEFAULT_THRESHOLD  # pylint: disable=import-outside-toplevel
        # Pick the threshold first. `--aggressive` used to run a full default-threshold prune and then a second
        # aggressive one, so the milder pass had already deleted memories before the user's choice applied.
        if args.threshold is not None:
            threshold = args.threshold
        else:
            threshold = AGGRESSIVE_THRESHOLD if args.aggressive else DEFAULT_THRESHOLD
        result = prune(
            threshold=threshold,
            dry_run=args.dry_run,
            archive=args.archive,
            verbose=args.verbose or args.dry_run,
        )
        if args.json:
            print(json.dumps(result, separators=(",", ":")))
        else:
            _print_results(result)
        if result.get("status") == "error":
            sys.exit(1)
        return

    if args.command == "seed":
        from interface.cli.seed import seed_from_git_log  # pylint: disable=import-outside-toplevel
        from_git = getattr(args, "from_git", False)
        seed_comments = getattr(args, "comments", False)
        result = seed_from_git_log(
            repo_root=args.path,
            dry_run=args.dry_run,
            seed_learnings=from_git,
            seed_adrs=from_git,
            seed_comments=seed_comments,
        )
        _print_results(result)
        return

    if args.command == "test-connection":
        _key_env = {
            "anthropic": "ANTHROPIC_API_KEY",
            "gemini": "GEMINI_API_KEY",
            "grok": "GROK_API_KEY",
            "openai": "OPENAI_API_KEY",
            "gateway": "COGNIREPO_GATEWAY_API_KEY",
        }
        providers_to_test = (
            [args.provider] if args.provider
            else [p for p, env in _key_env.items() if os.environ.get(env)]
        )
        if not providers_to_test:
            print("No API keys found. Set ANTHROPIC_API_KEY, GEMINI_API_KEY, "
                  "GROK_API_KEY, OPENAI_API_KEY, or COGNIREPO_GATEWAY_API_KEY "
                  "(plus COGNIREPO_GATEWAY_BASE_URL) and try again.")
            sys.exit(1)
        exit_code = 0
        for prov in providers_to_test:
            result = _test_connection(prov)
            if result["status"] == "ok":
                print(f"  [{prov}] OK — model={result['model']} response={result['response']!r}")
            else:
                http = result.get("http_status")
                print(f"  [{prov}] FAIL — {result['error']}"
                      + (f" (HTTP {http})" if http else ""))
                exit_code = 1
        sys.exit(exit_code)

    if args.command == "sessions":
        _cmd_sessions(limit=args.limit)
        return

    if args.command == "verify-index":
        sys.exit(_cmd_verify_index(verbose=args.verbose))

    if args.command == "summarize":
        from intelligence.indexer.summarizer import (  # pylint: disable=import-outside-toplevel
            SummarizationEngine,
            _normalize_scope_prefix,
        )
        from interface.tools.bg_progress import TaskProgress, launch_progress_ui  # pylint: disable=import-outside-toplevel

        scope = getattr(args, "scope", None)
        scope_prefix: str | None = None
        if scope is not None:
            try:
                scope_prefix = _normalize_scope_prefix(scope, os.getcwd())
            except ValueError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                sys.exit(1)

        engine = SummarizationEngine(
            progress_factory=TaskProgress,
            launch_progress_ui_fn=launch_progress_ui,
        )

        if getattr(args, "embed_only", False):
            # Tier-2 background pass: skip text summarization; only embed
            # existing summaries.json into FAISS.
            from core.config.paths import get_path  # pylint: disable=import-outside-toplevel
            from intelligence.indexer.ast_indexer import ASTIndexer  # pylint: disable=import-outside-toplevel
            from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel

            _sums_path = get_path("index/summaries.json")
            if not os.path.exists(_sums_path):
                print(
                    "Error: index/summaries.json not found — run `cognirepo summarize` first.",
                    file=sys.stderr,
                )
                sys.exit(1)
            with open(_sums_path, encoding="utf-8") as _sf:
                _existing = json.load(_sf)
            _file_sums = _existing.get("_structured", {}).get("files", {})
            if scope_prefix:
                _file_sums = {
                    k: v
                    for k, v in _file_sums.items()
                    if k.replace("\\", "/").startswith(scope_prefix)
                }
            if not _file_sums:
                if scope is not None:
                    print(
                        f"Error: no summaries found under scope '{scope}'.",
                        file=sys.stderr,
                    )
                    sys.exit(1)
                print("No file summaries found in summaries.json — nothing to embed.")
                return
            kg = KnowledgeGraph()
            indexer = ASTIndexer(graph=kg)
            indexer.load()
            engine._embed_summaries(indexer, _file_sums)
            print(f"Embedded {len(_file_sums)} file summaries into FAISS.")
            return

        result = engine.run_full_summarization(scope=scope)
        if scope is not None and not result.get("files"):
            print(
                f"Error: no indexed files matched scope '{scope}'.",
                file=sys.stderr,
            )
            sys.exit(1)
        print(f"\n{result['repo']}")
        print(f"\nDirectories summarized : {len(result['directories'])}")
        print(f"Files summarized       : {len(result['files'])}")
        print("Summaries saved to .cognirepo/index/summaries.json")
        return

    if args.command == "coverage":
        sys.exit(_cmd_coverage())

    if args.command in ("doctor", "prime"):
        from core.config.repo_registry import register_if_initialised  # pylint: disable=import-outside-toplevel
        register_if_initialised(os.getcwd())  # #210: best-effort registry entry for repos that are merely used

    if args.command == "repos":
        sys.exit(_cmd_repos(args))

    if args.command == "agents":
        sys.exit(_cmd_agents(args))

    if args.command == "models":
        sys.exit(_cmd_models(args))

    if args.command == "daemon":
        from interface.daemon.cli import run as _daemon_run  # pylint: disable=import-outside-toplevel
        sys.exit(_daemon_run(args))

    if args.command == "doctor":
        if getattr(args, "resources", False):
            sys.exit(_cmd_doctor_resources(as_json=getattr(args, "json", False)))
        fix_mode = getattr(args, "fix", False)
        if fix_mode:
            sys.exit(_cmd_doctor_fix())
        sys.exit(_cmd_doctor(verbose=args.verbose, release_check=getattr(args, "release_check", False), as_json=getattr(args, "json", False)))

    if args.command == "prime":
        _cmd_prime(as_json=getattr(args, "json", False))
        return

    if args.command == "keys":
        if args.keys_command != "prune":
            p_keys.print_help()
            sys.exit(1)
        sys.exit(_cmd_keys_prune(delete=args.delete, assume_yes=args.yes, ids=args.ids))

    if args.command == "encrypt-stores":
        sys.exit(_cmd_encrypt_stores(decrypt=args.decrypt, dry_run=args.dry_run))

    if args.command == "insights":
        _cmd_insights(since=getattr(args, "since", "90d"))
        return

    if args.command == "status":
        _cmd_status()
        return

    if args.command == "index-progress":
        _cmd_index_progress(
            interval=getattr(args, "interval", 1.0),
            once=getattr(args, "once", False),
        )
        return

    if args.command == "org":
        from core.config.orgs import (  # pylint: disable=import-outside-toplevel
            create_org, list_orgs, link_repo_to_org, unlink_repo_from_org,
            create_project, list_projects, link_repo_to_project, unlink_repo_from_project,
        )
        if args.org_command == "create":
            if create_org(args.name):
                print(f"Created organization: {args.name}")
            else:
                print(f"Organization '{args.name}' already exists.")
        elif args.org_command == "list":
            orgs = list_orgs()
            if not orgs:
                print("No organizations found. Create one with: cognirepo org create <name>")
            else:
                print("Local Organizations:")
                for name, data in orgs.items():
                    print(f"  {name}:")
                    for repo in data.get("repos", []):
                        print(f"    - {repo} (org-level)")
                    for proj_name, proj in data.get("projects", {}).items():
                        desc = f"  [{proj.get('description', '')}]" if proj.get("description") else ""
                        print(f"    project: {proj_name}{desc}")
                        for repo in proj.get("repos", []):
                            print(f"      - {repo}")
        elif args.org_command == "link":
            if link_repo_to_org(args.path, args.org_name):
                print(f"Linked {os.path.abspath(args.path)} to org '{args.org_name}'")
            else:
                print(f"Org '{args.org_name}' not found.")
        elif args.org_command == "unlink":
            if unlink_repo_from_org(args.path, args.org_name):
                print(f"Unlinked {os.path.abspath(args.path)} from org '{args.org_name}'")
            else:
                print(f"Failed to unlink. Org '{args.org_name}' or repo path not found.")
        elif args.org_command == "link-repos":
            from data.graph.org_graph import get_org_graph, invalidate_org_graph  # pylint: disable=import-outside-toplevel
            for _p in (args.repo_a, args.repo_b):
                _err = _org_path_error(_p)
                if _err:
                    print(f"Error: {_err}", file=sys.stderr)
                    sys.exit(1)
            if os.path.realpath(args.repo_a) == os.path.realpath(args.repo_b):
                print("Error: cannot link a repo to itself.", file=sys.stderr)
                sys.exit(1)
            invalidate_org_graph()
            og = get_org_graph()
            registered = {os.path.realpath(r) for r in og.list_repos()}
            for _p in (args.repo_a, args.repo_b):
                if os.path.realpath(_p) not in registered:
                    print(
                        f"Error: repo is not registered in the org graph: {os.path.abspath(_p)} "
                        "(run 'cognirepo init' there first).",
                        file=sys.stderr,
                    )
                    sys.exit(1)
            og.link(args.repo_a, args.repo_b, kind=args.edge_type)
            og.save()
            print(
                f"Linked {os.path.basename(os.path.abspath(args.repo_a))} "
                f"→ {os.path.basename(os.path.abspath(args.repo_b))} "
                f"[{args.edge_type}]"
            )
        elif args.org_command == "unlink-repos":
            from data.graph.org_graph import get_org_graph, invalidate_org_graph  # pylint: disable=import-outside-toplevel
            invalidate_org_graph()
            og = get_org_graph()
            a, b = os.path.abspath(args.repo_a), os.path.abspath(args.repo_b)
            edges = og.find_edges(a, b, kind=args.edge_type)
            if not edges:
                kind = f" of type {args.edge_type}" if args.edge_type else ""
                print(f"Error: no edge{kind} between {a} and {b}.", file=sys.stderr)
                sys.exit(1)
            og.remove_edges(edges)
            og.save(removed=edges)
            print(f"Unlinked {os.path.basename(a)} and {os.path.basename(b)}")
        elif args.org_command == "rewire":
            from data.graph.org_graph import get_org_graph, invalidate_org_graph  # pylint: disable=import-outside-toplevel
            from intelligence.indexer.http_call_scanner import wire_cross_service_edges  # pylint: disable=import-outside-toplevel
            from core.config.paths import _CTX_DIR, get_cognirepo_dir_for_repo  # pylint: disable=import-outside-toplevel
            invalidate_org_graph()
            og = get_org_graph()
            all_repos = [os.path.abspath(r) for r in og.list_repos()]
            indexed = [
                r for r in all_repos
                if os.path.isdir(get_cognirepo_dir_for_repo(r))
            ]
            total = 0
            for caller in indexed:
                cog_dir = get_cognirepo_dir_for_repo(caller)
                if not os.path.exists(os.path.join(cog_dir, "index", "http_calls.json")):
                    continue
                token = _CTX_DIR.set(cog_dir)
                try:
                    siblings = [r for r in indexed if r != caller]
                    n = wire_cross_service_edges(caller, siblings)
                    if n:
                        print(f"  {os.path.basename(caller)}: {n} CALLS_API edge(s) wired")
                    total += n
                finally:
                    _CTX_DIR.reset(token)
            print(f"Rewire complete — {total} CALLS_API edge(s) across {len(indexed)} indexed repo(s).")
            try:
                from data.memory.episodic_memory import log_event as _log_rewire_event  # pylint: disable=import-outside-toplevel
                _log_rewire_event(
                    f"org rewire completed: {total} edges across {len(indexed)} repos",
                    metadata={"type": "index_event", "edges": total, "repos": len(indexed)},
                )
            except Exception:  # pylint: disable=broad-except
                pass  # non-fatal — rewire already succeeded
        elif args.org_command == "graph":
            from data.graph.org_graph import get_org_graph  # pylint: disable=import-outside-toplevel
            og = get_org_graph()
            if getattr(args, "json", False):
                print(json.dumps(og.to_dict(), indent=2))
            else:
                summary = og.summary()
                print(f"Org graph: {summary['repo_count']} repos, {summary['edge_count']} edges")
                repos = og.list_repos()
                for repo in repos:
                    deps = og.get_dependencies(repo, depth=1)
                    repo_name = os.path.basename(repo)
                    if deps:
                        dep_names = ", ".join(d["name"] for d in deps)
                        print(f"  {repo_name}  →  [{dep_names}]")
                    else:
                        print(f"  {repo_name}  (no outgoing deps)")
        elif args.org_command == "project":
            if args.project_command == "create":
                if create_project(args.org, args.project, args.description):
                    print(f"Created project '{args.project}' in org '{args.org}'")
                else:
                    print(f"Project '{args.project}' already exists in org '{args.org}'.")
            elif args.project_command == "list":
                projects = list_projects(args.org)
                if not projects:
                    print(f"No projects in org '{args.org}'.")
                else:
                    print(f"Projects in '{args.org}':")
                    for pname, pdata in projects.items():
                        desc = pdata.get("description", "")
                        print(f"  {pname}" + (f"  — {desc}" if desc else ""))
                        for repo in pdata.get("repos", []):
                            print(f"    - {repo}")
            elif args.project_command == "link":
                if link_repo_to_project(args.path, args.org, args.project):
                    print(f"Linked {os.path.abspath(args.path)} to project '{args.org}/{args.project}'")
                else:
                    print(f"Project '{args.project}' not found in org '{args.org}'.")
            elif args.project_command == "unlink":
                if unlink_repo_from_project(args.path, args.org, args.project):
                    print(f"Unlinked {os.path.abspath(args.path)} from '{args.org}/{args.project}'")
                else:
                    print(f"Repo not linked to '{args.org}/{args.project}'.")
            else:
                print("Usage: cognirepo org project <create|list|link|unlink> ...")
        return

    if args.command == "watch":
        from interface.cli.daemon import (  # pylint: disable=import-outside-toplevel
            heartbeat_age_seconds_for_path,
            read_heartbeat,
            read_heartbeat_for_path,
            is_watcher_running_for_path,
        )
        abs_watch_path = os.path.abspath(args.path)

        if args.autostart:
            sys.exit(_cmd_watch_autostart(abs_watch_path, args.autostart))

        if args.status:
            # Path-scoped: an unrelated process rooted elsewhere can own the
            # heartbeat slot, which is how "Daemon: not running" used to print
            # next to "Heartbeat: OK". See COGNIREPO-D-C.
            hb = read_heartbeat_for_path(abs_watch_path)
            running = is_watcher_running_for_path(abs_watch_path)
            if running:
                print(f"  Daemon     : running (PID {running['pid']}, name: {running['name']})")
                print(f"  Started    : {running.get('started', 'unknown')}")
            else:
                print("  Daemon     : not running")
            age = heartbeat_age_seconds_for_path(abs_watch_path)
            if age is None:
                _foreign = read_heartbeat()
                if _foreign and not hb:
                    print(
                        f"  Heartbeat  : none for this path "
                        f"(slot held by PID {_foreign.get('pid', '?')} "
                        f"watching {_foreign.get('path', '?')})"
                    )
                else:
                    print("  Heartbeat  : no heartbeat file")
            elif age < 60:
                print(f"  Heartbeat  : OK ({age:.0f}s ago)")
            else:
                print(f"  Heartbeat  : STALE ({age:.0f}s ago — daemon may be stuck)")
            if hb:
                print(f"  Watch path : {hb.get('path', '?')}")
            return

        if args.ensure_running:
            age = heartbeat_age_seconds_for_path(abs_watch_path)
            running = is_watcher_running_for_path(abs_watch_path)
            if running and (age is None or age < 60):
                print(f"[cognirepo] Watcher already running (PID {running['pid']}).")
                return
            print("[cognirepo] Starting watcher (--ensure-running)...")
            # the detached watcher loads its own graph/index; loading them here only to throw them
            # away cost hundreds of MB and seconds on every call (COGNIREPO-127)
            _start_watcher(abs_watch_path, None, None, daemon=True)
            return

        if getattr(args, "foreground", False):
            running = is_watcher_running_for_path(abs_watch_path)
            if running:
                print(f"[cognirepo] Watcher already running for this path (PID {running['pid']}); "
                      "not starting a second one.")
                return
            from data.graph.knowledge_graph import KnowledgeGraph  # pylint: disable=import-outside-toplevel
            from intelligence.indexer.ast_indexer import ASTIndexer  # pylint: disable=import-outside-toplevel
            kg = KnowledgeGraph()
            indexer = ASTIndexer(graph=kg)
            indexer.load()
            _start_watcher(abs_watch_path, kg, indexer, daemon=False)
            return

        print("Use --status, --ensure-running, --serve or --autostart on|off. See: cognirepo watch --help")
        return

    if args.command == "install-hooks":
        sys.exit(_cmd_install_hooks())

    if args.command == "uninstall-hooks":
        sys.exit(_cmd_uninstall_hooks())

    if args.command == "update-directives":
        sys.exit(_cmd_update_directives())

    if args.command == "list":
        from interface.cli.daemon import (  # pylint: disable=import-outside-toplevel
            print_watcher_list, view_watcher_logs, stop_watcher_and_wait,
            CLI_STOP_WAIT_SECS,
        )
        if args.view or args.stop:
            if not args.name:
                print("--view and --stop require -n <PID_OR_NAME>.", file=sys.stderr)
                sys.exit(1)
            if args.view:
                view_watcher_logs(args.name)
            elif args.stop:
                # Waits for the process to be GONE before reporting success (COGNIREPO-126):
                # it used to print "Sent SIGTERM" and clear the registration immediately, while
                # the watcher was still flushing — and `--ensure-running` then started a second one.
                outcome = stop_watcher_and_wait(args.name)
                if outcome == "stopped":
                    print(f"[cognirepo] Watcher '{args.name}' stopped.")
                elif outcome == "killed":
                    print(f"[cognirepo] Watcher '{args.name}' did not exit within "
                          f"{CLI_STOP_WAIT_SECS:.0f}s and was killed (SIGKILL). Unflushed edits may be "
                          "missing from the index — run: cognirepo index-repo --changed-only",
                          file=sys.stderr)
                elif outcome == "embedded":
                    print(f"[cognirepo] '{args.name}' is the watcher thread inside a running "
                          "`cognirepo serve` (an agent session); stopping it would stop that server, "
                          "so nothing was signalled. It ends with that session.", file=sys.stderr)
                    sys.exit(1)
                elif outcome == "failed":
                    print(f"[cognirepo] Could not stop watcher '{args.name}': it is still running. "
                          "Its registration was left in place so no second watcher is started.",
                          file=sys.stderr)
                    sys.exit(1)
                else:
                    print(f"[cognirepo] No running watcher found matching '{args.name}'.",
                          file=sys.stderr)
                    sys.exit(1)
        elif getattr(args, "org", False):
            _cmd_list_orgs()
        elif getattr(args, "mcp", False):
            _cmd_list_mcp()
        else:
            # Default: show MCP servers then running daemons
            _cmd_list_mcp()
            print("\nRunning daemons:")
            print_watcher_list()
        return

    if args.command == "delete":
        _cmd_delete(args)
        return

    if args.command == "ask":
        _cmd_ask_local(
            query=args.query or "",
            verbose=getattr(args, "verbose", False),
            top_k=getattr(args, "top_k", 5),
        )
        return

    # ── routable commands ─────────────────────────────────────────────────
    if True:
        if args.command == "store-memory":
            if not (args.text or "").strip():
                _exit_empty_text("Memory text", 'cognirepo store-memory "your note"')
            try:
                _print_results(_direct_store(args.text, args.source, getattr(args, "global_scope", False)))
            except StoreUnreadableError as exc:
                _exit_store_unreadable(exc)

        elif args.command == "retrieve-memory":
            if not (args.query or "").strip():
                _exit_empty_text("Search query", 'cognirepo retrieve-memory "what you are looking for"')
            if getattr(args, "global_scope", False) and getattr(args, "include_archived", False):
                print("--include-archived searches the project store's archive; it cannot be "
                      "combined with --global", file=sys.stderr)
                sys.exit(2)
            results = _direct_retrieve(args.query, args.top_k, getattr(args, "global_scope", False),
                                       getattr(args, "include_archived", False))
            _print_results(results)
            if not results:
                _maybe_tip_index_repo()

        elif args.command == "user-prefs":
            from data.memory.user_memory import (  # pylint: disable=import-outside-toplevel
                set_preference, list_preferences, get_behaviour_summary,
            )
            if args.set:
                key, value = args.set
                set_preference(key, value)
                print(f"Set {key} = {value!r}  (stored in ~/.cognirepo/user/behaviour.json)")
                if not _behaviour_tracking_on():
                    print("note: behaviour_tracking is off for this repo, so agents will not see this "
                          "preference (get_user_profile / get_agent_bootstrap) until you set "
                          "\"behaviour_tracking\": true in .cognirepo/config.json", file=sys.stderr)
            elif args.behaviour:
                summary = get_behaviour_summary()
                if not summary:
                    print("No behaviour patterns recorded yet.")
                else:
                    print("User behaviour patterns (global):")
                    for action, info in sorted(summary.items()):
                        print(f"  {action:<25} count={info['count']}  last={info.get('last_seen','?')[:10]}")
            else:
                prefs = list_preferences()
                if not prefs:
                    print("No preferences set. Use: cognirepo user-prefs --set <key> <value>")
                else:
                    print("User preferences (global ~/.cognirepo/):")
                    for k, v in prefs.items():
                        if not k.startswith("memory:"):
                            print(f"  {k}: {v}")

        elif args.command == "search-docs":
            results = _direct_search(args.query)
            if results:
                _print_search_results(results)
            else:
                print(f"No docs found matching: {args.query!r}")
                _maybe_tip_index_repo()

        elif args.command == "log-episode":
            try:
                meta = json.loads(args.meta)
            except json.JSONDecodeError as exc:
                print(f"--meta must be valid JSON: {exc}", file=sys.stderr)
                sys.exit(1)
            try:
                _print_results(_direct_log(args.event, meta))
            except StoreUnreadableError as exc:
                _exit_store_unreadable(exc)

        elif args.command == "history":
            _print_results(_direct_history(args.limit))

        # ── graph / symbol queries (COGNIREPO-D-D) ────────────────────────────
        elif args.command in (
            "episodic-search", "lookup-symbol", "who-calls", "subgraph", "graph-stats",
        ):
            # Import here: mcp_server pulls FastMCP + the embedding stack, which
            # every other subcommand would otherwise pay for at startup.
            from interface.server import mcp_server as _srv  # pylint: disable=import-outside-toplevel
            if args.command == "episodic-search":
                _print_results(_srv.episodic_search(args.query, limit=args.limit))
            elif args.command == "lookup-symbol":
                _locs = _srv.lookup_symbol(args.name, include_org=args.include_org)
                _warn_if_foreign_store(_srv._get_indexer().index_data)  # pylint: disable=protected-access
                for _loc in _locs:
                    if "hint" in _loc:  # a miss: the tool says what to do next (COG-35)
                        print(_loc["hint"])
                    else:
                        print(f"  {_loc.get('file')}:{_loc.get('line')}  "
                              f"[{_loc.get('type', 'UNKNOWN')}]")
            elif args.command == "who-calls":
                _print_results(_srv.who_calls(args.function))
            elif args.command == "subgraph":
                _print_results(_srv.subgraph(args.entity, depth=args.depth))
            else:  # graph-stats
                _print_results(_srv.graph_stats())

        elif args.command == "graph":
            if getattr(args, "graph_command", None) == "repair":
                sys.exit(_cmd_graph_repair(apply=getattr(args, "apply", False)))
            if getattr(args, "graph_command", None) == "restore":
                sys.exit(_cmd_graph_restore(apply=args.apply, force=args.force))
            if getattr(args, "graph_command", None) == "prune-quarantine":
                sys.exit(_cmd_graph_prune_quarantine(days=args.days, apply=args.apply))
            if getattr(args, "graph_command", None) == "backend":
                sys.exit(_cmd_graph_backend(as_json=args.json))
            if getattr(args, "graph_command", None) == "migrate":
                sys.exit(_cmd_graph_migrate(args.to, dry_run=args.dry_run, replace=args.replace,
                                            stop_watcher=args.stop_watcher, as_json=args.json))
            print("Usage: cognirepo graph repair|restore|prune-quarantine|backend|migrate")
            sys.exit(2)

        elif args.command == "mcp-setup":
            from interface.cli.init_project import setup_mcp  # pylint: disable=import-outside-toplevel
            _proj_path = os.path.abspath(".")
            setup_mcp(
                targets=args.targets or ["claude"],
                project_name=os.path.basename(_proj_path),
                project_path=_proj_path,
                global_scope=args.global_scope,
            )


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrupted, closing gracefully.")
        sys.exit(130)
