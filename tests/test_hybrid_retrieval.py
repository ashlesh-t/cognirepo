# pylint: disable=missing-docstring, unnecessary-lambda, import-outside-toplevel, too-few-public-methods, duplicate-code
# pylint: disable=redefined-outer-name, unused-argument, broad-exception-caught, protected-access
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tests/test_hybrid_retrieval.py — hybrid retrieval merge + scoring tests.

Uses real SemanticMemory (no FAISS mock) against isolated temp store.
Graph and behaviour scores default to 0 (cold start) — tests the
formula degrades correctly to pure vector retrieval.
"""
from __future__ import annotations


class TestHybridRetriever:
    def test_returns_list(self):
        from data.memory.semantic_memory import SemanticMemory
        sm = SemanticMemory()
        sm.store("fixed JWT expiry in verify_token")
        sm.store("refactored session handling")

        from intelligence.retrieval.hybrid import HybridRetriever
        r = HybridRetriever()
        results = r.retrieve("auth JWT", top_k=2)
        assert isinstance(results, list)

    def test_final_score_present(self):
        from data.memory.semantic_memory import SemanticMemory
        sm = SemanticMemory()
        sm.store("authentication token verification logic")

        from intelligence.retrieval.hybrid import HybridRetriever
        r = HybridRetriever()
        results = r.retrieve("token auth", top_k=1)
        if results:
            assert "final_score" in results[0]
            assert 0.0 <= results[0]["final_score"] <= 1.0

    def test_top_k_respected(self):
        from data.memory.semantic_memory import SemanticMemory
        sm = SemanticMemory()
        for i in range(8):
            sm.store(f"memory item {i} about code and functions")

        from intelligence.retrieval.hybrid import HybridRetriever
        r = HybridRetriever()
        results = r.retrieve("code functions", top_k=3)
        assert len(results) <= 3

    def test_cold_start_no_crash(self):
        """Empty graph + no behaviour data → falls back to vector only."""
        from intelligence.retrieval.hybrid import HybridRetriever
        r = HybridRetriever()
        results = r.retrieve("anything at all", top_k=5)
        assert isinstance(results, list)

    def test_empty_store_returns_empty(self):
        from intelligence.retrieval.hybrid import HybridRetriever
        r = HybridRetriever()
        results = r.retrieve("query with no memories stored", top_k=5)
        assert isinstance(results, list)

    def test_hybrid_retrieve_function(self):
        from data.memory.semantic_memory import SemanticMemory
        sm = SemanticMemory()
        sm.store("debug the login flow for oauth")

        from intelligence.retrieval.hybrid import hybrid_retrieve
        results = hybrid_retrieve("oauth login", top_k=1)
        assert isinstance(results, list)

    def test_scores_sorted_descending(self):
        from data.memory.semantic_memory import SemanticMemory
        sm = SemanticMemory()
        sm.store("verify_token handles JWT expiry correctly")
        sm.store("unrelated topic about cooking recipes")
        sm.store("authentication middleware checks bearer token")

        from intelligence.retrieval.hybrid import HybridRetriever
        r = HybridRetriever()
        results = r.retrieve("JWT authentication token", top_k=3)
        scores = [res["final_score"] for res in results if "final_score" in res]
        assert scores == sorted(scores, reverse=True)


class TestGraphScoreSimilarToWeighting:
    """COGNIREPO-202 AC4 — SIMILAR_TO is weighted into _graph_score, not treated as a
    full-strength structural edge (non-regression: a real 1-hop edge still outscores it)."""

    def test_similar_to_only_link_discounted_below_real_edge(self):
        from data.graph.knowledge_graph import EdgeType, NodeType
        from intelligence.retrieval.hybrid import HybridRetriever

        r = HybridRetriever()
        r.graph.add_node("a.py::verify_a", NodeType.FUNCTION, file="a.py")
        r.graph.add_node("b.py::verify_b", NodeType.FUNCTION, file="b.py")
        r.graph.add_edge("a.py::verify_a", "b.py::verify_b", EdgeType.SIMILAR_TO, weight=0.9)
        r.graph.add_edge("b.py::verify_b", "a.py::verify_a", EdgeType.SIMILAR_TO, weight=0.9)
        r._undirected = r.graph.G.to_undirected()  # rebuild after manual edits

        similar_only_score = r._graph_score({"_symbol": "b.py::verify_b"}, ["a.py::verify_a"])

        r.graph.add_node("c.py::verify_c", NodeType.FUNCTION, file="c.py")
        r.graph.add_edge("a.py::verify_a", "c.py::verify_c", EdgeType.CALLED_BY)
        r.graph.add_edge("c.py::verify_c", "a.py::verify_a", EdgeType.CALLS)
        r._undirected = r.graph.G.to_undirected()

        real_edge_score = r._graph_score({"_symbol": "c.py::verify_c"}, ["a.py::verify_a"])

        assert 0.0 < similar_only_score < real_edge_score == 0.5

    def test_similar_to_plus_real_edge_not_discounted(self):
        """When a real structural edge ALSO connects the pair, no discount applies."""
        from data.graph.knowledge_graph import EdgeType, NodeType
        from intelligence.retrieval.hybrid import HybridRetriever

        r = HybridRetriever()
        r.graph.add_node("a.py::verify_a", NodeType.FUNCTION, file="a.py")
        r.graph.add_node("b.py::verify_b", NodeType.FUNCTION, file="b.py")
        r.graph.add_edge("a.py::verify_a", "b.py::verify_b", EdgeType.CALLED_BY)
        r.graph.add_edge("b.py::verify_b", "a.py::verify_a", EdgeType.SIMILAR_TO, weight=0.9)
        r._undirected = r.graph.G.to_undirected()

        score = r._graph_score({"_symbol": "b.py::verify_b"}, ["a.py::verify_a"])
        assert score == 0.5


class TestIndependenceGrouping:
    """COGNIREPO-501 — union-find grouping of hits by structural-edge reachability."""

    def test_from_import_groups_local_submodules_only(self, tmp_path, monkeypatch):
        from pathlib import Path
        from data.graph.knowledge_graph import EdgeType
        from intelligence.indexer.ast_indexer import ASTIndexer
        from intelligence.retrieval import hybrid

        monkeypatch.setattr(hybrid, "_grouping_allowed", lambda graph: True)
        retriever = hybrid.HybridRetriever()
        indexer = ASTIndexer(graph=retriever.graph)
        indexer.index_data["repo_root"] = str(tmp_path)
        indexer._batch_mode = True
        indexer._pending_embeds = []
        package = Path("celery/worker")
        caller = "test_autoscale.py"
        files = {
            str(package / "__init__.py"): "LIMIT = 1",
            str(package / "autoscale.py"): "def grow(): pass",
            str(package / "state.py"): "def reset(): pass",
            "other.py": "def unrelated(): pass",
            caller: ("from celery.worker import autoscale as scale, state, LIMIT\n"
                     "def test_scale(): pass"),
        }
        for name, source in files.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source, encoding="utf-8")
            indexer.index_file(name, str(path))

        graph = retriever.graph
        targets = {
            n for n in graph.successors(caller)
            if graph.edge_data(caller, n)["rel"] == EdgeType.IMPORTS
        }
        assert targets == {str(package / f) for f in ("__init__.py", "autoscale.py", "state.py")}
        hits = [{"_symbol": symbol} for symbol in (
            f"{caller}::test_scale", f"{package / 'autoscale.py'}::grow", "other.py::unrelated",
        )]
        test, module, other = retriever._annotate_independence_groups(hits)
        assert test["component_id"] == module["component_id"] != other["component_id"]

    def test_from_import_requires_exact_child_case(self, tmp_path, monkeypatch):
        import os
        from pathlib import Path
        from data.graph.knowledge_graph import EdgeType, KnowledgeGraph
        from intelligence.indexer.ast_indexer import ASTIndexer

        package = tmp_path / "pkg"
        package.mkdir()
        (package / "__init__.py").write_text("from .config import Config\nTools = 1\n", encoding="utf-8")
        (package / "config.py").write_text("class Config: pass\n", encoding="utf-8")
        (package / "Exact.py").touch()
        (package / "parser.py").touch()
        for name in ("tools", "Parser"):
            (package / name).mkdir()
            (package / name / "__init__.py").touch()
        caller = tmp_path / "caller.py"
        caller.write_text("from pkg import Config, Tools, Exact as alias, Parser\n", encoding="utf-8")

        # Looking up Tools succeeds, but listing pkg still returns the spelling tools.
        isfile, listdir = os.path.isfile, os.listdir
        aliases = {
            str(package / "Config.py"): package / "config.py",
            str(package / "Tools"): package / "tools",
            str(package / "Tools" / "__init__.py"): package / "tools" / "__init__.py",
            str(package / "Parser.py"): package / "parser.py",
        }
        monkeypatch.setattr(os.path, "isfile", lambda path: isfile(aliases.get(str(path), path)))
        monkeypatch.setattr(os, "listdir", lambda path=".": listdir(aliases.get(str(path), path)))

        graph = KnowledgeGraph()
        indexer = ASTIndexer(graph=graph)
        indexer.index_data["repo_root"] = str(tmp_path)
        indexer.index_file(caller.name, str(caller))
        targets = {
            n for n in graph.successors(caller.name)
            if graph.edge_data(caller.name, n)["rel"] == EdgeType.IMPORTS
        }
        assert targets == {str(Path("pkg") / f) for f in ("__init__.py", "Exact.py", "Parser/__init__.py")}
        for phantom in ("Config.py", "Tools/__init__.py", "Parser.py"):
            assert str(Path("pkg") / phantom) not in graph.G

    def test_disconnected_files_get_different_component_ids(self, monkeypatch):
        from data.graph.knowledge_graph import NodeType
        from intelligence.retrieval import hybrid as hybrid_mod
        from intelligence.retrieval.hybrid import HybridRetriever

        monkeypatch.setattr(hybrid_mod, "_grouping_allowed", lambda graph: True)
        r = HybridRetriever()
        r.graph.add_node("a.py::fn_a", NodeType.FUNCTION, file="a.py")
        r.graph.add_node("b.py::fn_b", NodeType.FUNCTION, file="b.py")
        # no edge at all between them

        top = [
            {"final_score": 0.9, "_symbol": "a.py::fn_a"},
            {"final_score": 0.8, "_symbol": "b.py::fn_b"},
        ]
        result = r._annotate_independence_groups(top)
        assert result[0]["component_id"] != result[1]["component_id"]
        assert "_symbol" not in result[0] and "_symbol" not in result[1]

    def test_adding_import_edge_merges_into_same_component(self, monkeypatch):
        from data.graph.knowledge_graph import EdgeType, NodeType
        from intelligence.retrieval import hybrid as hybrid_mod
        from intelligence.retrieval.hybrid import HybridRetriever

        monkeypatch.setattr(hybrid_mod, "_grouping_allowed", lambda graph: True)
        r = HybridRetriever()
        r.graph.add_node("a.py", NodeType.FILE)
        r.graph.add_node("b.py", NodeType.FILE)
        r.graph.add_node("a.py::fn_a", NodeType.FUNCTION, file="a.py")
        r.graph.add_node("b.py::fn_b", NodeType.FUNCTION, file="b.py")
        r.graph.add_edge("a.py::fn_a", "a.py", EdgeType.DEFINED_IN)
        r.graph.add_edge("b.py::fn_b", "b.py", EdgeType.DEFINED_IN)
        r.graph.add_edge("a.py", "b.py", EdgeType.IMPORTS)

        top = [
            {"final_score": 0.9, "_symbol": "a.py::fn_a"},
            {"final_score": 0.8, "_symbol": "b.py::fn_b"},
        ]
        result = r._annotate_independence_groups(top)
        assert result[0]["component_id"] == result[1]["component_id"]

    def test_similar_to_edge_alone_does_not_merge(self, monkeypatch):
        """SIMILAR_TO is not a structural edge type for grouping purposes."""
        from data.graph.knowledge_graph import EdgeType, NodeType
        from intelligence.retrieval import hybrid as hybrid_mod
        from intelligence.retrieval.hybrid import HybridRetriever

        monkeypatch.setattr(hybrid_mod, "_grouping_allowed", lambda graph: True)
        r = HybridRetriever()
        r.graph.add_node("a.py::fn_a", NodeType.FUNCTION, file="a.py")
        r.graph.add_node("b.py::fn_b", NodeType.FUNCTION, file="b.py")
        r.graph.add_edge("a.py::fn_a", "b.py::fn_b", EdgeType.SIMILAR_TO)
        r.graph.add_edge("b.py::fn_b", "a.py::fn_a", EdgeType.SIMILAR_TO)

        top = [
            {"final_score": 0.9, "_symbol": "a.py::fn_a"},
            {"final_score": 0.8, "_symbol": "b.py::fn_b"},
        ]
        result = r._annotate_independence_groups(top)
        assert result[0]["component_id"] != result[1]["component_id"]

    def test_integrity_gate_blocks_grouping_entirely(self, monkeypatch):
        """AC3: high-orphan graph -> no component_id emitted at all."""
        from data.graph.knowledge_graph import NodeType
        from intelligence.retrieval import hybrid as hybrid_mod
        from intelligence.retrieval.hybrid import HybridRetriever

        monkeypatch.setattr(hybrid_mod, "_grouping_allowed", lambda graph: False)
        r = HybridRetriever()
        r.graph.add_node("a.py::fn_a", NodeType.FUNCTION, file="a.py")
        r.graph.add_node("b.py::fn_b", NodeType.FUNCTION, file="b.py")

        top = [
            {"final_score": 0.9, "_symbol": "a.py::fn_a"},
            {"final_score": 0.8, "_symbol": "b.py::fn_b"},
        ]
        result = r._annotate_independence_groups(top)
        assert "component_id" not in result[0]
        assert "component_id" not in result[1]

    def test_golden_regression_other_fields_untouched(self, monkeypatch):
        """AC2: with grouping gated off, hits/scores/order are byte-identical apart from
        the internal _symbol field, which was never part of the pre-501 output contract."""
        from data.graph.knowledge_graph import NodeType
        from intelligence.retrieval import hybrid as hybrid_mod
        from intelligence.retrieval.hybrid import HybridRetriever

        monkeypatch.setattr(hybrid_mod, "_grouping_allowed", lambda graph: False)
        r = HybridRetriever()
        r.graph.add_node("a.py::fn_a", NodeType.FUNCTION, file="a.py")

        original = {"final_score": 0.9, "vector_score": 0.8, "text": "fn_a",
                    "_symbol": "a.py::fn_a"}
        top = [dict(original)]
        result = r._annotate_independence_groups(top)
        expected = {k: v for k, v in original.items() if k != "_symbol"}
        assert result[0] == expected

    def test_reachable_files_respects_hop_cap(self, monkeypatch):
        from data.graph.knowledge_graph import EdgeType, NodeType
        from intelligence.retrieval.hybrid import HybridRetriever

        r = HybridRetriever()
        # chain: a -> b -> c -> d -> e (4 hops from a to e), all via CALLS/CALLED_BY
        nodes = ["a.py::fn", "b.py::fn", "c.py::fn", "d.py::fn", "e.py::fn"]
        for n in nodes:
            r.graph.add_node(n, NodeType.FUNCTION, file=n.split("::")[0])
        for a, b in zip(nodes, nodes[1:]):
            r.graph.add_edge(a, b, EdgeType.CALLED_BY)
            r.graph.add_edge(b, a, EdgeType.CALLS)

        reached = r._reachable_files("a.py::fn")
        # hop cap 3: a(0) -> b(1) -> c(2) -> d(3) reachable; e.py (hop 4) is not
        assert "a.py" in reached and "b.py" in reached and "c.py" in reached and "d.py" in reached
        assert "e.py" not in reached

    def test_reachable_files_capped_through_hub_node(self, monkeypatch):
        """Found dogfooding on cognirepo_test_repo/medium/ansible: a hub file used by hundreds
        of others makes hop-cap-3 alone reach 700-900 files in 9-16ms. _GROUPING_MAX_VISITED
        bounds this regardless of hop cap."""
        from data.graph.knowledge_graph import EdgeType, NodeType
        from intelligence.retrieval import hybrid as hybrid_mod
        from intelligence.retrieval.hybrid import HybridRetriever

        r = HybridRetriever()
        r.graph.add_node("start.py::fn", NodeType.FUNCTION, file="start.py")
        r.graph.add_node("hub.py::util", NodeType.FUNCTION, file="hub.py")
        r.graph.add_edge("start.py::fn", "hub.py::util", EdgeType.CALLED_BY)
        r.graph.add_edge("hub.py::util", "start.py::fn", EdgeType.CALLS)
        # hub.py::util is called by 200 unrelated files — classic fan-out hub
        for i in range(200):
            node = f"file{i}.py::caller"
            r.graph.add_node(node, NodeType.FUNCTION, file=f"file{i}.py")
            r.graph.add_edge(node, "hub.py::util", EdgeType.CALLED_BY)
            r.graph.add_edge("hub.py::util", node, EdgeType.CALLS)

        reached = r._reachable_files("start.py::fn")
        assert len(reached) <= hybrid_mod._GROUPING_MAX_VISITED

    def test_grouping_allowed_on_clean_graph(self, tmp_path, monkeypatch):
        """_compute_integrity_allowed (the decision _grouping_allowed caches) returns True
        for a graph with no orphans.

        Calls _compute_integrity_allowed() directly rather than the cached _grouping_allowed()
        wrapper — see test_grouping_allowed_trips_on_high_orphan_count below for why: the
        wrapper's TTL cache is one module-level dict shared by every concurrent caller in the
        process, and no amount of isolating the dict object closes the race, since the cache
        stores a per-CALL verdict with no notion of which graph it came from.
        """
        from intelligence.retrieval import hybrid as hybrid_mod
        from intelligence.retrieval.hybrid import HybridRetriever

        (tmp_path / ".cognirepo").mkdir(parents=True, exist_ok=True)
        # get_cognirepo_dir() checks a ContextVar before the COGNIREPO_DIR env var (used by
        # CrossRepoRouter for thread safety) — patch it directly so repo_root resolution can't
        # be affected by ambient state either.
        import core.config.paths as _paths_mod
        monkeypatch.setattr(_paths_mod, "get_cognirepo_dir", lambda: str(tmp_path / ".cognirepo"))
        r = HybridRetriever()
        assert hybrid_mod._compute_integrity_allowed(r.graph) is True

    def test_grouping_allowed_trips_on_high_orphan_count(self, tmp_path, monkeypatch, caplog):
        """AC3: a graph past the corruption-level orphan threshold gates grouping off,
        and the trip is logged (not silent) — see PR #63 review discussion.

        Calls _compute_integrity_allowed() directly, not the cached _grouping_allowed()
        wrapper. This assertion originally flaked on CI (push-triggered runs only) with
        "assert True is False" even after isolating _integrity_gate_cache to a private dict —
        because _grouping_allowed's cache is a single module-level dict storing one verdict for
        ANY graph any concurrent caller passes it (any HybridRetriever, any thread, in the same
        process); a genuinely concurrent caller (e.g. another test's background thread, or
        pytest-xdist scheduling this test right after one) racing the cache's check-then-act
        window can have ITS verdict read back for THIS graph, no matter whose dict object it
        is. _compute_integrity_allowed has no cache and no shared state — same graph in, same
        answer out, always; this is what actually needed testing for AC3, and it's what
        _grouping_allowed's cache wraps (test_grouping_allowed_caches_result below covers the
        wrapper's TTL behavior with a MagicMock graph, which was never part of the flake).
        Also documented as a real production gap in COGNIREPO-500-D01's addendum (the cache
        should be keyed by repo/graph identity — not fixed here).
        """
        from data.graph.knowledge_graph import NodeType
        from intelligence.retrieval import hybrid as hybrid_mod
        from intelligence.retrieval.hybrid import HybridRetriever

        (tmp_path / ".cognirepo").mkdir(parents=True, exist_ok=True)
        import core.config.paths as _paths_mod
        monkeypatch.setattr(_paths_mod, "get_cognirepo_dir", lambda: str(tmp_path / ".cognirepo"))
        r = HybridRetriever()
        # Degree-0 FILE nodes with no incident edges — exactly what integrity_report()
        # counts as orphans. One past the threshold is enough to trip the gate.
        for i in range(hybrid_mod._INTEGRITY_ORPHAN_THRESHOLD + 1):
            r.graph.add_node(f"orphan{i}.py", NodeType.FILE, file=f"orphan{i}.py")

        with caplog.at_level("WARNING", logger=hybrid_mod.log.name):
            allowed = hybrid_mod._compute_integrity_allowed(r.graph)
        assert allowed is False
        assert "independence grouping disabled" in caplog.text

    def test_grouping_allowed_caches_result(self, monkeypatch):
        """Repeated calls within the TTL, for the SAME graph, don't re-run integrity_report."""
        from intelligence.retrieval import hybrid as hybrid_mod
        from unittest.mock import MagicMock

        fake_graph = MagicMock()
        fake_graph._disk_path = "/fake/repo/.cognirepo/graph/graph.pkl"
        key = hybrid_mod._integrity_gate_key(fake_graph)
        hybrid_mod._integrity_gate_cache[key] = {"allowed": True, "ts": hybrid_mod.time.monotonic()}
        assert hybrid_mod._grouping_allowed(fake_graph) is True
        fake_graph.integrity_report.assert_not_called()

    def test_grouping_allowed_cache_keyed_by_graph(self, tmp_path, monkeypatch):
        """COGNIREPO-500-D01 fix: two concurrent callers with DIFFERENT graphs (a healthy one,
        a corrupt one) each get their OWN cached verdict — the corrupt graph's caller must
        never read back the healthy graph's cached "allowed". Before the fix (a single flat
        cache dict, see the addendum in the defect ticket and the CI flake that led to
        _compute_integrity_allowed being split out), this reproduced 200/200 in a tight loop."""
        import threading
        import networkx as nx
        from data.graph.knowledge_graph import NodeType
        from intelligence.retrieval import hybrid as hybrid_mod

        import core.config.paths as _paths_mod
        (tmp_path / ".cognirepo").mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(_paths_mod, "get_cognirepo_dir", lambda: str(tmp_path / ".cognirepo"))
        monkeypatch.setattr(hybrid_mod, "_integrity_gate_cache", {})

        healthy = hybrid_mod.KnowledgeGraph.__new__(hybrid_mod.KnowledgeGraph)
        healthy.G = nx.DiGraph()
        healthy._disk_path = "healthy-repo/graph.pkl"
        corrupt = hybrid_mod.KnowledgeGraph.__new__(hybrid_mod.KnowledgeGraph)
        corrupt.G = nx.DiGraph()
        corrupt._disk_path = "corrupt-repo/graph.pkl"
        for i in range(hybrid_mod._INTEGRITY_ORPHAN_THRESHOLD + 1):
            corrupt.add_node(f"orphan{i}.py", NodeType.FILE, file=f"orphan{i}.py")

        results = {}

        def _call_corrupt():
            # Give the healthy call a head start so it wins the cache write first —
            # deterministic ordering, not a hope-it-races timing gamble.
            import time as _time
            _time.sleep(0.02)
            results["corrupt"] = hybrid_mod._grouping_allowed(corrupt)

        t_healthy = threading.Thread(target=lambda: hybrid_mod._grouping_allowed(healthy))
        t_corrupt = threading.Thread(target=_call_corrupt)
        t_healthy.start()
        t_corrupt.start()
        t_healthy.join()
        t_corrupt.join()

        # Fixed behavior: the corrupt graph's caller computes and caches its OWN verdict,
        # keyed by its own _disk_path — unaffected by the healthy graph's concurrent result.
        assert results["corrupt"] is False

    def test_annotate_independence_groups_latency(self, monkeypatch):
        """AC4: added latency < 10ms for k <= 10 on a small synthetic graph."""
        import time as _time
        from data.graph.knowledge_graph import NodeType
        from intelligence.retrieval import hybrid as hybrid_mod
        from intelligence.retrieval.hybrid import HybridRetriever

        monkeypatch.setattr(hybrid_mod, "_grouping_allowed", lambda graph: True)
        r = HybridRetriever()
        top = []
        for i in range(10):
            node = f"file{i}.py::fn{i}"
            r.graph.add_node(node, NodeType.FUNCTION, file=f"file{i}.py")
            top.append({"final_score": 1.0 - i * 0.01, "_symbol": node})

        start = _time.perf_counter()
        r._annotate_independence_groups(top)
        elapsed_ms = (_time.perf_counter() - start) * 1000
        assert elapsed_ms < 10.0, f"grouping took {elapsed_ms:.2f}ms, budget is 10ms"


