# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Dual-scope learning store for CogniRepo.

Scopes
------
project  — .cognirepo/learnings/   (code decisions, prod issues for this repo)
global   — ~/.cognirepo/learnings/ (AI-behaviour corrections, dev preferences)

The CompositeLearningStore merges both scopes at query time, ranking by
relevance + recency.

Learning types
--------------
correction   — "Mistake: used X, correct is Y"
prod_issue   — "Prod issue reported: feature A had race condition"
decision     — "We decided to use async db calls throughout"

Auto-tagger
-----------
auto_tag(text) scans for signal phrases and returns (type, scope) or
(None, None) if no learning is detected.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from core.config.atomic import atomic_write
from core.config.lock import store_lock
from core.config.safe_read import StoreUnreadableError, quarantine_if_stably_corrupt, read_retry


logger = logging.getLogger(__name__)

# ── signal phrases ────────────────────────────────────────────────────────────

_CORRECTION_SIGNALS = {
    "mistake", "correction", "corrected", "wrong approach", "incorrect",
    "don't do this", "fixed:", "fix:", "bug fix", "fixed a bug",
}
_PROD_ISSUE_SIGNALS = {
    "prod issue", "production issue", "reported", "root cause", "incident",
    "outage", "regression", "prod bug", "in production",
}
_DECISION_SIGNALS = {
    "we decided", "decided to", "decision:", "we chose", "going with",
    "our approach", "architecture decision", "adr:",
}

# Signals that indicate global scope (AI behaviour / developer preferences)
_GLOBAL_SIGNALS = {
    "prefer", "always use", "never use", "style", "convention",
    "claude", "gemini", "cursor", "ai model", "model preference",
    "developer preference", "dev preference",
}


def auto_tag(text: str) -> tuple[Optional[str], Optional[str]]:
    """
    Classify text as a learning and determine its scope.

    Returns (type, scope) where:
      type  ∈ {"correction", "prod_issue", "decision"} | None
      scope ∈ {"project", "global"} | None

    Returns (None, None) if no learning signal is detected.
    """
    lower = text.lower()

    learning_type: Optional[str] = None
    for signal in _CORRECTION_SIGNALS:
        if signal in lower:
            learning_type = "correction"
            break
    if learning_type is None:
        for signal in _PROD_ISSUE_SIGNALS:
            if signal in lower:
                learning_type = "prod_issue"
                break
    if learning_type is None:
        for signal in _DECISION_SIGNALS:
            if signal in lower:
                learning_type = "decision"
                break

    if learning_type is None:
        return None, None

    # Determine scope
    scope = "project"
    for signal in _GLOBAL_SIGNALS:
        if signal in lower:
            scope = "global"
            break
    # AI-behaviour corrections are always global
    if learning_type == "correction":
        for signal in ["ai model", "claude", "gemini", "cursor", "model"]:
            if signal in lower:
                scope = "global"
                break

    return learning_type, scope


# ── storage backend ───────────────────────────────────────────────────────────

