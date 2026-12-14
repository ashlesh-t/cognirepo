# pylint: disable=missing-docstring, redefined-outer-name, unused-argument
# SPDX-FileCopyrightText: 2026 Ashlesh T
# SPDX-License-Identifier: MIT
"""get_session_brief.recent_decisions lists what record_decision stored (COG-64)."""
from interface.server import mcp_server as m
from interface.tools.prime_session import prime_session


def test_recorded_decision_appears_in_the_brief(isolated_cognirepo):
    m.record_decision("Use Blueprint-per-feature layout", "keeps routes next to their templates",
                      affected_files=["src/flask/blueprints.py"])
    decisions = prime_session()["recent_decisions"]
    assert decisions and decisions[0]["type"] == "decision"
    assert "Blueprint-per-feature" in decisions[0]["text"] and "templates" in decisions[0]["text"]
    assert decisions[0]["affected_files"] == ["src/flask/blueprints.py"]


def test_newest_decision_first_and_capped_at_three(isolated_cognirepo):
    for i in range(5):
        m.record_decision(f"decision number {i}")
    texts = [d["text"] for d in prime_session()["recent_decisions"]]
    assert texts == ["decision number 4", "decision number 3", "decision number 2"]


def test_episodes_that_are_not_decisions_are_ignored(isolated_cognirepo):
    from data.memory.episodic_memory import log_event
    log_event("opened the repo", {"type": "episode"})
    assert all(d["type"] != "decision" for d in prime_session()["recent_decisions"])


def test_decision_is_still_searchable_by_file(isolated_cognirepo):
    from data.memory.episodic_memory import search_episodes
    m.record_decision("Adopt structured JSON logging", affected_files=["src/flask/logging.py"])
    assert search_episodes("src/flask/logging.py")


def test_brief_without_decisions_keeps_the_old_shape(isolated_cognirepo):
    brief = prime_session()
    assert isinstance(brief["recent_decisions"], list)
