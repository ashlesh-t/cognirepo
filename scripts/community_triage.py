#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
scripts/community_triage.py — welcome / claim replies for issues and PRs.

Three entry points. The first two are driven by a GitHub Actions event payload:

    community_triage.py claim   # issue_comment  -> .github/workflows/issue-claim.yml
    community_triage.py pr      # pull_request_target -> .github/workflows/pr-welcome.yml
    community_triage.py expire  # daily schedule -> .github/workflows/claim-expiry.yml (no payload)

Safety properties (do not weaken):
  * Never checks out, imports or executes anything from a PR. It only reads the event
    payload and the GitHub REST API, and only posts comments / assigns issues.
  * Untrusted text (comment bodies, PR bodies) is read from the event JSON file, never
    interpolated into a shell command.
  * Every reply carries a hidden marker. Only markers in BOT comments are trusted.
  * One reply per person per issue. The single exception: someone told "taken" who
    claims again once the issue is free is assigned and welcomed.
  * Replies are delayed by a random 0..TRIAGE_MAX_DELAY_SECONDS so they do not land at
    bot speed, and the state is re-read AFTER the delay so a maintainer reply or a
    competing claim made in the meantime is respected.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import random
import re
import subprocess
import sys
import time

BOT_SIGNATURE = "<sub>Automated reply from the CogniRepo bot. A maintainer will follow up personally.</sub>"
DISCORD_URL = "https://discord.com/channels/1488386981917360289/1488387271190380636"
REVIEW_TARGET_BRANCH = "development"
# Issues carrying one of these labels are not open for claiming.
NOT_CLAIMABLE_LABELS = frozenset({"epic", "wontfix", "invalid", "duplicate", "question"})
DEFAULT_MAX_DELAY_SECONDS = 300
# An unanswered claim older than this no longer blocks a newer one.
CLAIM_HOLD_DAYS = 14
# A second claim by the same person within this window belongs to the run already waiting.
SAME_USER_WINDOW_MINUTES = 10
# A bot-made assignment with no open PR linking to the issue lapses after this many days.
CLAIM_EXPIRY_DAYS = 7

# ── Claim detection ──────────────────────────────────────────────────────────

# A claim must be `/claim` or a first-person request to take THIS issue. A missed claim costs one
# manual reply; a wrong one assigns somebody who never asked, so these are deliberately strict.
_SLASH_CLAIM_RE = re.compile(r"^\s*/claim\b", re.IGNORECASE | re.MULTILINE)
# What is being claimed, which must end the phrase: "fix this?" yes, "fix this by doing X" no.
_OBJECT = (r"(?:(?:this|it|the)(?: (?:issue|one|bug|task|feature))?(?: up)?(?: for you)?)"
           r"(?=\s*(?:[^\w\s]|$)|\s+(?:please|pls|if|then)\b|\s+and (?:raise|open|submit|send))")
_VERB = r"(?:work on|take up|take on|take|pick up|pick|tackle|fix|solve|try|handle|contribute to)"
_CLAIM_PATTERNS = [
    rf"\b(?:can|could|may) i (?:please |also )?{_VERB} {_OBJECT}",
    rf"\bi(?:'d| would)? (?:really )?(?:like|love|want) to {_VERB} {_OBJECT}",
    rf"\bi(?:'ll| will| can| could) {_VERB} {_OBJECT}",
    rf"\bi(?:'m| am) (?:working on|taking|picking up) {_OBJECT}",
    rf"\bi(?:'m| am) interested in (?:working on|taking|fixing) {_OBJECT}",
    rf"\blet me {_VERB} {_OBJECT}",
    r"^\W*claiming (?:this|it)\b",
    r"\bassign (?:me\b|(?:this|it|this issue|the issue) to me\b)",
    r"\b(?:can|could|may) i (?:please )?be assigned(?: (?:to )?(?:this|it|the)(?: (?:issue|one))?)?(?=\s*(?:[^\w\s]|$))",
]
_CLAIM_RE = re.compile("|".join(f"(?:{p})" for p in _CLAIM_PATTERNS), re.IGNORECASE)
_WITHDRAW_RE = re.compile(r"\b(?:unassign|no longer|stop working)\b", re.IGNORECASE)
_NEGATION_RE = re.compile(r"\b(?:not|never|cannot)\b|n't\b", re.IGNORECASE)
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_CODE_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_CLOSING_RE = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b\s*:?\s+([\w.-]+/[\w.-]+)?#(\d+)", re.IGNORECASE)


