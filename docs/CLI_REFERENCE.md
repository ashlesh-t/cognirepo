# CogniRepo CLI Reference

Complete command reference for the `cognirepo` CLI.

> **REPL slash commands** (e.g. `/help`, `/model`, `/clear`) are documented in [docs/CLI.md](CLI.md).

---

## Global Flags

| Flag | Description |
|------|-------------|
| `-h`, `--help` | Show help and exit |

A command stopped with Ctrl-C prints `Interrupted, closing gracefully.` and exits **130** (128 + SIGINT, what a shell
reports for an interrupted command), so `cognirepo index-repo . && next-step` does not carry on. It used to exit 0.
Commands that stop on Ctrl-C by design (`watch`, `daemon`, the metrics server) handle it themselves.

---

## cognirepo init

Scaffold `.cognirepo/` and write `config.json`. Safe to re-run (idempotent): on a repo that already has a `config.json`, only the settings you pass or answer are changed. `storage.encrypt`, `storage.vector_backend`, `autosave_context`, `behaviour_tracking` and the organisation are otherwise left as they are, and missing keys get their defaults. Turning one off takes an explicit answer or an edit of `config.json`.

```bash
cognirepo init [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--no-index` | `False` | Skip the index-repo prompt (for scripting) |
| `--daemon`, `-d` | `False` | Run file watcher as a background daemon |
| `--non-interactive` | `False` | Use all defaults without prompting (for CI) |
| `--no-graph` | `False` | Disable knowledge-graph building entirely. For repos over 10k files a lightweight graph (entry-point symbols only) is built automatically; this skips it. The choice is persisted as `indexing.graph_disabled`, so later `--files` / `--changed-only` runs and the watcher keep the AST index fresh without writing the graph; a full `init`/`index-repo` without `--no-graph` turns the graph back on. Also passed to the background Tier 2 pass |
| `--parent-repo PATH` | — | Link this repo as a child of the given parent repo in the org graph (microservices; see below). PATH must exist, be a directory, and not be this repo itself; an unregistered parent is still accepted and registered automatically. |
| `--no-link` | `False` | Skip org-graph linking (standalone repo, no parent) |
| `--service-type TYPE` | — | Microservice type: `rest_api` \| `grpc` \| `worker` \| `frontend` \| `library` \| `other` |
| `--port PORT` | — | Port the service listens on (stored in the org-graph metadata) |
| `--api-base-url URL` | — | Base URL or path prefix of the service's API, e.g. `/api/v1` (stored in the org-graph metadata) |

---

## cognirepo index-repo

AST-index a codebase: builds symbol index and knowledge graph.

