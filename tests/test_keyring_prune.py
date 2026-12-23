# pylint: disable=missing-docstring, import-outside-toplevel, protected-access, redefined-outer-name, unused-argument
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
#560 (COG-104) — with encryption on, every project keeps a key in the OS keychain and deleting the
project left the entry behind. Which store owns which key is now recorded, and
``cognirepo keys prune`` lists orphans and removes them only after confirmation, never a key whose
store still exists. Every test uses an in-memory keyring, never the real one.
"""
from __future__ import annotations

import json
import os
import shutil
import stat

import pytest

keyring = pytest.importorskip("keyring")
pytest.importorskip("cryptography")

from keyring.backend import KeyringBackend  # noqa: E402  # pylint: disable=wrong-import-position

from core.security import key_owners  # noqa: E402  # pylint: disable=wrong-import-position
from core.security.encryption import SERVICE_NAME, get_or_create_key  # noqa: E402  # pylint: disable=wrong-import-position


class _Memory(KeyringBackend):
    """A keychain held in a dict."""
    priority = 1

    def __init__(self):
        super().__init__()
        self.store: dict = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        del self.store[(service, username)]


class _Listable(_Memory):
    """A keychain that can list its entries, like Secret Service."""

    def list_usernames(self, service):
        return [u for s, u in self.store if s == service]


@pytest.fixture
def fake_keyring():
    original = keyring.get_keyring()
    backend = _Listable()
    keyring.set_keyring(backend)
    key_owners._noted.clear()
    yield backend
    keyring.set_keyring(original)
    key_owners._noted.clear()


def _use_store(tmp_path, name: str, project_id: str) -> str:
    """Make a store dir, point the active context at it, and fetch its key like a save would."""
    from core.config.paths import set_cognirepo_dir
    store = tmp_path / name / ".cognirepo"
    store.mkdir(parents=True)
    (store / "config.json").write_text(json.dumps({"project_id": project_id}), encoding="utf-8")
    set_cognirepo_dir(str(store))
    get_or_create_key(project_id)
    return str(store)


def _prune(*argv: str, answer: "str | None" = "") -> tuple[int, str]:
    """Run the command; ``answer=None`` makes the prompt hit end of input (no terminal)."""
    import builtins
    import contextlib
    import io

    from interface.cli.main import _cmd_keys_prune
    out = io.StringIO()
    ids = [a.split("=", 1)[1] for a in argv if a.startswith("--id=")] or None
    real_input = builtins.input
    def fake_input(_prompt=""):
        if answer is None:
            raise EOFError
        return answer
    builtins.input = fake_input
    try:
        with contextlib.redirect_stdout(out):
            code = _cmd_keys_prune(delete="--delete" in argv, assume_yes="--yes" in argv, ids=ids)
    finally:
        builtins.input = real_input
    return code, out.getvalue()


def test_get_or_create_key_records_its_store(tmp_path, fake_keyring):
    store = _use_store(tmp_path, "alpha", "proj-alpha")
    rows = key_owners.load()
    assert rows["proj-alpha"]["stores"] == [store]
    path = key_owners.owners_path()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    # ids and paths only, never key material
    assert fake_keyring.store[(SERVICE_NAME, "proj-alpha")] not in open(path, encoding="utf-8").read()


def test_orphan_is_listed_and_removed_only_after_confirmation(tmp_path, fake_keyring):
    gone = _use_store(tmp_path, "gone", "proj-gone")
    _use_store(tmp_path, "alive", "proj-alive")
    shutil.rmtree(os.path.dirname(gone))

    code, out = _prune()
    assert code == 0
    assert "orphaned   proj-gone" in out and "proj-alive" not in out
    assert (SERVICE_NAME, "proj-gone") in fake_keyring.store  # dry run by default

    code, out = _prune("--delete", answer="n")
    assert "nothing removed" in out
    assert (SERVICE_NAME, "proj-gone") in fake_keyring.store

    code, out = _prune("--delete", answer="y")
    assert code == 0 and "removed    proj-gone" in out
    assert (SERVICE_NAME, "proj-gone") not in fake_keyring.store
    assert (SERVICE_NAME, "proj-alive") in fake_keyring.store
    assert "proj-gone" not in key_owners.load()


def test_key_of_an_existing_store_is_never_removed(tmp_path, fake_keyring):
    store = _use_store(tmp_path, "renamed", "old-id")
    # re-init wrote a new project_id, but data encrypted with the old key may still be in the store
    with open(os.path.join(store, "config.json"), "w", encoding="utf-8") as fh:
        json.dump({"project_id": "new-id"}, fh)
    assert key_owners.find_orphans() == []

    code, out = _prune("--delete", "--yes", "--id=old-id")
    assert code == 1 and "kept       old-id" in out
    assert (SERVICE_NAME, "old-id") in fake_keyring.store


def test_key_with_one_of_two_stores_left_is_kept(tmp_path, fake_keyring):
    first = _use_store(tmp_path, "one", "shared-id")
    _use_store(tmp_path, "two", "shared-id")
    shutil.rmtree(os.path.dirname(first))
    assert key_owners.find_orphans() == []


def test_registered_repo_keeps_its_key_even_without_a_record(tmp_path, fake_keyring):
    # e.g. a project moved to a new path and not opened there yet
    moved = tmp_path / "moved"
    (moved / ".cognirepo").mkdir(parents=True)
    (moved / ".cognirepo" / "config.json").write_text(json.dumps({"project_id": "proj-moved"}),
                                                       encoding="utf-8")
    old = _use_store(tmp_path, "old-place", "proj-moved")
    shutil.rmtree(os.path.dirname(old))
    from core.config import repo_registry
    repo_registry.register_repo(str(moved), str(moved / ".cognirepo"))
    assert key_owners.find_orphans() == []
    assert key_owners.refusal("proj-moved") == "the project_id of a repo in repos.json"


def test_shared_keys_are_never_offered(tmp_path, fake_keyring):
    from core.config.paths import set_cognirepo_dir
    set_cognirepo_dir(str(tmp_path / "gone-store"))
    get_or_create_key("cognirepo-global-learnings")
    get_or_create_key("cognirepo-project-memory:acme/web")
    assert key_owners.find_orphans() == []
    assert key_owners.find_unrecorded() == []
    code, out = _prune("--delete", "--yes", "--id=cognirepo-global-learnings")
    assert code == 1 and "shared by every repo" in out
    assert (SERVICE_NAME, "cognirepo-global-learnings") in fake_keyring.store


def test_entries_from_before_owner_records_are_listed_but_only_removed_by_id(fake_keyring):
    fake_keyring.set_password(SERVICE_NAME, "legacy-1", "k1")
    fake_keyring.set_password(SERVICE_NAME, "legacy-2", "k2")

    code, out = _prune("--delete", "--yes")
    assert code == 0
    assert "unknown    legacy-1" in out and "unknown    legacy-2" in out
    assert (SERVICE_NAME, "legacy-1") in fake_keyring.store

    code, out = _prune("--delete", "--yes", "--id=legacy-1")
    assert code == 0 and "removed    legacy-1" in out
    assert (SERVICE_NAME, "legacy-1") not in fake_keyring.store
    assert (SERVICE_NAME, "legacy-2") in fake_keyring.store


def test_backend_that_cannot_list_says_so():
    original = keyring.get_keyring()
    keyring.set_keyring(_Memory())
    try:
        code, out = _prune()
    finally:
        keyring.set_keyring(original)
    assert code == 0
    assert "cannot list its entries" in out


# ── #579 review: an unreachable store is not a deleted one ─────────────────────────────────────


def test_store_on_an_unmounted_drive_is_unreachable_and_kept(tmp_path, fake_keyring):
    # /media/usb/app with the drive unplugged: the mount point folder is left empty
    mount = tmp_path / "media" / "usb"
    store = _use_store(mount, "app", "proj-usb")
    shutil.rmtree(os.path.dirname(store))
    assert os.listdir(mount) == []
    assert key_owners.store_state(store) == key_owners.UNREACHABLE
    assert key_owners.find_orphans() == []

    code, out = _prune("--delete", "--yes")
    assert code == 0
    assert "unreachable proj-usb" in out and "removed" not in out
    assert (SERVICE_NAME, "proj-usb") in fake_keyring.store


def test_store_whose_parent_folder_is_missing_is_unreachable(tmp_path, fake_keyring):
    store = _use_store(tmp_path / "share" / "team", "svc", "proj-share")
    shutil.rmtree(tmp_path / "share")  # e.g. a network share that is not mounted
    assert key_owners.store_state(store) == key_owners.UNREACHABLE
    code, out = _prune("--delete", "--yes")
    assert "unreachable proj-share" in out
    assert (SERVICE_NAME, "proj-share") in fake_keyring.store


def test_unreadable_folder_is_unreachable(tmp_path, fake_keyring, monkeypatch):
    store = _use_store(tmp_path, "locked", "proj-locked")
    shutil.rmtree(os.path.dirname(store))
    real_listdir = os.listdir

    def listdir(path="."):
        if os.path.abspath(path) == str(tmp_path):
            raise PermissionError(13, "Permission denied", path)
        return real_listdir(path)
    monkeypatch.setattr(os, "listdir", listdir)
    assert key_owners.store_state(store) == key_owners.UNREACHABLE
    assert key_owners.find_orphans() == []


def test_store_removed_from_a_readable_project_is_gone(tmp_path, fake_keyring):
    store = _use_store(tmp_path, "kept-project", "proj-cleaned")
    (tmp_path / "kept-project" / "README.md").write_text("still here\n", encoding="utf-8")
    shutil.rmtree(store)  # the project folder is still there, only .cognirepo was deleted
    assert key_owners.store_state(store) == key_owners.GONE
    assert [o.key_id for o in key_owners.find_orphans()] == ["proj-cleaned"]


def test_empty_project_folder_is_unreachable(tmp_path, fake_keyring):
    # #579 review: a project that is itself a mount point (sshfs host:/srv/app ~/app) leaves an
    # empty, readable folder behind when unmounted; its key must survive --delete --yes
    store = _use_store(tmp_path, "app", "proj-sshfs")
    shutil.rmtree(store)
    assert os.listdir(tmp_path / "app") == []
    assert key_owners.store_state(store) == key_owners.UNREACHABLE
    code, out = _prune("--delete", "--yes")
    assert code == 0 and "proj-sshfs" in out
    assert (SERVICE_NAME, "proj-sshfs") in fake_keyring.store


def test_store_recorded_on_a_mount_point_is_never_gone(tmp_path, fake_keyring, monkeypatch):
    # an ejected drive can take its mount folder with it (/media/<user>/USB), leaving a readable,
    # non-empty parent: the mount recorded with the owner keeps the key
    monkeypatch.setattr(key_owners.os.path, "ismount", lambda p: p.endswith("USB"))
    (tmp_path / "media" / "other").mkdir(parents=True)
    store = _use_store(tmp_path / "media", "USB", "proj-usb")
    assert key_owners.load()["proj-usb"]["mounts"] == [store]
    shutil.rmtree(tmp_path / "media" / "USB")
    assert key_owners.store_state(store) == key_owners.GONE  # what the path alone says
    assert [c.unreachable for c in key_owners.find_candidates()] == [True]
    assert key_owners.find_orphans() == []


def test_id_with_a_broken_keychain_exits_cleanly(tmp_path, fake_keyring, monkeypatch):
    # #579 review: has_entry() raised a traceback with a locked or missing keyring
    def locked(_key_id):
        raise RuntimeError("keyring is locked")
    monkeypatch.setattr(key_owners, "has_entry", locked)
    code, out = _prune("--id=proj-unknown")
    assert code == 1 and "could not read the keychain: keyring is locked" in out


def test_unreachable_key_can_be_removed_by_id_with_a_warning(tmp_path, fake_keyring):
    store = _use_store(tmp_path / "mnt", "app", "proj-mnt")
    shutil.rmtree(os.path.dirname(store))
    code, out = _prune("--id=proj-mnt")
    assert code == 0 and "may only be unreachable" in out and "opened at its new path" in out
    code, out = _prune("--delete", "--yes", "--id=proj-mnt")
    assert code == 0 and "removed    proj-mnt" in out
    assert (SERVICE_NAME, "proj-mnt") not in fake_keyring.store


def test_mistyped_id_is_not_reported_as_removed(fake_keyring):
    fake_keyring.set_password(SERVICE_NAME, "legacy-1", "k1")
    code, out = _prune("--delete", "--yes", "--id=legacy-l")
    assert code == 1
    assert "not found  legacy-l" in out and "removed" not in out
    code, out = _prune("--id=legacy-l")
    assert code == 1 and "can be removed" not in out
    assert (SERVICE_NAME, "legacy-1") in fake_keyring.store


def test_delete_without_a_terminal_asks_for_yes(tmp_path, fake_keyring):
    gone = _use_store(tmp_path, "gone", "proj-gone")
    _use_store(tmp_path, "other", "proj-other")
    shutil.rmtree(os.path.dirname(gone))
    code, out = _prune("--delete", answer=None)
    assert code == 1
    assert "nothing removed" in out and "--yes" in out
    assert (SERVICE_NAME, "proj-gone") in fake_keyring.store
