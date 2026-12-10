# CogniRepo Architecture

---

## Package Layer Hierarchy (v2.0.0+)

Six dependency-ordered layers with downward-only coupling enforced by `scripts/check_circular_deps.py`:

```
Layer 0 — core/
    core/config/        configuration, paths, locking, org registry, versioning
    core/security/      encryption, storage config, project IDs
    core/vector_db/     FAISS/Chroma adapter factory (no business logic)
    core/_bm25/         BM25 pure-Python fallback + C++ extension
    core/probes.py      RSS + storage size probes (moved from cron/)
    core/metrics.py     Prometheus counters (moved from server/)

Layer 1 — data/
    data/memory/        semantic store, episodic journal, embeddings, circuit breaker
    data/graph/         knowledge graph, behaviour tracker, org graph

Layer 2 — intelligence/
    intelligence/indexer/     AST indexer, doc ingester, summarizer, file watcher
    intelligence/retrieval/   hybrid retriever, cross-repo router, docs search
    intelligence/orchestrator/ request classifier, context builder, model adapters

Layer 3 — interface/
    interface/tools/    MCP tool handlers (single entry point, stateless)
    interface/server/   FastMCP server, session listener, learning middleware
    interface/adapters/ OpenAI spec export, cursor MCP config

Layer 4 — ops/
    ops/cron/           scheduler, memory pruner

Layer 5 — interface/cli/  (top-level consumer, depends on all layers)
    cognirepo/          package stub enabling `python -m cognirepo`
```

**Dependency rule:** a module in layer N may only import from layers 0…N.
Upward imports (lower layer → higher layer) are forbidden — both at toplevel and lazily
inside function bodies (COGNIREPO-105: lazy upward imports are hard failures too, not
merely logged; a lazy import doesn't create a runtime cycle, but it's still a dependency
an upper-layer caller has to inject). Only `TYPE_CHECKING`-guarded imports are allowlisted,
since those have zero runtime effect. Where a lower layer genuinely needs upper-layer
behavior, thread it in as an optional keyword-only callback (e.g. `store_fn`,
`progress_factory`) supplied by the upper-layer construction site.

**Enforcement:** `scripts/check_circular_deps.py` rebuilds the import graph at every commit and fails on any upward dependency (toplevel or lazy).

---

## System Overview

![CogniRepo workflow diagram](../cognirepo-workflow.png)

---

## Component Responsibilities

### `interface/tools/` — Single Source of Truth

forward requests to these functions. **Never duplicate logic in an adapter.**

| Module | Responsibility |
|--------|---------------|
| `interface/tools/retrieve_memory.py` | `retrieve_memory`, `store_memory`, `log_episode` |
| `interface/tools/semantic_search_code.py` | `lookup_symbol`, `semantic_search_code` |
| `interface/tools/context_pack.py` | `context_pack` — bundles all signals into token-bounded output |
| `interface/tools/search_docs.py` | `search_docs` — full-text search over `.md` files |
| `interface/tools/explain_change.py` | `explain_change` — explains what changed between code versions |
| `interface/tools/dependency_graph.py` | `dependency_graph` — imports-from + imported-by via graph edges |

Helper modules under `interface/tools/` with no `@mcp.tool()` wrapper (yet): `git_utils.py`
(subprocess git helpers, used by `explain_change` and `insights_collector`) and `insights.py`
(COGNIREPO-302 — `render(model)`/`write(html, repo_root)`/`generate(model, repo_root, now)`,
renders the EPIC-300 repo-insights HTML report + markdown twin; MCP tool wrapper lands in
COGNIREPO-303).

---

### `intelligence/retrieval/hybrid.py` — Hybrid Retrieval

Combines **3 signals** into a single weighted ranked result list:

1. **FAISS vector similarity** — semantic embedding distance (weight 0.5)
2. **Knowledge graph distance** — hop count from query entity to candidate (weight 0.3)
3. **Behaviour weights** — frequency of past access patterns via `BehaviourTracker` (weight 0.2)

