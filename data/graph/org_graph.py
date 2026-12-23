# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
graph/org_graph.py — Bidirectional inter-repo dependency graph.

Stores a global NetworkX MultiDiGraph linking repos within an organization.
Each repo is a node; edges represent dependency relationships keyed by
``"<kind>:<direction>"`` so distinct edge kinds (e.g. CHILD_OF and CALLS_API)
between the same pair of repos coexist without overwriting one another.

Persisted at: ~/.cognirepo/org_graph.pkl

Edge types:
  IMPORTS       — A's manifest (pyproject.toml, package.json, go.mod, etc.)
                  lists B as a dependency
  CALLS_API     — A contains HTTP client calls to B's known service URL patterns
  SHARES_SCHEMA — A and B both import from the same shared models/proto repo
  CHILD_OF      — A is a child service registered under parent repo B
  DISCOVERED    — relationship discovered dynamically

Both directions are stored explicitly (A→B and B→A with direction attr)
so get_dependents() is O(degree) rather than requiring a full graph reversal.
"""
from __future__ import annotations

import logging
import os
import pickle
from typing import Literal

import networkx as nx
from core.config.atomic import atomic_write
from core.config.lock import StoreBusy
from core.config.safe_read import looks_encrypted
from core.security.store_crypto import decode_store

logger = logging.getLogger(__name__)


#: how long an org-graph operation waits for another process before giving up with StoreBusy.
#: The lock used to have NO timeout: one hung holder blocked link_repos / org searches in every repo
#: on the machine, forever (COGNIREPO-141).
_ORG_LOCK_TIMEOUT = 15.0


def _org_lock_path() -> str:
    """Lock file next to the org graph it protects.

    Default graph (``~/.cognirepo/org_graph.pkl``) keeps the historical name ``org_graph.lock`` so a
    process running an older version still excludes this one. A graph moved with
    ``COGNIREPO_ORG_GRAPH`` gets ``<file>.lock`` beside it — before, every override still contended
    on the one real-home lock.
    """
    graph = _graph_path()
    if os.path.abspath(graph) == os.path.abspath(_ORG_GRAPH_FILE):
        return os.path.join(os.path.dirname(_ORG_GRAPH_FILE), "org_graph.lock")
    return graph + ".lock"


def _org_lock():
    """Cross-process lock for the org graph: re-entrant for a thread, bounded wait, StoreBusy on timeout."""
    from core.config.lock import store_lock  # pylint: disable=import-outside-toplevel
    path = _org_lock_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)   # FileLock cannot create the directory
    return store_lock(timeout=_ORG_LOCK_TIMEOUT, lock_path=path)

EdgeKind = Literal["IMPORTS", "CALLS_API", "SHARES_SCHEMA", "CHILD_OF", "DISCOVERED"]
_VALID_EDGE_KINDS: frozenset[str] = frozenset({"IMPORTS", "CALLS_API", "SHARES_SCHEMA", "CHILD_OF", "DISCOVERED"})
_ORG_GRAPH_FILE = os.path.join(os.path.expanduser("~"), ".cognirepo", "org_graph.pkl")


def _graph_path() -> str:
    return os.environ.get("COGNIREPO_ORG_GRAPH", _ORG_GRAPH_FILE)


def _edge_key(kind: str, direction: str) -> str:
    """Stable MultiDiGraph edge key so distinct kinds/directions coexist per repo pair."""
    return f"{kind}:{direction}"


def _upgrade_to_multidigraph(graph: nx.DiGraph | nx.MultiDiGraph) -> nx.MultiDiGraph:
    """Convert legacy pickled nx.DiGraph instances to nx.MultiDiGraph in memory."""
    if isinstance(graph, nx.MultiDiGraph):
        return graph
    mg = nx.MultiDiGraph()
    mg.graph.update(getattr(graph, "graph", {}))
    for n, d in graph.nodes(data=True):
        mg.add_node(n, **d)
    for u, v, d in graph.edges(data=True):
        kind = str(d.get("kind", "DISCOVERED"))
        direction = str(d.get("direction", "forward"))
        mg.add_edge(u, v, key=_edge_key(kind, direction), **d)
    return mg


class OrgGraph:
    """
    Bidirectional inter-repo dependency graph for an organization.

    Nodes: absolute repo paths (str)
    Edges: (src, dst, key="<kind>:<direction>",
            {"kind": EdgeKind, "direction": "forward"|"reverse", "auto": bool})
    """

    def __init__(self) -> None:
        self.G: nx.MultiDiGraph = nx.MultiDiGraph()
        self._stamp: tuple | None = None
        self._load()

    # ── persistence ───────────────────────────────────────────────────────────

    @staticmethod
    def _disk_stamp() -> tuple | None:
        """Fingerprint of the graph file, so a cached copy can tell when another process changed it."""
        path = _graph_path()
        try:
            st = os.stat(path)
        except OSError:
            return (path, None)
        return (path, st.st_mtime_ns, st.st_size, st.st_ino)

    def _load(self) -> None:
        path = _graph_path()
        self._stamp = self._disk_stamp()  # taken before reading: a newer write is then seen next time
        if not os.path.exists(path):
            self._migrate_from_orgs_json()
            return
        try:
            with _org_lock():
                with open(path, "rb") as f:
                    raw = f.read()
            from core.security import get_storage_config  # pylint: disable=import-outside-toplevel
            encrypt, project_id = get_storage_config()
            if encrypt and project_id:
                from core.security.encryption import get_or_create_key, decrypt_bytes  # pylint: disable=import-outside-toplevel
                raw = decrypt_bytes(raw, get_or_create_key(project_id))
            elif looks_encrypted(raw):
                raw = decode_store(raw, path)
            self.G = _upgrade_to_multidigraph(pickle.loads(raw))  # nosec B301
        except StoreBusy:
            # NOT "start fresh": an empty in-memory graph would answer every org query with
            # "no repos" and no error. Let the caller see the retryable busy condition.
            raise
        except FileNotFoundError:
            logger.debug("OrgGraph: no graph file at %s — starting fresh", path)
            self.G = nx.MultiDiGraph()
        except (EOFError, pickle.UnpicklingError):
            logger.debug("OrgGraph: graph file empty or corrupt at %s — starting fresh", path)
            self.G = nx.MultiDiGraph()
        except Exception as exc:  # pylint: disable=broad-except
            # Recoverable — always start fresh. Logged at DEBUG because the graph
            # rebuilds itself on the next save; a WARNING here is misleading noise.
            msg = str(exc) or type(exc).__name__
            logger.debug("OrgGraph: failed to load %s (%s) — starting fresh", path, msg)
            self.G = nx.MultiDiGraph()
            # Remove the corrupt file so it doesn't trigger this on every startup.
            try:
                os.remove(path)
                logger.debug("OrgGraph: removed unloadable file %s", path)
            except OSError:
                pass

    def _migrate_from_orgs_json(self) -> None:
        """One-time migration: read orgs.json repo lists into the org graph."""
        try:
            orgs_path = os.path.join(os.path.expanduser("~"), ".cognirepo", "orgs.json")
            if not os.path.exists(orgs_path):
                return
            import json  # pylint: disable=import-outside-toplevel
            with open(orgs_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            migrated = 0
            for org_data in data.values():
                if not isinstance(org_data, dict):
                    continue
                for repo in org_data.get("repos", []):
                    if os.path.isdir(repo):
                        self.add_repo(repo)
                        migrated += 1
                for proj in org_data.get("projects", {}).values():
                    repos = proj.get("repos", [])
                    for i, repo in enumerate(repos):
                        if os.path.isdir(repo):
                            parent = repos[0] if i > 0 else None
                            self.add_repo(repo, parent_path=parent)
                            migrated += 1
            if migrated:
                logger.info("OrgGraph: migrated %d repos from orgs.json", migrated)
                self.save()
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug("OrgGraph: orgs.json migration skipped: %s", exc)

    def save(self, removed: list[tuple[str, str, str]] | None = None) -> None:
        """Persist the graph. ``removed`` edges, ``(src, dst, key)`` triples as returned by
        ``find_edges()``, stay removed despite the merge with the on-disk graph."""
        import networkx as nx  # pylint: disable=import-outside-toplevel
        path = _graph_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            from core.security import get_storage_config  # pylint: disable=import-outside-toplevel
            encrypt, project_id = get_storage_config()
            # keychain access can block: do it before taking the lock every repo's org ops wait on
            org_key = None
            if encrypt and project_id:
                from core.security.encryption import get_or_create_key  # pylint: disable=import-outside-toplevel
                org_key = get_or_create_key(project_id)
            with _org_lock():
                # Re-read current on-disk state and compose with ours so concurrent
                # link_repos() calls from different agents are additive, not last-write-wins.
                if os.path.exists(path):
                    try:
                        with open(path, "rb") as f:
                            raw_disk = f.read()
                        if org_key is not None:
                            from core.security.encryption import decrypt_bytes  # pylint: disable=import-outside-toplevel
                            raw_disk = decrypt_bytes(raw_disk, org_key)
                        elif looks_encrypted(raw_disk):
                            raw_disk = decode_store(raw_disk, path)
                        disk_graph = _upgrade_to_multidigraph(
                            pickle.loads(raw_disk)  # nosec B301 — local file we wrote; optionally decrypted above
                        )
                        self.G = nx.compose(disk_graph, self.G)
                    except Exception:  # pylint: disable=broad-except
                        pass  # disk state unreadable — our in-memory state wins
                self.G.remove_edges_from(removed or [])
                raw = pickle.dumps(self.G, protocol=pickle.HIGHEST_PROTOCOL)
                if org_key is not None:
                    from core.security.encryption import encrypt_bytes  # pylint: disable=import-outside-toplevel
                    raw = encrypt_bytes(raw, org_key)
                atomic_write(path, raw)
                self._stamp = self._disk_stamp()
        except StoreBusy:
            raise   # StoreBusy is an OSError (TimeoutError): without this it was logged and swallowed,
                    # so link_repos() looked successful while the edge was dropped
        except OSError as exc:
            logger.error("OrgGraph: failed to save: %s", exc)

    # ── node management ───────────────────────────────────────────────────────

    def add_repo(
        self,
        path: str,
        parent_path: str | None = None,
        metadata: dict | None = None,
    ) -> None:
        """
        Register a repo node. If parent_path is given, adds a CHILD_OF edge
        so get_children(parent_path) returns this repo.
        """
        abs_path = os.path.realpath(os.path.normpath(path))
        node_attrs = {"node_type": "REPO", "name": os.path.basename(abs_path)}
        if parent_path:
            node_attrs["parent"] = os.path.realpath(os.path.normpath(parent_path))
        if metadata:
            node_attrs.update(metadata)
        self.G.add_node(abs_path, **node_attrs)
        if parent_path:
            abs_parent = os.path.realpath(os.path.normpath(parent_path))
            # Ensure parent node exists
            if not self.G.has_node(abs_parent):
                self.G.add_node(abs_parent, node_type="REPO", name=os.path.basename(abs_parent))
            self.G.add_edge(
                abs_path,
                abs_parent,
                key=_edge_key("CHILD_OF", "forward"),
                kind="CHILD_OF",
                direction="forward",
                auto=False,
            )
            self.G.add_edge(
                abs_parent,
                abs_path,
                key=_edge_key("CHILD_OF", "reverse"),
                kind="CHILD_OF",
                direction="reverse",
                auto=False,
            )

    def remove_repo(self, path: str) -> None:
        abs_path = os.path.abspath(path)
        if self.G.has_node(abs_path):
            self.G.remove_node(abs_path)

    def list_repos(self) -> list[str]:
        return [n for n, d in self.G.nodes(data=True) if d.get("node_type") == "REPO"]

    # ── edge management ───────────────────────────────────────────────────────

    def link(
        self,
        src: str,
        dst: str,
        kind: EdgeKind = "IMPORTS",
        bidirectional: bool = True,
        auto: bool = False,
        **extra_attrs: object,
    ) -> None:
        """
        Add a dependency edge src → dst.
        If bidirectional=True, also stores the reverse edge dst → src
        with direction="reverse" so get_dependents() is O(degree).

        extra_attrs: optional function-level annotations for CALLS_API edges:
          caller_fn        — name of the calling function
          caller_file      — relative path of the caller's file
          endpoint_pattern — URL pattern being called (e.g. "/users/{id}")
          endpoint_fn      — name of the handler function in the destination service
        """
        abs_src = os.path.abspath(src)
        abs_dst = os.path.abspath(dst)
        if abs_src == abs_dst:
            return
        self.add_repo(abs_src)
        self.add_repo(abs_dst)
        fwd_attrs = {"kind": kind, "direction": "forward", "auto": auto, **extra_attrs}
        self.G.add_edge(abs_src, abs_dst, key=_edge_key(kind, "forward"), **fwd_attrs)
        if bidirectional:
            self.G.add_edge(
                abs_dst,
                abs_src,
                key=_edge_key(kind, "reverse"),
                kind=kind,
                direction="reverse",
                auto=auto,
            )

    def unlink(self, src: str, dst: str, kind: EdgeKind | None = None) -> None:
        abs_src = os.path.abspath(src)
        abs_dst = os.path.abspath(dst)
        for u, v in [(abs_src, abs_dst), (abs_dst, abs_src)]:
            edge_dict = self.G.get_edge_data(u, v)
            if not edge_dict:
                continue
            keys_to_remove = [
                k for k, d in edge_dict.items()
                if kind is None or d.get("kind") == kind
            ]
            for k in keys_to_remove:
                self.G.remove_edge(u, v, key=k)

    def find_edges(
        self,
        a: str,
        b: str,
        kind: str | None = None,
        *,
        exclude_kinds: frozenset[str] = frozenset({"CHILD_OF"}),
    ) -> list[tuple[str, str, str]]:
        """``(src, dst, key)`` of every edge between *a* and *b*, in either direction.

        *kind* keeps only that edge kind. ``CHILD_OF`` links are left out by default: they
        record where a service was registered, not a dependency, so ``unlink-repos`` must not
        touch them.
        """
        abs_a, abs_b = os.path.abspath(a), os.path.abspath(b)
        found: list[tuple[str, str, str]] = []
        for u, v in ((abs_a, abs_b), (abs_b, abs_a)):
            for key, data in (self.G.get_edge_data(u, v) or {}).items():
                edge_kind = data.get("kind")
                if edge_kind in exclude_kinds or (kind is not None and edge_kind != kind):
                    continue
                found.append((u, v, key))
        return found

    def remove_edges(self, edges: list[tuple[str, str, str]]) -> None:
        """Remove edges returned by ``find_edges()``; pass the same list to ``save(removed=...)``."""
        self.G.remove_edges_from(edges)

    # ── traversal ─────────────────────────────────────────────────────────────

    def get_dependencies(self, repo: str, depth: int = 2) -> list[dict]:
        """
        Return repos that `repo` depends on (forward edges), up to `depth` hops.
        Result includes edge type and hop distance.
        """
        abs_repo = os.path.abspath(repo)
        return self._bfs(abs_repo, direction="forward", max_depth=depth)

    def get_dependents(self, repo: str, depth: int = 2) -> list[dict]:
        """
        Return repos that depend ON `repo` (reverse edges), up to `depth` hops.
        """
        abs_repo = os.path.abspath(repo)
        return self._bfs(abs_repo, direction="reverse", max_depth=depth)

    def _bfs(self, start: str, direction: str, max_depth: int) -> list[dict]:
        from collections import deque  # pylint: disable=import-outside-toplevel
        if not self.G.has_node(start):
            return []
        visited: set[str] = {start}
        queue: deque[tuple[str, int]] = deque([(start, 0)])
        results: list[dict] = []
        while queue:
            node, dist = queue.popleft()
            if dist >= max_depth:
                continue
            newly_reached: list[str] = []
            seen_newly_reached: set[str] = set()
            for _, neighbor, edge_data in self.G.out_edges(node, data=True):
                if edge_data.get("direction") != direction:
                    continue
                if neighbor in visited:
                    continue
                entry = {
                    "repo": neighbor,
                    "name": os.path.basename(neighbor),
                    "kind": edge_data.get("kind", "IMPORTS"),
                    "depth": dist + 1,
                    "auto": edge_data.get("auto", False),
                }
                # Surface function-level CALLS_API metadata stored by
                # wire_cross_service_edges() — agents previously saw the edge
                # but not WHICH endpoint/function it represents.
                for _k in ("caller_fn", "caller_file", "endpoint_pattern", "endpoint_fn", "note"):
                    if _k in edge_data:
                        entry[_k] = edge_data[_k]
                results.append(entry)
                if neighbor not in seen_newly_reached:
                    seen_newly_reached.add(neighbor)
                    newly_reached.append(neighbor)
            visited.update(newly_reached)
            for neighbor in newly_reached:
                queue.append((neighbor, dist + 1))
        return results

    def link_repos(
        self,
        src: str,
        dst: str,
        kind: str = "IMPORTS",
        note: str = "",
        bidirectional: bool = True,
        auto: bool = False,
    ) -> None:
        """
        Record an inter-repo dependency edge. kind must be one of:
        IMPORTS, CALLS_API, SHARES_SCHEMA, CHILD_OF, DISCOVERED.
        Prefer this over link() for agent-driven edge creation.
        """
        edge_kind = kind if kind in _VALID_EDGE_KINDS else "DISCOVERED"
        extra = {"note": note} if note else {}
        self.link(src, dst, kind=edge_kind, bidirectional=bidirectional, auto=auto, **extra)  # type: ignore[arg-type]

    def get_forward_edge_data(
        self,
        src: str,
        dst: str,
        *,
        exclude_kinds: frozenset[str] = frozenset({"CHILD_OF", "DISCOVERED"}),
    ) -> dict:
        """Return the best matching forward edge metadata between *src* and *dst*."""
        edge_dict = self.G.get_edge_data(os.path.abspath(src), os.path.abspath(dst))
        if not edge_dict:
            return {}
        forward = [
            d for d in edge_dict.values()
            if d.get("direction") == "forward" and d.get("kind") not in exclude_kinds
        ]
        if not forward:
            forward = [d for d in edge_dict.values() if d.get("direction") == "forward"]
        if not forward:
            forward = list(edge_dict.values())
        for d in forward:
            if d.get("endpoint_pattern") or d.get("kind") == "CALLS_API":
                return dict(d)
        return dict(forward[0])

    def get_children(self, repo_path: str) -> list[str]:
        """Return direct children (repos registered with parent=repo_path), sorted.

        Two records name a child, and either is enough:

        - the child node's ``parent`` attribute, set by add_repo(). Graphs saved
          before #360 held one edge per direction, so a link_repos(service, parent, ...)
          of another kind could overwrite the CHILD_OF pair; the attribute survives it.
        - the parent→child CHILD_OF edge, which add_repo() stores with
          direction="reverse" (child→parent carries "forward"). link_repos(...,
          "CHILD_OF") creates that edge without the attribute.

        Following "forward" edges led to the node's own parent: a hub showed no
        children and every service saw the hub as its only sibling (#401). The
        stored graph is unchanged, so graphs written before the fix read correctly.
        """
        abs_path = os.path.abspath(repo_path)
        if not self.G.has_node(abs_path):
            return []
        children = {n for n, d in self.G.nodes(data=True) if d.get("parent") == abs_path}
        children.update(
            v for _, v, d in self.G.out_edges(abs_path, data=True)
            if d.get("kind") == "CHILD_OF"
            and d.get("direction") == "reverse"
        )
        return sorted(children)

    def get_parent(self, repo_path: str) -> str | None:
        """Return the absolute path of the parent repo, or None if not a child."""
        abs_path = os.path.abspath(repo_path)
        return self.G.nodes.get(abs_path, {}).get("parent")

    def get_siblings(self, repo_path: str) -> list[str]:
        """Return repos that share the same parent as repo_path."""
        abs_path = os.path.abspath(repo_path)
        node_data = self.G.nodes.get(abs_path, {})
        parent = node_data.get("parent")
        if not parent:
            return []
        return [c for c in self.get_children(parent) if c != abs_path]

    def root_repos(self) -> list[str]:
        """Return repos with no parent (org roots)."""
        return [
            n for n, d in self.G.nodes(data=True)
            if d.get("node_type") == "REPO" and not d.get("parent")
        ]

    def infer_import_edges(self, repo_path: str, ast_index: dict) -> int:
        """
        Scan ast_index for import statements. If an imported package name matches
        a known sibling repo name, add an IMPORTS edge. Returns count of edges added.
        """
        abs_path = os.path.abspath(repo_path)
        known_repos = {os.path.basename(r): r for r in self.list_repos() if r != abs_path}
        if not known_repos:
            return 0
        added = 0
        for _file, file_data in ast_index.get("files", {}).items():
            for sym in file_data.get("symbols", []):
                if sym.get("type") not in ("IMPORT", "FROM_IMPORT"):
                    continue
                imported = sym.get("name", "").split(".")[0].replace("-", "_")
                if imported in known_repos:
                    target = known_repos[imported]
                    if not self.G.has_edge(abs_path, target, key=_edge_key("IMPORTS", "forward")):
                        self.link(abs_path, target, kind="IMPORTS", bidirectional=False, auto=True)
                        added += 1
        return added

    def shortest_path(
        self,
        src: str,
        dst: str,
        *,
        exclude_kinds: frozenset[str] = frozenset({"CHILD_OF", "DISCOVERED"}),
    ) -> list[str]:
        abs_src = os.path.abspath(src)
        abs_dst = os.path.abspath(dst)
        if exclude_kinds:
            view = nx.subgraph_view(
                self.G,
                filter_edge=lambda u, v, k: self.G[u][v][k].get("kind") not in exclude_kinds,
            )
        else:
            view = self.G
        try:
            path = nx.shortest_path(view, abs_src, abs_dst)
            return path
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return []

    # ── serialization ─────────────────────────────────────────────────────────

    def to_dict(self) -> dict:
        """Serialize graph to a JSON-safe dict for MCP responses."""
        nodes = [
            {"repo": n, "name": os.path.basename(n), **d}
            for n, d in self.G.nodes(data=True)
        ]
        edges = [
            {
                "src": u,
                "dst": v,
                "src_name": os.path.basename(u),
                "dst_name": os.path.basename(v),
                **d,
            }
            for u, v, d in self.G.edges(data=True)
            if d.get("direction") == "forward"
        ]
        return {"nodes": nodes, "edges": edges, "repo_count": len(nodes)}

    def summary(self) -> dict:
        repos = self.list_repos()
        forward_edges = [
            (u, v, d) for u, v, d in self.G.edges(data=True)
            if d.get("direction") == "forward"
        ]
        return {
            "repo_count": len(repos),
            "edge_count": len(forward_edges),
            "repos": [os.path.basename(r) for r in repos],
        }


# ── module-level singleton (lazy) ─────────────────────────────────────────────

_ORG_GRAPH: OrgGraph | None = None


def get_org_graph() -> OrgGraph:
    global _ORG_GRAPH  # pylint: disable=global-statement
    if _ORG_GRAPH is None or _ORG_GRAPH._stamp != OrgGraph._disk_stamp():  # pylint: disable=protected-access
        # first use, or another process (the CLI, another agent) changed the file since we loaded it
        _ORG_GRAPH = OrgGraph()
    return _ORG_GRAPH


def invalidate_org_graph() -> None:
    global _ORG_GRAPH  # pylint: disable=global-statement
    _ORG_GRAPH = None
