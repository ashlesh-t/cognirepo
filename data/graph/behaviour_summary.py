# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Lightweight behaviour summary and hook queue helpers (#384).

Kept free of ``KnowledgeGraph``, ``networkx`` and ``store_memory`` imports so the
``UserPromptSubmit`` hook (``interface/tools/behaviour_hook.py``) can read the framing hint and
record a prompt without loading ``graph.pkl`` or rewriting ``behaviour.json`` on every prompt.

Two small files sit next to ``behaviour.json``:

* ``behaviour_summary.json``: the interaction style, the framing hint and the query count. The hook
  reads and updates it. It is derived data: the tracker rebuilds it on every save.
* ``behaviour_hook_queue.jsonl``: one line per prompt the hook saw. The tracker folds it into
  ``behaviour.json`` the next time it loads or saves, then drops it.

Both follow ``storage.encrypt`` through ``core.security.store_crypto`` (a queue line is
``ENC:<token>``). If encryption is on and fails, nothing is written: there is no plaintext fallback.
Both are created 0600, since they hold the user's prompts.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import re

from core.config.atomic import atomic_write
from core.config.paths import get_path
from core.config.safe_read import StoreUnreadableError
from core.security.store_crypto import decode_store, encode_store

# ── shared bounds and regexes (single source of truth with BehaviourTracker) ──

DEFAULT_LIMITS = {
    "max_query_history": 2000,
    "max_query_text": 500,
    "max_retrieved_per_query": 20,
    "max_sessions": 50,
    "max_files_per_session": 200,
    "max_cooc_partners": 30,
    "max_terms": 500,
    "max_error_files": 20,
}

MAX_QUERY_HISTORY = DEFAULT_LIMITS["max_query_history"]
MAX_QUERY_TEXT = DEFAULT_LIMITS["max_query_text"]
MAX_RETRIEVED_PER_QUERY = DEFAULT_LIMITS["max_retrieved_per_query"]
MAX_SESSIONS = DEFAULT_LIMITS["max_sessions"]
MAX_FILES_PER_SESSION = DEFAULT_LIMITS["max_files_per_session"]
MAX_COOC_PARTNERS = DEFAULT_LIMITS["max_cooc_partners"]
MAX_TERMS = DEFAULT_LIMITS["max_terms"]
MAX_TERM_LENGTH = 40
MAX_ERROR_FILES = DEFAULT_LIMITS["max_error_files"]

_QTYPE_PATTERNS: list[tuple[str, str]] = [
    ("why", r"^why\b"),
    ("what", r"^what\b"),
    ("how", r"^how\b"),
    ("fix", r"^(fix|debug|resolve|solve|error|bug)\b"),
    ("explain", r"^(explain|describe|tell me about|what does)\b"),
    ("where", r"^where\b"),
    ("refactor", r"^(refactor|improve|optimize|simplify|clean)\b"),
    ("add", r"^(add|implement|create|write|build)\b"),
]
_ID_RE = re.compile(r"\b[a-z][a-z_]+[a-z]\b|[A-Z][a-zA-Z]+")


def _now_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def summary_file_path() -> str:
    return get_path("graph/behaviour_summary.json")


def hook_queue_file_path() -> str:
    return get_path("graph/behaviour_hook_queue.jsonl")


def empty_interaction_style() -> dict:
    return {
        "query_patterns": [],
        "terminology": {},
        "preferred_depth": "unknown",
        "last_summarized": None,
        "question_types": {},
        "framing_hints": "",
    }


def update_interaction_style(
    style: dict,
    query_text: str,
    *,
    max_query_text: int = MAX_QUERY_TEXT,
    max_terms: int | None = MAX_TERMS,
    max_term_length: int = MAX_TERM_LENGTH,
) -> str:
    """Apply *query_text* to *style* in place; returns the truncated query text."""
    clipped = query_text[:max_query_text]
    patterns: list = style.setdefault("query_patterns", [])
    patterns.append(clipped)
    if len(patterns) > 50:
        patterns.pop(0)

    terms: dict = style.setdefault("terminology", {})
    for word in clipped.lower().split():
        word = word.strip(".,!?;:()'\"")
        if len(word) > 3:
            term = word[:max_term_length]
            terms[term] = terms.get(term, 0) + 1
    if max_terms is not None and len(terms) > max_terms:
        top = sorted(terms.items(), key=lambda kv: kv[1], reverse=True)[:max_terms]
        terms.clear()
        terms.update(top)

    avg_len = sum(len(q) for q in patterns) / max(len(patterns), 1)
    style["preferred_depth"] = (
        "detailed" if avg_len > 120
        else "concise" if avg_len < 40
        else "medium"
    )

    q_lower = clipped.lower().strip()
    qtypes: dict = style.setdefault("question_types", {})
    for qtype, pattern in _QTYPE_PATTERNS:
        if re.search(pattern, q_lower):
            qtypes[qtype] = qtypes.get(qtype, 0) + 1
            break
    else:
        qtypes["other"] = qtypes.get("other", 0) + 1

    return clipped


