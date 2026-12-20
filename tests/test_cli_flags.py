"""The flags the crawl command declares for itself must not collide with an
analysis's own (coderay-878.7).

argparse refuses a duplicate option string when the parser is BUILT, and every
`crawl` invocation builds the parsers for every analysis, preview ones
included. So an analysis declaring --verbose, --count-tokens or --out would
not break only its own subcommand: `crawl --version` would raise. These tests
build each analysis's parsers alone, so a collision names the analysis that
caused it, and pin that the failure is an ArgumentError at construction.
"""
import argparse

import pytest

import crawl.cli as cli
from crawl.analyses import ANALYSES


@pytest.mark.parametrize("name", sorted(ANALYSES))
@pytest.mark.parametrize("previewing", [False, True])
def test_no_analysis_declares_a_flag_the_command_owns(name, previewing, monkeypatch):
    monkeypatch.setattr(cli, "ANALYSES", {name: ANALYSES[name]})
    cli._add_analysis_parsers(argparse.ArgumentParser().add_subparsers(), previewing)


class _Declares:
    """An analysis whose add_arguments declares one flag the command owns."""
    def __init__(self, flag):
        self.flag = flag

    def add_arguments(self, parser):
        parser.add_argument(self.flag, action="store_true")


@pytest.mark.parametrize("flag,previewing", [("--verbose", True), ("--count-tokens", True),
                                             ("--out", False)])
def test_a_colliding_flag_fails_when_the_parser_is_built(flag, previewing, monkeypatch):
    monkeypatch.setattr(cli, "ANALYSES", {"fake": _Declares(flag)})
    with pytest.raises(argparse.ArgumentError, match=flag):
        cli._add_analysis_parsers(argparse.ArgumentParser().add_subparsers(), previewing)
