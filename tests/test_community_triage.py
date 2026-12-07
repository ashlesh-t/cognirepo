# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""tests/test_community_triage.py — claim detection, decisions and both flows (fake GitHub)."""
import importlib.util
import pathlib

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "community_triage", pathlib.Path(__file__).resolve().parents[1] / "scripts" / "community_triage.py")
ct = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ct)

REPO = "o/r"


@pytest.mark.parametrize("text", [
    "/claim", "Hi, can I work on this?", "I'd like to take this up", "Please assign this to me",
    "I will work on this", "I'm working on it", "Could I be assigned?", "let me try this",
    "> quoted\n/claim",
])
def test_is_claim_positive(text):
    assert ct.is_claim(text)


@pytest.mark.parametrize("text", [
    "", "thanks!", "This fails on python 3.12", "> can I work on this?",
    "```\ncan I work on this\n```", "I'm not going to work on this after all", "please unassign me",
    "the CI is working on my machine", "Can't take this, sorry",
])
def test_is_claim_negative(text):
    assert not ct.is_claim(text)


@pytest.mark.parametrize("text", [
    "Can I work on this issue please", "Could I take this one?", "I would like to work on this. Could you assign it to me?",
    "Is anyone working on this? If not, I'd like to take it.", "If nobody has it, can I pick this up?",
    "I can't reproduce it on Mac. Can I work on this?", "I’d love to work on this 🙂",
    "I will fix this and open a PR", "assign me", "Claiming this. The fix wants to be one helper.",
    "I'll take this \u2014 the not-found line gets the hint.", "I'm interested in working on this issue.",
])
def test_is_claim_more_positive(text):
    assert ct.is_claim(text)


@pytest.mark.parametrize("text", [
    "Is anyone working on this?", "Is anyone still working on it?", "Are you working on this?",
    "I'm not working on this anymore", "Can I get more details?", "Can I get more details about this?",
    "Could I have an example of the output?", "May I try to understand why this happens?",
    "Can I fix this by setting the env var?", "Can I take a different approach here?",
    "I will try it on my machine and report back", "Please assign this to @someone",
    "You could assign this label instead", "I don't think I can take this",
    "I was working on this last year", "Can I ask a question?",
])
def test_is_claim_never_assigns_on_questions(text):
    assert not ct.is_claim(text)


def test_closing_refs():
    assert ct.closing_refs("Fixes #12 and closes #7, also resolves o/r#12", "o/r") == [12, 7]
    assert ct.closing_refs("Fixes O/R#4", "o/r") == [4]
    assert ct.closing_refs("Fixes someorg/somelib#3", "o/r") == []
    assert ct.closing_refs("related to #5") == []
    assert ct.closing_refs("> fixes #9") == []


def test_decide_claim():
    d = ct.decide_claim
    assert d("a", [], None, "a", False)[0] == "accept"
    assert d("a", [], None, None, False)[0] == "accept"
    assert d("b", [], None, "a", False) == ("declined_assigned", {"assignee": "a"})
    assert d("b", ["a"], None, "a", False) == ("declined_assigned", {"assignee": "a"})
    assert d("b", [], 5, "b", False) == ("declined_pr", {"pr": 5})
    assert d("a", ["a"], None, "a", False)[0] == "quiet"
    assert d("a", [], None, "a", True)[0] == "quiet"


class FakeGitHub:
    """Records writes; serves canned reads keyed by endpoint substring."""

    def __init__(self, issue, comments, pulls=None, extra_issues=None):
        self.issue, self.comments, self.pulls = issue, comments, pulls or []
        self.extra_issues = extra_issues or {}
        self.posted, self.assigned = [], []

    def __call__(self, args, payload=None):
        ep = args[0]
        if ep.endswith("/comments") and payload is not None:
            self.posted.append((int(ep.split("/")[-2]), payload["body"]))
            return None
        if ep.endswith("/assignees"):
            self.assigned.append(payload["assignees"][0])
            return {"assignees": [{"login": payload["assignees"][0]}]}
        if "--paginate" in args:
            return [self.comments]
        if "/pulls" in ep:
            return self.pulls
        n = int(ep.rsplit("/", 1)[-1])
        return self.extra_issues.get(n, self.issue)


def _comment(cid, login, body, at, assoc="NONE"):
    return {"id": cid, "user": {"login": login, "type": "User"}, "body": body,
            "created_at": at, "author_association": assoc}


