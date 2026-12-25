# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Explicit encrypt / decrypt pass over every store that ``storage.encrypt`` covers: the repo's graph, graph
journal, episodic log, semantic metadata, behaviour data and prune archive, learnings, org project memory and
the org graph.

Stores migrate lazily on their next save anyway; this makes the switch complete and
reversible on demand. Every file is verified before it is replaced:
    plaintext -> encode -> decode == plaintext     (the bytes on disk are only swapped after that)
so a missing keyring or a bad key aborts that file untouched instead of destroying it.
"""
from __future__ import annotations

import glob
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from core.config.atomic import atomic_write
from core.config.lock import store_lock
from core.config.paths import get_path
from core.config.safe_read import StoreUnreadableError, looks_encrypted
from core.security.store_crypto import decode_store, encode_store
from data.graph.journal import JournalBusy, WriterLease, recode


@dataclass
class Result:
    path: str
    action: str  # "encrypted" | "decrypted" | "unchanged" | "skipped" | "failed"
    detail: str = ""


def _targets() -> list[tuple[str, str | None]]:
    """(path, key_id) of every migratable store: project + global learnings, org project memory."""
    from core.config.paths import get_path  # pylint: disable=import-outside-toplevel
    out: list[tuple[str, str | None]] = [(os.path.join(get_path("learnings"), "learnings.json"), None)]
    home = Path(os.environ.get("COGNIREPO_GLOBAL_DIR", str(Path.home() / ".cognirepo")))
    out.append((str(home / "learnings" / "learnings.json"), "cognirepo-global-learnings"))
    projects = home / "projects"
    if projects.is_dir():
        for meta in sorted(projects.glob("*/*/memory/semantic_metadata.json")):
            org, proj = meta.parts[-4], meta.parts[-3]
            out.append((str(meta), f"cognirepo-project-memory:{org}/{proj}"))
    return out


def _repo_targets() -> list[tuple[str, str]]:
    """(path, format) of this repo's own stores: "file" is one token, "lines" one per line, "journal" per record."""
    from core.config.paths import get_path  # pylint: disable=import-outside-toplevel
    from core.vector_db.local_vector_db import _read_paths  # pylint: disable=import-outside-toplevel
    from data.graph.behaviour_summary import hook_queue_file_path, summary_file_path  # pylint: disable=import-outside-toplevel
    from data.graph.org_graph import _graph_path  # pylint: disable=import-outside-toplevel
    queue = hook_queue_file_path()
    archives = sorted(glob.glob(os.path.join(get_path("archive"), "pruned_*.json")))
    return [(p, "file") for p in archives] + [
        (get_path("episodic/episodic.json"), "file"),
        (_graph_path(), "file"),   # shared by every repo; locked here if another repo's key wrote it

        (get_path("graph/graph.pkl"), "file"),
        (get_path("graph/graph.journal"), "journal"),
        (get_path("memory/episodic.json"), "file"),
        (_read_paths()[1], "file"),
        (get_path("graph/behaviour.json"), "file"),
        (summary_file_path(), "file"),
        (queue, "lines"),
        (queue + ".pending", "lines"),
    ]


def _convert(raw: bytes, path: str, fmt: str, key_id: str | None, decrypt: bool) -> bytes:
    """``raw`` in the wanted form. Parts already in that form are kept, so it is safe to run twice."""
    def one(token: bytes) -> bytes:
        if looks_encrypted(token):
            plain = decode_store(token, path, key_id=key_id)   # also proves we hold the key
            return plain if decrypt else token
        if decrypt:
            return token
        new = encode_store(token, key_id=key_id, enabled=True)
        if decode_store(new, path, key_id=key_id) != token:
            raise ValueError("round-trip verification failed")
        return new

    if fmt == "journal":
        return recode(path, one)
    if fmt == "file":
        return one(raw)
    out = []
    for line in raw.splitlines():
        if line.startswith(b"ENC:"):
            plain = one(line[4:])
            out.append(plain if decrypt else line)
        elif line.strip():
            out.append(line if decrypt else b"ENC:" + one(line))
    return b"".join(entry + b"\n" for entry in out)


def _semantic_copies() -> list[str]:
    """Every copy of semantic_metadata.json on disk: the flat file and one per kept generation."""
    from core.vector_db.local_vector_db import _meta_file, _semantic_store  # pylint: disable=import-outside-toplevel
    store = _semantic_store()
    paths = [_meta_file()] + [os.path.join(store.gen_dir(n), "semantic_metadata.json") for n in store.generations()]
    return [p for p in paths if os.path.exists(p)]


def _republish_semantic(content: bytes) -> None:
    """Publish ``content`` as the semantic metadata and drop older generations, which hold the old form."""
    from core.vector_db.local_vector_db import (  # pylint: disable=import-outside-toplevel
        _read_paths, _semantic_store, publish_semantic)
    index_path, meta_path = _read_paths()
    if not os.path.exists(index_path):
        atomic_write(meta_path, content)
        return
    publish_semantic(None, content, keep_index=True)
    store = _semantic_store()
    for n in store.generations():
        if n != store.current():
            shutil.rmtree(store.gen_dir(n), ignore_errors=True)


def _wrong_form(path: str, decrypt: bool) -> bool:
    with open(path, "rb") as f:
        return looks_encrypted(f.read()) == decrypt


def migrate(*, decrypt: bool = False, dry_run: bool = False) -> list[Result]:
    from core.vector_db.local_vector_db import _read_paths  # pylint: disable=import-outside-toplevel
    from data.graph.org_graph import _graph_path, _org_lock  # pylint: disable=import-outside-toplevel
    results: list[Result] = []
    lease = WriterLease(get_path("graph/graph.journal"))
    try:
        lease.acquire()   # an indexing run appends to the journal outside store_lock
    except JournalBusy as exc:
        return [Result(get_path("graph/graph.journal"), "skipped", f"locked — {exc}")]
    try:
        targets = [(path, "file", key_id) for path, key_id in _targets()]
        targets += [(path, fmt, None) for path, fmt in _repo_targets()]
        for path, fmt, key_id in targets:
            if not os.path.exists(path):
                continue
            try:
                with _org_lock() if path == _graph_path() else store_lock():
                    with open(path, "rb") as f:
                        raw = f.read()
                    new = _convert(raw, path, fmt, key_id, decrypt)
                    semantic = path == _read_paths()[1]
                    stale = semantic and any(_wrong_form(c, decrypt) for c in _semantic_copies())
                    if new == raw and not stale:
                        results.append(Result(path, "unchanged", "already " + ("plaintext" if decrypt else "encrypted")))
                        continue
                    if not dry_run:
                        if semantic:
                            _republish_semantic(new)
                        else:
                            atomic_write(path, new)
                    results.append(Result(path, "decrypted" if decrypt else "encrypted", "dry run" if dry_run else ""))
            except StoreUnreadableError as exc:
                results.append(Result(path, "skipped", f"locked — {exc.reason}"))
            except Exception as exc:  # pylint: disable=broad-except
                results.append(Result(path, "failed", f"{type(exc).__name__}: {exc}"))
    finally:
        lease.release()
    return results
