# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Claude Code UserPromptSubmit hook — records the user's query into the CogniRepo
behaviour tracker so future get_user_profile() calls include this session's
interaction patterns.

Also prints a compact framing hint to stdout so Claude receives it as
additional system context before responding.

Invoked by Claude Code as:
  python tools/behaviour_hook.py <project_dir>

Stdin: JSON with at least {"prompt": "...", "session_id": "..."} (Claude Code format)
Exit 0: hook succeeded, framing hint printed to stdout
Exit 1: non-blocking error (Claude Code continues regardless)
"""
from __future__ import annotations

import json
import os
import sys
import uuid


def _ensure_repo_on_path() -> None:
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)


def _read_hook_config(project_dir: str) -> dict | None:
    """Resolve *project_dir*'s store and return its config dict if tracking is on."""
    _ensure_repo_on_path()
    from core.config.paths import set_cognirepo_dir, get_cognirepo_dir_for_repo, get_path
    cog_dir = get_cognirepo_dir_for_repo(project_dir)
    set_cognirepo_dir(cog_dir)
    with open(get_path("config.json"), encoding="utf-8") as _f:
        cfg = json.load(_f)
    if not isinstance(cfg, dict) or not cfg.get("behaviour_tracking", False):
        return None
    return cfg


def _behaviour_bounds_from_cfg(cfg: dict) -> tuple[int, int]:
    from data.graph.behaviour_summary import MAX_QUERY_TEXT, MAX_TERMS
    beh = cfg.get("behaviour", {})
    if not isinstance(beh, dict):
        return MAX_QUERY_TEXT, MAX_TERMS
    mqt = beh.get("max_query_text")
    mt = beh.get("max_terms")
    return (
        mqt if isinstance(mqt, int) and not isinstance(mqt, bool) and mqt >= 1 else MAX_QUERY_TEXT,
        mt if isinstance(mt, int) and not isinstance(mt, bool) and mt >= 1 else MAX_TERMS,
    )


def _load_profile(project_dir: str) -> dict | None:
    """Load the compact behaviour summary without loading KnowledgeGraph or full behaviour.json."""
    try:
        cfg = _read_hook_config(project_dir)
        if cfg is None:
            return None
        from data.graph.behaviour_summary import read_summary, seed_summary_from_behaviour
        summary = read_summary()
        if summary is None:
            max_qt, max_terms = _behaviour_bounds_from_cfg(cfg)
            summary = seed_summary_from_behaviour(max_query_text=max_qt, max_terms=max_terms)
        return {
            "framing_hints": summary.get("framing_hints", "no profile yet"),
            "total_queries_tracked": int(summary.get("total_queries_tracked", 0)),
        }
    except Exception:  # pylint: disable=broad-except
        return None


def _record_query(project_dir: str, query_text: str) -> None:
    """Record query text via the lightweight summary + append-only hook queue."""
    try:
        cfg = _read_hook_config(project_dir)
        if cfg is None:
            return
        from data.graph.behaviour_summary import record_hook_query
        max_qt, max_terms = _behaviour_bounds_from_cfg(cfg)
        record_hook_query(
            query_id=f"hook_{uuid.uuid4().hex[:12]}",
            query_text=query_text,
            max_query_text=max_qt,
            max_terms=max_terms,
        )
    except Exception:  # pylint: disable=broad-except
        pass


def main() -> int:
    # Started by CogniRepo's own headless agent call: never record or answer (#88). Reads the env var directly
    # (same rule as core.config.headless.is_headless) because this script can run without `core` importable.
    if os.environ.get("COGNIREPO_HEADLESS", "").strip().lower() not in ("", "0", "false", "off", "no"):
        return 0
    project_dir = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()

    # Parse stdin — Claude Code sends JSON
    query_text = ""
    try:
        raw = sys.stdin.read()
        if raw.strip():
            data = json.loads(raw)
            # Hook format: {"prompt": "...", "session_id": "..."}
            query_text = data.get("prompt", "") or data.get("message", "") or str(data)
    except (json.JSONDecodeError, OSError):
        pass

    if not query_text:
        return 0

    # Record query to behaviour tracker (best-effort)
    _record_query(project_dir, query_text)

    # Load profile and emit framing hint as additional context
    profile = _load_profile(project_dir)
    if profile and profile.get("framing_hints") and profile["framing_hints"] != "no profile yet":
        total = profile.get("total_queries_tracked", 0)
        if total >= 2:  # emit after 2 queries — enough for early preference signals
            hint = profile["framing_hints"]
            print(
                f"[CogniRepo behaviour profile] {hint}. "
                f"Adapt responses accordingly. "
                f"If this request conflicts with the user's past pattern, "
                f"ask one short clarifying question before proceeding.",
                flush=True,
            )

    return 0


if __name__ == "__main__":
    sys.exit(main())
