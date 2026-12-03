# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
"""docs/CLI_REFERENCE.md must describe the CLI that actually exists (#144).

It documented ``cognirepo watch start|stop|status`` for releases while the parser only has
``--status`` / ``--ensure-running`` / ``--foreground`` / ``--path``, and six real commands had no
section at all. The check is made against the REAL argparse parser (captured by intercepting
``parse_args``), not against a hand-kept list, so it cannot drift again:

* every top-level subcommand has a ``## cognirepo <cmd>`` section, and every section is a real command;
* every long flag of a command (including those of its nested subcommands) appears in its section;
* every flag in the first column of a section's tables exists on that command;
* a usage line may not advertise subcommands that the parser does not have (``watch start|stop|status``).
"""
from __future__ import annotations

import argparse
import ast
import re
import shlex
import sys
from pathlib import Path

import pytest

DOC = Path(__file__).resolve().parents[1] / "docs" / "CLI_REFERENCE.md"
_FLAG = re.compile(r"(?<![\w-])(--[A-Za-z][\w-]*)")


def _capture_parser(monkeypatch) -> argparse.ArgumentParser:
    """Run the real CLI entry point up to ``parser.parse_args()`` and hand back that parser."""
    import interface.cli.main as cli
    captured: dict = {}

    def fake_parse_args(self, *_a, **_k):
        captured["parser"] = self
        raise SystemExit(0)

    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", fake_parse_args)
    monkeypatch.setattr(sys, "argv", ["cognirepo", "doctor"])
    with pytest.raises(SystemExit):
        cli._main()  # pylint: disable=protected-access
    return captured["parser"]


def _subparsers(parser: argparse.ArgumentParser) -> dict:
    for action in parser._actions:  # pylint: disable=protected-access
        if isinstance(action, argparse._SubParsersAction):  # pylint: disable=protected-access
            return dict(action.choices)
    return {}


def _own_flags(parser: argparse.ArgumentParser) -> set:
    flags = set()
    for action in parser._actions:  # pylint: disable=protected-access
        flags.update(o for o in action.option_strings if o.startswith("--"))
    return flags - {"--help"}


def _all_flags(parser: argparse.ArgumentParser) -> set:
    """Long flags of ``parser`` and of every nested subcommand."""
    flags = _own_flags(parser)
    for sub in _subparsers(parser).values():
        flags |= _all_flags(sub)
    return flags


def _nested_names(parser: argparse.ArgumentParser) -> set:
    names = set()
    for name, sub in _subparsers(parser).items():
        names.add(name)
        names |= _nested_names(sub)
    return names


def _has_choice_positionals(parser: argparse.ArgumentParser) -> bool:
    return any(not a.option_strings and a.choices for a in parser._actions  # pylint: disable=protected-access
               if not isinstance(a, argparse._SubParsersAction))  # pylint: disable=protected-access


def _sections() -> dict:
    text = DOC.read_text(encoding="utf-8")
    return {m.group(1): m.group(2)
            for m in re.finditer(r"^## cognirepo ([\w-]+)\s*$(.*?)(?=^## |\Z)", text, re.M | re.S)}


def _table_first_cell_flags(section: str) -> set:
    flags = set()
    for line in section.splitlines():
        if line.startswith("|"):
            cells = line.split("|")
            if len(cells) > 2:
                flags.update(_FLAG.findall(cells[1]))
    return flags


@pytest.fixture()
def cli_tree(monkeypatch):
    top = _subparsers(_capture_parser(monkeypatch))
    assert len(top) > 30, "the CLI parser could not be captured"
    return top


def test_every_command_has_a_section_and_every_section_is_a_command(cli_tree):
    sections = _sections()
    undocumented = sorted(set(cli_tree) - set(sections))
    ghosts = sorted(set(sections) - set(cli_tree))
    assert not undocumented, (
        f"commands with no `## cognirepo <cmd>` section in docs/CLI_REFERENCE.md: {undocumented}")
    assert not ghosts, f"CLI_REFERENCE.md documents commands that do not exist: {ghosts}"


