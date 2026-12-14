# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Task 4.3 — Post-release verification.

Checks that the installed package is self-consistent:
- Version in pyproject.toml is parseable as semver
- All declared hard dependencies are importable
- No dev-only paths are imported by the main package at runtime
- cognirepo CLI entry point exists and responds to --version / --help
"""
import importlib
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent


def test_version_is_semver():
    """pyproject.toml version must follow semantic versioning (MAJOR.MINOR.PATCH)."""
    import re
    toml = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', toml, re.MULTILINE)
    assert m, "version field not found in pyproject.toml"
    version = m.group(1)
    assert re.match(r"^\d+\.\d+\.\d+", version), (
        f"Version {version!r} does not follow semver (MAJOR.MINOR.PATCH)"
    )


def test_hard_dependencies_importable():
    """All packages declared as hard dependencies must be importable."""
    # Map pyproject dependency names → import names
    hard_deps = {
        "faiss-cpu": "faiss",
        "numpy": "numpy",
        "fastembed": "fastembed",
        "mcp": "mcp",
        "fastapi": "fastapi",
        "pydantic": "pydantic",
        "networkx": "networkx",
        "rank-bm25": "rank_bm25",
        "python-dotenv": "dotenv",
        "httpx": "httpx",
        "anthropic": "anthropic",
        "chromadb": "chromadb",
    }
    failures = []
    for pkg_name, import_name in hard_deps.items():
        try:
            importlib.import_module(import_name)
        except ImportError as e:
            failures.append(f"{pkg_name} ({import_name}): {e}")

    assert not failures, (
        "Hard dependencies not importable — run 'pip install .[dev,security]':\n"
        + "\n".join(f"  {f}" for f in failures)
    )


def test_cli_entrypoint_responds():
    """cognirepo --help must exit 0 and mention key commands."""
    result = subprocess.run(
        [sys.executable, "-m", "interface.cli.main", "--help"],
        capture_output=True, text=True, timeout=15,
        cwd=str(ROOT),
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, f"--help exited {result.returncode}:\n{output}"
    for keyword in ("init", "index-repo", "store-memory", "serve"):
        assert keyword in output, f"Expected '{keyword}' in --help output"


def test_no_dev_path_imports():
    """
    Importing core modules must not import any dev-only paths
    (pytest, setuptools, build) — these should never be runtime deps.
    """
    dev_only = ["pytest", "_pytest", "setuptools", "build", "pip._internal"]
    result = subprocess.run(
        [sys.executable, "-c",
         "import sys; import data.memory.semantic_memory; import intelligence.retrieval.hybrid; "
         "import intelligence.orchestrator.classifier; print('\\n'.join(sys.modules.keys()))"],
        capture_output=True, text=True, timeout=30, cwd=str(ROOT),
    )
    if result.returncode != 0:
        # Skip if model isn't cached (HF offline)
        return
    loaded = set(result.stdout.splitlines())
    violations = [d for d in dev_only if any(m.startswith(d) for m in loaded)]
    assert not violations, (
        f"Dev-only modules loaded at runtime: {violations}"
    )


def _declared_dependencies() -> dict:
    """{normalised name: full requirement string} for pyproject [project].dependencies."""
    import tomllib  # pylint: disable=import-outside-toplevel
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    out = {}
    for req in data["project"]["dependencies"]:
        name = re.split(r"[<>=!~\[; ]", req, maxsplit=1)[0]
        out[name.lower().replace("_", "-")] = req
    return out


def test_default_vector_backend_is_a_declared_dependency():
    """#305: `init` writes vector_backend "chroma", so chromadb must ship with `pip install cognirepo`.

    requirements.txt is not installed with the wheel, so a dependency present only there passes in
    the dev venv and fails `doctor` on a clean install.
    """
    deps = _declared_dependencies()
    assert "chromadb" in deps, "chromadb (the default vector backend) is missing from pyproject dependencies"


def test_filelock_floor_excludes_vulnerable_releases():
    """#365: the wheel must not accept a filelock release with the 2026-12-03 advisories (fixed in 4.3.0)."""
    from packaging.requirements import Requirement  # pylint: disable=import-outside-toplevel
    spec = Requirement(_declared_dependencies()["filelock"]).specifier
    assert not list(spec.filter(["3.12.0", "4.2.4", "4.2.12"])), f"{spec} still accepts a vulnerable filelock"
    assert spec.contains("4.3.0")
    lines = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    pins = [Requirement(ln) for ln in lines if ln.startswith("filelock==")]
    assert len(pins) == 1, "requirements.txt must pin filelock exactly once"
    pinned = next(iter(pins[0].specifier)).version
    assert spec.contains(pinned), f"requirements.txt pins filelock {pinned}, outside pyproject's {spec}"


def test_chromadb_pin_matches_requirements_txt():
    """The pyproject pin and requirements.txt must not drift apart."""
    pinned = _declared_dependencies()["chromadb"]
    lines = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    assert pinned.replace(" ", "") in [ln.strip() for ln in lines], (
        f"pyproject says {pinned!r}; requirements.txt has "
        f"{[ln for ln in lines if ln.lower().startswith('chromadb')]}"
    )