Two additional components work alongside but are **not** blended into `final_score`:
- **AST pre-scorer** — expands the candidate pool before scoring (symbol lookup via `ASTIndexer`)
- **BM25 episodic side-channel** — searches the episodic event log separately; results are surfaced next to, not merged into, the ranked list. BM25 also acts as a full fallback retriever when FAISS embeddings are unavailable (circuit breaker open).

**Independence grouping (COGNIREPO-501):** a post-score pass over the truncated top-k adds a
`component_id` to hits whose files are structurally disconnected (bounded undirected BFS,
IMPORTS/CALLS/CALLED_BY/DEFINED_IN only, hop cap 3) — signals which hits a subagent could safely
work on in parallel. Never touches ranking/scores; gated off entirely when the graph's
orphan/dangling counts exceed a corruption threshold (`KnowledgeGraph.integrity_report()`,
cached 5 min — too slow to run per-query otherwise).

Do not call FAISS or the graph directly from tools — always go through `HybridRetriever`.

---

### `data/memory/` — Storage Layer

| Module | Responsibility |
|--------|---------------|
| `data/memory/semantic_memory.py` | FAISS semantic store + sentence-transformer embeddings |
| `data/memory/episodic_memory.py` | Append-only event journal with BM25 search and stale marking |
| `data/memory/circuit_breaker.py` | RSS memory limit — opens circuit at threshold to prevent OOM |

---

### `data/graph/` — Knowledge Graph

