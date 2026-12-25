# Changelog

All notable changes to CogniRepo are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
Versioning: [Semantic Versioning](https://semver.org/)

---

## [Unreleased]

_On `main`, not yet published: `pip install cognirepo` still gives 2.5.0._

**Thanks to everyone whose work is in this list:** @abedinm, @Anshusagar, @Boulea7, @cangen185-sudo, @chiraag-ps, @Crazy-ChenMiLin, @dongheun89, @flaviomartil, @Furox-Art, @GabrielVarao, @gouravroy27, @guestgituser67, @hedigrrr1, @janya-mahesh, @jeanluyac-sketch, @keerthana911-netizen, @Koushal55, @mir-ashiq, @Mugunth007, @Not-Ethan, @radouane-tamouss, @rdxrahul12, @snehaapratap, @syed7-crypto, @varuns2903, @victorvlr, @vuloc080611.

### Security
- **`cognirepo keys prune` removes keychain entries left by deleted projects (#560).** With `storage.encrypt: true` each project's key stays in the OS keychain after the project is deleted, and nothing recorded which store owned it. `get_or_create_key` now records the store that uses each key in `~/.cognirepo/key_owners.json` (0600; ids and paths only). `cognirepo keys prune` lists the keys whose every recorded store is gone (dry run), and `--delete` removes them after a confirmation (`--yes` for scripts). Shared keys, keys of a store that still exists and the `project_id` of any repo in `repos.json` are never removed. Keys made before owners were recorded are listed as `unknown` where the keyring can list entries (Secret Service) and are removed only when named with `--id`. A store that is only unreachable (unplugged drive, unmounted share, unreadable or empty parent folder, empty project folder, or a project folder that was a mount point when recorded) is listed as `unreachable` and is never removed by `--delete`; a store counts as gone only when the folder that should hold it can be read and is not empty. A mistyped `--id` is reported as `not found` (exit 1), and `--delete` with no terminal and no `--yes`, or `--id` with a keychain that cannot be read, exits 1 with a message instead of a traceback. Tests use an in-memory keyring. See `docs/CLI_REFERENCE.md#cognirepo-keys`.
- **`graph/behaviour.json` is now encrypted when `storage.encrypt` is on (#353).** It was previously written in plaintext despite the setting. Existing files are encrypted on the next save, so scripts that read the file directly will stop working.
- **MCP tools now enforce an allowed-roots policy for `repo_path` (#361).** **Behaviour change:** passing a `repo_path` (or `src_repo`/`dst_repo` in `link_repos`) that does not resolve via `os.path.realpath` into the server's own project directory or a repository registered in `~/.cognirepo/repos.json` is refused before any store read or write with one shared error shape (`code: "invalid_repo_path"` and a hint to run `cognirepo init`). Nonexistent paths, `../../` escapes, outside symlinks, and unregistered directories no longer return empty results or fall back to the server's store. Thanks @flaviomartil.
- **The optional `gpu` extra now pins `sentence-transformers==5.6.0`** (was 5.3.0) for CVE-2026-68770, where loading a model from a local path ran its custom Python even with `trust_remote_code=False`. Default installs are unaffected: CogniRepo embeds with fastembed/ONNX and never imports `sentence-transformers`.
- **`filelock>=4.3.0` is now required (#365).** `requirements.txt` already pinned a fixed version, but `pyproject.toml` still allowed `filelock>=3.12`, so an existing environment could keep a release with known advisories when CogniRepo was installed into it. `pip install` now upgrades it. `SECURITY.md` explains why `COGNIREPO_RUN_DIR` must not be a shared directory.

### Fixed
- **`dependency_graph` follows Python import statements instead of guessing from call names (#555).** `imports` and `imported_by` listed any file that defined a function with the same name as a call, and missed imports without a matching call. For Python they now read the import edges in the graph. Those edges also resolve relative imports from the importing package (also when the indexed directory is itself a package), find packages under `src/`, survive incremental re-indexing (`--files`, `--changed-only`, the watcher), are added when an imported file is created after its importer, and are dropped when the import is deleted. Without a usable graph (`--no-graph`, missing or unreadable) a Python module returns an `error` with a `hint` instead of empty lists. Other languages are unchanged. Run `cognirepo index-repo .` once to rebuild the edges.
- `encrypt-stores` now encrypts and decrypts the graph, graph journal, episodic log, semantic metadata and behaviour files, the prune archive and the org graph too, and ciphertext is read with the keychain key even after `storage.encrypt` is turned off (COG-98).
- A repo that cannot decrypt the shared org graph no longer deletes or overwrites it.
- **C++ indexing now finds `struct` and `enum` (#519) and `using` / `typedef` aliases (#549).** Run `cognirepo index-repo .` to pick up the new symbols in an existing C++ index.
- **`semantic_search_code` validates its input (#466).** **Behaviour change:** an empty query, a `top_k` below 1 or a `language` that is not indexed now returns an error, and a `top_k` above the cap is clamped and the response says so.
- **`cognirepo init` adds `.env` to `.gitignore` (#458)** and keeps the file's line endings.
- **Symbol hits from `lookup_symbol` and `context_pack` now count, and hot symbol lists hold only code (#577).** Hits from another repository read with `repo_path` are not counted in this one.
- **`context_pack` answers `no_confident_match` to nonsense queries that only matched docs (#561).** On an index built with `--no-embed`, a code query no longer returns unrelated doc snippets: stored memories and episodic events that match are still returned, with a hint to re-index.
- **A newly stored memory is found even when the Chroma (HNSW) search misses it, and a relevant one ranks first, whatever `source` it was stored with.** Memories stored in Chroma with a custom `source` before this release are ranked first when the search finds them, but are not searched for separately.
- Concurrent writers no longer drop each other's error patterns.
- `index-repo --changed-only` / `--files` skip the same dependency folders as a full index.
- **`update-directives` and `init` no longer overwrite your own text in `.claude/CLAUDE.md`, `.gemini/COGNIREPO.md` or `.github/copilot-instructions.md`.** **Behaviour change:** CogniRepo rewrites only its marked block.
- The watcher no longer subscribes to file opens and reads.
- **The file watcher no longer indexes gitignored files and dependency folders (#449).** Creating or editing a supported file under a gitignored path (a wheel's `build/lib/`, a virtualenv, `node_modules/`) used to index it, filling the index with copies and dependency code (38% of one repo's index) and putting `build/lib/...` duplicates into `context_pack`. The watcher now indexes only what `index-repo` would: paths git ignores are dropped with one `git check-ignore` call per batch (tracked files stay, even inside an ignored folder), and the same skip dirs apply (`node_modules/`, `venv/`, ... in a git repo; the full list without git, as before). A file that was indexed and is now ignored (moved into `build/`, newly listed in `.gitignore` or `.git/info/exclude`, or ignored while no watcher was running) is removed like a deleted file. Paths inside a submodule are checked against the submodule's own ignore rules instead of failing the batch. A new file that git does not ignore is still indexed before you `git add` it.
- `who_calls` keeps showing existing callers when incremental indexing or the watcher adds a call to an unchanged function.
- **A `.cognirepo/` copied from another repository is reported instead of silently serving that repository's files (#558).** `lookup-symbol` used to answer with files that do not exist in the current repo. It now prints a warning on stderr naming the directory the store was indexed in and `cognirepo index-repo .`, and `doctor` reports the same warning (exit `1`). The store counts as copied only when the indexed directory differs *and* most indexed files (up to 50 checked) are missing here, so a moved repo, or one indexed with `index-repo <subdir>` (also after a move), does not warn. Every full index on such a store (`index-repo`, and the re-index run by `cognirepo init` or `setup`) first removes the other repository's code graph (file, function, class and endpoint nodes), which a fresh index would otherwise keep, so `who_calls` and `subgraph` stop naming its files; memories and learnings copied with the store are kept, and the message says so. The same step deletes the copied store's Tier 2 queue (`index/pending_tier2.json`), whose absolute paths would otherwise index the other repository's files into this store. It runs only after the graph journal's writer lease is held, so a second `index-repo` refused with `JournalBusy` changes nothing. When no journal records the removal (journal off, for example with `--no-graph`), the graph is saved at once. A store chosen with `COGNIREPO_DIR` is never reported as copied, since it may live outside the repository, and nothing is dropped when the old index already names the directory being indexed.
- **`cognirepo prune --aggressive` now prunes more than the default (COG-60).** The aggressive threshold was 0.05, below the default 0.15, so `--aggressive` removed *fewer* memories than a plain prune. It is now 0.30, so aggressive pruning removes everything the default removes and more. **Behaviour change:** memories scoring between 0.15 and 0.30 that `--aggressive` used to keep are now pruned — run `cognirepo prune --aggressive --dry-run` first to preview, or add `--archive` to keep a copy of what is removed.
- **Usage now affects ranking of code symbols (#383).** Hits were recorded under labels (`ast`, `memory`) or bare names while the scorer looked them up by `file::name`, so the behaviour score was not applied. `retrieve()` and the MCP `semantic_search_code` recorder now share one file-qualified key. **Behaviour change:** a symbol with recorded hits gets a non-negative boost on top of its previous score (30-day half-life decay unchanged), so its `final_score` rises; candidates without hits keep exactly their previous score, so `COGNIREPO_MIN_CONFIDENCE` / `COGNIREPO_MIN_RETRIEVAL_SCORE` need no retuning.
- Java constructors (including record compact constructors) are now indexed as `Type.constructor` FUNCTION symbols, attributing calls made inside them in `who_calls` (#520).
- C++ symbol indexing now recovers the real class and function names when annotation macros appear before a class name (e.g. `class LOCKABLE Mutex`) or after a parameter list (e.g. `void Lock() EXCLUSIVE_LOCK_FUNCTION()`) without breaking ordinary all-caps class or function names (#548).
- **Docs no longer say `cognirepo ask` answers how-to questions about CogniRepo (#559).** `ask "how do I install cognirepo"` prints "No local answer", but `docs/CLI_REFERENCE.md`, the README's `ask` table and `docs/CLI.md` listed the embedded docs index as an answer source. They now say `ask` does not answer such questions and point to the README and CLI reference instead.
- **`get_service_endpoints` finds gorilla/mux routes and no longer reports `Header.Get` as one (#551).** The Go scanner now matches `HandleFunc` as well as `Handle`, reads a `prefix+"/path"` argument as `/path`, takes the verbs from a chained `.Methods(http.MethodPost, "GET")` (one endpoint per verb, `ANY` without it; `Handle` routes were reported as `HANDLE`), and only accepts paths that start with `/`, so `r.Header.Get("referer")` and `Query().Get("page")` are no longer routes. Go 1.22 `net/http` patterns such as `mux.HandleFunc("POST /cart", h)` take the verb from the literal. The handler is now read from the call's arguments instead of the last word on the line: the last argument for gin/chi (so middleware such as `AuthRequired()` is skipped), the argument after the path for `Handle`/`HandleFunc` and for echo files (echo takes `GET(path, handler, middleware...)`; files importing `labstack/echo` now report framework `echo`), with wrappers like `http.HandlerFunc(foo)`, `http.StripPrefix` and middleware around a handler call unwrapped to `foo`, handler factories such as `listUsers(db)` named `listUsers` instead of their dependency, and `unknown` for inline `func` literals.
- Python indexing now links `from package import submodule` to local submodules so related files share a delegation group (#562).
- **`store-memory` and `retrieve-memory` reject empty or whitespace-only text (#535).** **Behaviour change:** `cognirepo store-memory ""` used to save an empty memory and `retrieve-memory ""` returned unrelated results, both exiting 0. Both now exit 2 with the exact command to run, and nothing is written. `index-repo`, `repos add` and `encrypt-stores` errors now also name the next command to run.
- **`index-repo --changed-only` indexes committed changes, not just the working tree (#453).** Right after `git commit` the working tree is clean, so `git diff --name-only HEAD` listed nothing and the committed files were never indexed — `lookup_symbol` kept answering "not found" even though `--help` calls the flag ideal for post-commit hooks. It now also diffs against the commit recorded by the last successful index (`index/last_indexed.json`'s `commit_sha`, falling back to `index/manifest.json`'s `git_commit` for stores without one; failed incremental runs do not advance the record) and indexes every file those commits touched, deletions and both sides of renames included. With no source-file changes in the working tree and no usable recorded commit (never indexed, or the recorded commit no longer resolves or is not an ancestor of `HEAD` after a rebase) it falls back to the last commit, `HEAD~1..HEAD` (or the root commit's files). A clean tree already at the recorded commit indexes nothing, and paths are relative to the indexed directory so `index-repo <subdir> --changed-only` works inside a larger git repo too. The help text and CLI reference describe this exactly.
- **Warn when a previously populated ChromaDB semantic store is missing or recreated empty (#485).** `ChromaDBAdapter` now records a sibling `.chroma_had_memories` marker on vector writes and when opening an already-populated store, clears the marker if intentional deletes (`remove()` / `delete_entries()`) empty the collection, and warns on every open while the store remains empty. `cognirepo doctor` warns both when the Chroma directory is missing and when it is empty after prior memories existed, and the MCP `retrieve_memory` tool surfaces the warning when returning empty results for an affected store.
- Rust calls such as `Self::g()`, `Foo::bar()` and `a::b::c()` now appear in `who_calls` under the final function name (#516).
- `cognirepo benchmark` now reads source files and selects golden queries from the repository named by `COGNIREPO_DIR=/path/to/repo/.cognirepo`. Other explicit store names trigger a warning on stderr (#536).
- JavaScript and TypeScript class fields initialized with arrows or function expressions now appear in symbol lookup and the call graph under names like `Button.onClick` (#521).
- **`search_docs` now ranks text matches by relevance across `.md`, `.rst`, and `.txt` docs without letting one file monopolize `top_k` (#482).** **Behaviour change:** text fallback matches now include `.rst` and `.txt` documentation files (skipping generated directories such as `*.egg-info`, `.tox`, `.eggs`, `build`, `dist` and non-doc files such as `requirements*.txt` and `CMakeLists.txt`), deduplicate overlapping context windows, rank files by occurrence/heading count, and interleave snippets across ranked files.
- **Sensitive state is no longer world-readable (#352).** `~/.cognirepo/` and `ui/`, `~/.cognirepo/<repo>/last_context.json` (your last query and context), `orgs.json`, and a repo's `memory/episodic.json` and `memory/semantic_metadata.json` were created 0644 in 0755 directories. New ones are now 0600 in 0700 directories (`atomic_write` and its siblings take a `mode`). An existing install is tightened the next time each file is written, and `cognirepo doctor` warns about any that are still readable by other users and prints the `chmod` command. **Behaviour change:** other users on the machine can no longer list `~/.cognirepo/`; a global directory shared on purpose through `COGNIREPO_GLOBAL_DIR` needs its mode set back by hand.
- **`get_agent_bootstrap(repo_path=...)` and the other `repo_path` tools now use the repo you asked for, not the server's working directory (#473).** `child_services` was read for the server's current directory, and when the target repo's `config.json` had no `project_name` the repo name (and so the `~/.cognirepo/<repo>/last_context.json` handoff) fell back to the server's directory name. `child_services`, `get_last_context`, and the snapshots written by `context_pack`, `retrieve_memory`, `episodic_search` and `search_docs` now agree on the target repo, including when `repo_path` is a symlink.
- **MCP `tools/list` is back under its token budget (#382).** The 36 tool schemas cost about 7,070 cl100k tokens; they now cost 3,898 (the largest tool, `record_user_preference`, is 255), after the last description group (graph and services, #421) was trimmed and the long text moved to `docs/MCP_TOOLS.md`. `tests/test_mcp_token_budget.py` now fails when the total passes 4,000 or any tool passes 400 tokens (#415). The README figure is corrected from ~3,700 to ~3,900.
- **`cognirepo mcp-setup --global` is no longer silently ignored for `--target cursor` and `--target vscode` (#402).** `--target cursor --global` now also merges the server into `~/.cursor/mcp.json`, keeping the other servers in it (an unparseable file is left unchanged with a message). VS Code keeps user-level servers in a per-platform profile directory, so `--target vscode --global` now says it is not supported and writes only the project `.vscode/mcp.json`.
- Keep benchmark JSON stdout parseable and compare numeric metrics with the previous run before saving the current result (#459).
- **`cognirepo benchmark` measures token reduction on repos that are not Python (#400).** The raw-read baselines scanned only `*.py`, so on a Rust, JavaScript or TypeScript repo every query was skipped and the report said `token_reduction_pct: 0.0` with no warning. They now read every indexed language (extensions from `language_registry`) and skip the directories the indexer skips (`node_modules`, build output, ...). When no query can be measured, `token_reduction_pct` is `null` (`n/a` in the report) and a new `token_reduction_note` field says why; the grep timing baseline covers the same languages.
- **The behaviour hook now adds about 20 ms per prompt instead of 0.5-1 s on a large store (#384).** `behaviour_hook.py` imported the knowledge graph, loaded the whole `behaviour.json` and rewrote it on every prompt, so the cost grew with the store (about 580 ms with a 25 MB file). It now appends the prompt to `graph/behaviour_hook_queue.jsonl` and keeps the framing hint in a small `graph/behaviour_summary.json`; the next `BehaviourTracker` save folds the queue into `behaviour.json`, so `get_user_profile()` still sees every prompt. Both new files are 0600 and are encrypted when `storage.encrypt` is on (an encryption failure writes nothing instead of falling back to plaintext). A failing hook still never blocks the prompt.
- **`org link-repos` no longer overwrites an existing edge between the same two repos (#360).** The org graph held one edge per ordered pair, so a second kind replaced the first: `IMPORTS` then `CALLS_API` left only `CALLS_API`, and a `CALLS_API` link between a service and its parent erased their `CHILD_OF` link. Edges of different kinds now coexist, and `org graph --json`, `org_dependencies` and `find_symbol_path` list every kind. `org unlink-repos --type KIND` removes only that kind. An existing `~/.cognirepo/org_graph.pkl` loads unchanged and is rewritten in the new layout on the next save. `CHILD_OF` links lost to the old behaviour are not recovered, but each service's `parent` is still recorded, so `get_children` was never affected.
- **`subgraph` no longer lets builtin `CONCEPT` stubs consume `max_nodes` slots (#487).** Both the networkx and SQLite graph backends now exclude builtin `CONCEPT` stubs during BFS traversal rather than filtering them out after capping. Traversal no longer passes through builtin stubs, edges to builtin stubs are dropped, and querying a builtin start node still returns that start node in `nodes`.
- C++ call indexing now finds qualified and templated calls such as `N::g()`, `tmpl<int>()` and `a::b::c<T>()` (#518).
- Rust symbol lookup now finds traits, enums and unions alongside structs (#517).
- **A corrupt `.cognirepo/config.json` no longer crashes `store-memory` / `retrieve-memory` with a `UnicodeDecodeError` traceback (#498).** Readers on that path only caught `JSONDecodeError`, but bytes that are not valid UTF-8 raise `UnicodeDecodeError` first. `store-memory` now refuses to write while `config.json` exists but cannot be parsed, because the storage backend and encryption settings live there: it prints `cognirepo: nothing was written. <path> could not be read ...` on one line and exits 1. `retrieve-memory` keeps working with the default circuit breaker limit, retrieval weights and storage settings, and logs a warning that names the file. The hint says to repair or restore the file, and, if it has to be recreated with `cognirepo init`, to back it up first and keep its `project_id` and storage settings, since encrypted memories can only be read with the original `project_id`. The file is left untouched.
- **A missing embedding model offline now gives one line instead of a traceback (#500).** With no cached model and no network, `store-memory`, `retrieve-memory` and `benchmark` printed fastembed's long traceback with the model name only on its last line. They now print one line, `cognirepo: could not load the embedding model sentence-transformers/all-MiniLM-L6-v2 (<error type>: <first line of the error>). ...`, and exit 1. When the model is not in the cache the line says so and gives the fix (connect once, or set `FASTEMBED_CACHE_PATH`). When it is cached but fails to load (damaged or unreadable files, an onnxruntime error), the line says the cached copy could not be loaded instead of calling it a missing download. `lookup-symbol` and other commands that do not embed are unaffected.
- **`who_calls` reports ambiguous graph callers and name-only text matches separately (#463).** The `possible_callers` field keeps each match's reason. A coverage note prompts clients to review possible callers, and text matches within an indexed caller's range are omitted when that caller already appears in the result.
- **`graph-stats` no longer crashes when `ast_index.json` is unreadable (#499).** A file holding non-UTF-8 bytes raised a `UnicodeDecodeError` traceback. The graph counts and integrity report are still returned, the freshness fields are `null`, and a new `index_error` field (also logged as a warning) names the file and says to run `cognirepo index-repo .`. The file is not modified and no background reindex is started.
- **C# null-conditional calls (`a?.Foo()`) are indexed again with `tree-sitter-c-sharp` 0.25.** The new grammar changed how these parse, so fresh installs left them out of `who_calls`. Run `cognirepo index-repo .` again on C# projects indexed with it.
- **`cognirepo watch --path <path>` now uses the target repository's store and validates the path (#443).** Running the status, ensure-running, or foreground watcher command from another directory now resolves the target before the init guard, preserves relative `COGNIREPO_DIR` values against the caller's directory, and rejects a missing or non-directory path with exit 1.
- **`architecture_overview` treats a blank scope as `root` (#442).** Agents passing `""` or whitespace for the optional scope got "No summary found for scope: " instead of the repository overview. The scope is now stripped and defaults to `root` when empty; directory, file and unknown scopes are unchanged.
- **Cap stored query and vocabulary term lengths in `behaviour.json` (#303).** `BehaviourTracker.record_query()` now truncates recorded query text to `behaviour.max_query_text` and vocabulary terms to 40 characters, and `prune()` trims any pre-existing oversized `terminology` keys (merging colliding prefixes by summing counts) and `query_patterns` entries on load/save.
- **`cognirepo index-repo <path>` no longer overwrites the current repo's index.** Run from inside another repo, it wrote the target's files into that repo's `.cognirepo/`, replacing its index, and left the target without one. It now behaves like `cd <path> && cognirepo index-repo .`. **Behaviour change:** `<path>` must have been initialised, so indexing an uninitialised directory (including a subdirectory of your repo) now stops with a message instead of replacing the current index.
- **`lookup_symbol` accepts `Class.method` and a name with spaces around it (#399).** `cognirepo lookup-symbol Flask.make_response` and `' make_response '` reported no definition although `make_response` was indexed. The name is now stripped, and a dotted name with no entry of its own is looked up by its last segment and kept only where that class encloses the definition, so an unknown class still gets the hint and never another class's method.
- **`list_org_context` and the other org tools see a parent's services again (#401).** `OrgGraph.get_children` followed the child→parent edge, so a parent repo reported no `child_repos` and each service saw the parent as its only sibling. It now follows the parent→child edge; a service lists the other services under the same parent, and the parent lists all of them. A service that is also linked to its parent by another edge (`CALLS_API`, `IMPORTS`, `DISCOVERED`) stays in the list. The stored graph is unchanged, so existing `org_graph.pkl` files need no migration.
- **`subgraph` returns the same nodes on every run when its result is truncated (#404).** `KnowledgeGraph.subgraph_around` built its node and edge lists by iterating the `visited` set, whose order follows string hashing and changes with `PYTHONHASHSEED`, and the `subgraph` MCP tool trims those lists from the end to fit its response, so a different half of the neighbourhood survived each run. Nodes now come back in breadth-first order (start node first, then depth 1, then depth 2), and edges are ordered by the breadth-first position of their endpoints before `max_edges` is applied, so trimming always drops the farthest nodes and edges first and keeps the start node's own edges.
- **A truncated `subgraph` keeps the same nodes on the networkx and SQLite graph backends (#467).** Each backend expanded breadth-first in its own iteration order, so after `cognirepo graph migrate --to sqlite` the same query could keep a different node set (4 of 5 flask entities differed at depth 2). Both now share `data/graph/graph_utils.py::bounded_subgraph_bfs`, which ranks candidates within each hop by descending total degree (highest degree first), then node id before applying `max_nodes` — so a cap keeps the most connected neighbours rather than low-degree leaves and test functions — and orders edges by how close their endpoints are to the start node before `max_edges` — nearest endpoint first, direction-agnostic, so the start node's own edges survive trimming whichever way they point (#404). The node cap is now checked before a node is added, so `max_nodes` is honoured exactly (`max_nodes=1` returns only the start node; the old check ran after the add and returned start plus one neighbour), and reaching the cap exactly on the last reachable node no longer reports `truncated` when nothing was dropped. `tests/test_graph_backends.py` runs the same truncated query on both backends for the node list (including which nodes survive a cap and their order), the trimmed edge list, and hub pruning, and the node ordering remains breadth-first, with descending-degree order within each hop, so trimming from the end still drops the farthest nodes first (#404).
- **The `lookup_symbol` MCP tool no longer answers a miss with a bare `[]` (#366).** The CLI already said to run `cognirepo index-repo .`, but agents got an empty list that reads as "this symbol does not exist". A miss now returns `[{"hint": ...}]` with that command (callers should treat an entry without `file` as not found). Both the CLI and MCP hint now also say to `git add` a new file first: `index-repo` reads `git ls-files`, so the old advice did not work for an untracked file. The unsupported-language note (#313) is part of the same hint, and now also appears when `repo_path` is omitted; before, it only worked when `repo_path` was passed. A never-indexed repository is reported as an empty index rather than as a missing symbol, symbols are now found in an index built with `--no-graph`, a miss counts as 0 results in session history, and a miss with `repo_path` no longer binds the server's graph to that repository (which left `who_calls` answering from the wrong one).
- `cognirepo doctor --release-check` now scans tracked Markdown files in source checkouts and skips historical documentation (#350).
- **Respect `--scope` in `cognirepo summarize --embed-only` and reject missing scopes (#368).** `summarize --embed-only --scope <dir>` now filters file summaries to `<dir>` instead of embedding every entry in `summaries.json`, scope prefix normalization (`_normalize_scope_prefix`) is shared across summarization and embedding, and passing a nonexistent `--scope` (or one with no matching summaries on `--embed-only`) prints an error and exits with code 1.
- The post-commit hook now applies the 1000-changed-file full-reindex threshold like the other hooks, instead of passing every changed file to `index-repo --files` (#349).
- `cognirepo insights --since` and the `generate_insights` MCP tool reject invalid windows such as `bogus`, `0d`, and `-5d`, and point at the accepted `90d` / `YYYY-MM-DD` forms (#369).
- **Race condition in org registry (orgs.json).** Concurrent `cognirepo org link` commands no longer lose registrations (#359). The org registry (`orgs.json`) now uses the re-entrant lock from `core/config/lock.py` for all mutating operations (create_org, link_repo_to_org, unlink_repo_from_org, create_project, link_repo_to_project, unlink_repo_from_project, purge_stale_repos). The one-time ID backfill migration is also protected by the lock.
- **`cognirepo delete` no longer loses concurrent org-registry updates (#359).** `delete --org`, `delete --project-name` and the no-args unlink now remove their entries through locked helpers (`delete_org`, `delete_project`, `unlink_repo_from_all_orgs`) instead of reading and saving `orgs.json` unlocked. `delete --project-name` is scoped to the org shown in the confirmation prompt, so a project that moved to another org between the prompt and the delete is never removed from the wrong org. Confirmation prompts and `rmtree` still run outside the lock; the registry entry is removed first and each folder delete failure is ignored as before.
- `cognirepo export-spec` now reads the in-memory `@mcp.tool()` registry and writes `openai_tools.json` and `cursor_mcp_config.json` to `./adapters/` in the current working directory rather than mutating the installed package directory (#304).
- **A clean `pip install cognirepo` has the default vector backend (#305).** `init` writes `storage.vector_backend: "chroma"` and the factory defaults to it, but `chromadb` was pinned only in `requirements.txt` (which the wheel does not install), so on a fresh venv or pipx install `doctor` reported "✗ ChromaDB (semantic text) — No module named chromadb" and exited 2, and a new store silently fell back to faiss. `chromadb==1.5.9` is now in `[project].dependencies`. Guards: `tests/test_post_release.py` checks it is declared and matches `requirements.txt`; the new `wheel-smoke` CI job (and `scripts/check_wheel.sh`, which used to swallow `doctor`'s output with `| head || true`) installs the built wheel in an empty venv, runs `init`, `store-memory` and `doctor`, and fails on a missing module or a ChromaDB failure. **`doctor` now exits 0 on a clean install.** A missing agent MCP config (`AI tools`) is informational (`○`, not an error that made it exit 2), and missing tree-sitter grammars produce one warning naming only the languages this repo actually has files in (with `pip install 'cognirepo[languages]'`) instead of eleven ✗ lines that never counted toward the exit code; a Python-only repo gets none. The CI smoke requires exit 0.
- **`SqliteGraph`'s idle-commit timer publishes `graph.delta` / `graph.seq` into the graph's own store (#342).** `_idle_commit()` runs on a `threading.Timer` thread, which inherits no `_repo_ctx()`, and `_publish_deltas()` resolved the target store with `get_cognirepo_dir()` at commit time, so a delayed commit on a graph opened for one repo (e.g. through `CrossRepoRouter`) wrote its event and bumped `graph.seq` in whatever store the process default pointed at. `KnowledgeGraph._delta_store()` now names the store (and its `cognirepo.lock`); `SqliteGraph` overrides it with the store its database lives in. The pickle graph writes synchronously into the current context's store, so it is unchanged. In the test suite `isolated_cognirepo` now closes any `SqliteGraph` a test left open, so a 5 s timer can no longer fire during a later test in the same xdist worker and add a stray `graph.delta` to its `events.jsonl`.
- **Read commands no longer rename a corrupt `graph.pkl` or `graph.sqlite` (#307, regression of #135).** `lookup-symbol`, `who-calls`, `subgraph` and `graph-stats` (and the MCP tools behind them) moved an unreadable `graph.pkl` to `graph.pkl.corrupt-<ts>` from inside `KnowledgeGraph._load_base()` (and `SqliteGraph._open()` did the same for `graph.sqlite`), whoever was calling. A reader that raced a writer's swap could therefore move a healthy graph, and on a truncated one the next command found no graph at all. Both backends now retry briefly, warn and serve an empty in-memory graph without touching the file, like the episodic, learning, vector and AST stores. Only a writer (`save()`, or `begin_journal()` on SQLite) quarantines under the store lock — after re-checking the file, rebasing/re-opening if it healed, quarantining it (bytes kept) only if it stayed unreadable and unchanged, and otherwise raising instead of overwriting it with an empty graph. Encrypted-but-undecryptable graphs are unchanged (locked, never moved).
- `cognirepo init` with a read-only `HOME` (or any other unwritable path) exits 1 with a message naming the path instead of a traceback (#332).
- `cognirepo index-progress` prints plain snapshots when stdout is redirected, `NO_COLOR` is set, or `TERM=dumb` (#335).
- **`index-repo` indexes files with non-ASCII and spaced names (#299).** `git ls-files` and `git diff --name-only` were called without `-z`, so with the default `core.quotepath` a tracked `ファイル.py` or `emoji🙂.py` was listed as an octal-escaped quoted string and silently skipped. Full indexing and `--changed-only` now use `-z` (NUL-separated paths), matching the watcher.
- `lookup-symbol` finds C++ free functions and methods with a return type after indexing and reports the line where the name is defined (#309).
- **`cognirepo metrics` refuses to start without its dependency instead of serving 501 (#311).** `prometheus-client` was listed only in the `dev` extra, so a plain install started the server, logged a listening line, bound the port and answered `501 Not Implemented` on every scrape — nothing in the startup output or the exit code said anything was wrong, and a scrape-based check saw a live endpoint. There is now a `metrics` extra (`pip install 'cognirepo[metrics]'`); without it the command prints that install line and exits 1 without binding the port. With the extra, the endpoint is unchanged. `docs/CLI_REFERENCE.md` and `docs/USAGE.md` name the extra (the USAGE section still described `server/metrics.py`, a dev-only dependency and no HTTP endpoint at all).
- **Setup reports consecutive step numbers on small repositories (#279).** The indexer suggests installing `cognirepo[languages]` only for skipped extensions with a known grammar.
- **`cognirepo ask` is local-only by design, and now says so (#269, #275).** It was documented as routing a query through a model (README, CLI reference, the setup wizard) while the code only ever used the local resolver; the one path that called a model was a piped-stdin branch that could not be reached, and it is removed with its session helpers. CogniRepo gives the AI agent you already use context; it does not call a model itself. An answer exits 0. A question the index cannot answer now exits 1 with the reason and the MCP tools to use on stderr (it printed a hint to install model providers and exited 0 either way), and no question is a usage error (exit 2). `--verbose` no longer prints a model id, and `sessions` no longer says `ask` starts a session (the MCP server records them).
- **`setup` and `doctor` no longer talk about model keys (follow-up to #269).** `cognirepo ask` is local-only, but `doctor` still warned "Model API keys — none configured (cognirepo ask will not work)" (a warning, so a healthy install with no key counted one more and could exit 1), the setup wizard offered each installed agent CLI as a "routing backend" ("they can answer `cognirepo ask`"), `setup` hinted at and offered `models refresh` whenever a key was set, and three places said `summarize` needs an API key or an LLM. `summarize` is built from the AST index (no LLM, no key). All of that is removed. `doctor` also stops running `--version` on every agent CLI and reading cached model lists, which nothing uses. Nothing is lost: agent CLIs enabled earlier stay in `~/.cognirepo/provider_status.json`, and `cognirepo agents` still works (deprecated).
- **`cognirepo prime` no longer calls a new, empty repo's knowledge graph "likely corrupted" (#278).** On a repo with nothing indexed the graph file legitimately has 0 nodes (`doctor` reports it as healthy), but the session brief said "Knowledge graph file exists but loaded empty (likely corrupted) ... Run: cognirepo index-repo . to rebuild." The graph line now appears only when symbols are indexed and the graph has no nodes; an empty repo gets just "No symbols indexed". A graph file that cannot be read gets its own warning on load (it is quarantined later, by a writer), so it never depended on this line.
- **"graph.pkl is encrypted and could not be decrypted ... Install keyring + cryptography" no longer blames the wrong thing (#283).** With `storage.encrypt: true` and `keyring` + `cryptography` installed but no reachable keyring backend, saving was refused with that text even when `graph.pkl` was plain. The graph now remembers why it locked and every message says the real cause: packages missing, no usable keyring backend (naming it, and how to get one), keychain locked, a key that does not decrypt the file, or `storage.encrypt` switched off over encrypted files. Saving without a reachable key now raises that message too (it used to be keyring's raw text). The `null` keyring backend no longer hands out a different throw-away key on every call: data encrypted under it could never be read again. `docs/CONFIGURATION.md` no longer lists `COGNIREPO_ENCRYPT_KEY`, which was never implemented; the key is read only from the OS keychain.
- **Ctrl-C in the setup wizard cancels instead of taking the prompt's default (#276).** It answered the prompt with its default, so at "Proceed with this configuration?" (default yes) it confirmed the setup: 16 presses and no typed answer ended with exit 0 and `.cognirepo/`, `.mcp.json`, `.claude/` and `.env` written. Ctrl-C at any wizard prompt now prints `Setup cancelled. Nothing was changed in this repo.` and exits 130 with nothing written; a closed stdin (EOF) still takes the default, and `cognirepo init` no longer falls back to default answers after a Ctrl-C. **Behaviour change:** a command stopped with Ctrl-C now exits 130 instead of 0 (an interrupted `index-repo` used to report success to `&&` chains and CI); `watch`, the daemon and the metrics server handle Ctrl-C themselves and are unchanged.
- **Re-running `cognirepo setup` (or `cognirepo init`) no longer silently lowers saved settings (#280).** Pressing Enter at every prompt on a configured repo set `storage.encrypt` true to false, `vector_backend` faiss to chroma and `autosave_context` false to true, and `cognirepo init --non-interactive` did the same with no prompt at all (and cleared the organisation, leaving the project behind). The wizard now offers the repo's saved values as its defaults (including organisation and project), and `init_project` changes only a setting that is passed, so a re-run is idempotent as documented; an explicit answer still changes it, except that lowering `storage.encrypt` now asks a separate confirmation (default No), as the files on disk stay encrypted and unreadable otherwise. Also fixed: the wizard's behaviour-profiling answer was discarded on a re-run.
- **A Gemini, OpenAI or Grok key no longer gets an Anthropic model id (#270).** With the default from `cognirepo setup` (`"model": {"provider": "auto", "model": "auto"}`), `auto` filled every tier with a Claude model whatever provider the key belonged to, so Gemini and OpenAI answered 404 until `cognirepo models refresh` had run. Each tier now takes the resolved provider's own default; Anthropic is unchanged. `auto` also recognises `GOOGLE_API_KEY` and, after the others, `GROK_API_KEY`.
- **Token-limited OpenAI-compatible replies are reported as incomplete (#284).** Non-streaming routes preserve any partial text and token usage so clients can distinguish a cutoff from a successful reply.
- `cognirepo doctor` no longer counts empty AST indexes or missing summaries as errors. Warnings-only reports exit 1; real failures still exit 2 (#277).
- **`cognirepo setup` no longer pays for agent-CLI detection twice (#89, manual case P-14 / A2).** With `gemini` (a node CLI whose
  `--version` takes ~1.4 s) installed, `setup` ran detection once for the wizard offer and again for the doctor line, adding
  2.6-3.7 s over a machine with no agent CLIs (expected: about 1 s). Probe results are now shared for 60 s
  (`provider_status._probe_version_cached`, keyed on path + mtime + size so an upgraded binary is re-probed at once, and
  in-flight probes are shared), detection starts in the background when the wizard opens (`prefetch_cli_agents`), and the
  wizard no longer waits for detection when stdin is not a terminal (nothing can be enabled there anyway). Measured on flask
  (`setup --no-index`, gemini installed): the gap fell from 2.6-3.7 s to about 1.0 s, which is the floor set by `gemini --version`
  itself (1.4 s); on a tiny repo it is within noise. An interactive terminal still gets the offer.
- **Indexing no longer needs ~5 GB (#98, #105).** `cognirepo init` / `index-repo` embedded all symbols with fastembed's
  default batch of 256, which pads every text to the longest in the batch and peaked at 5.5-5.7 GB on a 10k-symbol repo
  (reproduced; it is the kernel OOM-kill from #98) and ran at ~76 vectors/s. Bulk embedding now goes through
  `embed_many()`: batches of 16 (`embedding.batch_size` / `COGNIREPO_EMBED_BATCH`), shortest first, results in input
  order, circuit breaker checked before every batch. The same `init` on the celery fixture now peaks at 713 MB and takes
  78 s. Also used by `prune`, `docs_index` and the doc ingester. New `scripts/measure_embed_memory.py` and a real-model
  memory regression test. RCA: `docs/rca/COGNIREPO-98-oom-memory-growth.md` §7.
- `retrieve-memory` reports a CLI usage error when `--top-k` is zero or negative (#334).
- `context_pack` reports a tool error when `max_tokens` is zero or negative (#333).
- **The PR welcome bot posts again.** GitHub now blocks `pull_request_target` by default in public repositories, so every `pr-welcome.yml` run since it was added ended in `startup_failure` and no PR was acknowledged. The workflow is now a sweep (`scripts/community_triage.py pr`) that runs when CI starts or finishes on a PR (`workflow_run`), with a 15-minute schedule as a backup, and reads open PRs from the REST API, still never touching PR code. It skips PRs opened more than 48 hours ago and any PR a maintainer has already answered. When the PR author is not assigned to the linked issue, the issue notice asks them to `/claim` it, since GitHub only assigns people who commented on the issue.
- **`/claim` from the author of the open PR now assigns them.** Before, someone who opened a PR and then claimed its issue was told "there's already an open PR" — their own. Others are still declined while a PR is open.

### Deprecated
- **`cognirepo models`, `agents`, `test-connection` and `setup-env`** print a deprecation notice on stderr (stdout, including `--json`, is unchanged). They configure or test calling a model, which nothing does any more (#269). Deprecated in 2.6.0; they will be removed in a later release together with the model router and adapters; model API keys, agent-CLI backends and discovered model lists are no longer used by anything.
- **The Security workflow passes on `main` again.** pip-audit failed on four `orjson` advisories (PYSEC-2026-4403 to -4406) published on 2026-12-10. No fixed `orjson` release exists (3.13.0, the newest, is affected). `orjson` is only a transitive dependency of `chromadb`, which imports it solely in its HTTP server and client; CogniRepo uses the embedded client and never imports `orjson`. The ignores and their reasoning are the ones already on `development`.

### Added
- **Kotlin property getters and setters are indexed (#522).** A property whose getter or setter has a body is now one FUNCTION symbol named `Type.name` (tagged `property`), carrying the calls from both accessors, so `who_calls("sum")` finds `Cart.total` in `val total: Int get() = sum()`. Stored properties and bodiless accessors (`private set`) still add no symbol; calls in initialisers and `by lazy { … }` delegates are still not attributed. See `docs/LANGUAGES.md`.
- **`get_service_endpoints` finds Spring, JAX-RS and ASP.NET Core (minimal API and controller) routes, and names the languages it cannot scan (#552).** Java and Kotlin files named like `*Controller`/`*Resource`/`*Api` are scanned for `@GetMapping`, `@PostMapping`, `@PutMapping`, `@DeleteMapping`, `@PatchMapping` and `@RequestMapping` (`value`/`path`, several paths, `method = RequestMethod.X`; `ANY` without it), with a class-level `@RequestMapping` prefix joined to each method's path and the handler taken from the method name (annotations with parentheses or spread over lines, such as Springdoc's `@Operation`/`@ApiResponses`, are skipped whole; an inline `@GetMapping("/x") fun x()` names its own function; a handler that cannot be read is kept as `unknown`). JAX-RS resources (`@Path` + `@GET`/`@POST`/...) are scanned as framework `jaxrs`. C# files such as `Program.cs` are scanned for `app.MapGet/MapPost/MapPut/MapDelete/MapPatch/Map("/path", handler)`, with `MapGroup` prefixes assigned to a variable or chained (nested groups too, and through calls such as `.WithTags(...)` or `NewVersionedApi()`; a chain that cannot be followed is unresolved; a `RouteGroupBuilder` parameter's routes are unresolved, and a non-literal `x.Map(...)` counts only on a known route builder, so AutoMapper's `_mapper.Map(dto, user)` is skipped); a method-group handler such as `TodoEndpoints.Update` is named `Update`, a lambda `unknown`. Attribute-routed controllers (`[Route("api/[controller]")]` + `[HttpGet("{id}")]`) are scanned too: every class-level `[Route]` is used, a `[Route]`-only action is `ANY`, `[action]` drops the `Async` suffix, actions of a conventionally routed controller (no `[Route]` anywhere) are listed as unresolved `/{Controller}/{Action}` (not `override` methods or `Dispose`, and a base-less `*Controller` class only in a file that uses ASP.NET Core MVC), and braces are counted outside strings and comments, so a nested request class or the word `class` in an attribute string does not reset the controller route. Every path starts with `/`, so slash-less routes (`@Path("owners")`, `MapGet("items", ...)`) still link to callers. A path given as a constant or expression (`@GetMapping(ApiPaths.X)`, `BASE + "/x"`, `[HttpGet(ApiRoutes.Get)]`) is kept visible in braces and marked `"unresolved": true`, and `CALLS_API` linking skips it instead of guessing; so is a minimal API path that is not a literal (`MapGet(ApiRoutes.Items, List)`, `"/items" + Suffix`, a `MapGroup(ApiRoutes.Base)` and every route on it), a Spring `${...}` placeholder or Kotlin `$name` template, and a relative route of a controller that derives from a base class not in the same file (one in the same file passes its `[Route]` on). C# strings, characters and comments are lexed in one pass (`"*/*"`, `"https://..."` and `'}'` no longer end a class), attribute arguments may span lines, `method = POST` (static import) is read like `RequestMethod.POST`, and `@FeignClient`/`@RegisterRestClient`/`@HttpExchange` interfaces are skipped as client calls. Source files in other server languages (Ruby, PHP, Rust, Scala, Elixir, ...; not C, C++, Lua, Perl or Dart) are listed in `endpoints.json` and in the tool's response as `unsupported_languages`, so a `count` of 0 no longer reads as "this service has no endpoints". `docs/MCP_TOOLS.md` lists the scanned frameworks.
- **`cognirepo org rewire` creates `CALLS_API` edges for gRPC services (#553).** New `intelligence/indexer/grpc_scanner.py`. gRPC services a repo implements are written to `endpoints.json` as `method: "GRPC"` with the service name as `path_pattern`: Go `RegisterXServer`, Python `add_XServicer_to_server` or an `XServicer` subclass, Node `addService(pkg.X.service, ...)`, Java/Kotlin `XGrpc.XImplBase`, C# `X.XBase`. gRPC stubs it creates are written to `http_calls.json` the same way: Go `NewXClient`, Python `XStub`, Java/Kotlin `XGrpc.new*Stub`, C# `new X.XClient`, Node `new pkg.XService(...)`. The existing matcher links them by service name. protoc output (`*.pb.go`, `*_pb2_grpc.py`, `*Grpc.java`, `genproto/`, ...) is skipped, since it declares both sides of every service. `docs/MCP_TOOLS.md` no longer says there is no automatic call detection, in line with `docs/FEATURES.md`. Test files (`*_test.go`, `test_*.py`, `*.spec.ts`, `*Test.java`, ...) never count as servers, the standard `Health` and `ServerReflection` services are ignored on both sides, calls wrapped over several lines are found, Go files that use a generated client (`pb.NewXClient`) count even when they never mention grpc, when the package is imported from a protobuf-looking path (`genproto`, `cartpb`, `gen/go/cart/v1`, `api/...`) or the service is declared in the repo's own `.proto` files or protoc output, and grpc-kotlin `XGrpcKt.XCoroutineImplBase` / `XCoroutineStub` are recognised. The `get_service_endpoints` tool description now says it lists gRPC services too. **Upgrade note:** gRPC services are recorded when a service is indexed, so run `cognirepo index-repo .` once in each service before `cognirepo org rewire`.
- **`retrieve-memory --include-archived` and `retrieve_memory(include_archived=True)` search memories moved out by `prune --archive` (#557).** The archive used to be write-only. Archived entries have no vectors, so up to `top_k` of them are matched by the words they share with the query and listed after the live results, marked archived. Encrypted archives are decrypted as usual. Default results are unchanged.
- **`context_pack` corrects likely typos in the query (#505).** A word that is one or two edits from exactly one symbol or file name word gets that word appended before retrieval: `reqeust ctx` also searches for `request`. Common English words, abbreviations, short words and words from the repo's docstrings and comments are never changed, and the response reports `enhancement_method: "TYPO"` (or `"ABBREVIATION+TYPO"`). The word list is cached until the AST index changes.
- **`cognirepo org unlink-repos A B [--type ...]` removes a dependency edge between two repos (#484).**
- **`cognirepo doctor` reports whether the embedding model is cached (#501).** It used to check only that `fastembed` imports. It now looks for the model file in fastembed's cache and prints the cache path: `✓` when it is there, a warning (not an error) with the `FASTEMBED_CACHE_PATH` hint when it is not. The check reads the disk only and never downloads the model.
- **OpenAI-compatible gateway provider (`gateway`).** One URL and one key in front of many models (LiteLLM, OpenRouter,
  aicredits.in, a localhost proxy) can now be used next to the vendor keys. Set `COGNIREPO_GATEWAY_BASE_URL` and
  `COGNIREPO_GATEWAY_API_KEY` (optionally `COGNIREPO_GATEWAY_PREFER`, e.g. `anthropic/`, or the same under `"gateway"` in
  `~/.cognirepo/config.json`); `cognirepo models refresh|list|clear --provider gateway`, `test-connection --provider gateway`
  and `doctor` know it, and the router uses it after the vendor keys. Before this, a gateway key was sent to the vendor's own
  host and rejected, and discovery and the key probes could not be pointed anywhere else. A gateway lists every vendor, so no
  model is picked across them on its own: a `model_overrides.pin.gateway.<TIER>` wins, else the newest model under `prefer` (the plain id wins a version tie, e.g. `gpt-5` over `gpt-5-codex`),
  else the gateway is skipped for that tier (and `models list` says what to set). Safety: the URL is read only from the
  environment or the user-level file, never a repo's `.cognirepo/config.json` (a cloned repo could otherwise redirect your
  key); it must be `https://` (or `http://` to localhost), carry no credentials, and is never logged, printed or cached.
  Namespaced ids (`vendor/model`, `claude-haiku-4.5`) are tiered like bare ones. `models refresh` now uses one worker per
  provider (it was 4, which would have queued a fifth). Model discovery now sends `User-Agent: cognirepo/<version>` for every provider: urllib's default agent is refused with 403 by Cloudflare-fronted gateways (aicredits.in), which showed up as a rejected key. Gateway calls need the optional `openai` package; `doctor` and the adapter say how to install it, also under pipx. Docs: `docs/CONFIGURATION.md#gateway`. Not covered: Anthropic-native
  `/v1/messages` gateways and `setup`/`setup-env` prompts.
- **Setup-latency regression tests and a manual UX suite (#89).** `tests/test_setup_latency.py` pins that provider discovery adds
  nothing to `setup`/`init` on the common path: no network without a key or a request, agent-CLI detection in parallel with
  a 3 s cap, and a cached `resolve_model` at about 0.05 ms per call. `docs/MANUAL_TESTS_PROVIDERS.md` lists the real-login /
  real-key checks. The model-refresh offer in `setup` moved into `_offer_model_refresh()` (behaviour unchanged).
- **Model discovery, opt-in (#86/#87/#88).** `cognirepo models refresh|list|clear` asks each provider that has an API key
  which models it offers (5 s per provider, 8 s overall; keys in headers only), tiers them with built-in family rules
  (unknown families stay `unassigned` and are never auto-selected) and caches the result for 24 h in
  `~/.cognirepo/provider_status.json`. The router reads that cache through `classifier.resolve_model`: a retired default
  is replaced, a newer model of the same family and tier is preferred, a model you set yourself is never overridden, and
  `model_overrides` (`pin` / `deny` / `tiers`) wins. A model a real call reports as not found is skipped until the next
  refresh. With no cache nothing changes. `setup` offers a refresh (default No); `doctor` shows the cache state.
- **Agent CLIs as routing backends (#86/#87/#88).** Installed `claude`, `codex` and `gemini` can answer `cognirepo ask`
  with no API key, run headless (tools, MCP, hooks and session files off, empty working directory, provider API-key
  variables stripped, `COGNIREPO_HEADLESS=1` so they cannot call CogniRepo back). New `cognirepo agents
  list|enable|disable|probe`; opt-in per CLI (default No in `setup` / `init`), `--accept-terms-risk` for `claude` and
  `gemini` whose vendor terms are reported restrictive. API keys are tried first unless `provider_preference` is
  `"cli"`; a non-retryable API error now falls through to an enabled CLI instead of ending the chain. Config:
  `cli_providers`, `provider_preference`, `cli_timeout_s`. State: `~/.cognirepo/provider_status.json`.
- **Graph storage toggle and two-way migration (#115 follow-up).** New `cognirepo graph backend` (what is in use, file
  sizes, and a recommendation with reasons: networkx for small repos / one session / encryption, SQLite for roughly 100k+
  nodes, several agents on a repo, or tight memory) and `cognirepo graph migrate --to networkx|sqlite [--dry-run]
  [--replace] [--stop-watcher]`: copy, **verify** (counts, graph attributes, sampled node/edge attributes), then switch the
  setting; undone and unchanged on any mismatch; the source is never modified. Control API (additive):
  `GET /api/v1/graph/backend`, `GET .../job`, `POST .../switch` (the toggle: flips only onto an up-to-date graph, otherwise
  migrates first) and `POST .../migrate` (with `dry_run`), for the console. Running agents (`mcp_server`), the watcher and
  the shared retriever now follow a backend switch on their next call instead of writing to the old store. `doctor` hints at
  SQLite for large graphs. The console UI is a separate PR in `cognirepo-console`.
- **Knowledge graph on SQLite, opt-in (#115, ADR 002 steps 2-3).** `storage.graph_backend: "sqlite"` stores the
  graph in `graph/graph.sqlite` (WAL) instead of a pickle that every process loads whole: reads are indexed
  queries with a small adjacency cache, writes are transactions (no journal, no rebase), and searches
  (`shortest_path`, `hop_distance`, `subgraph_around`) are bounded BFS instead of materialising the graph.
  `KnowledgeGraph()` returns the configured backend, so no caller changed; the first open imports an existing
  `graph.pkl` in one transaction and leaves it in place (switching back is the flag). **Default is unchanged
  (`networkx`), and `storage.encrypt: true` always keeps the encrypted pickle backend** because the SQLite file is not
  encrypted (#186); `cognirepo doctor` reports the backend and says when encryption overrides the choice.
  The index-run writer lease, the `graph.delta`/`graph_seq` feed and `graph.stats` behave as before. New
  facade methods `graph_attr`, `count_nodes_of_type`, `isolated_node_ids`, `top_degree_ids`. Not done here:
  `behaviour.json` on the same database, flipping the default, SQLite encryption. `scripts/bench_graph_backends.py`
  measures both backends; results are in ADR 002.
- **Knowledge-graph read facade (#115, ADR 002 step 1).** `KnowledgeGraph` gains `node_count`, `edge_count`,
  `has_edge`, `node_ids`, `nodes_with_data`, `edges_with_data`, `node_attrs`, `successors`, `predecessors`,
  `edge_data`, `degree`, `in_degrees`, `path_between` and `undirected_snapshot`, and every caller outside
  `data/graph/` (`mcp_server`, `ast_indexer`, `hybrid`, `router`, `prime_session`, `prune_memory`, the CLI,
  `cross_service_path`) now uses them instead of reaching into `kg.G`. They return copies/lists, so iterating
  while the graph changes is safe, and missing nodes give empty results instead of a networkx error. No storage
  change: this is the prerequisite for putting the graph on SQLite. `tests/test_graph_facade.py` fails if new
  code touches `.G` outside the graph modules.
- **Background watcher on macOS and Windows (#148).** `cognirepo watch` is no longer refused outside Linux.
  The detached start was already fork-free; the remaining Linux-only pieces are fixed in the new
  `core/config/procutil.py`: the liveness probe no longer uses `os.kill(pid, 0)` on Windows (where it would
  *terminate* the process; it uses `OpenProcess`/`GetExitCodeProcess`), Windows detaches with
  `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP` instead of `start_new_session`, and `signal.SIGKILL` falls
  back where it does not exist. On Windows `list --stop` is a hard terminate (no catchable signal for a
  console-less process), so the final flush is skipped; the next watcher start's catch-up scan recovers it.
  Verified by unit tests of each platform branch only — not run on macOS/Windows.
- **Always-on watcher (#146).** `cognirepo watch --autostart on` installs a per-repo user service — a
  systemd user unit (Linux), launchd agent (macOS) or Task Scheduler logon task (Windows) — that runs the new
  `watch --serve` (alias of `--foreground`, no fork) at login and restarts it after a crash or kill;
  `--autostart off` removes it. Idempotent; `init` offers it as a y/N prompt (default No) instead of only
  writing a unit file you had to enable by hand. A watcher already started by hand is stopped first so the
  service can take the repo lease. **Catch-up reindex:** every watcher start (service, `--ensure-running`,
  the `serve` auto-watcher, and each crash-restart) first indexes files modified after their index record and
  removes files deleted while nobody was watching — a `stat()` scan of `git ls-files`, then the normal
  debounced batch. Only Linux was exercised end-to-end; launchd/Task Scheduler are covered by unit tests.
  Windows gets start-at-logon, not crash supervision (see `docs/CONFIGURATION.md`).
- **Branch-aware hooks.** `install-hooks` now also writes `post-checkout`, `post-merge` and `post-rewrite`
  hooks that run `index-repo --files` over the files that differ between the two commits (deletions
  included, via the #169 tombstones), so the index follows a branch switch, pull or rebase instead of
  staying on the previous branch until the next commit. Over 1000 changed files runs a full `index-repo`;
  file checkouts, same-commit switches and `--amend` are ignored. `uninstall-hooks` removes all four and
  `doctor` warns when any is missing or outdated. Re-run `install-hooks` once after upgrading.
- **Generation pointer for the AST index (#140).** `ast_index.json`, `ast.index`, `ast_metadata.json` and
  `manifest.json` are now published together as one immutable generation (`index/ast.gen/gen-N/`) behind an
  atomically replaced `CURRENT` pointer (`core/config/generation.py`). Before, `save()` renamed the four files
  one after another, so a lock-free reader (the MCP server) that reloaded in between paired the new
  `ast_index.json` with the old FAISS index/metadata and recorded that as current — a persistent
  `faiss_id` ↔ row mismatch until the next save. Readers now pin one generation (snapshot isolation, no reader
  locks); a crash at any publish step leaves the previous generation intact; old generations are removed after
  a grace period. The flat `index/*` files remain as hard links to the current generation, so `verify-index`,
  `doctor` and other direct readers are unchanged. The semantic store (`semantic.index` +
  `semantic_metadata.json`, `vector_db/semantic.gen/`) had the same failure shape — a reader between the two
  renames saw `index.ntotal != len(metadata)` — and now uses the same mechanism, including the `prune` /
  `cleanup_suppressed` rebuilds, which previously wrote the pair with no lock. Metadata-only updates hard-link
  the unchanged index into the new generation rather than rewriting it.
- **ADR 001 — storage consistency model (#143)**, `docs/adr/001-storage-consistency.md`: full ACID (SQLite WAL)
  for primary data; atomic publish + snapshot isolation (generation pointer) for derived/rebuildable data;
  the integrity epic's reader/writer rules made normative; ordered migration plan that unblocks #115.

### Changed
- **Issue claims now lapse after 7 days without a PR.** A daily workflow (`claim-expiry.yml`, `scripts/community_triage.py expire`) unassigns issues that the claim bot assigned and that no open PR links to, puts `help wanted` back and posts one notice. Assignments a maintainer made by hand are left alone. The claim welcome and `CONTRIBUTING.md` now lead with `/claim` and ask contributors to open a draft PR when they start. There is no limit on concurrent claims.
- **#147 — insights report in the control API.** `GET /api/v1/insights` (`{exists, generated_at, bytes}`) and
  `GET /api/v1/insights/report` (the HTML, read-only, sandboxed CSP, `?download=1`), served only from the fixed
  `.claude/insights/<repo>-insights.html` path — symlinks, symlinked directories and oversized files are refused
  and no client-supplied path exists. `insights` is a third service in the allowlist: `start` (with `confirm`)
  regenerates the report via `cognirepo insights`. The `watcher` service is no longer refused off Linux (#148).
- **#129 — local-only control API + `cognirepo ui`.** Versioned `/api/v1` served by a new foreground
  server (FastAPI/uvicorn, already dependencies): `GET status | graph | harness | services`,
  `POST services/{watcher|metrics}/{start|stop}` (allowlist, strict `confirm: true`, fixed argv, audit-logged),
  plus a committed OpenAPI contract (`docs/openapi/ui-v1.json`, drift-tested) and `docs/UI_API.md`.
  Security: loopback-only bind (`--unsafe-bind` to override, with a loud warning), per-session random token
  compared in constant time, exact `Host`/`Origin` allowlists (no wildcard CORS), bad-token lockout with
  exponential backoff, CSP/nosniff/no-store headers, token delivered in the URL fragment and swapped for an
  `httpOnly; SameSite=Strict` cookie, no endpoint that reads arbitrary files or runs commands. The UI process
  is read-only and never imports `ASTIndexer`/`LocalVectorDB`. `cognirepo ui` spawns the server detached,
  reuses a running one, `--stop` stops it, and prints install instructions if the optional `cognirepo-console`
  package is missing (nothing is fetched at runtime). Opt-in autostart (`--autostart on|off`, first-run
  prompt defaults to No) via systemd `--user` / launchd / Task Scheduler, idempotent and loopback-only.
  `_cmd_list_mcp` now shares its config-source list with the new `interface/tools/agent_clients.py`;
  `metrics_server` gains `create_metrics_server()`.
- **Shorter MCP tool descriptions.** Groups A to E were trimmed toward a smaller `tools/list` token budget (#416–#420). Thanks @keerthana911-netizen, @varuns2903.
- **Security docs match what is actually stored in plaintext.** `SECURITY.md` and `STORE_COVERAGE` now list the event log and the Chroma sidecar files (#353). Thanks @hedigrrr1.
- **`SECURITY.md` explains that returned repository text is untrusted.** Agents should treat `context_pack` and `search_docs` text as quoted data (#336). Thanks @keerthana911-netizen.
- **Corrected docs.** Stale-index recovery steps (#312), the Kotlin enum limit (#398) and broken architecture links. Thanks @keerthana911-netizen, @varuns2903, @Mugunth007.

### Deprecated
- **`cognirepo models`, `agents`, `test-connection` and `setup-env`** print a deprecation notice on stderr (stdout, including `--json`, is unchanged). They configure or test calling a model, which nothing does any more (#269). Deprecated in 2.6.0; they will be removed in a later release together with the model router and adapters; model API keys, agent-CLI backends and discovered model lists are no longer used by anything.

### Fixed
- **`cognirepo doctor` now probes FAISS `.index` integrity (#457).** Plain `cognirepo doctor` previously only counted symbols from `ast_index.json` and reported corrupt FAISS `.index` files as healthy (exit 0). It now runs a read-only header/dimension probe on active `.index` files (including generation paths), reports corruption with `Run: cognirepo doctor --fix`, and exits non-zero.
- `cognirepo ask --top-k N` now limits local symbol locations and callers to N results (default 5). Truncated answers show the total and how to see all results. Zero and negative limits produce a usage error (#460).
- **`--no-graph` stays disabled across hooks, incremental runs and the watcher, and existing code graphs are cleared (§452 / COG-31).** A full run with the flag saves `indexing.graph_disabled`; `--files`/`--changed-only` and the watcher keep the AST index, FAISS and manifest fresh without writing graph files, the Tier 2 child and the hooks' >1000-file full runs keep the flag, and a stale code graph (pickle or SQLite) is cleared while non-code nodes are kept. A full run without the flag turns the graph back on.
- **Skip `vendor/`, `_vendor/`, and `third_party/` during import crawl and incremental indexing (#450).** Added `"_vendor"` to `_SKIP_DIRS` and enforced `_filter_skip_dirs` inside `_resolve_import_to_file`, Go import edge resolution, and `ASTIndexer.index_file` (covering watcher and incremental runs while respecting `indexing.unskip_dirs`).
- **Lapsed issue claims are now released.** The daily claim-expiry job read the wrong field of GitHub's assignment event, took every bot assignment for a manual one and released nothing.
- **`get_session_brief.recent_decisions` lists decisions recorded with `record_decision` (COG-64).** The brief read the learning store, so a decision (kept in the episodic log) was missing, or the list held an unrelated stored memory. Recorded decisions now come first, newest first, with the rationale and `affected_files`; learnings only fill any remaining slots (3 in total).
- **`cognirepo user-prefs --set` values reach `get_user_profile` and `get_agent_bootstrap` (COG-62).** The CLI wrote the global `~/.cognirepo/user/behaviour.json`, but the profile only read the per-repo tracker, so a preference set from the terminal was invisible to agents. `explicit_preferences` now merges the global preferences under the repo's own (the repo wins), and `get_agent_bootstrap().framing` carries them as `preferences` when any are set. An unknown global `persona` still activates nothing. `record_user_preference("persona", "none")` turns off a globally set persona for that repo until it is set again from the CLI. Like every user-profile tool, this needs `behaviour_tracking: true` in the repo's config (off by default), so `user-prefs --set` now says so on stderr when it is off.
- **Commands run from a repo subdirectory find the repo's `.cognirepo/` (COG-92).** Resolution only checked the current directory, so `cognirepo lookup-symbol` from `src/flask` failed, and `store-memory` silently wrote to a per-directory store under `~/.cognirepo`. It now searches up to the nearest `.git`, like git, including `ask` (whose local symbol and file-list answers read the AST index) and `export-spec` (which reads `api_url` from the repo config). `init`, `setup`, `index-repo`, `watch`, `insights`, `ui` and `daemon` stay current-directory only. A command that finds the store in a parent directory runs from that repo root, so `summarize` does not create a nested `.cognirepo/`, `coverage`, `verify-index`, `doctor` and `prime` see the whole repo, and `update-directives` writes its files at the root; paths you type (`summarize --scope`, `seed --path`) stay relative to where you typed them. A subdirectory is still not a repo of its own: `repos add` and the daemon map it to the repo root. `serve` started in a subdirectory serves the enclosing repo from its root (working directory and file watcher), so the watcher's start-up catch-up cannot mistake the rest of the repo for deleted files and empty the repo's index.
- **`cognirepo prune` works on the default ChromaDB backend (COG-130).** It only read the FAISS metadata file, so on a chroma repo it reported "nothing to prune" and exited 0 however many memories were stored. It now scores and prunes the chroma collection, and an unreadable store is an error (exit 1), never an empty one. `--threshold` outside 0–1 is rejected (a value above 1 used to prune every memory).
- **`index-repo --changed-only` drops the old path's symbols after a `git mv` (COG-34).** Git's rename detection listed only the new path, so the old one was never tombstoned; the run now lists a rename as a deletion plus an addition, like the post-commit hook already did.
- **Symbol vectors survive overlapping background embedding jobs (COG-133).** When the Tier 2 symbol embedding and the file-summary job both saved the index, the second save rebased onto the first and dropped every vector it had added, silently, leaving file summaries only (seen on k8s and Linux). The rebase now carries over vectors for unchanged files that the on-disk copy lacks, in both directions.
- **Git-tracked source under `bin/`, `build/`, `logs/`, `env/` is indexed again (COG-132).** #308 applied the full default skip list to git-tracked files, which dropped real source such as `celery/bin/` and `api/types/build/`. Git repos now skip only dependency directories; non-git folders keep the full list.
- **Opening the ChromaDB store while another process writes it no longer fails with `database is locked`.** Chroma's start-up could hit SQLite's busy error when several processes (MCP servers, the watcher, the CLI) opened the store at once; it surfaced either directly or as `AttributeError: 'RustBindingsAPI' object has no attribute 'bindings'`, and chroma kept the half-started system cached, so the process could not open the store again. The open is now retried a few times under the store lock with a short backoff, after dropping that cached system; other errors still raise at once.
- **`index-repo --changed-only` and the full walk remove the `--remove-lock` file on every exit (COG-134)**, including the exit-2 "no base graph" and indexing failures, so a background reindex no longer blocks for 30 minutes.
- **`cognirepo watch --path <path>` now uses the target repository's store and validates the path (#443).** Running the status, ensure-running, or foreground watcher command from another directory now resolves the target before the init guard, preserves relative `COGNIREPO_DIR` values against the caller's directory, and rejects a missing or non-directory path with exit 1. Thanks @Anshusagar.
- **`architecture_overview` treats a blank scope as `root` (#442).** Agents passing `""` or whitespace for the optional scope got "No summary found for scope: " instead of the repository overview. The scope is now stripped and defaults to `root` when empty; directory, file and unknown scopes are unchanged. Thanks @Furox-Art.
- **Cap stored query and vocabulary term lengths in `behaviour.json` (#303).** `BehaviourTracker.record_query()` now truncates recorded query text to `behaviour.max_query_text` and vocabulary terms to 40 characters, and `prune()` trims any pre-existing oversized `terminology` keys (merging colliding prefixes by summing counts) and `query_patterns` entries on load/save. Thanks @gouravroy27.
- **`cognirepo index-repo <path>` no longer overwrites the current repo's index.** Run from inside another repo, it wrote the target's files into that repo's `.cognirepo/`, replacing its index, and left the target without one. It now behaves like `cd <path> && cognirepo index-repo .`. **Behaviour change:** `<path>` must have been initialised, so indexing an uninitialised directory (including a subdirectory of your repo) now stops with a message instead of replacing the current index.
- **`lookup_symbol` accepts `Class.method` and a name with spaces around it (#399).** `cognirepo lookup-symbol Flask.make_response` and `' make_response '` reported no definition although `make_response` was indexed. The name is now stripped, and a dotted name with no entry of its own is looked up by its last segment and kept only where that class encloses the definition, so an unknown class still gets the hint and never another class's method. Thanks @dongheun89.
- **`list_org_context` and the other org tools see a parent's services again (#401).** `OrgGraph.get_children` followed the child→parent edge, so a parent repo reported no `child_repos` and each service saw the parent as its only sibling. It now follows the parent→child edge; a service lists the other services under the same parent, and the parent lists all of them. A service that is also linked to its parent by another edge (`CALLS_API`, `IMPORTS`, `DISCOVERED`) stays in the list. The stored graph is unchanged, so existing `org_graph.pkl` files need no migration. Thanks @dongheun89.
- **`subgraph` returns the same nodes on every run when its result is truncated (#404).** `KnowledgeGraph.subgraph_around` built its node and edge lists by iterating the `visited` set, whose order follows string hashing and changes with `PYTHONHASHSEED`, and the `subgraph` MCP tool trims those lists from the end to fit its response, so a different half of the neighbourhood survived each run. Nodes now come back in breadth-first order (start node first, then depth 1, then depth 2), and edges are ordered by the breadth-first position of their endpoints before `max_edges` is applied, so trimming always drops the farthest nodes and edges first and keeps the start node's own edges. Thanks @guestgituser67.
- **The `lookup_symbol` MCP tool no longer answers a miss with a bare `[]` (#366).** The CLI already said to run `cognirepo index-repo .`, but agents got an empty list that reads as "this symbol does not exist". A miss now returns `[{"hint": ...}]` with that command (callers should treat an entry without `file` as not found). Both the CLI and MCP hint now also say to `git add` a new file first: `index-repo` reads `git ls-files`, so the old advice did not work for an untracked file. The unsupported-language note (#313) is part of the same hint, and now also appears when `repo_path` is omitted; before, it only worked when `repo_path` was passed. A never-indexed repository is reported as an empty index rather than as a missing symbol, symbols are now found in an index built with `--no-graph`, a miss counts as 0 results in session history, and a miss with `repo_path` no longer binds the server's graph to that repository (which left `who_calls` answering from the wrong one). Thanks @mir-ashiq, @gouravroy27.
- `cognirepo doctor --release-check` now scans tracked Markdown files in source checkouts and skips historical documentation (#350). Thanks @chiraag-ps.
- **Respect `--scope` in `cognirepo summarize --embed-only` and reject missing scopes (#368).** `summarize --embed-only --scope <dir>` now filters file summaries to `<dir>` instead of embedding every entry in `summaries.json`, scope prefix normalization (`_normalize_scope_prefix`) is shared across summarization and embedding, and passing a nonexistent `--scope` (or one with no matching summaries on `--embed-only`) prints an error and exits with code 1. Thanks @janya-mahesh.
- The post-commit hook now applies the 1000-changed-file full-reindex threshold like the other hooks, instead of passing every changed file to `index-repo --files` (#349). Thanks @hedigrrr1.
- `cognirepo insights --since` and the `generate_insights` MCP tool reject invalid windows such as `bogus`, `0d`, and `-5d`, and point at the accepted `90d` / `YYYY-MM-DD` forms (#369). Thanks @victorvlr.
- **Race condition in org registry (orgs.json).** Concurrent `cognirepo org link` commands no longer lose registrations (#359). The org registry (`orgs.json`) now uses the re-entrant lock from `core/config/lock.py` for all mutating operations (create_org, link_repo_to_org, unlink_repo_from_org, create_project, link_repo_to_project, unlink_repo_from_project, purge_stale_repos). The one-time ID backfill migration is also protected by the lock. Thanks @syed7-crypto.
- **`cognirepo delete` no longer loses concurrent org-registry updates (#359).** `delete --org`, `delete --project-name` and the no-args unlink now remove their entries through locked helpers (`delete_org`, `delete_project`, `unlink_repo_from_all_orgs`) instead of reading and saving `orgs.json` unlocked. `delete --project-name` is scoped to the org shown in the confirmation prompt, so a project that moved to another org between the prompt and the delete is never removed from the wrong org. Confirmation prompts and `rmtree` still run outside the lock; the registry entry is removed first and each folder delete failure is ignored as before. Thanks @syed7-crypto.
- `cognirepo export-spec` now reads the in-memory `@mcp.tool()` registry and writes `openai_tools.json` and `cursor_mcp_config.json` to `./adapters/` in the current working directory rather than mutating the installed package directory (#304). Thanks @Mugunth007.
- **A clean `pip install cognirepo` has the default vector backend (#305).** `init` writes `storage.vector_backend: "chroma"` and the factory defaults to it, but `chromadb` was pinned only in `requirements.txt` (which the wheel does not install), so on a fresh venv or pipx install `doctor` reported "✗ ChromaDB (semantic text) — No module named chromadb" and exited 2, and a new store silently fell back to faiss. `chromadb==1.5.9` is now in `[project].dependencies`. Guards: `tests/test_post_release.py` checks it is declared and matches `requirements.txt`; the new `wheel-smoke` CI job (and `scripts/check_wheel.sh`, which used to swallow `doctor`'s output with `| head || true`) installs the built wheel in an empty venv, runs `init`, `store-memory` and `doctor`, and fails on a missing module or a ChromaDB failure. **`doctor` now exits 0 on a clean install.** A missing agent MCP config (`AI tools`) is informational (`○`, not an error that made it exit 2), and missing tree-sitter grammars produce one warning naming only the languages this repo actually has files in (with `pip install 'cognirepo[languages]'`) instead of eleven ✗ lines that never counted toward the exit code; a Python-only repo gets none. The CI smoke requires exit 0.
- **`SqliteGraph`'s idle-commit timer publishes `graph.delta` / `graph.seq` into the graph's own store (#342).** `_idle_commit()` runs on a `threading.Timer` thread, which inherits no `_repo_ctx()`, and `_publish_deltas()` resolved the target store with `get_cognirepo_dir()` at commit time, so a delayed commit on a graph opened for one repo (e.g. through `CrossRepoRouter`) wrote its event and bumped `graph.seq` in whatever store the process default pointed at. `KnowledgeGraph._delta_store()` now names the store (and its `cognirepo.lock`); `SqliteGraph` overrides it with the store its database lives in. The pickle graph writes synchronously into the current context's store, so it is unchanged. In the test suite `isolated_cognirepo` now closes any `SqliteGraph` a test left open, so a 5 s timer can no longer fire during a later test in the same xdist worker and add a stray `graph.delta` to its `events.jsonl`.
- **Read commands no longer rename a corrupt `graph.pkl` or `graph.sqlite` (#307, regression of #135).** `lookup-symbol`, `who-calls`, `subgraph` and `graph-stats` (and the MCP tools behind them) moved an unreadable `graph.pkl` to `graph.pkl.corrupt-<ts>` from inside `KnowledgeGraph._load_base()` (and `SqliteGraph._open()` did the same for `graph.sqlite`), whoever was calling. A reader that raced a writer's swap could therefore move a healthy graph, and on a truncated one the next command found no graph at all. Both backends now retry briefly, warn and serve an empty in-memory graph without touching the file, like the episodic, learning, vector and AST stores. Only a writer (`save()`, or `begin_journal()` on SQLite) quarantines under the store lock — after re-checking the file, rebasing/re-opening if it healed, quarantining it (bytes kept) only if it stayed unreadable and unchanged, and otherwise raising instead of overwriting it with an empty graph. Encrypted-but-undecryptable graphs are unchanged (locked, never moved).
- `cognirepo init` with a read-only `HOME` (or any other unwritable path) exits 1 with a message naming the path instead of a traceback (#332). Thanks @abedinm.
- `cognirepo index-progress` prints plain snapshots when stdout is redirected, `NO_COLOR` is set, or `TERM=dumb` (#335). Thanks @Boulea7.
- **`index-repo` indexes files with non-ASCII and spaced names (#299).** `git ls-files` and `git diff --name-only` were called without `-z`, so with the default `core.quotepath` a tracked `ファイル.py` or `emoji🙂.py` was listed as an octal-escaped quoted string and silently skipped. Full indexing and `--changed-only` now use `-z` (NUL-separated paths), matching the watcher. Thanks @victorvlr.
- `lookup-symbol` finds C++ free functions and methods with a return type after indexing and reports the line where the name is defined (#309). Thanks @Boulea7.
- **`cognirepo metrics` refuses to start without its dependency instead of serving 501 (#311).** `prometheus-client` was listed only in the `dev` extra, so a plain install started the server, logged a listening line, bound the port and answered `501 Not Implemented` on every scrape — nothing in the startup output or the exit code said anything was wrong, and a scrape-based check saw a live endpoint. There is now a `metrics` extra (`pip install 'cognirepo[metrics]'`); without it the command prints that install line and exits 1 without binding the port. With the extra, the endpoint is unchanged. `docs/CLI_REFERENCE.md` and `docs/USAGE.md` name the extra (the USAGE section still described `server/metrics.py`, a dev-only dependency and no HTTP endpoint at all). Thanks @rdxrahul12.
- **Setup reports consecutive step numbers on small repositories (#279).** The indexer suggests installing `cognirepo[languages]` only for skipped extensions with a known grammar. Thanks @Crazy-ChenMiLin.
- **`cognirepo ask` is local-only by design, and now says so (#269, #275).** It was documented as routing a query through a model (README, CLI reference, the setup wizard) while the code only ever used the local resolver; the one path that called a model was a piped-stdin branch that could not be reached, and it is removed with its session helpers. CogniRepo gives the AI agent you already use context; it does not call a model itself. An answer exits 0. A question the index cannot answer now exits 1 with the reason and the MCP tools to use on stderr (it printed a hint to install model providers and exited 0 either way), and no question is a usage error (exit 2). `--verbose` no longer prints a model id, and `sessions` no longer says `ask` starts a session (the MCP server records them).
- **`setup` and `doctor` no longer talk about model keys (follow-up to #269).** `cognirepo ask` is local-only, but `doctor` still warned "Model API keys — none configured (cognirepo ask will not work)" (a warning, so a healthy install with no key counted one more and could exit 1), the setup wizard offered each installed agent CLI as a "routing backend" ("they can answer `cognirepo ask`"), `setup` hinted at and offered `models refresh` whenever a key was set, and three places said `summarize` needs an API key or an LLM. `summarize` is built from the AST index (no LLM, no key). All of that is removed. `doctor` also stops running `--version` on every agent CLI and reading cached model lists, which nothing uses. Nothing is lost: agent CLIs enabled earlier stay in `~/.cognirepo/provider_status.json`, and `cognirepo agents` still works (deprecated).
- **`cognirepo prime` no longer calls a new, empty repo's knowledge graph "likely corrupted" (#278).** On a repo with nothing indexed the graph file legitimately has 0 nodes (`doctor` reports it as healthy), but the session brief said "Knowledge graph file exists but loaded empty (likely corrupted) ... Run: cognirepo index-repo . to rebuild." The graph line now appears only when symbols are indexed and the graph has no nodes; an empty repo gets just "No symbols indexed". A graph file that cannot be read gets its own warning on load (it is quarantined later, by a writer), so it never depended on this line.
- **"graph.pkl is encrypted and could not be decrypted ... Install keyring + cryptography" no longer blames the wrong thing (#283).** With `storage.encrypt: true` and `keyring` + `cryptography` installed but no reachable keyring backend, saving was refused with that text even when `graph.pkl` was plain. The graph now remembers why it locked and every message says the real cause: packages missing, no usable keyring backend (naming it, and how to get one), keychain locked, a key that does not decrypt the file, or `storage.encrypt` switched off over encrypted files. Saving without a reachable key now raises that message too (it used to be keyring's raw text). The `null` keyring backend no longer hands out a different throw-away key on every call: data encrypted under it could never be read again. `docs/CONFIGURATION.md` no longer lists `COGNIREPO_ENCRYPT_KEY`, which was never implemented; the key is read only from the OS keychain.
- **Ctrl-C in the setup wizard cancels instead of taking the prompt's default (#276).** It answered the prompt with its default, so at "Proceed with this configuration?" (default yes) it confirmed the setup: 16 presses and no typed answer ended with exit 0 and `.cognirepo/`, `.mcp.json`, `.claude/` and `.env` written. Ctrl-C at any wizard prompt now prints `Setup cancelled. Nothing was changed in this repo.` and exits 130 with nothing written; a closed stdin (EOF) still takes the default, and `cognirepo init` no longer falls back to default answers after a Ctrl-C. **Behaviour change:** a command stopped with Ctrl-C now exits 130 instead of 0 (an interrupted `index-repo` used to report success to `&&` chains and CI); `watch`, the daemon and the metrics server handle Ctrl-C themselves and are unchanged.
- **Re-running `cognirepo setup` (or `cognirepo init`) no longer silently lowers saved settings (#280).** Pressing Enter at every prompt on a configured repo set `storage.encrypt` true to false, `vector_backend` faiss to chroma and `autosave_context` false to true, and `cognirepo init --non-interactive` did the same with no prompt at all (and cleared the organisation, leaving the project behind). The wizard now offers the repo's saved values as its defaults (including organisation and project), and `init_project` changes only a setting that is passed, so a re-run is idempotent as documented; an explicit answer still changes it, except that lowering `storage.encrypt` now asks a separate confirmation (default No), as the files on disk stay encrypted and unreadable otherwise. Also fixed: the wizard's behaviour-profiling answer was discarded on a re-run.
- **A Gemini, OpenAI or Grok key no longer gets an Anthropic model id (#270).** With the default from `cognirepo setup` (`"model": {"provider": "auto", "model": "auto"}`), `auto` filled every tier with a Claude model whatever provider the key belonged to, so Gemini and OpenAI answered 404 until `cognirepo models refresh` had run. Each tier now takes the resolved provider's own default; Anthropic is unchanged. `auto` also recognises `GOOGLE_API_KEY` and, after the others, `GROK_API_KEY`.
- **Token-limited OpenAI-compatible replies are reported as incomplete (#284).** Non-streaming routes preserve any partial text and token usage so clients can distinguish a cutoff from a successful reply. Thanks @Crazy-ChenMiLin.
- `cognirepo doctor` no longer counts empty AST indexes or missing summaries as errors. Warnings-only reports exit 1; real failures still exit 2 (#277). Thanks @snehaapratap.
- **`cognirepo setup` no longer pays for agent-CLI detection twice (#89, manual case P-14 / A2).** With `gemini` (a node CLI whose
  `--version` takes ~1.4 s) installed, `setup` ran detection once for the wizard offer and again for the doctor line, adding
  2.6-3.7 s over a machine with no agent CLIs (expected: about 1 s). Probe results are now shared for 60 s
  (`provider_status._probe_version_cached`, keyed on path + mtime + size so an upgraded binary is re-probed at once, and
  in-flight probes are shared), detection starts in the background when the wizard opens (`prefetch_cli_agents`), and the
  wizard no longer waits for detection when stdin is not a terminal (nothing can be enabled there anyway). Measured on flask
  (`setup --no-index`, gemini installed): the gap fell from 2.6-3.7 s to about 1.0 s, which is the floor set by `gemini --version`
  itself (1.4 s); on a tiny repo it is within noise. An interactive terminal still gets the offer.
- **Indexing no longer needs ~5 GB (#98, #105).** `cognirepo init` / `index-repo` embedded all symbols with fastembed's
  default batch of 256, which pads every text to the longest in the batch and peaked at 5.5-5.7 GB on a 10k-symbol repo
  (reproduced; it is the kernel OOM-kill from #98) and ran at ~76 vectors/s. Bulk embedding now goes through
  `embed_many()`: batches of 16 (`embedding.batch_size` / `COGNIREPO_EMBED_BATCH`), shortest first, results in input
  order, circuit breaker checked before every batch. The same `init` on the celery fixture now peaks at 713 MB and takes
  78 s. Also used by `prune`, `docs_index` and the doc ingester. New `scripts/measure_embed_memory.py` and a real-model
  memory regression test. RCA: `docs/rca/COGNIREPO-98-oom-memory-growth.md` §7.
- `retrieve-memory` reports a CLI usage error when `--top-k` is zero or negative (#334). Thanks @Boulea7.
- `context_pack` reports a tool error when `max_tokens` is zero or negative (#333). Thanks @Boulea7.
- **The PR welcome bot posts again.** GitHub now blocks `pull_request_target` by default in public repositories, so every `pr-welcome.yml` run since it was added ended in `startup_failure` and no PR was acknowledged. The workflow is now a sweep (`scripts/community_triage.py pr`) that runs when CI starts or finishes on a PR (`workflow_run`), with a 15-minute schedule as a backup, and reads open PRs from the REST API, still never touching PR code. It skips PRs opened more than 48 hours ago and any PR a maintainer has already answered. When the PR author is not assigned to the linked issue, the issue notice asks them to `/claim` it, since GitHub only assigns people who commented on the issue.
- **`/claim` from the author of the open PR now assigns them.** Before, someone who opened a PR and then claimed its issue was told "there's already an open PR" — their own. Others are still declined while a PR is open.
- **Generation pointer: first-publish reader race (#140).** `GenerationStore.resolve()` returned the flat file
  paths while a store's very first publish was still linking them, so a reader could open a new
  `semantic.index` with an empty `semantic_metadata.json` (`ntotal=1 meta=0`; seen as an intermittent failure of
  `test_reader_never_sees_index_and_metadata_from_different_saves` under load, 2 in ~40 runs). A `.mirror-pending`
  marker now makes `resolve()` read the (complete) generation until the flat files are linked; a flat file the
  user deleted by hand still means "start from nothing".
- **Files deleted in a commit no longer linger in the index (#169).** `index-repo --files` (the post-commit
  hook) and `--changed-only` used to skip a path that was no longer on disk, so a deleted file kept answering
  `lookup_symbol` / `context_pack` / `who_calls` and stayed in FAISS and the graph. A listed path that is gone
  is now **tombstoned** at once (`index/tombstones.json`): retrieval skips it immediately. It is **purged** —
  vectors (symbols and file summary), graph nodes and edges, reverse indexes, call stubs — once older than
  `indexing.delete_grace_secs` (default 60), on the next hook run, watcher flush or `index-repo`. A file that
  reappears inside the window (editor atomic save, branch switch) just clears its tombstone. The removal is
  one shared `ASTIndexer.remove_file()`, now also used by the watcher. `doctor` and `get_session_brief` report
  a purge that never ran. After a hook-side purge, dead `ast_metadata.json` rows are compacted once 25 pile up (as the watcher does).
- **`context_pack` and `semantic_search_code` reject empty queries.** An empty or whitespace-only query returned arbitrary results; it is now an error (#300). Thanks @gouravroy27.
- **`supersede_learning` rejects an unknown `old_id`.** It reported success and stored a replacement anyway; it now returns an error and writes nothing (#301). Thanks @gouravroy27.
- **`setup --targets` is honoured.** The wizard's selection replaced the clients named on the command line (#310). Thanks @cangen185-sudo.
- **`doctor` suggests recovery commands that exist.** It named `--verbose` and `--force-reindex` flags that `index-repo` does not have, and the docs now have a test for unsupported flags (#319). Thanks @GabrielVarao.
- **The setup wizard works inside a virtual environment.** It treated a venv on an externally managed Python as externally managed (#322). Thanks @gouravroy27.
- **`find_symbol_path` no longer invents paths between sibling services.** It walked `CHILD_OF` and `DISCOVERED` edges through the parent repo (#306). Thanks @gouravroy27.
- **`org link-repos` and `init --parent-repo` reject bad paths.** Nonexistent paths, files and self-links were written into the org graph; they now exit 1 and write nothing (#302). Thanks @keerthana911-netizen.
- **Invalid `retrieval_weights` fall back to the defaults with a warning.** (#370) Thanks @Koushal55.
- **`index-repo --files` releases its lock.** Including when the command exits with an error (#367). Thanks @radouane-tamouss.
- **Write tools report a busy store as retryable.** A lock timeout returns `{error, busy, retryable, tool}` instead of an MCP execution error (#351). Thanks @Not-Ethan.
- **`context_pack` says when it has no confident match.** A nonsense query returned `ok` with unrelated code; it now returns `status: no_confident_match` (#355). Thanks @varuns2903.
- **`store_memory` no longer half-writes when the episodic log is unreadable.** Every store is checked before any is written (#358). Thanks @varuns2903.
- **`get_agent_bootstrap` reports whether child services are indexed.** (#441) Thanks @flaviomartil.
- **`seed --from-git` and `--comments` store what they find.** Every write failed silently with a `TypeError` (#456). Thanks @vuloc080611.
- **The reported MCP tool count is correct.** `doctor`, `server.json` and the docs disagreed with the 36 registered tools (#403). Thanks @jeanluyac-sketch.

## [2.5.0] — 2026-10-10

### Highlights

- **Stores are much safer to share between agents.** Every store is written atomically, read-modify-write runs
  under the lock, readers never rename or overwrite a live store, the graph and the AST index/FAISS rebase
  onto a newer on-disk state instead of overwriting it, Chroma works across processes, and a busy store is a
  clear, retryable error instead of a hang or a traceback (#134, #135, #136, #137, #139, #141, #142). Two gaps
  remain, listed under *Known issues*.
- **Exactly one watcher per repo, and a much smaller footprint.** A per-repo lease replaces N unregistered
  watchers (#138); the background watcher is a fresh process (3.5 GB → ~110 MB, #127) that stops when its repo
  is gone (#119); `behaviour.json` is bounded (77 MB → 3.6 MB, #118); `cognirepo doctor --resources` shows
  where memory and disk go (#121).
- **Crash-safe, incremental indexing.** The knowledge graph is journalled while `index-repo` runs (#109), and
  the post-commit hook now persists the AST index, covers every indexed language and logs its result
  (#122, #123, #154, #155).
- **Five new languages:** Ruby, PHP, C#, Swift and Kotlin, with calls attributed inside constructors,
  accessors and computed properties (#72–#75, #176–#178). Thanks @varuns2903.
- **Recovery, diagnostics and honest docs:** `cognirepo graph restore` brings back intact graphs that older
  versions quarantined (#118); `doctor` inspects the `cognirepo` on PATH, stale processes and the post-commit
  hook (#119, #123, #124); `CLI_REFERENCE.md` is now checked against the real CLI by a test (#144), and the
  documentation of removed interfaces (REST/JWT, Redis, gRPC) and of what encryption at rest covers was
  corrected (#145).

### Upgrade notes

Nothing is removed from the CLI, MCP tools or `config.json`, but some behaviour changed:

- **Re-run `cognirepo install-hooks`.** The post-commit hook now logs to `.cognirepo/hook.log` /
  `hook.last`, covers every indexed extension and passes `--no-embed`; `cognirepo doctor` warns when the
  installed block is outdated.
- **A second watcher no longer starts silently.** `watch --ensure-running` / `--foreground` with a watcher
  already running exit with a message naming its pid. A watcher that is a thread inside `cognirepo serve`
  shows as `running (in serve)` in `cognirepo list`, and `list --stop` refuses to signal it.
- **The background watcher is a separate process.** `index-repo --daemon` and `init` start
  `python -P -m interface.cli.main watch --foreground` (own session, log in `.cognirepo/watchers/`) instead
  of forking; the internal `daemonize()` is gone and `run_watcher_with_crash_guard()` now returns whether it
  ran.
- **Only one `index-repo` writes the graph at a time.** A second one refuses immediately and names the
  owner, unless `indexing.writer_wait_secs` makes it queue (#137).
- **Busy stores.** The CLI exits 75 (`EX_TEMPFAIL`) with a one-line message; MCP tools return
  `{"error": …, "busy": true, "retryable": true}`. `StoreBusy` subclasses `filelock.Timeout`, so existing
  `except Timeout` code keeps working.
- **`behaviour.json` is pruned on first load.** Only the newest 2,000 queries, 50 sessions and the
  strongest co-edit partners are kept; learned weights, preferences and error counts are untouched. The
  bounds are configurable under `behaviour` in `config.json`.
- **New settings:** environment `COGNIREPO_NO_WATCHER`, `COGNIREPO_LOCK_HOLD_WARN_SECS`,
  `COGNIREPO_LOCK_STRICT`; config `behaviour.*`, `indexing.graph_journal*`, `indexing.writer_wait_secs`.
- **Optional dependencies:** the `languages` extra now also installs the tree-sitter grammars for Ruby,
  PHP, C#, Swift and Kotlin. `fsspec` was bumped for CVE-2026-104851.
- **Docs that described removed features were corrected.** There is no REST API, JWT login, Redis cache or
  gRPC service, and `SECURITY.md` now states exactly which stores `storage.encrypt` covers.

### Known issues

- **Files deleted in a commit stay in the index** until a full `index-repo` or a running watcher sees them:
  the post-commit hook skips paths that no longer exist (#169).
- **A reader can briefly see a mixed index generation.** `ast_index.json`, `ast.index`, `ast_metadata.json`
  and `manifest.json` are written one after another under the store lock, but a reader that reloads in the
  middle of a save can pair the new JSON with the previous FAISS/metadata files; `cognirepo verify-index`
  detects it (#140).
- **At-rest encryption does not cover the AST index, the default Chroma store, learnings or project memory**
  (stated in `SECURITY.md`; whether to extend it is #186).
- **Unused web packages are still installed for every user** — `fastapi`, `uvicorn`, `python-multipart`
  (#187).
- **The ~5 GB memory incident (#98 / #105) was never reproduced.** The strongest suspects are fixed here (a
  3.5 GB forked watcher, N duplicate watchers, whole-file rewrites), but if you see unbounded growth run
  `cognirepo doctor --resources` and report it.
- **No always-on watcher yet** (`watch --serve` / autostart with catch-up reindex, #146): the git hook and
  `watch --ensure-running` cover most of it.

### Security
- **`fsspec` 2026.3.0 → 2026.6.0 (CVE-2026-104851, HIGH — arbitrary code execution via crafted reference
  documents).** Flagged by Trivy and pip-audit. cognirepo never imports fsspec; it is a transitive
  dependency of `huggingface_hub` (which `fastembed` uses to fetch the embedding model), and the affected
  component is fsspec's reference filesystem, which cognirepo does not use — so the practical exposure was
  nil, but it gated CI. Impact check: `huggingface_hub` requires only `fsspec>=2023.5.0` (no upper bound),
  nothing in the 2026.4.0 / 2026.6.0 changelogs touches a feature this project or `huggingface_hub` use on
  this path (HTTP `pipe_file`, tar/zip closing, `dirFS`, `referenceFS`, FTP, `expand_path` globbing), and
  the full test suite plus a real fastembed model load/embed pass on 2026.6.0. No code changes needed.

### Added
- **#177 — C# constructors, property accessors and finalizers record their calls.** Constructors
  (instance and static) are now FUNCTION symbols named `Order.constructor`, and a finalizer is named
  as declared (`~Order`). A property whose accessors have bodies (`get`/`set`/`init` blocks,
  `get => …`, expression-bodied `int X => …`) is one FUNCTION symbol named `Order.X` (tagged
  `property`) carrying the calls from all its accessors. The class prefix keeps these off the CLASS
  symbol's `file::name` graph node — including the idiomatic `public Customer Customer { … }` — and
  keeps two classes' constructors apart, so `who_calls` names the class whose constructor does the
  dependency-injection wiring. Auto-properties, initialisers, event accessors and indexers are
  unchanged; Java constructors remain a follow-up.
- **#176 — Swift computed properties and property observers record their calls.** A computed property
  (`var x: Int { calc() }` or a `get`/`set` pair) and a property with `willSet`/`didSet` observers is
  now a FUNCTION symbol named `Type.property` (tagged `property`, like a Python `@property`),
  carrying the calls from all its accessors, so `who_calls` and the call graph see them. Getter, setter
  and observers share one symbol rather than one each, matching how the property is referenced; the
  type prefix keeps same-named properties (SwiftUI's `body`) of different types in one file on separate
  graph nodes, and every binding of a multi-binding declaration is indexed. Stored properties without
  accessors and local computed variables inside functions (whose calls the function already owns) are
  not symbols; `lazy` closure initialisers and `subscript` bodies are not covered. Tree-sitter
  FUNCTION records are now built by one `_function_symbol()` helper, and per-language property
  handling is a `_PROPERTY_SYMBOL_BUILDERS` entry.
- **`cognirepo doctor --resources` and `docs/RESOURCES.md` (#121).** One read-only report of where memory and
  disk go: every cognirepo process (resident memory, age, repo, flagged stale — directory deleted or a
  one-shot command running for hours), the size of each `.cognirepo/` subdirectory with its largest files,
  and set-aside/left-over files (quarantines, `.stale` indexes, `.replaced-*`, scratch). `--json` for
  scripts. The new guide documents the expected footprint (measured: watcher ~100–130 MB, idle `serve`
  ~220 MB, `index-repo --no-embed` ~125 MB peak, ~7 MB of store for this repo), what each directory holds,
  every tuning knob that affects memory or disk, and what to do for each thing the report can show. Run
  against the maintainer's real store it listed 1.1 GB of resident cognirepo processes (half of them
  stale) and 67 MB of set-aside files, which is what the issue asked to make visible.
- **#178 — Kotlin language support.** `.kt` and `.kts` files are indexed via `tree-sitter-kotlin` (now
  part of the `languages` extra, `>=1.1`): classes, interfaces, data/enum/sealed classes, objects and
  companion objects, functions, extension functions, secondary constructors and `init` blocks.
  Members that share a name in every class are qualified with their class so they get distinct graph
  nodes: `Service.constructor`, `Service.init`, `Service.Companion` (unnamed companion). Call edges
  cover `foo()`, `a.b()`, safe-call
  `a?.b()` and trailing-lambda calls (`list.forEach { … }`); supertypes are normalised to simple names
  (`com.x.Base()` → `Base`, `Comparable<T>` → `Comparable`, `Iface by impl` → `Iface`).
  `build.gradle.kts` was already a Kotlin/Gradle service marker and `build/` / `.gradle/` were already
  skipped. `cognirepo doctor` lists Kotlin; `semantic_search_code` accepts `language="kotlin"`; the
  post-commit hook picks up `.kt`/`.kts` via `known_extensions()`. The indexer no longer emits a symbol
  with an empty name when a grammar's error recovery inserts a zero-width `MISSING` name node, and logs
  `[parse-errors] <path>` at debug level for any file the grammar could not fully parse. Known
  tree-sitter-kotlin 1.1.0 limit: an enum whose entries have bodies loses that enum and every later
  declaration in the file (documented in `docs/LANGUAGES.md`, pinned by a test).
- **#175 — test that every indexed language has a service marker.** `CLAUDE.md` requires
  `_SERVICE_MARKERS` (`interface/cli/service_detect.py`) to stay in sync with
  `language_registry._GRAMMAR_MAP`, but nothing checked it. `tests/test_language_registry_sync.py`
  derives the languages from `_GRAMMAR_MAP` / `_LANG_LABELS` and fails, naming the language, when one
  has no marker whose `lang_hint` names it (JavaScript/TypeScript map to `Node.js`) and isn't in the
  commented `_NO_MARKER_LANGUAGES` allow-list (Shell, YAML, C++). The reverse direction is checked too:
  every marker's language must be indexed or listed in `_MARKERS_WITHOUT_GRAMMAR` (today: Dart,
  `pubspec.yaml`). Both allow-lists are themselves checked so they can't go stale, and the
  `"<Language>/<Tool>"` `lang_hint` convention is documented in `service_detect.py`. No behaviour change.
- **#74 — C# language support.** `.cs` files are indexed via `tree-sitter-c-sharp` (now part of
  the `languages` extra): classes, interfaces, structs, records, enums, methods and local functions,
  plus call edges for `Foo()`, `obj.Foo()`, generic `Foo<T>()` and null-conditional `a?.Foo()`
  invocations. Constructors are not indexed as functions (same as Java). `cognirepo doctor` lists
  C#; `semantic_search_code` accepts `language="csharp"`. `record_declaration` also picks up Java
  16+ records (pinned by a test). `obj/` and `.vs/` are added to the indexer's skip dirs.
- **#73 — PHP language support.** `.php` files are indexed via `tree-sitter-php` (now part of the
  `languages` extra, loaded with `language_php()` so files mixing HTML and `<?php` blocks parse):
  classes, interfaces, traits, enums, functions and methods, INHERITS edges for `extends`,
  `implements` and trait `use` (namespaced `\Ns\Base` reduced to `Base`), and call edges for
  `foo()`, `$obj->foo()`, `Foo::bar()` and namespaced `\Ns\foo()`. `cognirepo doctor` lists PHP;
  `semantic_search_code` accepts `language="php"`; `index-repo --changed-only` picks up `.php` files.
- **#75 — Swift language support.** `.swift` files are indexed via `tree-sitter-swift` (now part of
  the `languages` extra; the grammar is versioned 0.7.x, hence `>=0.7`): classes, structs, enums,
  actors, extensions, protocols, functions, `init`/`deinit` and protocol requirements, inheritance lists,
  and call edges for `foo()` / `obj.foo()`. An `extension Foo {}` is recorded as a CLASS symbol named
  `Foo` at the extension site, so `lookup_symbol("Foo")` returns the type and its extensions.
  `Package.swift` is detected as a Swift service marker; `cognirepo doctor` lists Swift. `Pods/`,
  `.build/`, `Carthage/` and `DerivedData/` are added to the indexer's skip dirs. The shared
  `call_expression` callee fallback only accepts Swift callee shapes, with a JS/TS/Go regression test.
- **#72 — Ruby language support.** `.rb` files are indexed via `tree-sitter-ruby` (now part of
  the `languages` extra): classes, modules, instance and `def self.` methods, call edges
  (`foo()`, `recv.foo()`, `Mod::foo`; `class`/`new` are skipped as non-symbol callees) and
  superclasses (namespaced `Mod::Base` is reduced to `Base` so INHERITS edges resolve). Ruby's `class`/`module` node types are
  scoped to Ruby via the new per-language `_TS_LANG_FUNCTION_TYPES`/`_TS_LANG_CLASS_TYPES` maps so
  they never match JS class expressions or TS `module` blocks. `cognirepo doctor` lists Ruby.
- **#137/#139 (graph half) — multi-writer safety for the graph journal.** (1) A running
  `index-repo` takes an exclusive OS lock (`graph/graph.journal.writer`, the LevelDB/Lucene
  write-lock pattern) for the whole run; a second one is refused with `indexing is already running
  (pid N)` (exit 1) or queues for `indexing.writer_wait_secs`. The kernel drops the lock if the
  holder dies, so a crash leaves no stale lease. (2) Journal records now carry their sequence
  number in the frame header and the next seq is read from the file tail under `store_lock`
  (length+crc scan, no decrypt) — two writers can no longer emit colliding seqs. (3) Every graph
  mutation is remembered until it is on disk; `save()` and `reload_if_changed()` now compare disk
  state and, if another process wrote since, reload it and re-apply the unsaved ops on top
  (Git-style compare-and-swap-then-redo) instead of overwriting — a long-lived watcher can no
  longer replace a newer `index-repo` result with its stale copy. `ops/cron/prune_memory.py` now
  mutates through the journaled primitives (conditional `remove_node_if_degree_at_most`, so a rebased
  prune never deletes a node another writer just connected). A failed journal flush keeps its ops in
  the unsynced log instead of dropping them. Not covered: the AST index / FAISS stores still save
  last-writer-wins (#139 remainder). Design + prior art: `docs/architecture/GRAPH_CONCURRENCY.md`.
- **#109 — incremental knowledge-graph persistence (journal).** `index-repo` now appends graph
  mutations to `.cognirepo/graph/graph.journal` every N files / T seconds instead of holding
  everything until one end-of-run `graph.pkl` write. `KnowledgeGraph._load()` replays the journal
  on top of `graph.pkl`; `save()` compacts it (`journal_seq` marker pickled inside the graph makes
  replay idempotent across a crash between the atomic replace and the journal unlink). Records are
  length-prefixed + crc32-checked (torn tail ignored by readers, truncated by the single writer) and
  Fernet-encrypted per segment under `storage.encrypt`; an undecryptable journal is preserved and
  blocks `save()` like `GraphLockedError`. A circuit-breaker-failed final save no longer loses the
  graph. `graph.pkl` stays the single consolidated file for readers; `kg.G` remains the in-memory
  read model. **Not** addressed (follow-up): the live graph is still fully resident, so this does not
  lower query-time memory or the compaction-time peak. New primitives `remove_node`, `remove_edge`,
  `set_node_attrs`, `set_edge_attrs`, `copy_edge`; `ASTIndexer` no longer mutates `kg.G` directly.
  Replay streams one segment at a time (peak = graph + one segment); `begin_journal()` finds the
  append point with a length+crc-only boundary scan (no decrypt/unpickle under `store_lock`); pending
  ops are bounded by an estimated byte budget as well as op count.
  Mid-file journal damage is refused (never truncated away); readers replay only new segments when
  `graph.pkl` is unchanged. Knobs: `indexing.graph_journal`, `graph_journal_flush_files`, `graph_journal_flush_secs`.

### Changed
- **Guides brought up to date with this release.** `README.md`: the *Storage layout* was wrong in several
  places (`ast.index` / `ast_metadata.json` shown under `vector_db/` — they live in `index/`; no `watchers/`,
  journal, lock, hook files or Chroma store) and is rewritten from real stores; the quick start, CLI summary
  and documentation table gain `install-hooks`, `doctor --resources`, `graph restore`, one-watcher-per-repo
  and links to `CLI_REFERENCE`, `CONFIGURATION`, `RESOURCES`, `TROUBLESHOOTING`; a roadmap line for the
  planned 3.0 platform work. `docs/USAGE.md`: new *Keeping the index fresh* (watcher, git hook, on-demand)
  and *Diagnostics and recovery* (doctor, quarantined-graph recovery, busy store). `docs/TROUBLESHOOTING.md`:
  new *Processes, Locks & Hooks* — busy store (exit 75), stray processes / memory, "a watcher is already
  running", a hook that is not indexing, deleted files lingering (#169), quarantined graphs, and the
  smaller `behaviour.json`.
- **#95 — episode dict schema keys extracted to `data/memory/episodic_schema.py`.**
  `episodic_memory.py` and `timeline.py` both accessed the episode dict via duplicated hardcoded
  string literals (`"event"`, `"metadata"`, `"time"`, and `"type"` within metadata). Pure
  refactor, no behavior change — both files now import `EVENT`/`METADATA`/`TIME`/`METADATA_TYPE`
  from the new module.

### Fixed
- **Release smoke test could not pass.** `scripts/smoke_test.sh` and `.ps1` ran `cognirepo init --password
  smoketest …`, but `--password` went away with the REST/JWT API (`unrecognized arguments`), so step 2 failed
  before anything was tested. Removed the flag; the five steps (init, index, lookup, store/retrieve memory,
  MCP server start) pass.
- **The test suite wrote to the developer's real `~/.cognirepo/org_graph.pkl`.** Every run added its fixture
  repos to it (205 were found in one checkout, all under `/tmp`/`pytest`), flooding `cognirepo doctor` with
  "Org member … index not found" and making parallel test workers contend on the one real-home org lock.
  `conftest` now points `COGNIREPO_ORG_GRAPH` at a per-test temp file; a full run leaves the real file
  untouched.
- **#141 — lock hygiene: a busy store is a clear retryable error, nothing waits forever, slow work is out of
  the lock.** (1) A lock timeout surfaced as a raw `filelock.Timeout` traceback. `store_lock()` now raises
  `StoreBusy` (still a `Timeout` subclass) naming the lock and the wait; MCP tools return
  `{"error": …, "busy": true, "retryable": true}` (and `store_memory` no longer records a busy attempt as
  stored); the CLI prints one line and exits 75 (`EX_TEMPFAIL`). (2) The org-graph lock had **no timeout** —
  one hung holder blocked `link_repos` and org search in every repo; it now waits 15 s, is re-entrant, and
  follows `COGNIREPO_ORG_GRAPH` instead of always contending on the real-home lock. `OrgGraph.load/save`
  also stopped turning a busy lock into "start with an empty graph" / "log and carry on" (a timeout is an
  `OSError`, so `link_repos` had looked successful while dropping the edge). (3) `git rev-parse` (index
  manifest) and the OS-keychain lookup (graph and org-graph encryption) no longer run while holding the
  store lock. A lock held over 10 s is logged on release. (4) `last_context.json` lives in `$HOME` but was
  guarded by the repo-local lock; it now has its own lock beside it (2 s, best-effort), and
  `save_query_context` reads the old snapshot inside the lock instead of before it, which dropped a
  concurrent writer's `sections`. (5) The documented rule "never nest two different store locks" is now
  enforced (`LockOrderError` under `COGNIREPO_LOCK_STRICT=1`, which every test runs with; no existing code
  path nested), and the full lock inventory with timeouts is in `docs/architecture/GRAPH_CONCURRENCY.md`.
  (6) The remaining raw `FileLock`s were moved onto `store_lock` too, and the places that swallowed a busy
  lock now say so: `BehaviourTracker` (a raw `Timeout` reached MCP clients), the Tier-2 queue (a busy lock
  read as "queue empty", so `expand_on_access` reported a false "not found"; the initial queue write was
  logged and dropped, so the Tier-2 files were never indexed; the read returned "0 files"). MCP and the CLI
  catch the `filelock.Timeout` base class, so any future raw lock is still reported as busy. A test fails if
  `FileLock(` reappears in store code.
- **#118 — `behaviour.json` no longer grows without bound (77 MB → 3.6 MB), and quarantined graphs can be
  restored.** (1) Everything in `behaviour.json` except the 50-entry style buffer was unbounded and the
  whole file was rewritten, pretty-printed, on every save. Measured on the real 77.0 MB file, the bulk was
  `file_edit_cooccurrence` (a pair for every two files touched in a session, i.e. quadratic). Now bounded
  on load and on save, after the cross-process merge so a stale writer cannot bring entries back:
  2000 queries (text ≤ 500 chars, ≤ 20 symbols each), 50 sessions × 200 files, the 30 strongest co-edit
  partners per file, 500 terms, 20 files per error type (each can be changed under `behaviour` in
  `config.json`, see `docs/CONFIGURATION.md`; a prune that drops 100+ entries is logged); JSON is written compactly. The same file now
  loads, prunes and saves to 3.57 MB, and a long simulated run plateaus instead of growing. Not in this
  change: an append-only behaviour store (pairs with #115). (2) The three `graph.pkl.corrupt-*` files in
  that checkout were not corrupt — intact Fernet ciphertext (41,327 / 1,122 / 2 nodes) that pre-#97 code
  quarantined when `keyring` was missing. New `cognirepo graph restore [--apply] [--force]` inspects each
  quarantine with the current key (recoverable / locked / corrupt) and restores the largest recoverable one
  by copying it; it never overwrites a readable `graph.pkl` without `--force`. (3) New
  `cognirepo graph prune-quarantine [--days 30] [--apply]` removes only genuinely unreadable quarantines
  older than the retention window, never recoverable or locked ones. `doctor` now classifies quarantined
  graphs and only warns about a recoverable one when `graph.pkl` is missing or unreadable.
- **`SECURITY.md` overstated what encryption at rest covers, and named the wrong algorithm.** It said
  "AES-256 GCM" and "all files in `vector_db/`, `graph/`, `index/`". The code uses Fernet (AES-128-CBC +
  HMAC-SHA256) and, with `storage.encrypt: true`, encrypts the knowledge graph and its journal,
  `behaviour.json`, the org graph, the episodic log and the local FAISS store — **not** the AST index, the
  default Chroma store, learnings or project memory. The document now says exactly that, states plainly
  that there is no network API or auth layer (the only listener is the optional `cognirepo metrics`
  exporter on `127.0.0.1:9090`), and points at the follow-up for extending coverage (#186). Unused web/auth
  packages that are still installed for every user are tracked in #187.
- **#127 — the watcher started by `index-repo --daemon` no longer carries the indexing run's heap
  (3.5 GB → 113 MB).** The background watcher was a double-fork of the calling process, so it inherited
  everything that process held — after `index-repo` the embedding model, the FAISS index and every parsed
  AST — while a fresh `watch --ensure-running` watcher on the same index uses ~100 MB. Forking a process
  that already runs threads and native libraries is also unsafe: the forked daemon ignored SIGTERM for 30 s
  and had to be SIGKILLed. `daemonize()` is replaced by `spawn_detached_watcher()`: a new interpreter
  (`python -P -m interface.cli.main watch --foreground`, own session, log appended, stdin `/dev/null`)
  that loads only what a watcher needs and registers itself under the per-repo lease. `-P` keeps the repo's
  own `interface/` package, if it has one, from shadowing cognirepo's. `watch --ensure-running` no longer
  builds a graph and index it threw away. The daemon's command line is now `watch --foreground` instead of
  its parent's (`init`, `index-repo`), so it is recognisable in `ps`. Measured on this repo: RSS 3,558 MB →
  113 MB, `list --stop` 30 s + SIGKILL → 0.2 s clean stop.
- **#119 — "leaked `cognirepo init` processes": a watcher now stops when its repo is gone, the test suite
  no longer creates them, and `doctor` finds the ones that exist.** 12 (later 80, ~40 MB each, days old)
  `python -m interface.cli.main init` processes turned out not to be stuck `init` runs: `init` starts a
  background watcher by forking itself, a fork keeps its parent's command line, and these watchers watched
  temp directories of test runs that pytest had deleted — reparented to `systemd --user`, with nothing to
  tell them to stop. (1) The watcher's crash-guard loop now checks every 5 s that its directory still
  exists and stops cleanly (final flush, registration removed) when it does not. (2) The test suite
  was the source: tests that run `init` — in-process or as a subprocess — left a real daemon each. A
  new `COGNIREPO_NO_WATCHER` environment variable (also useful in CI and containers) makes `init` /
  `index-repo --daemon` skip the background watcher and `serve` skip its in-process one; the suite sets it
  unless a test requests `real_watcher_spawn`. (3) `cognirepo doctor` warns about stale cognirepo processes
  — directory deleted, or a one-shot command running for over 6 h — with their combined memory and the
  `kill` command; `serve` sessions are never reported.
- **#138 — there is now exactly one watcher per repo.** Every `cognirepo serve` (one per agent session)
  started its own unregistered watcher thread, the "singleton" flock was taken on a per-pid file so it
  excluded nothing, `watch --daemon` registered itself after the fork (check-then-act), and the shared
  heartbeat could not tell one live watcher from three: N sessions meant N watchers, each with its own
  graph and index, all saving. The process that runs the observer now takes a per-repo lease (OS file
  lock, released by the kernel on death) inside `run_watcher_with_crash_guard()`, the single place every
  watcher goes through. Only the holder loads the graph/index, registers and heartbeats; other `serve`
  sessions stand by and take over if it dies; `watch --daemon` reports whether it started or someone else
  already holds the lease. A watcher embedded in a `serve` session is marked and `list --stop` no longer
  offers to kill the agent's server. `run_watcher_with_crash_guard()` now returns whether it ran.
- **#139 — a stale writer no longer overwrites the AST index / FAISS store.** The graph already rebased on
  save; `ast_index.json`, `ast.index` and `ast_metadata.json` still saved last-writer-wins, so a long-lived
  watcher's next save silently dropped every file an `index-repo` had indexed since it loaded — leaving the
  graph (`who_calls`) and the symbol index (`lookup_symbol`, `context_pack`) disagreeing. `ASTIndexer` now
  tracks the files it changed and, if disk moved on, re-applies just those onto the newer state under the
  lock (vectors are transplanted with `reconstruct`, no re-embedding; ids renumbered). `reload_if_changed()`
  keeps unsaved local edits. Also: a replaced file's stale file-summary vectors are removed on rebase.
  Design and limits: `docs/architecture/GRAPH_CONCURRENCY.md`.
- **#123 — the post-commit hook no longer discards its errors.** It ran `index-repo --files … 2>/dev/null &`,
  so when the pipx venv lost `keyring` every hook run failed to save the encrypted graph and nobody saw it.
  The hook now appends all output to `<store>/hook.log` (rotated at 256 KiB, one `.1` kept) and writes the
  run's `ts`/`exit`/`files` to `<store>/hook.last` — in plain shell, so it also records `cognirepo: command
  not found` (exit 127). It is still backgrounded, and a repo's very first commit is now seen
  (`diff-tree --root`). `cognirepo doctor` warns about a failed last run and about an outdated installed
  block (re-run `install-hooks`); `get_session_brief` lists a failed hook run under `known_blind_spots`.
- **#154 — `index-repo --files` / `--changed-only` never saved the AST index.** Both incremental paths
  (`--files` is what the post-commit hook runs) called `index_file()` then only `kg.save()`, so a
  hook-indexed file landed in the graph but not in `ast_index.json`/FAISS/manifest: `who_calls` saw new
  code while `lookup_symbol`/`context_pack` did not. Both now go through one helper
  (`_incremental_index` in `interface/cli/main.py`) that runs the #122 base-graph guard first (which also
  loads the existing AST index), re-indexes, rebuilds the reverse index / resolves touched call stubs /
  recounts symbols like the watcher's flush, then `indexer.save()` (under `store_lock`) before `kg.save()`.
  `--no-embed` is now honoured on these paths, and the hook passes it, so a commit no longer loads the
  ~2 GB embedding model. The hook's extension filter (previously a hard-coded `py|js|ts|java|go|rs|cpp|c|h`)
  is generated from `language_registry.known_extensions()`, and `--changed-only` uses
  `supported_extensions()` instead of its own hard-coded set; re-running `install-hooks` replaces an
  outdated block in place. New tests (`tests/test_incremental_persist.py`) check a fresh process can
  `lookup_symbol` a hook-indexed function and fail if either extension list diverges from the registry.
- **#155 — `index-repo --changed-only` claimed to "fall back to a full reindex" when git failed but did
  nothing** (exit 0, last-indexed sha recorded). It now exits `1` with an accurate message, indexes nothing
  and does not write `last_indexed.json`.
- **#142 — Chroma (the default vector backend) lost writes across processes and could quarantine a healthy
  store.** Measured with real processes before the fix: 6 workers x 15 adds kept **20 of 90** vectors and one
  worker died creating the store. Causes and fixes: (1) ids were minted from `count()` read once at open, so
  concurrent processes — and any `add` after a `remove()` — re-used live ids and chroma **silently ignored**
  the add; ids now come from a counter file advanced under a cross-process lock before the add (never below the
  live count; numeric strings are kept because callers use them as row ids; `_next_id - 1` still names the id
  just stored). (2) Concurrent first-time creation raced inside chroma's schema setup (`table collections
  already exists`); creation is now serialized behind the lock. (3) The open-sentinel was one shared `.opening`
  file: one opener's cleanup erased another's evidence, and a sentinel left by an opener that was merely
  **killed** (OOM, hook timeout) made the next process rename the whole store — even while a peer had it open.
  Sentinels are now per process (`.opening.<pid>`, pid + start time so pid reuse can't fool it), live openers
  write `.open.<pid>` markers, and a store is quarantined only if no live peer holds it **and a throw-away
  subprocess still fails to open it** — a store that opens fine is never renamed. After a quarantine chroma's
  per-process client cache is cleared. (4) The store path is resolved through `get_cognirepo_dir()` like every
  other store (it used to walk up from the cwd and fall back to `~/.cognirepo`, which is also why
  `test_default_returns_local_vector_db` kept opening — and quarantining — the developer's REAL home store).
  Docs now state the real default backend (`chroma`). Chroma's own concurrent adds were measured to be safe
  once ids are unique; a long-lived reader's HNSW view of a peer's very recent writes was seen to lag (not
  addressed).
- **#125 — the generated systemd unit could never start.** It emitted `watch --daemon-foreground`, a flag
  that did not exist, so systemd crash-looped. New `cognirepo watch --foreground` (alias
  `--daemon-foreground`, so units already written start working) runs the watcher in the foreground under
  the crash guard, registers its own PID file (so `list`, `watch --status`, the singleton check and
  `--stop` see it) and logs to stderr/journald. The unit now uses it, quotes a repo path with spaces as one
  argument and sets `TimeoutStopSec=60`. A test starts, queries and stops a real watcher with both flags.
- **#126 — `cognirepo list --stop` reported success and cleared the registration while the watcher kept
  running, so `watch --ensure-running` started a second watcher on the same repo.** `stop_watcher_and_wait()`
  now sends SIGTERM, waits up to 30 s for the process to be gone, escalates to SIGKILL (only if
  `/proc/<pid>/cmdline` still looks like cognirepo — never a recycled pid), and removes the PID/heartbeat
  files only afterwards; outcomes are `stopped` / `killed` (warns about unflushed edits) / `failed`
  (registration kept, exit 1) / `not_found`. In the watcher: SIGTERM sets a stop flag the loop checks even if
  the `KeyboardInterrupt` is swallowed, arms a watchdog that forces exit if the final flush hangs for 20 s,
  a second SIGTERM exits immediately, and a stop during a crash never restarts. Also: a zombie
  (exited, un-reaped) process no longer counts as alive — `kill(pid, 0)` succeeds on one, which made a
  stopped watcher show as "running" forever.
- **#144 — `docs/CLI_REFERENCE.md` documented a CLI that does not exist, and a test now keeps it honest.** It
  advertised `cognirepo watch start|stop|status` (the parser has `--status`, `--ensure-running`,
  `--foreground`, `--path`; stopping is `list -n <pid> --stop`), `ask --model/--tier` and `seed --days`
  (no such flags), `user-prefs [KEY [VALUE]]` (the real interface is `--set KEY VALUE`), had **no section**
  for six real commands (`coverage`, `export-spec`, `graph-stats`, `install-hooks`, `uninstall-hooks`,
  `update-directives`) and missed ~35 flags on 14 others (`init --parent-repo/--service-type/…`,
  `index-repo --tier/--no-graph/--remove-lock`, `doctor --release-check`, `setup --targets`, the `org`
  subcommands …). All corrected from the real parser. New `tests/test_cli_docs_sync.py` captures the actual
  argparse tree and fails when a command has no section, a flag is undocumented, a documented flag or a usage
  example uses one that does not exist, or a usage line advertises subcommands the parser lacks.
- **#124 — `doctor` now inspects the `cognirepo` on PATH, not just the interpreter running it.** Hooks and
  MCP clients launch the PATH `cognirepo` (typically a pipx venv), which can differ from a dev checkout's
  interpreter. New `interface/cli/install_probe.py` reads that script's shebang, probes the interpreter in
  a read-only subprocess (imports `keyring`/`cryptography`, `keyring.get_keyring()` and a throw-away
  `get_password`, version, and a content hash of its `interface/cli/main.py`) and `doctor` reports, with the
  exact fix: `storage.encrypt: true` but the packages are missing (`pipx inject cognirepo keyring
  cryptography`, or a `pip install` for that interpreter), a keyring with the fail/null backend or a failing
  lookup (keys unreadable ⇒ encrypted stores stay locked), and a PATH install that is a stale snapshot of the
  working tree (`pipx install --force <repo>`). Interpreters are compared by environment root, not
  `realpath`: every venv's `python` symlinks to the same system python, so a pipx venv and a dev venv looked
  identical and the PATH install was never checked (found by running it against a real pipx install).
- **Heartbeat left behind for a dead watcher (intermittent CI failure).** The heartbeat thread had no stop
  signal, so a write still in flight — or the very first write, if the watcher exits straight away — could
  land *after* `clear_heartbeat_if_owned()` and recreate a heartbeat for a dead process, which then reported
  "Heartbeat: OK" for the next two minutes. `start_heartbeat_thread()` now has a stop event and
  `stop_heartbeat_thread()` stops and joins it; `run_watcher_with_crash_guard()` does that *before* removing
  the PID file and heartbeat. The fsync added to atomic writes in #134 had widened the window enough to fail
  `test_pid_file_and_heartbeat_removed_on_clean_exit` on CI runners; a regression test reproduces the race
  deterministically with a slow write.

- **#145 — documentation described features that no longer exist.** The REST API, JWT / password login,
  Redis cache and gRPC streaming service were removed in earlier releases, but `FEATURES.md`,
  `ARCHITECTURE.md`, `CONFIGURATION.md`, `DEVELOPER_GUIDE.md`, `SECURITY.md` and the CLI module docstring
  still documented them as shipped (endpoints, `COGNIREPO_JWT_SECRET`, `COGNIREPO_PASSWORD_HASH`,
  `COGNIREPO_REDIS_URL`, `redis.enabled`, `port`, `cognirepo wait-api`, `--via-api`, `--idle-timeout`). They
  are removed; `FEATURES.md` now has a short "Removed interfaces" section so nobody goes looking for them;
  `docs/auth.md` (two lines about JWT, linked from nowhere) is deleted; the stale JWT/bcrypt/`api_port`
  setup in `tests/conftest.py` is gone.
- **#128 — deleting a file left an orphan degree-0 `symbol::<name>` stub in the graph.**
  `KnowledgeGraph._redirect_edges_to_stub` decided "something references this symbol" from its raw
  neighbours, which include its own `DEFINED_IN` edge to the FILE node being removed in the same
  call, so even an unreferenced function got a stub. `remove_file_nodes` now excludes the nodes it is
  removing, and a symbol only gets a stub if it is referenced from outside the file (an incoming
  `CALLED_BY` or `INHERITS` edge — call edges are stored in both directions, so adjacency alone
  can't tell a deleted *caller* from a deleted *callee*). Stubs that lose their last edge because
  their caller file was removed are dropped too. New `orphan_stubs()` / `remove_orphan_stubs()`;
  `integrity_report()` gains `orphan_stubs`, `cognirepo doctor` counts them and
  `cognirepo graph repair --apply` removes existing leftovers. Callers in other files still keep
  their edges via an unresolved stub (D10 behaviour unchanged).

- **#136 — unlocked read-modify-write lost updates and duplicated ids.** Every RMW of a shared store
  now runs under the cross-process lock and reloads *inside* it: `episodic.log_event` /
  `mark_stale` (ids allocated inside the lock), the learnings `store()` / `deprecate()` (a per-store
  lock file, since the global learnings live in `~/.cognirepo` outside any repo-local lock),
  `LocalVectorDB` (`add` / `add_batch` remember unsaved vectors and `save()` merges them into newer
  disk state via `_sync_locked` instead of overwriting another process's vectors; `update_behaviour_score`
  / `deprecate_row` / `suppress_row` reload under the lock before editing), and `ProjectMemory.add`
  (reloads from disk inside the lock; an unreadable store is never written over). Measured against
  the old code with real processes: 8 × 50 `log_event` kept 116 of 400 events, 8 × 25 learnings kept
  158 of 200, 8 × 15 vector adds kept 40 of 120; all now exact. `store_lock()` is now **re-entrant
  for the same thread** (nested use used to block 15 s on its own fd — part of #141) and accepts
  `lock_path=`. Still open from #141: catching `filelock.Timeout`, shorter lock holds in
  `ASTIndexer.save` / `KnowledgeGraph.save`, the org-graph lock timeout.
- **#135 — readers no longer rename, sweep or overwrite live stores on a failed read.** New
  `core/config/safe_read.py` (`read_retry`, `StoreUnreadableError`, `looks_encrypted`,
  `quarantine_if_stably_corrupt`). Readers retry briefly and then raise or serve an empty value *in
  memory* — they never mutate the file. Only a **writer** quarantines, and only a file that stays
  unreadable *and unchanged* across two checks (bytes kept in `<file>.corrupt-<ts>`, nothing deleted);
  Fernet ciphertext that cannot be decrypted is treated as locked, never as corrupt. Fixed:
  `episodic._load` / `learning_store._load` returned `[]` on a decode error and the next write saved
  it (history wiped); `LocalVectorDB.__init__` (built on every `store_memory`) renamed
  `semantic.index` to `.stale` on any read failure and `_load_meta` renamed the metadata and wrote
  `[]` over it; `ASTIndexer.load()` renamed `ast.index` / `ast_index.json` / `ast_metadata.json` and
  swept `*.tmp` files without the lock — deleting a live writer's scratch file made its
  `os.replace` fail. The sweep now runs only under `store_lock`, only on files older than 10
  minutes. A store that failed to load is never saved over (`LocalVectorDB`, `ASTIndexer.save()`
  refuse until a writer quarantines it or it heals). Episodic rotation no longer trims entries when
  the archive can't be read or written. A platform-mismatched FAISS binary is moved to `.stale` by
  the writer, not on load.
- **#134 — every store is now written atomically.** New `core/config/atomic.py`
  (`atomic_write` / `atomic_json_dump` / `atomic_write_with` / `atomic_path`: unique scratch file in
  the same directory → fsync → `os.replace` → fsync dir; the old file survives any failure). All
  `.cognirepo` stores that were written in place now use it: FAISS indexes (`semantic.index`,
  `ast.index`, project memory, docs index, doctor repair — via `faiss.write_index` to the scratch
  path), their metadata, `episodic.json` / archive / vector cache, learnings, project memory, the
  AST `manifest.json`, behaviour, org graph, orgs, sessions, cleanup queue, tier-2 queues,
  scanners' outputs, summaries, last-indexed sha, watcher trail, last-context autosave, prune
  outputs, `config.json`, and the watcher heartbeat / pid files. `ASTIndexer._atomic_json_dump`
  delegates to the helper. Also fixes `cleanup_suppressed()` opening the vector metadata `"wb"`
  *before* encrypting it, which left the file empty if encryption failed. A new AST lint test fails
  on any new bare in-place write outside the helper (documented `_ALLOWED` exceptions: append-only
  logs, other tools' config files, files that already do tmp+replace). Readers that quarantine on a
  torn read (#135) and read-modify-write locking (#136) are separate issues.
- **#122 — incremental `index-repo --files` / `--changed-only` (the post-commit hook) and the file
  watcher could replace a full graph with a fragment.** After a quarantine removed `graph.pkl`, the
  hook saved a 2-node graph as the whole graph (41,327 → 1,122 → 2 nodes over time). A full
  `index_repo` now stamps a journaled `complete` marker on the graph (`KnowledgeGraph.mark_complete`);
  `--files`, `--changed-only` and the watcher's graph save go through
  `KnowledgeGraph.incremental_base_status()` and **refuse to save** (CLI exit 2 with "run a full
  `cognirepo index-repo .` once"; watcher warns once) when the base graph is missing, empty, locked,
  or an unmarked fragment (fewer than half as many FILE nodes as the AST index has files; graphs
  written before the marker keep working if they cover the repo). `skip_graph` runs never claim
  completeness.
- **#98/#105 — likely root cause found: `cognirepo serve`'s auto-watcher had the same
  graph-save gap as #107, with no self-raised breaker ceiling and no recovery at all.**
  `intelligence/indexer/file_watcher.py`'s `graph.save()` calls (reached on every debounced
  edit, inside the long-lived `serve` process where the embedding model stays resident for the
  whole session) previously just logged `graph.save failed: ...` and moved on with no retry.
  New `RepoFileHandler._save_graph()`: on an actual circuit-breaker trip, evict the model and
  retry once (reactive, not proactive — evicting on every save would force a reload on every
  keystroke-triggered reindex). Verified live against the real celery project with the breaker
  ceiling forced to 50 MB: tripped, recovered, saved correctly. Grounded in the same mechanism
  #107 confirmed, reached through the code path that actually matches the original incident's
  shape (a long session, not a single command) — see `docs/rca/COGNIREPO-98-oom-memory-growth.md`
  §6 for the full writeup and what's still unverified.
- **#107 — knowledge graph never saved on medium/large repos (circuit breaker trips at `kg.save()`).**
  `index-repo` on a real-world repo (celery: 416 files, 10,668 embedded symbols) peaked at 5276 MB
  RSS at graph-save time, above even the pre-existing 4000 MB self-raised ceiling — the graph was
  silently skipped every run. Root cause: the cached embedding model (~2 GB: ONNX session +
  tokenizer) stayed resident through `kg.save()`, on top of the graph itself. `_direct_index()` now
  evicts the model (`data.memory.embeddings.evict_model()`) right before saving — it's reloaded
  cheaply at the next embed call — and retries once after the breaker's own cooldown if it still
  trips. `CircuitBreaker` gained a public `cooldown` property. Verified live: the celery graph now
  saves (10,936 nodes / 57,987 edges) with no breaker trip.
- **#97 — encrypted `graph.pkl` silently quarantined when `keyring` is missing.** With
  `storage.encrypt: true`, a hook/server interpreter lacking `keyring` could not decrypt, so
  `KnowledgeGraph._load()` unpickled ciphertext, judged the file corrupt and moved it to
  `graph.pkl.corrupt-<ts>`. A file that is still a Fernet token after the decrypt attempt is now
  left untouched, the graph starts empty in memory, and `save()` raises `GraphLockedError` rather
  than overwrite it. `cognirepo doctor` gains a check that `keyring` + `cryptography` are
  importable when encryption is on.

## [2.4.1] — 2026-09-18

### Fixed
- **#98 — OOM-kill safety net (root cause of the 5 GB growth still unidentified).** The circuit
  breaker's default RSS limit was 80 % of total RAM (~12 GB on a 15 GB host), so it could never
  trip before the kernel OOM killer; it is now `min(80 % RAM, 3072 MB)`. The MCP server also runs
  a memory watchdog (`interface/server/memory_watchdog.py`): at 75 % of the limit it evicts
  heavy resources and runs `gc`, at the limit it trips the breaker so heavy ops shed load.
- **#100 — stale editable install made `cognirepo serve` die at import with a bare
  `CONNECTION_CLOSED`.** `serve` now catches the `ImportError` and prints the cause, the
  interpreter and the reinstall command to stderr. `cognirepo doctor` gains two checks: the MCP
  server module must resolve from a neutral cwd (fails loudly with the reinstall command), and
  installed-metadata version vs code version (warns on drift). The version shown by the banner,
  `doctor` and `--version` now comes from one place (`core.config.version`: `version.yml`, else
  installed metadata) instead of three; its wrong `2.0.0` fallback is gone.
- **COGNIREPO-600-D01 — `benchmark.py`'s `REPO_ROOT` pointed at the wrong tree.** A refactor
  (`719cf60`) moved `benchmark.py` one directory deeper without updating its parent-count
  constant, so every `tests/fixtures/` golden-set lookup silently failed, and the
  token-reduction/grep baselines scanned CogniRepo's own source tree instead of whichever repo
  was actually being benchmarked. Split into `_PACKAGE_ROOT` (fixture lookups) and
  `_target_repo_root()` (`Path.cwd()`, for the naive/targeted/grep baselines).
- **COGNIREPO-600-D02 — benchmark probe queries were CogniRepo's own vocabulary.**
  `_BENCHMARK_QUERIES` fed `measure_token_reduction`/`measure_cache_speedup`/
  `measure_context_relevance` regardless of the target repo — the same class of bug
  `_BENCHMARK_SYMBOLS` had already been fixed for in v1.1.3, never extended to the query-based
  metrics. Added `_sample_repo_queries()` with the same fallback ladder (repo-specific golden
  fixture → real symbol-sampled queries → hardcoded fallback).
- **`sync_version.py` never propagated `title`/`description` into `server.json`** — only the
  version number synced, so `server.json`'s description silently drifted from `version.yml`'s
  `mcp.description` (still said "34 MCP tools" after a tool was added). Fixed; both fields now
  sync on every version bump.
- **README/`docs/MCP_TOOLS.md` stale tool counts** (3 mentions said 34, real count is 35) and a
  **missing `generate_insights` row** in README's MCP Tools table — all fixed, and pinned with
  new regression tests (`test_readme_tool_count_matches_registry`,
  `test_mcp_tools_md_header_count_matches_registry`) so this class of drift can't recur
  silently.

### Added
- **COGNIREPO-601 — dated benchmark re-run.** `docs/METRICS.md`/README's automated benchmark
  numbers (flask/fastapi/celery/ansible) re-run fresh (2026-09-17) now that D01/D02 make them
  trustworthy — zero unexplained 0%s, zero "fixed in v1.1.3, re-run pending" footnotes.
  fastapi's old "0% memory recall — empty vector DB" traced to a stale/transient artifact, not
  reproducible today (now 100%). README's headline claim corrected from a flat "50–80%" to the
  honest measured range (~30–78% targeted baseline / 96–99% naive baseline).
- **COGNIREPO-602 — contribution funnel.** Root `CONTRIBUTING.md` rewritten (was a redirect
  stub with a broken self-referential link) with real setup/architecture/PR-checklist content
  and a good-first-issue funnel section; added `.github/ISSUE_TEMPLATE/good_first_issue.md`;
  opened 8 good-first-issues (#72–#79: Ruby/PHP/C#/Swift grammar mappings, README/SECURITY.md/
  CLI_REFERENCE.md doc-accuracy fixes) — validated live by a genuine first-time external
  contribution ([#81](https://github.com/ashlesh-t/cognirepo/pull/81)).
- **COGNIREPO-603 — registry verification + Discord + insights showcase.** New README
  "Community" section (Discord + good-first-issue label) and "Repo insights" section with real
  screenshots (light + dark) of `cognirepo insights` run on this repo — not mockups.

## [2.4.0] — 2026-09-17

### Added
- **COGNIREPO-501 — independence grouping in hybrid retrieval.** `hybrid_retrieve()` now
  annotates packed code hits with a `component_id` via a hop-capped (3 hops, 30-node visited
  cap), union-find pass over structural edges only (`IMPORTS`/`CALLS`/`CALLED_BY`/`DEFINED_IN`) —
  hits with no shared import/call path get distinct ids. Gated by an integrity check
  (`_grouping_allowed`): a graph with more than 100 orphans or 20 dangling files disables
  grouping entirely rather than risk false independence claims on a corrupt index.
- **COGNIREPO-502 — `delegation_hints` in `context_pack()`.** When packed code hits span ≥2
  independence groups, the response gains a `delegation_hints` key (absent entirely — not an
  empty list — when there's only one group) naming each group's files and up to 3
  pack-time-grepped TODO/FIXME lines from the hit files. Counted last against the token budget
  and dropped first on overflow, so core retrieval content is never sacrificed for hints.

### Fixed
- **COGNIREPO-500-D01 — minimal graph attrs for weight-filtered symbols + key integrity cache
  by graph.** Large-repo lite-graph mode was skipping node attrs/`DEFINED_IN` edges entirely for
  below-weight-threshold symbols (this class of repo: ~80% of nodes), so `_reachable_files()`
  couldn't connect a symbol to its own file at all — `delegation_hints` never fired on large
  repos regardless of query. Now every symbol always gets a minimal `{type, file, line}` node +
  `DEFINED_IN` edge; richer attrs/embeddings/FAISS writes stay gated as before. Also fixed the
  integrity-gate TTL cache being a single flat dict shared process-wide — now keyed by the
  graph's own disk path, so concurrent callers with different graphs can no longer read back
  each other's cached verdict (reproduced 200/200 in a tight loop pre-fix).
- **COGNIREPO-500-D02 — wizard tier-choice step + fix Tier 2 install resolution.** The
  interactive setup wizard now asks for an indexing tier explicitly instead of silently assuming
  one; fixed Tier 2 (background full-index resume) resolving the wrong install path on some
  platforms.

### Verified
- Epic e2e suite (`COGNIREPO-500-TEST_SUITE.md`): delegation grouping confirmed working
  end-to-end on a real 23k-file/182k-symbol repo — independent modules produce multiple
  `delegation_hints` groups (with real TODO lines), a single connected module produces none, and
  grouping is correctly suppressed on a degraded (orphaned-file) graph without affecting core
  retrieval.

## [2.3.0] — 2026-08-24

### Added
- **COGNIREPO-401 — mood signal derivation.** `BehaviourTracker.derive_mood()` ->
  `{state, evidence, suggested_adaptation}` from existing behaviour data only (error streaks,
  query velocity, edit momentum) — no new subsystem, no new tool. `state` is
  `neutral`/`frustrated`/`flow`; neutral + empty evidence on sparse data; `suggested_adaptation`
  is always an action, never a bare tone label. Windowed (15m frustrated / 20m flow). Surfaced
  additively in `get_user_profile()`/`get_agent_bootstrap()` — 0 manifest-token growth.
- **COGNIREPO-402 — persona registry (mentor / pair / caveman).** Exactly 3 opt-in personas via
  the existing `record_user_preference("persona", ...)` — zero new tools, zero schema change.
  Unknown values rejected without clobbering an existing valid one; `get_user_profile()`
  additively surfaces `active_persona`/`persona_behavior`, absent entirely when unset.
- **COGNIREPO-403 — caveman economy persona.** `output_contract` (~57 tok) served only when
  `persona=caveman` is active: compress style, never content — retain every file:line
  reference/number/caveat, drop preamble/hedging/restatement/transitions. A one-line, dismissible
  `persona_suggestion` nudges toward caveman after sustained QUICK-tier query usage — advisory
  only, never self-enables.
- **COGNIREPO-404 — output-side persona measurement harness.** New `scripts/persona_bench.py`
  (dev script, not CI) scores a 20-question golden set of real off/on response pairs. Result:
  median reduction **57.3%** (gate ≥40%, PASS); accuracy delta **-8.8pp** (gate ≤2pp absolute,
  MISSED, but in the safe direction — persona-on never scored lower than off on any question;
  root cause is a substring-matching scoring artifact, not information loss). Documented
  honestly per the story's own AC — caveman ships marked **experimental** with the real numbers,
  not a validated claim. Full methodology: `docs/METRICS.md`.
- **COGNIREPO-400-D01 — persona clear.** `record_user_preference("persona", "none")`
  (case-insensitive) now clears a previously-set persona — found running the epic's own e2e
  suite, which assumed clearing was possible but no story had implemented it. Reverts to the
  exact never-set profile shape.

## [2.2.0] — 2026-08-23

### Added
- **COGNIREPO-301 — insights data collector.** New
  `intelligence/orchestrator/insights_collector.py::collect(repo_root, since="90d")` sources an
  `InsightsModel` (timeline, decisions, errors, branches, commits_by_week, hot_symbols, index
  health) entirely from existing real records — merged episodic timeline, git history, behaviour
  hot symbols, graph integrity — never invented data.
- **COGNIREPO-302 — HTML generator + idempotent writer.** New `interface/tools/insights.py`
  renders the collector's model into one self-contained HTML report (no CDN/fonts/external
  requests, light/dark via `prefers-color-scheme`, section nav) and writes it idempotently
  (tmp + `os.replace`) to a fixed per-repo path.
- **COGNIREPO-303 — CLI command + MCP tool + docs-index carve-out.** `cognirepo insights
  [--since 90d]` CLI subcommand and a `generate_insights` MCP tool wire 301+302 into the
  product; report path is `.claude/insights/<repoName>-insights.html` (new CLAUDE.md exception
  — presentation artifact, not machine state) with a machine-readable markdown twin under
  `.cognirepo/docs/` so the report is retrievable via `search_docs` (dogfoodable) while
  `.cognirepo/index/` internals stay excluded from doc search.

### Verified
- Epic e2e suite (`JIRA/EPIC-RepoInsights-300/COGNIREPO-300-TEST_SUITE.md`): full
  generate→regenerate→retrieve loop and empty-history honesty, both PASS — dogfooded against
  live test repos, browser-checked in both light and dark themes with no network requests.

## [2.1.0] — 2026-08-12

### Added
- **COGNIREPO-201 — knowledge graph integrity sweep + metrics.**
  `KnowledgeGraph.integrity_report(repo_root)` reports `orphans` (FILE/FUNCTION/CLASS
  nodes with degree 0 — restricted to these types since MEMORY/SESSION/ERROR/QUERY/
  CONCEPT nodes are legitimately edge-free early in their lifecycle) and
  `dangling_files` (file paths no longer on disk, deduplicated across every symbol
  in that file), O(nodes). `graph_stats` gains an output-only `integrity` block (no
  input-schema change); `doctor` flags nonzero orphans/dangling as a warning with a
  repair hint. New `cognirepo graph repair [--apply]` prunes dangling file nodes via
  `remove_file_nodes()` — dry-run by default, orphan CONCEPT stubs untouched (they
  carry no `file` attr).
- **COGNIREPO-202 — SIMILAR_TO edges via FAISS k-NN at index time.** Post-index k-NN
  pass over already-embedded FUNCTION/CLASS symbol vectors adds a `SIMILAR_TO` edge
  (cosine ≥ 0.80, max 5/node, cross-file only) between near-duplicate symbols, in both
  directions. Gated via `config.json` → `indexing.similarity_edges` (default on below
  `_SIMILARITY_SYMBOL_CEILING` = 20,000 candidate symbols, off above it — k-NN cost
  scales with candidate count; explicit config value always wins). Weighted (discounted
  0.7x when it's the *only* link) into `intelligence/retrieval/hybrid.py::_graph_score`,
  so a real structural edge (CALLS/DEFINED_IN/etc.) still outranks a similarity-only
  link. Index-time overhead measured at ~4.5% on a 10,311-symbol repo.
- **COGNIREPO-203 — Go call-graph completion + dynamic-dispatch annotation.** Fixed
  `intelligence/indexer/ast_indexer.py::_ts_collect_calls` dropping every
  receiver-qualified Go call (`recv.Method()`): Go's tree-sitter `selector_expression`
  names its method field `field`, not `property` (the JS/TS convention the extractor
  assumed) — added a field-name fallback. Also raised the call-recursion depth cap
  12 → 60 (too shallow for realistic nested code, dropping innermost calls regardless
  of language). Added Go `IMPORTS` edges resolved via `go.mod`. New static,
  annotation-only dynamic-dispatch detection (`_detect_dynamic_dispatch`,
  `_apply_entry_points_dispatch`) tags FUNCTION/CLASS symbols reachable via
  `@task`/`@shared_task` decorators, `register(...)`-style plugin calls,
  `__init_subclass__` hooks, and packaging entry-points with `dispatch:"dynamic"` plus
  a `RELATES_TO` edge to a `dynamic_dispatch` CONCEPT node — never fabricates a CALLS
  edge.
- **COGNIREPO-204 — unified timeline (`data/memory/timeline.py`) + bootstrap digest.**
  `merge(since, include_archived, limit)` merges episodic events (live + optionally
  archived), session-exchange files, and behaviour-tracked error patterns into one
  chronologically ordered view (`{ts, kind, summary, ref}`); `rollup(entries)` is a
  deterministic template rollup (counts + top decisions/errors, no model-generated
  text) — the data foundation for EPIC-300's insights report. Replaces the
  `get_session_history` + `episodic_search` + `get_error_patterns` 3-call stitch an
  agent previously had to do by hand. Folded a 5-entry digest into
  `get_agent_bootstrap()`'s existing output (`recent_timeline`) rather than a new
  `get_timeline` MCP tool — 0 manifest tokens vs. ~180 measured for a standalone tool.
- **COGNIREPO-205 — episodic archive search, embedding cache, index_event logging.**
  `search_episodes(query, limit, include_archived=False)` optionally extends the
  search corpus with `episodic_archive.json` (rotated events); archived hits are
  tagged `{"archived": true}`. Persistent embedding cache for the semantic-search
  fallback (`.cognirepo/memory/episodic_vecs.npy` + id sidecar, keyed by event ID —
  entry text is immutable once logged, so a cache hit by ID is always valid) means a
  second identical fallback search re-encodes 0 corpus entries, only the query.
  `index-repo` and `org rewire` completions now log an `index_event` episode
  automatically, so infra activity shows up in the timeline without an agent calling
  `log_episode`. `get_agent_bootstrap` gained a `decision_nudge` field (present only
  when ≥5 episodes exist with 0 decisions in the last 30 days). Fixed the
  `datetime.utcnow()` deprecation in `log_event`.

## [2.0.1] — 2026-07-31

### Fixed
- **`core/config/version.py` never actually found `version.yml`.** `_REPO_ROOT`
  was computed as `Path(__file__).parent.parent` — two levels up from
  `core/config/version.py` lands on `core/`, not the repo root — so
  `version.yml` was silently unreadable and every import of `__version__` (and
  `APP_NAME`/`MCP_NAME`/etc.) fell back to the hardcoded default, "2.0.0",
  regardless of what `version.yml` actually said. Caught while cutting this
  release: `scripts/sync_version.py` correctly bumped `pyproject.toml`,
  `manifest.json`, and `server.json` to 2.0.1, but the *live* MCP manifest
  (`_build_manifest()`, which imports `__version__` directly) kept reporting
  2.0.0. Fixed to three `.parent`s.
- **Follow-up to COGNIREPO-D-C — the heartbeat file itself could still land in
  the wrong repo's `.cognirepo/`.** D-C's path-matching (`read_heartbeat_for_path`)
  correctly rejected a foreign heartbeat once read, but the file it read from
  was still chosen by `daemon._find_cognirepo_dir()` walking up from the
  current process's cwd to the nearest ancestor `.cognirepo/` — ignoring the
  actual repo path being watched. A `serve --project-dir <parent>` process
  whose cwd sat inside a child repo could walk past the child's own
  `.cognirepo/` and stamp its heartbeat there, colliding with and overwriting
  that repo's own watcher heartbeat (live E2E-100-1 retest against the merged
  D-C fix still showed doctor crediting a different repo's PID). All
  PID/heartbeat resolution in `interface/cli/daemon.py` now resolves directly
  against `core.config.paths.get_cognirepo_dir_for_repo()` (or
  `get_cognirepo_dir()` for the no-path/cwd case) — the same resolution
  FAISS/AST/graph storage already uses — and never walks ancestors.
- **Follow-up to COGNIREPO-D-B — `ast_metadata.json` still grew unbounded
  under a live watcher.** `compact_faiss()` only ever ran at the end of a full
  `index-repo` pass; the watcher's debounced incremental reindexes only ever
  appended, so a long-lived `watch`/`serve` session accumulated dead/dangling
  records with no reclamation path. `RepoFileHandler` now calls
  `_maybe_compact_faiss()` before every persist (both the debounced batch path
  and the `debounce_ms=0` synchronous path), threshold-gated (25 dead+dangling
  records) so a full index rebuild isn't paid on every keystroke-triggered save.
- **COGNIREPO-D10 — a deleted symbol's live call edges vanished instead of
  becoming an unresolved stub, and `total_symbols` drifted from the live
  index.** `file_watcher.py`'s `flush()` never called `_resolve_call_stubs()`
  or recomputed `total_symbols`, unlike the full `index_repo()` path.
  `_resolve_call_stubs()` now takes an optional scoped `names` set (batch-sized,
  not whole-graph) and `KnowledgeGraph.remove_file_nodes()` redirects a removed
  symbol's live `CALLS`/`CALLED_BY` edges onto an `unresolved=True`
  `symbol::name` stub instead of silently dropping them — matching what a full
  `index_repo()` re-run would produce.
- **COGNIREPO-D11 — `verify-index`/`doctor` were blind to uncommitted changes
  under a live watcher.** The old check compared file mtime against
  `indexed_at`, which a live watcher's own saves continuously refresh. Both now
  use `git status --porcelain` as the authoritative dirty signal (mtime kept
  only as a non-git fallback).
- **COGNIREPO-D12 — no persistent trail of watcher-driven reindex activity.**
  `flush()` only `print()`'d, invisible outside daemon mode. It now
  writes/overwrites `.cognirepo/index/last_watcher_reindex.json` every batch.
- **COGNIREPO-D-A — the MCP server served symbol lookups frozen at server-start
  state for the whole session.** `_INDEXER` / `_GRAPH` are module-level
  singletons `.load()`ed once at startup with no revalidation, and the watcher
  reindexes in a *separate process*, so the `lookup_symbol.cache_clear()` calls
  it makes never crossed the process boundary. After a `git mv` or a deleted
  function the index on disk was correct and a fresh interpreter answered
  correctly, while the long-lived server kept returning the pre-edit path —
  and `graph_stats` read the file mtime directly, certifying the stale answer
  with `index_age_minutes: 0` and `index_stale: false`. `ASTIndexer` and
  `KnowledgeGraph` now carry a `(mtime_ns, size)` disk stamp and a
  `reload_if_changed()` that reloads and clears the lookup caches; `_get_indexer()`
  / `_get_graph()` call it on every access (one `os.stat` when nothing changed).
  Reloads are refused when a `_repo_ctx()` has repointed `get_path()` at another
  repository, so a repo-scoped tool call cannot swap the default singleton's
  contents. `KnowledgeGraph.save()` now promotes `graph.pkl` with `os.replace()`
  instead of writing in place — readers take no lock, and a mid-write reader
  would otherwise see a short pickle and quarantine a healthy graph as
  `.corrupt-<ts>`. `_evict_singletons()` also clears the `lru_cache`, whose
  entries hold a strong reference to the indexer and previously made the
  eviction free nothing.
- **COGNIREPO-D-B — `ast_metadata.json` grew without bound.** `faiss_meta` is
  positional (`faiss_id` *is* the list index, and `semantic_search_code` resolves
  a hit as `faiss_meta[fid]`), so records for renamed-away or deleted symbols
  could not be popped and accumulated on every reindex — ~9% dead records and
  climbing on a medium repo. New `ASTIndexer.compact_faiss()` rebuilds the index
  and metadata from live symbols only, recovering vectors via
  `IndexIDMap2.reconstruct()` (no re-embedding) and renumbering `faiss_id`
  densely; `index_repo()` runs it before saving. `faiss_meta_stats()` reports
  live/retained/dead/dangling, and symbols citing an unreachable id now have that
  reference cleared instead of carried.
- **COGNIREPO-D-C — the heartbeat file had no per-daemon identity.** A `serve` or
  `watch` process rooted at a different tree could stamp this repo's
  `.cognirepo/watchers/heartbeat`, which is how `watch --status` printed
  "Daemon: not running" directly above "Heartbeat: OK (10s ago)" and doctor
  credited liveness (and the wrong PID) to a process watching somewhere else.
  New `read_heartbeat_for_path()` / `heartbeat_age_seconds_for_path()` match on
  the recorded `path`; `_watcher_alive()`, `watch --status`, `watch
  --ensure-running` and doctor all use them, and a heartbeat held by a foreign
  path is now reported as such rather than silently trusted.
- **COGNIREPO-D-D — six commands were advertised in `--help` but rejected by
  argparse.** `mcp-setup`, `episodic-search`, `lookup-symbol`, `who-calls`,
  `subgraph` and `graph-stats` all exited 2 with "invalid choice". They are now
  registered and dispatch to the same functions the MCP tools use, so the CLI and
  MCP surfaces cannot drift.
- **COGNIREPO-D-E — a stopped watcher left its PID file behind.** `watch --stop`
  sends SIGTERM, but nothing installed a handler in the daemonized process, so
  Python's default killed it outright: `stop_fn()`'s final flush never ran and
  `.cognirepo/watchers/<pid>.json` outlived the daemon. The watcher now
  translates SIGTERM into the `KeyboardInterrupt` its loop already handles and
  removes both its PID file and its own heartbeat in a `finally`.
- **COGNIREPO-D-F — `doctor` claimed docs were unindexed on every ChromaDB
  project.** The doc-chunk check counted rows in `memory/semantic_metadata.json`,
  a file only the *local* FAISS backend writes. With `vector_backend: "chroma"`
  (the `cognirepo init` default) the chunks live in ChromaDB and that file stays
  `[]`, so the warning "repo has docs but no doc chunks are indexed" was
  permanent no matter how often you re-indexed — while the docs were ingested and
  searchable the whole time. `DocIngester` now writes a backend-agnostic receipt
  to `.cognirepo/index/doc_ingest.json` and doctor reads that, falling back to
  the old count for indexes built before the receipt existed.
- **COGNIREPO-D13 — concurrent index writes could crash the watcher or promote
  truncated JSON.** `ASTIndexer._atomic_json_dump()` derived its scratch filename
  from the target path (`ast_index.json.tmp`), so every concurrent writer — two
  watcher flush threads, a second `cognirepo serve`, or the background
  `index-repo --changed-only` that `graph_stats` spawns — shared one file. The
  loser of the rename race raised `FileNotFoundError`; worse, an interleaved
  `open(tmp, "w")` truncated a file another writer was mid-`json.dump()` into, and
  that partial JSON was then `os.replace()`d into place. Scratch files now come
  from `tempfile.mkstemp()` and are unlinked if the write fails. `ASTIndexer.save()`
  additionally holds `store_lock()` across the whole group (`ast_index.json`,
  `ast.index`, `ast_metadata.json`, `manifest.json`) so two processes cannot
  interleave their renames and leave `manifest.json`'s checksums describing a
  different index than the one on disk — `KnowledgeGraph.save()` has always taken
  this lock; `ASTIndexer.save()` did not. `load()` sweeps scratch files stranded
  by a hard kill, including the legacy fixed-name `.tmp`.
- **COGNIREPO-D14 — `graph_stats` reported two clocks in one payload.**
  `indexed_at` was stamped only by a full `index_repo()` run, never by the
  watcher's incremental `save()`, so a repo kept current by the watcher returned
  an hours-old `last_indexed` alongside `index_age_minutes: 0`. `save()` now
  stamps `indexed_at` on every persist, and a new `full_indexed_at` field carries
  the last complete sweep separately. `graph_stats` returns both, plus
  `watcher_alive`.
- **COGNIREPO-D15 — overlapping watcher flushes; a failed save abandoned the
  batch.** `threading.Timer.cancel()` is a no-op once the timer has fired, so a
  burst outlasting the debounce window scheduled a second `flush()` while the
  first was still inside the seconds-long index+save section; both threads then
  mutated shared `indexer.index_data` / `graph.G` and called `save()` at once.
  `flush()` is now serialized by a dedicated lock (as is the `debounce_ms=0`
  synchronous path). Separately, `indexer.save()` sat outside any handler, so a
  raise from it skipped `graph.save()`, the D12 audit trail, episodic
  `mark_stale()`, and `invalidate_hybrid_cache()` — leaving the graph, index and
  retrieval cache mutually inconsistent with no record. Each step is now
  independently guarded, and `last_watcher_reindex.json` gained an `error` field
  so a partially-applied batch is no longer indistinguishable from a clean one.
- **COGNIREPO-D16 — `_watcher_alive()` was hardwired to `False`.** It read
  `.cognirepo/watcher.pid`, a path nothing in the codebase has ever written (the
  daemon registers under `.cognirepo/watchers/<pid>.json`). The
  "a live watcher means the index is not stale" guard in `graph_stats` was
  therefore dead, letting it spawn a competing `index-repo --changed-only`
  against a repo an active watcher was already writing — feeding D13 a third
  concurrent writer. Now reads the heartbeat that `run_watcher_with_crash_guard()`
  refreshes for both the daemon and the in-process auto-watcher, with the PID
  registry as fallback.

### Removed
- **`interface.cli.docs_index` backward-compat shim** — deleted. It re-exported
  `intelligence.indexer.docs_index` and had warned `DeprecationWarning: ... Removed in v2.0`
  since the v2.0.0 restructure; no in-repo code imported it anymore. Update any external
  `from interface.cli.docs_index import ...` to `from intelligence.indexer.docs_index import ...`.

---

## [2.0.0] — 2026-07-02

### Changed
- **Depth-oriented package restructure** — flat 14-package layout replaced with a
  6-layer dependency hierarchy enforced by `scripts/check_circular_deps.py`:
  `core/ → data/ → intelligence/ → interface/ → ops/ → (cli top-level consumer)`.
  Eliminates accidental upward coupling; hard circular-dep violations drop from 16
  (pre-refactor) to 0.
- **Import namespace**: all packages now live under their layer prefix
  (`from core.config import ...`, `from data.memory import ...`, etc.).
- **Entry point updated**: `cognirepo` CLI now resolves to `interface.cli.main:main`.
- **Bandit scan paths** updated to new layer structure in `.github/workflows/security.yml`.
- **`intelligence/indexer/docs_index.py`** moved from `cli/` to `intelligence/indexer/`
  to break the orchestrator→cli upward import.
- **`core/probes.py`** (was `cron/probes.py`) and **`core/metrics.py`** (was
  `server/metrics.py`) moved to `core/` to break data→ops and data→interface upward deps.
- **`docs_index.DocsIndex.answer()`** early-exits before loading the embedding model
  when the index is empty — fixes ImportError when fastembed is not installed.

### Added
- `IMPROVEMENTS.md` — documents two deferred items: behaviour_tracker upward callback
  extraction and four MCP tools missing from `_build_manifest()`.
- `scripts/build_import_graph.py` — AST-based import graph builder with
  toplevel/lazy/type_check classification.
- `scripts/rewrite_imports.py` — AST-guided import rewriter (no false positives on
  comments or string literals).
- `scripts/check_circular_deps.py` — layer cycle verifier; only flags toplevel imports.

### BREAKING CHANGES
All old top-level import paths (`memory`, `graph`, `indexer`, `retrieval`,
`orchestrator`, `tools`, `server`, `adapters`, `cli`, `cron`, `config`,
`security`, `vector_db`, `_bm25`) have been **removed**, not shimmed. Code that
imports `from memory.semantic_memory import SemanticMemory`, `import tools`,
etc. will now fail with `ModuleNotFoundError`, not a `DeprecationWarning`. No
`sys.modules` compatibility layer was implemented — an earlier draft of this
changelog claimed one existed; it did not, and rather than add one, the old
paths were removed outright to avoid shipping a redirect layer nobody
verified. Update all imports to the new layer-prefixed paths (e.g.
`from data.memory.semantic_memory import SemanticMemory`,
`from interface.tools import ...`). MCP tool surface (34 tools, signatures) is
unchanged — only Python import paths are affected.

---

## [1.1.3] — 2026-06-17

### Fixed
- **Benchmark symbol probe on external repos** — `_BENCHMARK_SYMBOLS` was hardcoded to CogniRepo's own symbols; running against flask/fastapi/celery returned `symbol_hit_rate: 0.0` because those symbols don't exist in external repos. Now samples 5 symbols from the target repo's own AST reverse index via `_sample_repo_symbols()`; falls back to the hardcoded list only if the index is empty (`tools/benchmark.py`)
- **Benchmark precision golden set ignores repo-specific files** — `measure_precision_at_k()` and `measure_latency()` always loaded `tests/fixtures/benchmark_golden.json` (CogniRepo-specific queries/patterns), producing `precision_queries_tested: 0` for easy repos and `precision@k: 0%` for celery. Now checks for `benchmark_golden_{repo_name}.json` first; falls back to the generic file if no repo-specific set exists (`tools/benchmark.py`)
- **`server/manifest.json` missing 2 tools** — `find_symbol_path` and `get_service_endpoints` were registered via `@mcp.tool()` in `server/mcp_server.py` (lines 1318, 1349) but absent from the manifest; tool count was 32 instead of 34. Both entries added with full parameter schemas

### Changed
- **CHANGELOG [1.1.0] duplicate section headers** — consolidated two `### Added` and two `### Fixed` headers into one each; all items preserved, no history rewritten

### Docs
- **`docs/ARCHITECTURE.md`** — corrected retrieval section from "four signals" to 3-signal weighted merge (vector + graph + behaviour); BM25 role clarified as episodic side-channel and embedding-failure fallback; node types updated with SESSION, USER_ACTION, MEMORY; edge types updated to match real `EdgeType` constants (RELATES_TO, DEFINED_IN, CALLED_BY, CALLS, QUERIED_WITH, CO_OCCURS, IMPORTS, INHERITS, EXPOSES, CALLS_ENDPOINT), replacing stale CONTAINS / USES / RELATED_TO entries
- **`docs/architecture/graph.md`** — added missing `CALLS` edge type (internal reverse edge); removed `SIMILAR_TO` (not defined in code); removed accidental trailing `CALLS` text artefact after closing code fence
- **`docs/CONFIGURATION.md`** — rewrote model config example from flat `{fast_model, smart_model}` schema to real four-tier `QUICK/STANDARD/COMPLEX/EXPERT` registry; corrected storage layout filenames to match code (`semantic.index`, `memory/semantic_metadata.json`, `memory/episodic.json`, `index/ast_index.json`); added missing `retrieval_weights`, `idle_ttl_seconds`, `episodic_max_events`, and `indexing.skip_dirs/unskip_dirs` fields
- **`docs/architecture/SPECIFICATION.md`** — corrected storage layout filenames (`faiss.index` → `semantic.index`, `metadata.json` → `memory/semantic_metadata.json`, `episodic/episodic.json` → `memory/episodic.json`, added `ast_metadata.json`)
- **`docs/CONTRIBUTING.md`** (in `docs/`) — replaced stale content (wrong paths `mcp/tools/`, `mcp/registry.py`) with redirect stub pointing to root `CONTRIBUTING.md` and `docs/DEVELOPER_GUIDE.md`
- **`docs/CLI.md`** — added cross-link to `docs/CLI_REFERENCE.md`
- **`docs/CLI_REFERENCE.md`** — added cross-link to `docs/CLI.md`; added missing commands: `setup`, `migrate-config`, `ask`, `benchmark`, `search-docs`, `log-episode`, `history`, `seed`, `sessions`, `watch`, `user-prefs`
- **`docs/FEATURES.md`** — corrected tool count from 32 to 34 in section 14 documentation table
- **`docs/USAGE.md`** — marked `org_search` as deprecated in tool table; `org_wide_search` listed as preferred

### Fixed
- **`scripts/sync_version.py`** — now also syncs `server.json packages[0].version` (previously only updated top-level `version` field, leaving `packages[0].version` stale)
- **`server.json`** — `packages[0].version` updated to `1.2.3` (was `1.1.1`, one release behind)
- **Hardcoded fallback version strings** updated from `"1.1.1"` → `"1.2.3"` in `config/version.py` and `cli/__init__.py`

### Changed
- **`docs/assets/`** — removed three text-content placeholder files (`claude-desktop-placeholder.png`, `cursor-placeholder.png`, `demo-placeholder.png`); none were referenced in any doc

---

## [1.1.2] — 2026-06-15

### Added
- **`glama.json`** — Glama MCP registry descriptor at repo root; all 34 MCP tools listed with `inputSchema` (Glama spec) instead of `parameters`; includes `$schema`, `name`, `description`, `license`, `homepage`, and `repository` fields for registry discovery at glama.ai/mcp

---

## [1.1.1] — 2026-06-14

### Added
- **`version.yml`** — single source of truth for version, name, description, author, repo URL, and MCP metadata; all code and static artifacts derive from it
- **`config/version.py`** — runtime module that reads `version.yml`; replaces hardcoded strings in `server/mcp_server.py` and `cli/__init__.py`
- **`scripts/sync_version.py`** — propagates `version.yml` → `pyproject.toml`, `server/manifest.json`, `server.json`; supports `--check` flag for CI drift detection
- **MCP registry entry (`server.json`)** — `$schema`, `title`, `repository`, and `packages[].packageArguments` fields added for MCP registry compatibility
- **README** — added `mcp-name` header, GitHub Stars badge, project banner image, and streamlined architecture section to use diagram image

### Changed
- `cli/__init__.py` — falls back to `config.version` when `importlib.metadata` is unavailable (editable installs)
- `server/mcp_server.py` — `_build_manifest()` version sourced from `config.version.__version__` (no more hardcoded string)
- `docs/ARCHITECTURE.md` — ASCII art diagram replaced with `cognirepo-workflow.png`

---

## [1.1.0] — 2026-06-11

### Added
- **`cognirepo org rewire` CLI command** — re-runs cross-service CALLS_API detection for every indexed org repo; repairs edges missed when services were indexed in the wrong order
- **`org_dependencies` parent rollup** — called from an org parent, now returns `service_topology` with the children's CALLS_API call chain (e.g. client → npci-service → bank-service), including caller function and endpoint pattern
- **`org_wide_search` transparency** — returns `{results, count, repos_searched, repos_skipped}` so a child repo missing from results is visible (was: silent)
- **`who_calls` coverage honesty** — when the static call graph returns ≤2 callers, the grep fallback is merged in and a `coverage_note` warns that dynamic/interface dispatch may be missed
- **Service port auto-detection** — `cognirepo init`/wizard detect `server.port` (Spring), YAML `port:`, and `.env` `PORT=` and store it on the org-graph node; surfaced via `get_agent_bootstrap` child_services
- **`indexing.unskip_dirs` config** — un-skip default-skipped directories per repo (companion to `skip_dirs`)
- **`queried_symbols` + `recently_modified_files`** in session brief — replaces the misleading `hot_symbols` label (kept as deprecated alias until 1.2)
- **Doctor checks 18–20** — AST index JSON validity, doc-index populated, org CALLS_API edges present
- **Subgraph `resolved_to`** — fuzzy name resolution now scans all `::Name` suffixed nodes ranked by degree, so `subgraph("GenericAPIServer")` resolves file-qualified keys
- **`get_agent_bootstrap()` MCP tool** — single-call session start replacing 4-call sequence; ~300 tokens vs ~900
- **`supersede_learning()` MCP tool** — deprecate and replace an outdated memory entry in one call
- **Behaviour tracking opt-in** — wizard now asks during `cognirepo setup`; off by default; `behaviour.json` encrypted when encryption is enabled
- **Behaviour query recording** — `context_pack`, `lookup_symbol`, `who_calls`, `semantic_search_code`, `episodic_search` now record to behaviour tracker (when opted in)
- **Auto-summarize interaction style** — triggers every 10 queries automatically
- **`autosave_context` wizard step** — cross-agent handoff now asked during setup (default: on)
- **`DEFAULT_MODELS_BY_PROVIDER`** in `orchestrator/classifier.py` — single source for model names

### Fixed
- **AST index corruption on large repos** — `ast_index.json`/`ast_metadata.json` writes are now atomic (tmp + `os.replace` + fsync); corrupt files are renamed `.corrupt` and self-heal on load instead of crashing `cognirepo summarize`
- **`context_pack` empty on Kubernetes-style repos** — `staging/` removed from default skip dirs (it holds real first-party source in k8s); re-add per repo via `indexing.skip_dirs` if needed
- **`context_pack` BM25 noise** — relative-score gate drops sections below 0.5× the best hit's score (tunable via `COGNIREPO_REL_NOISE_RATIO`)
- **Subgraph memory blowup** — `subgraph_around()` uses a bounded BFS (caps enforced *during* expansion, hub nodes with degree > 500 skipped) instead of materializing the full `nx.ego_graph`; responses capped at ~30k chars. A single `subgraph(depth=3)` can no longer inflate RSS past the circuit-breaker limit
- **Stale auto-reindex never firing** — trigger now fires on age-based staleness when the git-SHA comparison is inconclusive; reindex lock acquired atomically (`open(…, "x")`); orphaned locks (>30 min) cleared; dead `watcher.pid` no longer suppresses staleness
- **Go structs/interfaces missing from index** — `type_spec` added to tree-sitter class types; `architecture_overview` now shows `Scheduler`, `Kubelet`, etc. for Go repos
- **`search_docs` placeholder noise** — score-0.0 filler results dropped, duplicates removed by normalized text, and empty results return `status: "no_doc_matches"` with a reindex hint
- **CALLS_API edges lost to indexing order** — after `index-repo` writes a repo's endpoints, siblings indexed earlier are automatically re-wired against it
- **Memory duplicates** — `store_memory` and the learning store dedupe identical (whitespace-normalized) text, returning the existing entry instead of storing it again
- **Vendor noise in `architecture_overview`** — `vendor/`, `third_party/`, `node_modules/` excluded from "Top packages" and key class/function ranking
- **`dependency_graph("celery")`** — bare module/package names now resolve to `<m>.py` / `<m>/__init__.py` / `src/<m>/…` automatically
- **`get_error_patterns` run-on hints** — adds structured `suggested_command` + `generic_hint` fields alongside the combined `prevention_hint`
- **Cross-process memory freshness** — `LocalVectorDB` reloads the FAISS index + metadata when another process wrote them (mtime check before searches); long-lived MCP servers no longer serve a stale snapshot
- **`.env` template shipped an ACTIVE 2 GB circuit-breaker cap** — `cognirepo init` copied `.env.example` with `COGNIREPO_CB_RSS_LIMIT_MB=2000` uncommented, capping every initialized project at 2 GB RSS and causing the recurring breaker trips in benchmark/subgraph/store_memory. Circuit-breaker values in the template are now commented out (smart 80%-of-RAM default applies)
- **`.env` resolved from the wrong directory** — `load_dotenv()` in the CLI, MCP server, and prune cron resolved `.env` relative to the *package source file*, not the user's project: an editable/dev checkout's `.env` leaked into every command machine-wide, and pip users' project `.env` was never loaded. Now uses `find_dotenv(usecwd=True)`
- **Encryption flag read from the wrong repo** — `get_storage_config()` read `.cognirepo/config.json` relative to bare CWD instead of the active repo context (`_CTX_DIR`); context-switched saves (org indexing) wrote graph/metadata plaintext while the owning config said `encrypt: true`, making every later load fail decryption and silently start with an EMPTY graph (observed: 76k-node kubernetes graph reported 0 nodes). Now resolves via `config.paths.get_path`; loads also self-heal by attempting plaintext when decryption fails (re-encrypted on next save)
- **Benchmark crashed under breaker pressure** — steps 2–7 of `run_benchmark()` were unguarded (`CircuitOpenError` traceback at memory-recall); now abort gracefully with the partial token-reduction result, and the CLI no longer KeyErrors printing an aborted report
- **`graph_stats` staleness coherence** — `index_stale` no longer reports `true` when git HEAD matches the last-indexed SHA (old by age but content-current); reindex triggers verified live: new commit → `stale_reindexing_triggered: true`
- **Segfault at end of large-repo indexing (doc ingestion)** — reproduced on moby: chromadb 1.5.8's Rust core hits infinite recursion (native stack overflow) merely *opening* a large/poisoned chroma store (`Collection.count()` at adapter init), killing the whole `index-repo` run after a 30-minute embed pass. Three-part fix: (1) doc ingestion now runs in an isolated subprocess (`python -m indexer.doc_ingester`) so a native crash can never kill the index run; (2) crash-evidence self-heal — a `.opening` sentinel left by a crashed open makes the next open quarantine the poisoned store to `chroma.corrupt-<ts>` (kept, not deleted) and start fresh, with one automatic retry; (3) the duplicate DocIngester invocation inside `index_repo()` removed (every entry point calls it explicitly after `free_large_objects()`), which also stops doc chunks being stored twice; chunk embedding is now one streamed batch pass with text-level dedup instead of thousands of individual ONNX calls
- **`.env.example` missing from wheels** — the template lived at the repo root, which setuptools package-data cannot include, so pip/pipx installs shipped no template and `cognirepo init` silently skipped `.env` creation. The template now also lives at `cognirepo/.env.example` (shipped in the wheel, verified via scratch-venv install; a test keeps both copies in sync), and `init` prints a clear note instead of silently skipping when no template is found
- **fastembed migration** — removed all `model.encode()` calls across 11 files; replaced with `model.embed()` generator API; no more CUDA/nvidia packages on `pip install cognirepo`
- **`get_children()` always returning empty** — `direction == "reverse"` → `direction == "forward"` in org_graph
- **Episodic type bug** — `log_event` was called with dict as first arg; now correctly passes `event=str, metadata=dict`
- **Org graph race condition** — `save()` re-reads disk state within file lock before writing (last-write-wins → additive merge)
- **BFS O(n) queue** — `list.pop(0)` → `collections.deque.popleft()` in 3 locations
- **`context_pack` response shape** — always returns `{query, status, token_count, sections, truncated}`; no more 3 different shapes
- **`who_calls` response shape** — always returns `{local_callers, cross_repo_callers, truncated}`
- **`org_dependencies` response bloat** — removed redundant `graph.to_dict()` field (~30% smaller)
- **`prime_session` text limits** — architecture truncation raised from 200 → 600 chars; removed stale `known_blind_spots`

### Changed
- **`pip install cognirepo`** — no longer pulls PyTorch/CUDA; fastembed/ONNX only (~50MB vs ~1.5GB)
- **Doctor** — checks for all 34 registered MCP tools (was 30); adds `find_symbol_path` and `get_service_endpoints` (microservice KG wiring)
- **`org_wide_search` docstring** — marked as PRIMARY cross-repo tool; `org_search` marked as DEPRECATED fallback
- **`behaviour.json`** — now encrypted/decrypted using same Fernet key as `graph.pkl` when encryption is on
- **`BehaviourTracker`** — receives `db_adapter` injection; feedback scores propagate to vector store; temporal decay on relevance scores (`old * 0.95 + 0.1`)

### Docs
- `docs/MCP_TOOLS.md` — all 34 tools documented
- `MANUAL_TEST_SUITE.md` — 39-test manual test suite with prompts and result blocks
- `README.md` — corrected install command (removed `cpu` extra)
- `CLAUDE.md` — stack updated to fastembed/ONNX, argparse

---

## [1.0.0] — 2026-04-26

### Added

- **`cognirepo setup`** — one-command onboarding: init + index + writes MCP configs for Claude, Cursor, VS Code
- **`get_last_context()` MCP tool** — reads `~/.cognirepo/<repo>/last_context.json`; second agent resumes where first left off
- **`get_session_brief()` MCP tool** — returns architecture summary, hot symbols, entry points, index health; call at session start
- **`cognirepo ask` (local-only mode)** — ⚠️ planned — not yet available in this release; command prints a "not yet available" message
- **Cursor MDC rules** — `.cursor/rules/cognirepo.mdc` with `alwaysApply: true`, session-start sequence, NEVER directives
- **VS Code MCP config** — `.vscode/mcp.json` + `.vscode/mcp.json.example` for VS Code / GitHub Copilot integration
- **`docs/USAGE.md`** — Cursor Integration, VS Code MCP Setup, GitHub Copilot Integration sections
- **precision@k benchmark** — `measure_precision_at_k()` + `measure_latency()` in `tools/benchmark.py`
- **20-entry golden test set** — `tests/fixtures/benchmark_golden.json` for CogniRepo self-benchmark
- **External repo golden sets** — `benchmark_golden_{flask,fastapi,celery,ansible}.json`
- **`docs/METRICS.md`** — External Repo Validation section with measured numbers (flask/fastapi/celery/ansible)
- **Index build timing** — `cognirepo index-repo` prints symbol count, file count, elapsed time, peak RSS delta
- **`cognirepo doctor` checks 11–14** — venv pollution, filelock/tiktoken importable, sentence-transformers importable, MCP tool schemas
- **AST index staleness warning** — doctor warns if index is > 24h old
- **`_REGISTERED_TOOLS`** — exported set in `server/mcp_server.py` for doctor validation

### Changed

- **Install size ~75% smaller** — `anthropic`, `google-generativeai`, `google-genai`, `openai` moved to `[providers]` optional extra; MCP-only users no longer need model SDKs
- **CPU embeddings by default** — `sentence-transformers[cpu]` is now the default; `[gpu]` extra for GPU users
- **`cognirepo doctor` exit codes** — `0`=healthy, `1`=warnings only, `2`=any error (was: exit N = error count)
- **`_cmd_prime()` extracted** — body moved to `tools/prime_session.py`; CLI and MCP tool share the same implementation
- **`docs/USAGE.md`** — table of contents updated; install section leads with `pip install 'cognirepo[cpu,languages]'`
- **README** — headline reframed as "Persistent Institutional Memory"; 5-minute quickstart with `cognirepo setup`; measured external benchmark table added
- **`pyproject.toml`** — `Development Status` → `5 - Production/Stable`; coverage `fail_under` gate held at 50 (matches CI `--cov-fail-under=50`; current measured coverage ~57%)

### Fixed

- **`org_graph.py` concurrent writes** — added `_org_lock()` using `~/.cognirepo/org_graph.lock`; Fernet encrypt/decrypt on load/save
- **`config/lock.py`** — removed silent `_NoOpLock` fallback; now raises `ImportError` with actionable install hint
- **`episodic_bm25_filter` time_range** — BM25 now rebuilt from filtered events when `time_range` is active; was searching wrong event set
- **`to_undirected()` performance** — cached in `HybridRetriever.__init__`; was O(V+E) × 20 per query
- **Concurrent cache miss amplification** — `_IN_FLIGHT` dict + `threading.Event` dedup; N concurrent misses → 1 retrieve call
- **`lookup_symbol(include_org=True)` thread-safety** (`server/mcp_server.py`) — replaced process-wide globals with `_CTX_DIR.set()` / `_CTX_DIR.reset()` ContextVar pattern; eliminates race under concurrent MCP calls
- **`_who_calls_dynamic_fallback` repo root** (`server/mcp_server.py`) — grep fallback now receives explicit `repo_root` from `_repo_ctx`; correct directory used when `repo_path` is specified
- **Test suite cross-contamination** — eliminated all `sys.modules` pollution between test files; full suite: **702 passed, 14 skipped, 2 xfailed, 0 failures**

### Also in 1.0.0 (internal sprint additions)

- **AST FAISS in hybrid retrieval** (`retrieval/hybrid.py`) — `_ast_faiss_retrieve()` enables cold-start retrieval without pre-stored semantic memories
- **`repo_path` parameter on all MCP tools** — all 32 tools accept `repo_path: str | None`; enables single server process to serve multiple repos without cross-repo data leaks
- **`_repo_ctx()` context manager** — thread-safe per-call repo scope switching via ContextVar
- **Idle resource eviction** (`server/idle_manager.py`) — evicts embedding model, KnowledgeGraph, ASTIndexer after configurable idle TTL (default 10 min); frees ~400 MB+
- **CI test workflow** (`.github/workflows/ci.yml`) — pytest on Python 3.11 and 3.12; bootstraps `.cognirepo` index before suite; `--cov-fail-under=50`
- **`pytest-cov`** in dev extras; CI uploads HTML artifact; coverage fail-under gate
- **`GET /status/detailed`** REST endpoint — full diagnostics JSON (uptime, FAISS size, graph stats, circuit breaker)
- **`deploy/grafana/cognirepo.json`** — pre-built Grafana 10 dashboard (HTTP rate, latency p50/p95, FAISS vectors, graph nodes/edges)
- **`publish.yml`** migrated to OIDC trusted publishing; `wheel-smoke` job added between build and publish
- **`docs/CLI.md`** — full interactive REPL reference

---

## [0.6.0] — 2026-04-24

### Added
- **`.env` seeded on `cognirepo init`** (`cli/init_project.py`) — `.env.example` is now shipped as package data and automatically copied to `.env` on first init, so users discover circuit-breaker and API-key variables without reading docs.
- **`.env.example` in package data** (`pyproject.toml`) — included via `[tool.setuptools.package-data]` so the template is present in pip-installed wheels.
- **Cross-repository discovery and retrieval** — Allows an agent to query findings, symbols, and context from other repos in the same local organization.
- **Project-scoped shared memory** — Hierarchical organization/project structure with shared FAISS stores.
- **Local hierarchical summarization** — Zero-API tree-based summaries of files, directories, and the entire repository.

### Fixed
- **Confidence gate in `context_pack`** (`tools/context_pack.py`) — Now uses `final_score` instead of `vector_score`. This allows high-quality AST and Graph matches to pass even when the FAISS index is empty (e.g. in CI or newly indexed repos).
- **Infinite loop in project init tests** (`tests/test_ftx.py`) — Narrowed the scope of `builtins.open` mock and improved helper isolation to prevent recursive init calls and timeouts.
- **`IsADirectoryError` during init** (`cli/init_project.py`) — Added `is_file()` safety check when seeding `.env` from template.
- **Dependency declarations** (`pyproject.toml`) — Moved `fastapi`, `uvicorn`, and `httpx` to core dependencies. Ensures post-release verification tests pass and metrics server is functional out-of-the-box.
- **Tree-sitter `_walk_ts` — decorators and tags** (`indexer/ast_indexer.py`) — `_walk_ts` now extracts decorator names for both FUNCTION and CLASS nodes via `_ts_decorators()`. Previously all decorator information was silently dropped when tree-sitter ran (the default path), meaning `@property`, `@classmethod`, `@app.route`, etc. were invisible to FAISS embed text, the reverse index, and the graph.
- **Tree-sitter `_walk_ts` — base classes and INHERITS edges** — `_ts_bases()` added; CLASS nodes now populate `bases`. Consequently `EdgeType.INHERITS` edges are correctly written to the knowledge graph for the first time when tree-sitter-python is installed. Previously zero INHERITS edges existed in the default configuration.
- **Tree-sitter `_walk_ts` — CLASS docstring always empty** — `_ts_docstring()` is now called for CLASS nodes; the hardcoded `"docstring": ""` is removed.
- **CONSTANT / VARIABLE / TYPED_FIELD / LAMBDA absent from default index** (`indexer/ast_indexer.py`) — `_parse_file` now runs stdlib-ast after tree-sitter for Python files and merges the results: tree-sitter supplies FUNCTION/CLASS (richer call graph), stdlib-ast supplies CONSTANT/VARIABLE/TYPED_FIELD/LAMBDA (which tree-sitter `_walk_ts` never emitted). Module-level constants, type aliases, and dataclass fields are now indexed.
- **Lambda dedup bug** (`indexer/ast_indexer.py`) — deduplication now uses a priority map (`LAMBDA > CONSTANT/VARIABLE`) so lambda-assignment symbols are no longer silently dropped by the first-seen `(name, start_line)` key.
- **Bare relative imports skipped** (`indexer/ast_indexer.py`) — `_extract_imports_py` now handles `from . import X` (where `node.module is None`) by emitting one IMPORTS entry per name. Previously these were silently dropped.
- **Stale graph nodes on re-index** (`indexer/ast_indexer.py`) — `index_file()` now calls `graph.remove_file_nodes(rel_path)` before re-parsing, so deleted or renamed symbols no longer accumulate as orphan nodes with stale edges.
- **`file_summary` entries invisible to code retrieval** (`retrieval/hybrid.py`) — `_ast_faiss_retrieve` no longer skips entries with `source == "file_summary"`. File-level summary vectors now participate in hybrid retrieval, enabling "what does X.py do?" queries to return direct hits.
- **`lookup_symbol(include_org=True)` cross-repo `ASTIndexer()` TypeError** (`server/mcp_server.py`) — `ASTIndexer()` requires a `KnowledgeGraph` argument; the cross-repo path was calling it with no args, causing a `TypeError` on any org-scoped lookup. Fixed by passing a fresh `KnowledgeGraph()` instance.
- **Arrow functions and `const foo = () => ...` missed** (`indexer/ast_indexer.py`) — added `arrow_function` and `function_signature` to `_TS_FUNCTION_TYPES`; added a `lexical_declaration` / `variable_declarator` branch in `_walk_ts` to capture JS/TS arrow-function assignments by variable name.

### Changed
- **`cognirepo ask` removed from active CLI** (`cli/main.py`) — command now prints a clear "not yet available" message directing users to the MCP tools. The multi-model orchestrator is not functional in this release; shipping a silent no-op would mislead users. Will be re-enabled in a future release once the orchestrator is complete.
- **`.env.example` API key comment updated** — removed `NOT-FUNCTIONAL-YET` annotation; comment now accurately states keys are reserved for the future `cognirepo ask` command.
- **Summarizer engine architecture** — Fully transitioned to local-only summarization using AST index, removing previous LLM routing logic.


---

## [0.5.0] — 2026-04-09

### Added

- **Sprint 3.2** — `orchestrator/model_adapters/local_adapter.py`: zero-API QUICK-tier resolver. Raises `NoLocalAnswer` to promote queries to STANDARD. Provider fallback chain in `_dispatch_with_fallback()` with retry on `UNAVAILABLE`/`DEADLINE_EXCEEDED`.
- **Sprint 3.4** — `cli/repl/agents_panel.py`: `AgentRegistry` (thread-safe), `SubAgent` dataclass, `render_agents_panel()` Rich panel (greyed-out dim style), `stream_agents_panel()` at 10 Hz.
- **Sprint 3.4** — `/agents` slash command: lists sub-agent sessions, supports `cancel <id>`. `/status` shows active sub-agents when multi-agent is enabled.
- **Sprint 3.4** — EXPERT-tier REPL queries fire a background gRPC sub-agent; results stored in `session["sub_queries"]`.
- **Sprint 3.1** — `cognirepo migrate-config` command: renames legacy tier keys in `config.json` in-place with `.bak` backup.

### Changed

- **Sprint 3.1** — Classifier tier names: FAST→STANDARD, BALANCED→COMPLEX, DEEP→EXPERT. Old keys detected in `config.json` raise `ConfigMigrationError`.
- **Sprint 3.2** — Default model map: QUICK tier now routes to `local/local-resolver` (zero-API).
- **Sprint 3.3** — `client.sub_query()` default `target_tier` changed from `"FAST"` to `"STANDARD"`.

### Fixed

- **Sprint 3.2** — `test_fallback_chain.py`: test isolation bug where `sys.modules.setdefault` + `hasattr(MagicMock)` always evaluated True, preventing real `ModelCallError` stub from being installed.

---

## [0.4.0] — 2026-03-31

### Added

- **Sprint 2.1** — Rich REPL facelift: `RichUI` with panels, syntax highlighting, and `StdlibUI` fallback.
- **Sprint 2.2** — Embedded docs FAISS index (`cli/docs_index.py`): markdown chunking, mtime-based staleness, confidence threshold 0.6. Classifier `docs_query` override routes CogniRepo usage questions to QUICK tier.
- **Sprint 2.3** — CLI config file (`~/.cognirepo/cli_config.toml`): `[ui]`, `[model]`, `[session]` sections. Session persistence: auto-save on every exchange. `/save`, `/load`, `/index-repo` slash commands.
- **Sprint 2.4** — Zero-friction init: Cursor (`.cursor/mcp.json`) and VS Code (`.vscode/mcp.json`) auto-config generated by `cognirepo init`. Wizard extended with Cursor/VS Code targets.

---

## [0.3.0] — 2026-03-27

### Added

- **Sprint 1** — MIT headers on all source files.
- **Sprint 1** — `LICENSE`, `NOTICE`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`.
- **Sprint 1** — `cognirepo doctor` command with health checks and verbose output.
- **Sprint 1** — Encryption at rest (Fernet AES-128-CBC), secrets stored in OS keychain.
- **Sprint 1** — CI security gates: Bandit (HIGH severity), TruffleHog (verified secrets), Trivy (CRITICAL/HIGH CVEs), Snyk (CRITICAL dep vulnerabilities).

---

## [0.2.0] — 2026-04-08

### Fixed

- **Task 1.1** — Declared `rank-bm25>=0.2.2` as a hard dependency in `pyproject.toml`; `episodic_search` no longer raises `ModuleNotFoundError` on a fresh install.
- **Task 1.2** — Removed `print()` from `memory/semantic_memory.py` (replaced with `logger.debug`); also fixed `memory/embeddings.py` and `retrieval/vector_search.py`. Added `scripts/check_no_stdout_pollution.py` CI guard that fails on any stdout-going `print()` in MCP-critical modules.
- **Task 1.3** — `orchestrator/session.py` no longer captures `.cognirepo/sessions` at module-load time; all path resolution is now lazy via `config.paths.get_path()`, so `--project-dir` and `COGNIREPO_DIR` are correctly honoured for session storage.
- **Task 1.4** — `cron/prune_memory.py` FAISS rebuild now writes to the configured project path (via `config.paths.get_path("vector_db/semantic.index")`) instead of a hard-coded relative `./vector_db/` path.

### Added

- **Task 1.1** — `scripts/check_no_stdout_pollution.py` CI guard (MCP framing safety).
- **Task 2.3** — `docs/architecture/graph.md` — edge type glossary with example queries per type.
- **Task 2.5** — `docs/architecture/retrieval.md` — canonical 3-signal pipeline diagram. Four Mermaid `.mmd` source files committed; `scripts/build_diagrams.sh` generates PNGs via `mmdc`.
- **Task 3.3** — `COGNIREPO_GLOBAL_DIR` env var for redirecting global storage (test isolation + containers).
- **Task 4.1** — Multi-platform matrix smoke test (Ubuntu / macOS / Windows × Python 3.11/3.12). `scripts/smoke_test.sh` + `scripts/smoke_test.ps1` added.

### Changed

- **Task 3.1** — `test_api.py` now actually runs (was silently skipped due to password mismatch). Fixed `auth_headers` fixture to use `test_password` from conftest. Removed `--ignore=tests/test_api.py` from the main CI pytest step and removed `|| true` from the separate API step (replaced with stdout-pollution guard). All 26 API tests pass.
- **Task 3.2** — `config/paths.py`: added `set_global_dir()` / `get_global_dir()` override so tests redirect `user_memory` writes to tmp; also respects `COGNIREPO_GLOBAL_DIR` env var. Conftest updated to call `set_global_dir()`. `tests/test_isolation.py` added.
- **Task 3.3** — `cli/daemon.py`: moved `import fcntl` from module-level to inside the two functions that use it (lazy import). Added platform guard to the `watch` command handler: non-Linux gets a friendly message + exit code 2. `tests/test_cli_daemon.py` added.
- **Task 3.4** — `cli/init_project.py`: removed the "Index this repo now? (Y/n)" prompt. `init` now runs index-repo automatically by default; `--no-index` flag skips it. Progress message shown during indexing; tqdm used when available. `tests/test_e2e_init.py` added.

### Documentation

- **Task 2.1** — Corrected all "4-signal retrieval" claims to "3-signal" across `ARCHITECTURE.md`, `README.md`, `docs/ARCHITECTURE.md`. Added `docs/architecture/retrieval.md` with the canonical pipeline diagram explaining the actual merge formula and why AST is a pre-scorer (not a merge signal) and episodic is a side-channel.
- **Task 2.2** — Refreshed classifier tier thresholds in `ARCHITECTURE.md` to match `_TIER_QUICK=2.0`, `_TIER_FAST=4.0`, `_TIER_BALANCED=9.0` in code; corrected imperative signal weight from +4 to +5. Added pointer comment in `classifier.py` linking to the doc section. `tests/test_docs_sync.py` enforces parity automatically.
- **Task 2.3** — Aligned edge type names in `FEATURE.md` from `CONTAINS, CALLS, USES` to the actual `EdgeType` constants: `RELATES_TO, DEFINED_IN, CALLED_BY, QUERIED_WITH, CO_OCCURS`. Added `docs/architecture/graph.md` with a full edge type glossary and example queries. Sync test added.
- **Task 2.4** — Verified `faiss-cpu==1.13.2` and `starlette==1.0.0` exist on PyPI and install correctly; no version corrections required.
- **Task 2.5** — Replaced 40-byte stub PNGs with valid PNG files (800×400 white images with embedded description and Mermaid source pointer). Committed Mermaid `.mmd` source files for all 4 diagrams. Added `scripts/build_diagrams.sh` to regenerate PNGs via `mmdc`. Sync tests added to enforce non-zero-byte and valid PNG format.

---

## [0.1.0] — 2026-04-05

### Added

**Core memory engine**
- Semantic memory — FAISS flat index, sentence-transformers all-MiniLM-L6-v2 embeddings
- Episodic event log — append-only JSON with timestamp chain and BM25 keyword search
- Knowledge graph — NetworkX DiGraph, typed nodes (FILE, FUNCTION, CLASS, CONCEPT, QUERY,
  SESSION) and typed edges (DEFINED_IN, CALLS, CALLED_BY, INVOLVES, RETRIEVED, RELATED_TO)
- Behaviour tracker — query→symbol associations, file-edit co-occurrence, git history seeding
- AST indexer — tree-sitter multi-language parser, O(1) symbol reverse index
- Hybrid retrieval — 4-signal weighted merge: vector + graph + AST + episodic (0.5/0.3/0.1/0.1)
- Circuit breaker — RSS-based OOM guard, CLOSED/OPEN/HALF_OPEN states

**Model orchestration**
- Complexity classifier — 7-signal rule-based scorer, FAST/BALANCED/DEEP tiers, no training data
- Context builder — ContextBundle hydration from all 5 sources, token budget trimming by tier
- Multi-model router — classify → hydrate → dispatch → post-process
- Model adapters: Anthropic (Claude), Google (Gemini), xAI (Grok), OpenAI-compatible
- Automatic provider fallback chain with exponential backoff retry (3 attempts)
- Streaming output via `stream_route()`
- Conversation history — session IDs, persistent exchange history, `--continue` flag
- Local resolver — FAST-tier queries answered from local index with no model API call

**Transport layer**
- MCP stdio server — 8 tools for Claude Desktop, Gemini CLI, and other MCP clients

**Operational**
- Memory pruner — importance × recency decay, archive mode, dry-run
- Docker — multi-stage build, non-root user, named volumes, health check, profiles
- GitHub Actions CI — pylint (≥8.0), pytest, multi-job pipeline
- `cognirepo doctor` — 9-point system health check command with exit codes

**Security (Sprint 1)**
- Encryption at rest — Fernet symmetric encryption for `.cognirepo/` data files (opt-in)
- Secrets management — JWT secret and password hash stored in OS keychain, never in config
- Bandit SAST — automated Python security scanning in CI
- Snyk — dependency vulnerability scanning in CI
- Trivy — container and filesystem scanning in CI
- TruffleHog — secrets scanning across full git history in CI
- pre-commit hooks — local Bandit + detect-private-key + file checks

**Language support (Sprint 2)**
- tree-sitter replaces stdlib `ast` — Python, JS, TS, Java, Go, Rust, C++ indexing
- Language registry — `supported_extensions()`, graceful skip for uninstalled grammars
- Optional C++ BM25 extension via pybind11 — pure-Python fallback always available

**OSS files (Sprint 3)**
- MIT license with SPDX headers on all source files
- NOTICE file with copyright and commercial licensing terms
- SECURITY.md — vulnerability reporting, data handling, trust boundaries
- ARCHITECTURE.md — component map, data flow, single architecture rule
- LANGUAGES.md — language support table and contribution guide
- CONTRIBUTING.md — dev setup, architecture rule, adapter/tool/language guides
- CHANGELOG.md — this file
- README.md — complete project documentation with badges
- USAGE.md — complete CLI, REST, MCP, Docker, and security reference

[Unreleased]: https://github.com/ashlesh-t/cognirepo/compare/v1.1.3...HEAD
[1.1.3]: https://github.com/ashlesh-t/cognirepo/compare/v1.1.2...v1.1.3
[1.1.2]: https://github.com/ashlesh-t/cognirepo/compare/v1.1.1...v1.1.2
[1.1.1]: https://github.com/ashlesh-t/cognirepo/compare/v1.1.0...v1.1.1
[1.1.0]: https://github.com/ashlesh-t/cognirepo/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/ashlesh-t/cognirepo/compare/v0.6.0...v1.0.0
[0.6.0]: https://github.com/ashlesh-t/cognirepo/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/ashlesh-t/cognirepo/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/ashlesh-t/cognirepo/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/ashlesh-t/cognirepo/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/ashlesh-t/cognirepo/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/ashlesh-t/cognirepo/releases/tag/v0.1.0