def _strip_quotes_and_code(text: str) -> str:
    text = _CODE_FENCE_RE.sub(" ", text or "")
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith(">"))


def is_claim(text: str) -> bool:
    """True when the comment reads as 'I want to work on this issue'. Biased to precision."""
    body = _strip_quotes_and_code(text).replace("’", "'")
    if _WITHDRAW_RE.search(body):
        return False
    if _SLASH_CLAIM_RE.search(body):
        return True
    for sentence in _SENTENCE_RE.split(body):
        # "If not, can I take it?" is a claim, so that phrase is not a negation.
        sentence = re.sub(r"\bif not\b,?", " ", sentence, flags=re.IGNORECASE)
        # Only a negation BEFORE the request cancels it ("I'll take this: the not-found hint").
        if any(not _NEGATION_RE.search(sentence[:m.start()]) for m in _CLAIM_RE.finditer(sentence)):
            return True
    return False


def closing_refs(body: str, repo: str = "") -> list[int]:
    """Issue numbers in 'Fixes #N' / 'Closes #N' / 'Resolves #N' (order kept, de-duped).

    `owner/name#N` counts only when it names `repo`: another project's issue is not ours.
    """
    seen: list[int] = []
    for m in _CLOSING_RE.finditer(_strip_quotes_and_code(body)):
        if m.group(1) and m.group(1).lower() != repo.lower():
            continue
        n = int(m.group(2))
        if n not in seen:
            seen.append(n)
    return seen


# ── Reply templates ──────────────────────────────────────────────────────────

def _links(repo: str) -> dict[str, str]:
    base = f"https://github.com/{repo}"
    return {
        "contributing": f"{base}/blob/{REVIEW_TARGET_BRANCH}/CONTRIBUTING.md",
        "devguide": f"{base}/blob/{REVIEW_TARGET_BRANCH}/docs/DEVELOPER_GUIDE.md",
        "label_url": f"{base}/labels/good%20first%20issue",
        "discord": DISCORD_URL,
    }


CLAIM_ACCEPTED = """Thanks for taking this up, @{user}! 🎉 {assign_line}

A few pointers to get started:
- Please read [CONTRIBUTING.md]({contributing}). Open your PR against the **`{branch}`** branch, not `main`.
- The [DEVELOPER_GUIDE]({devguide}) has recipes for adding languages, MCP tools and CLI commands.
- Run `pytest tests/` and `cognirepo doctor` before opening the PR.
- Add `Fixes #{n}` to the PR description so it links back here.
- **When you start working, open a draft PR** (with `Fixes #{n}`). It shows the work is under way and keeps the issue yours; an assignment with no open PR is released after {days} days so someone else can pick it up. Need longer? Just say so here.

If anything is unclear, ask here or on [Discord]({discord}). No question is too small. Welcome to CogniRepo! 🙌

""" + BOT_SIGNATURE

CLAIM_DECLINED_ASSIGNED = """Thanks for your interest, @{user}! This issue is already being worked on by @{assignee}, so I can't assign it to you right now.

There are other open [`good first issue`]({label_url}) items that might suit you.

""" + BOT_SIGNATURE

CLAIM_DECLINED_PR = """Thanks, @{user}! There's already an open PR for this: #{pr}. Have a look at [`good first issue`]({label_url}) for other tasks, or review that PR if you'd like to help.

""" + BOT_SIGNATURE

CLAIM_EXPIRED = """@{user}, this issue has had no linked PR for {days} days, so I've unassigned it and put it back up for grabs. No hard feelings!

If you're still on it, comment `/claim` again, and please open a draft PR with `Fixes #{n}` as soon as you start so it stays yours.

""" + BOT_SIGNATURE

PR_THANKS = """Thanks for the PR, @{user}! 🙏 I'll review it carefully and update the status here.

I review every PR manually and give the final verdict here.
{extra}
""" + BOT_SIGNATURE

PR_NO_ISSUE_EXTRA = (
    "\nI couldn't find a linked issue. If this fixes one, please add `Fixes #N` to the description. "
    "Otherwise, a short note on the motivation helps me review it.\n")

PR_WRONG_BASE_EXTRA = (
    "\n⚠️ This PR targets `{base}`. Please retarget it to `{branch}` (Edit → base branch).\n")

ISSUE_PR_OPENED = """@{user} has opened #{pr} for this issue. I'll review it and close this issue once the PR is merged.{note} Please hold off on starting separate work on it in the meantime.

""" + BOT_SIGNATURE


