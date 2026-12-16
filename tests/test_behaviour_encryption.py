from unittest.mock import MagicMock

from cryptography.fernet import Fernet

import core.security
import core.security.encryption
from data.graph import behaviour_tracker


def test_behaviour_json_is_encrypted(tmp_path, monkeypatch):
    path = tmp_path / "behaviour.json"
    key = Fernet.generate_key()
    monkeypatch.setattr(behaviour_tracker, "_behaviour_file", lambda: str(path))
    monkeypatch.setattr(core.security, "get_storage_config", lambda: (True, "test"))
    monkeypatch.setattr(core.security.encryption, "get_or_create_key", lambda _pid: key)

    tracker = behaviour_tracker.BehaviourTracker(graph=MagicMock())
    tracker.data["query_history"]["q1"] = {
        "query_text": "zebramarker",
        "timestamp": behaviour_tracker._now(),
        "retrieved_symbols": [],
        "faiss_rows": [],
        "useful": None,
    }
    tracker.save()

    assert b"zebramarker" not in path.read_bytes()
    assert b"zebramarker" in Fernet(key).decrypt(path.read_bytes())
