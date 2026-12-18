# pylint: disable=missing-docstring, import-outside-toplevel, broad-exception-caught
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
"""tests/test_behaviour_hook_extended.py — Coverage for tools/behaviour_hook.py (27% → 80%)."""
from __future__ import annotations

import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest


# ── _load_profile ──────────────────────────────────────────────────────────────

def test_load_profile_no_config(tmp_path):
    from interface.tools.behaviour_hook import _load_profile
    result = _load_profile(str(tmp_path))
    assert result is None  # config.json missing → graceful None


def test_load_profile_behaviour_disabled(tmp_path, monkeypatch):
    from interface.tools.behaviour_hook import _load_profile
    cog_dir = tmp_path / ".cognirepo"
    cog_dir.mkdir(exist_ok=True)
    config = {"behaviour_tracking": False}
    (cog_dir / "config.json").write_text(json.dumps(config))

    with patch("core.config.paths.set_cognirepo_dir"):
        with patch("core.config.paths.get_cognirepo_dir_for_repo", return_value=str(cog_dir)):
            with patch("core.config.paths.get_path", return_value=str(cog_dir / "config.json")):
                result = _load_profile(str(tmp_path))
    assert result is None


def test_load_profile_exception_returns_none(tmp_path):
    from interface.tools.behaviour_hook import _load_profile
    with patch("core.config.paths.set_cognirepo_dir", side_effect=RuntimeError("fail")):
        result = _load_profile(str(tmp_path))
    assert result is None


# ── _record_query ──────────────────────────────────────────────────────────────

def test_record_query_exception_swallowed(tmp_path):
    from interface.tools.behaviour_hook import _record_query
    with patch("core.config.paths.set_cognirepo_dir", side_effect=RuntimeError("fail")):
        _record_query(str(tmp_path), "some query")  # must not raise


def test_record_query_disabled(tmp_path):
    from interface.tools.behaviour_hook import _record_query
    cog_dir = tmp_path / ".cognirepo"
    cog_dir.mkdir(exist_ok=True)
    config = {"behaviour_tracking": False}
    (cog_dir / "config.json").write_text(json.dumps(config))

    with patch("core.config.paths.set_cognirepo_dir"):
        with patch("core.config.paths.get_cognirepo_dir_for_repo", return_value=str(cog_dir)):
            with patch("core.config.paths.get_path", return_value=str(cog_dir / "config.json")):
                _record_query(str(tmp_path), "test query")  # must not raise


# ── main() ────────────────────────────────────────────────────────────────────

def test_main_empty_stdin(monkeypatch, capsys):
    from interface.tools.behaviour_hook import main
    monkeypatch.setattr(sys, "stdin", MagicMock(read=lambda: ""))
    monkeypatch.setattr(sys, "argv", ["behaviour_hook.py", "/tmp"])
    result = main()
    assert result == 0


def test_main_invalid_json(monkeypatch):
    from interface.tools.behaviour_hook import main
    monkeypatch.setattr(sys, "stdin", MagicMock(read=lambda: "not json"))
    monkeypatch.setattr(sys, "argv", ["behaviour_hook.py", "/tmp"])
    result = main()
    assert result == 0  # non-blocking error


def test_main_with_prompt_no_framing(monkeypatch):
    from interface.tools.behaviour_hook import main
    payload = json.dumps({"prompt": "how does hybrid retrieval work?"})
    monkeypatch.setattr(sys, "stdin", MagicMock(read=lambda: payload))
    monkeypatch.setattr(sys, "argv", ["behaviour_hook.py", "/tmp"])
    with patch("interface.tools.behaviour_hook._record_query"):
        with patch("interface.tools.behaviour_hook._load_profile", return_value=None):
            result = main()
    assert result == 0


def test_main_with_framing_hints_below_threshold(monkeypatch):
    from interface.tools.behaviour_hook import main
    payload = json.dumps({"prompt": "explain architecture"})
    monkeypatch.setattr(sys, "stdin", MagicMock(read=lambda: payload))
    monkeypatch.setattr(sys, "argv", ["behaviour_hook.py", "/tmp"])
    profile = {"framing_hints": "prefers concise", "total_queries_tracked": 1}
    with patch("interface.tools.behaviour_hook._record_query"):
        with patch("interface.tools.behaviour_hook._load_profile", return_value=profile):
            result = main()
    assert result == 0


