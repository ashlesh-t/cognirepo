# CogniRepo — Feature Inventory

> Audited against the codebase at commit HEAD (development branch).
> Status: ✅ Fully implemented · ⚠️ Partial/limited · 🔲 Stub/planned

---

## 1. MCP Tools (via `interface/server/mcp_server.py`)

All tools are registered via `FastMCP` and exposed over stdio transport.

| Tool | Status | Implementation | Notes |
|------|--------|----------------|-------|
| `context_pack(query, max_tokens)` | ✅ | `interface/tools/context_pack.py` | Hybrid retrieve → ±25-line code windows → greedy token pack; tiktoken + fallback |
| `lookup_symbol(name)` | ✅ | `interface/server/mcp_server.py` → `ASTIndexer.lookup_symbol()` | O(1) reverse index; enriched with graph node type |
| `who_calls(function_name)` | ✅ | `interface/server/mcp_server.py` → `KnowledgeGraph.get_neighbours()` | Returns callers + file/line from CALLED_BY edges |
| `subgraph(entity, depth)` | ✅ | `interface/server/mcp_server.py` → `KnowledgeGraph.subgraph_around()` | BFS up to depth 2; returns nodes + edge list |
| `retrieve_memory(query, top_k)` | ✅ | `interface/tools/retrieve_memory.py` | FAISS cosine similarity via `SemanticMemory.retrieve()` |
| `store_memory(text, source)` | ✅ | `interface/tools/store_memory.py` | Embeds + stores to FAISS; logs to episodic |
| `log_episode(event, metadata)` | ✅ | `data/memory/episodic_memory.py::log_event()` | Append-only JSONL with timestamp chain |
| `search_docs(query)` | ✅ | `intelligence/retrieval/docs_search.py` | Full-text search over `.md`, `.rst`, and `.txt` docs, relevance-ranked and interleaved across files |
| `episodic_search(query, limit)` | ✅ | `data/memory/episodic_memory.py::search_episodes()` | BM25Okapi ranked; module-level corpus cache with TTL |
| `graph_stats()` | ✅ | `interface/server/mcp_server.py` → `KnowledgeGraph.stats()` + `integrity_report()` | Node/edge counts, index freshness, integrity (orphans, dangling_files, swept_at) |
| `semantic_search_code(query, language, top_k)` | ✅ | `interface/tools/semantic_search_code.py` | FAISS search filtered to code-type entries; language filter optional |
| `dependency_graph(file_path)` | ✅ | `interface/tools/dependency_graph.py` | Returns imports-from + imported-by using knowledge graph edges |
| `explain_change(file_path, before, after)` | ✅ | `interface/tools/explain_change.py` | Diff analysis using `difflib`; identifies added/removed symbols |

**MCP transport:** stdio (FastMCP). No HTTP transport for MCP.

---

## 2. Memory Systems

### 2.1 Semantic Memory (FAISS)
| Feature | Status | File |
|---------|--------|------|
| Store text with embedding | ✅ | `data/memory/semantic_memory.py::store()` |
| FAISS flat index (L2) | ✅ | `core/vector_db/local_vector_db.py` |
| Cosine similarity retrieval | ✅ | `data/memory/semantic_memory.py::retrieve()` |
| Importance score (sentence length heuristic) | ✅ | `semantic_memory.py::compute_importance()` |
| Persist to disk (`index.faiss` + `metadata.json`) | ✅ | `core/vector_db/local_vector_db.py::save()` |
| Encryption at rest (Fernet) | ✅ partial | `core/security/encryption.py` + keyring; activated by `storage.encrypt: true`. Coverage table: `core/security/coverage.py` / `SECURITY.md` (default Chroma store and AST index are not covered) |
| Remove vectors by ID (`remove_ids`) | ✅ | `core/vector_db/local_vector_db.py` via `IndexIDMap2` |
| StorageAdapter ABC | ✅ | `core/vector_db/adapter.py` |
| FAISSAdapter | ✅ | `core/vector_db/faiss_adapter.py` |
| ChromaDBAdapter (optional) | ⚠️ | `core/vector_db/chroma_adapter.py` — guarded ImportError; requires `pip install chromadb` |
| Adapter factory (`get_storage_adapter`) | ✅ | `core/vector_db/__init__.py` |

