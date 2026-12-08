
# SPDX-FileCopyrightText: 2026 Chiraag PS
# SPDX-License-Identifier: MIT

import subprocess
from pathlib import Path

from interface.cli.release_check import run_release_checks


def test_detects_old_versions_and_tier_names(tmp_path):
    (tmp_path / "README.md").write_text(
        "Old release: v0.8.1\n"
        "Old tiers: FAST, BALANCED and DEEP\n"
        "Lowercase: fast, deep, FASTEST, DEEPER\n",
        encoding="utf-8",
    )

    assert run_release_checks(tmp_path) == [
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


def test_ignores_completed_tasks_history(tmp_path):
    (tmp_path / "COMPLETED_TASKS.md").write_text(
        "README Future Plans (v0.3.0 headers)\n",
        encoding="utf-8",
    )

    assert run_release_checks(tmp_path) == []


def test_code_fence_comments_do_not_change_sections(tmp_path):
    (tmp_path / "README.md").write_text(
        "## Migration\n"
        "```bash\n"
        "# Current section\n"
        "```\n"
        "FAST is historical here.\n"
        "## Current features\n"
        "```bash\n"
        "# Migration\n"
        "```\n"
        "DEEP is an outdated tier.\n",
        encoding="utf-8",
    )

    assert run_release_checks(tmp_path) == [
        "README.md:10: legacy tier name 'DEEP'"
    ]


def test_returns_none_outside_source_checkout(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    assert run_release_checks() is None


def test_scans_only_git_tracked_markdown(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "cognirepo"\n',
        encoding="utf-8",
    )

    main_file = tmp_path / "interface" / "cli" / "main.py"
    main_file.parent.mkdir(parents=True)
    main_file.write_text("# CLI entry point\n", encoding="utf-8")

    (tmp_path / "README.md").write_text(
        "Old release v0.8.1\n", encoding="utf-8"
    )

    ignored = tmp_path / "env"
    ignored.mkdir()
    (ignored / "dependency.md").write_text(
        "FAST is deprecated\n", encoding="utf-8"
    )

    subprocess.run(
        ["git", "-C", str(tmp_path), "init", "-q"],
        check=True,
    )
    subprocess.run(
        [
            "git", "-C", str(tmp_path), "add", "--",
            "README.md", "pyproject.toml", "interface/cli/main.py",
        ],
        check=True,
    )

    monkeypatch.chdir(tmp_path)

    assert run_release_checks() == [
        "README.md:1: legacy version reference 'v0.8.1'"
    ]


def test_real_repository_docs_have_no_release_violations(monkeypatch):
    repo_root = Path(__file__).resolve().parents[1]
    monkeypatch.chdir(repo_root)

    assert run_release_checks() == []
