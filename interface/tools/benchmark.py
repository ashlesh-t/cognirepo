# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
tools/benchmark.py — Quantitative value metrics for CogniRepo.

Measures the concrete advantage CogniRepo provides to an AI agent:

  1. token_reduction_pct   — context_pack vs reading source files raw
  2. symbol_lookup_ms      — ASTIndexer.lookup_symbol latency (target < 5ms)
  3. grep_equivalent_ms    — subprocess grep timing for comparison
  4. cache_speedup_x       — warm hybrid_retrieve vs cold (target ≥ 10x)
  5. memory_recall_at_1    — top-1 accuracy for stored memories  [0..1]
  6. memory_recall_at_3    — recall@3                            [0..1]
  7. context_relevance_pct — % of context_pack sections that mention query terms

Run standalone:
    python -m tools.benchmark
    python -m tools.benchmark --json           # machine-readable JSON
    python -m tools.benchmark --compare        # compare with last run

Saved to .cognirepo/benchmark_history.jsonl for trend tracking.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

# CogniRepo's own install root (for locating its bundled tests/fixtures/golden sets) — NOT the
# repo being benchmarked. Was `Path(__file__).parent.parent` and correct while this file lived at
# tools/benchmark.py; commit 719cf60 moved it to interface/tools/benchmark.py (one level deeper)
# without updating the parent count, silently breaking every tests/fixtures/ lookup below
# (COGNIREPO-600-D01). Kept as an internal name (not part of the public benchmark API).
_PACKAGE_ROOT = Path(__file__).parent.parent.parent


def _target_repo_root() -> Path:
    """The repo actually being benchmarked — resolved the same way the rest of the suite
    resolves "current repo" (ambient cwd, matching _sample_repo_symbols' KnowledgeGraph()/
    ASTIndexer and context_pack's own resolution). Used for the naive/targeted/grep baselines,
    which must scan the target repo's source, never CogniRepo's own (COGNIREPO-600-D01)."""
    return Path.cwd()


# ─── helpers ─────────────────────────────────────────────────────────────────

