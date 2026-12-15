# Knowledge Graph Schema

> **Source of truth:** `graph/knowledge_graph.py` — `NodeType` and `EdgeType` classes.
> This document mirrors those constants and must be updated whenever the code changes.
> A sync test (`tests/test_docs_sync.py::test_edge_types_match_docs`) enforces parity.

---

## Node Types

| Constant | Value | Description |
|----------|-------|-------------|
| `NodeType.FILE` | `"FILE"` | A source file tracked in the repository |
| `NodeType.FUNCTION` | `"FUNCTION"` | A function or method defined in a file |
| `NodeType.CLASS` | `"CLASS"` | A class definition |
| `NodeType.CONCEPT` | `"CONCEPT"` | An abstract concept or keyword extracted from queries |
| `NodeType.QUERY` | `"QUERY"` | A user query issued via CLI or MCP |
| `NodeType.SESSION` | `"SESSION"` | A conversation session |
| `NodeType.USER_ACTION` | `"USER_ACTION"` | A recorded user interaction |
| `NodeType.MEMORY` | `"MEMORY"` | Cross-agent memory node (synced from Claude/Gemini/etc.) |

### Node attributes

- `dispatch: "dynamic"` (COGNIREPO-203) — set on a FUNCTION/CLASS node when a static heuristic
  detects it's reachable via dynamic dispatch rather than a visible call site: a celery-style
  `@task`/`@shared_task` decorator, a `register(...)`-style plugin-registration call, a Python
  `__init_subclass__` hook, or a packaging entry-point (`pyproject.toml`
  `[project.entry-points.*]` / `setup.cfg` `[options.entry_points]`). Annotation-only — it never
  fabricates a CALLS edge; it adds a `RELATES_TO` edge to the well-known CONCEPT node
  `concept::dynamic_dispatch` so `subgraph()` surfaces it. `who_calls` returning few/no static
  callers for such a symbol is expected, not a graph-integrity gap — check `dispatch` before
  trusting an empty caller list.

---

## Edge Type Glossary

| Constant | Value | Direction | Description | Example query |
|----------|-------|-----------|-------------|---------------|
| `EdgeType.RELATES_TO` | `"RELATES_TO"` | A → B | Generic semantic relationship between two nodes | `subgraph("HybridRetriever")` |
| `EdgeType.DEFINED_IN` | `"DEFINED_IN"` | FUNCTION/CLASS → FILE | A symbol is defined in a specific file | `who_calls("classify")` |
| `EdgeType.CALLED_BY` | `"CALLED_BY"` | FUNCTION → FUNCTION | A function is called by another function | `who_calls("hybrid_retrieve")` |
| `EdgeType.CALLS` | `"CALLS"` | FUNCTION → FUNCTION | Internal reverse edge (callee → caller); enables BFS without `predecessors()` | `who_calls("hybrid_retrieve")` |
| `EdgeType.QUERIED_WITH` | `"QUERIED_WITH"` | CONCEPT → QUERY | A concept was mentioned in a query | `subgraph("circuit_breaker", depth=2)` |
| `EdgeType.CO_OCCURS` | `"CO_OCCURS"` | FILE ↔ FILE | Two files are frequently edited together (behaviour tracker) | `subgraph("memory/semantic_memory.py")` |
| `EdgeType.IMPORTS` | `"IMPORTS"` | FILE → FILE | File A imports module or file B | `subgraph("retrieval/hybrid.py")` |
| `EdgeType.INHERITS` | `"INHERITS"` | CLASS → CLASS | Class A inherits from class B | `subgraph("BaseRetriever")` |
| `EdgeType.EXPOSES` | `"EXPOSES"` | FUNCTION → ENDPOINT | A function handles a specific HTTP route/endpoint | `subgraph("api_handler")` |
| `EdgeType.CALLS_ENDPOINT` | `"CALLS_ENDPOINT"` | FUNCTION → ENDPOINT | A function calls a remote endpoint stub (cross-service call) | `cross_repo_traverse("checkout", "payments")` |
| `EdgeType.SIMILAR_TO` | `"SIMILAR_TO"` | FUNCTION/CLASS ↔ FUNCTION/CLASS | Embedding-distance near-duplicate symbols in different files (cosine ≥ 0.80, FAISS k-NN, max 5/node), added both directions | `subgraph("get_authorization_scheme_param")` |

### Direction notes

- `CALLED_BY` edges go from callee → caller (i.e. "this function is called by that one").
  This makes `who_calls(fn)` a simple outbound traversal from fn's node.
- `DEFINED_IN` edges go from symbol → file, not file → symbol.
  This lets you find all symbols in a file via inbound traversal on the FILE node.
- `SIMILAR_TO` is added in both directions (like `CALLS`/`CALLED_BY`) since similarity is
  symmetric — `subgraph()`/`who_calls()` show the counterpart regardless of which side you
  query from. Same-file pairs never get one — `DEFINED_IN` already relates those.

---

## Bounded subgraphs

`subgraph_around(node, radius, max_nodes, max_edges, hub_degree_limit)` shares one
bounded breadth-first traversal on both graph backends — `data/graph/knowledge_graph.py`
(networkx) and `data/graph/sqlite_graph.py` (SQLite) both call
`data/graph/graph_utils.py::bounded_subgraph_bfs`. Candidates are ranked by hop
distance, then descending total degree (highest degree first), then node id before
`max_nodes` is applied, and nodes whose degree exceeds `hub_degree_limit` are skipped
as connectivity noise. Ranking the most connected candidates first means a cap
retains well-connected neighbours instead of dropping them for low-degree leaves
and test functions. A truncated subgraph therefore keeps the same nodes on either
backend (#467), and trimming the result from the end drops the farthest nodes
first. Edges are ordered by how close their endpoints are to the start node
(nearest endpoint first, direction-agnostic) before `max_edges` is applied, so
the start node's own edges survive trimming whichever way they point.

---

## Example Graph Queries

```python
from graph.knowledge_graph import KnowledgeGraph, EdgeType

kg = KnowledgeGraph()

# All callers of hybrid_retrieve
callers = kg.get_neighbours("hybrid_retrieve", edge_types=[EdgeType.CALLED_BY], direction="out")

# All symbols defined in retrieval/hybrid.py
syms = kg.get_neighbours("FILE:retrieval/hybrid.py", edge_types=[EdgeType.DEFINED_IN], direction="in")

# Files that co-occur with memory/semantic_memory.py
coedits = kg.get_neighbours("memory/semantic_memory.py", edge_types=[EdgeType.CO_OCCURS], direction="out")
```