def _bot_reply(kind, login, cid=99, at="2026-12-07T10:03:00Z"):
    reply = _comment(cid, "github-actions[bot]", f"<!-- cognirepo-triage:claim-{kind}:{login} -->", at)
    reply["user"]["type"] = "Bot"
    return reply


def _claim_event(login="alice", body="/claim", cid=10, at="2026-12-07T10:00:00Z"):
    return {"action": "created",
            "issue": {"number": 3, "state": "open", "labels": []},
            "comment": _comment(cid, login, body, at)}


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(ct, "_pause", lambda _s: None)


def _install(monkeypatch, gh):
    monkeypatch.setattr(ct, "gh_api", gh)
    return gh


def test_claim_accepted_assigns_and_welcomes(monkeypatch):
    ev = _claim_event()
    gh = _install(monkeypatch, FakeGitHub({"state": "open", "assignees": []}, [ev["comment"]]))
    assert ct.run_claim(ev, REPO, 0) == "posted: accept"
    assert gh.assigned == ["alice"]
    body = gh.posted[0][1]
    assert "@alice" in body and "`development`" in body and "Fixes #3" in body
    assert "cognirepo-triage:claim-accepted:alice" in body


def test_claim_declined_when_assigned(monkeypatch):
    ev = _claim_event(login="bob", cid=11, at="2026-12-07T10:01:00Z")
    gh = _install(monkeypatch, FakeGitHub({"state": "open", "assignees": [{"login": "alice"}]}, [ev["comment"]]))
    assert ct.run_claim(ev, REPO, 0) == "posted: declined_assigned"
    assert not gh.assigned and "@alice" in gh.posted[0][1]


def test_race_earliest_claim_wins(monkeypatch):
    first = _comment(10, "alice", "/claim", "2026-12-07T10:00:00Z")
    second = _comment(11, "bob", "/claim", "2026-12-07T10:00:30Z")
    ev = {"action": "created", "issue": {"number": 3, "state": "open", "labels": []}, "comment": second}
    gh = _install(monkeypatch, FakeGitHub({"state": "open", "assignees": []}, [first, second]))
    assert ct.run_claim(ev, REPO, 0) == "posted: declined_assigned"
    assert "@alice" in gh.posted[0][1] and not gh.assigned


def test_declined_when_open_pr_exists(monkeypatch):
    ev = _claim_event()
    gh = _install(monkeypatch, FakeGitHub({"state": "open", "assignees": []}, [ev["comment"]],
                                          pulls=[{"number": 40, "body": "Fixes #3"}]))
    assert ct.run_claim(ev, REPO, 0) == "posted: declined_pr"
    assert "#40" in gh.posted[0][1]


def test_maintainer_reply_during_delay_keeps_bot_quiet(monkeypatch):
    ev = _claim_event()
    owner = _comment(12, "me", "I'll take it from here", "2026-12-07T10:02:00Z", assoc="OWNER")
    gh = _install(monkeypatch, FakeGitHub({"state": "open", "assignees": []}, [ev["comment"], owner]))
    assert ct.run_claim(ev, REPO, 0).startswith("quiet")
    assert not gh.posted and not gh.assigned


def test_no_double_post_and_skips(monkeypatch):
    ev = _claim_event()
    done = _bot_reply("accepted", "alice")
    gh = _install(monkeypatch, FakeGitHub({"state": "open", "assignees": []}, [ev["comment"], done]))
    assert ct.run_claim(ev, REPO, 0) == "skip: already replied" and not gh.posted
    ev["issue"]["labels"] = [{"name": "epic"}]
    assert ct.run_claim(ev, REPO, 0) == "skip: issue not claimable"
    ev["issue"]["labels"] = []
    ev["comment"]["body"] = "this is broken"
    assert ct.run_claim(ev, REPO, 0) == "skip: not a claim"
    ev["issue"]["pull_request"] = {}
    assert ct.run_claim(ev, REPO, 0) == "skip: not an eligible comment"


def _pr_event(author="alice", body="Fixes #3", base="development"):
    return {"action": "opened", "pull_request": {
        "number": 50, "body": body, "user": {"login": author, "type": "User"},
        "author_association": "NONE", "base": {"ref": base}}}


