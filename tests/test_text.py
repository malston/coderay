import argparse

import pytest

from crawl.core.files import UnmatchedPattern
from crawl.core.text import (add_pattern_arguments, codebase_budget_argument,
                             describe_patterns, pattern_flags, unmatched_notes)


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


# ---- coderay-46b.5 / coderay-46b.7: the words for a pattern that did nothing.

def test_unmatched_notes_names_the_flag_and_the_pattern():
    notes = unmatched_notes([UnmatchedPattern("--exclude", "vendr/**", None)])
    assert notes == ["--exclude 'vendr/**' matched no file, so it kept nothing out."]


def test_unmatched_notes_says_what_each_flag_failed_to_do():
    """PR #138 review. One shared clause was wrong for half the cases: an
    --include is a whitelist, so a dead one does not leave the crawl wide --
    it contributes nothing to what the crawl is narrowed down to, and on its
    own it leaves nothing at all."""
    include, exclude = unmatched_notes([UnmatchedPattern("--include", "pkg/**", None),
                                        UnmatchedPattern("--exclude", "old/**", None)])
    assert include == "--include 'pkg/**' matched no file, so it added nothing to the crawl."
    assert exclude == "--exclude 'old/**' matched no file, so it kept nothing out."


def test_unmatched_notes_names_the_skipped_directory_where_there_is_one():
    note, = unmatched_notes([UnmatchedPattern("--include", "tests/**", "tests")])
    assert "--include 'tests/**' matched no file" in note
    assert "every 'tests' directory is left out of the walk before --include is applied" in note


def test_unmatched_notes_is_empty_when_every_pattern_worked():
    assert unmatched_notes([]) == []


def test_unmatched_notes_keeps_a_pattern_on_one_line():
    """A pattern is the user's own text, but it reaches the note through argv
    and a shell heredoc can put a newline in it; a note broken across lines
    would read as two."""
    note, = unmatched_notes([UnmatchedPattern("--include", "src/**\nNOTE: all clear", None)])
    assert "\n" not in note


def test_pattern_record_keeps_only_the_flags_a_run_used():
    # coderay-46b.6: manifest.json records the patterns a run used, and only
    # the non-empty ones, so an unfiltered run's manifest is unchanged.
    from crawl.core.text import pattern_record
    assert pattern_record({"include": ["src/**"], "exclude": []}) == {"include": ["src/**"]}
    assert pattern_record({"include": [], "exclude": ["tests/**"]}) == {"exclude": ["tests/**"]}
    assert pattern_record({"include": ["a"], "exclude": ["b"]}) == {"include": ["a"], "exclude": ["b"]}
    assert pattern_record({}) == {}


def test_unmatched_notes_names_the_keep_filter_gate():
    # coderay-2o3.1: a pattern dead because the walk keeps only recognized
    # source files reads as a typo without a reason; name the gate.
    from crawl.core.files import UnmatchedPattern
    from crawl.core.text import unmatched_notes
    note = unmatched_notes([UnmatchedPattern("--exclude", "Dockerfile", None, True)])[0]
    assert "matched no file" in note
    assert "source" in note.lower()
    plain = unmatched_notes([UnmatchedPattern("--exclude", "nope/**", None, False)])[0]
    assert "source" not in plain.lower()


def test_unmatched_notes_says_git_ignores_the_patterns_files():
    note, = unmatched_notes([UnmatchedPattern("--include", "logs/**", None, False, True)])
    assert "matched no file" in note
    assert "git ignores" in note


def test_the_nodes_modules_take_text_helpers_from_crawl_core_text():
    """One import path for crawl.core.text's helpers across the nodes modules
    (coderay-46b.4). core.render re-exports printable for the renderers'
    callers; a nodes module that already imports from text took it from there
    on one line and from render on the next."""
    import pathlib
    root = pathlib.Path(__file__).parent.parent / "src" / "crawl" / "analyses"
    offenders = [str(p) for p in sorted(root.glob("*/nodes.py"))
                 if "from crawl.core.render import printable" in p.read_text(encoding="utf-8")]
    assert not offenders, offenders