def _count_tokens(text: str) -> int:
    try:
        import tiktoken
        return len(tiktoken.get_encoding("cl100k_base").encode(text))
    except Exception:  # pylint: disable=broad-except
        return max(1, len(text) // 4)


def _source_extensions() -> tuple[str, ...]:
    """Extensions of the files CogniRepo indexes (every language it has a parser for), so the
    baselines read the same source the index covers: a Rust or TypeScript repo has no ``*.py``."""
    try:
        from intelligence.indexer.language_registry import supported_extensions  # pylint: disable=import-outside-toplevel
        exts = tuple(sorted(supported_extensions()))
    except Exception:  # pylint: disable=broad-except
        exts = ()
    return exts or (".py",)


def _skip_dirs() -> frozenset[str]:
    """Directories the indexer skips (VCS, virtualenvs, ``node_modules``, build output, ...)."""
    try:
        from intelligence.indexer.ast_indexer import _effective_skip_dirs  # pylint: disable=import-outside-toplevel
        return frozenset(_effective_skip_dirs()) | {".cognirepo"}
    except Exception:  # pylint: disable=broad-except
        return frozenset({".git", "venv", ".venv", "__pycache__", "node_modules", ".cognirepo"})


def _iter_source_files(repo_root: Path):
    """Yield the indexable source files under *repo_root*, skipping the indexer's skip dirs."""
    exts = frozenset(_source_extensions())
    skip = _skip_dirs()
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = [d for d in dirnames if d not in skip]
        for name in filenames:
            if os.path.splitext(name)[1] in exts:
                yield Path(dirpath) / name


def _read_files_for_query(query_keyword: str, repo_root: Path) -> int:
    """
    Naive baseline: sum of token counts of ALL source files (any indexed language) containing
    the keyword. This inflates savings vs. real Claude Code usage (see _targeted_baseline).
    """
    total = 0
    needle = query_keyword.lower()
    for src_file in _iter_source_files(repo_root):
        try:
            text = src_file.read_text(encoding="utf-8", errors="replace")
            if needle in text.lower():
                total += _count_tokens(text)
        except OSError:
            pass
    return total


def _targeted_baseline(query_keyword: str, repo_root: Path) -> int:
    """
    Realistic baseline: grep for exact matches, read top-2 files.
    Approximates what Claude Code would actually do with targeted grep + read_file.
    """
    try:
        result = subprocess.run(
            ["grep", "-rlF", *(f"--include=*{ext}" for ext in _source_extensions()),
             *(f"--exclude-dir={d}" for d in sorted(_skip_dirs())),
             "--", query_keyword, str(repo_root)],
            capture_output=True, text=True, timeout=10,
        )
        matched_files = [Path(p) for p in result.stdout.strip().splitlines() if p][:2]
    except (subprocess.TimeoutExpired, OSError):
        return 0
    total = 0
    for src_file in matched_files:
        try:
            total += _count_tokens(src_file.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    return total


# ─── individual benchmarks ────────────────────────────────────────────────────

def measure_token_reduction(queries: list[str]) -> dict:
    """
    For each query, compare:
      raw_tokens  = tokens in all source files containing the keyword
      pack_tokens = context_pack output tokens
    Returns average savings %.
    """
    from interface.tools.context_pack import context_pack
    from data.memory.circuit_breaker import CircuitOpenError

    savings_naive = []
    savings_targeted = []
    details = []
    skipped = []
    for q in queries:
        keyword = q.split()[0].lower()
        naive_raw = _read_files_for_query(keyword, _target_repo_root())
        targeted_raw = _targeted_baseline(keyword, _target_repo_root())
        if naive_raw == 0:
            continue
        try:
            result = context_pack(q, max_tokens=2000)
        except CircuitOpenError as _cb_err:
            skipped.append({"query": q, "reason": "circuit_open", "detail": str(_cb_err)})
            continue
        packed = result.get("token_count", 0)
        if packed == 0:
            packed = 1  # context was empty — treat as 1 token for ratio purposes
        pct_naive = max(0.0, (naive_raw - packed) / naive_raw * 100)
        pct_targeted = (
            max(0.0, (targeted_raw - packed) / targeted_raw * 100)
            if targeted_raw > 0 else 0.0
        )
        savings_naive.append(pct_naive)
        savings_targeted.append(pct_targeted)
        details.append({
            "query": q,
            "naive_baseline_tokens": naive_raw,
            "targeted_baseline_tokens": targeted_raw,
            "packed_tokens": packed,
            "savings_vs_naive_pct": round(pct_naive, 1),
            "savings_vs_targeted_pct": round(pct_targeted, 1),
        })

    avg_naive = round(sum(savings_naive) / len(savings_naive), 1) if savings_naive else None
    avg_targeted = round(sum(savings_targeted) / len(savings_targeted), 1) if savings_targeted else None
    note = None
    if not savings_naive:
        # 0.0 would read as "no saving"; the truth is that nothing could be measured (#400)
        exts = ", ".join(_source_extensions())
        note = (
            f"not measured: none of the {len(queries)} benchmark queries matched a source file "
            f"({exts}) in this repo, so there is no raw-read baseline to compare against"
            + (f"; {len(skipped)} more were skipped (memory pressure)" if skipped else "")
        )
        print(f"  ⚠  Token reduction {note}", file=sys.stderr, flush=True)
    if skipped:
        print(f"  ⚠  {len(skipped)} quer{'y' if len(skipped)==1 else 'ies'} skipped "
              f"(CogniRepo server under memory pressure). Run: cognirepo server restart",
              file=sys.stderr, flush=True)
    return {
        "token_reduction_pct": avg_naive,
        "token_reduction_vs_targeted_pct": avg_targeted,
        "token_reduction_note": note,
        "details": details,
        "skipped": skipped,
    }


def measure_symbol_lookup(symbols: list[str]) -> dict:
    """
    Time ASTIndexer.lookup_symbol for known symbols.
    Returns mean latency in ms.
    """
    from intelligence.indexer.ast_indexer import ASTIndexer
    from data.graph.knowledge_graph import KnowledgeGraph

    idx = ASTIndexer(graph=KnowledgeGraph())
    idx.load()

    timings = []
    hit_count = 0
    for sym in symbols:
        t0 = time.perf_counter()
        results = idx.lookup_symbol(sym)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        timings.append(elapsed_ms)
        if results:
            hit_count += 1

    mean_ms = round(sum(timings) / len(timings), 3) if timings else 0.0
    return {
        "symbol_lookup_ms": mean_ms,
        "symbol_hit_rate": round(hit_count / len(symbols), 2) if symbols else 0.0,
        "symbols_tested": len(symbols),
    }


def measure_grep_equivalent(symbols: list[str]) -> dict:
    """
    Time `grep -rn --include=<every indexed extension> <symbol>` as a baseline comparison.
    """
    timings = []
    for sym in symbols:
        t0 = time.perf_counter()
        try:
            subprocess.run(
                ["grep", "-rn", *(f"--include=*{ext}" for ext in _source_extensions()),
                 *(f"--exclude-dir={d}" for d in sorted(_skip_dirs())),
                 "--", sym, str(_target_repo_root())],
                capture_output=True,
                timeout=10,
            )
        except (subprocess.TimeoutExpired, FileNotFoundError):
            pass
        elapsed_ms = (time.perf_counter() - t0) * 1000
        timings.append(elapsed_ms)

    mean_ms = round(sum(timings) / len(timings), 1) if timings else 0.0
    return {"grep_ms": mean_ms}


def measure_cache_speedup(queries: list[str]) -> dict:
    """
    Cold vs warm hybrid_retrieve — cache speedup factor.
    """
    from intelligence.retrieval.hybrid import hybrid_retrieve, invalidate_hybrid_cache

    speedups = []
    for q in queries:
        invalidate_hybrid_cache()
        t0 = time.perf_counter()
        hybrid_retrieve(q, top_k=5)
        cold_ms = (time.perf_counter() - t0) * 1000

        t1 = time.perf_counter()
        hybrid_retrieve(q, top_k=5)
        warm_ms = (time.perf_counter() - t1) * 1000

        if warm_ms > 0:
            speedups.append(cold_ms / warm_ms)

    mean_speedup = round(sum(speedups) / len(speedups), 1) if speedups else 0.0
    return {"cache_speedup_x": mean_speedup}


def measure_memory_recall(test_memories: list[str]) -> dict:
    """
    Store memories and verify they surface in FAISS top-k results.
    Uses direct vector search (retrieve_memory) rather than hybrid_retrieve
    because hybrid may rank AST symbols above freshly-stored memories.
    Recall@k = fraction where stored text appears in the top-k results.
    """
    from interface.tools.store_memory import store_memory
    from interface.tools.retrieve_memory import retrieve_memory
    from intelligence.retrieval.hybrid import invalidate_hybrid_cache

    stored = []
    for text in test_memories:
        store_memory(text, source="benchmark")
        stored.append(text)

    recall_at_1 = 0
    recall_at_3 = 0
    for text in stored:
        # Use the unique prefix (first token contains timestamp) as anchor query
        unique_prefix = text.split()[0]  # e.g. "cognirepo_bench_1775420000_a:"
        invalidate_hybrid_cache()  # must flush — new memories aren't in the cache
        results = retrieve_memory(text, top_k=5)
        retrieved_texts = [r.get("text", "").lower() for r in results]

        # The unique prefix guarantees we only match the exact stored memory
        def _is_hit(candidate_texts, _prefix=unique_prefix):
            return any(_prefix.lower() in t for t in candidate_texts)

        if _is_hit(retrieved_texts[:1]):
            recall_at_1 += 1
        if _is_hit(retrieved_texts[:3]):
            recall_at_3 += 1

    n = len(stored)
    return {
        "memory_recall_at_1": round(recall_at_1 / n, 2) if n else 0.0,
        "memory_recall_at_3": round(recall_at_3 / n, 2) if n else 0.0,
        "memories_tested": n,
    }


def measure_precision_at_k(golden: list[dict] | None = None, k: int = 3) -> dict:
    """
    precision@k = fraction of queries where expected_file_pattern appears in top-k sections.
    Loads golden set from tests/fixtures/benchmark_golden.json if not provided.
    """
    from interface.tools.context_pack import context_pack

    if golden is None:
        import os as _os
        _fixtures = _PACKAGE_ROOT / "tests" / "fixtures"
        _repo_name = _os.path.basename(_os.getcwd())
        _repo_specific = _fixtures / f"benchmark_golden_{_repo_name}.json"
        golden_path = _repo_specific if _repo_specific.exists() else _fixtures / "benchmark_golden.json"
        if not golden_path.exists():
            return {"precision_at_1": 0.0, "precision_at_3": 0.0, "queries_tested": 0,
                    "error": "golden file not found"}
        import json as _json
        golden = _json.loads(golden_path.read_text(encoding="utf-8"))

    hits_at_1 = 0
    hits_at_3 = 0
    tested = 0

    for entry in golden:
        query = entry.get("query", "")
        pattern = entry.get("expected_file_pattern", "")
        if not query or not pattern:
            continue
        try:
            result = context_pack(query, max_tokens=2000)
        except Exception:  # pylint: disable=broad-except
            continue
        sections = result.get("sections", [])
        if not sections:
            continue
        tested += 1
        sources_k1 = [s.get("file", s.get("source", "")) for s in sections[:1]]
        sources_k3 = [s.get("file", s.get("source", "")) for s in sections[:k]]
        if any(pattern in src for src in sources_k1):
            hits_at_1 += 1
        if any(pattern in src for src in sources_k3):
            hits_at_3 += 1

    return {
        "precision_at_1": round(hits_at_1 / tested, 3) if tested else 0.0,
        "precision_at_3": round(hits_at_3 / tested, 3) if tested else 0.0,
        "queries_tested": tested,
    }


def measure_latency(golden: list[dict] | None = None, repeats: int = 3) -> dict:
    """
    Run each golden query `repeats` times, record wall-clock time.
    Returns p50, p95, p99 in ms.
    """
    from interface.tools.context_pack import context_pack
    import statistics

    if golden is None:
        import os as _os
        _fixtures = _PACKAGE_ROOT / "tests" / "fixtures"
        _repo_name = _os.path.basename(_os.getcwd())
        _repo_specific = _fixtures / f"benchmark_golden_{_repo_name}.json"
        golden_path = _repo_specific if _repo_specific.exists() else _fixtures / "benchmark_golden.json"
        if not golden_path.exists():
            return {"latency_p50_ms": 0.0, "latency_p95_ms": 0.0, "latency_p99_ms": 0.0,
                    "error": "golden file not found"}
        import json as _json
        golden = _json.loads(golden_path.read_text(encoding="utf-8"))

    timings_ms: list[float] = []
    for entry in golden:
        query = entry.get("query", "")
        if not query:
            continue
        for _ in range(repeats):
            t0 = time.perf_counter()
            try:
                context_pack(query, max_tokens=2000)
            except Exception:  # pylint: disable=broad-except
                pass
            timings_ms.append((time.perf_counter() - t0) * 1000)

    if not timings_ms:
        return {"latency_p50_ms": 0.0, "latency_p95_ms": 0.0, "latency_p99_ms": 0.0,
                "latency_samples": 0}

    timings_ms.sort()
    n = len(timings_ms)

    def _percentile(pct: float) -> float:
        idx = int(pct / 100 * n)
        idx = max(0, min(idx, n - 1))
        return round(timings_ms[idx], 1)

    return {
        "latency_p50_ms": _percentile(50),
        "latency_p95_ms": _percentile(95),
        "latency_p99_ms": _percentile(99),
        "latency_samples": n,
    }


def measure_context_relevance(queries: list[str]) -> dict:
    """
    For each query, check what fraction of context_pack sections
    contain at least one query keyword.
    """
    from interface.tools.context_pack import context_pack

    relevance_scores = []
    for q in queries:
        keywords = [w.lower() for w in q.split() if len(w) > 3]
        result = context_pack(q, max_tokens=2000)
        sections = result.get("sections", [])
        if not sections:
            continue
        relevant = sum(
            1 for s in sections
            if any(kw in s.get("content", "").lower() for kw in keywords)
        )
        relevance_scores.append(relevant / len(sections))

    avg = round(sum(relevance_scores) / len(relevance_scores) * 100, 1) if relevance_scores else 0.0
    return {"context_relevance_pct": avg}


# ─── full benchmark run ───────────────────────────────────────────────────────

# Last-resort fallback only (COGNIREPO-600-D02) — CogniRepo's own vocabulary, relevant when
# benchmarking CogniRepo itself but not any external repo. Prefer _sample_repo_queries().
_DEFAULT_BENCHMARK_QUERIES = [
    "store_memory implementation",
    "context_pack token budget",
    "hybrid_retrieve BM25 vector",
    "EpisodicMemory search episodes",
    "knowledge graph node edges",
]

_BENCHMARK_SYMBOLS = [
    "context_pack",
    "hybrid_retrieve",
    "store_memory",
    "log_event",
    "lookup_symbol",
]

def _sample_repo_symbols(n: int = 5) -> list[str]:
    """
    Sample n symbol names from the current repo's AST index.
    Falls back to _BENCHMARK_SYMBOLS if the index is empty or unreadable
    (e.g. running against CogniRepo itself).
    """
    try:
        from intelligence.indexer.ast_indexer import ASTIndexer
        from data.graph.knowledge_graph import KnowledgeGraph
        idx = ASTIndexer(graph=KnowledgeGraph())
        idx.load()
        rev = idx.index_data.get("reverse_index", {})
        if len(rev) >= n:
            import random
            return random.sample(list(rev.keys()), n)
    except Exception:  # pylint: disable=broad-except
        pass
    return list(_BENCHMARK_SYMBOLS)


def _sample_repo_queries(n: int = 5) -> list[str]:
    """
    Build n natural-language queries relevant to the repo actually being benchmarked
    (COGNIREPO-600-D02 — _BENCHMARK_QUERIES/_DEFAULT_BENCHMARK_QUERIES is CogniRepo's own
    vocabulary and produced 0.0/unrepresentative token_reduction_pct on external repos).

    Same fallback shape as _sample_repo_symbols:
      1. Prefer the repo-specific golden fixture (tests/fixtures/benchmark_golden_<repo>.json) —
         already hand-curated, repo-relevant queries, reused rather than re-invented.
      2. Else sample real symbol names from the target repo's own AST index and build simple
         queries from them.
      3. Else fall back to _DEFAULT_BENCHMARK_QUERIES (correct when benchmarking CogniRepo
         itself — its own vocabulary IS the relevant one there).
    """
    try:
        _repo_name = os.path.basename(os.getcwd())
        _repo_specific = _PACKAGE_ROOT / "tests" / "fixtures" / f"benchmark_golden_{_repo_name}.json"
        if _repo_specific.exists():
            golden = json.loads(_repo_specific.read_text(encoding="utf-8"))
            queries = [g["query"] for g in golden if g.get("query")]
            if queries:
                return queries[:n]
    except Exception:  # pylint: disable=broad-except
        pass

    symbols = _sample_repo_symbols(n)
    if symbols and symbols != list(_BENCHMARK_SYMBOLS):
        return [f"{sym} implementation" for sym in symbols]

    return list(_DEFAULT_BENCHMARK_QUERIES)[:n]

def _benchmark_memories() -> list[str]:
    """Generate unique benchmark memories using timestamp to avoid FAISS pollution."""
    ts = int(time.time())
    return [
        f"cognirepo_bench_{ts}_a: token reduction packing context code snippets",
        f"cognirepo_bench_{ts}_b: symbol lookup ASTIndexer reverse index file line",
        f"cognirepo_bench_{ts}_c: hybrid retrieval vector graph behaviour signals",
    ]


def run_benchmark() -> dict:
    """Run all benchmarks and return a consolidated metrics dict."""
    from data.memory.circuit_breaker import CircuitOpenError

    print("Running CogniRepo benchmark...", file=sys.stderr, flush=True)

    _repo_queries = _sample_repo_queries(5)

    print("  [1/7] Token reduction...", file=sys.stderr, flush=True)
    try:
        token_metrics = measure_token_reduction(_repo_queries)
    except CircuitOpenError as _cb_err:
        print(
            f"\n⚠  Benchmark aborted at step [1/7]: CogniRepo server is under memory pressure.\n"
            f"   Error: {_cb_err}\n"
            f"   Fix:   cognirepo server restart\n",
            file=sys.stderr, flush=True,
        )
        return {"aborted": True, "reason": "circuit_open", "detail": str(_cb_err)}

    # Steps 2–7 share the same memory-pressure failure mode as step 1:
    # any embedding/store call can raise CircuitOpenError on large repos.
    # Previously only step 1 was guarded — a breaker trip at step 4
    # (memory recall → store_memory) escaped as a raw traceback.
    try:
        print("  [2/7] Symbol lookup latency...", file=sys.stderr, flush=True)
        _repo_symbols = _sample_repo_symbols(5)
        lookup_metrics = measure_symbol_lookup(_repo_symbols)
        grep_metrics = measure_grep_equivalent(_repo_symbols[:2])  # grep is slow; test 2

        print("  [3/7] Cache speedup...", file=sys.stderr, flush=True)
        cache_metrics = measure_cache_speedup(_repo_queries[:3])

        print("  [4/7] Memory recall...", file=sys.stderr, flush=True)
        recall_metrics = measure_memory_recall(_benchmark_memories())

        print("  [5/7] Context relevance...", file=sys.stderr, flush=True)
        relevance_metrics = measure_context_relevance(_repo_queries)

        print("  [6/7] Precision@k (golden set)...", file=sys.stderr, flush=True)
        precision_metrics = measure_precision_at_k()

        print("  [7/7] Latency histogram...", file=sys.stderr, flush=True)
        # Use first 5 golden queries × 3 repeats — enough for p50/p95 without being slow
        import os as _os
        _fixtures = _PACKAGE_ROOT / "tests" / "fixtures"
        _repo_name = _os.path.basename(_os.getcwd())
        _repo_golden = _fixtures / f"benchmark_golden_{_repo_name}.json"
        _generic_golden = _fixtures / "benchmark_golden.json"
        _lat_path = _repo_golden if _repo_golden.exists() else _generic_golden
        if _lat_path.exists():
            import json as _json
            golden_subset = _json.loads(_lat_path.read_text(encoding="utf-8"))[:5]
        else:
            golden_subset = None
        latency_metrics = measure_latency(golden=golden_subset, repeats=3)
    except CircuitOpenError as _cb_err:
        print(
            f"\n⚠  Benchmark aborted: CogniRepo server is under memory pressure.\n"
            f"   Partial result: token_reduction_pct={token_metrics.get('token_reduction_pct')}\n"
            f"   Error: {_cb_err}\n"
            f"   Fix:   cognirepo server restart\n",
            file=sys.stderr, flush=True,
        )
        return {
            "aborted": True,
            "reason": "circuit_open",
            "detail": str(_cb_err),
            "token_reduction_pct": token_metrics.get("token_reduction_pct"),
        }

    # Composite speedup: grep vs lookup
    lookup_ms = lookup_metrics["symbol_lookup_ms"]
    grep_ms = grep_metrics["grep_ms"]
    lookup_speedup = round(grep_ms / lookup_ms, 1) if lookup_ms > 0 else 0.0

    result = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "token_reduction_pct": token_metrics["token_reduction_pct"],
        "token_reduction_note": token_metrics.get("token_reduction_note"),
        "symbol_lookup_ms": lookup_metrics["symbol_lookup_ms"],
        "symbol_hit_rate": lookup_metrics["symbol_hit_rate"],
        "grep_ms": grep_metrics["grep_ms"],
        "lookup_speedup_vs_grep_x": lookup_speedup,
        "cache_speedup_x": cache_metrics["cache_speedup_x"],
        "memory_recall_at_1": recall_metrics["memory_recall_at_1"],
        "memory_recall_at_3": recall_metrics["memory_recall_at_3"],
        "context_relevance_pct": relevance_metrics["context_relevance_pct"],
        "precision_at_1": precision_metrics["precision_at_1"],
        "precision_at_3": precision_metrics["precision_at_3"],
        "precision_queries_tested": precision_metrics["queries_tested"],
        "latency_p50_ms": latency_metrics["latency_p50_ms"],
        "latency_p95_ms": latency_metrics["latency_p95_ms"],
        "latency_p99_ms": latency_metrics["latency_p99_ms"],
        "_details": token_metrics.get("details", []),
    }

    # Save to history
    _save_to_history(result)

    return result


def _save_to_history(metrics: dict) -> None:
    """Append metrics to .cognirepo/benchmark_history.jsonl."""
    try:
        from core.config.paths import get_path
        hist_path = get_path("benchmark_history.jsonl")
        with open(hist_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({k: v for k, v in metrics.items() if k != "_details"}) + "\n")
    except Exception:  # pylint: disable=broad-except
        pass  # non-fatal


def load_last_run() -> dict | None:
    """Load the latest comparable benchmark from the shared history."""
    try:
        from core.config.paths import get_path
        lines = Path(get_path("benchmark_history.jsonl")).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None
    for line in reversed(lines):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict) and any(
            type(record.get(metric)) in (int, float)
            for metric in ("symbol_lookup_ms", "token_reduction_pct")
        ):
            return record
    return None