def test_pr_by_claimant(monkeypatch):
    issue = {"state": "open", "assignees": [{"login": "alice"}]}
    gh = _install(monkeypatch, FakeGitHub(issue, []))
    assert ct.run_pr(_pr_event(), REPO, 0) == "posted: pr thanks (author had claimed)"
    assert len(gh.posted) == 1 and gh.posted[0][0] == 50 and "manually" in gh.posted[0][1]


def test_pr_without_claim_notifies_issue(monkeypatch):
    issue = {"state": "open", "assignees": [{"login": "carol"}]}
    gh = _install(monkeypatch, FakeGitHub(issue, []))
    assert ct.run_pr(_pr_event(), REPO, 0) == "posted: pr thanks + issue notice"
    assert [n for n, _ in gh.posted] == [50, 3]
    assert "#50" in gh.posted[1][1] and "@carol" in gh.posted[1][1]


def test_pr_no_issue_and_wrong_base(monkeypatch):
    gh = _install(monkeypatch, FakeGitHub({"state": "open", "assignees": []}, []))
    assert ct.run_pr(_pr_event(body="misc", base="main"), REPO, 0) == "posted: pr thanks (no issue)"
    text = gh.posted[0][1]
    assert "couldn't find a linked issue" in text and "targets `main`" in text


def test_pr_skips_maintainer_and_bots(monkeypatch):
    gh = _install(monkeypatch, FakeGitHub({}, []))
    ev = _pr_event()
    ev["pull_request"]["author_association"] = "OWNER"
    assert ct.run_pr(ev, REPO, 0).startswith("skip") and not gh.posted
    ev = _pr_event(author="dependabot[bot]")
    assert ct.run_pr(ev, REPO, 0).startswith("skip")


def _run_with(monkeypatch, ev, comments, assignees=()):
    issue = {"state": "open", "assignees": [{"login": a} for a in assignees]}
    gh = _install(monkeypatch, FakeGitHub(issue, comments))
    return ct.run_claim(ev, REPO, 0), gh


def test_one_reply_per_person(monkeypatch):
    ev = _claim_event(login="bob", cid=20, at="2026-12-07T12:00:00Z")
    result, gh = _run_with(monkeypatch, ev, [_bot_reply("declined", "bob"), ev["comment"]], assignees=["alice"])
    assert result == "skip: already replied" and not gh.posted


def test_declined_person_is_assigned_once_issue_is_free(monkeypatch):
    old = _comment(10, "alice", "/claim", "2026-12-01T10:00:00Z")
    ev = _claim_event(login="bob", cid=20, at="2026-12-07T12:00:00Z")
    comments = [old, _bot_reply("accepted", "alice"), _bot_reply("declined", "bob", cid=100), ev["comment"]]
    result, gh = _run_with(monkeypatch, ev, comments)
    assert result == "posted: accept" and gh.assigned == ["bob"]


def test_pasted_marker_does_not_silence_bot(monkeypatch):
    forged = _comment(5, "mallory", "<!-- cognirepo-triage:claim-accepted:alice -->", "2026-12-07T09:00:00Z")
    ev = _claim_event()
    result, _ = _run_with(monkeypatch, ev, [forged, ev["comment"]])
    assert result == "posted: accept"


def test_double_claim_replies_once(monkeypatch):
    first = _comment(10, "alice", "/claim", "2026-12-07T10:00:00Z")
    ev = _claim_event(cid=11, at="2026-12-07T10:01:00Z")
    result, gh = _run_with(monkeypatch, ev, [first, ev["comment"]])
    assert result == "skip: earlier claim being handled" and not gh.posted


def test_stale_unanswered_claim_does_not_block(monkeypatch):
    stale = _comment(1, "ghost", "I will work on this", "2026-10-01T10:00:00Z")
    ev = _claim_event()
    result, _ = _run_with(monkeypatch, ev, [stale, ev["comment"]])
    assert result == "posted: accept"


def test_welcomed_but_unassigned_still_holds_issue(monkeypatch):
    first = _comment(10, "alice", "/claim", "2026-12-07T10:00:00Z")
    ev = _claim_event(login="bob", cid=20, at="2026-12-07T12:00:00Z")
    result, gh = _run_with(monkeypatch, ev, [first, _bot_reply("pending", "alice"), ev["comment"]])
    assert result == "posted: declined_assigned" and "@alice" in gh.posted[0][1]
