# pylint: disable=missing-docstring, import-outside-toplevel, protected-access, redefined-outer-name
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tests/test_org_graph_children.py — parent/child traversal of the org graph (#401).

get_children() followed the child→parent edge, so a hub listed no children and
every service saw the hub as its only sibling.
"""
from __future__ import annotations

import os
import pickle

import networkx as nx
import pytest

SERVICES = ("auth", "billing", "catalog", "gateway")


@pytest.fixture()
def org(tmp_path, monkeypatch, isolated_cognirepo):  # pylint: disable=unused-argument
    """A hub with four services registered under it, on a private org graph file."""
    import data.graph.org_graph as og_module

    monkeypatch.setenv("COGNIREPO_ORG_GRAPH", str(tmp_path / "org_graph.pkl"))
    og_module.invalidate_org_graph()
    hub = tmp_path / "hub"
    hub.mkdir()
    services = []
    for name in SERVICES:
        service = tmp_path / name
        service.mkdir()
        services.append(os.path.realpath(service))
    graph = og_module.get_org_graph()
    for service in services:
        graph.add_repo(service, parent_path=str(hub))
    graph.save()
    yield graph, os.path.realpath(hub), services
    og_module.invalidate_org_graph()


def test_parent_lists_its_children(org):
    graph, hub, services = org
    assert sorted(graph.get_children(hub)) == sorted(services)


def test_child_has_no_children(org):
    graph, _hub, services = org
    for service in services:
        assert graph.get_children(service) == []


def test_service_siblings_are_the_other_services(org):
    graph, hub, services = org
    for service in services:
        siblings = graph.get_siblings(service)
        assert sorted(siblings) == sorted(s for s in services if s != service)
        assert hub not in siblings
    assert graph.get_siblings(hub) == []


def test_dependency_edges_are_not_children(org):
    """link() also stores a "reverse" edge (dst→src); only CHILD_OF ones are children."""
    graph, hub, services = org
    graph.link(services[0], services[1], kind="CALLS_API")

    assert graph.get_children(services[0]) == []
    assert graph.get_children(services[1]) == []
    assert sorted(graph.get_children(hub)) == sorted(services)


@pytest.mark.parametrize("kind", ["CALLS_API", "IMPORTS", "DISCOVERED"])
@pytest.mark.parametrize("service_is_src", [True, False], ids=["service-to-parent", "parent-to-service"])
def test_service_linked_to_its_parent_is_still_a_child(org, kind, service_is_src):
    """Another link between a service and its parent sits next to the CHILD_OF pair
    instead of replacing it (#360)."""
    graph, hub, services = org
    linked = services[0]
    if service_is_src:
        graph.link_repos(linked, hub, kind)
    else:
        graph.link_repos(hub, linked, kind)
    kinds = {d["kind"] for d in graph.G[hub][linked].values()}
    assert kinds == {"CHILD_OF", kind}  # both edges are there

    assert graph.get_children(hub) == sorted(services)
    assert graph.get_children(linked) == []
    assert sorted(graph.get_siblings(services[1])) == sorted(s for s in services if s != services[1])
    assert sorted(graph.get_siblings(linked)) == sorted(services[1:])


def test_child_of_edge_without_the_parent_attribute_is_still_a_child(org):
    """link_repos(child, parent, "CHILD_OF") stores the edges but no parent attribute."""
    graph, hub, services = org
    extra = os.path.join(os.path.dirname(hub), "extra")
    graph.link_repos(extra, hub, "CHILD_OF")
    assert "parent" not in graph.G.nodes[extra]

    assert graph.get_children(hub) == sorted([*services, extra])


def test_graph_written_before_the_fix_reads_correctly(tmp_path, monkeypatch, isolated_cognirepo):  # pylint: disable=unused-argument
    """The stored edge layout is unchanged: a pickle with the historical edges
    (child→parent "forward", parent→child "reverse") gives the right answer."""
    import data.graph.org_graph as og_module

    hub, one, two = (os.path.realpath(tmp_path / n) for n in ("hub", "one", "two"))
    old = nx.DiGraph()
    old.add_node(hub, node_type="REPO", name="hub")
    for child in (one, two):
        old.add_node(child, node_type="REPO", name=os.path.basename(child), parent=hub)
        old.add_edge(child, hub, kind="CHILD_OF", direction="forward", auto=False)
        old.add_edge(hub, child, kind="CHILD_OF", direction="reverse", auto=False)
    path = tmp_path / "old_org_graph.pkl"
    path.write_bytes(pickle.dumps(old, protocol=pickle.HIGHEST_PROTOCOL))
    monkeypatch.setenv("COGNIREPO_ORG_GRAPH", str(path))
    og_module.invalidate_org_graph()
    try:
        graph = og_module.get_org_graph()
        assert sorted(graph.get_children(hub)) == [one, two]
        assert graph.get_children(one) == []
        assert graph.get_siblings(one) == [two]
    finally:
        og_module.invalidate_org_graph()


def test_list_org_context_from_a_service_lists_the_other_services(org, monkeypatch):
    from interface.server.mcp_server import list_org_context

    _graph, hub, services = org
    monkeypatch.chdir(services[0])

    result = list_org_context()

    assert sorted(entry["path"] for entry in result["sibling_repos"]) == sorted(services[1:])
    assert hub not in [entry["path"] for entry in result["sibling_repos"]]
    assert "child_repos" not in result


def test_list_org_context_from_the_parent_lists_every_child(org, monkeypatch):
    from interface.server.mcp_server import list_org_context

    _graph, hub, services = org
    monkeypatch.chdir(hub)

    result = list_org_context()

    assert sorted(entry["path"] for entry in result["child_repos"]) == sorted(services)
    assert sorted(entry["name"] for entry in result["child_repos"]) == sorted(SERVICES)


# ── edge kinds coexist between the same two repos (#360) ──────────────────────

def test_two_kinds_between_the_same_repos_both_survive(org):
    graph, _hub, services = org
    a, b = services[0], services[1]
    graph.link_repos(a, b, "IMPORTS")
    graph.link_repos(a, b, "CALLS_API")

    forward = [e for e in graph.to_dict()["edges"] if (e["src"], e["dst"]) == (a, b)]
    assert sorted(e["kind"] for e in forward) == ["CALLS_API", "IMPORTS"]
    assert sorted(d["kind"] for d in graph.get_dependencies(a, depth=1) if d["repo"] == b) == [
        "CALLS_API", "IMPORTS",
    ]
    assert sorted(d["kind"] for d in graph.get_dependents(b, depth=1) if d["repo"] == a) == [
        "CALLS_API", "IMPORTS",
    ]


def test_unlink_with_a_kind_removes_only_that_kind(org):
    graph, _hub, services = org
    a, b = services[0], services[1]
    graph.link_repos(a, b, "IMPORTS")
    graph.link_repos(a, b, "CALLS_API")

    graph.unlink(a, b, kind="IMPORTS")

    assert {d["kind"] for d in graph.G[a][b].values()} == {"CALLS_API"}
    assert {d["kind"] for d in graph.G[b][a].values()} == {"CALLS_API"}


def test_forward_edge_data_keeps_the_endpoint_when_a_child_of_edge_shares_the_pair(org):
    graph, hub, services = org
    graph.link(services[0], hub, kind="CALLS_API", endpoint_pattern="/users/{id}")

    assert graph.get_forward_edge_data(services[0], hub)["endpoint_pattern"] == "/users/{id}"


def test_graph_written_before_the_fix_keeps_its_edges(tmp_path, monkeypatch, isolated_cognirepo):  # pylint: disable=unused-argument
    """An org_graph.pkl holding a plain DiGraph (one edge per pair) loads, keeps every edge
    and its attributes, and accepts a second kind between the same pair."""
    import data.graph.org_graph as og_module

    a, b = (os.path.realpath(tmp_path / n) for n in ("a", "b"))
    old = nx.DiGraph()
    for node in (a, b):
        old.add_node(node, node_type="REPO", name=os.path.basename(node))
    old.add_edge(a, b, kind="IMPORTS", direction="forward", auto=False, note="kept")
    old.add_edge(b, a, kind="IMPORTS", direction="reverse", auto=False)
    path = tmp_path / "old_org_graph.pkl"
    path.write_bytes(pickle.dumps(old, protocol=pickle.HIGHEST_PROTOCOL))
    monkeypatch.setenv("COGNIREPO_ORG_GRAPH", str(path))
    og_module.invalidate_org_graph()
    try:
        graph = og_module.get_org_graph()
        assert isinstance(graph.G, nx.MultiDiGraph)
        assert [(d["repo"], d["kind"], d.get("note")) for d in graph.get_dependencies(a)] == [(b, "IMPORTS", "kept")]
        assert [d["repo"] for d in graph.get_dependents(b)] == [a]

        graph.link_repos(a, b, "CALLS_API")
        graph.save()
        og_module.invalidate_org_graph()

        again = og_module.get_org_graph()
        assert sorted(d["kind"] for d in again.get_dependencies(a)) == ["CALLS_API", "IMPORTS"]
    finally:
        og_module.invalidate_org_graph()