class TestVectorRetrieveSourcePreservation:
    """COGNIREPO-D07: _vector_retrieve() must report the real stored source
    (previously hardcoded "semantic" for every vector-backend hit)."""

    def test_preserves_real_stored_source(self):
        from intelligence.retrieval.hybrid import HybridRetriever
        from data.memory.embeddings import encode_with_timeout

        r = HybridRetriever()
        vec = encode_with_timeout("interaction style summary text").astype("float32")
        r.db.add(vec, "interaction style summary text", importance=0.8, source="interaction_style")

        results = r._vector_retrieve(vec, k=5)
        assert results
        assert results[0]["source"] == "interaction_style"

    def test_defaults_to_memory_when_source_missing(self):
        from intelligence.retrieval.hybrid import HybridRetriever
        from data.memory.semantic_memory import SemanticMemory
        from data.memory.embeddings import encode_with_timeout

        sm = SemanticMemory()
        sm.store("plain stored memory with default source")

        r = HybridRetriever()
        vec = encode_with_timeout("plain stored memory with default source").astype("float32")
        results = r._vector_retrieve(vec, k=5)
        assert results
        assert results[0]["source"] == "memory"


class TestConcurrentCacheMiss:
    def test_concurrent_misses_call_retriever_once(self, monkeypatch):
        """N concurrent cache misses for same key → HybridRetriever.retrieve called once."""
        import threading
        import intelligence.retrieval.hybrid as rh

        rh.invalidate_hybrid_cache()
        call_count = {"n": 0}
        real_retrieve = rh.HybridRetriever.retrieve

        def counting_retrieve(self, query, top_k):
            call_count["n"] += 1
            return real_retrieve(self, query, top_k)

        monkeypatch.setattr(rh.HybridRetriever, "retrieve", counting_retrieve)
        rh.invalidate_hybrid_cache()

        results_bucket = []
        errors = []

        def _call():
            try:
                r = rh.hybrid_retrieve("concurrent test query", top_k=1)
                results_bucket.append(r)
            except Exception as exc:  # pylint: disable=broad-except
                errors.append(exc)

        threads = [threading.Thread(target=_call) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        assert not errors, f"Thread errors: {errors}"
        assert len(results_bucket) == 5
        assert call_count["n"] == 1, (
            f"Expected 1 HybridRetriever.retrieve call, got {call_count['n']}"
        )


class TestEpisodicBM25:
    def test_episodic_filter(self):
        from data.memory.episodic_memory import log_event
        log_event("deployed auth service to production", {"env": "prod"})
        log_event("fixed bug in payment module", {"module": "payments"})
        log_event("updated JWT expiry to 24 hours", {"service": "auth"})

        from intelligence.retrieval.hybrid import episodic_bm25_filter
        results = episodic_bm25_filter("JWT auth", top_k=2)
        assert isinstance(results, list)
        # JWT-related event should appear
        if results:
            combined = " ".join(r.get("event", "") for r in results).lower()
            assert "jwt" in combined or "auth" in combined

    def test_time_range_excludes_out_of_range_events(self, monkeypatch):
        """time_range filter must only return events within the window."""
        import intelligence.retrieval.hybrid as rh
        # Seed three events at different timestamps
        events = [
            {"id": "e0", "event": "authentication token bug", "metadata": {}, "time": "2026-01-01T10:00:00Z"},
            {"id": "e1", "event": "authentication token bug refactor", "metadata": {}, "time": "2026-02-01T10:00:00Z"},
            {"id": "e2", "event": "authentication token cache miss", "metadata": {}, "time": "2026-03-01T10:00:00Z"},
        ]
        from core._bm25 import BM25 as _BM25, Document as _Document
        docs = [_Document(id=e["id"], text=e["event"]) for e in events]
        bm25_full = _BM25()
        bm25_full.index(docs)

        monkeypatch.setattr(rh, "_get_cached_bm25", lambda: (bm25_full, events))

        # Only e1 falls within this range
        results = rh.episodic_bm25_filter(
            "authentication",
            time_range=("2026-01-15T00:00:00Z", "2026-02-28T00:00:00Z"),
            top_k=10,
        )
        returned_ids = {r.get("id") for r in results}
        assert "e0" not in returned_ids, "e0 is outside time_range and must be excluded"
        assert "e2" not in returned_ids, "e2 is outside time_range and must be excluded"
        assert "e1" in returned_ids, "e1 is within time_range and must be returned"


# ── COGNIREPO-701: reward-modulated salience decay ────────────────────────────

class TestSalienceDecay:
    def test_decay_factor_zero_age_is_one(self):
        """AC2: a hit 'now' has decay factor 1.0 -- fresh data behaves identically to pre-701."""
        from datetime import datetime, timezone
        from intelligence.retrieval.hybrid import HybridRetriever
        now_iso = datetime.now(timezone.utc).isoformat()
        factor = HybridRetriever._decay_factor(now_iso, half_life_days=30.0)
        assert abs(factor - 1.0) < 1e-9

    def test_decay_factor_at_half_life_is_half(self):
        from datetime import datetime, timezone, timedelta
        from intelligence.retrieval.hybrid import HybridRetriever
        old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        factor = HybridRetriever._decay_factor(old, half_life_days=30.0)
        assert abs(factor - 0.5) < 0.01

    def test_decay_factor_missing_last_hit_is_neutral(self):
        from intelligence.retrieval.hybrid import HybridRetriever
        assert HybridRetriever._decay_factor(None, half_life_days=30.0) == 1.0

    def test_decay_factor_disabled_when_half_life_nonpositive(self):
        from datetime import datetime, timezone, timedelta
        from intelligence.retrieval.hybrid import HybridRetriever
        old = (datetime.now(timezone.utc) - timedelta(days=365)).isoformat()
        assert HybridRetriever._decay_factor(old, half_life_days=0.0) == 1.0
        assert HybridRetriever._decay_factor(old, half_life_days=-5.0) == 1.0

    def test_behaviour_score_recent_hit_outranks_equal_old_hit_count(self):
        """AC1: two symbols with equal hit_count, one hit this week and one 6+ months ago --
        the recent one scores higher."""
        from datetime import datetime, timezone, timedelta
        from intelligence.retrieval.hybrid import HybridRetriever

        now_iso = datetime.now(timezone.utc).isoformat()
        old_iso = (datetime.now(timezone.utc) - timedelta(days=200)).isoformat()
        all_counts = {
            "symbol::recent": {"hit_count": 5.0, "last_hit": now_iso},
            "symbol::stale": {"hit_count": 5.0, "last_hit": old_iso},
        }
        max_count = 5.0
        recent_score = HybridRetriever._behaviour_score(
            {"_symbol": "symbol::recent"}, all_counts, max_count, half_life_days=30.0
        )
        stale_score = HybridRetriever._behaviour_score(
            {"_symbol": "symbol::stale"}, all_counts, max_count, half_life_days=30.0
        )
        assert recent_score > stale_score

    def test_behaviour_score_fresh_data_matches_pre_701_formula(self):
        """AC2: golden regression -- when every hit's timestamp is 'now', the decayed score
        matches the plain log(1+count)/log(1+max_count) formula within float tolerance."""
        import math
        from datetime import datetime, timezone
        from intelligence.retrieval.hybrid import HybridRetriever

        now_iso = datetime.now(timezone.utc).isoformat()
        all_counts = {"symbol::x": {"hit_count": 3.0, "last_hit": now_iso}}
        max_count = 3.0
        decayed = HybridRetriever._behaviour_score(
            {"_symbol": "symbol::x"}, all_counts, max_count, half_life_days=30.0
        )
        pre_701 = math.log(1.0 + 3.0) / math.log(1.0 + 3.0)
        assert abs(decayed - pre_701) < 1e-9

    def test_load_decay_half_life_days_default(self, tmp_path, monkeypatch):
        import intelligence.retrieval.hybrid as rh
        assert rh._load_decay_half_life_days() == rh._DEFAULT_DECAY_HALF_LIFE_DAYS

    def test_load_decay_half_life_days_config_override(self, tmp_path, monkeypatch):
        """AC3: explicit config.json value wins over the default."""
        import json
        import intelligence.retrieval.hybrid as rh
        with open(rh._config_file(), "w", encoding="utf-8") as f:
            json.dump({"behaviour_decay": {"half_life_days": 7}}, f)
        assert rh._load_decay_half_life_days() == 7.0

class TestLoadWeightsValidation:
    """COG-120: invalid retrieval_weights fall back to DEFAULT_WEIGHTS with a clear warning."""

    @staticmethod
    def _write_cfg(tmp_path, monkeypatch, payload):
        import json
        import intelligence.retrieval.hybrid as rh

        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(payload), encoding="utf-8")
        monkeypatch.setattr(rh, "_config_file", lambda: str(cfg_path))
        return rh

    def test_valid_custom_weights_loaded_without_warning(self, tmp_path, monkeypatch, caplog):
        rh = self._write_cfg(
            tmp_path,
            monkeypatch,
            {"retrieval_weights": {"vector": 0.6, "graph": 0.25, "behaviour": 0.15}},
        )
        with caplog.at_level("WARNING", logger=rh.log.name):
            weights = rh._load_weights()
        assert weights == {"vector": 0.6, "graph": 0.25, "behaviour": 0.15}
        assert not caplog.records

    def test_missing_retrieval_weights_key_uses_defaults_silently(self, tmp_path, monkeypatch, caplog):
        rh = self._write_cfg(tmp_path, monkeypatch, {"project_id": "demo"})
        with caplog.at_level("WARNING", logger=rh.log.name):
            weights = rh._load_weights()
        assert weights == rh.DEFAULT_WEIGHTS
        assert not caplog.records

    def test_non_numeric_string_weight_warns_and_falls_back(self, tmp_path, monkeypatch, caplog):
        rh = self._write_cfg(
            tmp_path,
            monkeypatch,
            {"retrieval_weights": {"vector": "0.5", "graph": 0.3, "behaviour": 0.2}},
        )
        with caplog.at_level("WARNING", logger=rh.log.name):
            weights = rh._load_weights()
        assert weights == rh.DEFAULT_WEIGHTS
        assert len(caplog.records) == 1
        msg = caplog.records[0].message
        assert "retrieval_weights" in msg
        assert "vector" in msg
        assert "config.json" in msg

    def test_boolean_weight_rejected_as_non_numeric(self, tmp_path, monkeypatch, caplog):
        rh = self._write_cfg(
            tmp_path,
            monkeypatch,
            {"retrieval_weights": {"vector": True, "graph": False, "behaviour": False}},
        )
        with caplog.at_level("WARNING", logger=rh.log.name):
            weights = rh._load_weights()
        assert weights == rh.DEFAULT_WEIGHTS
        assert len(caplog.records) == 1
        assert "retrieval_weights" in caplog.records[0].message

    def test_missing_required_key_warns_and_falls_back(self, tmp_path, monkeypatch, caplog):
        rh = self._write_cfg(
            tmp_path,
            monkeypatch,
            {"retrieval_weights": {"vector": 0.7, "graph": 0.3}},
        )
        with caplog.at_level("WARNING", logger=rh.log.name):
            weights = rh._load_weights()
        assert weights == rh.DEFAULT_WEIGHTS
        assert len(caplog.records) == 1
        msg = caplog.records[0].message
        assert "retrieval_weights" in msg
        assert "missing required key" in msg
        assert "behaviour" in msg

    def test_unknown_key_warns_and_falls_back(self, tmp_path, monkeypatch, caplog):
        rh = self._write_cfg(
            tmp_path,
            monkeypatch,
            {"retrieval_weights": {"vector": 0.5, "graph": 0.3, "behaviour": 0.1, "behavior": 0.1}},
        )
        with caplog.at_level("WARNING", logger=rh.log.name):
            weights = rh._load_weights()
        assert weights == rh.DEFAULT_WEIGHTS
        assert len(caplog.records) == 1
        assert "unknown key" in caplog.records[0].message

    def test_negative_weight_warns_and_falls_back(self, tmp_path, monkeypatch, caplog):
        rh = self._write_cfg(
            tmp_path,
            monkeypatch,
            {"retrieval_weights": {"vector": 1.2, "graph": -0.2, "behaviour": 0.0}},
        )
        with caplog.at_level("WARNING", logger=rh.log.name):
            weights = rh._load_weights()
        assert weights == rh.DEFAULT_WEIGHTS
        assert len(caplog.records) == 1
        msg = caplog.records[0].message
        assert "retrieval_weights" in msg
        assert "graph" in msg
        assert ">= 0" in msg

    def test_wrong_sum_warns_and_falls_back(self, tmp_path, monkeypatch, caplog):
        rh = self._write_cfg(
            tmp_path,
            monkeypatch,
            {"retrieval_weights": {"vector": 0.5, "graph": 0.5, "behaviour": 0.5}},
        )
        with caplog.at_level("WARNING", logger=rh.log.name):
            weights = rh._load_weights()
        assert weights == rh.DEFAULT_WEIGHTS
        assert len(caplog.records) == 1
        msg = caplog.records[0].message
        assert "retrieval_weights" in msg
        assert "sum to 1.0" in msg

    def test_non_dict_retrieval_weights_warns_and_falls_back(self, tmp_path, monkeypatch, caplog):
        rh = self._write_cfg(
            tmp_path,
            monkeypatch,
            {"retrieval_weights": [0.5, 0.3, 0.2]},
        )
        with caplog.at_level("WARNING", logger=rh.log.name):
            weights = rh._load_weights()
        assert weights == rh.DEFAULT_WEIGHTS
        assert len(caplog.records) == 1
        assert "JSON object" in caplog.records[0].message

    def test_non_finite_weight_warns_and_falls_back(self, tmp_path, monkeypatch, caplog):
        import intelligence.retrieval.hybrid as rh

        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(
            '{"retrieval_weights": {"vector": NaN, "graph": 0.5, "behaviour": 0.5}}',
            encoding="utf-8",
        )
        monkeypatch.setattr(rh, "_config_file", lambda: str(cfg_path))
        with caplog.at_level("WARNING", logger=rh.log.name):
            weights = rh._load_weights()
        assert weights == rh.DEFAULT_WEIGHTS
        assert len(caplog.records) == 1
        assert "finite number" in caplog.records[0].message

    def test_overflow_integer_weight_warns_and_falls_back(self, tmp_path, monkeypatch, caplog):
        rh = self._write_cfg(
            tmp_path,
            monkeypatch,
            {"retrieval_weights": {"vector": 10**400, "graph": 0.0, "behaviour": 0.0}},
        )
        with caplog.at_level("WARNING", logger=rh.log.name):
            weights = rh._load_weights()
        assert weights == rh.DEFAULT_WEIGHTS
        assert len(caplog.records) == 1
        msg = caplog.records[0].message
        assert "retrieval_weights" in msg
        assert "vector" in msg
        assert "too large" in msg

