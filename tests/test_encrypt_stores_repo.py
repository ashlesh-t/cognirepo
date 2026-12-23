# pylint: disable=missing-docstring, import-outside-toplevel, redefined-outer-name
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""encrypt-stores covers the repo's graph and episodic stores both ways, and no flag change strands them (COG-98)."""
import json
import os

import pytest
from cryptography.fernet import Fernet

from core.config.paths import get_path
from core.security import encryption
from core.security.migrate import migrate
from data.graph import journal


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COGNIREPO_GLOBAL_DIR", str(tmp_path / "home"))
    key = Fernet.generate_key()
    monkeypatch.setattr(encryption, "get_or_create_key", lambda _project: key)

    def flag(encrypt):
        os.makedirs(".cognirepo", exist_ok=True)
        with open(".cognirepo/config.json", "w", encoding="utf-8") as f:
            json.dump({"project_id": "p", "storage": {"encrypt": encrypt}}, f)

    flag(False)
    return flag, key


def _read(path):
    with open(path, "rb") as f:
        return f.read()


def test_round_trip_restores_every_store(repo):
    from data.memory import episodic_memory
    episodic_memory.log_event("hello", {})
    journal_path = get_path("graph/graph.journal")
    journal.append_segment(journal_path, 1, [("x",)], None)
    before = (_read(get_path("memory/episodic.json")), _read(journal_path))

    repo[0](True)
    assert {r.action for r in migrate()} == {"encrypted"}
    assert _read(get_path("memory/episodic.json")).startswith(b"gAAAA")
    assert {r.action for r in migrate(decrypt=True)} == {"decrypted"}
    assert (_read(get_path("memory/episodic.json")), _read(journal_path)) == before


def test_ciphertext_is_read_after_the_flag_is_turned_off(repo):
    from data.memory import episodic_memory
    flag, key = repo
    flag(True)
    episodic_memory.log_event("secret event", {})
    journal_path = get_path("graph/graph.journal")
    journal.append_segment(journal_path, 1, [("x",)], key)
    flag(False)
    assert "secret event" in json.dumps(episodic_memory.get_history(5))
    assert [seq for seq, _ops, _end in journal.iter_segments(journal_path, None)] == [1]


def test_no_copy_of_the_memory_store_keeps_the_old_form(repo):
    import numpy as np
    from core.vector_db.local_vector_db import LocalVectorDB
    db = LocalVectorDB()
    for i in range(3):
        db.add(np.full(384, i, dtype="float32"), f"SECRETMEMORY{i}", 0.5)

    def copies():
        return [_read(os.path.join(d, n)) for d, _dirs, files in os.walk(".cognirepo")
                for n in files if n == "semantic_metadata.json"]

    repo[0](True)
    migrate()
    assert not any(b"SECRETMEMORY" in c for c in copies())
    assert len(LocalVectorDB().metadata) == 3
    migrate(decrypt=True)
    assert all(b"SECRETMEMORY" in c for c in copies())
