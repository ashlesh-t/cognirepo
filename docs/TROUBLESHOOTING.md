# CogniRepo Troubleshooting

Run `cognirepo doctor` first — it catches most issues automatically.

---

## Index Problems

### lookup_symbol / semantic_search_code return empty results

**Symptom:** Queries return `[]` even though the function clearly exists in the codebase.

**Cause:** AST index is empty or stale.

**Fix:**
```bash
cognirepo index-repo .
```

Run this whenever you add new files, rename modules, or after a large git pull.

---

### cognirepo doctor shows "AST index — 0 symbols"

**Cause:** Index was never built, or `.cognirepo/index/ast_index.json` is corrupt/empty.

**Fix:**
```bash
cognirepo index-repo .
```

---

### context_pack always returns `status: "no_confident_match"`

**Cause 1:** Index empty — fix above.

**Cause 2:** FAISS vector index empty (symbols indexed but not embedded).

**Fix:**
```bash
cognirepo index-repo .          # rebuilds AST + FAISS
```

Check FAISS state:
```bash
cognirepo doctor                # shows "FAISS index — N vectors"
```
N should be > 0.

**Cause 3:** The query shares no word with any retrieved code and the best vector score is low
(typical for a misspelt name or a very vague phrase). Use an exact symbol name or different
keywords, or fall back to grep. To loosen the check, lower `COGNIREPO_MIN_VECTOR_CONFIDENCE`
(default `0.45`; `0` turns the check off).

---

### architecture_overview returns "Summaries not found"

**Cause:** `summaries.json` not generated yet.

**Fix:**
```bash
cognirepo summarize
```

---

### Index has data but wrong/old symbols (stale index)

**Symptom:** `doctor` shows symbols > 0 but recently added functions aren't found.

**Fix:** Rebuild the index from scratch (keeps memory and graph):

```bash
rm -rf .cognirepo/index/
cognirepo index-repo .
```

---

## Installation Problems

### pip install cognirepo pulls NVIDIA/CUDA packages (~1.5 GB)

**Cause:** Old version (≤ 1.0.0) used `sentence-transformers` which depends on PyTorch + CUDA.

**Fix:** Upgrade to 1.1.0+:
```bash
pip install --upgrade cognirepo
```

Version 1.1.0+ uses `fastembed` (ONNX, ~50 MB, no GPU required).

---

### ModuleNotFoundError: No module named 'fastembed'

**Cause:** Installed into wrong Python environment (system vs venv).

**Diagnosis:**
```bash
which pip
which python
which pytest
```
All three should point to the same environment.

**Fix (venv):**
```bash
source venv/bin/activate
pip install fastembed
```

**Fix (no venv):**
```bash
pip install --upgrade cognirepo
```

---

### ModuleNotFoundError: No module named 'fastembed' during pytest

**Cause:** `ASTIndexer` imports `get_model` at module level — collection fails if fastembed not installed.

**Fix:** Install fastembed in the same environment as pytest:
```bash
pip install fastembed
pytest tests/
```

---

### ImportError: cannot import 'encode' from 'TextEmbedding'

**Cause:** Code using old `sentence-transformers` API (`model.encode(text)`) after migration to fastembed.

**Fix:** Replace all `model.encode(text)` with:
```python
next(iter(model.embed([text])))          # single text → ndarray
np.array(list(model.embed(texts)))       # batch → ndarray shape (N, 384)
```

---

## pytest Failures

### Tests fail with "lookup_symbol missed known symbols"

**Cause:** AST index stale or empty.

**Fix:**
```bash
cognirepo index-repo .
pytest tests/
```

---

### Tests fail with "precision@3 = 0%"

**Cause:** FAISS vector index empty — embeddings not built.

**Fix:**
```bash
cognirepo index-repo .
pytest tests/
```

---

### Tests fail with "StopIteration" in embed calls

**Cause:** Mock for fastembed not returning an iterable. Pattern `MagicMock()` returns a non-iterable on `.embed()`.

**Fix:** Use this mock pattern:
```python
fake_model = MagicMock()
fake_model.embed.side_effect = lambda texts: iter([np.zeros(384, dtype="float32") for _ in texts])
with patch("indexer.ast_indexer.get_model", return_value=fake_model):
    ...
```

---

### 5 tests skip with "AST index empty — run cognirepo index-repo ."

This is expected behaviour on a fresh clone. Not a bug.