def print_report(metrics: dict, compare: dict | None = None) -> None:
    """Print a human-readable benchmark report."""
    print("\n" + "═" * 62)
    print("  CogniRepo Benchmark Report")
    print("═" * 62)

    def _row(label: str, value, unit: str = "", prev=None, fmt: str = ".1f"):
        arrow = ""
        if isinstance(value, (int, float)) and isinstance(prev, (int, float)):
            diff = value - prev
            suffix = unit
            if fmt.endswith("%"):
                diff *= 100
                suffix = " pp"
            # Keep four significant digits without switching to scientific notation.
            delta = format(Decimal(format(diff, ".4g")), "+f")
            arrow = f"  {delta}{suffix} vs last run"
        rendered = format(value, fmt) if isinstance(value, (int, float)) else str(value)
        print(f"  {label:<38} {rendered:>8}{unit}{arrow}")

    prev = compare or {}
    _tr = metrics.get("token_reduction_pct")
    if _tr is None:
        _row("Token reduction (vs raw file read)", "n/a")
        if metrics.get("token_reduction_note"):
            print(f"    {metrics['token_reduction_note']}")
    else:
        _row("Token reduction (vs raw file read)", _tr, "%", prev.get("token_reduction_pct"), fmt=".1f")
    _row("Symbol lookup latency (mean)",       metrics['symbol_lookup_ms'], " ms", prev.get("symbol_lookup_ms"), fmt=".2f")
    _row("grep equivalent latency (mean)",     metrics['grep_ms'], " ms", prev.get("grep_ms"), fmt=".0f")
    _row("Lookup speedup vs grep",             metrics['lookup_speedup_vs_grep_x'], "x", prev.get("lookup_speedup_vs_grep_x"), fmt=".0f")
    _row("Cache speedup (warm vs cold)",       metrics['cache_speedup_x'], "x", prev.get("cache_speedup_x"), fmt=".0f")
    _row("Memory recall@1",                   metrics['memory_recall_at_1'], "", prev.get("memory_recall_at_1"), fmt=".0%")
    _row("Memory recall@3",                   metrics['memory_recall_at_3'], "", prev.get("memory_recall_at_3"), fmt=".0%")
    _row("Context relevance",                 metrics['context_relevance_pct'], "%", prev.get("context_relevance_pct"), fmt=".1f")
    _row("Symbol hit rate",                   metrics['symbol_hit_rate'], "", prev.get("symbol_hit_rate"), fmt=".0%")
    if "precision_at_1" in metrics:
        _row("Precision@1 (golden set)",          metrics['precision_at_1'], "", prev.get("precision_at_1"), fmt=".0%")
        _row("Precision@3 (golden set)",          metrics['precision_at_3'], "", prev.get("precision_at_3"), fmt=".0%")
    if "latency_p50_ms" in metrics:
        _row("Latency p50",                       metrics['latency_p50_ms'], " ms", prev.get("latency_p50_ms"), fmt=".0f")
        _row("Latency p95",                       metrics['latency_p95_ms'], " ms", prev.get("latency_p95_ms"), fmt=".0f")
        _row("Latency p99",                       metrics['latency_p99_ms'], " ms", prev.get("latency_p99_ms"), fmt=".0f")

    print("─" * 62)
    print(f"  Timestamp: {metrics['timestamp']}")
    print("═" * 62)


def run_and_report(*, as_json: bool, compare: bool) -> None:
    """Read history before run_benchmark appends the current result."""
    previous = load_last_run() if compare and not as_json else None
    metrics = run_benchmark()
    if as_json:
        print(json.dumps({k: v for k, v in metrics.items() if k != "_details"}, indent=2))
    elif not metrics.get("aborted"):
        if compare and not previous:
            print("No previous benchmark run available.")
        print_report(metrics, compare=previous)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="CogniRepo benchmark")
    parser.add_argument("--json", action="store_true", help="Output raw JSON")
    parser.add_argument("--compare", action="store_true", help="Compare with last run")
    args = parser.parse_args()

    run_and_report(as_json=args.json, compare=args.compare)
