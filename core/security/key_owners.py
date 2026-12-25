# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Which store owns which keychain entry, so keys left by deleted projects can be removed (#560).

With ``storage.encrypt: true`` every project keeps a Fernet key in the OS keychain under the
``cognirepo`` service, named by its ``project_id``. Nothing used to remove it, and nothing recorded
which store it belonged to, so the entries piled up. keyring has no portable way to list entries,
so :func:`note_key_use` (called by ``get_or_create_key``) records ``key id -> store dirs`` in
``<global dir>/key_owners.json`` (0600; ids and paths only, never key material).

:func:`find_orphans` reports a key as orphaned only when *every* store recorded for it is gone.
A missing path is not enough: an unplugged drive, an unmounted network share or an unreadable
parent folder also hide a store that still holds data. :func:`store_state` calls a store gone only
when the folder that should contain it can be read and it is not there; anything else is
``unreachable``, which bulk ``--delete`` never touches (#579 review).
A store that still exists keeps its key even if its ``config.json`` now names another
``project_id``: data written before that change can still need the old key. Shared keys (global
learnings, org project memory) are never offered. A key whose id is the ``project_id`` of a repo
in ``repos.json`` is kept too, which covers a project that was moved and has not been opened at
its new path yet.

Entries made before this file existed have no record. Where the keyring backend can list them
(Secret Service), :func:`find_unrecorded` names them, but they are only removed when asked for by
id: we cannot prove their store is gone.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

OWNERS_FILE = "key_owners.json"
#: Key ids shared by every repo on the machine (see ``store_crypto.encode_store``): never orphaned.
SHARED_KEY_PREFIXES = ("cognirepo-global-learnings", "cognirepo-project-memory:")
_noted: set[tuple[str, str | None]] = set()  # (key id, store) already on file in this process


def owners_path() -> str:
    from core.config.paths import get_global_dir  # pylint: disable=import-outside-toplevel
    return os.path.join(get_global_dir(), OWNERS_FILE)


def is_shared(key_id: str) -> bool:
    return key_id.startswith(SHARED_KEY_PREFIXES)


def load() -> dict[str, dict[str, Any]]:
    """``{key_id: {"stores": [...], "first_seen": ...}}``. Missing or unreadable file → ``{}``."""
    try:
        with open(owners_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    keys = data.get("keys") if isinstance(data, dict) else None
    if not isinstance(keys, dict):
        return {}
    return {k: v for k, v in keys.items() if isinstance(k, str) and isinstance(v, dict)}


def _save(keys: dict[str, dict[str, Any]]) -> None:
    from core.config.atomic import atomic_json_dump  # pylint: disable=import-outside-toplevel
    path = owners_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_json_dump(path, {"version": 1, "keys": keys}, indent=2, fsync=False, mode=0o600)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _update(change) -> None:
    # A plain FileLock, not store_lock: keys are fetched while a store lock is held (a save
    # encrypts under it), and this lock is a leaf that takes nothing else, so it cannot deadlock.
    from filelock import FileLock  # pylint: disable=import-outside-toplevel
    path = owners_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with FileLock(path + ".lock", timeout=2.0):
        keys = load()
        if change(keys):
            _save(keys)


def note_key_use(key_id: str, store_dir: str | None = None) -> None:
    """Record that ``store_dir`` (default: the active repo's store) uses ``key_id``. Never raises.

    Cheap when nothing is new: the file is only written the first time a store is seen for a key.
    """
    try:
        if is_shared(key_id):
            store = None
        elif store_dir is not None:
            store = os.path.abspath(store_dir)
        else:
            from core.config.paths import get_cognirepo_dir  # pylint: disable=import-outside-toplevel
            store = os.path.abspath(get_cognirepo_dir())
        if (key_id, store) in _noted:
            return
        known = load().get(key_id)
        if known is not None and (store is None or store in known.get("stores", [])):
            _noted.add((key_id, store))
            return

        def change(keys: dict) -> bool:
            row = keys.setdefault(key_id, {
                "stores": [],
                "first_seen": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            })
            if store is None:
                row["shared"] = True
                return True
            if store in row["stores"]:
                return False
            row["stores"].append(store)
            if _is_mount(os.path.dirname(store)):
                row.setdefault("mounts", []).append(store)
            return True

        _update(change)
        _noted.add((key_id, store))
    except Exception as exc:  # pylint: disable=broad-except
        logger.debug("key owner record skipped for %s: %s", key_id, exc)


def forget(key_id: str) -> None:
    """Drop the record of ``key_id`` (after its keychain entry was deleted)."""
    _update(lambda keys: keys.pop(key_id, None) is not None)
    for noted in [n for n in _noted if n[0] == key_id]:
        _noted.discard(noted)


def _registered_project_ids() -> set[str]:
    """``project_id`` of every repo in ``repos.json`` whose store still has a readable config."""
    from core.config import repo_registry  # pylint: disable=import-outside-toplevel
    ids: set[str] = set()
    for row in repo_registry.load():
        store = row.get("store") or os.path.join(row["path"], ".cognirepo")
        try:
            with open(os.path.join(store, "config.json"), encoding="utf-8") as fh:
                pid = json.load(fh).get("project_id")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(pid, str) and pid:
            ids.add(pid)
    return ids


def _keyring():
    from core.security.encryption import _require_deps  # pylint: disable=import-outside-toplevel
    return _require_deps()[1]


EXISTS, GONE, UNREACHABLE = "exists", "gone", "unreachable"


def _is_mount(path: str) -> bool:
    try:
        return os.path.ismount(path)
    except OSError:
        return False


def _state(row: dict, store: str) -> str:
    """:func:`store_state` with the mount point recorded for ``store``, if any."""
    mounts = row.get("mounts") or []
    return store_state(store, mount=isinstance(mounts, list) and store in mounts)


def _readable_dir(path: str) -> list[str] | None:
    """The entries of ``path``, or None when it is missing, not a folder or cannot be read."""
    try:
        return os.listdir(path)
    except OSError:
        return None


def store_state(store: str, mount: bool = False) -> str:
    """Whether a recorded store ``exists``, is certainly ``gone``, or is ``unreachable``.

    ``gone`` needs positive evidence: the folder that contains the store (the project) can be read
    and has no store in it, or the project itself is missing from a parent folder that can be read
    and is not empty. An empty parent is what an unmounted drive's mount point looks like, and a
    permission or I/O error says nothing, so both are ``unreachable``. A project moved within a
    mounted disk still looks ``gone``; it has to be opened at its new path before pruning.

    An empty project folder is ``unreachable`` too: a project that is itself a mount point
    (``sshfs host:/srv/app ~/app``) leaves exactly that behind when it is unmounted (#579 review).
    ``mount`` says the project folder was a mount point when the store was recorded; such a store
    is never ``gone``, since ejecting a drive can also remove its mount folder (``/media/<user>/USB``).
    """
    try:
        os.lstat(store)
        return EXISTS
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError:
        return UNREACHABLE
    project = os.path.dirname(os.path.abspath(store))
    entries = _readable_dir(project)
    if entries is not None:
        return GONE if entries and not mount else UNREACHABLE
    if mount:
        return UNREACHABLE
    try:
        os.lstat(project)
        return UNREACHABLE  # it exists but cannot be read
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError:
        return UNREACHABLE
    parent_entries = _readable_dir(os.path.dirname(project))
    return GONE if parent_entries else UNREACHABLE


@dataclass
class Orphan:
    key_id: str
    stores: list[str] = field(default_factory=list)
    #: True when no store exists but at least one cannot be confirmed gone (unplugged drive,
    #: unmounted share, unreadable folder). Never removed by bulk ``--delete``.
    unreachable: bool = False


def find_candidates() -> list[Orphan]:
    """Recorded keys with a keychain entry and no existing store: gone ones and unreachable ones."""
    from core.security.encryption import SERVICE_NAME  # pylint: disable=import-outside-toplevel
    keyring = _keyring()
    live_ids = _registered_project_ids()
    found: list[Orphan] = []
    for key_id, row in sorted(load().items()):
        stores = [s for s in row.get("stores", []) if isinstance(s, str)]
        if row.get("shared") or is_shared(key_id) or not stores or key_id in live_ids:
            continue
        states = [_state(row, s) for s in stores]
        if EXISTS in states:
            continue
        if keyring.get_password(SERVICE_NAME, key_id) is None:
            continue  # already removed by hand; nothing to do but drop the record
        found.append(Orphan(key_id, stores, unreachable=UNREACHABLE in states))
    return found


def find_orphans() -> list[Orphan]:
    """Recorded keys whose every store is certainly gone and that still have a keychain entry."""
    return [o for o in find_candidates() if not o.unreachable]


def refusal(key_id: str) -> str | None:
    """Why ``key_id`` must not be removed, or None when it may be (named explicitly with ``--id``).

    Shared keys, keys with a recorded store that still exists, and the ``project_id`` of a repo
    in ``repos.json`` are always kept. An id with no record may be removed: the user named it, and
    so may one whose store is only unreachable (the command warns first).
    """
    if is_shared(key_id):
        return "shared by every repo on this machine"
    if key_id in _registered_project_ids():
        return "the project_id of a repo in repos.json"
    row = load().get(key_id)
    if row and (row.get("shared") or any(_state(row, s) == EXISTS for s in row.get("stores", []))):
        return "a store that uses it still exists"
    return None


def unreachable_stores(key_id: str) -> list[str]:
    """Recorded stores of ``key_id`` that cannot be confirmed gone (warned about before ``--id``)."""
    row = load().get(key_id) or {}
    return [s for s in row.get("stores", []) if isinstance(s, str) and _state(row, s) == UNREACHABLE]


def has_entry(key_id: str) -> bool:
    """Whether the keychain holds ``key_id`` under the ``cognirepo`` service."""
    from core.security.encryption import SERVICE_NAME  # pylint: disable=import-outside-toplevel
    return _keyring().get_password(SERVICE_NAME, key_id) is not None


def list_keyring_ids() -> list[str] | None:
    """Every username under the ``cognirepo`` service, or None when the backend cannot list them.

    Only the Secret Service backend (Linux desktops) can search by attribute; macOS Keychain and
    Windows Credential Locker are not enumerable through keyring.
    """
    from core.security.encryption import SERVICE_NAME  # pylint: disable=import-outside-toplevel
    backend = _keyring().get_keyring()
    lister = getattr(backend, "list_usernames", None)  # test doubles and custom backends
    if callable(lister):
        return sorted(lister(SERVICE_NAME))
    collection = getattr(backend, "get_preferred_collection", None)
    if not callable(collection):
        return None
    try:
        items = collection().search_items({"service": SERVICE_NAME})
        return sorted({i.get_attributes().get("username", "") for i in items} - {""})
    except Exception as exc:  # pylint: disable=broad-except
        logger.debug("keyring listing failed: %s", exc)
        return None


def find_unrecorded() -> list[str] | None:
    """Keychain ids with no owner record that are not shared and not a registered repo's id."""
    ids = list_keyring_ids()
    if ids is None:
        return None
    recorded = load()
    live_ids = _registered_project_ids()
    return [k for k in ids if k not in recorded and not is_shared(k) and k not in live_ids]


def delete_key(key_id: str) -> None:
    """Remove ``key_id`` from the keychain and from the owner records."""
    from core.security.encryption import SERVICE_NAME  # pylint: disable=import-outside-toplevel
    keyring = _keyring()
    if keyring.get_password(SERVICE_NAME, key_id) is not None:
        keyring.delete_password(SERVICE_NAME, key_id)
    forget(key_id)