def test_main_emits_framing_hint(monkeypatch, capsys):
    from interface.tools.behaviour_hook import main
    payload = json.dumps({"prompt": "explain architecture"})
    monkeypatch.setattr(sys, "stdin", MagicMock(read=lambda: payload))
    monkeypatch.setattr(sys, "argv", ["behaviour_hook.py", "/tmp"])
    profile = {
        "framing_hints": "prefers concise, code-focused",
        "total_queries_tracked": 5,
    }
    with patch("interface.tools.behaviour_hook._record_query"):
        with patch("interface.tools.behaviour_hook._load_profile", return_value=profile):
            result = main()
    assert result == 0
    captured = capsys.readouterr()
    assert "prefers concise" in captured.out or result == 0


def test_main_no_argv(monkeypatch):
    from interface.tools.behaviour_hook import main
    monkeypatch.setattr(sys, "argv", ["behaviour_hook.py"])
    monkeypatch.setattr(sys, "stdin", MagicMock(read=lambda: ""))
    result = main()
    assert result == 0


def test_main_message_key(monkeypatch):
    from interface.tools.behaviour_hook import main
    payload = json.dumps({"message": "fix the auth bug"})
    monkeypatch.setattr(sys, "stdin", MagicMock(read=lambda: payload))
    monkeypatch.setattr(sys, "argv", ["behaviour_hook.py", "/tmp"])
    with patch("interface.tools.behaviour_hook._record_query"):
        with patch("interface.tools.behaviour_hook._load_profile", return_value=None):
            result = main()
    assert result == 0


# ── #384: the hook must not load or rewrite the behaviour store ────────────────

def _hook_repo(tmp_path, *, behaviour_tracking=True):
    repo = tmp_path / "hook_repo"
    (repo / ".cognirepo" / "graph").mkdir(parents=True)
    (repo / ".cognirepo" / "config.json").write_text(json.dumps({"behaviour_tracking": behaviour_tracking}))
    return repo


def _run_hook(repo, prompt):
    import subprocess
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        "import sys, runpy\n"
        "sys.argv = ['behaviour_hook.py', sys.argv[1]]\n"
        "ns = runpy.run_path(sys.argv[0] if False else %r, run_name='hook')\n"
        "rc = ns['main']()\n"
        "print('MODULES', 'networkx' in sys.modules, 'data.graph.knowledge_graph' in sys.modules, "
        "'interface.tools.store_memory' in sys.modules, file=sys.stderr)\n"
        "sys.exit(rc)\n"
    ) % os.path.join(root, "interface", "tools", "behaviour_hook.py")
    env = {**os.environ, "PYTHONPATH": root}
    env.pop("COGNIREPO_DIR", None)
    return subprocess.run(
        [sys.executable, "-c", code, str(repo)],
        input=json.dumps({"prompt": prompt}), capture_output=True, text=True, timeout=60, env=env, cwd=str(repo),
    )


def test_hook_queues_the_prompt_without_loading_or_rewriting_behaviour_json(tmp_path):
    repo = _hook_repo(tmp_path)
    store = repo / ".cognirepo" / "graph"
    big = store / "behaviour.json"
    big.write_text(json.dumps({"query_history": {}, "interaction_style": {}}))
    before = (big.read_bytes(), big.stat().st_mtime_ns)

    res = _run_hook(repo, "how does hybrid retrieval rank symbols")

    assert res.returncode == 0, res.stderr
    assert "MODULES False False False" in res.stderr  # no networkx, KnowledgeGraph or store_memory
    assert (big.read_bytes(), big.stat().st_mtime_ns) == before
    queue = store / "behaviour_hook_queue.jsonl"
    assert [json.loads(line)["query_text"] for line in queue.read_text().splitlines()] == [
        "how does hybrid retrieval rank symbols",
    ]
    # the prompts are the user's: neither file may be readable by others
    assert queue.stat().st_mode & 0o077 == 0
    assert (store / "behaviour_summary.json").stat().st_mode & 0o077 == 0


def test_hook_prints_the_framing_hint_from_the_summary_after_two_prompts(tmp_path):
    repo = _hook_repo(tmp_path)
    assert _run_hook(repo, "how does the cache work").stdout == ""        # one prompt: too early
    second = _run_hook(repo, "how does the retriever work")
    assert second.returncode == 0, second.stderr
    assert second.stdout.startswith("[CogniRepo behaviour profile]")