def _behaviour_tracker(tmp_path, monkeypatch):
    from unittest.mock import MagicMock
    from data.graph import behaviour_tracker
    monkeypatch.setattr(behaviour_tracker, "_behaviour_file", lambda: str(tmp_path / "behaviour.json"))
    return behaviour_tracker.BehaviourTracker(graph=MagicMock())


def test_recorded_hits_make_symbol_outrank_unhit(tmp_path, monkeypatch):
    from intelligence.retrieval.hybrid import DEFAULT_WEIGHTS, HybridRetriever
    bt = _behaviour_tracker(tmp_path, monkeypatch)
    hit = {"text": "FUNCTION hot in a.py:1", "importance": 0.5, "source": "ast",
           "vector_score": 0.8, "_symbol": "FUNCTION::a.py::hot"}
    cold = {"text": "FUNCTION cold in b.py:1", "importance": 0.5, "source": "ast",
            "vector_score": 0.8, "_symbol": "FUNCTION::b.py::cold"}
    for i in range(10):
        bt.record_query(f"q{i}", "hot", [HybridRetriever._behaviour_key(hit)])
        bt.record_feedback(f"q{i}", useful=True)

    retriever = object.__new__(HybridRetriever)
    retriever.weights = dict(DEFAULT_WEIGHTS)
    retriever.decay_half_life_days = 30.0
    retriever._graph_score = lambda _c, _e: 0.0
    scored = {r["_symbol"]: r for r in
              retriever._score_candidates([hit, cold], [], bt.get_all_scores_with_recency())}
    assert scored[hit["_symbol"]]["behaviour_score"] > 0
    assert scored[cold["_symbol"]]["behaviour_score"] == 0
    assert scored[hit["_symbol"]]["final_score"] > scored[cold["_symbol"]]["final_score"]