class _LearningBackend:
    """File-based learning store under a given root directory."""

    _key_id: Optional[str] = None  # class default: keeps __new__-built backends (tests) working

    def __init__(self, root: Path, key_id: Optional[str] = None) -> None:
        self._root = root
        self._key_id = key_id  # keychain entry; None = this repo's project_id (#186)
        self._root.mkdir(parents=True, exist_ok=True)

    def _index_path(self) -> Path:
        return self._root / "learnings.json"

    def _rmw_lock(self):
        """Cross-process lock for a read-modify-write of THIS store (COGNIREPO-136).

        Keyed to the store's own directory, not the repo-local .cognirepo lock: the global
        learnings live in ~/.cognirepo and are shared by every repo, so a repo-local lock would
        neither serialize them nor be the same lock in two repos."""
        return store_lock(lock_path=str(self._index_path().parent / "learnings.lock"))

    def _read(self) -> list[dict]:
        from core.security.store_crypto import decode_store  # pylint: disable=import-outside-toplevel
        path = self._index_path()
        return json.loads(decode_store(path.read_bytes(), str(path), key_id=self._key_id))

    def _load(self, *, writer: bool = False) -> list[dict]:
        """Load the learnings. Never returns ``[]`` for an unreadable file (the next store()
        would persist it and wipe every learning — #135): a reader gets StoreUnreadableError
        (see _load_readonly) and the file is untouched; a writer may quarantine a file that
        stays unreadable and unchanged, keeping the bytes in ``learnings.json.corrupt-<ts>``."""
        path = self._index_path()
        if not path.exists():
            return []
        try:
            return read_retry(str(path), self._read)
        except StoreUnreadableError as exc:
            if not writer or exc.locked:  # intact ciphertext is locked, never "corrupt" (#186)
                raise

            def _readable() -> bool:
                try:
                    self._read()
                    return True
                except Exception:  # pylint: disable=broad-except
                    return False
            if quarantine_if_stably_corrupt(str(path), _readable) is None:
                raise
            return []

    def _load_readonly(self) -> list[dict]:
        """Reader view: an unreadable store yields no learnings — and nothing is written."""
        try:
            return self._load()
        except StoreUnreadableError as exc:
            logger.warning("%s", exc)
            return []

    def _save(self, records: list[dict]) -> None:
        from core.security.store_crypto import encode_store  # pylint: disable=import-outside-toplevel
        payload = json.dumps(records, indent=2, ensure_ascii=False).encode("utf-8")
        atomic_write(str(self._index_path()), encode_store(payload, key_id=self._key_id))

    def store(self, learning_type: str, text: str, metadata: dict, scope: str) -> str:
        """Persist a learning record; returns its ID.

        Identical text (whitespace-normalized) already stored and not
        deprecated is NOT duplicated — the existing record's ID is returned.
        Observed without this: the same memory stored 3× across retries,
        which then multiplies conflict/supersede churn.
        """
        with self._rmw_lock():  # reload → mutate → save is one atomic step across processes
            records = self._load(writer=True)
            norm = " ".join(text.lower().split())
            for r in records:
                if (
                    not r.get("deprecated", False)
                    and r.get("type") == learning_type
                    and " ".join(r.get("text", "").lower().split()) == norm
                ):
                    logger.debug("Dedup: learning text already stored as %s", r.get("id"))
                    return r["id"]
            record_id = uuid.uuid4().hex
            record = {
                "id": record_id,
                "type": learning_type,
                "scope": scope,
                "text": text,
                "timestamp": datetime.now(tz=timezone.utc).isoformat(),
                **metadata,
            }
            records.append(record)
            self._save(records)
            logger.debug("Stored learning %s (type=%s scope=%s)", record_id, learning_type, scope)
            return record_id

    def deprecate(self, record_id: str) -> bool:
        """
        Soft-delete a learning by ID.  Returns True if the record was found.
        Deprecated records are excluded from all future retrieve() calls.
        """
        with self._rmw_lock():  # reload → mutate → save is one atomic step across processes
            records = self._load(writer=True)
            updated = False
            for r in records:
                if r.get("id") == record_id and not r.get("deprecated", False):
                    r["deprecated"] = True
                    r["deprecated_at"] = datetime.now(tz=timezone.utc).isoformat()
                    updated = True
                    break
            if updated:
                self._save(records)
            return updated

    @staticmethod
    def _is_numeric_token(tok: str) -> bool:
        """Return True if a token looks like a number or time unit."""
        _TIME_UNITS = {"second", "seconds", "minute", "minutes", "hour", "hours",
                       "day", "days", "week", "weeks", "month", "months", "year", "years",
                       "ms", "millisecond", "milliseconds"}
        return tok.isdigit() or tok in _TIME_UNITS

    def detect_conflicts(self, text: str, top_k: int = 3) -> list[dict]:
        """
        Return existing non-deprecated learnings with significant word overlap to
        *text*.  Used to surface potential contradictions before a new learning is
        stored — the caller decides whether a real conflict exists.

        A record is returned when its word-overlap ratio with *text* exceeds 0.3.

        Special case: if the ONLY differing tokens between two texts are numeric or
        time-unit tokens (e.g. "1 hour" vs "30 minutes"), that is always flagged as
        a conflict regardless of the overlap ratio — these are value contradictions
        that the word-overlap heuristic otherwise misses.
        """
        records = self._load_readonly()
        records = [r for r in records if not r.get("deprecated", False)]

        words = set(text.lower().split())
        scored: list[tuple[float, dict]] = []
        for r in records:
            existing_words = set(r.get("text", "").lower().split())
            common = words & existing_words
            overlap = len(common) / max(len(words), 1)

            if overlap > 0.3:
                # Value-change heuristic: if all differing tokens are numbers/time
                # units, classify as value_contradiction and bump score.
                diff = (words | existing_words) - common
                if diff and all(self._is_numeric_token(t) for t in diff):
                    scored.append((overlap + 0.3, {**r, "type": "value_contradiction"}))
                else:
                    scored.append((overlap, r))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [r for _, r in scored[:top_k]]

    def retrieve(
        self,
        query: str,
        top_k: int = 5,
        types: Optional[list[str]] = None,
    ) -> list[dict]:
        """
        Return up to top_k learning records matching the query.
        Filtered by type if provided.  Ranked by recency (newest first)
        then simple substring relevance.  Deprecated records are excluded.
        """
        records = self._load_readonly()
        records = [r for r in records if not r.get("deprecated", False)]
        if types:
            records = [r for r in records if r.get("type") in types]

        query_lower = query.lower()
        scored: list[tuple[float, dict]] = []
        for r in records:
            text_lower = r.get("text", "").lower()
            # Simple relevance: count query-word hits
            words = query_lower.split()
            hits = sum(1 for w in words if w in text_lower)
            relevance = hits / max(len(words), 1)
            # Recency bonus
            try:
                ts = datetime.fromisoformat(r.get("timestamp", "2000-01-01"))
                days_ago = (datetime.now(tz=timezone.utc) - ts).days
            except (ValueError, TypeError):
                days_ago = 365
            recency = 1.0 / (1.0 + days_ago)
            scored.append((relevance * 0.7 + recency * 0.3, r))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [r for _, r in scored[:top_k]]