def test_every_flag_is_documented(cli_tree):
    sections = _sections()
    problems = []
    for name, parser in sorted(cli_tree.items()):
        section = sections.get(name, "")
        missing = sorted(f for f in _all_flags(parser) if f not in _FLAG.findall(section))
        if missing:
            problems.append(f"cognirepo {name}: flags missing from its section: {missing}")
    assert not problems, "\n" + "\n".join(problems)


def test_no_documented_flag_is_made_up(cli_tree):
    sections = _sections()
    problems = []
    for name, parser in sorted(cli_tree.items()):
        ghosts = sorted(_table_first_cell_flags(sections.get(name, "")) - _all_flags(parser))
        if ghosts:
            problems.append(f"cognirepo {name}: documented flags that do not exist: {ghosts}")
    assert not problems, "\n" + "\n".join(problems)


def test_nested_subcommands_are_documented(cli_tree):
    sections = _sections()
    problems = []
    for name, parser in sorted(cli_tree.items()):
        for nested in sorted(_subparsers(parser)):
            if not re.search(rf"(?<![\w-]){re.escape(nested)}(?![\w-])", sections.get(name, "")):
                problems.append(f"cognirepo {name} {nested}: not mentioned in its section")
    assert not problems, "\n" + "\n".join(problems)


def test_usage_lines_do_not_advertise_subcommands_that_do_not_exist(cli_tree):
    """`cognirepo watch start|stop|status` was documented for releases; none of those exist."""
    sections = _sections()
    alt = re.compile(r"^[a-z][\w-]*(?:\|[a-z][\w-]*)+$")
    problems = []
    for name, parser in sorted(cli_tree.items()):
        if _has_choice_positionals(parser):
            continue                                   # lowercase alternatives may be legitimate choices
        real_nested = _nested_names(parser)
        for line in re.findall(r"^```[^\n]*\n(.*?)^```", sections.get(name, ""), re.M | re.S):
            for usage in line.splitlines():
                m = re.match(rf"\s*cognirepo {re.escape(name)}\s+(\S+)", usage)
                if m and alt.match(m.group(1)):
                    bogus = [w for w in m.group(1).split("|") if w not in real_nested]
                    if bogus:
                        problems.append(f"cognirepo {name}: usage advertises {bogus} (real subcommands: "
                                        f"{sorted(real_nested) or 'none'})")
    assert not problems, "\n" + "\n".join(problems)


def test_usage_examples_only_use_flags_that_exist(cli_tree):
    """Fenced `cognirepo <cmd> …` lines (usage and examples) may not use flags the command lacks.

    The tables are checked separately; this is what caught `seed [--days N]` (no such flag) and
    `ask … --model/--tier` (removed) hiding in code blocks.
    """
    sections = _sections()
    problems = []
    for name, parser in sorted(cli_tree.items()):
        real = _all_flags(parser) | {"--help", "--version"}
        for block in re.findall(r"^```[^\n]*\n(.*?)^```", sections.get(name, ""), re.M | re.S):
            for line in block.splitlines():
                code = line.split("#", 1)[0]
                if not re.match(rf"\s*cognirepo {re.escape(name)}(\s|$)", code):
                    continue
                bogus = sorted(set(_FLAG.findall(code)) - real)
                if bogus:
                    problems.append(f"cognirepo {name}: `{line.strip()}` uses {bogus}")
    assert not problems, "\n" + "\n".join(problems)



# COG-128: validate command examples against their own argparse parser.
_COMMAND_REF = re.compile(
    r"(?<![\w/-])cognirepo\s+([a-z][\w-]*)"
)