def test_behaviour_score_decays_with_30_day_half_life():
    from datetime import datetime, timedelta, timezone
    import pytest
    from intelligence.retrieval.hybrid import HybridRetriever

    def score_at(age_days):
        last = (datetime.now(timezone.utc) - timedelta(days=age_days)).isoformat()
        counts = {"K": {"hit_count": 10.0, "last_hit": last}}
        return HybridRetriever._behaviour_score({"_symbol": "K"}, counts, 10.0, 30.0)

    assert score_at(0) == pytest.approx(1.0, abs=0.01)
    assert score_at(30) == pytest.approx(0.5, abs=0.01)
    assert score_at(60) == pytest.approx(0.25, abs=0.01)


def test_retrieve_records_node_ids_and_does_not_leak_symbol(tmp_path, monkeypatch):
    from intelligence.retrieval.hybrid import HybridRetriever

    node_id = "FUNCTION::a.py::hot"
    cand = {"text": "FUNCTION hot in a.py:1", "importance": 0.5, "source": "ast",
            "vector_score": 0.8, "_id": "a.py::hot", "_symbol": node_id}
    r = HybridRetriever()
    r.behaviour = _behaviour_tracker(tmp_path, monkeypatch)
    monkeypatch.setattr(r, "_ast_retrieve", lambda _entities: [dict(cand)])

    results = r.retrieve("hot function", top_k=5)

    assert all("_symbol" not in x for x in results)
    recorded = [q["retrieved_symbols"] for q in r.behaviour.data["query_history"].values()]
    assert recorded, "retrieve() did not record the query"
    assert node_id in recorded[-1]
    assert "ast" not in recorded[-1]


