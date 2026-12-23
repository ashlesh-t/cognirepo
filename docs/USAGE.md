# CogniRepo — Usage Reference

Complete documentation for every command, MCP tool, and configuration option.

---

## Table of Contents

1. [Installation](#installation)
2. [CLI Commands](#cli-commands)
3. [MCP Server](#mcp-server)
4. [Organization Management](#organization-management)
5. [Docker](#docker)
6. [Memory Pruning & Circuit Breaker](#memory-pruning--circuit-breaker)
7. [Configuration Reference](#configuration-reference)
8. [Cursor Integration](#cursor-integration)
9. [VS Code MCP Setup](#vs-code-mcp-setup)
10. [GitHub Copilot Integration](#github-copilot-integration)
11. [Adding API Keys](#adding-api-keys)
12. [Personas](#personas)
13. [Keeping the index fresh](#keeping-the-index-fresh)
14. [Diagnostics and recovery](#diagnostics-and-recovery)

---

## Installation

### pipx (recommended — one command, global, works on all distros)

```bash
pipx install cognirepo
```

`cognirepo setup` installs optional extras (languages, security, providers) automatically
via `pipx inject` when you enable them in the wizard. No need to specify extras upfront.

> **Arch Linux / Debian 12+ / Ubuntu 24.04+:** Do NOT `pip install` into system Python.
> These distros enforce PEP 668. Use pipx or a virtual environment.
>
> **macOS (Python 3.15):** `cognirepo` requires Python `>=3.11,<3.15`. If Homebrew `python3` is 3.15, `pip install` will fail with `requires a different Python: 3.15.x not in '<3.15,>=3.11'`. Use `uv python install 3.13` or `brew install python@3.13`.

Install pipx if needed:
```bash
sudo pacman -S python-pipx   # Arch
sudo apt install pipx         # Debian/Ubuntu
brew install pipx             # macOS
```

### pip (inside a virtual environment)

```bash
python -m venv .venv && source .venv/bin/activate
pip install cognirepo
# extras (languages, security, providers) are installed by the setup wizard
```

### From source

```bash
git clone https://github.com/ashlesh-t/cognirepo && cd cognirepo

# Option A — pipx (global, isolated, recommended):

pipx install -e '.[dev,languages]'

# Option B — inside a venv:
python -m venv venv && source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -e ".[dev,languages]"

# One-time setup
cognirepo init
```

### Docker

```bash
cp .env.example .env    # optional: nothing in it is required
docker compose up mcp   # Pure MCP server via stdio
```

---

## CLI Commands

> **Run from anywhere inside a repo.** Like git, every command except `init`, `setup`, `index-repo`,
> `watch`, `insights`, `ui` and `daemon` finds the repo's `.cognirepo/` by looking in the current
> directory and then in each parent up to the repo root (the nearest directory with a `.git`). It never
> looks outside that git work tree and never treats `~/.cognirepo` as a repo store. Those seven always use
> the current directory as the repo root, so indexing or watching a subdirectory cannot overwrite the
> parent repo's index.
>
> A command that finds the store in a parent directory also runs from that repo root, so `coverage`,
> `verify-index`, `summarize`, `doctor`, `prime`, `update-directives` and the rest behave as they do there.
> Paths you type (`summarize --scope`, `seed --path`) stay relative to where you typed them. `export-spec`
> still writes `./adapters/` in the current directory, `delete` still removes `./.cognirepo`, and `org` /
> `repos` take the paths as given.
>
> `cognirepo serve` (the MCP server) started in a subdirectory, or with `--project-dir` pointing at one,
> serves the enclosing repo from its root: it changes its working directory to the directory that holds
> the `.cognirepo/` it found, and roots its file watcher there. The index stores paths relative to that
> root, so a watcher rooted in the subdirectory would see the rest of the repo as deleted.

### `cognirepo init`

Scaffold `.cognirepo/` directory structure and write `config.json`.

**Interactive mode (default):** launches a powerlevel10k-style wizard that asks:

1. Project name (used to namespace your data in Claude/Gemini)
2. Multi-model routing (QUICK→local, STANDARD→Gemini/Grok, COMPLEX→Gemini/Sonnet, EXPERT→Claude Opus)
3. Encryption at rest (Fernet — auto-installs `cognirepo[security]`)
4. Extended language parsers (auto-installs `cognirepo[languages]`)
5. **MCP integration** — Claude, Gemini, Both, or Skip
   - Writes `.claude/CLAUDE.md` + `.claude/settings.json` (project-locked connector)
   - Writes `.gemini/COGNIREPO.md` + `.gemini/settings.json`

```bash
cognirepo init                              # interactive wizard (default when TTY)
cognirepo init --no-index                   # skip automatic post-init indexing
cognirepo init --non-interactive            # skip wizard entirely (uses defaults)
cognirepo init --daemon                     # run post-init file watcher in background
```

After `init` completes, the repo is indexed automatically unless `--no-index` is passed.
Safe to re-run — only backfills missing keys.

Creates:
- `.cognirepo/memory/` — semantic + episodic storage
- `.cognirepo/graph/` — knowledge graph pickle + behaviour JSON
- `.cognirepo/index/` — AST index + FAISS symbol index
- `.cognirepo/sessions/` — conversation sessions
- `.cognirepo/errors/` — timestamped error logs
- `.claude/` — Claude Code project config (if MCP target selected)
- `.gemini/` — Gemini CLI project config (if MCP target selected)
- `vector_db/` — FAISS semantic index

---

### `cognirepo index-repo`

Walk a codebase, extract AST symbols (functions, classes), embed them,
and store in FAISS + knowledge graph.

```bash
cognirepo index-repo .
cognirepo index-repo /path/to/other/project   # writes to that project's own .cognirepo/ (run `cognirepo init` there first)

# Run the file watcher in the background (returns immediately):
cognirepo index-repo . --daemon

# Index only, no watcher (useful in CI):
cognirepo index-repo . --no-watch
```

Indexes all supported file types automatically. Install `cognirepo[languages]` for
JS, TS, Java, C#, Go, Rust, Ruby, C++, Swift, Kotlin, and PHP support beyond Python.

---

### `cognirepo summarize`

Generate hierarchical architectural summaries (Level 1: File, Level 2: Dir, Level 3: Repo).
Built locally from the AST index: no LLM and no API key.

```bash
cognirepo summarize
```

Summaries are stored in `.cognirepo/index/summaries.json` and exposed via the `architecture_overview` MCP tool.

---

### `cognirepo serve`

Start the MCP stdio server (connects to Claude Code, Gemini CLI, Cursor, etc.).

```bash
# Simple start (uses current directory as project root):
cognirepo serve

# Project-locked start (required for multi-project / multi-team setups):
cognirepo serve --project-dir /abs/path/to/project
```

---

### Graph & symbol queries from the terminal

The same functions the MCP tools call, available without an MCP client.
Useful for scripting, CI checks, and verifying what an agent would actually see.

```bash
cognirepo lookup-symbol parse_config      # where a function/class is defined
cognirepo lookup-symbol Foo --include-org # also search sibling repos in the org
cognirepo who-calls parse_config          # callers, from the call graph
cognirepo subgraph interface/cli/main.py  # graph neighbourhood (--depth N)
cognirepo graph-stats                     # node/edge counts + index freshness
cognirepo graph repair                    # dry-run: list dangling file nodes
cognirepo graph repair --apply            # prune them (orphan CONCEPTs untouched)
cognirepo episodic-search "watcher crash" # keyword search over the event log
```

`graph-stats` reports both clocks — `last_indexed` (any save, including the
watcher's incremental path) and `full_indexed_at` (the last complete sweep) —
plus `watcher_alive`, so "the index is fresh" and "something is keeping it
fresh" are separate answers. It also gains an `integrity` block (orphans,
dangling_files, swept_at) — `doctor` flags nonzero counts; `graph repair`
prunes danglers (nodes whose file no longer exists on disk).

---

### `cognirepo mcp-setup`

Re-run MCP integration without re-running the whole `init` wizard. Rewrites the
client config files for the tools you name.

```bash
cognirepo mcp-setup                              # Claude Code (default)
cognirepo mcp-setup --target claude --target cursor
cognirepo mcp-setup --global                     # also register user-wide (claude, gemini, cursor; not vscode)
```

---

### `cognirepo org`

Manage local repository organizations for cross-repo context sharing.

```bash
cognirepo org create my-org
cognirepo org link my-org .
cognirepo org list
```

---

## Organization Management

Organizations allow an agent working in Repo A to query findings, symbols, and context
from Repo B if both are linked to the same local organization.

1. Create an org: `cognirepo org create alpha-team`
2. Link repos: `cd repo-a && cognirepo org link alpha-team .`
3. Enable cross-repo: Call MCP tools with `include_org=True`.

---

## MCP Server

CogniRepo exposes 36 MCP tools over stdio transport (see [docs/MCP_TOOLS.md](MCP_TOOLS.md) for the full reference):

| Tool | Parameters | Returns |
|---|---|---|
| `store_memory` | `text, source` | `{status, text, importance}` |
| `retrieve_memory`| `query, top_k, include_org`| `list[{text, source_repo, ...}]` |
| `org_wide_search` | `query, top_k` | Semantic search across the organization (preferred) |
| `org_search` | `query, top_k` | *(deprecated — use `org_wide_search`; kept as fallback when index is sparse)* |
| `org_dependencies`| _(none)_ | List all linked repos in the org |
| `architecture_overview`| `scope` | High-level architectural summaries |
| `lookup_symbol` | `name, include_org` | `{file, line, type, repo}`, or one `{hint}` on a miss |
| `context_pack` | `query, max_tokens` | Packed code + memory bundle (≤ 2000 tokens by default) |
| `who_calls` | `function_name` | List of caller locations |
| `search_docs` | `query, top_k` | Content snippets from .md/.rst files |
| `log_episode` | `event, metadata` | Record a milestone or event |
| `record_decision` | `summary, rationale` | Record an architectural decision |
| `subgraph` | `entity, depth` | Graph neighbourhood |
| `explain_change` | `target, since` | Cross-reference git + memory |

> **`context_pack` token limit:** Returns at most `max_tokens` tokens (default: 2000).
> This is intentionally bounded — much smaller than reading the full file.
> The cross-agent handoff snapshot (`last_context.json`) captures **only** the most recent
> `context_pack` result — it is NOT a full session transcript.
> For full session history, use `episodic_search()`.

---

## Memory Pruning & Circuit Breaker

### Circuit Breaker

Prevents OOM by monitoring process RSS. The default limit is `min(80% of system RAM, 3072 MB)`;
override with the env var below or `circuit_breaker.rss_limit_mb` in `config.json`.

```bash
export COGNIREPO_CB_RSS_LIMIT_MB=3000   # trip at 3 GB RSS
```

`cognirepo serve` also runs a memory watchdog (samples RSS every 5 s). At 75% of the limit it
evicts the embedding model/graph/indexer and runs `gc`; at the limit it trips the breaker so
heavy operations shed load. It never kills the server; its actions are logged to stderr.

---

## Keeping the index fresh

Three ways, used together or separately:

**1. The file watcher.** One background watcher per repo, no matter how many agent sessions you run.
```bash
cognirepo watch --ensure-running   # start it if it is not running (a separate ~100 MB process)
cognirepo watch --status           # PID, heartbeat age, last reindex
cognirepo list                     # all watchers; `cognirepo list -n <PID> --stop` stops one
```
`cognirepo serve` (the MCP server) also runs a watcher thread, but only the first session holds the repo's
lease and watches; the others stand by and take over if it dies. Starting a second one prints who holds it.
Every watcher start first **catches up**: files edited or deleted while no watcher was running are
re-indexed before it settles into watching live events.

For an always-on watcher, let the OS supervise it:
```bash
cognirepo watch --autostart on     # per-repo user service: starts at login, restarted after a crash
cognirepo watch --autostart off    # remove it and stop the service's watcher
```
The service runs `cognirepo watch --serve` (foreground, no fork). `cognirepo init` offers this as a y/N prompt.
Set `COGNIREPO_NO_WATCHER=1` to start no watcher at all (CI, containers).

**2. The git hooks.**
```bash
cognirepo install-hooks     # post-commit, post-checkout, post-merge, post-rewrite
cognirepo uninstall-hooks
```
`post-commit` reindexes the files each commit changed, in the background. `post-checkout` (branch switch),
`post-merge` (pull/merge) and `post-rewrite` (rebase) reindex the files that differ between the two commits,
so the index follows the branch instead of staying on the previous one. A change touching more than 1000
files runs a full `index-repo` instead. A file checkout (`git checkout -- f`) and a switch to the same
commit do nothing.
The hook runs `index-repo --files … --no-embed` (it never loads the embedding model; vectors for those
files catch up on the next full `index-repo`). Its output goes to `.cognirepo/hook.log` and the last result
to `.cognirepo/hook.last`; `cognirepo doctor` warns when the last run failed or the installed block is
outdated or a hook is missing — re-run `install-hooks` after upgrading. Files *deleted* by a commit or a
branch switch are hidden from retrieval at once and purged after `indexing.delete_grace_secs` (default 60).

**3. On demand.** `cognirepo index-repo .` (full) or `cognirepo index-repo --changed-only` (uncommitted
changes **plus** the files of commits made since the commit recorded by the last successful index — so it also
works right after `git commit`, when the working tree is clean; needs an existing complete index).

---

## Diagnostics and recovery

```bash
cognirepo doctor              # health checks; exit 0 healthy, 1 warnings, 2 errors
cognirepo doctor --resources  # which cognirepo processes use how much memory, store sizes, left-over files
cognirepo doctor --json       # machine-readable
```

**A quarantined graph is not necessarily a corrupt one.** If a graph file could not be read it is set aside
as `graph/graph.pkl.corrupt-<ts>` (or `graph/graph.sqlite.corrupt-<ts>` on the SQLite backend) rather than
overwritten — and older versions did this to perfectly good encrypted graphs when `keyring` was missing.
Only a **write** does this, and only to a file that stays unreadable and unchanged: read commands
(`lookup-symbol`, `who-calls`, `subgraph`, `graph-stats`, the MCP read tools) never rename or rewrite
`graph.pkl` or `graph.sqlite` — on an unreadable one they warn and answer from an empty in-memory graph,
and the next `index-repo` (or any save) quarantines it, or refuses to overwrite it if it is only momentarily unreadable.
To see what is recoverable:
```bash
cognirepo graph restore                 # lists each quarantine as recoverable / locked / corrupt; dry-run
cognirepo graph restore --apply         # restore the largest recoverable one (copies; never deletes)
cognirepo graph prune-quarantine --apply  # remove only genuinely unreadable ones older than 30 days
```
`graph restore` refuses to replace a readable `graph.pkl` unless you pass `--force`.

**A busy store.** If another process holds a store lock for longer than 15 s, a command prints
`the CogniRepo store is busy … retry in a moment` and exits 75; an MCP tool returns
`{"busy": true, "retryable": true}`. Nothing was changed; just retry. See
[TROUBLESHOOTING.md](TROUBLESHOOTING.md#the-cognirepo-store-is-busy-exit-75-busy-true).

---

## Maintenance Commands

### `cognirepo migrate-config`

Rename deprecated tier names in `.cognirepo/config.json` to their current equivalents.
Run this once after upgrading from CogniRepo < 0.3.0; the command auto-detects any
stale tier keys and rewrites them to `STANDARD`, `COMPLEX`, or `EXPERT`.

```bash
cognirepo migrate-config           # apply changes in place
cognirepo migrate-config --dry-run # preview changes without writing
```

Safe to run on already-migrated configs.

---

## Configuration Reference

### `.env` (optional, per project)

`cognirepo init` copies the packaged `.env.example` into the project root as `.env`.
It is git-ignored and purely an **override layer** — every setting has a built-in
default (circuit-breaker RSS limit: 80% of system RAM, capped at 3 GB), so CogniRepo works fully
without a `.env`. The CLI/server resolve `.env` from the project directory upward
(`find_dotenv(usecwd=True)`), never from the installed package location.

### `.cognirepo/config.json`

| Key | Type | Default | Description |
|---|---|---|---|
| `retrieval_weights.vector` | float | 0.5 | Weight for FAISS vector score |
| `retrieval_weights.graph` | float | 0.3 | Weight for graph hop score |
| `retrieval_weights.behaviour` | float | 0.2 | Weight for behaviour hit count |
| `models.STANDARD.model` | string | `gemini-2.0-flash` | Model for STANDARD tier |
| `idle_ttl_seconds` | int | `600` | Inactivity timeout for heavy resources |
| `episodic_max_events` | int | `10000` | Max episodic events before oldest 20% are rotated to `episodic_archive.json` |
| `indexing.skip_dirs` | list | `[]` | Extra directory names to skip during indexing, merged with the built-in defaults (e.g. `["staging"]` for repos where staging/ is a build dir) |
| `indexing.unskip_dirs` | list | `[]` | Default-skipped directory names to index anyway (e.g. `["gen"]`) |

> **Note:** `staging/` is **not** skipped by default — in Kubernetes-style repos it holds
> real first-party source. `vendor/`, `_vendor/`, `third_party/`, `node_modules/` etc. remain skipped.
>
> In a git repo the skip list is narrower: only dependency directories (`vendor/`, `third_party/`,
> `node_modules/`, `site-packages/`, `Pods/`, `Carthage/`, `venv/`, `.venv/`, `bower_components/`,
> `jspm_packages/`, `__pypackages__/`, `_vendor/`) are dropped from git-tracked files, at any depth.
> First-party source in `bin/`, `build/`, `logs/`, `env/` and similar is indexed. Committed build
> output such as `dist/` is indexed too, so list it in `indexing.skip_dirs`. A tracked first-party
> submodule under `third_party/` is skipped; opt it in with `indexing.unskip_dirs`. Folders without
> git use the full default list.

### Org graph maintenance

```bash
cognirepo org rewire     # re-run cross-service CALLS_API detection for all indexed
                         # org repos — fixes edges missed by indexing-order
                         # (e.g. service A indexed before service B's endpoints existed)
```

Service `port` / `api_base_url` are stored on the org-graph node at `cognirepo init`
(`--port`, `--api-base-url` flags, or auto-detected from `application.properties` /
`application.yml` / `.env`) and surfaced by `get_agent_bootstrap()` → `child_services`.

## Prometheus Metrics

CogniRepo exposes Prometheus metrics through the optional `metrics` extra, which is not part of
the base install:

```bash
pip install 'cognirepo[metrics]'
cognirepo metrics --port 9090      # scrape at http://127.0.0.1:9090/metrics
```

`cognirepo serve` still does not mount a `/metrics` route. The standalone `cognirepo metrics`
command serves the repo's store-derived series on its own port, which also covers MCP-only setups
where the server process has no HTTP surface of its own.

Without the extra, `cognirepo metrics` prints an install hint and exits 1 instead of listening
and answering `501 Not Implemented` on every scrape.

---

## Cursor Integration

Cursor reads tool routing rules from `.cursor/rules/*.mdc`. CogniRepo ships a rules file that
makes Cursor use CogniRepo tools before native file exploration.

### Setup

1. Start the MCP server (add to Cursor MCP settings):

```json
{
  "cognirepo": {
    "command": "cognirepo",
    "args": ["serve", "--project-dir", "/abs/path/to/project"],
    "type": "stdio"
  }
}
```

2. The `.cursor/rules/cognirepo.mdc` file is already in the repo. Cursor picks it up automatically.

### Session start sequence (Cursor)

Cursor agent calls these at session start:

1. `get_session_brief` — architecture summary, hot symbols, index health
2. `get_last_context` — resume where previous agent left off

> **Handoff limitation:** `get_last_context()` returns the most recent `context_pack` snapshot
> only — not a full session transcript. Use `episodic_search()` for full session history.

### `cognirepo setup` auto-configures Cursor

If `.cursor/` exists in the project root, `cognirepo setup` writes `.cursor/rules/cognirepo.mdc`
automatically.

---

## VS Code MCP Setup

VS Code supports MCP servers via `.vscode/mcp.json`.

### Quick setup

Copy the example config:

```bash
cp .vscode/mcp.json.example .vscode/mcp.json
```

Or create `.vscode/mcp.json` manually:

```json
{
  "servers": {
    "cognirepo": {
      "type": "stdio",
      "command": "cognirepo",
      "args": ["serve", "--project-dir", "${workspaceFolder}"]
    }
  }
}
```

`${workspaceFolder}` resolves to the open workspace root automatically.

### Requirements

- VS Code with MCP extension support (GitHub Copilot Chat or compatible extension)
- CogniRepo installed: `pipx install cognirepo` (CPU embeddings are the default; add `[languages]` for non-Python parsers)
- Repo indexed: `cognirepo index-repo .`

### `cognirepo setup` auto-configures VS Code

`cognirepo setup` detects VS Code and prints the MCP config path. Copy or symlink
`.vscode/mcp.json.example` → `.vscode/mcp.json` to activate.

---

## GitHub Copilot Integration

GitHub Copilot Chat in VS Code supports MCP tools when configured via `.vscode/mcp.json`.

### Setup

1. Install [GitHub Copilot](https://marketplace.visualstudio.com/items?itemName=GitHub.copilot) and
   [GitHub Copilot Chat](https://marketplace.visualstudio.com/items?itemName=GitHub.copilot-chat)
2. Configure `.vscode/mcp.json` (see [VS Code MCP Setup](#vs-code-mcp-setup) above)
3. Run `cognirepo index-repo .` so the index is populated
4. Open Copilot Chat — CogniRepo tools appear as available context sources

### Usage

In Copilot Chat, CogniRepo tools activate automatically when Copilot needs code context.
You can also invoke them explicitly:

```
@cognirepo context_pack("authentication flow")
@cognirepo lookup_symbol("hybrid_retrieve")
```

### Adding API Keys

> **Deprecated since 2.6.0.** `cognirepo ask` and the MCP tools need no API key and no agent CLI: `ask` answers from the local
> index and CogniRepo does not call a model. The key, model-list and agent-CLI sections below, and the commands behind
> them (`models`, `agents`, `test-connection`, `setup-env`), are scheduled for removal in a later release.

Set keys as environment variables before running `cognirepo serve`:

```bash
export ANTHROPIC_API_KEY=sk-ant-...      # Claude (required for COMPLEX/EXPERT tier)
export GEMINI_API_KEY=AIza...            # Gemini (required for STANDARD tier)
export OPENAI_API_KEY=sk-...             # OpenAI (optional alternative)
```

Or add to `.env` (never commit this file):

```bash
ANTHROPIC_API_KEY=sk-ant-...
GEMINI_API_KEY=AIza...
```

### Keep model ids current

Defaults in `classifier.py` can go stale when a provider retires a model. `cognirepo models refresh` asks each provider
with a key what it offers and caches it for 24 h; the router then replaces a retired default or prefers a newer model
of the same family. It is opt-in and the only network call (`models list` and `clear` are local). Pin a model with
`model_overrides.pin` if you want one fixed; see [CLI_REFERENCE.md](CLI_REFERENCE.md#cognirepo-models).

### No API key? Use an agent CLI you already have

If `claude`, `codex` or `gemini` is installed and logged in, it could answer `cognirepo ask` instead of an API key
(deprecated: `ask` no longer routes to a model):

```bash
cognirepo agents list                 # what is installed (local only, no quota)
cognirepo agents enable codex         # opt in; claude and gemini also need --accept-terms-risk
cognirepo agents probe codex          # one tiny real call to confirm the login works
```

CLIs run headless with tools, MCP and hooks off. They use your own subscription quota and receive repo-derived
context from your query. API keys are tried first when both exist (`provider_preference: "cli"` flips that).
The vendors' terms for this are reported to be restrictive for `claude` and `gemini`; see `cognirepo agents` in
[CLI_REFERENCE.md](CLI_REFERENCE.md#cognirepo-agents).

MCP tools and `cognirepo ask` work without any API keys or CLIs: `ask` is local-only by design and exits 1 when the
local index has no answer (the MCP tools `context_pack`, `episodic_search`, `lookup_symbol` and `who_calls` go further).

---

## Claude Code Behaviour Hooks

CogniRepo ships two Claude Code hooks that activate automatically when you run
`cognirepo setup` inside a project with a `.claude/` directory.

| Hook | Trigger | What it does |
|------|---------|--------------|
| `tools/behaviour_hook.py` | Every user prompt | Queues the prompt (`graph/behaviour_hook_queue.jsonl`) and updates a small summary (`graph/behaviour_summary.json`), then emits a compact framing hint so Claude adapts its response style. It does not load the graph or rewrite `behaviour.json`, so it adds about 20 ms whatever the store size; the next tracker save folds the queue into `behaviour.json` |
| `tools/sync_claude_memory.py` | Every `Write` tool call | Syncs newly written Claude memory files (`.claude/projects/.../memory/*.md`) into the semantic FAISS store |

`cognirepo setup` writes both hooks into `.claude/settings.json` using the current Python
executable path so they survive virtualenv changes.

### Manual wiring (if setup was run before this feature)

```bash
cognirepo setup   # re-run — idempotent: Enter at every prompt keeps your saved settings, only adds missing entries
```

Or add manually to `.claude/settings.json`:

```json
{
  "hooks": {
    "UserPromptSubmit": [
      {"hooks": [{"type": "command", "command": "python /path/to/project/tools/behaviour_hook.py /path/to/project"}]}
    ],
    "PostToolUse": [
      {"matcher": "Write", "hooks": [{"type": "command", "command": "python /path/to/project/tools/sync_claude_memory.py"}]}
    ]
  }
}
```

### Effect

After 2+ queries, `get_user_profile()` returns a `framing_hints` string. The `UserPromptSubmit`
hook prints this as a system-reminder before each Claude response — no MCP call required.
`sync_claude_memory.py` ensures any notes you save via Claude Code's memory system are
immediately searchable via `retrieve_memory()`.

---

## Personas

Opt-in only (COGNIREPO-402) — a persona is never enabled automatically, only by an explicit
request. Set it with the existing preference tool — no new tool, no schema change:

```
record_user_preference("persona", "mentor")   # or "pair" / "caveman"
record_user_preference("persona", "none")     # clear it — opt-in means you can opt back out (COGNIREPO-400-D01)
```

`get_user_profile()` then additionally returns `active_persona` and `persona_behavior`; both
keys are absent entirely when no persona is set OR after clearing one (zero behavior change from
the pre-402 baseline). An unknown persona name is rejected outright — `{"recorded": false,
"error": "unknown persona '...' — valid: ['caveman', 'mentor', 'pair']"}` — nothing silently
no-ops. `"none"` is reserved to mean "clear" — it is not a 4th persona.
Clearing also turns off a persona set globally with `cognirepo user-prefs --set persona …`, for this repo,
until it is set from the CLI again.

Exactly three personas, each a concrete behavior delta — never a decorative tone label:

| Persona | Retrieval depth | Verbosity | Tone |
|---|---|---|---|
| `mentor` | +1 — includes episodic context by default | Full explanations | Links responses to related past decisions/history |
| `pair` | Default | Default, plus mood-aware phrasing | Current default-equivalent behavior |
| `caveman` | Default | Economy/telegraphic output (full spec: COGNIREPO-403) | Complete-information, no filler — opt-in only, never auto-enabled |

Precedence, same as `framing_hints`/`mood`: **explicit user request > persona >
framing_hints/mood.** A persona shapes *how* Claude answers; it never overrides *what* the user
actually asked for.

### Caveman mode (COGNIREPO-403)

The flagship persona — an output-side token reducer mirroring `context_pack`'s input-side
reduction. Compresses **style**, never content: every file:line reference, number, and caveat
must survive; only preamble, hedging, restatement, and transition phrasing get dropped. When
active, `get_user_profile()` additionally returns an `output_contract` string carrying this
instruction (~57 tokens, served only while caveman is active).

Three before/after examples, token counts measured with `tiktoken` (`cl100k_base`):

**1. Explaining a bug fix**
- OFF (67 tok): "I looked into the failing test and it turns out the root cause is that the
  fixture creates the index before the config is patched, so the path resolver still points at
  the old directory. You can fix this by moving the monkeypatch above the fixture, since that
  ordering issue is what causes the stale path to leak into the test run."
- ON (37 tok): "Root cause: fixture builds index before config patch → stale path. Fix: move
  monkeypatch above fixture, tests/test_x.py:42. Caveat: also used by test_y."
- **45% reduction**, root cause / fix / file:line / caveat all retained.

**2. A lookup-style question**
- OFF (62 tok): "Sure, let me check where that function is defined for you. After looking
  through the codebase I found that retrieve_memory is defined in the tools/memory.py file,
  specifically on line 42, and it looks like it gets called from a couple of different places in
  the API routes as well as the CLI."
- ON (25 tok): "retrieve_memory: tools/memory.py:42. Callers: api/routes/memory.py:28,
  cli/main.py:110."
- **60% reduction**, file:line and both callers retained.

**3. Explaining a how-to**
- OFF (68 tok): "To add support for a new language you will want to start by creating a new
  grammar file. The convention here is to place it under language_grammars/ named after the
  language, and then you will also need to register it in a couple of other places so that both
  the indexer and the CLI recognize the new language correctly going forward."
- ON (42 tok): "Add language: create language_grammars/<lang>.py. Register in
  language_registry.py:_GRAMMAR_MAP and interface/cli/service_detect.py:_SERVICE_MARKERS. Both
  required — CLAUDE.md invariant."
- **38% reduction**, both required registration points and the invariant caveat retained.

These are illustrative. The real measurement (COGNIREPO-404, 20-question harness,
`scripts/persona_bench.py`) found **57.3% median token reduction** — well past the 40% bar — but
missed the strict accuracy-delta gate (measured −8.8pp against a ≤2pp bar), because caveman mode
scored *equal or higher* accuracy on every single question, never lower — the substring-based
fact scorer penalizes natural paraphrasing more than it penalizes terseness. See
`docs/METRICS.md#output-side-persona-measurements--2026-08-24` for the full numbers and
methodology. **Status: experimental** — real numbers, not a validated zero-accuracy-cost claim.

After sustained QUICK-tier query usage (mostly simple lookups), the profile payload may also
carry a one-line `persona_suggestion` nudging toward caveman — advisory only, never
auto-enables it. Dismiss permanently with
`record_user_preference("persona_suggestion_dismissed", "true")`.
