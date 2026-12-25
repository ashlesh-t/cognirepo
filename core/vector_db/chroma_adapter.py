# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
vector_db/chroma_adapter.py — Optional VectorStorageAdapter backed by ChromaDB.

Requires: pip install chromadb
Enabled via config.json: {"vector_backend": "chroma"}

If chromadb is not installed, importing this module still works — ChromaDBAdapter
will raise ImportError only when instantiated, so the import-time check in
get_storage_adapter() can give a clear error message.
"""
from __future__ import annotations

import logging
import os
import sys
import time
from typing import Optional

import numpy as np

from core.config.atomic import atomic_write
from core.config.lock import store_lock
from core.vector_db.adapter import VectorStorageAdapter, is_user_memory

log = logging.getLogger(__name__)

try:
    import chromadb  # type: ignore[import]
    _CHROMA_AVAILABLE = True
except ImportError:
    _CHROMA_AVAILABLE = False


def chroma_lock_path(store_path: str) -> str:
    """Lock file shared by every process using the chroma store at ``store_path``.

    A sibling of the store directory (``vector_db/chroma.lock``), so it survives the store being
    quarantined/renamed and is the same file for the factory and the adapter (COGNIREPO-142).
    """
    return os.path.join(os.path.dirname(os.path.abspath(store_path)), "chroma.lock")


def chroma_marker_path(store_path: str) -> str:
    """Sibling marker recording that vectors were previously written to ``store_path`` (COG-108).

    Lives next to ``chroma.lock`` so it survives ``vector_db/chroma`` being renamed or lost.
    """
    return os.path.join(os.path.dirname(os.path.abspath(store_path)), ".chroma_had_memories")


def chroma_had_prior_memories(store_path: str) -> bool:
    """Return True if memories/vectors were previously stored in ``store_path``."""
    return os.path.exists(chroma_marker_path(store_path))


_COUNTER_FILE = ".next_id"
_LOCK_TIMEOUT = 60.0
_STALE_SEGMENT_TRIES = 3


def _is_stale_hnsw_segment(exc: BaseException) -> bool:
    """True for chroma's ``Error creating hnsw segment reader: Nothing found on disk``.

    A process that queries while another process is writing can load the collection's HNSW segment
    before the writer has put its files on disk. The reader caches that empty view for the life of its
    client: it keeps failing even after the files appear, and so does a new ``PersistentClient`` for the
    same path in the same process, because chroma hands back the cached system. Only evicting that
    cached system and re-opening the store helps.
    """
    msg = str(exc)
    return "hnsw segment reader" in msg and "Nothing found on disk" in msg


_BUSY_OPEN_TRIES = 6


def _is_sqlite_busy(exc: BaseException) -> bool:
    """True if *exc*, or an exception it was raised from or while handling, is SQLite's ``database is locked``.

    Opening a store while another process is writing to it can hit SQLITE_BUSY inside chroma's system
    start. Chroma then either raises the error itself or, while cleaning up, raises an unrelated
    ``AttributeError`` from stopping the system that never started, with the busy error chained under it.
    """
    seen: set[int] = set()
    cur: "BaseException | None" = exc
    while cur is not None and id(cur) not in seen:
        if "database is locked" in str(cur):
            return True
        seen.add(id(cur))
        cur = cur.__cause__ or cur.__context__
    return False


def _evict_cached_system(path: str) -> None:
    """Forget chroma's process-wide system for *path* so the next ``PersistentClient(path)`` starts a new one.

    Chroma caches the system under ``str(path)`` *before* starting it, so after a failed start the same
    process would otherwise get that never-started system back on every later open of the store.
    """
    try:
        from chromadb.api.client import SharedSystemClient  # pylint: disable=import-outside-toplevel
        SharedSystemClient._identifier_to_system.pop(str(path), None)  # pylint: disable=protected-access
        SharedSystemClient._identifier_to_refcount.pop(str(path), None)  # pylint: disable=protected-access
    except Exception:  # pylint: disable=broad-except
        pass


def _as_float(value, default: float) -> float:
    """``float(value)``, or *default* when it is missing or not a number (as ``search()`` treats it)."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class ChromaDBAdapter(VectorStorageAdapter):
    """
    VectorStorageAdapter backed by ChromaDB persistent client.

    Parameters
    ----------
    collection_name : ChromaDB collection to use (default "cognirepo")
    path            : Directory for ChromaDB persistent storage.
                      Defaults to .cognirepo/vector_db/chroma
    """

    def __init__(
        self,
        collection_name: str = "cognirepo",
        path: Optional[str] = None,
    ) -> None:
        if not _CHROMA_AVAILABLE:
            raise ImportError(
                "chromadb is not installed. "
                "Run: pip install chromadb  (or pip install 'cognirepo[chroma]')"
            )
        if path is None:
            from core.config.paths import get_path  # pylint: disable=import-outside-toplevel
            path = get_path("vector_db/chroma")

        self._path = path
        self._lock_path = chroma_lock_path(path)
        self._marker_path = chroma_marker_path(path)
        self._counter_path = os.path.join(path, _COUNTER_FILE)
        self.store_was_missing = False
        self.store_warning: Optional[str] = None
        db_existed_before_open = os.path.exists(os.path.join(path, "chroma.sqlite3"))
        self._client, self._col = self._open_store(path, collection_name)
        #: id the NEXT add would use *in this process's view* — after an add it is last_id + 1, so
        #: callers (mcp_server) can read ``str(db._next_id - 1)`` as the id they just stored.
        self._next_id = self._col.count()
        if self._next_id > 0:
            self._mark_had_memories()
        elif chroma_had_prior_memories(path):
            self._emit_missing_or_empty_warning(was_missing=not db_existed_before_open)

    def _emit_missing_or_empty_warning(self, *, was_missing: bool) -> None:
        self.store_was_missing = True
        if was_missing:
            msg = (
                f"Warning: ChromaDB semantic store at {self._path} was missing and is being "
                "recreated empty, although memories were previously stored here. "
                "Restore vector_db/chroma from backup; without a backup, memories must be "
                "stored again with 'cognirepo store-memory'."
            )
        else:
            msg = (
                f"Warning: ChromaDB semantic store at {self._path} is empty (0 vectors), "
                "although memories were previously stored here. "
                "Restore vector_db/chroma from backup; without a backup, memories must be "
                "stored again with 'cognirepo store-memory'."
            )
        self.store_warning = msg
        log.warning(msg)
        print(msg, file=sys.stderr)

    # ── opening (COGNIREPO-142) ───────────────────────────────────────────────

    def _attempt_open(self, path: str, name: str):
        client = chromadb.PersistentClient(path=path)
        col = client.get_or_create_collection(name=name, metadata={"hnsw:space": "l2"})
        return client, col

    def _open_store(self, path: str, name: str):
        """Open (creating if needed) the store, safe against concurrent first-time creation.

        Two processes creating a fresh store at once race inside chroma's schema migration and
        one dies with ``InternalError: table collections already exists`` (observed: 1 of 6
        concurrent workers). Creation is serialized behind the store lock; opening an existing
        store takes no lock.

        Opening while another process creates or writes the store can also hit SQLite's
        ``database is locked`` during chroma's start-up (seen in CI on 4 concurrent openers). That is
        transient: the open is retried under the store lock with a short backoff, after dropping the
        half-started system chroma cached for the path.
        """
        db_exists = os.path.exists(os.path.join(path, "chroma.sqlite3"))
        os.makedirs(path, exist_ok=True)
        if db_exists:
            try:
                return self._attempt_open(path, name)
            except Exception as exc:  # pylint: disable=broad-except
                if _is_sqlite_busy(exc):
                    _evict_cached_system(path)
                elif "already exists" not in str(exc):
                    raise
                # lost a creation race, or the store was busy — retry under the lock below
        for attempt in range(_BUSY_OPEN_TRIES):
            with store_lock(timeout=_LOCK_TIMEOUT, lock_path=self._lock_path):
                try:
                    return self._attempt_open(path, name)
                except Exception as exc:  # pylint: disable=broad-except
                    if not _is_sqlite_busy(exc) or attempt == _BUSY_OPEN_TRIES - 1:
                        raise
                    _evict_cached_system(path)
            log.debug("chroma: store busy while opening, retrying (try %d)", attempt + 1)
            time.sleep(0.1 * (attempt + 1))
        raise AssertionError("unreachable")  # pragma: no cover

    def _reopen(self) -> None:
        """Drop this process's cached chroma system for the store and open the store again.

        Only this store's entry is evicted, not the whole cache. Other clients for the same path keep
        working on the system they already hold, and nothing in CogniRepo calls ``close()`` on them.
        """
        try:
            from chromadb.api.client import SharedSystemClient  # pylint: disable=import-outside-toplevel
            ident = getattr(self._client, "_identifier", None)
            if ident is None:
                SharedSystemClient.clear_system_cache()
            else:
                SharedSystemClient._identifier_to_system.pop(ident, None)  # pylint: disable=protected-access
                SharedSystemClient._identifier_to_refcount.pop(ident, None)  # pylint: disable=protected-access
        except Exception:  # pylint: disable=broad-except
            pass
        self._client, self._col = self._open_store(self._path, self._col.name)

    def _query(self, **kwargs) -> dict:
        """``collection.query`` that recovers from a segment another process had not yet written."""
        for attempt in range(_STALE_SEGMENT_TRIES):
            try:
                return self._col.query(**kwargs)
            except Exception as exc:  # pylint: disable=broad-except
                if not _is_stale_hnsw_segment(exc) or attempt == _STALE_SEGMENT_TRIES - 1:
                    raise
                log.debug("chroma: hnsw segment not on disk yet, re-opening the store (try %d)", attempt + 1)
                time.sleep(0.05 * attempt)
                self._reopen()
        raise AssertionError("unreachable")  # pragma: no cover

    # ── collision-free ids (COGNIREPO-142) ────────────────────────────────────

    def _scan_next_id(self) -> int:
        """One past the highest numeric id in the collection (0 if empty)."""
        try:
            ids = self._col.get(include=[])["ids"]
        except Exception:  # pylint: disable=broad-except
            return 0
        numeric = [int(i) for i in ids if str(i).isdigit()]
        return (max(numeric) + 1) if numeric else 0

    def _read_counter(self) -> "int | None":
        try:
            with open(self._counter_path, encoding="utf-8") as fh:
                return int(fh.read().strip())
        except (OSError, ValueError):
            return None

    def _alloc_ids(self, k: int) -> list[str]:
        """Reserve ``k`` ids no other process can hand out.

        The old scheme was ``id = col.count()`` read once at open. Two processes opening at the
        same count minted the same ids and chroma silently ignores an ``add`` of an existing id —
        the second writer's vectors vanished without an error (measured: 6 workers x 15 adds kept
        20 of 90). It also collided after any ``remove()`` (count < highest id). Ids stay numeric
        strings (callers use them as row ids); they come from a counter file advanced under the
        store lock *before* the add, so a crash can leave gaps but never a duplicate. The start is
        never below the live ``count()``, which also protects against an older writer that still
        uses count-based ids.
        """
        with store_lock(timeout=_LOCK_TIMEOUT, lock_path=self._lock_path):
            counter = self._read_counter()
            if counter is None:
                counter = self._scan_next_id()
            try:
                live = self._col.count()
            except Exception:  # pylint: disable=broad-except
                live = 0
            start = max(counter, live)
            atomic_write(self._counter_path, str(start + k), fsync=False)
        self._next_id = start + k
        return [str(start + i) for i in range(k)]

    # ── VectorStorageAdapter interface ────────────────────────────────────────

    def add(
        self,
        vector: np.ndarray,
        text: str,
        importance: float,
        source: str = "memory",
        behaviour_score: float = 0.0,
    ) -> None:
        (doc_id,) = self._alloc_ids(1)
        self._col.add(
            ids=[doc_id],
            embeddings=[vector.tolist()],
            documents=[text],
            metadatas=[{
                "importance": importance,
                "source": source,
                "user_memory": is_user_memory(source),
                "text": text,
                "behaviour_score": behaviour_score,
            }],
        )
        self._mark_had_memories()

    def _mark_had_memories(self) -> None:
        self.store_was_missing = False
        self.store_warning = None
        if not os.path.exists(self._marker_path):
            try:
                atomic_write(self._marker_path, "1\n", fsync=False)
            except OSError:
                pass

    def _clear_had_memories_if_empty(self) -> None:
        if self.count() == 0:
            try:
                os.remove(self._marker_path)
            except OSError:
                pass

    def add_batch(
        self,
        entries: list[tuple],
        source: str = "memory",
    ) -> int:
        """
        Add multiple vectors in one Chroma upsert and return count stored.
        Each entry is (vector, text, importance) or (vector, text, importance, source).
        """
        if not entries:
            return 0
        ids = self._alloc_ids(len(entries))
        embeddings, documents, metadatas = [], [], []
        for item in entries:
            vec, text, importance = item[0], item[1], item[2]
            entry_source = item[3] if len(item) > 3 else source
            embeddings.append(vec.tolist())
            documents.append(text)
            metadatas.append({
                "importance": importance,
                "source": entry_source,
                "user_memory": is_user_memory(entry_source),
                "text": text,
                "behaviour_score": 0.0,
            })
        self._col.add(ids=ids, embeddings=embeddings, documents=documents, metadatas=metadatas)
        self._mark_had_memories()
        return len(entries)

    def update_behaviour_score(self, row_id: int, new_score: float) -> bool:
        """Update behaviour_score metadata for a Chroma entry (row_id = insert order)."""
        doc_id = str(row_id)
        try:
            self._col.update(ids=[doc_id], metadatas=[{"behaviour_score": float(new_score)}])
            return True
        except Exception as exc:  # pylint: disable=broad-except
            log.warning("ChromaDBAdapter.update_behaviour_score() failed: %s", exc)
            return False

    def search(
        self,
        vector: np.ndarray,
        top_k: int = 5,
        source: Optional[str] = None,
    ) -> list[dict]:
        where = {"source": source} if source else None
        n = min(top_k, self._col.count())
        if n == 0:
            return []
        kwargs: dict = {"query_embeddings": [vector.tolist()], "n_results": n}
        if where:
            kwargs["where"] = where
        # "ids" is always returned by ChromaDB query() and must NOT appear in include.
        kwargs["include"] = ["metadatas"]
        res = self._query(**kwargs)
        results = []
        ids_list = (res.get("ids") or [[]])[0]   # always present regardless of include
        for i, meta in enumerate((res.get("metadatas") or [[]])[0]):
            results.append({
                "id": ids_list[i] if i < len(ids_list) else "",
                "text": meta.get("text", ""),
                "importance": meta.get("importance", 0.5),
                "source": meta.get("source", "memory"),
            })
        return results

    def search_with_scores(
        self,
        vector: np.ndarray,
        top_k: int = 5,
        source: Optional[str] = None,
        user_memories: bool = False,
    ) -> list[dict]:
        where = {"source": source} if source else None
        if user_memories:
            # "memory" also covers entries stored before the flag existed.
            where = {"$or": [{"user_memory": True}, {"source": "memory"}]}
        n = min(top_k, self._col.count())
        if n == 0:
            return []
        kwargs: dict = {
            "query_embeddings": [vector.tolist()],
            "n_results": n,
            "include": ["metadatas", "distances"],
        }
        if where:
            kwargs["where"] = where
        res = self._query(**kwargs)
        results = []
        metas = (res.get("metadatas") or [[]])[0]
        dists = (res.get("distances") or [[]])[0]
        for i, meta in enumerate(metas):
            dist = float(dists[i]) if i < len(dists) else 0.0
            l2_score = max(0.0, 1.0 - dist / 2.0)
            b_score = float(meta.get("behaviour_score", 0.0))
            entry = {
                "text": meta.get("text", ""),
                "importance": meta.get("importance", 0.5),
                "source": meta.get("source", "memory"),
                "behaviour_score": b_score,
                "l2_distance": dist,
                "faiss_row": i,
                "combined_score": round(l2_score * 0.8 + b_score * 0.2, 4),
            }
            results.append(entry)
        return results

    def remove(self, ids: list[int]) -> None:
        """Remove entries by integer ID (converted to string IDs used on insert)."""
        str_ids = [str(i) for i in ids]
        try:
            self._col.delete(ids=str_ids)
        except Exception as exc:  # pylint: disable=broad-except
            log.warning("ChromaDBAdapter.remove() failed: %s", exc)
            return
        self._clear_had_memories_if_empty()

    def list_entries(self) -> list[dict]:
        """Every stored entry as ``{id, text, importance, source, behaviour_score}`` (no vectors).

        Used by ``cognirepo prune``, which has to score the whole collection. ``id`` is the chroma id
        (a string); a missing ``importance`` reads as 0.0. Raises if the collection cannot be read,
        so a failure is never mistaken for an empty store.
        """
        got = self._col.get(include=["metadatas", "documents"])
        out: list[dict] = []
        for doc_id, meta, doc in zip(got.get("ids") or [], got.get("metadatas") or [], got.get("documents") or []):
            meta = meta or {}
            out.append({
                "id": str(doc_id),
                "text": meta.get("text") or doc or "",
                "importance": _as_float(meta.get("importance"), 0.5),
                "source": meta.get("source", "memory"),
                "behaviour_score": _as_float(meta.get("behaviour_score"), 0.0),
            })
        return out

    def delete_entries(self, ids: list[str]) -> None:
        """Delete entries by chroma id. Unlike :meth:`remove`, a failure raises."""
        if ids:
            self._col.delete(ids=[str(i) for i in ids])
            self._clear_had_memories_if_empty()

    def count(self) -> int:
        """Return total number of vectors in the collection."""
        try:
            return self._col.count()
        except Exception:
            return 0

    def exists(self, row_id: int) -> bool:
        """Return True if *row_id* exists in the Chroma collection."""
        try:
            got = self._col.get(ids=[str(row_id)])
            return bool(got and got.get("ids"))
        except Exception:  # pylint: disable=broad-except
            return False

    def persist(self) -> None:
        # ChromaDB PersistentClient auto-persists; this is a no-op.
        pass
