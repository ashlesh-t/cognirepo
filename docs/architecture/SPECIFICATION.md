# CogniRepo — Architecture

This document is the authoritative reference for CogniRepo's system design, component
responsibilities, and data flow. Read this before touching any code.

---

## The Single Rule

> **`tools/` is the only entry point to the memory engine.**
>
> MCP stdio is the active transport. No business logic lives in adapters.
> If you are writing logic in `server/mcp_server.py` — stop. Move it to a function
> in `tools/` and call that function from the adapter.

PRs that put logic directly in adapters will not be merged. This rule is what keeps
all three transports consistent and testable.

---

## Component Responsibility Table

| Package | Owns | Does not own |
|---|---|---|
| `memory/` | FAISS store/retrieve, episodic log, embeddings, circuit breaker | Retrieval scoring |
| `memory/project_memory.py` | Shared FAISS index per org/project — cross-repo knowledge layer | Per-project config |
| `graph/` | NetworkX graph structure, behaviour tracker | Embedding, retrieval |
| `indexer/` | tree-sitter parsing, file watching, reverse index | Graph building |
| `retrieval/` | Hybrid 3-signal scoring (vector + graph + behaviour); AST is a pre-scorer | Direct FAISS calls |
| `retrieval/cross_repo.py` | Project-scoped and org-scoped sibling repo search | Local memory |
| `tools/` | Architecture rule enforcement — all callers go through here | Business logic |
| `orchestrator/` | Classify, build context, route to model, post-process | Storage |
| `server/` | MCP stdio adapter only | Any logic |
| `security/` | Encryption at rest, keychain integration | Any logic |
| `adapters/` | OpenAI spec + Cursor config export | Any logic |
| `vector_db/factory.py` | Selects FAISS or ChromaDB adapter via `config.json → storage.vector_backend` | Storage logic |
| `config/orgs.py` | Org → Project → Repo hierarchy; shared memory path resolution | Memory storage |

---

## Data Flow

```
User / AI Tool
    │
    ├── MCP stdio         server/mcp_server.py
              │
         tools/           ← ONLY entry point to memory engine
              │
    ┌─────────┼──────────────────────┐
    ▼         ▼                      ▼
memory/    retrieval/hybrid.py    graph/
FAISS      (3-signal merge:       NetworkX
episodic   vector + graph         behaviour
embeddings + behaviour)           tracker
              │
         ↑ AST pre-scorer (expands candidates)
         ↑ Episodic side-channel (separate BM25 pipeline)
              │
         indexer/
         tree-sitter parser
         (Python, JS, TS, Java, Go, Rust, C++)
              │
         .cognirepo/
         (Fernet encrypted if storage.encrypt: true)
```

### Local query path (CLI `ask`)