def test_unhit_candidate_near_threshold_keeps_its_score_in_mixed_batch(tmp_path, monkeypatch):
    from intelligence.retrieval.hybrid import DEFAULT_WEIGHTS, HybridRetriever
    bt = _behaviour_tracker(tmp_path, monkeypatch)
    hit = {"text": "FUNCTION hot in a.py:1", "importance": 0.6, "source": "ast",
           "vector_score": 0.25, "_symbol": "FUNCTION::a.py::hot"}
    unhit = {"text": "FUNCTION cold in b.py:1", "importance": 0.6, "source": "ast",
             "vector_score": 0.25, "_symbol": "FUNCTION::b.py::cold"}
    for i in range(10):
        bt.record_query(f"q{i}", "hot", [HybridRetriever._behaviour_key(hit)])
        bt.record_feedback(f"q{i}", useful=True)

    r = object.__new__(HybridRetriever)
    r.weights = dict(DEFAULT_WEIGHTS)
    r.decay_half_life_days = 30.0
    r._graph_score = lambda _c, _e: 0.0
    scored = {x["_symbol"]: x for x in
              r._score_candidates([hit, unhit], [], bt.get_all_scores_with_recency())}
    # 0.7 * 0.25 + 0.3 * 0.6 = 0.355: exactly the old cold-path score, above the 0.20 gate
    assert scored[unhit["_symbol"]]["final_score"] == 0.355
    assert scored[hit["_symbol"]]["final_score"] > scored[unhit["_symbol"]]["final_score"]


