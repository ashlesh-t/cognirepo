# pylint: disable=redefined-outer-name, unused-argument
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
``JSONDecodeError``. They now treat any ``ValueError`` as unreadable. ``retrieve-memory`` falls back
to the defaults and logs a warning that names the file. ``store-memory`` refuses to write: the
backend and encryption settings live in that file, so writing with defaults could put a memory in
the wrong store or in plaintext. The recovery hint never tells the user to delete the file, because
a recreated config gets a new ``project_id`` and encrypted data is tied to the old one. The file
itself is never modified.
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
        _assert_safe_hint(caplog.text, corrupt_config)

    def test_retrieval_weights_fall_back_and_name_file(self, corrupt_config, caplog):
        from intelligence.retrieval import hybrid
        with caplog.at_level(logging.WARNING, logger=hybrid.log.name):
            weights = hybrid._load_weights()
        assert weights == hybrid.DEFAULT_WEIGHTS
        _assert_safe_hint(caplog.text, corrupt_config)

    def test_storage_config_and_project_id_do_not_raise(self, corrupt_config, tmp_path, caplog):
        from core.security import get_project_id, get_storage_config
        with caplog.at_level(logging.WARNING):
            assert get_storage_config() == (False, "")
        # encryption settings are being ignored: say so instead of silently reading as plaintext
        assert corrupt_config in caplog.text
        assert "encrypt" in caplog.text
        assert get_project_id() == tmp_path.name


class TestCommands:
    def test_store_memory_refuses_and_writes_nothing(self, corrupt_config, monkeypatch):
        from core.config.safe_read import ConfigUnreadableError
        from interface.tools import store_memory as tool

        def _no_write(*_a, **_kw):
            raise AssertionError("store_memory must not touch a store when config.json is unreadable")

        monkeypatch.setattr(tool, "SemanticMemory", _no_write)
        monkeypatch.setattr(tool, "ensure_writable", _no_write)
        monkeypatch.setattr(tool, "log_event", _no_write)
        before = _sha(corrupt_config)
        with pytest.raises(ConfigUnreadableError) as info:
            tool.store_memory("a memory stored next to a corrupt config")
        assert info.value.path == corrupt_config
        _assert_safe_hint(str(info.value), corrupt_config)
        assert _sha(corrupt_config) == before

    @pytest.mark.parametrize("content", [b"[1, 2]", b'"just a string"'])
    def test_store_memory_refuses_a_config_that_is_not_an_object(self, isolated_cognirepo, content):
        from core.config.paths import get_path
        from core.config.safe_read import ConfigUnreadableError
        from interface.tools.store_memory import store_memory
        with open(get_path("config.json"), "wb") as fh:
            fh.write(content)
        with pytest.raises(ConfigUnreadableError):
            store_memory("a memory stored next to a config that is not an object")

    def test_cli_store_memory_prints_one_line_and_exits_1(self, corrupt_config):
        code, _out, err = _run_main("store-memory", "a memory stored next to a corrupt config")
        assert code == 1
        assert "Traceback" not in err
        assert len(err.strip().splitlines()) == 1
        assert err.startswith("cognirepo: nothing was written.")
        _assert_safe_hint(err, corrupt_config)

    def test_retrieve_memory_does_not_raise(self, corrupt_config):
        from interface.tools.retrieve_memory import retrieve_memory
        before = _sha(corrupt_config)
        retrieve_memory("anything", top_k=3)
        assert _sha(corrupt_config) == before


def _assert_safe_hint(text: str, path: str) -> None:
    """Names the file and says to repair or restore it; never says to delete it, and warns to keep
    project_id and the storage settings if it has to be recreated (review on #507)."""
    assert path in text
    assert "delete" not in text.lower()
    assert "restore" in text
    assert "project_id" in text
    assert "back it up" in text


def _run_main(*args) -> tuple[int, str, str]:
    """Run the real entry point (``main``, which owns the error handling) in-process."""
    import io
    import sys
    from contextlib import redirect_stderr, redirect_stdout
    from interface.cli import main as cli_mod
    out, err = io.StringIO(), io.StringIO()
    old_argv = sys.argv
    sys.argv = ["cognirepo", *args]
    code = 0
    try:
        with redirect_stdout(out), redirect_stderr(err):
            cli_mod.main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    finally:
        sys.argv = old_argv
    return code, out.getvalue(), err.getvalue()