def marker(kind: str, key: object) -> str:
    return f"<!-- cognirepo-triage:{kind}:{key} -->"


# ── GitHub access (thin wrapper, monkeypatched in tests) ─────────────────────

def gh_api(args: list[str], payload: dict | None = None) -> object:
    """Call `gh api` and return parsed JSON ('' -> None). Raises RuntimeError on failure."""
    cmd = ["gh", "api", *args]
    stdin = None
    if payload is not None:
        cmd += ["--input", "-"]
        stdin = json.dumps(payload)
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"gh api {' '.join(args)} failed: {proc.stderr.strip()[:300]}")
    return json.loads(proc.stdout) if proc.stdout.strip() else None


def _pause(max_seconds: int) -> None:
    time.sleep(random.uniform(0, max(0, max_seconds)))


def _list_comments(repo: str, number: int) -> list[dict]:
    out = gh_api([f"repos/{repo}/issues/{number}/comments", "--paginate", "--slurp"])
    flat: list[dict] = []
    for page in out or []:
        flat.extend(page if isinstance(page, list) else [page])
    return flat


def _post_comment(repo: str, number: int, body: str) -> None:
    gh_api([f"repos/{repo}/issues/{number}/comments", "-X", "POST"], {"body": body})


def _already_posted(comments: list[dict], mark: str) -> bool:
    # Only the bot's own comments count, so nobody can silence it by pasting a marker.
    return any(mark in (c.get("body") or "") for c in comments if _is_bot(c.get("user") or {}))


def _parse_time(stamp: str) -> dt.datetime:
    return dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def _is_bot(user: dict) -> bool:
    return (user or {}).get("type") == "Bot" or str((user or {}).get("login", "")).endswith("[bot]")


# ── Claim flow ───────────────────────────────────────────────────────────────

def decide_claim(commenter: str, assignees: list[str], open_pr: int | None,
                 winner: str | None, maintainer_replied: bool) -> tuple[str, dict]:
    """Pure decision for one claim comment. Returns (action, details).

    action: quiet | accept | declined_assigned | declined_pr
    """
    if maintainer_replied or commenter in assignees:
        return "quiet", {}
    if assignees:
        return "declined_assigned", {"assignee": assignees[0]}
    if open_pr is not None:
        return "declined_pr", {"pr": open_pr}
    if winner and winner != commenter:
        # An earlier claimant wins; their own run performs the assignment.
        return "declined_assigned", {"assignee": winner}
    return "accept", {}


def _open_pr_for_issue(repo: str, number: int) -> int | None:
    prs = gh_api(["repos/" + repo + "/pulls?state=open&per_page=100"]) or []
    for pr in prs:
        if number in closing_refs(pr.get("body") or "", repo):
            return int(pr["number"])
    return None


# Claim reply kinds: accepted (assigned), pending (welcomed, assignment failed), declined.
def _replies_to(comments: list[dict], login: str) -> set[str]:
    return {kind for kind in ("accepted", "pending", "declined")
            if _already_posted(comments, marker(f"claim-{kind}", login))}


def _find_winner(comments: list[dict], comment: dict) -> str:
    """Who gets the issue: an earlier, still-unanswered recent claim, else this commenter."""
    commenter = comment["user"]["login"]
    mine = (comment["created_at"], comment["id"])
    oldest = _parse_time(comment["created_at"]) - dt.timedelta(days=CLAIM_HOLD_DAYS)
    for c in sorted(comments, key=lambda c: (c["created_at"], c["id"])):
        login = (c.get("user") or {}).get("login", "")
        if ((c["created_at"], c["id"]) < mine and login != commenter and not _is_bot(c.get("user") or {})
                and c.get("author_association") != "OWNER" and _parse_time(c["created_at"]) >= oldest
                and is_claim(c.get("body") or "") and not _replies_to(comments, login)):
            return login
    return commenter


def _handled_by_earlier_run(comments: list[dict], comment: dict) -> bool:
    """True when the same person claimed moments ago and that run has not replied yet."""
    start = _parse_time(comment["created_at"]) - dt.timedelta(minutes=SAME_USER_WINDOW_MINUTES)
    return any(
        (c.get("user") or {}).get("login") == comment["user"]["login"]
        and (c["created_at"], c["id"]) < (comment["created_at"], comment["id"])
        and _parse_time(c["created_at"]) >= start and is_claim(c.get("body") or "")
        for c in comments)