**Fix:**
```bash
cognirepo index-repo .
pytest tests/
```

---

## MCP / AI Tool Problems

### Claude / Gemini / Cursor can't see CogniRepo tools

**Cause 1:** MCP not configured for that tool.

**Fix:**
```bash
cognirepo mcp-setup           # re-run MCP setup wizard
```

Or run full setup again:
```bash
cognirepo setup
```

**Cause 2:** Server not running.

**Fix:** CogniRepo uses stdio MCP — no persistent server needed. The AI tool starts it on demand. If it still fails, check the MCP config file:

- Claude Code: `~/.claude/settings.json` → should have a `cognirepo` entry under `mcpServers`
- Gemini CLI: `~/.config/gemini/settings.json`
- Cursor: `.cursor/mcp.json`
- VS Code: `.vscode/mcp.json`

---

### cognirepo doctor shows "MCP tools — N expected tool(s) not registered"

**Cause:** Server module import failed (usually a missing dependency).

**Fix:**
```bash
pip install -e ".[dev]"
cognirepo doctor --verbose
```

---

### get_user_profile returns `{"behaviour_tracking": "disabled"}`

This is correct if you didn't enable behaviour tracking during setup.

**Enable it:**
```bash
# Edit .cognirepo/config.json
{"behaviour_tracking": true}
```

Or re-run setup:
```bash
cognirepo setup
```

---

## Cross-repo / Org Problems

### org_wide_search returns empty

**Cause:** No repos linked yet.

**Fix:**
```bash
# In each repo you want to link:
cognirepo init --parent-repo /path/to/main-repo
```

Or link manually:
```python
# via MCP tool
link_repos("/path/to/repo-a", "/path/to/repo-b", "IMPORTS")
```

---

### get_children() always returns empty list

**Fixed in v1.1.0.** Upgrade:
```bash
pip install --upgrade cognirepo
```

---

## Processes, Locks & Hooks

### "The CogniRepo store is busy" (exit 75, `busy: true`)

Another process (often another agent saving a large index) held a store lock for longer than this one
would wait (15 s for most stores). **Nothing was changed** — retry in a moment. The CLI exits 75
(`EX_TEMPFAIL`); an MCP tool returns `{"error": …, "busy": true, "retryable": true}`.
The response also names the `tool`. This applies to write tools including `log_episode`,
`record_decision`, `supersede_learning`, `record_error`, `record_user_preference`, and `link_repos`,
as well as the traced memory/retrieval tools. A busy write does not return its success flag.

If it persists, look for something stuck rather than touching lock files (they are OS advisory locks; the
kernel releases them when a process dies, and deleting the file does nothing useful):
```bash
cognirepo doctor --resources   # shows every cognirepo process, its memory and age, and stale ones
```
A lock that is held for over 10 s is also logged as a warning when it is released.

### Many `cognirepo` processes, or a lot of memory

```bash
cognirepo doctor --resources
```
Expect one watcher (~100–130 MB) per repo and one `serve` (~220 MB) per agent session. Processes marked
**STALE** belong to a deleted directory or a one-shot command that has run for hours; `cognirepo doctor`
prints the `kill` command. Older versions left watchers behind (and forked them from `index-repo`, carrying
GBs of heap) — upgrade, then stop them. Sizes and tuning: [RESOURCES.md](RESOURCES.md).

### "A watcher is already running" / `list --stop` says the watcher is inside `serve`

