# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.
"""
subgraph_around returns nodes and edges in breadth-first order (#404).

Before, nodes and edges were built by iterating the ``visited`` set, whose
order follows string hashing and so changes with PYTHONHASHSEED. The subgraph
MCP tool trims those lists from the end to fit its response, so a different
random half survived on every run.
"""
import os
import subprocess
import sys
import textwrap

import networkx as nx

from data.graph.knowledge_graph import KnowledgeGraph

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _graph() -> KnowledgeGraph:
    """center -> a, b, c (depth 1); each of those -> two depth-2 children."""
    kg = KnowledgeGraph.__new__(KnowledgeGraph)  # skip disk load
    kg.G = nx.DiGraph()
    kg.G.add_node("center", type="FUNCTION")
    for parent in ("a", "b", "c"):
        kg.G.add_node(parent, type="FUNCTION")
        kg.G.add_edge("center", parent, rel="CALLS")
        for i in range(2):
            child = f"{parent}{i}"
            kg.G.add_node(child, type="FUNCTION")
            kg.G.add_edge(parent, child, rel="CALLS")
    return kg


def _depths(kg: KnowledgeGraph, start: str) -> dict:
    return nx.single_source_shortest_path_length(kg.G.to_undirected(), start)


def test_start_node_comes_first():
    result = _graph().subgraph_around("center", radius=2)
    assert result["nodes"][0]["node_id"] == "center"


def test_nodes_are_in_breadth_first_order():
    kg = _graph()
    depth = _depths(kg, "center")
    ids = [n["node_id"] for n in kg.subgraph_around("center", radius=2)["nodes"]]
    assert len(ids) == 10
    levels = [depth[n] for n in ids]
    assert levels == sorted(levels), f"depth 1 must come before depth 2: {ids}"


def test_start_node_edges_come_first():
    result = _graph().subgraph_around("center", radius=2)
    first_three = result["edges"][:3]
    assert all(e["src"] == "center" for e in first_three)
    # And no edge between two depth-2 nodes appears before a depth-1 edge.
    assert {e["dst"] for e in first_three} == {"a", "b", "c"}


def test_max_edges_keeps_the_nearest_edges():
    result = _graph().subgraph_around("center", radius=2, max_edges=3)
    assert result["truncated"] is True
    assert {(e["src"], e["dst"]) for e in result["edges"]} == {
        ("center", "a"), ("center", "b"), ("center", "c"),
    }


def test_trimming_from_the_end_keeps_start_and_neighbours():
    """The subgraph MCP tool halves the lists; the nearest half must survive."""
    result = _graph().subgraph_around("center", radius=2)
    half = result["nodes"][: len(result["nodes"]) // 2]
    assert {n["node_id"] for n in half} >= {"center", "a", "b", "c"}


_SCRIPT = textwrap.dedent("""
    import json, networkx as nx
    from data.graph.knowledge_graph import KnowledgeGraph
    kg = KnowledgeGraph.__new__(KnowledgeGraph)
    kg.G = nx.DiGraph()
    kg.G.add_node("mod::start", type="FUNCTION")
    for i in range(40):
        kg.G.add_node(f"mod::n{i}", type="FUNCTION")
        kg.G.add_edge("mod::start", f"mod::n{i}", rel="CALLS")
        for j in range(5):
            kg.G.add_node(f"mod::n{i}_{j}", type="FUNCTION")
            kg.G.add_edge(f"mod::n{i}", f"mod::n{i}_{j}", rel="CALLS")
    r = kg.subgraph_around("mod::start", radius=2, max_nodes=120, max_edges=60)
    print(json.dumps([[n["node_id"] for n in r["nodes"]],
                      [[e["src"], e["dst"]] for e in r["edges"]]]))
""")


def test_same_result_under_different_hash_seeds():
    outputs = set()
    for seed in range(10):
        env = dict(os.environ, PYTHONHASHSEED=str(seed))
        out = subprocess.run(
            [sys.executable, "-c", _SCRIPT],
            cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=True,
        ).stdout
        outputs.add(out)
    assert len(outputs) == 1, "subgraph_around output changed with PYTHONHASHSEED"