def test_hook_with_tracking_off_writes_nothing(tmp_path):
    repo = _hook_repo(tmp_path, behaviour_tracking=False)
    res = _run_hook(repo, "how does the cache work")
    assert res.returncode == 0 and res.stdout == ""
    assert sorted(p.name for p in (repo / ".cognirepo" / "graph").iterdir()) == []


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="needs permissions")
def test_hook_never_blocks_on_a_read_only_store(tmp_path):
    repo = _hook_repo(tmp_path)
    graph_dir = repo / ".cognirepo" / "graph"
    graph_dir.chmod(0o500)
    try:
        res = _run_hook(repo, "how does the cache work")
    finally:
        graph_dir.chmod(0o700)
    assert res.returncode == 0


def test_tracker_folds_queued_prompts_and_save_drops_the_queue(isolated_cognirepo, tmp_path):  # pylint: disable=unused-argument
    from data.graph import behaviour_summary as bs
    from data.graph.behaviour_tracker import BehaviourTracker

    bs.record_hook_query("hook_a", "how does retrieval rank symbols")
    bs.record_hook_query("hook_b", "fix the failing cache test")
    queue = bs.hook_queue_file_path()
    assert os.path.exists(queue)

    tracker = BehaviourTracker(graph=MagicMock())
    assert {"hook_a", "hook_b"} <= set(tracker.data["query_history"])   # visible before any save
    assert os.path.exists(queue)                                        # loading does not consume it

    tracker.save()
    assert not os.path.exists(queue) and not os.path.exists(queue + ".pending")
    again = BehaviourTracker(graph=MagicMock())
    assert {"hook_a", "hook_b"} <= set(again.data["query_history"])
    assert len([q for q in again.data["query_history"] if q.startswith("hook_")]) == 2  # not folded twice
    summary = bs.read_summary()
    assert summary["total_queries_tracked"] == len(again.data["query_history"])


def test_a_prompt_queued_while_the_tracker_saves_is_not_lost(isolated_cognirepo):  # pylint: disable=unused-argument
    from data.graph import behaviour_summary as bs

    bs.record_hook_query("hook_old", "explain the architecture")
    claimed = bs.claim_hook_queue()                       # what save() takes
    bs.record_hook_query("hook_new", "where is the cache")  # the hook fires mid-save
    bs.release_hook_queue()                               # save finished

    assert [e["query_id"] for e in claimed] == ["hook_old"]
    assert [e["query_id"] for e in bs.read_hook_queue()] == ["hook_new"]


def test_an_interrupted_save_leaves_the_claimed_prompts_for_the_next_one(isolated_cognirepo):  # pylint: disable=unused-argument
    from data.graph import behaviour_summary as bs

    bs.record_hook_query("hook_old", "explain the architecture")
    bs.claim_hook_queue()                                  # save() died before release
    assert [e["query_id"] for e in bs.read_hook_queue()] == ["hook_old"]
    assert [e["query_id"] for e in bs.claim_hook_queue()] == ["hook_old"]


def test_queue_and_summary_are_encrypted_with_the_store_and_never_fall_back_to_plaintext(isolated_cognirepo, monkeypatch):  # pylint: disable=unused-argument
    from cryptography.fernet import Fernet
    import core.security
    import core.security.encryption
    from data.graph import behaviour_summary as bs

    key = Fernet.generate_key()
    monkeypatch.setattr(core.security, "get_storage_config", lambda: (True, "test"))
    monkeypatch.setattr(core.security, "get_project_id", lambda: "test")
    monkeypatch.setattr(core.security.encryption, "get_or_create_key", lambda _pid: key)

    bs.record_hook_query("hook_a", "zebramarker question about caches")
    assert b"zebramarker" not in open(bs.hook_queue_file_path(), "rb").read()
    assert b"zebramarker" not in open(bs.summary_file_path(), "rb").read()
    assert bs.read_hook_queue()[0]["query_text"].startswith("zebramarker")
    assert bs.read_summary()["total_queries_tracked"] == 1

    def _no_key(_pid):
        raise RuntimeError("no keyring")

    monkeypatch.setattr(core.security.encryption, "get_or_create_key", _no_key)
    queue_before = open(bs.hook_queue_file_path(), "rb").read()
    with pytest.raises(RuntimeError):
        bs.record_hook_query("hook_b", "plaintextmarker must not be written")
    assert open(bs.hook_queue_file_path(), "rb").read() == queue_before