# ── public stores ─────────────────────────────────────────────────────────────

class ProjectLearningStore:
    """Stores learnings scoped to a single project's .cognirepo/learnings/."""

    def __init__(self, project_dir: Optional[str] = None) -> None:
        if project_dir:
            root = Path(project_dir) / ".cognirepo" / "learnings"
        else:
            from core.config.paths import get_path  # pylint: disable=import-outside-toplevel
            root = Path(get_path("learnings"))
        self._backend = _LearningBackend(root)

    def store_learning(
        self,
        learning_type: str,
        text: str,
        metadata: Optional[dict] = None,
    ) -> str:
        return self._backend.store(learning_type, text, metadata or {}, scope="project")

    def retrieve_learnings(
        self,
        query: str,
        top_k: int = 5,
        types: Optional[list[str]] = None,
    ) -> list[dict]:
        return self._backend.retrieve(query, top_k, types)

    def deprecate_learning(self, record_id: str) -> bool:
        """Soft-delete a learning by ID. Returns True if found."""
        return self._backend.deprecate(record_id)

    def supersede_learning(
        self,
        old_id: str,
        new_text: str,
        learning_type: str,
        metadata: Optional[dict] = None,
    ) -> dict:
        """
        Deprecate *old_id* and immediately store *new_text* as its replacement.
        The new record carries a ``supersedes`` field pointing at *old_id*.
        Returns ``{"found_old": bool, "new_id": str}``.
        """
        found = self._backend.deprecate(old_id)
        if not found:
            return {"found_old": False, "new_id": None, "error": f"Unknown learning ID: {old_id}"}
        meta = dict(metadata or {})
        meta["supersedes"] = old_id
        new_id = self._backend.store(learning_type, new_text, meta, scope="project")
        return {"found_old": found, "new_id": new_id}

    def detect_conflicts(self, text: str, top_k: int = 3) -> list[dict]:
        """Return existing learnings with high word-overlap to *text*."""
        return self._backend.detect_conflicts(text, top_k)


class GlobalLearningStore:
    """Stores learnings in ~/.cognirepo/learnings/ (cross-project)."""

    def __init__(self) -> None:
        global_dir = os.environ.get(
            "COGNIREPO_GLOBAL_DIR",
            str(Path.home() / ".cognirepo"),
        )
        root = Path(global_dir) / "learnings"
        # shared by every repo → its own keychain entry, not any one repo's project_id
        self._backend = _LearningBackend(root, key_id="cognirepo-global-learnings")

    def store_learning(
        self,
        learning_type: str,
        text: str,
        metadata: Optional[dict] = None,
    ) -> str:
        return self._backend.store(learning_type, text, metadata or {}, scope="global")

    def retrieve_learnings(
        self,
        query: str,
        top_k: int = 5,
        types: Optional[list[str]] = None,
    ) -> list[dict]:
        return self._backend.retrieve(query, top_k, types)

    def deprecate_learning(self, record_id: str) -> bool:
        """Soft-delete a learning by ID. Returns True if found."""
        return self._backend.deprecate(record_id)

    def supersede_learning(
        self,
        old_id: str,
        new_text: str,
        learning_type: str,
        metadata: Optional[dict] = None,
    ) -> dict:
        """
        Deprecate *old_id* and immediately store *new_text* as its replacement.
        Returns ``{"found_old": bool, "new_id": str}``.
        """
        found = self._backend.deprecate(old_id)
        if not found:
            return {"found_old": False, "new_id": None, "error": f"Unknown learning ID: {old_id}"}
        meta = dict(metadata or {})
        meta["supersedes"] = old_id
        new_id = self._backend.store(learning_type, new_text, meta, scope="global")
        return {"found_old": found, "new_id": new_id}

    def detect_conflicts(self, text: str, top_k: int = 3) -> list[dict]:
        """Return existing learnings with high word-overlap to *text*."""
        return self._backend.detect_conflicts(text, top_k)