```bash
cognirepo index-repo [PATH] [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `PATH` | `.` | Directory to index. The index goes to that directory's own `.cognirepo/`, as if the command had been run there (it must have been initialised with `cognirepo init`). `--files` paths are relative to it |
| `--no-watch` | `False` | Do not start the file watcher after indexing |
| `--daemon`, `-d` | `False` | Run the watcher as a background daemon: a fresh detached `watch --foreground` process (~100 MB), not a fork of this one, so it does not carry the indexing run's embedder/FAISS/AST heap |
| `--no-embed` | `False` | Skip FAISS embedding (AST/symbol index + graph only). The post-commit hook passes it so a commit never loads the embedding model; vectors for those files catch up on the next full index |
| `--files FILE…` | — | Re-index only these files (used by the post-commit hook). Persists the graph **and** the AST index, FAISS vectors and manifest, so `lookup_symbol` sees the change from any process (COGNIREPO-154). Same complete-graph guard as `--changed-only`. In a repo whose graph was disabled with `--no-graph` (`indexing.graph_disabled`) it updates the AST index, FAISS and manifest only and writes no graph files |
| `--changed-only` | `False` | Re-index everything changed since the last index: uncommitted edits (`git diff --name-only HEAD` + untracked files) **and** every file touched by commits made after the commit recorded by the last successful index (`index/last_indexed.json`'s `commit_sha`; fallback `index/manifest.json`'s `git_commit` for stores without one). With no source-file changes in the working tree and no usable recorded commit — never indexed, or the recorded commit no longer resolves or is not an ancestor of `HEAD` (e.g. after a rebase) — it falls back to the last commit (`HEAD~1..HEAD`, the root commit's files when `HEAD~1` does not exist). A clean tree already at the recorded commit indexes nothing. Paths are resolved relative to the indexed directory (so a subdirectory target works inside a larger git repo), and renames list both old and new paths so the old path is tombstoned. This is what makes it work as a post-commit reindex: right after `git commit` the working tree is clean, but the committed files are still indexed. Like `--files` it only updates an existing **complete** graph: if the graph is missing, quarantined or a fragment it exits `2` without saving and tells you to run a full `cognirepo index-repo .` once (COGNIREPO-122). A deliberately graph-less repo (`indexing.graph_disabled`, set by `--no-graph`) is not "incomplete": the AST index still updates and no graph is written. File extensions come from `language_registry` (installed grammars). If git cannot list changes (not a repo, no commits, git missing) it exits `1` and indexes nothing (COGNIREPO-155) |
| `--no-graph` | `False` | Disable knowledge-graph building entirely (for very large repos). Repos over 10k files get a lightweight graph by default. Persisted as `indexing.graph_disabled`; incremental runs and the watcher honour it, and the background Tier 2 pass is launched with the same flag. A full run without `--no-graph` clears it |
| `--auto` | `False` | Internal: marks an unattended full run (the installed git hooks pass it when more than 1000 files changed) so it keeps a persisted `indexing.graph_disabled` choice instead of turning the graph back on. An explicit full run without `--no-graph` still enables the graph |
| `--tier {1,2,all}` | auto | `1`: high-weight files only (fast bootstrap, the rest is queued); `2`: resume the queued background pass; `all`: full index regardless of size |
| `--remove-lock LOCK_PATH` | — | Delete the file at `LOCK_PATH` after indexing (used by the background reindex to release its lock) |

**Failures are reported, not swallowed.** If indexing a file raises during `--files` / `--changed-only`, the rest of the batch is still saved, the failed files are listed on stderr and the command exits `1` (`--changed-only` then does not record the commit in `index/last_indexed.json`). If the embedding model cannot run (`fastembed` missing, model not downloadable, out of memory) the file is still indexed — AST and graph are updated and its symbols simply have no vector, as with `--no-embed` — and one warning is logged. (Before this, such a failure removed the file's graph nodes and saved the loss while printing `Re-indexed 0 changed file(s)`.)

`cognirepo install-hooks` writes a post-commit hook that runs `index-repo --files <changed> --no-watch --no-embed` (more than 1000 changed files runs a full `index-repo .` instead). Its extension filter is generated from `language_registry` (every mapped extension). The hook logs to `.cognirepo/hook.log` (rotated at 256 KiB) and records its last outcome in `.cognirepo/hook.last` (`ts`/`exit`/`files`); `doctor` and `get_session_brief` report a failed run. Re-run `install-hooks` after upgrading — it replaces an outdated cognirepo block in place and leaves your own hook lines alone.

---

## cognirepo summarize


Generate hierarchical architectural summaries from the AST index. Local: no LLM and no API key.

```bash
cognirepo summarize [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--scope DIR` | whole repo | Restrict summarization to files under this directory prefix (e.g. `pkg/`); exits with status `1` if `DIR` does not exist or has no matching summaries |
| `--embed-only` | `False` | Skip text summarization; only embed the existing `summaries.json` into FAISS (honoring `--scope` when provided). Used automatically by the background pass for large repos |

---

## cognirepo org


Manage local repository organizations (cross-repo context) and the org dependency graph.

```bash
cognirepo org create NAME
cognirepo org list
cognirepo org link ORG [PATH]
cognirepo org unlink ORG [PATH]
cognirepo org link-repos REPO_A REPO_B [--type IMPORTS|CALLS_API|SHARES_SCHEMA]
cognirepo org unlink-repos REPO_A REPO_B [--type IMPORTS|CALLS_API|SHARES_SCHEMA]
cognirepo org graph [--json]
cognirepo org rewire
cognirepo org project create ORG PROJECT [--description TEXT]
cognirepo org project list ORG
cognirepo org project link ORG PROJECT [PATH]
cognirepo org project unlink ORG PROJECT [PATH]
```

| Subcommand | Description |
|------------|-------------|
| `create NAME` | Create a new local organization |
| `list` | List all local organizations and their member repos |
| `link ORG [PATH]` / `unlink ORG [PATH]` | Add / remove a repo (default: the current directory) |
| `link-repos REPO_A REPO_B` | Declare a dependency edge: `REPO_A` depends on `REPO_B`. `--type` is the edge kind (`IMPORTS` default, `CALLS_API`, `SHARES_SCHEMA`). Both paths must exist, be directories, be different repos, and already be registered in the org graph (run `cognirepo init` first). Linking a second kind between the same two repos keeps the first. |
| `unlink-repos REPO_A REPO_B` | Remove the edge between two repos, in both stored directions (argument order does not matter). `--type` removes only that edge kind. Exits non-zero if there is no such edge. |
| `graph` | Print the org dependency graph; `--json` for machine-readable output |
| `rewire` | Re-run cross-service `CALLS_API` detection (HTTP calls and gRPC stubs) for every indexed repo (run it after indexing all services). gRPC services are found at index time, so a service indexed before gRPC support needs one `cognirepo index-repo .` before `rewire` can link it |
| `project …` | Manage projects within an organization: `create` (with `--description`), `list`, `link`, `unlink` |

**Examples:**
```bash
cognirepo org create my-team
cognirepo org link my-team .
cognirepo org list
cognirepo org link-repos ./api ./auth --type CALLS_API
```

---

## cognirepo serve

Start the MCP stdio server (for Claude Desktop, Gemini CLI, Cursor).

```bash
cognirepo serve [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--project-dir DIR` | `None` | Project root to serve (locks server to this project) |

---

## cognirepo doctor

Check CogniRepo installation health.

```bash
cognirepo doctor [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--verbose`, `-v` | `False` | Show optional component checks |
| `--fix` | `False` | Auto-fix FAISS corruption or dimension mismatch |
| `--release-check` | `False` | Scan Markdown documentation for legacy release references and deprecated tier names, excluding changelogs, planning documents and migration history |
| `--json` | `False` | Output the diagnostics as JSON (machine-readable); combine with `--resources` for the resource report |
| `--resources` | `False` | Instead of the health checks, print where memory and disk go: every cognirepo process (resident memory, age, repo, stale flag), the size of each `.cognirepo/` subdirectory with its largest files, and set-aside/left-over files (quarantines, `.stale`, scratch). Read-only; add `--json` for scripts. See [RESOURCES.md](RESOURCES.md) |

**Exit code:** `0` healthy, `1` warnings only, `2` any error. A clean `pip install cognirepo`, `init` and `index-repo` exits `0`. Two things never count: no agent MCP config in the repo (shown as `○ AI tools`, since CogniRepo works from the CLI without one) and a missing tree-sitter grammar for a language the repo has no files in. A missing grammar for a language the repo *does* have is one warning (exit `1`) naming those languages, with `pip install 'cognirepo[languages]'`; `-v` also lists the grammars that are absent but unused.

`doctor` also reports whether the **embedding model** (`sentence-transformers/all-MiniLM-L6-v2`) is in fastembed's cache, with the cache path (`FASTEMBED_CACHE_PATH`, else `<tmp>/fastembed_cache`). It only looks at the disk and never downloads the model. A missing model is a warning (exit `1`), not an error: it is downloaded on first use, which `index-repo` does unless `--no-embed` is given.

`doctor` warns when the **`.cognirepo/` store looks copied from another repository**: the AST index was built in another directory, and most of the indexed files it checks (up to 50) are not in this repo. A moved repo, whose files are all still there, does not warn, including one indexed with `index-repo <subdir>`. The fix is `cognirepo index-repo .`: on a copied store it (like any full index, including the one `cognirepo init` runs) first removes the other repository's code graph (file, function, class and endpoint nodes) and its pending Tier 2 queue, then rebuilds the index and graph for this repo. A store chosen with `COGNIREPO_DIR` is never reported as copied, since it may live outside the repo. Memories, episodes and learnings copied with the store are kept; for a clean store, delete `.cognirepo/` and run `cognirepo init`. `lookup-symbol` prints the same warning on stderr.

`doctor` warns about **stale cognirepo processes** (Linux): a watcher/indexer whose working directory was deleted, or a one-shot command (`init`, `index-repo`, …) still running after 6 h, with their combined memory and the `kill` command. Agent `serve` sessions are never reported.

`doctor` also probes the interpreter behind the `cognirepo` on `PATH` (read-only, in a subprocess): with
`storage.encrypt: true` it reports missing `keyring`/`cryptography` or an unusable keyring backend there,
and it warns when that install is a stale copy of the current working tree, printing the exact
`pipx inject` / `pipx install --force` command. With `storage.encrypt: true` it also warns which stores
encryption does **not** cover (the default Chroma store, vector files, AST index, …; see `SECURITY.md`).

---

## cognirepo encrypt-stores

```
cognirepo encrypt-stores [--decrypt] [--dry-run]
```

Encrypts (or, with `--decrypt`, restores to plaintext) this repo's graph, graph journal, episodic log, semantic
metadata, behaviour files and prune archive, project and global learnings, every org project-memory file and
the org graph immediately,
rather than on each store's next save. It refuses to run while an index run holds the graph journal. Each file is encrypted,
decrypted again and compared before it replaces the original; a locked or unverifiable file is left
untouched and reported. Older generations of the memory store are removed, so no copy of it keeps the previous form. Encrypting requires `storage.encrypt: true` (otherwise the next save would undo it).
Exit code 1 if any file failed or was skipped.

The org graph (`~/.cognirepo/org_graph.pkl`) is shared by every repo but encrypted with the key of the repo that
saved it. A repo with a different key reports it as skipped: run the command from the repo that encrypted it.
A repo that cannot decrypt it shows no org links and never removes or overwrites the file.

---

## cognirepo keys

```
cognirepo keys prune [--delete] [--yes] [--id KEY_ID ...]
```

Lists encryption keys in the OS keychain whose project store is gone, so the entries that deleted
projects leave behind can be removed (#560). Every time a store fetches its key, the store's path is
recorded in `~/.cognirepo/key_owners.json` (0600; key ids and paths only, never key material). A key
is **orphaned** only when every store recorded for it is certainly gone: the folder that should hold
the store can be read, is not empty and the store is not in it, or the project folder is missing
from a parent folder that can be read and is not empty. Any other missing store is listed as
**unreachable**: an unplugged drive, an unmounted network share or encrypted home, a folder you cannot
read, an empty mount point, or an empty project folder (what a project that is itself a mount point,
such as `sshfs host:/srv/app ~/app`, leaves behind when unmounted). A store whose project folder was a
mount point when it was recorded is never counted as gone, even if the folder has disappeared. `--delete` never removes an unreachable key; mount the drive first, or name the key with
`--id` if you are sure its project is gone.

| Flag | Effect |
|------|--------|
| *(none)* | Dry run: list orphaned keys, and (where the keyring can list its entries) keys with no owner on record. Nothing is removed. |
| `--delete` | Remove the orphaned keys after a `[y/N]` confirmation. |
| `--yes` | With `--delete`: skip the confirmation (scripts). Without it and with no terminal (cron, an agent's shell), nothing is removed and the exit code is 1. |
| `--id KEY_ID` | Act on this key id only (repeatable). The only way to remove a key made before owners were recorded, or one whose store is unreachable (a warning is printed). An id with no keychain entry is reported as `not found` and the exit code is 1; a keychain that cannot be read (locked, no backend) prints a message and exits 1. |

Never removed, even with `--id`: the shared keys (`cognirepo-global-learnings`,
`cognirepo-project-memory:<org>/<project>`), a key with a recorded store that still exists (a store
whose `config.json` now names another `project_id` can still hold data under the old key), and the
`project_id` of any repo in `~/.cognirepo/repos.json`. If you moved a project, open it once with
CogniRepo at its new path before pruning: a move within a mounted disk cannot be told apart from a
deletion, and the confirmation prompt says so. Data encrypted with a removed key can never be read again.

Keys made before owners were recorded have no record: on Linux with Secret Service they are listed as
`unknown`; macOS Keychain and Windows Credential Locker cannot be listed through `keyring`, so remove
such a key by name with `--id`. Exit code 1 if a key could not be read, was refused, was not found,
could not be confirmed (no terminal and no `--yes`) or failed to delete.

---

## cognirepo store-memory

Save a semantic memory to the FAISS index.

```bash
cognirepo store-memory TEXT [OPTIONS]
```

| Arg | Description |
|-----|-------------|
| `TEXT` | Memory text to store. Empty or whitespace-only text is rejected with exit `2` and nothing is written |
| `--source TEXT` | Source label (e.g., "debug", "decision") |
| `--global` | Save to the global user store (~/.cognirepo/) |

---

## cognirepo retrieve-memory

Similarity search over stored memories.

```bash
cognirepo retrieve-memory QUERY [OPTIONS]
```

| Arg | Description |
|-----|-------------|
| `QUERY` | Natural language search query. An empty or whitespace-only query is rejected with exit `2` |
| `--top-k INT` | Maximum result count (positive integer, default 5) |
| `--global` | Search the global user store |
| `--include-archived` | Also list memories that `prune --archive` moved to `.cognirepo/archive/`, after the live results and marked `archived: yes`. They have no vectors any more, so up to `--top-k` of them are matched by the words they share with the query. Encrypted archives are decrypted as usual. Cannot be combined with `--global` (exit `2`) |

---

## cognirepo status

Show live retrieval signal weights and index health.

```bash
cognirepo status
```

---

## cognirepo prime

Generate a session brief for agent bootstrap (architecture, entry points, hot symbols).

```bash
cognirepo prime [--json]
```

---

## cognirepo insights

Generate/update the repo insights HTML report — timeline, decisions, challenges (recurring errors), branch/commit activity, index health. Sourced only from real stored records; re-running updates the same file in place at `.claude/insights/<repoName>-insights.html` (markdown twin under `.cognirepo/docs/`, searchable via `search-docs`).

```bash
cognirepo insights [--since 90d]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--since` | `90d` | History window |

---

## cognirepo prune

Remove low-importance or stale memories.

```bash
cognirepo prune [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--dry-run` | `False` | Show what would be pruned without removing |
| `--archive` | `False` | Archive pruned entries instead of deleting |
| `--aggressive` | `False` | Use a higher threshold (0.30), so it prunes more than the default (0.15) |
| `--threshold FLOAT` | `0.15` | Prune memories whose score (importance × recency decay) is below this value. Must be between 0 and 1; anything else exits `1` without pruning. `--aggressive` is the same as `--threshold 0.30` |
| `--verbose` | `False` | List every memory considered (implied by `--dry-run`) |
| `--json` | `False` | Print the summary as one JSON line (the last line of output); the console parses it. A dry run's summary includes a `preview` of what would be pruned |

The memory store is read, scored and rewritten under one store lock, copying vectors from the existing FAISS index (no
embedding model needed), so concurrent `store_memory` calls are not lost. It works with `storage.encrypt` on, and archives are
encrypted too. `retrieve-memory --include-archived` searches archived entries again. `--aggressive` runs once at threshold 0.05 (it used to run a default-threshold prune first). Exit `75` = store busy. Works on both vector backends (ChromaDB, the default, and FAISS); the dry run on ChromaDB also reports `pruned_by_source`. The ChromaDB path deletes only the exact ids it scored, so a memory stored while it runs is kept; with `--archive` the entries are written before anything is deleted. Exit `1` = invalid threshold, unreadable store, or a delete that did not take effect.
encrypted too. `--aggressive` runs once at threshold 0.30 (it used to run a default-threshold prune first). Exit `75` = store busy. Works on both vector backends (ChromaDB, the default, and FAISS); the dry run on ChromaDB also reports `pruned_by_source`. The ChromaDB path deletes only the exact ids it scored, so a memory stored while it runs is kept; with `--archive` the entries are written before anything is deleted. Exit `1` = invalid threshold, unreadable store, or a delete that did not take effect.

---

## cognirepo setup


One-command onboarding: `init` + `index-repo` + MCP config generation. Installs optional extras (languages, security, providers) interactively.

```bash
cognirepo setup [--no-index] [--targets claude cursor vscode]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--no-index` | `False` | Skip indexing (scaffold `.cognirepo/` only) |
| `--targets …` | auto-detected | MCP targets to configure: `claude`, `cursor`, `vscode` |

Detects `.cursor/`, `.vscode/`, and `.claude/` and writes the appropriate MCP connector config for each.

**Re-running `setup`** on a configured repo is safe: the wizard offers the repo's current values (project name, encryption, behaviour profiling, context handoff, organisation, project) as its defaults, so pressing Enter at every prompt leaves `.cognirepo/config.json` unchanged. A different answer is applied, except that turning encryption off on an encrypted repo asks a second, separate question (default No), because the files already on disk stay encrypted and unreadable until it is turned back on. The vector backend is not asked; an existing repo keeps its own and a new one gets `chroma`. The health check and the other steps run as before.

**Cancelling.** Ctrl-C at any wizard prompt, including the last one ("Proceed with this configuration?", which defaults to yes), cancels: `Setup cancelled. Nothing was changed in this repo.` and exit code 130. The wizard only asks; `.cognirepo/`, `.mcp.json`, `.claude/` and `.env` are written after you confirm, so nothing exists to clean up. (Extras the wizard installs as you answer, such as `cognirepo[security]`, stay installed.) A closed stdin (EOF, for example `setup < /dev/null`) is not a keypress and still takes each prompt's default. `cognirepo init` cancels the same way.

---

## cognirepo migrate-config

Migrate `config.json` from legacy tier names (`FAST/BALANCED/DEEP`) to current names (`STANDARD/COMPLEX/EXPERT`).

```bash
cognirepo migrate-config           # apply in place
cognirepo migrate-config --dry-run # preview changes without writing
```

---

## cognirepo ask


Answer a natural-language question from the local index. **`ask` never calls a model and needs no API key or agent CLI**:
CogniRepo supplies context to the AI agent you already use; it is not a second model client.

```bash
cognirepo ask "QUERY" [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `QUERY` | — | Natural-language query. Without one it prints the usage and exits 2 |
| `--verbose`, `-v` | `False` | Show the classifier tier and score |
| `--top-k N` | `5` | Maximum number of locations for `where is` or callers for `who calls` (positive integer). Truncated answers show the total and how to request all results. |

What it can answer: `where is <symbol>`, `who calls <function>`, `list files`, `graph stats` / `how many nodes`,
and `recent history` / `what did I do`. It does not answer how-to questions about CogniRepo itself: see the
[README](../README.md) and the rest of this reference.

| Exit code | Meaning |
|-----------|---------|
| `0` | Answered from the local index |
| `1` | No local answer. The reason is on stderr and names the MCP tools that can (`context_pack`, `episodic_search`, `lookup_symbol`, `who_calls`) |
| `2` | No question given |

---

## cognirepo benchmark


Run quantitative value benchmarks and report token-reduction metrics.

```bash
cognirepo benchmark [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--json` | `False` | Output raw JSON instead of the report |
| `--compare` | `False` | Compare with the previous run |

If you set `COGNIREPO_DIR` to a repository's `.cognirepo` directory, the benchmark reads source files and selects golden queries for that repository, even when you run it elsewhere. With any other explicit store name, the benchmark uses the current directory and warns once on stderr. Use `cd` to enter the indexed repository first. Without `COGNIREPO_DIR`, the benchmark uses the current directory as before.

`token_reduction_pct` compares `context_pack` with reading the source files that contain the query keyword. "Source files" means every language CogniRepo indexes (not only Python), minus the directories the indexer skips. When no benchmark query matches any source file, `token_reduction_pct` is `null` (`n/a` in the report) and `token_reduction_note` says why, instead of `0.0`.

---

## cognirepo search-docs

Full-text search over `.md` files in the project.

```bash
cognirepo search-docs QUERY
```

---

## cognirepo log-episode


Append an episodic event to the journal.

```bash
cognirepo log-episode EVENT [--meta JSON]
```

| Flag | Default | Description |
|------|---------|-------------|
| `EVENT` | — | The event text |
| `--meta JSON` | `{}` | JSON metadata object stored with the event |

---

## cognirepo history


Print recent episodic events.

```bash
cognirepo history [--limit N]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--limit N` | `20` | Number of events to show |

---

## cognirepo seed


Seed the behaviour tracker and learning store from git history.

```bash
cognirepo seed [--path DIR] [--dry-run] [--from-git] [--comments]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--path DIR` | `.` | Repo root to read git history from |
| `--dry-run` | `False` | Show which files/symbols would be seeded without writing anything |
| `--from-git` | `False` | Also parse commit messages (`fix:` / `decision:` / `breaking:`) and ADR files into the learning store |
| `--comments` | `False` | Also scan source files for `FIXME` / `HACK` / `NOTE` comments (slow on large repos) |

---

## cognirepo sessions


List recent conversation sessions. The MCP server records one per agent session (the tool calls it served);
`cognirepo ask` does not create one.

```bash
cognirepo sessions [--limit N]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--limit N` | `20` | Maximum number of sessions to show |

---

## cognirepo watch


Manage the background file-watcher. There are no `start` / `stop` / `status` subcommands: starting is `--ensure-running` (or `--foreground` under a supervisor), status is `--status`, and stopping is `cognirepo list -n <PID_OR_NAME> --stop` (see [`list`](#cognirepo-list)).

```bash
cognirepo watch [--status | --ensure-running | --serve | --autostart on|off] [--path DIR]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--status` | `False` | Print daemon status: PID, heartbeat age, last reindex |
| `--ensure-running` | `False` | Start the watcher (a fresh background process) if it is not running or its heartbeat is stale (> 60 s) |
| `--serve`, `--foreground`, `--daemon-foreground` | `False` | Run the watcher in the foreground under the crash guard — what the autostart service runs; catches up on changes made while it was down first. Registers itself, logs to stderr, stops cleanly on SIGTERM. `--daemon-foreground` is the name older generated units use |
| `--autostart on\|off` | unset | `on`: install a per-repo user service (systemd / launchd / Task Scheduler) that runs `watch --serve` at login and restarts it after a crash; `off`: remove it. Idempotent. See [CONFIGURATION](CONFIGURATION.md#always-on-watcher-watch---autostart) |
| `--path DIR` | `.` | Repo root to watch |

**One watcher per repo (COGNIREPO-138).** However many processes try to start a watcher — `watch --daemon`,
`watch --foreground`, `watch --ensure-running`, or the watcher thread every `cognirepo serve` session
starts — exactly one runs. The process that actually runs the observer holds a per-repo lease (an OS file
lock on `.cognirepo/watchers/watcher.writer`, owner pid in `watcher.writer.pid`); the kernel drops it when
that process exits or is killed. Only the holder loads the graph/index, registers itself in
`.cognirepo/watchers/<pid>.json` and writes the heartbeat. Other `serve` sessions stand by (nothing loaded,
re-check every 15 s) and take over if the holder dies; other CLI starters print who holds it and exit.
A watcher that is the thread inside a `serve` session shows as `running (in serve)` in `cognirepo list`
and `list --stop` refuses to signal it (that would stop the agent's server) — it ends with that session.

---

## cognirepo user-prefs


View or set global user preferences stored in `~/.cognirepo/`.

```bash
cognirepo user-prefs                    # show preferences
cognirepo user-prefs --set KEY VALUE    # set one
cognirepo user-prefs --behaviour        # show auto-tracked behaviour pattern counts
```

| Flag | Default | Description |
|------|---------|-------------|
| `--set KEY VALUE` | — | Set a preference |
| `--behaviour` | `False` | Show auto-tracked behaviour pattern counts |

---

## cognirepo episodic-search

Keyword search in episodic event history.

```bash
cognirepo episodic-search QUERY [OPTIONS]
```

| Arg / Flag | Default | Description |
|------|---------|-------------|
| `QUERY` | — | Search term to match against episodic events |
| `--limit INT` | `10` | Max results to return |

---

## cognirepo lookup-symbol

Find where a function or class is defined.

```bash
cognirepo lookup-symbol NAME [OPTIONS]
```

| Arg / Flag | Default | Description |
|------|---------|-------------|
| `NAME` | — | Symbol name to look up |
| `--include-org` | `False` | Also search sibling repos in the same organization |

If the local `.cognirepo/` looks copied from another repository (indexed elsewhere, and most indexed files are missing here), a warning naming the original directory and `cognirepo index-repo .` is printed on stderr before the results. A moved repo does not warn.

---

## cognirepo who-calls

Trace callers of a function in the call graph.

```bash
cognirepo who-calls FUNCTION
```

| Arg | Description |
|-----|-------------|
| `FUNCTION` | Function name to trace callers of |

---

## cognirepo subgraph

Print the knowledge-graph neighbourhood around an entity.

```bash
cognirepo subgraph ENTITY [OPTIONS]
```

| Arg / Flag | Default | Description |
|------|---------|-------------|
| `ENTITY` | — | Node ID (file, function, class, …) to center the subgraph on |
| `--depth INT` | `2` | Hop distance to traverse from the entity |

---

## cognirepo graph

Knowledge-graph maintenance: integrity (`repair`, `restore` and `prune-quarantine`, all dry-run unless `--apply` is given) and
storage (`backend`, `migrate`).

```bash
cognirepo graph repair [--apply]
cognirepo graph restore [--apply] [--force]
cognirepo graph prune-quarantine [--days N] [--apply]
cognirepo graph backend [--json]
cognirepo graph migrate --to networkx|sqlite [--dry-run] [--replace] [--stop-watcher] [--json]
```

**Graph storage** (networkx pickle or SQLite; see [ADR 002](adr/002-sqlite-graph-store.md) and the README's
[which to use](../README.md#graph-storage-networkx-or-sqlite)):

* `backend` — the backend in force (and what the config file says, if an environment override or encryption makes them
  differ), each file's size, node/edge counts, how many cognirepo processes are attached, a **recommendation with its
  reasons**, a warning when the unused backend's file is newer, and the command to switch.
* `migrate --to X` — copy the graph to backend X, **verify it** (node/edge counts, graph attributes, a sample of node and
  edge attributes), and only then switch `storage.graph_backend`. Works both ways. The source is never modified. Takes the
  index writer lease (exit `75` if an index run holds it). Refuses with exit `2` when a watcher is running (use
  `--stop-watcher`: it is stopped and restarted afterwards; a watcher embedded in an agent's server is left alone and follows the
  switch itself), when the target already exists (`--replace` sets it aside as `<file>.replaced-<timestamp>`, a pickle's journal
  with it), when there is nothing to migrate from, or when `storage.encrypt` is on (SQLite is not encrypted yet). A failed
  verification undoes the copy and changes nothing.
* `--dry-run` shows sizes, the memory the copy needs, what would be set aside and any blockers, and changes nothing.
  `--json` prints one JSON object per line: `{"phase", "done", "total"}` progress, then `{"result": "ok", "summary": …}` or
  `{"result": "error", "code", "message"}`. Exit codes: `0` ok, `75` busy, `2` refused, `1` failed.

| Command / flag | Default | Description |
|------|---------|-------------|
| `repair --apply` | `False` | Actually prune dangling file nodes **and orphan `symbol::<name>` stubs** — degree-0 leftovers of deleted symbols (default: dry-run report only) |
| `restore` | — | Lists every `graph.pkl.corrupt-<ts>` file, inspecting each with the **current key**: `recoverable` (decrypts/unpickles to a graph, shows nodes/edges), `locked` (still ciphertext this interpreter cannot decrypt) or `corrupt`. Then restores the **largest** recoverable one as `graph.pkl` (not the newest: a later quarantine is usually a tiny graph that replaced a big one) |
| `restore --apply` | `False` | Do it. The quarantined file is **copied**, never moved or deleted |
| `restore --force` | `False` | Also replace a `graph.pkl` that is itself readable (kept as `graph.pkl.replaced-<ts>`). Without it a healthy graph is never overwritten |
| `prune-quarantine --days N` | `30` | Retention: remove quarantines that are **genuinely unreadable** and older than N days. `recoverable` and `locked` files are never removed |

Why not just purge them: quarantined files are **not necessarily corrupt**. Code before COGNIREPO-97 quarantined an intact, encrypted graph whenever `keyring` was missing from the interpreter. `cognirepo doctor` only warns about a recoverable quarantine when `graph.pkl` is missing or unreadable; with a healthy graph they are listed under `-v` and left alone.

---

## cognirepo export-spec

Export OpenAI / Cursor tool specs to `./adapters/` in the current working directory and print the OpenAI tools JSON on stdout, so `cognirepo export-spec > spec.json` works.

```bash
cognirepo export-spec
```

---

## cognirepo update-directives

Regenerate the agent directive files from the current templates.

```bash
cognirepo update-directives
```

Detects which agents are present in the project and refreshes `.claude/CLAUDE.md`, `.gemini/COGNIREPO.md`, `.cursor/rules/cognirepo.mdc` and `.github/copilot-instructions.md` with the latest template content.

In `CLAUDE.md`, `COGNIREPO.md` and `copilot-instructions.md` only the block between the `cognirepo:start` and `cognirepo:end` markers is rewritten; your own text is kept. A file CogniRepo generated before the markers existed is replaced and saved as `<name>.bak`. `.cursor/rules/cognirepo.mdc` belongs to CogniRepo and is overwritten.

---

## cognirepo mcp-setup

Re-run MCP integration for Claude Code / Gemini CLI / Cursor / VS Code without repeating the full `cognirepo init` wizard.

```bash
cognirepo mcp-setup [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--target {claude,gemini,cursor,vscode}` | `claude` | Repeatable — pass multiple times to configure more than one target |
| `--global` | `False` | Also register the server user-wide, not just this project. Supported for `claude`, `gemini` (`~/.gemini/settings.json`) and `cursor` (`~/.cursor/mcp.json`, other servers kept). Not supported for `vscode`: the command says so and writes only the project `.vscode/mcp.json` |

---

## cognirepo coverage

Show per-directory symbol counts from the AST index. Useful for spotting directories that were silently skipped during indexing (e.g. `backend/`, `routes/`).

```bash
cognirepo coverage
```

Language-agnostic: a source directory is any directory containing a file of an indexed language. Exit code `0` when every top-level source directory has at least one symbol, `1` when one or more have none (likely missed).

---

## cognirepo graph-stats

Node and edge counts and health of the knowledge graph (the same data as the MCP `graph_stats` tool).

```bash
cognirepo graph-stats
```

---

## cognirepo install-hooks

Write the git hooks that keep the index fresh. `post-commit` runs `cognirepo index-repo --files <changed> --no-watch --no-embed` in the background after each commit; `post-checkout` (branch switch), `post-merge` and `post-rewrite` (rebase) run it over the files that differ between the two commits, deleted files included. More than 1000 changed files runs a full `index-repo` instead. File checkouts, same-commit switches and `--amend` are ignored.

```bash
cognirepo install-hooks
```

Idempotent. An outdated cognirepo block is replaced in place and any lines of your own in the hook are left alone. The extension filter is generated from the language registry, so re-run it after upgrading to pick up new languages. Output and the outcome of each run go to `.cognirepo/hook.log` and `.cognirepo/hook.last`; `cognirepo doctor` warns about a failed run or an outdated block. Exits `1` outside a git repository.

---

## cognirepo uninstall-hooks

Remove the cognirepo block from `post-commit`, `post-checkout`, `post-merge` and `post-rewrite`.

```bash
cognirepo uninstall-hooks
```

Other lines in the hook are kept; if nothing else is left the hook file is removed. Does nothing (exit `0`) if no cognirepo block is present; exits `1` outside a git repository.

---

## cognirepo verify-index

Verify that the AST index is fresh and untampered, by checking file hashes against `manifest.json`.

```bash
cognirepo verify-index [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--verbose`, `-v` | `False` | List all dirty indexed files, not just the first 5 |

---

## cognirepo index-progress

Live terminal view of background indexing and Tier-2 FAISS embedding progress.

Redirected output, `NO_COLOR`, and `TERM=dumb` produce plain progress snapshots without screen clearing.

```bash
cognirepo index-progress [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--interval SECS` | `1.0` | Refresh interval in seconds |
| `--once` | `False` | Print once and exit instead of refreshing continuously |

---

## cognirepo test-connection

Verify an API key and connectivity for a model provider.

> **Deprecated since 2.6.0.** `cognirepo ask` answers from the local index and no longer calls a model, so nothing uses model API keys, agent-CLI backends or model lists any more. This command is scheduled for removal in a later release.

```bash
cognirepo test-connection [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--provider {anthropic,gemini,grok,openai,gateway}` | none (tests all configured) | Provider to test; omit to test every configured provider. `gateway` sends one 10-token call to the model chosen for the `STANDARD` tier ([CONFIGURATION.md](CONFIGURATION.md#gateway)) and says what to set when there is none |

---

## cognirepo setup-env

Interactive wizard to set and verify model-provider API keys.

> **Deprecated since 2.6.0.** `cognirepo ask` answers from the local index and no longer calls a model, so nothing uses model API keys, agent-CLI backends or model lists any more. This command is scheduled for removal in a later release.

```bash
cognirepo setup-env [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--skip-verify` | `False` | Write keys but skip the API verification call (useful in CI with real keys) |
| `--non-interactive` | `False` | Skip the wizard entirely (for scripted environments) |

---

## cognirepo metrics

Serve Prometheus `/metrics` on a standalone HTTP port for the repo in the current directory — for MCP-only deployments where the MCP server process itself isn't reachable over HTTP. The numbers are derived from the repo's store (event log, graph/index/watcher files, directory sizes), so they reflect every CogniRepo process, not just this one. Series list: [UI_API.md](UI_API.md#processes-audit-and-metrics).

```bash
cognirepo metrics [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--host HOST` | `127.0.0.1` | Bind host |
| `--port PORT` | `9090` | Port to listen on |

Requires the optional `metrics` extra (`pip install 'cognirepo[metrics]'`). Without it the command
prints an install hint and exits 1 without binding the port, so a missing dependency cannot look
like a healthy server answering `501`.

---

## cognirepo ui

Start the local-only control API (`/api/v1`) and open the Engram console. See [UI_API.md](UI_API.md).

```bash
cognirepo ui [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--host HOST` | `127.0.0.1` | Bind address. Non-loopback is refused without `--unsafe-bind` |
| `--port PORT` | `8731` | Port (a free port is used if the default is busy) |
| `--no-open` | off | Do not open a browser; print the tokenised URL |
| `--update` | off | Fetch the latest console build from git, verify it and swap it in (previous build kept). Explicit only — never automatic |
| `--update --check` | off | Only report the available console version |
| `--update --rollback` | off | Restore the previous console build (`<global>/console.prev/`) |
| `--no-console-fetch` | off | Do not clone the console from git if `<global>/console/` is missing (air-gapped use) |
| `--stop` | off | Stop the running UI server |
| `--autostart on\|off` | — | Enable/disable starting at login (systemd `--user` / launchd / Task Scheduler). Opt-in, loopback-only |
| `--allow-origin ORIGIN` | — | Extra exact `Origin` to allow (repeatable; never a wildcard) |
| `--unsafe-bind` | off | **Dangerous:** allow a non-loopback bind |
| `--serve` | off | Run the server in the foreground (used internally and by autostart) |

---

## cognirepo daemon

Manage the optional per-user daemon, `cognirepod` (#116). Off by default; see [DAEMON.md](DAEMON.md).

```bash
cognirepo daemon start            # start it now (otherwise the first `serve` starts it, if enabled)
cognirepo daemon status [--json]  # supervisor + one row per repo worker
cognirepo daemon stop             # stop the supervisor and every worker
cognirepo daemon restart
```

| Subcommand | Description |
|------------|-------------|
| `start` | Start the supervisor if it is not running (replaces one of an older version). Exit `2` on a platform without Unix sockets |
| `status` | Version, pid, memory, and per repo worker: pid, connected agents, calls, memory, idle time. `--json` prints the raw status (`{"running": false}` when it is not running) |
| `stop` | Stop the supervisor; it stops its workers |
| `restart` | `stop`, then `start` |

Agents only use the daemon when `daemon.enabled` is on (`COGNIREPO_DAEMON=1` or `daemon.enabled` in `~/.cognirepo/config.json`); `cognirepo serve` then becomes a thin proxy and falls back to the normal in-process server on any problem.

---

## cognirepo repos

Manage the registry behind `GET /api/v1/repos` (the repos the control API / console can show). See [UI_API.md](UI_API.md#repos).

```bash
cognirepo repos list                              # registered + org-linked repos, most recently used first
cognirepo repos add PATH                          # register one initialised repo
cognirepo repos scan --root DIR [--depth 3] [--dry-run]   # find initialised repos under DIR and register them
```

| Subcommand | Description |
|------------|-------------|
| `list` | Print each known repo, whether it came from the registry or an org link, and when it was last used |
| `add PATH` | Register `PATH`; fails if it is not a directory or has no `.cognirepo/config.json` |
| `scan --root DIR` | Opt-in search for `.cognirepo/config.json` up to `--depth` (default 3) levels down; `--dry-run` only lists. Skips hidden/junk directories and symlinks; nothing scans by default |

`init`, `index-repo`, `watch`, `serve`, `ui`, `doctor` and `prime` register the current repo automatically (best-effort;
`COGNIREPO_REPO_REGISTRY=0` disables it).

---

## cognirepo agents

Agent CLIs (`claude`, `codex`, `gemini`) as a headless routing backend, with no API key.
Design: [planning/07-model-discovery-design.md](planning/07-model-discovery-design.md).

> **Deprecated since 2.6.0.** `cognirepo ask` answers from the local index and no longer calls a model, so nothing uses model API keys, agent-CLI backends or model lists any more. This command is scheduled for removal in a later release.

```bash
cognirepo agents list [--json]
cognirepo agents enable NAME [--accept-terms-risk]
cognirepo agents disable NAME
cognirepo agents probe [NAME] [--timeout S]
```

| Subcommand | Description |
|------------|-------------|
| `list` | Installed / enabled / ready state of each CLI. Local only: `PATH` lookup plus `<binary> --version` (3 s cap each, in parallel). Never makes a model call, so it spends no quota and works offline |
| `enable NAME` | Use `NAME` as a routing backend (`cli_providers.<name>.enabled` in `.cognirepo/config.json`). Nothing is enabled by default. Needs an initialised repo and the binary on `PATH` |
| `disable NAME` | Stop using it (the terms acknowledgement is kept) |
| `probe [NAME]` | One tiny real call to each enabled CLI (or just `NAME`) to check it is logged in; records `ready`. Spends a few tokens of your own quota |

| Flag | Default | Description |
|------|---------|-------------|
| `--json` | `False` | `list`: machine-readable output (`name`, `installed`, `enabled`, `ready`, `version`, `path`, `terms_gated`) |
| `--accept-terms-risk` | `False` | `enable`: required for `claude` and `gemini`. Their vendors' terms are reported to restrict third-party use of a consumer login (accounts have reportedly been limited or suspended); this acknowledges that risk. `codex` does not need it. An API key avoids the question |
| `--timeout S` | `60` | `probe`: seconds to wait per CLI |

| `list` column | Meaning |
|---------------|---------|
| `INSTALLED` | On `PATH` and answers `--version` |
| `ENABLED` | `cli_providers.<name>.enabled` in `.cognirepo/config.json` |
| `READY` | `yes` after a successful real call, `no` after an auth failure, `unknown` if never called or the CLI version changed |

**How routing uses them.** With `provider_preference` `"api"` (default) API keys are tried first and enabled CLIs are
the fallback, and the only path when no key is set; `"cli"` tries CLIs first. A CLI that fails with an auth error is
skipped until `probe` succeeds. A CLI is always run headless with tools, MCP, user hooks and session files off, from an
empty directory, with `COGNIREPO_HEADLESS=1` set and every provider API-key variable removed from its environment.
Repo-derived context from your query is sent to that vendor and counts against your own subscription.

`doctor` prints one informational line listing detected CLIs. `setup` / interactive `init` ask once per detected CLI
(default **No**). State is kept in `~/.cognirepo/provider_status.json` (see [CONFIGURATION.md](CONFIGURATION.md#storage-layout)).

---

## cognirepo models

> **Deprecated since 2.6.0.** `cognirepo ask` answers from the local index and no longer calls a model, so nothing uses model
> lists any more. This command is scheduled for removal in a later release.

Opt-in model discovery: ask each provider that has an API key which models it offers, tier them, and let the router
use a newer model than the hardcoded default. **`refresh` is the only command that touches the network**, and nothing
runs it automatically. Design: [planning/07-model-discovery-design.md](planning/07-model-discovery-design.md).

```bash
cognirepo models refresh [--provider P] [--timeout S]
cognirepo models list [--provider P] [--stale] [--json]
cognirepo models clear [--provider P]
```

| Subcommand | Description |
|------------|-------------|
| `refresh` | One list request per provider with a key (anthropic, openai, gemini, grok, and `gateway` once a URL and key are set: [CONFIGURATION.md](CONFIGURATION.md#gateway)), in parallel, 5 s each and 8 s overall. Keys go in request headers, never in a URL, and are never written to disk (only a short hash is kept to notice a rotated key). A failure keeps the previous cache; an empty answer never replaces a good one. Exit 1 if a provider with a key failed or no key is set |
| `list` | Cached models per provider with their tier (`unassigned` = unknown family, never auto-selected), plus the model each tier would use and whether it is `discovered` or `default`. Local only |
| `clear` | Forget the cache; the hardcoded defaults apply again |

| Flag | Default | Description |
|------|---------|-------------|
| `--provider P` | all | Limit to `anthropic`, `openai`, `gemini`, `grok` or `gateway` |
| `--timeout S` | `5` | `refresh`: seconds per request (the 8 s overall cap still applies) |
| `--stale` | `False` | `list`: also show entries older than 24 h or written under other tier rules (they are ignored by the router) |
| `--json` | `False` | `list`: machine-readable output |

**What it changes.** The router only *reads* the cache. A model you set yourself in `config.json` is never touched.
Otherwise a retired default is replaced by the newest model of the same tier, and a newer model of the same family and tier
is preferred; a `model_overrides.pin` wins over everything ([CONFIGURATION.md](CONFIGURATION.md#config-json-fields)).
A model a real call reports as not found is skipped until the next `refresh`. With no cache nothing changes.

Since 2.6.0 `setup` no longer offers a refresh and `doctor` no longer reports the cache (nothing uses model lists).

---

## cognirepo list

List MCP servers, organizations, and running watcher daemons.

```bash
cognirepo list [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `-p`, `--processes` | `False` | List all running watcher daemon processes |
| `-n`, `--name PID_OR_NAME` | `None` | Select a daemon by PID or name (use with `--view` or `--stop`) |
| `--view` | `False` | Interactively tail the log of the daemon selected with `-n` |
| `--stop` | `False` | Stop the daemon selected with `-n`: sends SIGTERM and **waits** for the process to exit (up to 30 s), then SIGKILLs it; the registration is cleared only once the process is really gone. Exit 1 if it could not be stopped, or if the target is a watcher thread embedded in a `serve` session (nothing is signalled) |
| `--org` | `False` | Show all organizations, repos, and projects from `orgs.json` |
| `--mcp` | `False` | List registered MCP servers from `.mcp.json` and global configs |

---

## cognirepo delete

Remove CogniRepo data: a project's local `.cognirepo/`, org entries, or global state.

```bash
cognirepo delete [PROJECT_NAME] [OPTIONS]
```

| Arg / Flag | Default | Description |
|------|---------|-------------|
| `PROJECT_NAME` | `None` | Delete shared memory for the named project and unlink all its repos |
| `--org ORG_NAME` | `None` | Delete an org plus all its projects and all shared memory paths |
| `--all` | `False` | Delete ALL CogniRepo traces system-wide (irreversible) |
| `-y`, `--yes` | `False` | Skip the confirmation prompt |