def run_claim(event: dict, repo: str, max_delay: int) -> str:
    issue, comment = event.get("issue") or {}, event.get("comment") or {}
    commenter = (comment.get("user") or {}).get("login", "")
    if (event.get("action") != "created" or "pull_request" in issue or issue.get("state") != "open"
            or _is_bot(comment.get("user") or {}) or comment.get("author_association") == "OWNER"):
        return "skip: not an eligible comment"
    if NOT_CLAIMABLE_LABELS & {lb.get("name") for lb in issue.get("labels") or []}:
        return "skip: issue not claimable"
    if not is_claim(comment.get("body") or ""):
        return "skip: not a claim"

    number = int(issue["number"])
    _pause(max_delay)

    # Re-read everything after the delay.
    fresh = gh_api([f"repos/{repo}/issues/{number}"]) or {}
    if fresh.get("state") != "open":
        return "skip: issue closed meanwhile"
    comments = _list_comments(repo, number)
    replied = _replies_to(comments, commenter)
    if replied & {"accepted", "pending"}:
        return "skip: already replied"
    if not replied and _handled_by_earlier_run(comments, comment):
        return "skip: earlier claim being handled"

    assignees = [a["login"] for a in fresh.get("assignees") or []]
    claimed_at = comment["created_at"]
    maintainer_replied = any(
        c.get("author_association") == "OWNER" and not _is_bot(c.get("user") or {})
        and c.get("created_at", "") > claimed_at for c in comments)
    # Someone welcomed but not yet assigned (assignment failed) still holds the issue.
    holder = next((login for login in (c["user"]["login"] for c in comments)
                   if "pending" in _replies_to(comments, login)), None)
    winner = holder or _find_winner(comments, comment)

    action, d = decide_claim(commenter, assignees, _open_pr_for_issue(repo, number), winner, maintainer_replied)
    if "declined" in replied and action != "accept":
        return "skip: already replied"
    links = _links(repo)
    if action == "quiet":
        return "quiet: maintainer replied or already assigned"
    kind = "declined"
    if action == "declined_assigned":
        body = CLAIM_DECLINED_ASSIGNED.format(user=commenter, assignee=d["assignee"], **links)
    elif action == "declined_pr":
        body = CLAIM_DECLINED_PR.format(user=commenter, pr=d["pr"], **links)
    else:
        try:
            res = gh_api([f"repos/{repo}/issues/{number}/assignees", "-X", "POST"], {"assignees": [commenter]}) or {}
            ok = commenter in [a["login"] for a in res.get("assignees") or []]
        except RuntimeError:
            ok = False
        kind = "accepted" if ok else "pending"
        assign_line = (f"I've assigned #{number} to you." if ok
                       else f"#{number} is yours. I'll assign it to you shortly.")
        body = CLAIM_ACCEPTED.format(user=commenter, n=number, assign_line=assign_line,
                                     branch=REVIEW_TARGET_BRANCH, days=CLAIM_EXPIRY_DAYS, **links)
    _post_comment(repo, number, f"{marker('claim-' + kind, commenter)}\n{body}")
    return f"posted: {action}"


# ── Expiry flow ──────────────────────────────────────────────────────────────

def _assigned_by_bot_at(repo: str, number: int, login: str) -> dt.datetime | None:
    """When the bot last assigned `login`; None if the latest assignment was made by a person."""
    events = gh_api([f"repos/{repo}/issues/{number}/events", "--paginate", "--slurp"]) or []
    flat = [e for page in events for e in (page if isinstance(page, list) else [page])]
    mine = [e for e in flat if e.get("event") == "assigned" and (e.get("assignee") or {}).get("login") == login]
    if not mine:
        return None
    last = max(mine, key=lambda e: e["created_at"])
    return _parse_time(last["created_at"]) if _is_bot(last.get("actor") or {}) else None


