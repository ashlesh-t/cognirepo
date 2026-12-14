# pylint: disable=missing-docstring, redefined-outer-name, unused-argument
# SPDX-FileCopyrightText: 2026 Ashlesh T
# SPDX-License-Identifier: MIT
"""`cognirepo user-prefs --set` values reach get_user_profile / explicit_preferences (COG-62)."""
import sys

from data.graph.behaviour_tracker import BehaviourTracker as _BT
from data.graph.knowledge_graph import KnowledgeGraph
from data.memory import user_memory


def BehaviourTracker():  # pylint: disable=invalid-name
    return _BT(KnowledgeGraph())


def _profile():
    return BehaviourTracker().get_user_profile()


def test_cli_preference_shows_in_the_profile(isolated_cognirepo):
    user_memory.set_preference("tone", "pirate-verbose-xyz")
    assert _profile()["explicit_preferences"]["tone"] == "pirate-verbose-xyz"


def test_repo_preference_wins_over_the_global_one(isolated_cognirepo):
    user_memory.set_preference("response_style", "global")
    BehaviourTracker().record_user_preference("response_style", "repo")
    assert _profile()["explicit_preferences"]["response_style"] == "repo"


def test_mcp_preference_still_works_alone(isolated_cognirepo):
    BehaviourTracker().record_user_preference("response_style", "terse")
    assert _profile()["explicit_preferences"] == {"response_style": "terse"}


def test_internal_memory_keys_are_not_leaked(isolated_cognirepo):
    user_memory.set_preference("memory:abc", "internal")
    assert "memory:abc" not in _profile()["explicit_preferences"]


def test_an_unknown_global_persona_does_not_activate_a_persona(isolated_cognirepo):
    user_memory.set_preference("persona", "not-a-persona")
    assert "active_persona" not in _profile()


def test_a_valid_global_persona_is_honoured(isolated_cognirepo):
    user_memory.set_preference("persona", "mentor")
    assert _profile()["active_persona"] == "mentor"


def test_cli_set_then_profile_end_to_end(isolated_cognirepo, monkeypatch):
    from interface.cli import main as cli
    monkeypatch.setattr(sys, "argv", ["cognirepo", "user-prefs", "--set", "tone", "pirate"])
    cli._main()
    assert _profile()["explicit_preferences"]["tone"] == "pirate"


def _set_tracking(tmp_path, on):
    import json
    (tmp_path / ".cognirepo" / "config.json").write_text(json.dumps({"behaviour_tracking": on}),
                                                         encoding="utf-8")


def test_cli_set_warns_when_tracking_is_off(isolated_cognirepo, tmp_path, monkeypatch, capsys):
    from interface.cli import main as cli
    _set_tracking(tmp_path, False)
    monkeypatch.setattr(sys, "argv", ["cognirepo", "user-prefs", "--set", "tone", "pirate"])
    cli._main()
    out = capsys.readouterr()
    assert "Set tone" in out.out and "behaviour_tracking is off" in out.err
    assert user_memory.list_preferences()["tone"] == "pirate"      # still stored, only not served


def test_cli_set_is_quiet_when_tracking_is_on(isolated_cognirepo, tmp_path, monkeypatch, capsys):
    from interface.cli import main as cli
    _set_tracking(tmp_path, True)
    monkeypatch.setattr(sys, "argv", ["cognirepo", "user-prefs", "--set", "tone", "pirate"])
    cli._main()
    assert "behaviour_tracking" not in capsys.readouterr().err


def test_bootstrap_framing_carries_preferences(isolated_cognirepo):
    from unittest.mock import MagicMock, patch
    user_memory.set_preference("tone", "pirate-verbose-xyz")
    bt = BehaviourTracker()
    fake = MagicMock()
    fake.data = {"symbol_weights": {}}
    fake.get_user_profile.side_effect = bt.get_user_profile
    fake.get_error_patterns.return_value = []
    with patch("interface.server.mcp_server._behaviour_enabled", return_value=True), \
         patch("interface.server.mcp_server._get_graph", return_value=MagicMock()), \
         patch("data.graph.behaviour_tracker.BehaviourTracker", return_value=fake), \
         patch("interface.server.mcp_server._index_is_stale", return_value=False):
        from interface.server.mcp_server import get_agent_bootstrap
        result = get_agent_bootstrap()
    assert result["framing"]["preferences"] == {"tone": "pirate-verbose-xyz"}


def test_bootstrap_framing_has_no_preferences_key_when_none(isolated_cognirepo):
    from unittest.mock import MagicMock, patch
    fake = MagicMock()
    fake.data = {"symbol_weights": {}}
    fake.get_user_profile.side_effect = BehaviourTracker().get_user_profile
    fake.get_error_patterns.return_value = []
    with patch("interface.server.mcp_server._behaviour_enabled", return_value=True), \
         patch("interface.server.mcp_server._get_graph", return_value=MagicMock()), \
         patch("data.graph.behaviour_tracker.BehaviourTracker", return_value=fake), \
         patch("interface.server.mcp_server._index_is_stale", return_value=False):
        from interface.server.mcp_server import get_agent_bootstrap
        result = get_agent_bootstrap()
    assert "preferences" not in result["framing"]


def test_an_agent_can_clear_a_persona_set_from_the_cli(isolated_cognirepo):
    """Review of #437: the clear only popped the repo key, so the global persona came straight back."""
    user_memory.set_preference("persona", "caveman")
    assert BehaviourTracker().record_user_preference("persona", "none")["cleared"]
    profile = _profile()
    assert "active_persona" not in profile and "persona" not in profile["explicit_preferences"]
    user_memory.set_preference("persona", "mentor")               # a later CLI set is newer: it applies again
    assert _profile()["active_persona"] == "mentor"