def test_behaviour_key_is_file_qualified_for_every_symbol_type():
    from data.graph.graph_utils import behaviour_key
    assert behaviour_key("TIMEOUT", "a.py") == "a.py::TIMEOUT"
    assert behaviour_key("TIMEOUT", "a.py") != behaviour_key("TIMEOUT", "b.py")
    assert behaviour_key("hot", "") == "hot"


def test_semantic_search_code_hits_are_recorded_under_the_scorer_key(tmp_path, monkeypatch):
    from unittest.mock import MagicMock
    from data.graph import behaviour_tracker
    from core.vector_db import local_vector_db
    from interface.server import mcp_server

    bt = _behaviour_tracker(tmp_path, monkeypatch)
    monkeypatch.setattr(mcp_server, "_behaviour_enabled", lambda: True)
    monkeypatch.setattr(mcp_server, "_get_graph", lambda: MagicMock())
    monkeypatch.setattr(behaviour_tracker, "BehaviourTracker", lambda *a, **k: bt)
    monkeypatch.setattr(local_vector_db, "LocalVectorDB", lambda *a, **k: None)

    hits = [{"name": "hot", "type": "FUNCTION", "file": "a.py", "line": 1, "score": 0.9}]
    for _ in range(10):
        mcp_server._behaviour_record_query("find hot", hits)

    counts = bt.get_all_scores_with_recency()
    assert counts["a.py::hot"]["hit_count"] == 10
    assert "hot" not in counts