def compute_style_metrics(style: dict) -> tuple[str, list[str], int, str]:
    """Return ``(top_qtype, top_terms, code_focus_pct, framing_hints)`` from *style*."""
    qtypes: dict = style.get("question_types", {})
    terms: dict = style.get("terminology", {})
    patterns: list = style.get("query_patterns", [])
    depth = style.get("preferred_depth", "unknown")

    top_qtype = max(qtypes, key=qtypes.get, default="unknown") if qtypes else "unknown"
    top_terms = sorted(terms, key=lambda k: terms[k], reverse=True)[:10]
    code_queries = sum(1 for q in patterns if _ID_RE.search(q))
    code_focus_pct = round(100 * code_queries / max(len(patterns), 1))

    hints_parts = []
    if depth != "unknown":
        hints_parts.append(f"prefers {depth} responses")
    if top_qtype not in ("unknown", "other"):
        hints_parts.append(f"often asks '{top_qtype}' questions")
    if code_focus_pct > 60:
        hints_parts.append("focuses on code/symbols, not prose")
    if top_terms:
        hints_parts.append(
            f"domain vocabulary: {', '.join(t[:MAX_TERM_LENGTH] for t in top_terms[:5])}"
        )

    framing_hints = (
        "; ".join(hints_parts)
        if hints_parts
        else style.get("framing_hints") or "no profile yet"
    )
    return top_qtype, top_terms, code_focus_pct, framing_hints


def build_summary_payload(data: dict) -> dict:
    """Build the compact summary representation of full behaviour *data*."""
    raw_style = data.get("interaction_style")
    style = dict(raw_style) if isinstance(raw_style, dict) else empty_interaction_style()
    _, _, _, framing_hints = compute_style_metrics(style)
    return {
        "version": 1,
        "total_queries_tracked": len(data.get("query_history", {})),
        "framing_hints": framing_hints,
        "interaction_style": style,
    }


