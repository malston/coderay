import argparse

import pytest

from crawl.core.text import (add_pattern_arguments, codebase_budget_argument,
                             describe_patterns, pattern_flags)


def _parse(argv, monkeypatch, default=650_000, env=None):
    monkeypatch.delenv("CODEBASE_BUDGET", raising=False)
    if env is not None:
        monkeypatch.setenv("CODEBASE_BUDGET", env)
    parser = argparse.ArgumentParser(prog="crawl x")
    parser.add_argument("--codebase-budget", **codebase_budget_argument(default))
    return parser.parse_args(argv)


def test_defaults_to_the_given_default(monkeypatch):
    assert _parse([], monkeypatch, default=500_000).codebase_budget == 500_000


def test_env_var_applies_when_the_flag_is_absent(monkeypatch):
    assert _parse([], monkeypatch, env="2000000").codebase_budget == 2_000_000


def test_an_empty_env_var_means_unset(monkeypatch):
    assert _parse([], monkeypatch, default=900_000, env="").codebase_budget == 900_000


def test_flag_wins_over_the_env_var(monkeypatch):
    args = _parse(["--codebase-budget", "300"], monkeypatch, env="2000000")
    assert args.codebase_budget == 300


@pytest.mark.parametrize("bad", ["abc", "1.5", "0", "-7"])
def test_rejects_a_bad_flag_value_at_parse_time(monkeypatch, capsys, bad):
    with pytest.raises(SystemExit) as e:
        _parse(["--codebase-budget", bad], monkeypatch)
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert "--codebase-budget" in err and "CODEBASE_BUDGET" in err and repr(bad) in err


def test_rejects_a_bad_env_value_at_parse_time(monkeypatch, capsys):
    with pytest.raises(SystemExit) as e:
        _parse([], monkeypatch, env="lots")
    assert e.value.code == 2
    assert "CODEBASE_BUDGET" in capsys.readouterr().err


def _patterns_parser():
    parser = argparse.ArgumentParser(prog="crawl x")
    add_pattern_arguments(parser)
    return parser


@pytest.mark.parametrize("flag", ["--include", "--exclude"])
def test_an_invalid_pattern_is_refused_at_parse_time_naming_the_flag(capsys, flag):
    """PR #130 review. pathspec raises on a pattern ending in a lone backslash;
    unguarded, that surfaced as a traceback from inside the crawl, after tour had
    already made its output directory, and never named the flag."""
    with pytest.raises(SystemExit):
        _patterns_parser().parse_args([flag, "foo\\"])
    err = capsys.readouterr().err
    assert f"argument {flag}" in err
    assert "foo\\" in err


def test_valid_patterns_parse_repeatably():
    args = _patterns_parser().parse_args(["--include", "src/**", "--include", "*.go",
                                          "--exclude", "a[bc]/**"])
    assert pattern_flags(args) == (["src/**", "*.go"], ["a[bc]/**"])


def test_pattern_flags_gives_empty_lists_for_a_namespace_without_them():
    assert pattern_flags(argparse.Namespace()) == ([], [])


@pytest.mark.parametrize("include,exclude,expected", [
    (["src/**"], [], "include=['src/**'], exclude=none"),
    ([], ["vendor/**"], "include=all, exclude=['vendor/**']"),
    (["a"], ["b"], "include=['a'], exclude=['b']"),
    ([], [], "include=all, exclude=none"),
])
def test_describe_patterns_names_each_side(include, exclude, expected):
    assert describe_patterns(include, exclude) == expected