| Module | Responsibility |
|--------|---------------|
| `data/graph/knowledge_graph.py` | NetworkX DiGraph: FILE, FUNCTION, CLASS, CONCEPT, QUERY, SESSION, USER_ACTION, MEMORY nodes |
| `data/graph/backend.py`, `sqlite_graph.py`, `sqlite_import.py` | Opt-in SQLite (WAL) backend for the same `KnowledgeGraph` API: `storage.graph_backend: sqlite` makes `KnowledgeGraph()` return `SqliteGraph` (indexed queries, transactions instead of journal + rebase, bounded path searches); first open imports `graph.pkl`; `storage.encrypt` forces the pickle backend (ADR 002, #115) |
| `data/graph/graph_seq.py` | Graph-wide change counter (`graph/graph.seq`) and delta description; `KnowledgeGraph` publishes a `graph.delta` event per durable batch (#209) |
| `data/graph/behaviour_tracker.py` | Tracks access frequency per symbol; weights retrieval signals |

Node types (`NodeType` constants in `data/graph/knowledge_graph.py`):
- `FILE` — source file
- `FUNCTION` — function/method definition
- `CLASS` — class/struct/interface definition
- `CONCEPT` — abstract concept stored as memory
- `QUERY` — past query (links to relevant symbols)
- `SESSION` — a conversation session
- `USER_ACTION` — a recorded user interaction
- `MEMORY` — cross-agent memory node (synced from Claude/Gemini/etc.)

Edge types (`EdgeType` constants in `data/graph/knowledge_graph.py`):
- `RELATES_TO` — generic semantic relationship between two nodes
- `DEFINED_IN` — FUNCTION/CLASS → FILE (symbol defined in file)
- `CALLED_BY` — FUNCTION → FUNCTION (callee → caller, forward direction)
- `CALLS` — FUNCTION → FUNCTION (internal reverse edge; enables BFS without `predecessors()`)
- `QUERIED_WITH` — CONCEPT → QUERY (concept was mentioned in a query)
- `CO_OCCURS` — FILE ↔ FILE (frequently edited together)
- `IMPORTS` — FILE → FILE (file A imports file B)
- `INHERITS` — CLASS → CLASS (class A inherits from class B)
- `EXPOSES` — FUNCTION → ENDPOINT (function handles an HTTP route)
- `CALLS_ENDPOINT` — FUNCTION → ENDPOINT (function calls a remote service endpoint)

See `docs/architecture/graph.md` for the full schema with query examples.

---

### `intelligence/indexer/` — AST Indexing

| Module | Responsibility |
|--------|---------------|
| `intelligence/indexer/ast_indexer.py` | Multi-language AST parser + symbol extractor + FAISS ingestion |
| `intelligence/indexer/file_watcher.py` | Watchdog-based hot reload — indexes on file change, prunes on delete; events go through a bounded queue drained by one consumer thread (#117) |
| `intelligence/indexer/watch_queue.py` | `WatchQueue`: the bounded, coalescing FIFO between the watcher's event thread and its indexing consumer; `read_status()` for `index/watch_queue.json` (#117) |
| `core/config/generation.py` | `GenerationStore` — publishes a multi-file store as one immutable generation behind an atomic `CURRENT` pointer |

**On-disk consistency.** `ast_index.json`, `ast.index`, `ast_metadata.json` and `manifest.json` are
written as one generation under `.cognirepo/index/ast.gen/gen-N/` and made live by atomically replacing
`ast.gen/CURRENT`. Readers pin a generation, so they never see a mix of old and new files; a crash
mid-save leaves the previous generation current. The flat `index/*` files are hard links to the current
generation. The semantic store (`vector_db/semantic.gen/`) works the same way. See [ADR 001](adr/001-storage-consistency.md) for the consistency model per data class.

Supported languages: Python (stdlib `ast`), TypeScript, JavaScript, Go, Rust, Ruby, Java, C#, C++, Swift, Kotlin, PHP (tree-sitter).

On file deletion, the watcher:
1. Removes FAISS vector IDs via `remove_ids()`
2. Calls `KnowledgeGraph.remove_file_nodes()` to clean the graph
3. Marks episodic entries as `stale=True` (never deletes history)

---

### `core/vector_db/` — Storage Adapter Layer

Pluggable vector storage backend:

| Class | Backend |
|-------|---------|
| `ChromaDBAdapter` | **Default** — ChromaDB (`chromadb`). Safe across processes: ids come from a lock-protected counter, creation is serialized, and a crashed opener only quarantines a store that really fails to open (`core/vector_db/factory.py`) |
| `LocalVectorDB` (faiss) | Fallback / `vector_backend: "faiss"` — FAISS flat index, no external dependency |

Configured via `storage.vector_backend` in `config.json`.
Use `get_storage_adapter()` factory (`core/vector_db/__init__.py`) — do not instantiate directly.

---

### `intelligence/orchestrator/` — Multi-Model Routing

| Module | Responsibility |
|--------|---------------|
| `intelligence/orchestrator/classifier.py` | Query complexity classifier — QUICK / STANDARD / COMPLEX / EXPERT |
| `intelligence/orchestrator/router.py` | Routes QUICK to Gemini Flash, COMPLEX to Claude Opus, etc. |
| `intelligence/orchestrator/model_adapters/cli_adapter.py` | An installed agent CLI (`claude`, `codex`, `gemini`) as a headless text-in/text-out backend: neutral empty cwd, tools / MCP / hooks / session files off, API-key env vars stripped, `COGNIREPO_HEADLESS=1` set so CogniRepo never calls itself through the agent. Reached from `router.py` as backend `<agent>-cli` (`_ordered_backends()`): API keys first, enabled CLIs as the fallback or the only path, or CLIs first with `provider_preference: "cli"`. |
| `intelligence/orchestrator/model_discovery.py` | Opt-in `cognirepo models refresh`: per-provider list calls (headers only, 5 s / 8 s caps), tiering via `classifier.assign_tier`, 24 h cache in `provider_status.json`, and `pick_for_tier()` which the router reads through `classifier.resolve_model`. No network outside `refresh` |
| `intelligence/orchestrator/provider_status.py` | Which agent CLIs are installed / enabled / known to work (local detection, readiness, `enable`/`disable`/`probe`), state in `~/.cognirepo/provider_status.json` |
| `core/config/headless.py` | `is_headless()` — the recursion guard checked by `cognirepo serve`, the MCP server and the prompt-submit hook |
| `intelligence/orchestrator/insights_collector.py` | `collect(repo_root, since)` — COGNIREPO-301: aggregates the merged timeline, git history (`interface/tools/git_utils.py`), behaviour hot symbols, and graph stats/integrity into one read-only InsightsModel dict for the EPIC-300 repo-insights report. No MCP tool wrapper yet. |

Do not hardcode model names outside `intelligence/orchestrator/classifier.py`.

---



> **Removed interfaces.** An earlier REST API (with JWT auth and a Redis cache) and a gRPC streaming service were removed; the MCP server and the CLI are the supported interfaces. This section is kept as a pointer so old links still land somewhere sensible — see `CHANGELOG.md` for when each went.

---

### `interface/cli/` — Command-Line Interface

Entry point: `cognirepo` → `interface/cli/main.py::main()`

Key modules:
- `interface/cli/init_project.py` — `cognirepo init` scaffolding, idempotent
- `interface/cli/wizard.py` — interactive terminal wizard
- `interface/cli/daemon.py` — per-repo watcher lease (one watcher per repo), heartbeat, systemd unit generation
- `interface/ui/autostart/` — `systemd` / `launchd` / `schtasks` backends behind `install(name, argv, cwd)` / `uninstall(name)` (#146)
- `interface/ui/console_install.py` — git-managed console under `<global>/console/`: `resolve()` (offline), `ensure()` (the only `git clone`), `validate()` (manifest + sha256), `ManifestStaticFiles`, `update()` / `rollback()` (staged copy → atomic swap, `console.prev/`) (#215, #216)
- `interface/ui/daemon_view.py` — read-only daemon state for `GET /api/v1/daemon` and the repo list (never starts the daemon) (#120)
- `interface/daemon/` — the opt-in per-user daemon (#116): `protocol.py` (length-prefixed JSON-RPC), `rpc_server.py` (threaded Unix-socket server, peer-uid check), `supervisor.py` (`cognirepod`: hands out repo workers, reaps idle ones), `worker.py` (the normal server code with one repo fixed, serving many agents; per-client `ClientSession` from `interface/server/client_session.py`), `client.py` (find/start the daemon, `WorkerLink`), `proxy.py` (thin MCP stdio proxy used by `serve`), `cli.py` (`cognirepo daemon`), `paths.py` (run dir + settings)
- `interface/ui/jobs.py` — `FileJob`: a detached `cognirepo` subprocess whose run/result state lives in files (survives a UI restart); used by the `prune` service (#213)
- `interface/ui/settings.py` — the single `config.json` write the control API makes (`watch.auto_enabled`, under the store lock); `services.py` also hosts the `index` (incremental `--changed-only`) and `hooks` services (#211)
- `interface/ui/store_metrics.py` — Prometheus collector deriving `/metrics` from the store (events, graph/index/watcher files); `interface/ui/processes.py` — `GET /processes` rows; `core/store_stats.py` — cached store size accounting (#212)
- `interface/ui/repo_select.py` — resolves `?repo=` against the registry/org links/served repo only (never a filesystem path); `core/config/repo_registry.py` also holds org-link merge, `scan`, `resolve` (#210)
- `interface/cli/seed.py` — seed behaviour graph from git history

---

## Data Flow: `context_pack("how does BM25 search work")`

```
interface/tools/context_pack.py::context_pack()
    │
    ├── HybridRetriever.retrieve(query, top_k=20)   [intelligence/retrieval/hybrid.py]
    │       ├── VectorMemory.search(query)           → top FAISS hits
    │       ├── KnowledgeGraph.subgraph(entity)      → related nodes  [data/graph/]
    │       ├── EpisodicMemory.search_episodes()     → BM25 keyword hits  [data/memory/]
    │       └── BehaviourTracker.weight()            → access frequency boost
    │
    ├── ASTIndexer.lookup_symbol("BM25Okapi")        → file + line  [intelligence/indexer/]
    │
    └── Pack to max_tokens budget → return bundle
```

---

## Storage Isolation

All CogniRepo data is scoped to `.cognirepo/` in the project root.
Different projects never share data.

The `.cognirepo/` directory is listed in `.gitignore` — data is never committed.