def _invalid_flags_in_references(text: str, cli_tree: dict) -> list[str]:
    """Check command flags against their own parser, respecting command boundaries."""
    matches = list(_COMMAND_REF.finditer(text))
    inline_spans = list(
        re.finditer(r"(?<!`)`([^`\n]+)`(?!`)", text)
    )
    errors = []

    for index, match in enumerate(matches):
        command = match.group(1)
        parser = cli_tree.get(command)
        if parser is None:
            continue

        # If the command is inside Markdown inline code, inspect only
        # that code span. This prevents nearby prose and other examples
        # from being attributed to the current command.
        inline_span = next(
            (
                span for span in inline_spans
                if span.start(1) <= match.start() < span.end(1)
            ),
            None,
        )

        if inline_span:
            command_text = text[match.end():inline_span.end(1)]
        else:
            end = (
                matches[index + 1].start()
                if index + 1 < len(matches)
                else len(text)
            )
            command_text = text[match.end():end]

        # Parse quoted arguments while respecting shell command separators.
        try:
            lexer = shlex.shlex(
                command_text,
                posix=True,
                punctuation_chars=";&|",
            )
            lexer.whitespace_split = True
            lexer.commenters = "#"

            tokens = []
            for token in lexer:
                if token in {"&&", "||", ";"}:
                    break
                tokens.append(token)

        except ValueError:
            # Still detect flags in incomplete shell examples.
            tokens = re.findall(
                r"--[A-Za-z][\w-]*|[^\s]+",
                command_text,
            )

        path = [command]
        allowed = _own_flags(parser) | {"--help"}

        for token in tokens:
            child = _subparsers(parser).get(token)
            if child is None:
                break

            parser = child
            path.append(token)
            allowed |= _own_flags(parser)

        flag_candidates = {
            flag
            for token in tokens
            for flag in _FLAG.findall(token)
        }

        invalid = sorted(flag_candidates - allowed)

        if invalid:
            errors.append(
                f"cognirepo {' '.join(path)}: {', '.join(invalid)}"
            )

    return errors



@pytest.mark.parametrize(
    "example, expected",
    [
        # Original scanner tests
        (
            "cognirepo init && cognirepo index-repo . --no-watch "
            "&& cognirepo benchmark --json",
            [],
        ),
        (
            "cognirepo org project create team app "
            "--description demo",
            [],
        ),
        (
            "cognirepo doctor --verbose",
            [],
        ),
        (
            "cognirepo index-repo . --force",
            ["cognirepo index-repo: --force"],
        ),
        (
            "cognirepo org graph --description demo",
            ["cognirepo org graph: --description"],
        ),
        (
            "cognirepo index-repo . --verbose "
            "&& cognirepo doctor --verbose",
            ["cognirepo index-repo: --verbose"],
        ),

        # Regression tests for Markdown and shell-command boundaries
        (
            "`cognirepo install-hooks` writes a hook that runs "
            "`index-repo --files <changed> --no-watch --no-embed`",
            [],
        ),
        (
            "`cognirepo index-repo --files <changed> --no-watch --no-embed` "
            "File checkouts and `--amend` are ignored.",
            [],
        ),
        (
            "`cognirepo list` / `watch --status` see it",
            [],
        ),
        (
            "`cognirepo setup` timed with and without agent CLIs "
            "installed; detection uses `--version`",
            [],
        ),
        (
            "`cognirepo list -n <pid> --stop`, then "
            "`watch --ensure-running`",
            [],
        ),
        (
            "cognirepo org project create team 'app name' "
            "--description 'demo app' --bogus",
            ["cognirepo org project create: --bogus"],
        ),
    ],
)

def test_command_reference_scanner(example, expected, cli_tree):
    assert _invalid_flags_in_references(example, cli_tree) == expected


def test_docs_and_cli_messages_use_supported_command_flags(cli_tree):
    """Check docs and static CLI messages against the real parser."""
    root = DOC.parents[1]
    problems = []

    for path in sorted((root / "docs").rglob("*.md")):
        text = path.read_text(encoding="utf-8")
        for line_number, line in enumerate(text.splitlines(), 1):
            for error in _invalid_flags_in_references(line, cli_tree):
                problems.append(
                    f"{path.relative_to(root)}:{line_number}: {error}"
                )

    # Inspect actual Python string literals, not source comments.
    for path in sorted((root / "interface" / "cli").rglob("*.py")):
        tree = ast.parse(
            path.read_text(encoding="utf-8"),
            filename=str(path),
        )
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
            ):
                continue

            for offset, line in enumerate(node.value.splitlines()):
                for error in _invalid_flags_in_references(line, cli_tree):
                    problems.append(
                        f"{path.relative_to(root)}:"
                        f"{node.lineno + offset}: {error}"
                    )

    assert not problems, (
        "Unsupported flags in documented commands or CLI messages:\n"
        + "\n".join(problems)
    )
