# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
#358 — an unreadable episodic store must stop ``store-memory`` before ANY store is written.

Before the fix the vector store was written first and the episodic log last, so ciphertext under a
key that is no longer available raised a traceback AFTER chroma/FAISS files had already changed.
"""
from __future__ import annotations

import hashlib
import os
import sys
from unittest import mock

import pytest

from core.config.safe_read import StoreUnreadableError

# Intact Fernet ciphertext we cannot decrypt: "locked", not corrupt, so it is never quarantined.
_CIPHERTEXT = b"gAAAAA" + b"B" * 64


def _snapshot(root: str) -> dict[str, str]:
    """Relative path -> sha256 for every file under *root* (the byte-identical guard).

    ``cognirepo.lock`` is skipped: taking the store lock creates that empty file on first use and
    it holds no state.
    """
    out: dict[str, str] = {}
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if name == "cognirepo.lock":
                continue
            full = os.path.join(dirpath, name)
            with open(full, "rb") as fh:
                out[os.path.relpath(full, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out


def _lock_episodic() -> str:
    from data.memory import episodic_memory as ep
    path = ep._file_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(_CIPHERTEXT)
    return path


class TestStoreMemoryRefusesBeforeWriting:
    def test_raises_and_touches_nothing_under_cognirepo(self, isolated_cognirepo, tmp_path):
        from interface.tools.store_memory import store_memory
        store_memory("a memory stored while the store was readable")  # real vector files now exist
        _lock_episodic()
        before = _snapshot(str(tmp_path / ".cognirepo"))
        assert any("vector_db" in p or p.endswith((".bin", ".sqlite3")) or "faiss" in p.lower()
                   for p in before), "expected vector-store files to exist before the refused call"

        with pytest.raises(StoreUnreadableError):
            store_memory("this must not be written anywhere")

        assert _snapshot(str(tmp_path / ".cognirepo")) == before

    def test_semantic_store_is_never_opened_for_writing(self, isolated_cognirepo):
        _lock_episodic()
        with mock.patch("interface.tools.store_memory.SemanticMemory") as sem:
            from interface.tools.store_memory import store_memory
            with pytest.raises(StoreUnreadableError):
                store_memory("nope")
        sem.assert_not_called()

    def test_readable_store_still_stores(self, isolated_cognirepo):
        from interface.tools.store_memory import store_memory
        result = store_memory("a perfectly ordinary memory")
        assert result["status"] == "stored"

    def test_corrupt_but_recoverable_store_is_still_recovered(self, isolated_cognirepo):
        """Only unreadable-and-unrecoverable stops the write; a plainly corrupt log keeps healing."""
        from data.memory import episodic_memory as ep
        from interface.tools.store_memory import store_memory
        path = ep._file_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(b"{not json")
        with mock.patch("core.config.safe_read.time.sleep"):
            result = store_memory("written despite a corrupt episodic log")
        assert result["status"] == "stored"
        assert any(n.startswith("episodic.json.corrupt-") for n in os.listdir(os.path.dirname(path)))


class TestCliBoundary:
    @pytest.mark.parametrize("argv", [
        ["store-memory", "hello"],
        ["log-episode", "something happened"],
    ])
    def test_one_line_message_nonzero_exit_no_traceback(self, isolated_cognirepo, tmp_path, capsys, argv):
        from interface.cli import main as cli
        _lock_episodic()
        before = _snapshot(str(tmp_path / ".cognirepo"))
        with mock.patch.object(sys, "argv", ["cognirepo", *argv]):
            with pytest.raises(SystemExit) as exc:
                cli.main()
        assert exc.value.code == 1
        err = capsys.readouterr().err.strip()
        assert "Traceback" not in err
        assert len(err.splitlines()) == 1
        assert "nothing was written" in err and "episodic.json" in err
        assert _snapshot(str(tmp_path / ".cognirepo")) == before
