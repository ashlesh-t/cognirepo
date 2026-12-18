# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Logic for managing local repository organizations and projects.

Schema (orgs.json):
{
  "<org>": {
    "repos": [...],          # org-level repos (backward compat)
    "projects": {
      "<project>": {
        "description": "",
        "repos": [...],
        "created_at": "ISO8601",
        "shared_memory_path": "~/.cognirepo/projects/<org>/<project>/"
      }
    }
  }
}
"""
from __future__ import annotations

import json
import logging
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from core.config.atomic import atomic_json_dump, ensure_private_dir, PRIVATE_FILE_MODE
from core.config.lock import store_lock
from core.config.paths import get_orgs_path

logger = logging.getLogger(__name__)


def _orgs_lock_path() -> str:
    """Return the lock file path for the orgs registry."""
    return get_orgs_path() + ".lock"


@contextmanager
def _orgs_lock(timeout: float = 15.0):
    """Cross-process lock for the orgs.json registry.

    Uses the same re-entrant `store_lock` mechanism as org_graph.pkl (in
    `core/config/lock.py`), but with a separate lock file (`orgs.json.lock`).
    This ensures the org registry and org graph can be locked independently
    while sharing the same cross-process locking implementation.
    """
    with store_lock(timeout=timeout, lock_path=_orgs_lock_path()):
        yield


def _now() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def _load_orgs_raw() -> dict:
    """Load orgs.json without migration or locking. Internal use only."""
    path = get_orgs_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        logger.error("Failed to load orgs.json: %s", exc)
        return {}


def _load_orgs() -> dict:
    """Load orgs.json with migration under the registry lock.

    Ensures the one-time ID backfill cannot race with concurrent writers.
    """
    with _orgs_lock():
        data = _load_orgs_raw()
        # Backfill org_id for entries created before this field was added.
        dirty = False
        for org_data in data.values():
            if isinstance(org_data, dict) and "id" not in org_data:
                org_data["id"] = str(uuid4())
                dirty = True
        if dirty:
            try:
                atomic_json_dump(get_orgs_path(), data, indent=2, mode=PRIVATE_FILE_MODE)
            except OSError:
                pass
        return data


def _save_orgs(orgs: dict) -> None:
    """Write orgs.json. Callers must hold _orgs_lock(). This function does not lock on its own."""
    path = get_orgs_path()
    ensure_private_dir(os.path.dirname(path))
    try:
        atomic_json_dump(path, orgs, indent=2, mode=PRIVATE_FILE_MODE)
    except OSError as exc:
        logger.error("Failed to save orgs.json: %s", exc)


# ── org-level (backward compat) ───────────────────────────────────────────────

def create_org(name: str) -> bool:
    """Create a new local organization. Returns True if created, False if exists."""
    with _orgs_lock():
        orgs = _load_orgs()
        if name in orgs:
            return False
        orgs[name] = {"id": str(uuid4()), "repos": [], "projects": {}}
        _save_orgs(orgs)
        return True


def list_orgs() -> dict:
    """Return the global orgs registry."""
    return _load_orgs()


def get_org_by_id(org_id: str) -> tuple[str, dict] | None:
    """Return (org_name, org_data) for the given UUID, or None if not found."""
    for name, data in _load_orgs().items():
        if data.get("id") == org_id:
            return (name, data)
    return None


def link_repo_to_org(repo_path: str, org_name: str) -> bool:
    """Link a repository path to an organization (org-level, not project-scoped)."""
    with _orgs_lock():
        orgs = _load_orgs()
        if org_name not in orgs:
            return False
        abs_path = os.path.abspath(repo_path)
        if abs_path not in orgs[org_name].setdefault("repos", []):
            orgs[org_name]["repos"].append(abs_path)
            _save_orgs(orgs)
        return True


def unlink_repo_from_org(repo_path: str, org_name: str) -> bool:
    """Remove a repository path from an organization."""
    with _orgs_lock():
        orgs = _load_orgs()
        if org_name not in orgs:
            return False
        abs_path = os.path.abspath(repo_path)
        repos = orgs[org_name].get("repos", [])
        if abs_path in repos:
            repos.remove(abs_path)
            _save_orgs(orgs)
            return True
        return False


def delete_org(org_name: str) -> list[str]:
    """Remove an org from the registry under the lock.

    Returns the shared_memory_path values of its projects so the caller can
    delete those directories after the lock is released. Returns [] if the org
    is not found. No folders are removed while the lock is held.
    """
    with _orgs_lock():
        orgs = _load_orgs_raw()
        org_data = orgs.pop(org_name, None)
        if org_data is None:
            return []
        paths = [
            proj["shared_memory_path"]
            for proj in org_data.get("projects", {}).values()
            if proj.get("shared_memory_path")
        ]
        _save_orgs(orgs)
        return paths


def unlink_repo_from_all_orgs(abs_path: str) -> bool:
    """Remove abs_path from every org and project repos list under the lock.

    Returns True if anything changed (and orgs.json was saved).
    """
    abs_path = os.path.abspath(abs_path)
    with _orgs_lock():
        orgs = _load_orgs_raw()
        changed = False
        for org_data in orgs.values():
            repos = org_data.get("repos", [])
            if abs_path in repos:
                repos.remove(abs_path)
                changed = True
            for proj in org_data.get("projects", {}).values():
                proj_repos = proj.get("repos", [])
                if abs_path in proj_repos:
                    proj_repos.remove(abs_path)
                    changed = True
        if changed:
            _save_orgs(orgs)
        return changed


def get_repo_org(repo_path: str) -> str | None:
    """Find which org a repository belongs to (org-level or via project)."""
    abs_path = os.path.abspath(repo_path)
    orgs = _load_orgs()
    for org_name, data in orgs.items():
        if abs_path in data.get("repos", []):
            return org_name
        for proj in data.get("projects", {}).values():
            if abs_path in proj.get("repos", []):
                return org_name
    return None


# ── project-level ─────────────────────────────────────────────────────────────

def create_project(org_name: str, project_name: str, description: str = "") -> bool:
    """Create a project within an org. Creates org if absent. Returns True on success."""
    with _orgs_lock():
        orgs = _load_orgs()
        if org_name not in orgs:
            orgs[org_name] = {"repos": [], "projects": {}}
        projects = orgs[org_name].setdefault("projects", {})
        if project_name in projects:
            return False
        shared = str(
            Path.home() / ".cognirepo" / "projects" / org_name / project_name
        )
        projects[project_name] = {
            "description": description,
            "repos": [],
            "created_at": _now(),
            "shared_memory_path": shared,
        }
        _save_orgs(orgs)
        return True


def list_projects(org_name: str) -> dict[str, dict]:
    """Return {project_name: project_dict} for org_name. Empty dict if org absent."""
    orgs = _load_orgs()
    return orgs.get(org_name, {}).get("projects", {})


def link_repo_to_project(repo_path: str, org_name: str, project_name: str) -> bool:
    """Link repo to a project. Project must exist. Returns True on success."""
    with _orgs_lock():
        orgs = _load_orgs()
        projects = orgs.get(org_name, {}).get("projects", {})
        if project_name not in projects:
            return False
        abs_path = os.path.abspath(repo_path)
        repos = projects[project_name].setdefault("repos", [])
        if abs_path not in repos:
            repos.append(abs_path)
            _save_orgs(orgs)
        return True


def unlink_repo_from_project(repo_path: str, org_name: str, project_name: str) -> bool:
    """Remove repo from a project. Returns True if removed."""
    with _orgs_lock():
        orgs = _load_orgs()
        projects = orgs.get(org_name, {}).get("projects", {})
        if project_name not in projects:
            return False
        abs_path = os.path.abspath(repo_path)
        repos = projects[project_name].get("repos", [])
        if abs_path in repos:
            repos.remove(abs_path)
            _save_orgs(orgs)
            return True
        return False


def delete_project(
    project_name: str, org_name: str | None = None
) -> tuple[str | None, list[str]]:
    """Remove a project from the registry under the lock.

    When ``org_name`` is given, only that org is checked. This keeps a delete
    scoped to the org shown in the confirmation prompt: if the project vanishes
    (or the same name appears in another org) while the user is confirming, the
    other org is never touched.

    Without ``org_name``, the first match wins, preserving the old behaviour for
    callers that have not resolved an org first.

    Returns (org_name, [shared_memory_path]) or (None, []) if not found. No
    folders are removed while the lock is held.
    """
    with _orgs_lock():
        orgs = _load_orgs_raw()
        names = [org_name] if org_name is not None else list(orgs)
        for name in names:
            projects = orgs.get(name, {}).get("projects", {})
            if project_name in projects:
                proj = projects.pop(project_name)
                _save_orgs(orgs)
                smp = proj.get("shared_memory_path")
                return name, [smp] if smp else []
        return None, []


def get_repo_project(repo_path: str) -> tuple[str, str] | None:
    """Return (org_name, project_name) if repo is linked to a project, else None."""
    abs_path = os.path.abspath(repo_path)
    orgs = _load_orgs()
    for org_name, data in orgs.items():
        for proj_name, proj in data.get("projects", {}).items():
            if abs_path in proj.get("repos", []):
                return (org_name, proj_name)
    return None


def get_project_repos(org_name: str, project_name: str) -> list[str]:
    """Return list of existing repo paths in a project (filters out missing dirs)."""
    raw = (
        _load_orgs()
        .get(org_name, {})
        .get("projects", {})
        .get(project_name, {})
        .get("repos", [])
    )
    return [r for r in raw if os.path.isdir(r)]


def purge_stale_repos(org_name: str) -> list[str]:
    """
    Remove non-existent repo paths from org-level and project-level lists.
    Returns the list of paths removed. Saves orgs.json only if anything changed.
    """
    with _orgs_lock():
        orgs = _load_orgs()
        if org_name not in orgs:
            return []
        removed: list[str] = []
        org_data = orgs[org_name]
        live = [r for r in org_data.get("repos", []) if os.path.isdir(r)]
        removed.extend(r for r in org_data.get("repos", []) if r not in live)
        org_data["repos"] = live
        for proj in org_data.get("projects", {}).values():
            live_p = [r for r in proj.get("repos", []) if os.path.isdir(r)]
            removed.extend(r for r in proj.get("repos", []) if r not in live_p)
            proj["repos"] = live_p
        if removed:
            _save_orgs(orgs)
        return removed


def get_shared_memory_path(org_name: str, project_name: str) -> Path:
    """Return the shared memory directory path for a project."""
    orgs = _load_orgs()
    stored = (
        orgs.get(org_name, {})
        .get("projects", {})
        .get(project_name, {})
        .get("shared_memory_path")
    )
    if stored:
        return Path(stored).expanduser()
    return Path.home() / ".cognirepo" / "projects" / org_name / project_name