def _ensure_private(path: str) -> None:
    """Create ``path`` 0600 if it is missing (``atomic_write`` keeps an existing file's mode)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not os.path.exists(path):
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))


def read_summary(path: str | None = None) -> dict | None:
    target = path or summary_file_path()
    if not os.path.exists(target):
        return None
    try:
        with open(target, "rb") as fh:
            parsed = json.loads(decode_store(fh.read(), target))
        if isinstance(parsed, dict) and "interaction_style" in parsed:
            return parsed
    except StoreUnreadableError:
        return None   # locked: the hook stays silent, the tracker reports it
    except (OSError, ValueError):
        pass
    return None


def write_summary(payload: dict, path: str | None = None) -> None:
    target = path or summary_file_path()
    raw = json.dumps(payload, separators=(",", ":")).encode()
    data = encode_store(raw)          # raises when encryption is on and fails: nothing is written
    _ensure_private(target)
    atomic_write(target, data)


def _pending_path(queue_path: str) -> str:
    return queue_path + ".pending"


def _read_queue_file(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    entries: list[dict] = []
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                if line.startswith("ENC:"):
                    item = json.loads(decode_store(line[4:].encode("ascii"), path))
                else:
                    item = json.loads(line)
            except StoreUnreadableError:
                raise      # locked ciphertext is never skipped: the caller must not drop it
            except (ValueError, UnicodeError):
                continue   # a torn or corrupt line
            if isinstance(item, dict) and "query_id" in item and "query_text" in item:
                entries.append(item)
    return entries


def read_hook_queue(queue_path: str | None = None) -> list[dict]:
    """Queued prompts, oldest first, without changing anything (used when the tracker loads)."""
    target = queue_path or hook_queue_file_path()
    try:
        return _read_queue_file(_pending_path(target)) + _read_queue_file(target)
    except OSError:
        return []


def claim_hook_queue(queue_path: str | None = None) -> list[dict]:
    """Take the queued prompts for folding into ``behaviour.json``.

    The queue is renamed to ``<queue>.pending`` first, so a prompt the hook appends while the
    tracker saves lands in a fresh queue and is not lost. Call ``release_hook_queue`` once the
    folded data is on disk; a crash in between leaves ``.pending`` to be folded next time (folding
    twice is harmless: entries are keyed by ``query_id``).
    """
    target = queue_path or hook_queue_file_path()
    pending = _pending_path(target)
    try:
        if not os.path.exists(pending) and os.path.exists(target):
            os.replace(target, pending)
        return _read_queue_file(pending)
    except OSError:
        return []


def release_hook_queue(queue_path: str | None = None) -> None:
    try:
        os.remove(_pending_path(queue_path or hook_queue_file_path()))
    except OSError:
        pass


def fold_hook_queue_into_data(
    data: dict,
    entries: list[dict],
    *,
    max_query_text: int = MAX_QUERY_TEXT,
    max_terms: int = MAX_TERMS,
) -> int:
    """Fold queued hook queries into full behaviour *data*. Returns count added."""
    if not entries:
        return 0
    qh = data.setdefault("query_history", {})
    style = data.setdefault("interaction_style", empty_interaction_style())
    added = 0
    for item in entries:
        qid = str(item.get("query_id", ""))
        qtext = str(item.get("query_text", ""))
        if not qid or not qtext or qid in qh:
            continue
        clipped = update_interaction_style(
            style, qtext, max_query_text=max_query_text, max_terms=max_terms,
        )
        qh[qid] = {
            "query_text": clipped,
            "timestamp": str(item.get("timestamp") or _now_iso()),
            "retrieved_symbols": [],
            "faiss_rows": [],
            "useful": None,
        }
        added += 1
    return added


def seed_summary_from_behaviour(
    *,
    max_query_text: int = MAX_QUERY_TEXT,
    max_terms: int = MAX_TERMS,
) -> dict:
    """Build the summary from ``behaviour.json`` (once, e.g. after an upgrade) plus the pending queue."""
    beh_path = get_path("graph/behaviour.json")
    data: dict = {}
    if os.path.exists(beh_path):
        try:
            with open(beh_path, "rb") as fh:
                parsed = json.loads(decode_store(fh.read(), beh_path))
            if isinstance(parsed, dict):
                data = parsed
        except StoreUnreadableError:
            raise
        except (OSError, ValueError):
            data = {}
    fold_hook_queue_into_data(
        data, read_hook_queue(), max_query_text=max_query_text, max_terms=max_terms,
    )
    summary = build_summary_payload(data)
    try:
        write_summary(summary)
    except OSError:
        pass  # a read-only store must never block the prompt
    return summary


def record_hook_query(
    query_id: str,
    query_text: str,
    *,
    max_query_text: int = MAX_QUERY_TEXT,
    max_terms: int = MAX_TERMS,
) -> dict:
    """Append *query_text* to the hook queue and update ``behaviour_summary.json``."""
    summary = read_summary()
    if summary is None:
        summary = seed_summary_from_behaviour(max_query_text=max_query_text, max_terms=max_terms)

    style = summary.setdefault("interaction_style", empty_interaction_style())
    clipped = update_interaction_style(
        style, query_text, max_query_text=max_query_text, max_terms=max_terms,
    )
    summary["total_queries_tracked"] = int(summary.get("total_queries_tracked", 0)) + 1
    summary["framing_hints"] = compute_style_metrics(style)[3]

    line = json.dumps(
        {"query_id": query_id, "query_text": clipped, "timestamp": _now_iso()},
        separators=(",", ":"),
    ).encode()
    token = encode_store(line)        # raises when encryption is on and fails: nothing is written
    if token is not line:
        token = b"ENC:" + token
    qpath = hook_queue_file_path()
    os.makedirs(os.path.dirname(qpath), exist_ok=True)
    fd = os.open(qpath, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, token + b"\n")  # one write: a concurrent hook cannot interleave a line
    finally:
        os.close(fd)

    write_summary(summary)
    return summary
