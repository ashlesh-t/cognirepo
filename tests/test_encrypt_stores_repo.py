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
    monkeypatch.setenv("COGNIREPO_ORG_GRAPH", str(tmp_path / "org" / "org_graph.pkl"))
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


def test_prune_archive_and_org_graph_round_trip(repo):
    from data.graph.org_graph import OrgGraph
    archive = os.path.join(get_path("archive"), "pruned_1.json")
    os.makedirs(os.path.dirname(archive), exist_ok=True)
    with open(archive, "w", encoding="utf-8") as f:
        f.write('[{"text": "old memory"}]')
    og = OrgGraph()
    og.add_repo(os.getcwd())
    og.save()
    paths = (archive, os.environ["COGNIREPO_ORG_GRAPH"])
    before = [_read(p) for p in paths]

    repo[0](True)
    migrate()
    assert all(_read(p).startswith(b"gAAAA") for p in paths)
    repo[0](False)
    migrate(decrypt=True)
    assert [_read(p) for p in paths] == before


@pytest.mark.parametrize("encrypt_here", [False, True])
def test_org_graph_locked_by_another_key_is_never_removed_or_overwritten(repo, monkeypatch, encrypt_here):
    from core.config.safe_read import StoreUnreadableError
    from data.graph.org_graph import OrgGraph
    flag, _key = repo
    flag(True)
    og = OrgGraph()
    og.add_repo(os.getcwd())
    og.save()
    path = os.environ["COGNIREPO_ORG_GRAPH"]
    saved = _read(path)

    other = Fernet.generate_key()
    monkeypatch.setattr(encryption, "get_or_create_key", lambda _project: other)
    flag(encrypt_here)
    locked = OrgGraph()
    locked.add_repo(os.getcwd())
    with pytest.raises(StoreUnreadableError):
        locked.save()
    assert _read(path) == saved
    assert [r.action for r in migrate(decrypt=True) if r.path == path] == ["skipped"]


def test_a_plaintext_org_graph_survives_loading_from_an_encrypting_repo(repo):
    from data.graph.org_graph import OrgGraph
    og = OrgGraph()
    og.add_repo(os.getcwd())
    og.save()
    repo[0](True)
    assert OrgGraph().G.number_of_nodes() == 1