`ask` is local-only by design (#269): CogniRepo supplies context to the AI agent the user already runs and does not
call a model itself. The model router, adapters and provider commands are deprecated and scheduled for removal.

```
cognirepo ask "where is verify_token defined?"
    │
    ▼
orchestrator/classifier.py      — score the query → tier (shown with --verbose)
    ▼
orchestrator/context_builder.py — hydrate a ContextBundle from the local stores
    ▼
orchestrator/router.py::try_local_resolve — where is / who calls / list files / graph stats /
    │                              recent history / embedded docs index (internal
    │                              package notes only; not how-to questions about CogniRepo)
    ▼
answer on stdout (exit 0)   or   "No local answer" + the MCP tools to use on stderr (exit 1)
```

The MCP server separately records each agent session's tool calls through `orchestrator/session.py`
(`.cognirepo/sessions/`, read by `get_session_history`).

### Init wizard + MCP connector setup

```
cognirepo init   (interactive TTY)
    │
    ▼
cli/wizard.py           — 5-step powerlevel10k-style prompt
    │  project name, encrypt, languages, MCP targets, org/project
    ▼
cli/init_project.py     — scaffold dirs, write config.json
    │
    ├── .cognirepo/config.json   — project_name, model{provider/model},
    │ storage.encrypt, storage.vector_backend, org, project
    ├── .claude/CLAUDE.md        — project instructions (from STD_PROMPTS/claude_mcp.md)
    ├── .claude/settings.json    — MCP connector: cognirepo-<name> → cognirepo serve --project-dir
    ├── .gemini/COGNIREPO.md     — Gemini instructions (from STD_PROMPTS/gemini_mcp.md)
    └── .gemini/settings.json    — MCP connector: cognirepo-<name> → cognirepo serve --project-dir
```

### Project isolation (multi-project / multi-team)

```
Team A opens /projects/alpha/   Team B opens /projects/beta/
    │                               │
    ├── .claude/settings.json       ├── .claude/settings.json
    │   cognirepo-alpha             │   cognirepo-beta
    │   --project-dir /projects/alpha  --project-dir /projects/beta
    │                               │
    ▼                               ▼
cognirepo serve                 cognirepo serve
  --project-dir /projects/alpha   --project-dir /projects/beta
    │                               │
    ▼                               ▼
/projects/alpha/.cognirepo/     /projects/beta/.cognirepo/
  vector_db/ graph/ index/        vector_db/ graph/ index/
  (alpha's memories only)         (beta's memories only)
```

Each AI tool connection (Claude, Gemini, etc.) is a separate OS process locked to one
project directory via `--project-dir`. Data **never crosses project boundaries**.

---

## Storage Layout

All CogniRepo data lives under `.cognirepo/` in the project root. Nothing is written outside it.

```
.cognirepo/
  config.json                  — project config (project_name, model registry, redis)
  vector_db/
    semantic.index             — FAISS IndexFlatL2 binary (vector_db/local_vector_db.py)
  memory/
    semantic_metadata.json     — per-vector metadata (text, source, importance, timestamp)
    episodic.json              — append-only episodic event journal (JSON lines)
    episodic_archive.json      — rotated events when episodic_max_events is exceeded
  graph/
    graph.pkl                  — serialised NetworkX DiGraph (carries G.graph["journal_seq"])
    graph.journal              — append-only mutation journal (data/graph/journal.py); replay skips seq <= journal_seq; compacted by KnowledgeGraph.save()
  index/
    ast_index.json             — full AST index + reverse_index dict (indexer/ast_indexer.py)
    ast_metadata.json          — parallel FAISS metadata for AST symbol vectors
  sessions/
    <uuid>.json                — individual conversation session files
    current.json               — pointer to the most recent session
  errors/
    <date>.log                 — timestamped error log (no raw tracebacks to users)

.claude/                       — Claude Code project-level config (auto-generated by init)
  CLAUDE.md                    — instructions for Claude on how to use CogniRepo tools
  settings.json                — MCP connector (cognirepo-<name> --project-dir <path>)

.gemini/                       — Gemini CLI project-level config (auto-generated by init)
  COGNIREPO.md                 — instructions for Gemini on how to use CogniRepo tools
  settings.json                — MCP connector (cognirepo-<name> --project-dir <path>)

STD_PROMPTS/                   — bundled markdown templates (inside the cognirepo package)
  claude_mcp.md                — template rendered → .claude/CLAUDE.md
  gemini_mcp.md                — template rendered → .gemini/COGNIREPO.md
```

---

## Complexity Classifier Signals

`orchestrator/classifier.py` — rule-based multi-signal weighted scorer. No ML, no training data.

| Signal | Weight | Logic |
|--------|--------|-------|
| Reasoning keywords (why, compare, refactor, …) | +3 | per keyword |
| Lookup keywords (what is, show, list, find, get) | -2 | per keyword |
| Vague referents (it, this, that without clear noun) | +2 | per unresolved ref |
| Cross-entity count (fn/file/class mentions) | +1.5 | per entity above 2 |
| Context dependency (episodic/graph history ref) | +3 | binary |
| Query token length | +0.5 | per 10 tokens after first 20 |
| Imperative + abstract combo (implement, build, …) | +5 | binary |

<!-- Thresholds are authoritative here. See _TIER_* constants in orchestrator/classifier.py -->
**Score thresholds:**
- ≤2    → **QUICK** — single-token, trivial — local resolver (zero-API)
- ≤4    → **STANDARD** — quick lookup, factual, single-entity — Gemini Flash / Grok
- ≤9    → **COMPLEX** — moderate reasoning — Gemini Flash / Claude Sonnet
- >9    → **EXPERT** — cross-file, architectural, ambiguous — Claude Opus

**Confidence** (COGNIREPO-703): `ClassifierResult.confidence` (`[0, 1]`) is the normalized
distance from the final score to the nearest tier boundary above — 1.0 far from any boundary
(decisive), 0.0 sitting exactly on one (near-miss). Purely diagnostic; never affects which tier
a query lands in.

**Hard overrides** (bypass score):
- `"full context"` / `"everything related"` → always EXPERT
- Single word / single symbol → always **QUICK**
- Error trace in query → always COMPLEX minimum

**Error handling:** All model errors write to `.cognirepo/errors/<date>.log`. Users see a
friendly one-liner message, never a raw Python traceback.

---

## Multi-Language Indexing

tree-sitter replaces the stdlib `ast` module as the primary parser. It provides a consistent
CST-based API across 40+ languages via grammar packages, without any Python-specific quirks.

Python indexing continues to work even without `tree-sitter-python` installed, via a stdlib
`ast` fallback path. All other languages require the corresponding grammar package.

Install additional languages:

```bash
pip install cognirepo[languages]   # Python, JS, TS, Java, C#, Go, Rust, Ruby, C++, Swift, Kotlin, PHP
```

The `indexer/language_registry.py` module handles lazy grammar loading and caching.
`is_supported(path)` returns `True` if the grammar is installed or the file is `.py`.

Full language support details and the roadmap for adding new languages: [LANGUAGES.md](../LANGUAGES.md)

---

## Model discovery

`resolve_model(provider, tier, configured)` (classifier.py) is the single read path. Order: `model_overrides.pin` ->
a model the user set (anything not in `hardcoded_models()`) -> a fresh cache via `model_discovery.pick_for_tier` ->
`configured`. Fresh means < 24 h, same tier rules (`rules_hash`) and same API key (fingerprint). Every rung is total:
any error returns `configured`. `DEFAULT_MODELS_BY_PROVIDER` and `ADAPTER_STANDALONE_DEFAULTS` are never mutated.

## Agent CLIs as backends

Besides API-key providers, `router._ordered_backends()` includes enabled agent CLIs as providers named
`<agent>-cli` (`claude-cli`, `codex-cli`, `gemini-cli`), served by `model_adapters/cli_adapter.py`. Enablement is
per repo (`cli_providers` in `config.json`, set by `cognirepo agents enable`); readiness is per user
(`~/.cognirepo/provider_status.json`). A CLI that fails with an auth error is skipped until `agents probe`
succeeds. Tier -> model for `claude` uses aliases in `classifier.CLI_TIER_ALIASES`; `codex` and `gemini` use the
CLI's own default model.

## Adding a Model Adapter

See [CONTRIBUTING.md](../../CONTRIBUTING.md) for the full guide. In brief:

1. Create `orchestrator/model_adapters/<name>_adapter.py`
2. Implement `call(prompt, system, tools, max_tokens) → ModelResponse` and
   `stream_call(prompt, system, tools) → Iterator[str]`
3. Add the provider to the fallback chain in `orchestrator/router.py` and document
   it in the provider table in `USAGE.md`

---

## Adding a CLI Tool

See [CONTRIBUTING.md](../../CONTRIBUTING.md) for the full guide. In brief:

1. Create `tools/<name>.py` — wraps existing `memory/` or `graph/` methods, no direct FAISS calls
2. Add `@mcp.tool()` decorated function in `server/mcp_server.py`
3. Run `python scripts/gen_tool_specs.py` to regenerate `interface/server/manifest.json` (plus `glama.json` and `interface/adapters/`)

---

## Diagrams

The component map and the hybrid 3-signal retrieval pipeline (AST pre-scorer →
vector + graph + behaviour merge) are documented as ASCII diagrams in
[README.md](../../README.md) ("How it works") and [docs/ARCHITECTURE.md](../ARCHITECTURE.md).
The earlier placeholder PNGs under `docs/architecture/diagrams/` were removed in v1.1.0.
