"""Model text made safe for the terminal.

Lives apart from the renderer so the LLM layer can use it in its own error
messages without importing the renderer, which imports the LLM layer.
"""
import argparse
import os
import unicodedata

from .files import matching


def _is_visible(ch):
    # Cc is the control characters (C0, DEL, C1); Cf the format characters
    # (bidi overrides, zero-width joiners), which reorder or hide what follows.
    return unicodedata.category(ch) not in ("Cc", "Cf") or ch in " \t\n\r"


def printable(text, limit):
    """Model text for the terminal: control and format characters removed,
    whitespace collapsed, cut to `limit`, so a reply cannot move the cursor,
    reverse the line or fake a line of the run's own output."""
    return " ".join("".join(ch for ch in str(text or "") if _is_visible(ch)).split())[:limit]


def positive_int(raw):
    """A positive whole number from a knob's text (a flag or an environment
    variable). Raises ValueError with the reason; the caller wraps it in the
    error type its setting deserves."""
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        raise ValueError(f"{raw!r} is not a positive whole number")
    return n


def codebase_budget_argument(default):
    """Keyword arguments for an analysis's --codebase-budget flag: a positive
    whole number of characters, defaulting to the CODEBASE_BUDGET environment
    variable, else `default`. argparse runs the type callable over a string
    default too, so a bad CODEBASE_BUDGET in the environment fails at parse
    time with the same message as a bad flag."""
    def _type(value):
        try:
            return positive_int(value)
        except ValueError as e:
            raise argparse.ArgumentTypeError(
                f"{e} of characters (--codebase-budget or the CODEBASE_BUDGET "
                "environment variable)") from None
    return {
        "type": _type,
        "default": os.environ.get("CODEBASE_BUDGET") or str(default),
        "help": ("characters of selected source sent to the model. Default: the "
                  f"CODEBASE_BUDGET environment variable, else {default:,}"),
    }


def _pattern(value):
    """A .gitignore-style pattern, compiled the way list_files compiles it, so a
    pattern pathspec cannot parse is refused here, naming its flag, rather than
    surfacing as a traceback from inside the crawl (PR #130 review)."""
    try:
        matching([value], ())
    except ValueError as e:
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a valid .gitignore-style pattern ({e})") from None
    return value


def add_pattern_arguments(parser):
    """--include and --exclude, for an analysis whose crawl walks the repository
    through list_files. Declared once so every analysis that takes them words
    them the same way."""
    parser.add_argument("--include", action="append", default=[], type=_pattern,
                        help=".gitignore-style pattern: keep only matching "
                             "paths. Repeatable.")
    parser.add_argument("--exclude", action="append", default=[], type=_pattern,
                        help=".gitignore-style pattern: drop matching paths. "
                             "Repeatable.")


def pattern_flags(args):
    """The --include/--exclude patterns, as lists. `getattr` because a Namespace
    built by hand, as the tests build them, may carry neither."""
    return (list(getattr(args, "include", []) or []),
            list(getattr(args, "exclude", []) or []))


def pattern_record(shared):
    """The pattern flags a run used, for an analysis's sent() and so manifest.json
    (coderay-46b.6). Only the non-empty flags: an unfiltered run's manifest stays
    as it was, and the key's presence marks that a filter narrowed the walk."""
    record = {}
    for flag in ("include", "exclude"):
        patterns = shared.get(flag) or []
        if patterns:
            record[flag] = list(patterns)
    return record


#: What each flag failed to do, having matched nothing. The two are opposites
#: and one clause cannot serve both: --include is a whitelist, so a dead one
#: contributes nothing to what the crawl is narrowed down to and on its own
#: leaves nothing at all; --exclude is a blacklist, so a dead one holds nothing
#: back and the run pays for everything the user meant to cut (PR #138 review).
_FAILED_TO = {"--include": "added nothing to the crawl",
              "--exclude": "kept nothing out"}


def unmatched_notes(unmatched):
    """One line per pattern that matched no file, from list_files' `unmatched`.

    A typo compiles as happily as a working pattern, so a dead --exclude sends
    the whole repository at full price, and a dead --include narrows the crawl
    further than the user asked or, on its own, stops the run with no reason
    given (coderay-46b.5). The words live here, beside describe_patterns, so
    the previews and the refusals of all three analyses say the same thing.

    The pattern prints through repr: it arrives from argv, and one carrying a
    newline would otherwise read as two lines, the second of them forged.
    """
    notes = []
    for flag, pattern, skipped, filtered, ignored in unmatched:
        note = f"{flag} {pattern!r} matched no file, so it {_FAILED_TO[flag]}."
        if skipped:
            # coderay-46b.7: the walk prunes skip_dirs before --include is
            # applied, so the pattern never had a file to be shown.
            note += (f" And it never could: every {skipped!r} directory is left out of "
                     f"the walk before {flag} is applied.")
        elif filtered:
            # coderay-2o3.1: the file exists on disk, but the walk keeps only
            # recognized source files, so this pattern's target was left out
            # before the pattern ran.
            note += (" And it never could: the walk keeps only recognized source files, "
                     f"so this pattern's files are left out before {flag} is applied.")
        elif ignored:
            # agent-projects-s240: the files exist, but git ignores them and
            # the walk leaves out what git ignores.
            note += (" And it never could: git ignores this pattern's files, and the walk "
                     f"leaves out what git ignores before {flag} is applied.")
        notes.append(note)
    return notes


def describe_patterns(include, exclude):
    """The patterns a crawl ran with, for a message explaining why it found
    nothing. When the run had patterns, one that matched nothing is the likelier
    cause; with none, the message says so (include=all, exclude=none)."""
    return f"include={include or 'all'}, exclude={exclude or 'none'}"
