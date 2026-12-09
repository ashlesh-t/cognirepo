# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
Sprint 2 — Documentation truthfulness sync tests.

Task 2.2 — Classifier thresholds match docs/architecture/SPECIFICATION.md
Task 2.3 — Edge type names match docs/architecture/graph.md
Task 2.5 — No 0-byte PNG diagram placeholders remain
"""
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent


# ── Task 2.2: classifier thresholds ──────────────────────────────────────────

def test_classifier_thresholds_match_docs():
    """
    The score thresholds in orchestrator/classifier.py must match the table in
    docs/architecture/SPECIFICATION.md. Any drift here means users get a wrong mental model of
    routing behaviour.
    """
    from intelligence.orchestrator.classifier import _TIER_QUICK, _TIER_STANDARD, _TIER_COMPLEX

    arch_text = (ROOT / "docs" / "architecture" / "SPECIFICATION.md").read_text(encoding="utf-8")

    # Extract the threshold lines from SPECIFICATION.md
    # Expected patterns:  ≤2 → QUICK,  ≤4 → STANDARD,  ≤9 → COMPLEX,  >9 → EXPERT
    def find_threshold(tier_label: str) -> float | None:
        # Match patterns like "≤2" or ">9" before QUICK/STANDARD/COMPLEX/EXPERT
        pattern = rf"[≤>](\d+(?:\.\d+)?)\s*.*?\*\*{tier_label}\*\*"
        m = re.search(pattern, arch_text)
        if m:
            return float(m.group(1))
        return None

    doc_quick    = find_threshold("QUICK")
    doc_standard = find_threshold("STANDARD")
    doc_complex  = find_threshold("COMPLEX")

    assert doc_quick is not None, "SPECIFICATION.md missing QUICK threshold line"
    assert doc_standard is not None, "SPECIFICATION.md missing STANDARD threshold line"
    assert doc_complex is not None, "SPECIFICATION.md missing COMPLEX threshold line"

    assert doc_quick == _TIER_QUICK, (
        f"QUICK threshold mismatch: SPECIFICATION.md={doc_quick}, code={_TIER_QUICK}"
    )
    assert doc_standard == _TIER_STANDARD, (
        f"STANDARD threshold mismatch: SPECIFICATION.md={doc_standard}, code={_TIER_STANDARD}"
    )
    assert doc_complex == _TIER_COMPLEX, (
        f"COMPLEX threshold mismatch: SPECIFICATION.md={doc_complex}, code={_TIER_COMPLEX}"
    )


def test_classifier_imperative_weight_matches_docs():
    """The imperative+abstract signal weight in docs/architecture/SPECIFICATION.md must match the code."""
    arch_text = (ROOT / "docs" / "architecture" / "SPECIFICATION.md").read_text(encoding="utf-8")
    # Match | +5 | binary | or similar in the signals table
    m = re.search(r"Imperative.*?\|\s*\+(\d+(?:\.\d+)?)\s*\|\s*binary", arch_text)
    assert m is not None, "SPECIFICATION.md imperative signal row not found"
    doc_weight = float(m.group(1))

    # Read the code value directly
    classifier_src = (ROOT / "intelligence" / "orchestrator" / "classifier.py").read_text(encoding="utf-8")
    m2 = re.search(r'signals\["imperative_abstract"\]\s*=\s*([\d.]+)', classifier_src)
    assert m2 is not None, "Could not find imperative_abstract weight assignment in classifier.py"
    code_weight = float(m2.group(1))

    assert doc_weight == code_weight, (
        f"Imperative weight mismatch: SPECIFICATION.md={doc_weight}, code={code_weight}"
    )


# ── Task 2.3: edge type names ─────────────────────────────────────────────────

def test_edge_types_match_docs():
    """
    Every EdgeType constant in graph/knowledge_graph.py must appear in
    docs/architecture/graph.md.
    """
    from data.graph.knowledge_graph import EdgeType

    graph_doc = (ROOT / "docs" / "architecture" / "graph.md").read_text(encoding="utf-8")

    all_edge_values = [
        v for k, v in vars(EdgeType).items()
        if not k.startswith("_") and isinstance(v, str)
    ]

    missing = [v for v in all_edge_values if v not in graph_doc]
    assert not missing, (
        f"Edge types defined in code but missing from docs/architecture/graph.md: {missing}"
    )


def test_no_stale_edge_names_in_feature_md():
    """docs/FEATURES.md must not reference the old wrong edge type names as standalone tokens."""
    feature_text = (ROOT / "docs" / "FEATURES.md").read_text(encoding="utf-8")
    stale_names = ["CONTAINS", "USES"]
    found = [name for name in stale_names if re.search(rf"\b{name}\b", feature_text)]
    if re.search(r"\bCALLS\b(?!\s*edges| +by)", feature_text):
        if "from CALLS edges" in feature_text:
            found.append("CALLS (in 'from CALLS edges')")
    assert not found, (
        f"docs/FEATURES.md still references old/wrong edge type names: {found}. "
        "Update to use actual EdgeType constants: RELATES_TO, DEFINED_IN, CALLED_BY, QUERIED_WITH, CO_OCCURS"
    )


# ── COGNIREPO-106: FEATURES §15 test-file count must not rot ────────────────

# How many test files FEATURES.md §15 may lag behind (or lead) the real count before the check fails.
# COGNIREPO-106 exists because the doc said 17 test files when there were 85 — that is the drift this
# guards against. An EXACT match made the number a shared counter: every PR that adds a test file
# edits the same line, so PRs conflict with each other and go red the moment a sibling merges
# (it turned `development` itself red twice in one day). A small tolerance keeps the doc honest
# without turning each merge into a race.
_TEST_COUNT_TOLERANCE = 5


def _test_count_drift_ok(doc_count: int, real_count: int, tolerance: int = _TEST_COUNT_TOLERANCE) -> bool:
    """True if the documented test-file count is within ``tolerance`` of the real one."""
    return abs(doc_count - real_count) <= tolerance


def test_features_test_count_matches_tests_dir():
    """
    docs/FEATURES.md §15 states the number of tests/test_*.py files as plain
    prose (e.g. "89 test files"). Keep that number close to the real glob count
    (within _TEST_COUNT_TOLERANCE) so it can't silently drift again — see
    COGNIREPO-106.

    (tests/test_documentation.py, which the original ticket named for this
    assertion, was deliberately deleted in f17d467 for having zero behavioral
    signal; this repo's live doc-sync test file is the correct home for it.)
    """
    feature_text = (ROOT / "docs" / "FEATURES.md").read_text(encoding="utf-8")
    section = feature_text.split("## 15. Test Coverage", 1)[1].split("## 16.", 1)[0]
    m = re.search(r"(\d+)\s+test files", section)
    assert m is not None, "FEATURES.md §15 must state the test-file count as '<N> test files'"
    doc_count = int(m.group(1))

    real_count = len(list((ROOT / "tests").glob("test_*.py")))
    assert _test_count_drift_ok(doc_count, real_count), (
        f"FEATURES.md §15 claims {doc_count} test files, tests/ actually has {real_count} "
        f"(allowed drift: {_TEST_COUNT_TOLERANCE}). Update the count in docs/FEATURES.md."
    )


def test_test_count_tolerance_catches_real_drift_but_not_off_by_a_few():
    """The helper behind the check: the original 17-vs-85 drift fails; one merge's worth of lag doesn't."""
    assert _test_count_drift_ok(112, 113) and _test_count_drift_ok(113, 112)       # one PR landed
    assert _test_count_drift_ok(110, 115) and not _test_count_drift_ok(110, 116)   # boundary
    assert not _test_count_drift_ok(17, 85)                                        # COGNIREPO-106
    assert _test_count_drift_ok(50, 50) and _test_count_drift_ok(0, 0)


def test_dead_test_files_not_listed_in_feature_md():
    """
    test_documentation.py and test_tool_first_workflow.py were deleted in
    f17d467 ("prune 76 theatre tests") but FEATURES.md §15 kept listing them —
    the exact kind of drift COGNIREPO-106 fixes. Guard against it recurring.
    """
    feature_text = (ROOT / "docs" / "FEATURES.md").read_text(encoding="utf-8")
    section = feature_text.split("## 15. Test Coverage", 1)[1].split("## 16.", 1)[0]
    for dead_file in ("test_documentation.py", "test_tool_first_workflow.py"):
        assert dead_file not in section, (
            f"FEATURES.md §15 references {dead_file}, which does not exist in tests/"
        )
        assert not (ROOT / "tests" / dead_file).exists()


# ── COGNIREPO-600-603: tool-count claims (README, MCP_TOOLS.md) ──────────────
# README said "34 tools" in two places and docs/MCP_TOOLS.md's header said "34 tools available"
# while the real, live tool count was already 35 (a tool was added without updating any of
# these three plain-prose mentions). Nothing enforced them before — pin them to the same
# source of truth test_manifest_drift.py already uses (_REGISTERED_TOOLS) so this can't
# silently drift again.

def _real_tool_count() -> int:
    from interface.server.mcp_server import _REGISTERED_TOOLS
    return len(_REGISTERED_TOOLS)


def test_readme_tool_count_matches_registry():
    readme_text = (ROOT / "README.md").read_text(encoding="utf-8")
    real_count = _real_tool_count()
    for m in re.finditer(r"(\d+)\s+(?:MCP )?tools\b", readme_text):
        claimed = int(m.group(1))
        assert claimed == real_count, (
            f"README.md claims {claimed} tools near {m.start()!r}, "
            f"but the live registry has {real_count}. Update README.md."
        )


def test_mcp_tools_md_header_count_matches_registry():
    text = (ROOT / "docs" / "MCP_TOOLS.md").read_text(encoding="utf-8")
    m = re.search(r"(\d+)\s+tools available", text)
    assert m is not None, "docs/MCP_TOOLS.md must state the tool count as '<N> tools available'"
    doc_count = int(m.group(1))
    real_count = _real_tool_count()
    assert doc_count == real_count, (
        f"docs/MCP_TOOLS.md claims {doc_count} tools, the live registry has {real_count}. "
        "Update docs/MCP_TOOLS.md."
    )


def test_server_json_and_version_yml_tool_count_match_registry():
    real_count = _real_tool_count()
    for name in ("server.json", "version.yml"):
        text = (ROOT / name).read_text(encoding="utf-8")
        m = re.search(r"(\d+)\s+MCP tools", text)
        assert m is not None, f"{name} must state the tool count as '<N> MCP tools'"
        assert int(m.group(1)) == real_count, (
            f"{name} claims {m.group(1)} tools, the live registry has {real_count}."
        )


def test_doctor_required_tools_are_all_registered_and_cover_the_registry():
    """The doctor's hand-written list must not lag behind the registry (it said 34 while 36 existed)."""
    import inspect

    from interface.cli import main as cli_main
    from interface.server.mcp_server import _REGISTERED_TOOLS

    source = inspect.getsource(cli_main)
    block = source.split("_required_tools = [", 1)[1].split("]", 1)[0]
    required = set(re.findall(r'"([a-z_]+)"', block))
    assert required == set(_REGISTERED_TOOLS), (
        f"doctor list is out of sync: missing {sorted(set(_REGISTERED_TOOLS) - required)}, "
        f"extra {sorted(required - set(_REGISTERED_TOOLS))}"
    )