class CompositeLearningStore:
    """Merges project + global learnings and re-ranks by relevance + recency."""

    def __init__(
        self,
        project_dir: Optional[str] = None,
    ) -> None:
        self._project = ProjectLearningStore(project_dir)
        self._global = GlobalLearningStore()

    def store_learning(
        self,
        learning_type: str,
        text: str,
        metadata: Optional[dict] = None,
        scope: str = "auto",
    ) -> dict[str, str]:
        """Store to the appropriate scope (auto-detect or explicit)."""
        if scope == "auto":
            _, detected_scope = auto_tag(text)
            scope = detected_scope or "project"

        meta = metadata or {}
        if scope == "global":
            record_id = self._global.store_learning(learning_type, text, meta)
        else:
            record_id = self._project.store_learning(learning_type, text, meta)
        return {"id": record_id, "scope": scope}

    def retrieve_learnings(
        self,
        query: str,
        top_k: int = 5,
        types: Optional[list[str]] = None,
        scopes: Optional[list[str]] = None,
    ) -> list[dict]:
        """Retrieve from both scopes, merge, and re-rank."""
        scopes = scopes or ["project", "global"]
        results: list[dict] = []
        if "project" in scopes:
            results.extend(self._project.retrieve_learnings(query, top_k, types))
        if "global" in scopes:
            results.extend(self._global.retrieve_learnings(query, top_k, types))

        # De-duplicate by id, then re-rank by timestamp (newest first)
        seen: set[str] = set()
        unique = []
        for r in results:
            rid = r.get("id", "")
            if rid not in seen:
                seen.add(rid)
                unique.append(r)

        unique.sort(
            key=lambda r: r.get("timestamp", "2000-01-01"),
            reverse=True,
        )
        return unique[:top_k]

    def deprecate_learning(self, record_id: str) -> dict:
        """
        Soft-delete a learning by ID, searching project scope first then global.
        Returns ``{"found": bool, "scope": "project"|"global"|None}``.
        """
        if self._project.deprecate_learning(record_id):
            return {"found": True, "scope": "project"}
        if self._global.deprecate_learning(record_id):
            return {"found": True, "scope": "global"}
        return {"found": False, "scope": None}

    def supersede_learning(
        self,
        old_id: str,
        new_text: str,
        learning_type: str,
        metadata: Optional[dict] = None,
        scope: str = "auto",
    ) -> dict:
        """
        Deprecate *old_id* (found in either scope) and store *new_text* as its
        replacement.  The replacement scope is auto-detected from the text unless
        *scope* is explicit.

        Returns ``{"found_old": bool, "new_id": str, "scope": str}``.
        """
        # Deprecate the old record from whichever scope holds it
        dep_result = self.deprecate_learning(old_id)
        if not dep_result["found"]:
            return {
                "found_old": False,
                "new_id": None,
                "scope": None,
                "error": f"Unknown learning ID: {old_id}",
            }

        # Determine target scope for the replacement
        if scope == "auto":
            _, detected = auto_tag(new_text)
            target_scope = detected or "project"
        else:
            target_scope = scope

        meta = dict(metadata or {})
        meta["supersedes"] = old_id

        # Store replacement directly via the backend (old_id already deprecated above)
        if target_scope == "global":
            new_id = self._global._backend.store(learning_type, new_text, meta, scope="global")
        else:
            new_id = self._project._backend.store(learning_type, new_text, meta, scope="project")

        return {
            "found_old": dep_result["found"],
            "new_id": new_id,
            "scope": target_scope,
        }

    def detect_conflicts(self, text: str, top_k: int = 3) -> list[dict]:
        """
        Return existing learnings (from both scopes) with high word-overlap to
        *text*.  De-duplicated and ranked by overlap.
        """
        seen: set[str] = set()
        combined: list[dict] = []
        for record in (
            self._project.detect_conflicts(text, top_k)
            + self._global.detect_conflicts(text, top_k)
        ):
            rid = record.get("id", "")
            if rid not in seen:
                seen.add(rid)
                combined.append(record)
        return combined[:top_k]


# ── module-level singleton ────────────────────────────────────────────────────

_STORE: Optional[CompositeLearningStore] = None
_STORE_LOCK = threading.Lock()


def get_learning_store() -> CompositeLearningStore:
    """Return the process-wide composite learning store (double-checked locking)."""
    global _STORE  # pylint: disable=global-statement
    if _STORE is None:
        with _STORE_LOCK:
            if _STORE is None:
                _STORE = CompositeLearningStore()
    return _STORE
