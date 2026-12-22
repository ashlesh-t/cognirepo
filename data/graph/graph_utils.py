# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Utility functions for the CogniRepo knowledge graph.
No imports from graph/ — safe to import anywhere.
"""
import re
from typing import Callable, Iterable


# ── entity extraction ─────────────────────────────────────────────────────────

_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_FILE_EXT = re.compile(r"\b\w[\w/]*\.\w{1,6}\b")


def extract_entities_from_text(text: str) -> list[str]:
    """
    Lightweight rule-based entity extractor — no NER model.

    Pulls:
    - CamelCase tokens (class / type names)
    - snake_case tokens with at least one underscore
    - file-path-like tokens ending with a known extension (.py, .md, .ts, …)

    Returns a deduplicated list of candidate entity strings.
    """
    entities: list[str] = []
    seen: set[str] = set()

    for token in re.split(r"[\s,;:()\[\]{}'\"]+", text):
        token = token.strip(".")
        if not token or len(token) < 2:
            continue

        candidates = []

        # file-path-like  (auth.py, retrieval/hybrid.py)
        if _FILE_EXT.match(token):
            candidates.append(token)

        # snake_case  (verify_token, store_memory)
        if "_" in token and token.replace("_", "").isalpha():
            candidates.append(token)

        # CamelCase  (AuthHandler, LocalVectorDB)
        if re.search(r"[A-Z]", token) and re.search(r"[a-z]", token):
            candidates.append(token)
            # also add individual words split out of camelCase
            words = _CAMEL.sub("_", token).lower().split("_")
            candidates.extend(w for w in words if len(w) > 2)

        for c in candidates:
            if c not in seen:
                seen.add(c)
                entities.append(c)

    return entities


# ── node ID construction ──────────────────────────────────────────────────────

def make_node_id(entity_type: str, name: str, file: str | None = None) -> str:
    """
    Deterministic node ID generator.

    | entity_type        | result example                        |
    |--------------------|---------------------------------------|
    | FILE               | "auth/auth.py"                        |
    | FUNCTION / CLASS   | "auth/auth.py::verify_token"          |
    | CONCEPT            | "concept::jwt_auth"                   |
    | QUERY              | "q_<name>" (caller supplies uuid hex) |
    | SESSION            | "s_<name>"                            |
    | USER_ACTION        | "action_<name>"                       |
    """
    etype = entity_type.upper()
    if etype == "FILE":
        return name
    if etype in ("FUNCTION", "CLASS"):
        if file:
            return f"{file}::{name}"
        return f"symbol::{name}"
    if etype == "CONCEPT":
        return f"concept::{name.lower()}"
    if etype == "QUERY":
        return f"q_{name}"
    if etype == "SESSION":
        return f"s_{name}"
    if etype == "USER_ACTION":
        return f"action_{name}"
    return f"{etype.lower()}::{name}"


def behaviour_key(name: str, file: str | None = None) -> str:
    """Key hit counts are recorded and looked up under: always file-qualified, for every symbol
    type (make_node_id drops the file for constants/variables, so those would share counts)."""
    if name and file:
        return f"{file}::{name}"
    return name or file or ""


def node_id_from_symbol_record(symbol: dict, file_path: str) -> str:
    """
    Convenience wrapper for ASTIndexer symbol records.
    symbol = {"name": "verify_token", "type": "FUNCTION", ...}
    """
    return make_node_id(symbol["type"], symbol["name"], file_path)


# ── bounded subgraph traversal ────────────────────────────────────────────────

def bounded_subgraph_bfs(
    start: str,
    radius: int,
    max_nodes: int,
    hub_degree_limit: int,
    adjacency: Callable[[list[str]], dict[str, Iterable[str]]],
    degrees: Callable[[Iterable[str]], dict[str, int]],
    skip_nodes: Callable[[Iterable[str]], set[str]] | None = None,
) -> tuple[list[str], bool]:
    """Deterministic bounded BFS around ``start`` for the subgraph tools (#467).

    Both graph backends (networkx and SQLite) call this so a truncated
    ``subgraph_around`` keeps the *same* nodes on either backend. The rule is the
    one from the issue: hop distance first, then total degree (highest first),
    then node id. Hop distance is fixed per BFS level, so candidates are ranked
    by ``(-degree, node_id)`` before ``max_nodes`` is applied; the returned list
    is sorted the same way and is therefore stable across runs and hash seeds.
    Keeping the most connected candidates first means a cap retains
    well-connected neighbours instead of dropping them for low-degree leaves
    and test functions.

    ``adjacency`` maps each frontier node to its in- and out-neighbours in one
    batched call (the SQLite backend must not issue one query per node), and
    ``degrees`` maps a batch of node ids to their total degree. ``skip_nodes``,
    when provided, maps a batch of candidate ids to a set of neighbours that
    should be excluded during expansion (e.g. builtin ``CONCEPT`` nodes) so
    they neither enter ``visited`` nor consume ``max_nodes`` slots; ``start``
    itself is always kept. Nodes whose degree exceeds ``hub_degree_limit`` are
    never visited; neither skipped nodes nor the hub limit alone set
    ``truncated``. ``truncated`` reports that the node cap stopped the
    expansion with candidates still waiting — reaching the cap exactly on the
    last reachable node is a complete result, not a truncation.

    Returns ``(ordered_nodes, truncated)``; ``ordered_nodes`` always starts with
    ``start`` and is ordered by ``(hop, -degree, node_id)``.
    """
    ordered: list[str] = [start]
    depths: dict[str, int] = {start: 0}
    node_degrees: dict[str, int] = {}
    start_degree = degrees([start]).get(start)
    if start_degree is not None:
        node_degrees[start] = start_degree
    visited: set[str] = {start}
    frontier: list[str] = [start]
    truncated = False

    for hop in range(1, max(radius, 0) + 1):
        if truncated or not frontier:
            break
        adjacent = adjacency(frontier)
        candidates: dict[str, None] = {}
        for node in frontier:
            for neighbour in adjacent.get(node, ()):
                if neighbour not in visited:
                    candidates[neighbour] = None
        if not candidates:
            break
        skipped = skip_nodes(candidates) if skip_nodes is not None else set()
        kept_candidates = [n for n in candidates if n not in skipped] if skipped else list(candidates)
        if not kept_candidates:
            break
        candidate_degrees = degrees(kept_candidates)
        ranked = sorted(
            (
                n for n in kept_candidates
                if candidate_degrees.get(n, 0) <= hub_degree_limit
            ),
            key=lambda n, cd=candidate_degrees: (-cd.get(n, 0), n),
        )
        next_frontier: list[str] = []
        for neighbour in ranked:
            if len(visited) >= max_nodes:
                truncated = True
                break
            visited.add(neighbour)
            depths[neighbour] = hop
            node_degrees[neighbour] = candidate_degrees.get(neighbour, 0)
            next_frontier.append(neighbour)
        frontier = next_frontier

    ordered = sorted(
        visited, key=lambda n: (depths[n], -node_degrees.get(n, 0), n)
    )
    return ordered, truncated


# ── subgraph formatting ───────────────────────────────────────────────────────

def format_subgraph_for_context(subgraph: dict) -> str:
    """
    Convert {"nodes": [...], "edges": [...]} to a compact string
    suitable for injection into an LLM context window.
    """
    lines: list[str] = []

    nodes = subgraph.get("nodes", [])
    edges = subgraph.get("edges", [])

    if nodes:
        lines.append("Graph nodes:")
        for n in nodes:
            node_id = n.get("node_id", "?")
            ntype = n.get("type", "?")
            hops = n.get("hops")
            hop_str = f"  ({hops} hop{'s' if hops != 1 else ''} away)" if hops is not None else ""
            lines.append(f"  {node_id} [{ntype}]{hop_str}")

    if edges:
        lines.append("Relationships:")
        for e in edges:
            lines.append(f"  {e.get('src')} --{e.get('rel')}--> {e.get('dst')}")

    return "\n".join(lines) if lines else "(empty graph)"