def test_memory_candidates_are_not_recorded_as_symbols():
    from intelligence.retrieval.hybrid import HybridRetriever
    memory = {"text": "remember to use blueprints", "importance": 0.8, "source": "memory"}
    code = {"text": "FUNCTION hot in a.py:1", "source": "ast", "_symbol": "a.py::hot", "_bkey": "a.py::hot"}
    assert HybridRetriever._behaviour_key(memory) == ""
    assert HybridRetriever._behaviour_key(code) == "a.py::hot"


def test_legacy_label_counts_do_not_weaken_the_code_boost():
    from datetime import datetime, timezone
    from intelligence.retrieval.hybrid import DEFAULT_WEIGHTS, HybridRetriever
    now = datetime.now(timezone.utc).isoformat()
    cand = {"text": "FUNCTION hot in a.py:1", "importance": 0.5, "source": "ast",
            "vector_score": 0.8, "_symbol": "a.py::hot", "_bkey": "a.py::hot"}
    r = object.__new__(HybridRetriever)
    r.weights = dict(DEFAULT_WEIGHTS)
    r.decay_half_life_days = 30.0
    r._graph_score = lambda _c, _e: 0.0

    def score(counts):
        return r._score_candidates([dict(cand)], [], counts)[0]["behaviour_score"]

    clean = {"a.py::hot": {"hit_count": 5.0, "last_hit": now}}
    polluted = {**clean, **{label: {"hit_count": 500.0, "last_hit": now}
                            for label in ("ast", "memory", "init_doc", "auto_discovery",
                                          "interaction_style", "custom_label")}}
    assert score(clean) == score(polluted) > 0
