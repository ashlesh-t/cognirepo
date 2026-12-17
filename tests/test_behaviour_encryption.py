from unittest.mock import MagicMock

import pytest
from cryptography.fernet import Fernet

import core.security
import core.security.encryption
from core.config.safe_read import StoreUnreadableError
from data.graph import behaviour_tracker


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "behaviour.json"
    key = Fernet.generate_key()
    monkeypatch.setattr(behaviour_tracker, "_behaviour_file", lambda: str(path))
    monkeypatch.setattr(core.security, "get_storage_config", lambda: (True, "test"))
    monkeypatch.setattr(core.security, "get_project_id", lambda: "test")
    monkeypatch.setattr(core.security.encryption, "get_or_create_key", lambda _pid: key)
    return path


def _tracker():
    return behaviour_tracker.BehaviourTracker(graph=MagicMock())


def _save_marker():
    tracker = _tracker()
    tracker.data["query_history"]["q1"] = {
        "query_text": "zebramarker",
        "timestamp": behaviour_tracker._now(),
        "retrieved_symbols": [],
        "faiss_rows": [],
        "useful": None,
    }
    tracker.save()


def _no_key(_pid):
    raise RuntimeError("no keyring")


def test_save_then_reload(store):
    _save_marker()
    assert b"zebramarker" not in store.read_bytes()
    assert "q1" in _tracker().data["query_history"]


def test_readable_after_flag_turned_off(store, monkeypatch):
    _save_marker()
    monkeypatch.setattr(core.security, "get_storage_config", lambda: (False, "test"))
    tracker = _tracker()
    tracker.save()
    assert "q1" in _tracker().data["query_history"]


def test_locked_file_is_not_overwritten(store, monkeypatch):
    _save_marker()
    before = store.read_bytes()
    monkeypatch.setattr(core.security.encryption, "get_or_create_key", _no_key)
    with pytest.raises(StoreUnreadableError):
        _tracker().save()
    assert store.read_bytes() == before


def test_failed_encryption_writes_nothing(store, monkeypatch):
    monkeypatch.setattr(core.security.encryption, "get_or_create_key", _no_key)
    with pytest.raises(RuntimeError):
        _save_marker()
    assert not store.exists()
