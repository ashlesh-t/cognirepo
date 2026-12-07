# SPDX-FileCopyrightText: 2026 Chiraag PS
# SPDX-License-Identifier: MIT

from interface.cli.release_check import run_release_checks


def test_detects_old_versions_and_tier_names(tmp_path):
    (tmp_path / "README.md").write_text(
        "Old release: v0.8.1\n"
        "Old tiers: FAST, BALANCED and DEEP\n"
        "Lowercase: fast, deep, FASTEST, DEEPER\n",
        encoding="utf-8",
    )

    result = run_release_checks(tmp_path)

    assert result == [
        "README.md:1: legacy version reference 'v0.8.1'",
        "README.md:2: legacy tier name 'BALANCED'",
        "README.md:2: legacy tier name 'DEEP'",
        "README.md:2: legacy tier name 'FAST'",
    ]


def test_ignores_changelog_planning_and_migration_notes(tmp_path):
    (tmp_path / "CHANGELOG.md").write_text(
        "v0.1.0 FAST BALANCED DEEP\n", encoding="utf-8"
    )

    planning = tmp_path / "docs" / "planning"
    planning.mkdir(parents=True)
    (planning / "old-plan.md").write_text(
        "v0.2.0 FAST\n", encoding="utf-8"
    )

    docs = tmp_path / "docs"
    (docs / "migration-notes.md").write_text(
        "v0.3.0 BALANCED\n", encoding="utf-8"
    )

    (docs / "CLI_REFERENCE.md").write_text(
        "## cognirepo migrate-config\n"
        "Old names: FAST, BALANCED, DEEP and v0.2.0\n"
        "## cognirepo ask\n"
        "Current documentation.\n",
        encoding="utf-8",
    )

    assert run_release_checks(tmp_path) == []


def test_checks_content_after_migration_section(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()

    (docs / "guide.md").write_text(
        "## Migration\n"
        "FAST and v0.2.0 are historical here.\n"
        "## Current features\n"
        "DEEP is still an outdated tier name.\n",
        encoding="utf-8",
    )

    assert run_release_checks(tmp_path) == [
        "docs/guide.md:4: legacy tier name 'DEEP'"
    ]


def test_clean_documentation_returns_empty_list(tmp_path):
    (tmp_path / "README.md").write_text(
        "Current release: v2.6.0\n"
        "Current tiers: STANDARD, COMPLEX and EXPERT\n",
        encoding="utf-8",
    )

    assert run_release_checks(tmp_path) == []
def test_ignores_migration_descriptions_and_jira_records(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()

    (docs / "CLI_REFERENCE.md").write_text(
        "| --release-check | Release-readiness checks (v0.x references) |\n",
        encoding="utf-8",
    )

    (docs / "FEATURES.md").write_text(
        "| Legacy tier migration | Renames v0.x tier keys |\n",
        encoding="utf-8",
    )

    jira = tmp_path / "JIRA" / "EPIC"
    jira.mkdir(parents=True)
    (jira / "discovery.md").write_text(
        "Old references: v0.3.0 and v0.4.0\n",
        encoding="utf-8",
    )

    assert run_release_checks(tmp_path) == []
def test_migration_line_still_detects_legacy_tier_names(tmp_path):
    (tmp_path / "guide.md").write_text(
        "Migration note: FAST is still used; v0.3.0 is historical.\n",
        encoding="utf-8",
    )

    assert run_release_checks(tmp_path) == [
        "guide.md:1: legacy tier name 'FAST'"
    ]