# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
#498 — a ``config.json`` holding unreadable bytes must not crash ``store-memory`` or
``retrieve-memory`` with a ``UnicodeDecodeError`` traceback.

Random bytes are not valid UTF-8, so ``json.load`` raises ``UnicodeDecodeError`` (a ``ValueError``)
before it ever gets to ``JSONDecodeError``. The readers on the store/retrieve path only caught
``JSONDecodeError``. They now treat any ``ValueError`` as unreadable, fall back to their defaults,
and the ones that matter log a warning that names the file and how to recover. The file itself is
never modified.
"""
from __future__ import annotations

import hashlib
import logging

import pytest

# Bytes that are neither valid UTF-8 nor JSON (0xfa/0xff can never start a UTF-8 sequence).
_GARBAGE = b"\xfa\xff\x00\x81garbage\xfe" * 20


@pytest.fixture
def corrupt_config(isolated_cognirepo, tmp_path):
    from core.config.paths import get_path
    path = get_path("config.json")
    with open(path, "wb") as fh:
        fh.write(_GARBAGE)
    return path


def _sha(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


class TestConfigReaders:
    def test_circuit_breaker_limit_falls_back_and_names_file(self, corrupt_config, caplog, monkeypatch):
        from data.memory import circuit_breaker as cb
        monkeypatch.delenv("COGNIREPO_CB_RSS_LIMIT_MB", raising=False)
        with caplog.at_level(logging.WARNING, logger="data.memory.circuit_breaker"):
            limit = cb._default_limit_mb()
        assert limit == min(cb._total_ram_mb() * 0.80, cb._DEFAULT_RSS_CAP_MB)
        assert corrupt_config in caplog.text
        assert "cognirepo init" in caplog.text

    def test_retrieval_weights_fall_back_and_name_file(self, corrupt_config, caplog):
        from intelligence.retrieval import hybrid
        with caplog.at_level(logging.WARNING, logger=hybrid.log.name):
            weights = hybrid._load_weights()
        assert weights == hybrid.DEFAULT_WEIGHTS
        assert corrupt_config in caplog.text
        assert "cognirepo init" in caplog.text

    def test_storage_config_and_project_id_do_not_raise(self, corrupt_config, tmp_path):
        from core.security import get_project_id, get_storage_config
        assert get_storage_config() == (False, "")
        assert get_project_id() == tmp_path.name


class TestCommands:
    def test_store_memory_does_not_raise(self, corrupt_config):
        from interface.tools.store_memory import store_memory
        before = _sha(corrupt_config)
        result = store_memory("a memory stored next to a corrupt config")
        assert result["status"] in {"stored", "deduplicated"}
        assert _sha(corrupt_config) == before

    def test_retrieve_memory_does_not_raise(self, corrupt_config):
        from interface.tools.retrieve_memory import retrieve_memory
        before = _sha(corrupt_config)
        retrieve_memory("anything", top_k=3)
        assert _sha(corrupt_config) == before
