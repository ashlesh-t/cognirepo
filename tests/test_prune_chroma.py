# pylint: disable=missing-docstring, protected-access, redefined-outer-name, unused-argument
# SPDX-FileCopyrightText: 2026 Ashlesh T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""`cognirepo prune` on the default ChromaDB backend, and threshold validation (COG-130 / COG-60)."""
import glob
import json

import numpy as np
import pytest

from core.config.paths import get_path
from ops.cron import prune_memory

pytest.importorskip("chromadb")

DIM = 8
KEEP = "important bug fix: the parser must reject unterminated strings before indexing a file"
DROP = "tmp note"


def _vec(i):
    v = np.zeros(DIM, dtype="float32")
    v[i % DIM] = 1.0 + i
    return v


@pytest.fixture()
def chroma_store(isolated_cognirepo):
    """A repo on the default chroma backend holding 30 memories: 10 worth keeping, 20 not."""
    from core.vector_db.factory import get_vector_adapter
    with open(get_path("config.json"), "w", encoding="utf-8") as fh:
        json.dump({"storage": {"vector_backend": "chroma"}}, fh)
    db = get_vector_adapter(dim=DIM)
    assert type(db).__name__ == "ChromaDBAdapter"
    for i in range(30):
        text = f"{KEEP} {i}" if i % 3 == 0 else f"{DROP} {i}"
        db.add(_vec(i), text, prune_memory._final_score({"importance": 1.0 if i % 3 == 0 else 0.08}))
    return db


def _count():
    from core.vector_db.factory import get_vector_adapter
    return get_vector_adapter(dim=DIM).count()


class TestPruneOnChroma:
    def test_dry_run_scores_the_chroma_store_and_changes_nothing(self, chroma_store):
        r = prune_memory.prune(dry_run=True)
        assert (r["total"], r["kept"], r["pruned"]) == (30, 10, 20)
        assert all("tmp note" in p["text"] for p in r["preview"])
        assert _count() == 30

    def test_apply_removes_only_the_low_scoring_memories(self, chroma_store):
        r = prune_memory.prune()
        assert (r["total"], r["kept"], r["pruned"]) == (30, 10, 20)
        left = chroma_store.list_entries() if _count() == 10 else None
        assert left is not None and all(e["text"].startswith("important") for e in left)

    def test_archive_keeps_the_pruned_text(self, chroma_store):
        r = prune_memory.prune(archive=True)
        assert r["archive_path"]
        archived = json.load(open(glob.glob(get_path("archive") + "/pruned_*.json")[0], encoding="utf-8"))
        assert len(archived) == 20 and all("tmp note" in e["text"] for e in archived)

    def test_a_second_run_finds_nothing_more(self, chroma_store):
        prune_memory.prune()
        again = prune_memory.prune()
        assert again["pruned"] == 0 and again["total"] == 10

    def test_unreadable_store_is_an_error_not_an_empty_store(self, chroma_store, monkeypatch):
        def _boom(self):
            raise RuntimeError("collection unreadable")
        monkeypatch.setattr(type(chroma_store), "list_entries", _boom)
        r = prune_memory.prune()
        assert r.get("status") == "error" and "unreadable" in r["message"]
        assert _count() == 30

    def test_a_memory_stored_while_pruning_is_kept(self, chroma_store, monkeypatch):
        orig = type(chroma_store).delete_entries

        def _delete_then_add(self, ids):
            orig(self, ids)
            self.add(_vec(99), "stored mid-prune, " + KEEP, 1.0)
        monkeypatch.setattr(type(chroma_store), "delete_entries", _delete_then_add)
        r = prune_memory.prune()
        assert r.get("status") != "error" and r["pruned"] == 20
        assert _count() == 11

    def test_dry_run_and_apply_agree_and_report_sources(self, chroma_store):
        dry = prune_memory.prune(dry_run=True)
        real = prune_memory.prune()
        assert (dry["total"], dry["kept"], dry["pruned"]) == (real["total"], real["kept"], real["pruned"])
        assert dry["pruned_by_source"] == {"memory": 20}

    def test_an_archive_failure_deletes_nothing(self, chroma_store, monkeypatch):
        def _boom(_entries):
            raise OSError("disk full")
        monkeypatch.setattr(prune_memory, "_archive_entries", _boom)
        r = prune_memory.prune(archive=True)
        assert r.get("status") == "error" and "disk full" in r["message"]
        assert _count() == 30

    def test_an_empty_chroma_store_is_not_an_error(self, isolated_cognirepo):
        with open(get_path("config.json"), "w", encoding="utf-8") as fh:
            json.dump({"storage": {"vector_backend": "chroma"}}, fh)
        r = prune_memory.prune(dry_run=True)
        assert r.get("status") != "error" and r["total"] == 0


class TestThresholdValidation:
    @pytest.mark.parametrize("bad", [2, -1, 1.5, float("nan"), float("inf"), True])
    def test_out_of_range_threshold_is_rejected_and_nothing_is_pruned(self, chroma_store, bad):
        r = prune_memory.prune(threshold=bad)
        assert r.get("status") == "error" and "threshold" in r["message"]
        assert _count() == 30

    def test_cli_exits_nonzero_for_a_bad_threshold(self, chroma_store, monkeypatch):
        import sys
        from interface.cli import main as cli
        monkeypatch.setattr(sys, "argv", ["cognirepo", "prune", "--threshold", "2", "--json"])
        with pytest.raises(SystemExit) as exc:
            cli._main()
        assert exc.value.code == 1
        assert _count() == 30
