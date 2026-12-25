# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Regression tests ensuring import crawl skips vendor/_vendor/third_party dirs (Fixes #450)."""

from __future__ import annotations

import sys
import types
from pathlib import Path


def _import_resolve_fn():
    """Import `_resolve_import_to_file` cleanly even when optional deps are absent."""
    for mod_name in ("faiss", "numpy", "networkx"):
        if mod_name not in sys.modules:
            try:
                __import__(mod_name)
            except ImportError:
                sys.modules[mod_name] = types.ModuleType(mod_name)
    from intelligence.indexer.ast_indexer import _resolve_import_to_file

    return _resolve_import_to_file


def test_resolve_import_to_file_skips_vendor_and_third_party_dirs(tmp_path: Path) -> None:
    """Imports pointing into vendor/, _vendor/, or third_party/ must not be crawled."""
    resolve = _import_resolve_fn()

    for skipped in ("vendor", "_vendor", "third_party"):
        pkg_dir = tmp_path / skipped
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "helper.py").write_text("def x():\n    return 1\n", encoding="utf-8")

    app_dir = tmp_path / "app_pkg"
    app_dir.mkdir()
    (app_dir / "util.py").write_text("def y():\n    return 2\n", encoding="utf-8")

    assert resolve("vendor.helper", "main.py", str(tmp_path)) is None
    assert resolve("_vendor.helper", "main.py", str(tmp_path)) is None
    assert resolve("third_party.helper", "main.py", str(tmp_path)) is None

    resolved_local = resolve("app_pkg.util", "main.py", str(tmp_path))
    assert resolved_local is not None
    assert resolved_local.replace("\\", "/") == "app_pkg/util.py"


def test_resolve_import_to_file_respects_explicit_skip_dirs_override(tmp_path: Path) -> None:
    """When vendor is explicitly unskipped via skip_dirs, it can still be resolved."""
    resolve = _import_resolve_fn()

    vendor_dir = tmp_path / "vendor"
    vendor_dir.mkdir()
    (vendor_dir / "helper.py").write_text("def x():\n    return 1\n", encoding="utf-8")

    resolved = resolve("vendor.helper", "main.py", str(tmp_path), skip_dirs=frozenset())
    assert resolved is not None
    assert resolved.replace("\\", "/") == "vendor/helper.py"


def test_index_file_skips_vendor_and_third_party_paths() -> None:
    """Incremental and watcher indexing via `index_file` must skip vendor/_vendor/third_party."""
    _import_resolve_fn()
    from intelligence.indexer.ast_indexer import ASTIndexer

    indexer = ASTIndexer.__new__(ASTIndexer)
    for rel in ("vendor/lib.py", "_vendor/mod.py", "third_party/pkg.py"):
        assert indexer.index_file(rel) == {}


def test_relative_imports_resolve_from_the_importing_package(tmp_path: Path) -> None:
    resolve = _import_resolve_fn()
    for name in ("cli.py", "src/cli.py", "src/pkg/cli.py", "src/pkg/sub/__init__.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    assert resolve(".cli", "src/pkg/__main__.py", str(tmp_path)) == "src/pkg/cli.py"
    assert resolve("..cli", "src/pkg/sub/entry.py", str(tmp_path)) == "src/pkg/cli.py"
    assert resolve(".sub", "src/pkg/__main__.py", str(tmp_path)) == "src/pkg/sub/__init__.py"
    assert resolve("..cli", "src/pkg/__main__.py", str(tmp_path)) is None
    assert resolve(".cli", "main.py", str(tmp_path)) is None
    assert resolve(".missing", "src/pkg/__main__.py", str(tmp_path)) is None
    assert resolve(".cli", "src/pkg/__main__.py", str(tmp_path), tracked_files={"cli.py"}) is None
    # Dots alone name the package itself.
    assert resolve(".", "src/pkg/sub/entry.py", str(tmp_path)) == "src/pkg/sub/__init__.py"
    assert resolve(".", "src/pkg/__main__.py", str(tmp_path)) is None  # no src/pkg/__init__.py


def test_absolute_imports_fall_back_to_the_src_layout(tmp_path: Path) -> None:
    resolve = _import_resolve_fn()
    for name in ("cli.py", "src/cli.py", "src/pkg/cli.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    assert resolve("cli", "tests/test_cli.py", str(tmp_path)) == "cli.py"  # the root comes first
    assert resolve("pkg.cli", "tests/test_cli.py", str(tmp_path)) == "src/pkg/cli.py"
    assert resolve("json", "tests/test_cli.py", str(tmp_path)) is None
    (tmp_path / "src/__init__.py").touch()  # now src is itself a package
    assert resolve("pkg.cli", "tests/test_cli.py", str(tmp_path)) is None
    assert resolve("src.pkg.cli", "tests/test_cli.py", str(tmp_path)) == "src/pkg/cli.py"


def test_relative_imports_at_a_root_that_is_itself_a_package(tmp_path: Path) -> None:
    resolve = _import_resolve_fn()
    for name in ("cli.py", "sub/tool.py", "src/cli.py", "src/pkg/mod.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    assert resolve(".cli", "main.py", str(tmp_path)) is None

    (tmp_path / "__init__.py").touch()
    assert resolve(".cli", "main.py", str(tmp_path)) == "cli.py"
    assert resolve(".", "main.py", str(tmp_path)) == "__init__.py"
    assert resolve("..cli", "sub/tool.py", str(tmp_path)) == "cli.py"
    assert resolve("..cli", "main.py", str(tmp_path)) is None  # above the root
    assert resolve("..cli", "src/pkg/mod.py", str(tmp_path)) is None  # src is still an import root