### 2.2 Episodic Memory (Event Log)
| Feature | Status | File |
|---------|--------|------|
| Append-only JSONL event log | ✅ | `data/memory/episodic_memory.py` |
| Timestamp chain | ✅ | Each event has `timestamp` (ISO 8601) |
| BM25 keyword search (`search_episodes`) | ✅ | `_bm25` module with `BM25Okapi`; pure-Python fallback |
| Module-level BM25 corpus cache (TTL) | ✅ | `_BM25_INDEX` + `_BM25_TS` with 60s TTL |
| `mark_stale(file_path)` | ✅ | Tags events with `stale=True` when source file deleted |
| `get_history(limit)` | ✅ | Returns last N events |
| Cross-session persistence | ✅ | JSONL appended on disk; survives restarts |

### 2.3 Circuit Breaker
| Feature | Status | File |
|---------|--------|------|
| RSS memory limit | ✅ | `data/memory/circuit_breaker.py` |
| Open/closed/half-open states | ✅ | `CircuitBreaker.state` |
| Integration with retrieval | ✅ | `intelligence/retrieval/hybrid.py` checks breaker |

---

## 3. Knowledge Graph

**Backend:** NetworkX DiGraph (`data/graph/knowledge_graph.py`)

| Feature | Status | Notes |
|---------|--------|-------|
| Node types: FILE, FUNCTION, CLASS, CONCEPT, QUERY | ✅ | `NodeType` constants |
| Edge types: RELATES_TO, DEFINED_IN, CALLED_BY, QUERIED_WITH, CO_OCCURS | ✅ | `EdgeType` constants in `data/graph/knowledge_graph.py` |
| Persist/load (`graph.pkl`) | ✅ | Pickle serialization |
| Graph backend toggle + migrate (`graph backend` / `graph migrate`, console Controls) | ✅ | Both directions, verified before the setting changes, recommendation per repo; see the README's "Graph storage" section |
| SQLite graph backend (`graph.sqlite`) | ✅ opt-in | `storage.graph_backend: "sqlite"` — indexed queries instead of a resident graph, transactions instead of journal + rebase, same API and change feed. Default stays `networkx`; encrypted repos stay on it ([ADR 002](adr/002-sqlite-graph-store.md)) |
| Incremental journal (`graph.journal`) | ✅ | Indexing appends graph mutations to an fsynced, crc-checked, per-segment-encrypted journal every N files / T seconds; `_load()` replays it over `graph.pkl`, `save()` compacts it away (COGNIREPO-109). Interrupted indexing or a failed final save loses at most the last unflushed segment |
| Single-writer lease + rebase-on-save | ✅ | A running `index-repo` holds an OS-level writer lease (released automatically if it crashes); a second one is refused with the owner's pid (or queues via `indexing.writer_wait_secs`). Journal sequence numbers come from the on-disk tail. `save()` compares disk state under `store_lock` and, if another process wrote since, reloads it and re-applies this process's unsaved ops instead of overwriting (COGNIREPO-137/139). Design: `docs/architecture/GRAPH_CONCURRENCY.md` |
| `remove_node()`, `remove_edge()`, `set_node_attrs()`, `set_edge_attrs()`, `copy_edge()` | ✅ | Journaled mutation primitives — mutate through these (not `kg.G` directly) when the change must be crash-recoverable |
| `add_node()`, `add_edge()` | ✅ | |
| `nodes_for_file()` | ✅ | All nodes attributed to a file |
| `remove_file_nodes()` | ✅ | Removes FILE + symbol nodes; returns removed list |
| `get_neighbours(node, edge_types, direction)` | ✅ | Inbound/outbound filter |
| `hop_distance(src, dst)` | ✅ | BFS shortest path length |
| `shortest_path(src, dst)` | ✅ | Returns node list |
| `subgraph_around(node, radius)` | ✅ | Bounded BFS to radius; returns dict of nodes+edges; deterministic across the networkx and SQLite backends (#467) |
| `stats()` | ✅ | Count by node type + total edges |
| Behaviour tracking | ✅ | `data/graph/behaviour_tracker.py` — access frequency per node |
| Entity extraction from text | ✅ | `data/graph/graph_utils.py::extract_entities_from_text()` |
| `SIMILAR_TO` edges (embedding-distance near-duplicates, cross-file) | ✅ | Post-index FAISS k-NN pass, `intelligence/indexer/ast_indexer.py::_build_similarity_edges()` — gated via `config.json` → `indexing.similarity_edges` |
| `dispatch:"dynamic"` annotation (celery tasks, plugin `register()`, `__init_subclass__`, packaging entry-points) | ✅ | `intelligence/indexer/ast_indexer.py::_detect_dynamic_dispatch()` / `_apply_entry_points_dispatch()` — annotation-only, `RELATES_TO` edge to `concept::dynamic_dispatch` |

---

## 4. AST Indexer

**File:** `intelligence/indexer/ast_indexer.py` + `intelligence/indexer/language_registry.py`

### Languages
| Language | Extensions | Backend | Status |
|----------|-----------|---------|--------|
| Python | `.py` | stdlib `ast` (always available) | ✅ |
| Swift | `.swift` | tree-sitter-swift | ✅ (if installed) |
| Kotlin | `.kt`, `.kts` | tree-sitter-kotlin | ✅ (if installed) |
| TypeScript | `.ts`, `.tsx` | tree-sitter-typescript | ✅ (if installed) |
| JavaScript | `.js`, `.jsx` | tree-sitter-javascript | ✅ (if installed) |
| Go | `.go` | tree-sitter-go | ✅ (if installed) |
| Rust | `.rs` | tree-sitter-rust | ✅ (if installed) |
| Ruby | `.rb` | tree-sitter-ruby | ✅ (if installed) |
| Java | `.java` | tree-sitter-java | ✅ (if installed) |
| C# | `.cs` | tree-sitter-c-sharp | ✅ (if installed) |
| C++ | `.cpp`, `.cc`, `.h`, `.hpp` | tree-sitter-cpp | ✅ (if installed) |
| PHP | `.php` | tree-sitter-php | ✅ (if installed) |

### Indexer Features
| Feature | Status | Notes |
|---------|--------|-------|
| Symbol extraction (functions, classes, variables) | ✅ | Per language via tree-sitter queries or ast.walk |
| Reverse index (symbol → file:line) | ✅ | `ASTIndexer.reverse_index` dict |
| `lookup_symbol(name)` — O(1) LRU cached | ✅ | LRU cache of size 512 |
| SHA-256 file hash cache (skip unchanged files) | ✅ | `ASTIndexer.sha256_cache` |
| `index_repo(path)` — recursive walk | ✅ | Returns summary dict with file/symbol counts |
| Persist/load index to disk | ✅ | JSON files in `.cognirepo/index/` |
| Call edge extraction | ✅ | Function call relationships added to KnowledgeGraph |
| Unsupported extension skip | ✅ | Graceful skip with counter |
| Ingest to FAISS | ✅ | Each symbol → embedding → LocalVectorDB |

---

## 5. File Watcher (Hot Reload)

**File:** `intelligence/indexer/file_watcher.py`

| Feature | Status | Notes |
|---------|--------|-------|
| Watchdog-based file monitoring | ✅ | `watchdog` library |
| Re-index on file modify/create | ✅ | `_handle_modified()` |
| Remove stale data on file delete | ✅ | `_remove()` — cleans FAISS, graph, marks episodic stale |
| Handle file rename | ✅ | Delete old + create new |
| Index only what `index-repo` would | ✅ | Gitignored paths (one `git check-ignore` per batch) and skip dirs (`node_modules/`, `venv/`, ...) are never indexed; an indexed file that becomes ignored (a move, a `.gitignore` or `.git/info/exclude` edit, or found by the start-up catch-up scan) is removed; submodule paths use the submodule's ignore rules. Untracked files git does not ignore are indexed (#449) |
| Debouncing (avoid double-index) | ✅ | 0.5s settle time per file |
| KnowledgeGraph cleanup on delete | ✅ | `remove_file_nodes()` |
| FAISS vector removal on delete | ✅ | `remove_ids()` via stored chunk IDs |
| Rebuild reverse index after deletion | ✅ | `_rebuild_reverse_index()` |

---

## 6. Daemon & Process Management

**File:** `cli/daemon.py`

| Feature | Status | Notes |
|---------|--------|-------|
| Background watcher (`spawn_detached_watcher`) | ✅ | Starts a fresh detached `watch --foreground` process (own session, log file) — not a fork of the caller, so it does not inherit its heap |
| PID file management | ✅ | `.cognirepo/watchers/<pid>.json` |
| Singleton enforcement via `flock` | ✅ | `flock_register_watcher()` — prevents duplicate watchers |
| Stale-PID detection | ✅ | `_is_alive(pid)` check before claiming slot (a zombie counts as dead) |
| Heartbeat file (30s interval) | ✅ | `write_heartbeat()` + background thread |
| `heartbeat_age_seconds()` | ✅ | Used by `cognirepo doctor` |
| Crash-recovery loop | ✅ | `run_watcher_with_crash_guard()` — restarts on crash; SIGTERM stops it with a bounded final flush (`GRACEFUL_STOP_SECS`), a stop flag that can't be swallowed, and a forced exit on a second SIGTERM |
| Foreground watcher (`watch --foreground`) | ✅ | Registers itself, logs to stderr, stops on SIGTERM — what the systemd unit runs (`--daemon-foreground` is a legacy alias) |
| Systemd unit file generation | ✅ | `generate_systemd_unit()` / `write_systemd_unit()` |
| Always-on watcher (`watch --autostart on\|off`) | ✅ | Per-repo systemd / launchd / Task Scheduler service running `watch --serve`; Linux verified |
| Catch-up reindex on watcher start | ✅ | Files edited/deleted while no watcher ran are re-indexed/removed (`find_stale_paths`, stat-only) |
| `cognirepo list` — list running daemons | ✅ | `list_watchers()` |
| `cognirepo list --stop` | ✅ | SIGTERM, **waits for the process to be gone**, escalates to SIGKILL after 30 s (only if the pid still looks like cognirepo), and clears the registration only afterwards (`stop_watcher_and_wait()`) |
| `cognirepo list --view` | ✅ | Interactive log tail |

---

## 7. CLI Commands

**Entry point:** `cognirepo` → `cli/main.py`

| Command | Status | Notes |
|---------|--------|-------|
| `cognirepo init` | ✅ | Wizard or non-interactive; idempotent; prompts for index/watcher/systemd |
| `cognirepo init --non-interactive` | ✅ | Uses all defaults; no prompts |
| `cognirepo index-repo [path]` | ✅ | AST index + FAISS ingest + graph build |
| `cognirepo serve` | ✅ | MCP stdio server |
| `cognirepo ui` | ✅ | Local-only control API (`/api/v1`) + console launcher; `--autostart on\|off`, `--stop`. See [UI_API.md](UI_API.md) |
| `cognirepo watch` | ✅ | File watcher (foreground or daemon) |
| `cognirepo watch --ensure-running` | ✅ | Start if heartbeat stale |
| `cognirepo store-memory <text>` | ✅ | Direct memory storage |
| `cognirepo retrieve-memory <query>` | ✅ | Direct memory retrieval |
| `cognirepo search-docs <query>` | ✅ | Doc search |
| `cognirepo history` | ✅ | Episodic history |
| `cognirepo log-episode <event>` | ✅ | Log an event |
| `cognirepo doctor` | ✅ | Health check (10+ checks including daemon, BM25, API keys, language grammars) |
| `cognirepo doctor --verbose` | ✅ | Shows optional component checks |
| `cognirepo prune` | ✅ | Remove low-importance memories |
| `cognirepo prune --dry-run` | ✅ | Preview what would be pruned |
| `cognirepo list` | ✅ | Daemon management |
| `cognirepo export-spec` | ✅ | Export OpenAI-compatible tool spec |
| Interactive REPL (no args) | ✅ | `cli/repl.py` — routes to `orchestrator/router.py` |

---



## 8. MCP Server Options

| Feature | Status | Notes |
|---------|--------|-------|
| Idle release of heavy resources | ✅ | `idle_ttl_seconds` in `config.json` (default 600): after this long without an MCP tool call the server releases the index and model |
| In-process watcher with takeover | ✅ | Every `serve` session stands by; the one holding the repo's watcher lease observes (see §6) |

---

## 9. Removed interfaces

These were documented here as shipped but no longer exist; they are listed so nobody looks for them.

| Removed | Notes |
|---------|-------|
| REST API (`/memory/*`, `/graph/*`, `/episodic/*`, `/health`) and `cognirepo wait-api` | Use the MCP server or the CLI |
| JWT / password authentication (`/auth/login`, `COGNIREPO_JWT_SECRET`, `COGNIREPO_PASSWORD_HASH`) | There is no auth layer: MCP is stdio, see `SECURITY.md` |
| Redis cache (`COGNIREPO_REDIS_URL`, `redis.enabled`) | Nothing reads these settings any more |
| gRPC streaming service and `make proto` | Not in the codebase |

---

## 10. Multi-Model Routing (Orchestrator)

**Files:** `orchestrator/classifier.py`, `orchestrator/router.py`

### Complexity Classifier
| Feature | Status | Notes |
|---------|--------|-------|
| Score-based tier assignment | ✅ | Heuristic scoring: tokens, entity count, vague referents, code markers |
| Tiers: QUICK / STANDARD / COMPLEX / EXPERT | ✅ | Score → tier boundary mapping |
| Config-driven model registry | ✅ | `config.json → models` section overrides defaults |
| Default routing: QUICK→local, STANDARD→Haiku, COMPLEX→Sonnet, EXPERT→Opus | ✅ | |
| Legacy tier migration | ✅ | `cognirepo migrate-config` renames v0.x tier keys to STANDARD/COMPLEX/EXPERT |

### Router
| Feature | Status | Notes |
|---------|--------|-------|
| Context bundle building | ✅ | `orchestrator/context_builder.py` |
| Local resolver (QUICK short-circuits) | ✅ | `local_adapter.py` + `try_local_resolve()` — zero-API |
| Provider fallback chain | ✅ | `_dispatch_with_fallback()` — anthropic → gemini → grok → openai |
| `_available_providers()` | ✅ | Checks env vars for API keys (API providers only) |
| Model discovery (opt-in) | ✅ | `cognirepo models refresh/list/clear`; `classifier.resolve_model()` swaps a retired default or upgrades within a family from a fresh cache; never overrides a model you set; unknown families stay `unassigned` |
| Agent CLIs as backends | ✅ | `claude` / `codex` / `gemini` run headless via `model_adapters/cli_adapter.py`; opt-in with `cognirepo agents enable`; `_ordered_backends()` merges them with API keys (keys first by default) |
| Model adapters | ✅ | anthropic, gemini, grok, openai adapters in `orchestrator/model_adapters/` |
| Retry with exponential backoff | ✅ | `orchestrator/model_adapters/retry.py` |
| Error logging | ✅ | Date-stamped error logs in `.cognirepo/errors/` |
| Session history | ✅ | `orchestrator/session.py` — multi-turn conversation history |

---

## 11. IDE / AI Tool Integrations

| Integration | Status | File | Notes |
|-------------|--------|------|-------|
| Claude Desktop (MCP stdio) | ✅ | `interface/server/mcp_server.py` | Works with any MCP stdio client |
| Gemini CLI (`.gemini/COGNIREPO.md`) | ✅ | `.gemini/COGNIREPO.md` | Tool-first workflow instructions |
| Cursor (`.cursor/mcp.json`) | ✅ | `cli/init_project.py::_setup_cursor_mcp()` | Auto-generated by `cognirepo init` |
| VS Code (`.vscode/mcp.json`) | ✅ | `cli/init_project.py::_setup_vscode_mcp()` | `type: stdio` format |
| Claude (`.claude/CLAUDE.md`) | ✅ | `.claude/CLAUDE.md` | Tool-first workflow rules |
| OpenAI/Codex (REST + spec) | ✅ | `adapters/openai_spec.py` | Exports OpenAI-compatible function spec |
| Idempotent MCP config merge | ✅ | `setup_mcp()` | Re-runs merge without losing existing entries |

---

## 12. Init & Setup

| Feature | Status | Notes |
|---------|--------|-------|
| Interactive wizard | ✅ | `cli/wizard.py` — project name, encryption, multi-model, Redis, MCP targets |
| Scaffold `.cognirepo/` directories | ✅ | `_scaffold_dirs()` |
| Write `config.json` | ✅ | `_write_config()` |
| Write `.gitignore` (excludes `.cognirepo/`) | ✅ | `_write_gitignore()` |
| Idempotent re-run | ✅ | "Already initialized, updating..." |
| Auto-index prompt (Y/n) | ✅ | After scaffold |
| Auto-watcher prompt (Y/n) | ✅ | After index |
| Systemd prompt (y/N, Linux only) | ✅ | After watcher |
| "You're ready!" summary | ✅ | `_print_ready_summary()` — lists tools + token reduction estimate |
| `--non-interactive` flag | ✅ | No prompts; uses defaults for CI/scripting |
| `--no-index` flag | ✅ | Skip indexing entirely |
| Seed from git history | ✅ | `cli/seed.py::seed_from_git_log()` — populates behaviour graph |
| MCP config auto-setup | ✅ | `setup_mcp(targets, project_name, project_path)` |

---

## 13. Security

| Feature | Status | Notes |
|---------|--------|-------|
| Fernet encryption at rest (AES-128-CBC + HMAC-SHA256) | ✅ | `core/security/encryption.py`; key in OS keychain. Covers the graph, behaviour model, org graph, episodic log and local FAISS store — **not** the AST index or the default Chroma store (see `SECURITY.md`) |
| OS keychain key storage | ✅ | `keyring` library |
| MIT license headers | ✅ | All source files have SPDX headers |
| CI security gates | ✅ | Bandit (HIGH), TruffleHog (--only-verified), Trivy (CRITICAL/HIGH), pip-audit |
| Secret scanning in CI | ✅ | TruffleHog on full git history |
| Local control API hardening | ✅ | `interface/ui/security.py`: loopback-only bind (`--unsafe-bind` to override), per-session token (constant-time), exact Host/Origin allowlists, bad-token lockout/backoff, `confirm`-gated allowlisted service control, local audit log (COGNIREPO-129) |

---

## 14. Documentation

| Document | Status | Location |
|----------|--------|---------|
| `README.md` | ✅ | Root |
| `ARCHITECTURE.md` | ✅ | Root + `docs/ARCHITECTURE.md` |
| `docs/MCP_TOOLS.md` | ✅ | All 36 MCP tools with signatures and examples |
| `docs/CLI_REFERENCE.md` | ✅ | All commands with flags |
| `docs/CONFIGURATION.md` | ✅ | config.json fields, env vars, storage layout |
| `docs/CONTRIBUTING.md` | ✅ | Dev setup, add-tool and add-language walkthroughs |
| `SECURITY.md` | ✅ | Encryption scope, network surface, threat model |
| `CHANGELOG.md` | ✅ | Version history from v0.1.0 |
| `.claude/CLAUDE.md` | ✅ | Tool-first rules for Claude |
| `.gemini/COGNIREPO.md` | ✅ | Tool-first rules for Gemini CLI |

---

## 15. Test Coverage

229 test files under `tests/test_*.py` (run `venv/bin/python -m pytest tests/ --collect-only -q`
for the current test-function count). This table is representative, not exhaustive — see
`tests/` for the full list. This count is checked by `tests/test_docs_sync.py`, which fails if it drifts
more than 5 files from the real glob count (a small tolerance, so concurrent PRs that each add
a test file don't collide on this line).

| Test File | What it Covers |
|-----------|---------------|
| `test_memory.py` | FAISS store/retrieve, SemanticMemory |
| `test_graph.py` | KnowledgeGraph CRUD, traversal |
| `test_episodic_search.py` | BM25 ranking, cache lifecycle |
| `test_stale_cleanup.py` | Graph removal, watcher integration |
| `test_storage_adapter.py` | VectorStorageAdapter, FAISSAdapter, ChromaDB fallback |
| `test_cursor_vscode.py` | MCP config generation, idempotency |
| `test_proto_freshness.py` | .proto committed, pb2 importable |
| `test_doctor.py` | Doctor health checks, working-tree dirty warning |
| `test_ci_security.py` | CI security gate configuration |
| `test_ftx.py` | Init flow idempotency, non-interactive, ready summary |
| `test_docs_sync.py` | Classifier thresholds, edge type names, and this table's count match code |
| `test_classifier.py` | Tier classification heuristics |
| `test_hybrid_retrieval.py` | Signal merge, weights, cache |
| `test_context_builder.py` | Context bundle construction |
| `test_indexer_multilang.py` | Multi-language AST indexing |
| `test_behaviour_tracker.py` | Query tracking, interaction-style summarization, concurrent-save merge |
| `test_check_circular_deps.py` | Layer-invariant import-graph checker |

---

## 16. What is NOT Implemented (Honestly)

| Feature | Status | Notes |
|---------|--------|-------|
| ChromaDB backend (functional) | ⚠️ | Adapter exists but requires manual `pip install chromadb`; untested in CI |
| Vertex AI adapter | 🔲 | Not in codebase |
| Web UI / dashboard | ⚠️ | `cognirepo ui` ships the local-only control API and a minimal status page; the full console is the separate optional package `cognirepo-console` (not in this repo) |
| Automatic API key rotation | 🔲 | Keys loaded from env vars; no rotation logic |
| Multi-project shared memory | 🔲 | Each `.cognirepo/` is project-scoped; no cross-project retrieval |
| CogniRepo Cloud sync | 🔲 | All storage is strictly local |
| Fine-tuned embeddings | 🔲 | Uses `all-MiniLM-L6-v2` (general purpose); no project-specific fine-tuning |
| Plugin system | 🔲 | No plugin API; extend by forking |
| Automatic CALLS_API edge detection | ⚠️ | Auto-detected by `intelligence/indexer/http_call_scanner.py`, which scans outbound HTTP client calls (requests/httpx/aiohttp, fetch/axios, Go `net/http`) and matches URLs against registered sibling-service endpoints, and gRPC stubs (`intelligence/indexer/grpc_scanner.py`: Go `pb.NewCartServiceClient`, Python `CartServiceStub`, Java `CartServiceGrpc.newBlockingStub`, C# `new CartService.CartServiceClient`, Node `new proto.CartService(...)`), matched by `.proto` service name to the sibling that implements it (Go `RegisterCartServiceServer`, Python `add_CartServiceServicer_to_server` or a `CartServiceServicer` subclass, Node `addService(x.CartService.service, ...)`, Java `CartServiceGrpc.CartServiceImplBase`, C# `CartService.CartServiceBase`); protoc output (`*.pb.go`, `*_pb2_grpc.py`, `*Grpc.java`, `genproto/`) is skipped, test files never count as servers, and the standard `Health` / `ServerReflection` services are ignored. gRPC services show up in `endpoints.json` with `method: "GRPC"` and the service name as `path_pattern`. Run `cognirepo org rewire` after indexing each child to build the edges; `cognirepo doctor` warns if children are registered but no CALLS_API edges exist yet. Manual declaration via `link_repos()` / `cognirepo org link-repos` still works as a fallback for calls the scanner's patterns miss. |
| Automatic SHARES_SCHEMA detection | 🔲 | Not implemented — must be declared manually via `link_repos()` MCP tool or `cognirepo org link-repos`. |

---

## 17. Microservices Setup Reference

Register a microservice and its relationships:

```bash
# Register child repo with metadata
cognirepo init --parent-repo /path/to/monorepo --service-type rest_api --port 8080 --api-base-url /api/v1

# CALLS_API is auto-detected — run after indexing each child:
cognirepo org rewire
# SHARES_SCHEMA has no scanner yet — declare manually:
# Via MCP tool:
link_repos(src="/path/to/api", dst="/path/to/auth", relationship="shares_schema")
# Via CLI:
cognirepo org link-repos /path/to/api /path/to/auth --type SHARES_SCHEMA
```

**Edge type auto-detection table:**

| Edge Type | Auto-detected? | How |
|-----------|---------------|-----|
| `IMPORTS` | ✅ Yes | Scans pyproject.toml, package.json, go.mod, Cargo.toml, requirements.txt |
| `CALLS_API` | ⚠️ Partial | `http_call_scanner.py` matches outbound HTTP calls and gRPC stubs to sibling endpoints and gRPC services via `cognirepo org rewire`; `link_repos()` remains a manual fallback for calls it misses |
| `SHARES_SCHEMA` | ❌ No | Must call `link_repos()` manually |
| `CHILD_OF` | ✅ Yes | Set via `cognirepo init --parent-repo` |
| `DISCOVERED` | ✅ Yes | Added by AI agents dynamically via `link_repos()` |

Edges of different kinds between the same two repos coexist (for example `CHILD_OF` and `CALLS_API`, or `IMPORTS` and `CALLS_API`): `org graph --json`, `org_dependencies` and `get_dependencies()` list one entry per kind, and `org unlink-repos --type` removes only that kind. The org graph is a NetworkX `MultiDiGraph` whose edge key is `<kind>:<direction>`. An `org_graph.pkl` written by an earlier version (one edge per pair) is converted when it loads and is rewritten in the new form on the next save.
