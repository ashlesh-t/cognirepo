#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# check_wheel.sh — build the wheel, install it in a fresh venv, and run smoke tests.
# Called by CI job 'wheel-smoke' and can be run locally before a release.
#
# Usage:
#   bash scripts/check_wheel.sh
#   bash scripts/check_wheel.sh --skip-size-check   # skip the 5 MB wheel size guard

set -euo pipefail

# --- Memory Guard: limit to 10 GiB virtual memory ---
ulimit -v 10485760 2>/dev/null || echo "Warning: Could not set ulimit -v (non-fatal)"

SKIP_SIZE_CHECK=false
for arg in "$@"; do
    [[ "$arg" == "--skip-size-check" ]] && SKIP_SIZE_CHECK=true
done

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# Create temp dir on the real filesystem, not /tmp (which is often a small tmpfs).
# CogniRepo's deps (nvidia, triton, scipy…) need ~3.5 GiB and pip doubles that
# during extraction — easily exceeding a 7–8 GiB tmpfs.
_TMPDIR="$(mktemp -d --tmpdir="$REPO_ROOT")"
VENV_DIR="$_TMPDIR/wheel_test_venv"

# Always clean up on exit (success, error, or signal)
trap 'rm -rf "$_TMPDIR"' EXIT

echo "=== check_wheel.sh ==="
echo "Repo:  $REPO_ROOT"
echo "Venv:  $VENV_DIR"

# Ensure we use python3
PYTHON=$(command -v python3 || command -v python)
echo "Python: $($PYTHON --version)"

# ── Step 1: build wheel ────────────────────────────────────────────────────────
echo
echo "--- Building wheel ---"
cd "$REPO_ROOT"

# Check if wheel already exists (e.g. downloaded as artifact in CI)
# Using a glob to find the newest wheel
WHEEL=$(ls -t dist/cognirepo-*.whl 2>/dev/null | head -1 || true)

if [[ -n "$WHEEL" ]]; then
    echo "Using existing wheel: $WHEEL"
else
    # Ensure 'build' is installed
    $PYTHON -m pip install --quiet build
    $PYTHON -m build --wheel --outdir dist/ 2>&1 | tail -5
    WHEEL=$(ls -t dist/cognirepo-*.whl 2>/dev/null | head -1)
fi

if [[ -z "$WHEEL" ]]; then
    echo "ERROR: No wheel found in dist/" >&2
    exit 1
fi
echo "Target wheel: $WHEEL"

# ── Step 2: size check ─────────────────────────────────────────────────────────
if [[ "$SKIP_SIZE_CHECK" == false ]]; then
    SIZE_BYTES=$(stat -c%s "$WHEEL" 2>/dev/null || stat -f%z "$WHEEL")
    MAX_BYTES=$((5 * 1024 * 1024))
    if [[ "$SIZE_BYTES" -gt "$MAX_BYTES" ]]; then
        echo "ERROR: Wheel is ${SIZE_BYTES} bytes (> 5 MB). Check package_data." >&2
        exit 1
    fi
    echo "Wheel size OK: ${SIZE_BYTES} bytes"
fi

# ── Step 3: install in fresh venv ─────────────────────────────────────────────
# Point pip's own temp extraction to the same real-disk tmpdir so it never
# touches /tmp (which may be a small tmpfs).
export TMPDIR="$_TMPDIR"

echo
echo "--- Installing in fresh venv: $VENV_DIR ---"
$PYTHON -m venv "$VENV_DIR"
"$VENV_DIR/bin/pip" install --quiet "$WHEEL"

# ── Step 4: smoke tests ────────────────────────────────────────────────────────
echo
echo "--- Smoke: cognirepo --help ---"
"$VENV_DIR/bin/cognirepo" --help | head -5

# A clean install + init + index must leave the default config (vector_backend "chroma") healthy and
# `doctor` must exit 0. This is the check that would have caught chromadb missing from pyproject
# dependencies (#305); it used to be `doctor | head -20 || true`, which swallowed everything.
echo
echo "--- Smoke: cognirepo init + index-repo + doctor (must exit 0) ---"
PROJ_DIR="$_TMPDIR/smoke_project"
mkdir -p "$PROJ_DIR"
(
    cd "$PROJ_DIR"
    git init -q .
    printf 'def hello():\n    return 1\n' > app.py
    git add app.py
    git -c user.email=ci@example.com -c user.name=ci commit -q -m init
    export HOME="$_TMPDIR/smoke_home"
    mkdir -p "$HOME"
    "$VENV_DIR/bin/cognirepo" init --non-interactive --no-index
    "$VENV_DIR/bin/cognirepo" index-repo . --no-watch >/dev/null
    "$VENV_DIR/bin/cognirepo" store-memory "wheel smoke memory" >/dev/null
    set +e
    "$VENV_DIR/bin/cognirepo" doctor > "$_TMPDIR/doctor.out" 2>&1
    echo $? > "$_TMPDIR/doctor.status"
    set -e
)
cat "$_TMPDIR/doctor.out"
if ! grep -qE "✓ +ChromaDB" "$_TMPDIR/doctor.out"; then
    echo "ERROR: doctor did not report a healthy ChromaDB check" >&2
    exit 1
fi
if [[ "$(cat "$_TMPDIR/doctor.status")" != "0" ]]; then
    echo "ERROR: doctor exited $(cat "$_TMPDIR/doctor.status") on a clean install (expected 0)" >&2
    exit 1
fi

# ── Step 5: Tier-1 REPL docs Q&A via stdin ────────────────────────────────────
# Installs [cli] extras so the embedded docs index and REPL are available.
echo
echo "--- Installing [cli] extras ---"
"$VENV_DIR/bin/pip" install --quiet "$WHEEL[cli]" 2>/dev/null || \
    echo "  (no [cli] extra — skipping REPL Q&A test)"

if "$VENV_DIR/bin/cognirepo" --version 2>&1 | grep -q "cognirepo"; then
    echo
    echo "--- Smoke: Tier-1 REPL docs Q&A (stdin) ---"
    # Pipe a docs question; expect the answer to mention the source file
    REPL_OUTPUT=$(printf 'how do I install cognirepo\n/exit\n' | \
        timeout 30 "$VENV_DIR/bin/cognirepo" 2>&1 || true)

    echo "$REPL_OUTPUT" | head -20

    # Verify we got a response (either from docs index or the tier label)
    if echo "$REPL_OUTPUT" | grep -qiE "install|pip|cognirepo|QUICK|STANDARD"; then
        echo "  Tier-1 REPL Q&A: PASS"
    else
        echo "  WARNING: Tier-1 REPL response not detected (non-fatal)"
    fi
fi

echo
echo "=== check_wheel.sh PASSED ==="
