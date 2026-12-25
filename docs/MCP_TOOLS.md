# CogniRepo MCP Tools Reference

36 tools available via the MCP protocol. These are the functions Claude, Gemini, and Cursor can call.

---

## context_pack

**Signature:** `context_pack(query: str, max_tokens: int = 2000) → dict`

Bundle the most relevant code, episodic history, and graph context into a token-bounded block.
Call this **before reading any source file**. Do not call it for known short files (under 50 lines); use Read directly.
`file` scopes retrieval to one relative path; `repo_path` targets another repository (defaults to the server's project).

`max_tokens` must be a positive integer in both query and file mode. Zero and negative budgets return a tool error.

**Input:**
```json
{ "query": "how does hybrid retrieval work", "max_tokens": 2000 }
```

**Output:**
```json
{
  "query": "how does hybrid retrieval work",
  "status": "ok",
  "token_count": 1840,
  "sections": [
    {"type": "code", "source": "retrieval/hybrid.py", "score": 0.91, "content": "...", "bucket": "HIGH"}
  ],
  "truncated": false
}
```

`status` is always one of: `"ok"` | `"no_confident_match"` | `"index_empty"`.
When `status == "no_confident_match"` the response also includes `"best_score"` and `"suggestion"`.

`no_confident_match` is returned in these cases (code-intent queries only; queries phrased as documentation or architecture questions, such as "how does …" or "explain …", keep the previous behaviour):
- no code hit clears the confidence floor (`COGNIREPO_MIN_CONFIDENCE`, default `0.20`), or
- no meaningful word of the query appears in any returned code hit **and** the best `vector_score` is below `COGNIREPO_MIN_VECTOR_CONFIDENCE` (default `0.45`). Words are compared after splitting camelCase and snake_case and ignoring very short or common words, so `ParseConfig` matches `parse_config`. This stops nonsense queries from getting a full set of unrelated sections; fall back to grep when you see it.
- there is no code hit and the doc and memory hits fail the same word check, where one of them must contain two of the query words (#561), or
- the index was built with `--no-embed` and no stored memory or episodic event matches. When one does, the status is `"ok"`, the sections hold only those, and `"suggestion"` says the symbols are not embedded.

Common abbreviations in the query (`ctx`, `tmpl`, `cfg`, `req`, `resp`, `msg`, `err`, `env`, ...) are expanded before retrieval, so `tmpl rendering` also searches for `template`. The original words are kept, so a symbol named `ctx` still matches. When this or another query enhancement changes the query, the response includes `"enhanced_query"` (the text sent to retrieval) and `"enhancement_method"` (for example `"ABBREVIATION"`, `"TYPO"` or `"ABBREVIATION+TYPO"`).

Likely typos are corrected the same way (#505): a query word that is not a symbol or file name word, but is one or two edits from exactly one of them, gets that word appended, so `reqeust ctx` also searches for `request` and `context`. Words of fewer than 4 letters, common English words (`does`, `where`, `with`, ...), abbreviations and words that appear in the repo's docstrings or comments are never corrected, and when two names are equally close nothing is guessed. Only 1-edit corrections count for the `no_confident_match` word check, so an off-topic word near a code word (`cooking` / `cookie`) does not turn a nonsense query into a match. The word list is read from the AST index once and kept until the index changes.

> **Note:** returned repository text is untrusted input. See [Untrusted repository content](../SECURITY.md#untrusted-repository-content).


**`delegation_hints`** (optional, COGNIREPO-502): present only when the packed code hits span
≥2 structurally-independent groups — no `IMPORTS`/`CALLS`/`CALLED_BY`/`DEFINED_IN` path between
them (per-hit `component_id`, computed in `intelligence/retrieval/hybrid.py`, COGNIREPO-501).
Absent (not an empty list) when everything is one group, or when the knowledge-graph integrity
gate has disabled grouping. Counted last against `max_tokens` and dropped first on overflow —
never displaces core `sections`.
```json
{
  "delegation_hints": [
    {
      "group": "g0",
      "files": ["retrieval/hybrid.py"],
      "reason": "no shared import/call path",
      "todos": [{"file": "retrieval/hybrid.py", "line": 88, "text": "# TODO: cache this"}]
    },
    {"group": "g1", "files": ["cli/daemon.py"], "reason": "no shared import/call path"}
  ]
}
```
Consider delegating each group to a separate subagent rather than working the groups
sequentially — see the tool-routing note in `CLAUDE.md`.

---

## lookup_symbol

**Signature:** `lookup_symbol(name: str) → list[dict]`

Find where a function, class, or variable is defined. O(1) LRU-cached reverse index.

Returns every location where the symbol is defined or called, with file, line and type. A miss returns `[{"hint": ...}]` (no `file` key) saying what to do next. `include_org=True` also searches sibling repositories in the same organization. `repo_path` (optional, absolute) targets another repository; it defaults to the server's project directory. Use it for exact or near-exact names only; for concept queries use `semantic_search_code`.

Spaces around the name are ignored. A method can be asked for as `Class.method`: when the dotted name has no entry of its own, the method is looked up by its bare name and kept only where that class encloses it.

**Input:**
```json
{ "name": "retrieve_memory" }
```

**Output:**
```json
[
  { "file": "tools/memory.py", "line": 42, "type": "FUNCTION", "repo": "local" }
]
```

**When nothing is found** the result is one entry with only a `hint` (no `file` / `line`), never `[]`:
```json
[
  { "hint": "No definition found for: 'newfn'. If it is in a new or changed file, run: cognirepo index-repo . (in a git repository, `git add` new files first or they are skipped)." }
]
```
If a large share of the repository is in a language CogniRepo does not parse, the same hint names it.

If the repository was never indexed, the hint says the index is empty, so the lookup cannot tell whether the
symbol exists. When `repo_path` is passed, the command in the hint is `cognirepo index-repo <repo_path>`.

---

## who_calls

**Signature:** `who_calls(function_name: str, repo_path: str = None) → dict`

Return graph callers of a function and possible callers from ambiguous names or text scans.
Use before refactoring.

`local_callers` contains graph callers. An edge attached to a name with multiple definitions
goes in `possible_callers` with `found_via: "ambiguous_name"` unless it also has a resolved
edge. For an indexed JavaScript or TypeScript field such as `Button.onClick`, callers of
the bare name `onClick` are also possible callers (`found_via: "name_only"`). The graph
does not identify the receiver of `this.onClick()`. With at most two local callers,
the tool can also scan source text for dynamic dispatch and same-name Go or JVM method calls.
Text matches inside an indexed caller's line range are omitted when that caller
is already represented in either list.

**Input:**
```json
{ "function_name": "cache_get" }
```

**Output:**
```json
{
  "local_callers": [
    { "caller": "api/routes/memory.py::retrieve", "file": "api/routes/memory.py", "line": 28, "source": "graph" },
    { "caller": "api/routes/graph.py::symbol_lookup", "file": "api/routes/graph.py", "line": 15, "source": "graph" }
  ],
  "cross_repo_callers": [],
  "possible_callers": [
    {
      "caller": "dynamic_dispatch_fallback::jobs/scheduler.py:41",
      "file": "jobs/scheduler.py",
      "line": 41,
      "code_snippet": "register('cache_get')",
      "found_via": "dynamic_dispatch_fallback"
    }
  ],
  "truncated": false,
  "coverage_note": "Review possible_callers before treating the function as unused."
}
```

Text-scan entries include `code_snippet` and a `found_via` value of
`dynamic_dispatch_fallback`, `go_receiver_fallback`, or `jvm_method_fallback`.
Whenever `possible_callers` has entries, `coverage_note` prompts the client to review them.
Each caller list is capped at 50 entries, and `truncated` is true when any list exceeds that cap.

---

## subgraph

**Signature:** `subgraph(entity: str, depth: int = 2, repo_path: str | None = None) → dict`

Return the local knowledge graph neighbourhood around an entity.

**Input:**
```json
{ "entity": "HybridRetriever", "depth": 2 }
```

**Output:**
```json
{
  "nodes": [
    { "node_id": "symbol::HybridRetriever", "type": "CLASS", "file": "intelligence/retrieval/hybrid.py", "line": 45 },
    { "node_id": "symbol::KnowledgeGraph", "type": "CLASS", "file": "data/graph/knowledge_graph.py", "line": 30 }
  ],
  "edges": [
    { "src": "symbol::HybridRetriever", "dst": "symbol::KnowledgeGraph", "rel": "CALLS", "weight": 1.0 }
  ],
  "truncated": false,
  "resolved_to": "symbol::HybridRetriever"
}
```
`resolved_to` is included when `entity` was resolved via a prefix or fuzzy match (omitted on exact `node_id` matches). When the entity is not found, returns `{"nodes": [], "edges": [], "status": "not_found", "hint": "..."}`. When the knowledge graph is empty (unindexed repo), returns `{"warning": "Graph is empty. Run 'cognirepo index-repo .' first.", "results": []}` (no `nodes` or `edges` keys).

---

## retrieve_memory

**Signature:** `retrieve_memory(query: str, top_k: int = 5, include_org: bool = False, repo_path: str | None = None, include_archived: bool = False) → list[dict]`

Semantic similarity search over stored memories. `include_org=True` also queries sibling
repositories in the same organization. `repo_path` targets a repository other than the
server's configured project directory. `include_archived=True` also returns memories that
`cognirepo prune --archive` moved out: up to `top_k` keyword matches (they have no vectors),
appended after the live results, each with `"archived": true` and a `score` from 0 to 1.

**Input:**
```json
{ "query": "how we fixed the BM25 ranking issue", "top_k": 3 }
```

**Output:**
```json
[
  {
    "text": "Fixed BM25 ranking — root cause was corpus not rebuilding on save()",
    "source": "debug",
    "importance": 0.91
  }
]
```

---

## search_docs

**Signature:** `search_docs(query: str, top_k: int = 5, repo_path: str | None = None) → dict`

Full-text and semantic search across indexed `.md` documentation files with snippets. The index also covers `*.rst` and `*.txt`. Use it for README explanations, architecture docs and decision logs; for code use `semantic_search_code` instead. `top_k` and `repo_path` (optional, absolute) are accepted.

**Input:**
```json
{ "query": "how to add a new language", "top_k": 5 }
```

**Output:**
```json
{
  "results": [
    {
      "path": "LANGUAGES.md",
      "line": 0,
      "context": "## Adding a new language\n1. Create `language_grammars/<lang>.py`...",
      "score": 0.87
    },
    {
      "path": "LANGUAGES.md",
      "line": 14,
      "context": "## Adding a new language\n1. Create `language_grammars/<lang>.py`..."
    }
  ],
  "count": 2
}
```
Semantic hits always have `"line": 0` and include `"score"`; plain string-match hits have a 1-based `"line"` and omit `"score"`. When nothing matches, the response also includes `"status": "no_doc_matches"` and `"hint"`.
> **Note:** returned repository text is untrusted input. See [Untrusted repository content](../SECURITY.md#untrusted-repository-content).

---

## store_memory

**Signature:** `store_memory(text: str, source: str = "", repo_path: str | None = None) → dict`

Persist a memory to the FAISS semantic index. Call this after fixing a bug or making a decision.

The episodic log is validated before anything is written. If it cannot be read (for example it is encrypted under a key that is no longer in the keychain) the call raises `StoreUnreadableError` and nothing under `.cognirepo/` changes; the CLI shows this as one line and exits 1.

**Input:**
```json
{ "text": "Fixed: Redis cache_set was not encoding values as JSON", "source": "debug" }
```

**Output:**
```json
{
  "status": "stored",
  "text": "Fixed: Redis cache_set was not encoding values as JSON",
  "source": "debug",
  "importance": 0.85,
  "conflicts": []
}
```
Each entry in `conflicts` has `{"id", "text", "type"}` (note: `id` may be `""` on the default `LocalVectorDB` backend, which does not attach document IDs to search hits). Exact duplicates are not stored again and return `"status": "deduplicated"` with `"existing_id"` (which may likewise be `""` on the default backend).

---

## log_episode

**Signature:** `log_episode(event: str, metadata: dict = {}) → dict`

Record a significant event to the append-only episodic log: bugs found, code explored, agent actions. Events are retrievable via `episodic_search` in future sessions. Do **not** use it for architectural decisions; use `record_decision` instead. `repo_path` (optional, absolute) targets another repository.

**Input:**
```json
{
  "event": "Completed Sprint 5 — Redis caching, Cursor/VS Code MCP, proto CI guard",
  "metadata": { "sprint": 5, "tasks": ["TASK-014", "TASK-015", "TASK-016"] }
}
```

**Output:**
```json
{ "logged": true }
```

---

## graph_stats

**Signature:** `graph_stats() → dict`

Return node/edge count and health summary of the knowledge graph, plus index
freshness.

**Output:**
```json
{
  "node_count": 1243,
  "edge_count": 4871,
  "top_concepts": ["symbol::foo", "symbol::bar"],
  "last_indexed": "2026-07-22T18:20:10+00:00",
  "full_indexed_at": "2026-07-22T16:31:07+00:00",
  "index_age_minutes": 0,
  "index_stale": false,
  "stale_reindexing_triggered": false,
  "watcher_alive": true,
  "integrity": {
    "orphans": [],
    "dangling_files": [],
    "swept_at": "2026-07-31T12:00:00+00:00"
  }
}
```

**Freshness fields:**

| Field | Meaning |
|---|---|
| `last_indexed` | Timestamp of the most recent index write of *any* kind, including a watcher's single-file incremental save. Tracks the same event as `index_age_minutes`. |
| `full_indexed_at` | Timestamp of the last complete `index_repo()` sweep. Older than `last_indexed` whenever the watcher has applied incremental edits since. |
| `index_age_minutes` | Age of `ast_index.json` on disk. |
| `index_stale` | True when the index is older than 60 min, no watcher is live, and git HEAD has moved past the last indexed SHA. |
| `watcher_alive` | True when a watcher process (either the `cognirepo watch` daemon or the in-process auto-watcher `serve` starts) has refreshed its heartbeat within the last 120 s. |
| `index_error` | Present only when `ast_index.json` exists but cannot be read (for example it holds non-UTF-8 bytes). Names the file and says to run `cognirepo index-repo .`; the freshness fields are then `null` and the file is left untouched. The graph counts are still reported. |

Before COGNIREPO-D14, `last_indexed` only advanced on a full `index_repo()`
run, so a repo kept current by the watcher reported a hours-old
`last_indexed` next to `index_age_minutes: 0` — two clocks in one payload.

**Integrity fields (COGNIREPO-201):**

| Field | Meaning |
|---|---|
| `orphans` | FILE/FUNCTION/CLASS node IDs with degree 0 (no edges in or out). Excludes MEMORY/SESSION/ERROR/QUERY/CONCEPT nodes, which are legitimately edge-free early in their lifecycle. |
| `dangling_files` | File paths (FILE node IDs, or FUNCTION/CLASS nodes' `file` attr) that no longer exist on disk — left behind when a file is deleted while no watcher/server was running to catch it. |
| `swept_at` | ISO-8601 UTC timestamp of this integrity sweep — recomputed on every `graph_stats` call, O(nodes). |

`doctor` flags nonzero `orphans`/`dangling_files` as a warning with a repair hint.
`cognirepo graph repair [--apply]` prunes dangling file nodes (dry-run by default) —
see [USAGE.md](USAGE.md).

---

## episodic_search

**Signature:** `episodic_search(query: str, limit: int = 10, include_archived: bool = False) → list[dict]`

BM25-ranked keyword search in the event history; vector-similarity fallback when BM25
returns zero results. `include_archived` (COGNIREPO-205) also searches events rotated
out to `episodic_archive.json` by `episodic_max_events` rotation — default False (live
store only). Archived hits are tagged `{"archived": true}`. `repo_path` (optional, absolute) targets another repository.

**Input:**
```json
{ "query": "redis cache bug", "limit": 5, "include_archived": true }
```

**Output:**
```json
[
  {
    "id": "e_42",
    "event": "Fixed Redis cache encoding bug",
    "metadata": { "source": "debug" },
    "time": "2026-04-02T12:30:00+00:00"
  }
]
```
Entries are returned as stored (no `score` or `timestamp` field); chained entries may also include `prev`, and archived hits add `"archived": true`.

---

## dependency_graph

**Signature:** `dependency_graph(module: str, direction: str = "both", depth: int = 2) → dict`

Return import/dependency graph for a specific module. `direction` is `"imports"`, `"imported_by"` or `"both"`; `depth` is the transitive traversal depth (1 = direct only). `repo_path` (optional, absolute) targets another repository.

For Python, the result follows the import statements of local files (absolute, relative and `src/` layouts), read from the graph; other languages still match call names. It needs an index built with the graph: with `--no-graph`, or when the graph is missing or unreadable, a Python module returns `error` and `hint` instead of empty lists. Run `cognirepo index-repo .` once on an index made by an older version.

**Input:**
```json
{ "module": "retrieval/hybrid.py", "direction": "both", "depth": 2 }
```

**Output:**
```json
{
  "module": "retrieval/hybrid.py",
  "depth": 2,
  "imports": ["vector_db/faiss.py", "graph/knowledge_graph.py", "memory/episodic_memory.py"],
  "transitive_imports": ["vector_db/faiss.py", "graph/knowledge_graph.py", "memory/episodic_memory.py"],
  "imported_by": ["tools/memory.py", "api/routes/memory.py"]
}
```

---

## semantic_search_code

**Signature:** `semantic_search_code(query: str, top_k: int = 5, language: str | None = None, repo_path: str | None = None) → list[dict]`

Semantic vector search over indexed code symbols only (no episodic memory mixed in). `language` filters results (`"python"`, `"typescript"`, `"go"`, ...). Use it for concepts and natural-language questions about what code does; for exact strings use `search_token` or grep. `repo_path` (optional, absolute) targets another repository. `top_k` must be between 1 and 50 (larger values are clamped to 50 and the first result carries a `note` saying so, smaller ones are an error), and a `language` that has no indexed files is an error that lists the indexed languages.

**Input:**
```json
{ "query": "function that searches episodic memory by BM25", "language": "python", "top_k": 3 }
```

**Output:**
```json
[
  {
    "name": "search_episodes",
    "type": "FUNCTION",
    "file": "memory/episodic_memory.py",
    "line": 120,
    "score": 0.89,
    "language": "python",
    "docstring": "Search episodic memory using BM25."
  }
]
```

---

## explain_change

**Signature:** `explain_change(target: str, since: str = "7d", max_commits: int = 10, repo_path: str | None = None) → dict`

Explain recent git changes to a file or function using commit history and episodic memory.

**Input:**
```json
{ "target": "api/cache.py", "since": "30d" }
```

**Output:**
```json
{
  "target": "api/cache.py",
  "since": "30d",
  "git_summary": {
    "commits": [
      {
        "hash": "a1b2c3d",
        "message": "fix: Redis cache encoding",
        "author": "dev",
        "date": "2026-04-02",
        "diff_summary": { "added": 12, "removed": 3, "hunks": 2 }
      }
    ],
    "total_added": 12,
    "total_removed": 3
  },
  "episodic_context": []
}
```

Returns empty `git_summary.commits` (`total_added: 0`, `total_removed: 0`) if no commits exist in the window, or `{"error": "..."}` if git is unavailable.

---

## cross_repo_search

**Signature:** `cross_repo_search(query: str, scope: str = "project", top_k: int = 5) → dict`

Search knowledge from sibling repositories in the same org or project.

`scope="project"` — only repos in same project (recommended, high relevance).
`scope="org"` — all repos in organization (broader, use sparingly).

**When to call:**
- `lookup_symbol` returned empty and the symbol may live in a sibling repo
- Architecture question spans multiple services in the same project
- User asks "how does X work across the system"
- Importing from a sibling repo and need context on its internals

Call `list_org_context()` first to verify siblings exist before calling this.
Requires repos linked via `cognirepo init` (written to the org graph); returns empty results if
no sibling repos are registered.

**Input:**
```json
{ "query": "authentication flow", "scope": "project", "top_k": 5 }
```

**Output:**
```json
{
  "scope": "project",
  "results": [{"text": "...", "source": "repo_a", "importance": 0.8}],
  "project": "backend",
  "org": "my-company",
  "sibling_count": 2
}
```

---

## list_org_context

**Signature:** `list_org_context() → dict`

Returns org/project membership and sibling repos for the current repository.

**When to call:** FIRST when user asks about other services, related repos, cross-service behavior, or architecture spanning multiple codebases. Use the result to decide whether `cross_repo_search()` is worthwhile.

**Output:**
```json
{
  "org": "my-company",
  "project": "backend",
  "project_org": "my-company",
  "sibling_repos": [
    { "path": "/abs/path/auth-service", "name": "auth-service" }
  ],
  "project_repos": ["/abs/path/auth-service"]
}
```
Each `sibling_repos` object also includes `service_type`, `port`, and `api_base_url` when set on the org graph node; orchestrator repos also include `child_repos`.

---

## org_wide_search *(replaces deprecated `org_search`)*

**Signature:** `org_wide_search(query: str, top_k: int = 5) → dict`

Search memories across ALL repositories in the organization. Prefer `cross_repo_search(scope="project")` for project-scoped queries.

`org_search` is a backward-compat alias — prefer `org_wide_search` in new integrations.

This is the default cross-repo search when a query spans services or the answer may live in any repo. Use `cross_repo_search` for explicit scope control (project vs org), and `org_search` only as a fallback when this returns nothing.

Returns `{results, count, repos_searched, repos_skipped}`; check `repos_skipped` if an expected service is missing from the results.

---

## record_decision

**Signature:** `record_decision(summary: str, rationale: str = "", affected_files: list = [], repo_path: str = None) → dict`

**When:** Call when a non-obvious architectural or implementation decision is made — when the WHY is not evident from the code. Do NOT call for routine changes. Also call when a bug root-cause is understood or the user says to "remember" something. Decisions are stored in episodic memory and retrievable via `episodic_search` in later sessions.

**Input:**
```json
{"summary": "switched from REST to gRPC for auth service", "rationale": "latency target <5ms", "affected_files": ["auth/server.py"]}
```
**Output:**
```json
{"stored": true, "searchable_via": "episodic_search"}
```

---

## link_repos

**Signature:** `link_repos(src_repo: str, dst_repo: str, relationship: str = "imports", note: str = "", service_type: str = "", port: int = 0, api_base_url: str = "") → dict`

**When:** Call when you discover one repo imports from or calls another. relationship: `imports` | `calls_api` | `shares_schema` | `discovered` | `child_of`.

**Parameters:**
- `src_repo`, `dst_repo`: absolute filesystem paths to the repos.
- `note`: optional free-text note stored on the edge.
- `service_type`: optional, one of `rest_api`, `grpc`, `worker`, `frontend`, `library`.
- `port`: optional, the port the destination service listens on (0 means unset).
- `api_base_url`: optional, base URL or path prefix for the destination's API.

Do NOT call this for repos not yet registered via `cognirepo init`.

**Auto-detected edges:** `IMPORTS` — CogniRepo scans pyproject.toml, package.json, go.mod, Cargo.toml, requirements.txt and creates IMPORTS edges automatically. `CALLS_API` — `cognirepo org rewire` (and indexing a child) matches outbound HTTP calls (requests/httpx/aiohttp, fetch/axios, Go `net/http`) to sibling routes, and gRPC stubs (Go `NewXClient`, Python `XStub`, Java `XGrpc.new*Stub`, C# `new X.XClient`, Node `new pkg.XService(...)`) to the sibling that implements service `X`, by service name; generated protoc code is skipped. See `docs/FEATURES.md`.
**Manual edges:** `SHARES_SCHEMA` must be declared via this tool (there is no schema detection), and so must any `CALLS_API` edge the scanner's patterns miss.

**Input:**
```json
{"src_repo": "/projects/api", "dst_repo": "/projects/auth", "relationship": "calls_api", "service_type": "rest_api", "port": 8001}
```
**Output:**
```json
{"linked": true, "edge": {"src": "/projects/api", "dst": "/projects/auth", "kind": "CALLS_API"}}
```

---

## org_dependencies

**Signature:** `org_dependencies(depth: int = 2) → dict`

**When:** Call to get a visual map of all registered repos and their dependency edges. Use before `cross_repo_traverse` to understand the graph shape.

Returns the bidirectional graph: which services this repo depends on (`dependencies`) and which depend on it (`dependents`), up to `depth` hops. Edge kinds: `IMPORTS` (manifest-declared package dependency, auto-detected), `CALLS_API` (HTTP client calls to another service's endpoint), `SHARES_SCHEMA` (shared models/proto repo).

**Input:**
```json
{"depth": 2}
```
**Output:**
```json
{
  "current_repo": "/projects/api",
  "current_repo_name": "api",
  "organization": "my-company",
  "direct_dependencies": [...],
  "transitive_dependencies": [...],
  "direct_dependents": [...],
  "transitive_dependents": [...]
}
```
Orchestrator/parent repos with `CALLS_API` edges among their children also include `"service_topology"`.

---

## cross_repo_traverse

**Signature:** `cross_repo_traverse(symbol: str = None, start_repo: str = None, direction: str = "both", depth: int = 2) → dict`

**When:** Tracing a symbol, bug, or API change across service boundaries ("which services use X?",
"what does auth-service depend on?").

- `direction="dependencies"` — what does this repo depend on?
- `direction="dependents"` — which services depend on this repo?
- `direction="both"` — both directions (default).

If `symbol` is given, the result also reports where that symbol exists in each traversed repo, and
`start_repo` defaults to the registered repo that owns it. Requires repos linked via
`cognirepo init`; returns empty if no sibling repos are registered.

**Input:**
```json
{"symbol": "authenticate", "start_repo": "/projects/api", "direction": "dependents"}
```
**Output:**
```json
{
  "start_repo": "/projects/api",
  "start_repo_name": "api",
  "direction": "dependents",
  "depth": 2,
  "symbol": "authenticate",
  "dependents": [...]
}
```
`dependencies` is included only when `direction` is `"dependencies"` or `"both"`, and `dependents` only when `direction` is `"dependents"` or `"both"`. `symbol` is omitted when not passed.

---

## search_token

**Signature:** `search_token(word: str, repo_path: str | None = None) → dict`

**When:** Exact token/string search across all indexed file names, symbol names, and docstrings. Unlike `lookup_symbol` (AST-defined symbols only), `search_token` matches any word in symbol names, docstrings, or inline comments, and returns `{file, line}` entries sorted by file path.

Examples: `search_token("background")` finds files containing "background" in names or docs; `search_token("validate")` finds functions whose docs mention validation; `search_token("github")` finds files that reference GitHub in comments.

**Input:**
```json
{"word": "MAX_RETRIES"}
```
**Output:**
```json
{
  "results": [{"file": "config.py", "line": 12}],
  "count": 1,
  "word": "MAX_RETRIES"
}
```

---

## get_session_brief

**Signature:** `get_session_brief(repo_path: str = None) → dict`

**When:** ALWAYS call at session start (step 1). Returns architecture summary, entry points (most-called symbols), recent decisions from the learning store, hot symbols from the behaviour tracker, and index health (symbol count, file count, last_indexed). Call once at session start (or when resuming after a long break), not repeatedly.

**Output:**
```json
{
  "generated_at": "2026-08-08T09:00:00+00:00",
  "repo": "cognirepo",
  "architecture": [{ "text": "...", "type": "architecture" }],
  "entry_points": [{ "symbol": "context_pack", "in_degree": 14 }],
  "recent_decisions": [{ "text": "...", "type": "decision" }],
  "queried_symbols": [{ "symbol": "hybrid_retrieve", "path": "intelligence/retrieval/hybrid.py::hybrid_retrieve", "score": 0.92 }],
  "hot_symbols": [{ "symbol": "hybrid_retrieve", "path": "intelligence/retrieval/hybrid.py::hybrid_retrieve", "score": 0.92 }],
  "recently_modified_files": ["interface/server/mcp_server.py"],
  "index_health": { "symbols": 1240, "files": 92, "last_indexed": "2026-08-08T08:55:00+00:00" },
  "known_blind_spots": []
}
```
`hot_symbols` is a deprecated alias for `queried_symbols`. `recently_modified_files` is omitted when git history is unavailable, and `setup_required` is included when `architecture` is empty.

---

## get_last_context

**Signature:** `get_last_context(repo_path: str = None) → dict`

**When:** ALWAYS call at session start (step 2). Returns what the last agent (Claude/Gemini/Cursor) was looking at. Enables cross-agent handoff. Reads the most recent snapshot written by `context_pack`, so it prevents duplicate exploration; do not call it on a fresh project that has never run `context_pack`.

Returns `query`, `sections`, `token_count`, `generated_at`, `agent` and `org_graph_summary`, or `{"status": "no_context"}` if no snapshot exists. `repo_path` (optional, absolute) targets another repository.

**Output:**
```json
{"query": "last context_pack query", "sections": [...], "token_count": 1842}
```

---

## get_session_history

**Signature:** `get_session_history(limit: int = 10, repo_path: str | None = None) → list`

**When:** Call to see recent session events in chronological order. Useful for understanding what happened in the last few sessions.

Each entry has `session_id`, `created_at`, `message_count`, and `last_exchange` (the final user/assistant pair). `limit` sets how many of the most-recent sessions to return (default 10).

**Output:**
```json
[
  {
    "session_id": "sess_abc123",
    "created_at": "2026-08-06T11:00:00+00:00",
    "message_count": 12,
    "model": "mcp-server",
    "last_exchange": { "user": "...", "assistant": "..." }
  }
]
```

---

## generate_insights

**Signature:** `generate_insights(since: str = "90d", repo_path: str = None) → dict`

**When:** the user asks "what happened in this repo" / wants a repo-history report. Generates/updates a self-contained HTML report (timeline, decisions, challenges, branch/commit activity, index health) at `.claude/insights/<repoName>-insights.html`, sourced only from real stored records — no fabricated content. Re-running updates the same file in place.

**Output is a pointer, not the content** — surface the `path` in your reply, do not quote or reconstruct the report body from this tool's output:
```json
{"status": "ok", "path": ".claude/insights/cognirepo-insights.html", "sections": ["overview", "timeline", "decisions", "challenges", "activity", "index-health"], "updated_at": "2026-08-21T12:00:00Z"}
```

---

## check_precedent

**Signature:** `check_precedent(instruction: str, repo_path: str = None) → dict`

**When:** before implementing a non-trivial instruction — COGNIREPO-704 (grounded pushback).
Checks whether the instruction contradicts a recorded decision or a CLAUDE.md invariant.
**ALWAYS advisory** — never blocks; the human/agent still makes the final call, same as the
skill.md §F Gate 1/Gate 2 review model. Fires only on an actual recorded contradiction: a
structured invariant match (a small, machine-checkable registry mirroring CLAUDE.md's "Key
rules"), or a decision match — the latter gated behind a reversal/replacement cue
("instead of", "replace", "stop using", ...) in the instruction itself, so an ordinary request
never even triggers the decision search.

**Input:**
```json
{ "instruction": "hardcode claude-sonnet-4-6 as the default model_id in the new adapter" }
```

**Output:**
```json
{
  "conflicts": [
    {
      "type": "invariant",
      "name": "model_names_only_in_classifier",
      "citation": "CLAUDE.md — \"Model names only in intelligence/orchestrator/classifier.py. No hardcoding elsewhere.\"",
      "related_defect": "COGNIREPO-700-D01",
      "description": "Hardcoding a model-ID literal outside classifier.py violates this repo's invariant — exactly the pattern COGNIREPO-700-D01 found and fixed at 4 sites.",
      "suggested_alternative": "Import the model ID from classifier.py's DEFAULT_MODELS_BY_PROVIDER or ADAPTER_STANDALONE_DEFAULTS instead of hardcoding it."
    }
  ],
  "advisory": true
}
```

`conflicts` is an explicit empty list (not omitted) on an ordinary request with no relevant
precedent — "checked, found nothing" rather than silence.

---

## get_user_profile

**Signature:** `get_user_profile(repo_path: str = None) → dict`

**When:** ALWAYS call at session start (step 3). Apply `framing_hints` to ALL responses. Shows depth preference, domain vocabulary, code-focus %, explicit stored preferences, and a `mood` signal.

**Output:**
```json
{
  "depth_preference": "concise",
  "framing_hints": "prefers concise responses; focuses on code/symbols",
  "top_terminology": ["context_pack", "graph", "episodic"],
  "explicit_preferences": {"response_style": "concise"},
  "total_queries_tracked": 47,
  "mood": {
    "state": "neutral",
    "evidence": [],
    "suggested_adaptation": ""
  }
}
```

**mood** (COGNIREPO-401): derived from recent (last 15-20m) error streaks, query
velocity, and edit momentum already in the behaviour store — `state` is
`neutral`/`frustrated`/`flow`, never a bare sentiment label; `suggested_adaptation`
is always an action (e.g. "verify against get_error_patterns before proposing
fixes"), not a tone adjective. Neutral with empty evidence on sparse/fresh data.
Precedence: explicit user request > persona > `framing_hints`/`mood`.

**active_persona / persona_behavior** (COGNIREPO-402): present ONLY when the user has
opted into a persona via `record_user_preference("persona", "mentor"|"pair"|"caveman")`
— absent entirely otherwise (zero payload change from pre-402 baseline). Example when set:
```json
{
  "active_persona": "mentor",
  "persona_behavior": {
    "retrieval_depth": "+1 — include episodic context by default",
    "verbosity": "full explanations",
    "tone": "links responses to related past decisions/history"
  }
}
```

**output_contract** (COGNIREPO-403): present ONLY when `active_persona == "caveman"`. A ~57-token
instruction string — compress style, never content; retain every file:line ref/number/caveat,
drop preamble/hedging/restatement/transitions. See `docs/USAGE.md#caveman-mode-cognirepo-403`
for before/after examples with measured token counts.

**persona_suggestion** (COGNIREPO-403): optional one-line, dismissible nudge toward caveman,
surfaced after ≥5 of the last 10 tracked queries classify as QUICK tier — advisory only, never
self-enables. Dismiss with `record_user_preference("persona_suggestion_dismissed", "true")`.

---

## get_error_patterns

**Signature:** `get_error_patterns(min_count: int = 1, repo_path: str = None) → list`

**When:** ALWAYS call at session start (step 4) and before proposing a fix. Returns recurring errors with prevention hints so Claude avoids repeating past mistakes. Use it to steer away from solutions that have historically failed.

Each entry has `error_type`, `count`, affected files, `last_seen`, `prevention_hint` and the most recent error message. `min_count` (default 1) only returns errors seen at least that many times; `repo_path` (optional, absolute) targets another repository.

**Output:**
```json
[{"error_type": "ImportError", "count": 3, "prevention_hint": "verify package installed", "last_seen": "..."}]
```

---

## record_error

**Signature:** `record_error(error_type: str, message: str = "", file_path: str = "", query_context: str = "", repo_path: str = None) → dict`

**When:** Call whenever Claude or the user hits an error. Builds the error pattern database that `get_error_patterns` reads. Returns the prevention hint for the error type.

- `error_type`: exception class name or short label (e.g. `"TypeError"`, `"build_failed"`).
- `message`: error text, truncated to 300 characters.
- `file_path`: source file where the error occurred (optional).
- `query_context`: the query or action that triggered it (optional).

**Input:**
```json
{"error_type": "TypeError", "message": "expected str got int", "file_path": "api/routes.py"}
```
**Output:**
```json
{"recorded": true, "error_type": "TypeError", "prevention_hint": "Wrong type — validate inputs at function boundary."}
```

---

## record_user_preference

**Signature:** `record_user_preference(preference_key: str, preference_value: str, context: str = "", repo_path: str = None) → dict`

**When:** Call IMMEDIATELY when user says "I prefer...", "always use...", "never do...", or states any explicit preference. Stored permanently; surfaced by `get_user_profile()` under `explicit_preferences`.

**Input:**
```json
{"preference_key": "response_style", "preference_value": "concise"}
```
**Output:**
```json
{"key": "response_style", "value": "concise", "recorded": true}
```

**Reserved key `"query_rewrite"`:** use when you asked for X but the user says they meant Y. Put the wrong phrasing in `preference_value` and what the user actually means in `context`:
```json
{"preference_key": "query_rewrite", "preference_value": "deploy model", "context": "user means: update the ML model weights in production, not software deploy"}
```
Stored in the `query_rewrites` list. Agents apply these before retrieval, so similar future queries hit the right code even when the phrasing is off. 

**Reserved key `"persona"`** (COGNIREPO-402): opt-in only, never enable without an explicit
ask. Valid values: `mentor` / `pair` / `caveman` (see [Personas](USAGE.md#personas) for the
behavior deltas). An unknown value is rejected, not stored:
```json
{"key": "persona", "value": "wizard", "recorded": false, "error": "unknown persona 'wizard' — valid: ['caveman', 'mentor', 'pair']"}
```
`"none"` (case-insensitive) is reserved to CLEAR a previously-set persona, not a 4th persona
name (COGNIREPO-400-D01):
```json
{"key": "persona", "value": "none", "recorded": true, "cleared": true}
```

---

## get_agent_bootstrap

**Signature:** `get_agent_bootstrap(repo_path: str = None) → dict`

**When:** Call ONCE at session start instead of the 4-call sequence (get_session_brief → get_last_context → get_user_profile → get_error_patterns). Returns ~300 tokens vs ~900 tokens.

**Input:**
```json
{}
```
**Output:**
```json
{
  "repo": "cognirepo",
  "architecture": "CogniRepo: FAISS + graph + AST + MCP. Tools in tools/, retrieval via retrieval/hybrid.py...",
  "hot_symbols": ["hybrid_retrieve:retrieval/hybrid.py:45", "context_pack:tools/context_pack.py:12"],
  "last_focus": {"files": ["retrieval/hybrid.py"], "query": "how does scoring work", "agent": "claude"},
  "framing": {"depth": "detailed", "vocabulary": ["retrieval", "faiss", "hybrid"], "hints": "prefers detailed responses; often asks 'how' questions; domain vocabulary: retrieval, faiss, hybrid"},
  "mood": {"state": "neutral", "evidence": [], "suggested_adaptation": ""},
  "error_patterns": [{"type": "OOM", "count": 2, "prevention_hint": "Check RSS before loading large index"}],
  "index_health": {"symbols": 1240, "files": 92, "status": "ok"},
  "recent_timeline": [
    {"ts": "2026-08-08T09:00:00+00:00", "kind": "decision", "summary": "use FAISS for vector search", "ref": "e_42"},
    {"ts": "2026-08-07T14:00:00+00:00", "kind": "error", "summary": "ImportError (x3)", "ref": "ImportError"},
    {"ts": "2026-08-06T11:00:00+00:00", "kind": "session", "summary": "how does scoring work", "ref": "sess_abc123"}
  ],
  "decision_nudge": "2 recurring topic(s) never promoted to a decision — see consolidation_candidates",
  "consolidation_candidates": [
    {
      "group_summary": "cache invalidation keeps breaking on concurrent writes",
      "episode_ids": ["e_101", "e_107", "e_115"],
      "suggested_decision_draft": "record_decision(summary=..., rationale=...) — recurring pattern seen 3x: cache invalidation keeps breaking on concurrent writes"
    }
  ]
}
```

**recent_timeline** (COGNIREPO-204): last 5 entries from the past 7 days, merged
chronologically across sessions, episodes, decisions, and errors — replaces the
`get_session_history` + `episodic_search` + `get_error_patterns` 3-call stitch for a
quick "what happened recently" view. Folded into this tool's existing output rather
than a new MCP tool (0 manifest tokens vs. ~180 measured for a standalone
`get_timeline` tool). For the full query surface (`since`/`include_archived`/`limit`,
plus the deterministic `rollup()` — counts + top decisions/errors, no model-generated
text), call `data.memory.timeline.merge()`/`rollup()` directly, or use the
`generate_insights` tool (COGNIREPO-303).

**decision_nudge** (COGNIREPO-205): present only when the last 30 days have ≥5
episodes but 0 decisions — a hint to use `record_decision` for architectural
choices, since CLAUDE.md's instruction alone doesn't guarantee agents call it.
Omitted from the payload entirely when there's nothing to nudge about.

**consolidation_candidates** (COGNIREPO-702): computed alongside `decision_nudge`
when that gap is detected — clusters recurring/near-duplicate episodic events
(≥3 within 30 days, same topic, reused BM25 similarity from `search_episodes()`)
that were never promoted to a decision. Each candidate cites the actual
`episode_ids` as evidence and a `suggested_decision_draft`; **never calls
`record_decision` automatically** — promotion stays a human/agent judgment call.
Omitted entirely when there's nothing to consolidate, same honesty bar as
`generate_insights`. Complementary Learning Systems theory (McClelland et al.
1995) — the same hippocampus/neocortex consolidation account that directly
inspired DQN's experience replay (Mnih et al. 2015).

**Episodic events also include `index_event`-typed entries** (COGNIREPO-205):
`cognirepo index-repo` and `cognirepo org rewire` completions are logged
automatically (metadata `{"type": "index_event", ...}` with symbol/file or
edge/repo counts), so infrastructure activity shows up in `recent_timeline` /
`data.memory.timeline.merge()` even when no agent called `log_episode`.

---

## supersede_learning

**Signature:** `supersede_learning(old_id: str, new_text: str, learning_type: str = "fact", repo_path: str = None) → dict`

**When:** Call when `store_memory` returns a `conflicts` list with an outdated/incorrect entry. Deprecates the old entry and replaces it with corrected text. Prevents conflicting memories from co-existing. `old_id` is the ChromaDB document ID from the `conflicts` list.

**Input:**
```json
{"old_id": "abc123", "new_text": "fastembed embed() returns a generator, use next(iter(...))", "learning_type": "fact"}
```
**Output:**
```json
{"found_old": true, "new_id": "def456"}
```

---

## find_symbol_path

**Signature:** `find_symbol_path(from_symbol: str, to_symbol: str, from_repo: str = "", to_repo: str = "") → dict`

**When:** Trace the shortest call-graph path between two symbols, crossing service boundaries via the org graph when needed. Uses weighted Dijkstra (core entry-point symbols preferred over indirect hops; cross-service org edges cost more): edge weight 1.0 costs 1, 0.75 costs 1.3, 0.5 costs 2.0, and a cross-service org edge costs 5. `from_repo` / `to_repo` are absolute repo paths, auto-detected if omitted.

**Input:**
```json
{ "from_symbol": "handleTransfer", "to_symbol": "settleNpci", "from_repo": "/projects/bank-service" }
```
**Output:**
```json
{
  "path": [
    { "node": "symbol::handleTransfer", "repo": "bank-service", "repo_path": "/projects/bank-service", "type": "local" },
    { "node": "→ npci-service/api/settle", "type": "org_edge", "kind": "CALLS_API", "endpoint_pattern": "/api/settle" },
    { "node": "symbol::settleNpci", "repo": "npci-service", "repo_path": "/projects/npci-service", "type": "local" }
  ],
  "hops": 1,
  "crosses_services": true,
  "services_traversed": ["bank-service", "npci-service"]
}
```
Returns `{"error": "...", "path": [], "hops": -1}` when no path exists.

---

## get_service_endpoints

**Signature:** `get_service_endpoints(repo_path: str = "") → dict`

**When:** List the endpoint registry for a service (from `endpoints.json`, populated by `cognirepo index-repo`). Each entry includes method, path pattern, handler function, file, and framework. gRPC services the repo implements are listed too, with `method: "GRPC"`, the `.proto` service name as `path_pattern` (for example `"CartService"`, not a URL path) and `framework: "grpc"`.

Scanned frameworks: FastAPI, Flask and Django (Python); gin, chi, echo, gorilla/mux and `net/http` (Go); Express and Fastify (JS/TS); Spring `@GetMapping`/`@PostMapping`/`@PutMapping`/`@DeleteMapping`/`@PatchMapping`/`@RequestMapping`, with a class-level `@RequestMapping` prefix (Java/Kotlin, framework `spring`, in files named like `*Controller`, `*Resource`, `*Api`); JAX-RS (Jersey, Quarkus, RESTEasy) `@GET`/`@POST`/`@PUT`/`@DELETE`/`@PATCH` with a class-level and method-level `@Path` (Java/Kotlin, framework `jaxrs`); ASP.NET Core minimal APIs `app.MapGet`/`MapPost`/`MapPut`/`MapDelete`/`MapPatch`/`Map`, with `MapGroup` prefixes assigned to a variable or chained (`app.MapGroup("/api").MapGet("/ping", ...)`), also through calls that add no prefix such as `.WithTags(...)`, `.RequireAuthorization()` or `app.NewVersionedApi().MapGroup(...)`; a route on a chain that cannot be followed to a name, such as `GetGroup().MapGet(...)`, is unresolved (C#, framework `aspnet`, in files such as `Program.cs`; a plain `x.Map(...)` whose first argument is not a string counts only on `app`, a built `WebApplication`, a group or a parameter typed `IEndpointRouteBuilder`/`RouteGroupBuilder`, so AutoMapper's `_mapper.Map(dto, user)` is not a route); and attribute-routed ASP.NET Core controllers, `[Route("api/[controller]")]` on the class with `[HttpGet]`/`[HttpPost("{id}")]`/... (and a method `[Route]`) on the actions (C#, framework `aspnet`, in `*Controller.cs`). Every class-level `[Route]` gives its own set of routes, an action with only `[Route]` is listed as `ANY`, `[action]` drops the `Async` suffix as ASP.NET Core does, and a nested class inside a controller keeps the controller's route. A route whose handler name cannot be read is kept with function `unknown`. Only route-like file names are scanned.

Spring, JAX-RS and ASP.NET Core paths always start with `/` (`@Path("owners")` is listed as `/owners`); Django paths are kept as written in `urls.py` (`users/<int:id>/`). When a path is not a plain string literal, such as `@GetMapping(ApiPaths.OWNER_BY_ID)`, `BASE + "/x"`, `[HttpGet(ApiRoutes.Get)]`, `app.MapGet(ApiRoutes.Items, List)` or `app.MapGroup(ApiRoutes.Base)`, the expression is kept in braces (`/api/{ApiPaths.OWNER_BY_ID}`, `/api/{BASE}/x`) and the entry has `"unresolved": true`; so do Spring `${...}` property placeholders and Kotlin `$name` string templates, which are filled in at run time, every route mapped on a group whose path is unresolved, routes mapped on a `RouteGroupBuilder` parameter (`this RouteGroupBuilder group`; its prefix is set by the caller, listed as `/{group}/...`), the actions of a conventionally routed MVC controller with no `[Route]` on the class or the action (listed as `/Products/Edit`, since `MapControllerRoute` decides the real path; public methods count as actions unless static, `override`, `Dispose`, constructors or `[NonAction]`, and a class with no base class counts as a controller only in a file that uses ASP.NET Core MVC, through `using Microsoft.AspNetCore.Mvc` or an MVC attribute), and the relative routes of a controller without its own `[Route]` that derives from a base class other than `ControllerBase`/`Controller` and not declared in the same file (that base class may carry the route). Routes in interfaces annotated `@FeignClient`, `@RegisterRestClient` or `@HttpExchange` are calls to another service, not routes this service serves, and are not listed. C# strings, character literals and comments are read in one pass, so `"*/*"`, `"https://..."` or `'}'` inside a method do not end a class early, and attribute arguments may span several lines. Such an entry is not the real route, and cross-service `CALLS_API` linking skips it.

Returns `{endpoints, count, repo}`; `{endpoints: [], count: 0}` when no registry exists for the target repo. When the service has source files in a server language with no scanner (Ruby, PHP, Rust, Scala, Elixir, ...; not C, C++, Lua, Perl or Dart, which are rarely HTTP servers), the response adds `unsupported_languages`, for example `["Ruby"]`: a `count` of 0 then means "not scanned", not "no endpoints". Re-run `cognirepo index-repo` to fill it in for a registry written before this field existed.

**Input:**
```json
{ "repo_path": "/projects/bank-service" }
```
**Output:**
```json
{ "endpoints": [{"method": "POST", "path_pattern": "/api/transfer", "function": "handleTransfer", "file": "src/main/java/TransferController.java", "line": 24, "framework": "spring"}], "count": 1, "repo": "bank-service" }
```

---

## architecture_overview

**Signature:** `architecture_overview(scope: str = "root", repo_path: str = None) → str`

**When:** Call for a human-readable summary of the repo, a directory, or a specific file. Returns pre-computed summaries from `summaries.json` — fast, no embedding needed. Run `cognirepo summarize` first to populate.

scope: `"root"` for full repo summary, a directory path like `"tools"`, or a file path like `"retrieval/hybrid.py"`.

**Input:**
```json
{"scope": "root"}
```
**Output:**
```
Repository: cognirepo
  92 source files | 1240 symbols
  Top packages: tools, retrieval, memory, graph, indexer
  Key classes: HybridRetriever, ASTIndexer, KnowledgeGraph, BehaviourTracker
  Key functions: hybrid_retrieve, context_pack, lookup_symbol, store_memory
```

---

## org_search

**Signature:** `org_search(query: str, top_k: int = 5) → list`

**⚠ DEPRECATED** — use `org_wide_search` instead. Text-match fallback search across org repos. Only call when `org_wide_search` returns empty results or the index is sparse; it has narrower coverage, so never use it as the primary cross-repo search. Returns a list of results annotated with the source repository.

**Input:**
```json
{"query": "authentication flow"}
```
**Output:**
```json
[
  {
    "text": "...",
    "importance": 0.72,
    "source": "memory",
    "behaviour_score": 0.0,
    "source_repo": "auth-service",
    "repo_path": "/projects/auth-service"
  }
]
```

## `repo_path` Allowed-Roots Policy

Every MCP tool that accepts `repo_path` (and `link_repos` for `src_repo` / `dst_repo`) validates the target path after resolving symlinks (`os.path.realpath`) before reading or writing any store. A path is allowed only if it is:

- the server's own project directory (or a subdirectory inside it), or
- a repository registered in `~/.cognirepo/repos.json` (or a subdirectory inside it).

Nonexistent paths, `../../` traversals, symlinks pointing outside allowed roots, and unregistered directories are refused with the shared error shape:

```json
{
  "error": "...",
  "code": "invalid_repo_path",
  "repo_path": "...",
  "hint": "Run 'cognirepo init' in that repository to register it in ~/.cognirepo/repos.json."
}
```