Only one watcher runs per repo. If a `cognirepo serve` session holds it, `cognirepo list` shows it as
`running (in serve)` and `list --stop` will not signal it (that would stop your agent's server) — it ends
with that session. To run a standalone watcher instead, stop the session that holds it.

### The post-commit hook is not indexing my commits

```bash
cat .cognirepo/hook.last      # ts / exit / files of the last run
tail .cognirepo/hook.log      # its output
cognirepo doctor              # warns on a failed last run or an outdated hook block
cognirepo install-hooks       # refresh the hook (also picks up newly supported languages)
```
Common causes: `cognirepo` not on the `PATH` git uses (exit 127 in `hook.log`), a pipx install missing
`keyring`/`cryptography` while `storage.encrypt` is on (the save fails), or no complete index yet — run a
full `cognirepo index-repo .` once, because the hook only updates an existing complete graph.

### A file I deleted still shows up in results

A file deleted in a commit or by a branch switch is hidden from retrieval at once and purged from the index
after `indexing.delete_grace_secs` (default 60), on the next hook run, watcher flush or `index-repo`. If it
still shows up, run `cognirepo doctor` (it flags a purge that never ran) and `cognirepo install-hooks`.

### The index is stale after I switched branches or pulled

`cognirepo install-hooks` also installs `post-checkout`, `post-merge` and `post-rewrite` hooks that reindex
the files that differ. `cognirepo doctor` warns when they are missing. Repos set up before this release only
have the post-commit hook — re-run `install-hooks`.

### `doctor` reports quarantined graph files

Run `cognirepo graph restore` — a quarantine may hold an intact graph (see [USAGE.md](USAGE.md#diagnostics-and-recovery)).
If `graph.pkl` is healthy the quarantines are just history; `cognirepo graph prune-quarantine` clears the
unreadable old ones.

### `behaviour.json` got smaller after upgrading

Expected: it is now bounded (newest 2,000 queries, 50 sessions, …). Learned weights, preferences and error
counts are kept; only old history is dropped. The bounds are configurable under `behaviour` in
`config.json` ([CONFIGURATION.md](CONFIGURATION.md)).

---

## General Fixes

### Graph is empty / "encrypted but could not be decrypted"

With `storage.encrypt: true`, every process that touches `.cognirepo/` (the MCP server, the
`UserPromptSubmit` hook, `index-repo`) needs the encryption key. If it cannot get it, the files are
left untouched (never quarantined) and saving is refused. The message says why, and the fix depends on it:

| The message says | Fix |
|---|---|
| `Encryption requires additional packages` | install them in that interpreter (below) |
| `there is no usable keyring backend here (<backend>)` | `keyring` and `cryptography` **are** installed; this session cannot reach the OS keychain (SSH without a desktop session, a container, another user, no D-Bus Secret Service). Run where the keychain is reachable, or install a keyring backend / set `PYTHON_KEYRING_BACKEND`. There is no other way to supply the key |
| `the OS keychain is locked` | unlock it and retry |
| `the key in this keychain does not decrypt this data` | the data was encrypted with another key (another machine, user or keychain); use the keychain it was created in |
| `storage.encrypt is off ... but this data is encrypted` | set `storage.encrypt` back to `true` in `.cognirepo/config.json` (re-running `setup` used to switch it off before #280) |

`cognirepo store-memory` and `cognirepo log-episode` report any of these as a single line, `cognirepo: nothing
was written. <path> is unreadable (...)`, and exit 1. `store-memory` validates the episodic log before it touches
the vector store, so a failed call leaves `.cognirepo/` unchanged and is safe to retry once the key is back.

For the first row, fix the interpreter, no reindex needed:
```bash
pipx inject cognirepo keyring cryptography   # or: pip install 'cognirepo[security]'
cognirepo doctor                             # flags the missing packages
```
`doctor` checks **both** the interpreter it runs in **and** the one behind the `cognirepo` on your
`PATH` (what hooks and MCP clients launch — usually a pipx venv). It reports, with the exact fix:
missing `keyring`/`cryptography` there, a keyring with no usable backend (fail/null — the key can't be
read, so encrypted stores stay locked), and a PATH `cognirepo` that is a stale snapshot of your working
tree (`pipx install --force <repo>`).

### `cognirepo serve` exits immediately / Claude Code shows `CONNECTION_CLOSED`

Usually a stale editable install (e.g. left over from an older repo layout): `interface`,
`data`, `core` only resolve when your cwd is the repo root, so an MCP client launching
`cognirepo serve` from elsewhere dies at import. `serve` now prints the import error, the
interpreter and the fix to stderr, and `cognirepo doctor` checks importability from a neutral
directory and compares the installed metadata version with the code's version:
```bash
pip install -e /path/to/cognirepo      # source checkout
pipx reinstall cognirepo               # pipx install
```

### Full reset (nuclear option)

Wipes all CogniRepo state and starts fresh:
```bash
rm -rf .cognirepo/
cognirepo setup
```

### Partial reset (index only)

Keeps memory and graph, rebuilds index:
```bash
rm -rf .cognirepo/index/
cognirepo index-repo .
```

### Check everything

```bash
cognirepo doctor --verbose
```

All lines should be ✓. Warnings (⚠) on optional language parsers are fine. `doctor` does not check model API keys: CogniRepo does not call a model.
