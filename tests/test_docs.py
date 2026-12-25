"""docs/configuration.md holds every setting and flag, and the links in the
README, CONTRIBUTING.md and docs/ point at files and headings that exist.
"""
import argparse
import pathlib
import re

import pytest

from crawl.analyses import ANALYSES
from crawl.core.env import DOTENV_SETTINGS
from test_skill_links import links, prose

REPO = pathlib.Path(__file__).parent.parent
CONFIGURATION = REPO / "docs" / "configuration.md"
LINKED = [REPO / "README.md", REPO / "CONTRIBUTING.md", *sorted((REPO / "docs").glob("*.md"))]
# Declared in crawl/cli.py rather than by an analysis.
CLI_FLAGS = {"--out", "--verbose", "--count-tokens"}


def _table_rows():
    """The cells of every table row in docs/configuration.md."""
    text = CONFIGURATION.read_text(encoding="utf-8")
    return [[cell.strip() for cell in line.strip().strip("|").split("|")]
            for line in text.splitlines() if line.startswith("|")]


def _named_in_first_cells(pattern):
    """Every match of `pattern` at the start of a code span in a row's first cell."""
    return {name for row in _table_rows() for name in re.findall(f"`({pattern})", row[0])}


def _parser(analysis):
    parser = argparse.ArgumentParser(add_help=False)
    analysis.add_arguments(parser)
    return parser


def test_every_setting_has_a_row():
    assert set(DOTENV_SETTINGS) - _named_in_first_cells(r"[A-Z][A-Z_]+") == set()


def test_every_flag_has_a_row():
    declared = {option for analysis in ANALYSES.values()
                for option in _parser(analysis)._option_string_actions}
    assert (declared | CLI_FLAGS) - _named_in_first_cells(r"--[a-z-]+") == set()


def test_every_budget_default_is_on_the_row_of_its_analysis(monkeypatch):
    # The flag's default is read from this variable when it is set.
    monkeypatch.delenv("CODEBASE_BUDGET", raising=False)
    declared = {f"`{name}`": f"{int(default):,}" for name, analysis in ANALYSES.items()
                if (default := _parser(analysis).get_default("codebase_budget"))}
    assert declared, "no analysis declares --codebase-budget, so this test checked nothing"
    documented = {row[0]: row[1] for row in _table_rows() if row[0] in declared and len(row) == 2}
    assert documented == declared


def _anchors(path):
    """The anchor GitHub gives each heading of a Markdown file."""
    headings = re.findall(r"^#{1,6} +(.+?) *$", prose(path.read_text(encoding="utf-8")), re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in headings}


@pytest.mark.parametrize("path", LINKED, ids=lambda p: p.name)
def test_every_relative_link_and_anchor_resolves(path):
    dead = []
    for link in links(path.read_text(encoding="utf-8")):
        if "://" in link or link.startswith("mailto:"):
            continue
        name, _, anchor = link.partition("#")
        target = (path.parent / name).resolve() if name else path
        if not (target.is_relative_to(REPO) and target.exists()):
            dead.append(f"{link} (no such file)")
        # A line anchor into a source file, such as nodes.py#L36, is not a heading.
        elif anchor and target.suffix == ".md" and anchor not in _anchors(target):
            dead.append(f"{link} (no such heading)")
    assert not dead, f"dead links in {path.name}:\n" + "\n".join(dead)