def run_expire(repo: str, now: dt.datetime | None = None) -> list[str]:
    """Release bot-made assignments that have no open PR after CLAIM_EXPIRY_DAYS.

    Assignments a maintainer made by hand (an epic you own, a PR in review) are left alone, as are
    issues that are not claimable. The notice carries a marker, so a re-claim that lapses again
    gets one notice per assignment.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    cutoff = now - dt.timedelta(days=CLAIM_EXPIRY_DAYS)
    out: list[str] = []
    pages = gh_api([f"repos/{repo}/issues?state=open&per_page=100", "--paginate", "--slurp"]) or []
    issues = [i for page in pages for i in (page if isinstance(page, list) else [page])]
    for issue in issues:
        number = int(issue["number"])
        assignees = [a["login"] for a in issue.get("assignees") or []]
        if "pull_request" in issue or not assignees:
            continue
        if NOT_CLAIMABLE_LABELS & {lb.get("name") for lb in issue.get("labels") or []}:
            continue
        for login in assignees:
            assigned_at = _assigned_by_bot_at(repo, number, login)
            if assigned_at is None or assigned_at > cutoff:
                continue
            if _open_pr_for_issue(repo, number) is not None:
                continue
            gh_api([f"repos/{repo}/issues/{number}/assignees", "-X", "DELETE"], {"assignees": [login]})
            if "help wanted" not in {lb.get("name") for lb in issue.get("labels") or []}:
                gh_api([f"repos/{repo}/issues/{number}/labels", "-X", "POST"], {"labels": ["help wanted"]})
            mark = marker("claim-expired", f"{login}:{assigned_at.isoformat()}")
            if not _already_posted(_list_comments(repo, number), mark):
                _post_comment(repo, number, f"{mark}\n" + CLAIM_EXPIRED.format(
                    user=login, n=number, days=CLAIM_EXPIRY_DAYS))
            out.append(f"#{number}: released {login}")
    return out


# ── PR flow ──────────────────────────────────────────────────────────────────

def run_pr(event: dict, repo: str, max_delay: int) -> str:
    pr = event.get("pull_request") or {}
    author = (pr.get("user") or {}).get("login", "")
    if (event.get("action") not in {"opened", "reopened"} or _is_bot(pr.get("user") or {})
            or pr.get("author_association") == "OWNER"):
        return "skip: not an eligible PR"

    number = int(pr["number"])
    _pause(max_delay)

    pr_comments = _list_comments(repo, number)
    pr_mark = marker("pr", number)
    if _already_posted(pr_comments, pr_mark):
        return "skip: already replied"

    base = (pr.get("base") or {}).get("ref", "")
    extra = ""
    refs = closing_refs(pr.get("body") or "", repo)
    issue_number = refs[0] if refs else None
    if issue_number is None:
        extra += PR_NO_ISSUE_EXTRA
    if base and base != REVIEW_TARGET_BRANCH:
        extra += PR_WRONG_BASE_EXTRA.format(base=base, branch=REVIEW_TARGET_BRANCH)
    _post_comment(repo, number, f"{pr_mark}\n" + PR_THANKS.format(user=author, extra=extra))

    if issue_number is None:
        return "posted: pr thanks (no issue)"
    try:
        issue = gh_api([f"repos/{repo}/issues/{issue_number}"]) or {}
        if "pull_request" in issue or issue.get("state") != "open":
            return "posted: pr thanks (linked ref is not an open issue)"
        issue_comments = _list_comments(repo, issue_number)
    except RuntimeError:
        return "posted: pr thanks (linked issue unreadable)"
    assignees = [a["login"] for a in issue.get("assignees") or []]
    author_claimed = author in assignees or any(
        (c.get("user") or {}).get("login") == author and is_claim(c.get("body") or "") for c in issue_comments)
    if author_claimed:
        return "posted: pr thanks (author had claimed)"
    issue_mark = marker("issue-pr", author)
    if _already_posted(issue_comments, issue_mark):
        return "posted: pr thanks (issue already notified)"
    note = ""
    others = [a for a in assignees if a != author]
    if others:
        note = f" (Heads-up @{others[0]}: this was assigned to you.)"
    _post_comment(repo, issue_number, f"{issue_mark}\n" + ISSUE_PR_OPENED.format(user=author, pr=number, note=note))
    return "posted: pr thanks + issue notice"


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in {"claim", "pr", "expire"}:
        print("usage: community_triage.py claim|pr|expire", file=sys.stderr)
        return 2
    if argv[1] == "expire":
        released = run_expire(os.environ["GITHUB_REPOSITORY"])
        print("\n".join(released) or "nothing to release")
        return 0
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as fh:
        event = json.load(fh)
    repo = os.environ["GITHUB_REPOSITORY"]
    max_delay = int(os.environ.get("TRIAGE_MAX_DELAY_SECONDS", DEFAULT_MAX_DELAY_SECONDS))
    result = (run_claim if argv[1] == "claim" else run_pr)(event, repo, max_delay)
    print(result)  # visible in the Actions log
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
