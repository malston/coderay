"""Reverse engineer the product story from the source."""
import shlex
import sys

from pocketflow import Flow

from crawl.core.runner import require_directory, run_analysis
from crawl.core.files import matching
from crawl.core.text import codebase_budget_argument, printable
from crawl.core.preview import Preview, aborts
from crawl.core.drop_advice import MEANINGFUL_SHARE, recommend_excludes, significant_drop
from crawl.core.estimate import Prompt, shell_chars
from .nodes import (DEFAULT_MAX_CHARS, FetchRepo, PainScene, VariantSentence,
                    CompetitivePositioning, SurprisesAndAbsences, bundle,
                    no_source_reason)
# This analysis hand-builds its page from structured data, so it keeps its own
# renderer; crawl.core.render defers to these.
from .render import render_html, render_markdown  # noqa: F401

NAME = "product-intent"
# What the first node reads from the repo; left out of run_state.json on failure.
INPUT_KEYS = frozenset({"codebase"})

ENV_DEFAULTS = {}

def add_arguments(parser):
    parser.add_argument("--include", action="append", default=[],
                        help=".gitignore-style pattern: keep only matching "
                             "paths. Repeatable.")
    parser.add_argument("--exclude", action="append", default=[],
                        help=".gitignore-style pattern: drop matching paths. "
                             "Repeatable.")
    parser.add_argument("--codebase-budget", **codebase_budget_argument(DEFAULT_MAX_CHARS))

def _patterns(args):
    """The --include/--exclude patterns, as lists. `getattr` because the real run
    and the estimate build args from different parsers."""
    return (list(getattr(args, "include", []) or []),
            list(getattr(args, "exclude", []) or []))


def crawl(args):
    """The crawl step, run once and projected two ways by preview and
    prompt_plan. Returns what bundle returns; the shape stays private to this
    analysis (coderay-lfd)."""
    include, exclude = _patterns(args)
    return bundle(args.repo_path, include=include or None,
                  exclude=exclude or None, max_chars=args.codebase_budget)


def preview(args, crawled=None) -> Preview:
    """What the crawl step found, before any LLM call. This is the one crawler
    that counts all three outright: what went in, what the budget dropped, and
    what would not decode. The dropped files are named as well as counted
    (coderay-05w.4). Unreadable files are counted but not named: they never
    became a repo-relative path.

    Past a significant drop, a note recommends a concrete --exclude pattern --
    grounded in the included side of the bundle, not the dropped side: a
    dropped file already cost the budget nothing, so excluding one frees no
    room (coderay-9d0.3)."""
    codebase, stats = crawl(args) if crawled is None else crawled
    notes = []
    if not codebase.strip():
        # The reason names the patterns that produced the empty bundle, so it
        # reads them off args rather than off the bundle it did not get.
        notes.append(aborts(no_source_reason(args.repo_path, *_patterns(args))))
    elif significant_drop(len(stats["dropped_files"]), len(stats["files"]) + len(stats["dropped_files"])):
        # Excluding an already-dropped file frees nothing -- bundle() never
        # spent budget on it. The only files whose exclusion frees room for
        # something currently dropped are files already IN the bundle, so
        # the pattern is grounded in what is included, not what was dropped
        # (coderay-9d0.3; a PR review caught the first version recommending
        # a pattern that would have been a no-op).
        patterns = recommend_excludes(stats["file_chars"])
        total = sum(stats["file_chars"].values())
        top, top_chars = patterns[0] if patterns else (None, 0)
        share = (top_chars / total) if total else 0
        # What is offered is the printable form, and printable collapses
        # whitespace: a directory name holding a newline prints as a pattern
        # that matches nothing. Check the string the user would actually run,
        # not the one recommend_excludes validated (Codex adversarial review).
        shown = printable(top, 200) if top else None
        if shown and matching([shown], stats["file_chars"]) != matching([top], stats["file_chars"]):
            patterns = []
        if patterns and share >= MEANINGFUL_SHARE:
            top = shown
            pct = round(100 * share)
            # A checkable percentage, not "the biggest" -- recommend_excludes
            # never looks at a single-file group, so a dominant lone file
            # would make that superlative false (PR review finding). And a
            # fact, not a command: this ranks by size alone, so on a repo
            # with no obvious junk left, the top group can be the actual
            # source -- excluding it would be actively bad advice, so the
            # judgment call stays with the user (PR review finding).
            notes.append(f"{len(stats['dropped_files']):,} files were dropped by the budget. "
                        f"{top} accounts for {pct}% of what is in the bundle; if it is not "
                        f"essential, --exclude {shlex.quote(top)} would free that room for "
                        "the dropped files.")
        elif patterns:
            # A group of 2+ files exists, but it is too small a share of the
            # bundle to free meaningful room -- distinct from the no-group
            # case below, and from claiming it "would free that room" when
            # it demonstrably would not (second review round finding: a 0%
            # share was still claimed to help).
            notes.append(f"{len(stats['dropped_files']):,} files were dropped by the budget, but "
                        "no directory or extension in the bundle is large enough to free "
                        "meaningful room by excluding it.")
        else:
            notes.append(f"{len(stats['dropped_files']):,} files were dropped by the budget, but "
                        "no directory or extension in the bundle covers more than a single file, "
                        "so there is no pattern worth naming.")
    return {"counts": {"files in the bundle": len(stats["files"]),
                       "dropped by the budget": len(stats["dropped_files"]),
                       "unreadable": stats["unreadable"]},
            "files": {"bundle": stats["files"], "dropped by the budget": stats["dropped_files"]},
            "included": stats["files"], "dropped": stats["dropped_files"],
            "notes": notes}


def sent(shared):
    """What left the machine: every source file the bundle carried whole (coderay-3eu)."""
    return {"files": shared.get("bundle_files", [])}


def init_shared(args):
    return {
        "repo_path": args.repo_path,
        "include": list(getattr(args, "include", []) or []),
        "exclude": list(getattr(args, "exclude", []) or []),
        "codebase_budget": args.codebase_budget,
    }

def build_flow():
    fetch, pain, variant = FetchRepo(), PainScene(), VariantSentence()
    positioning, surprises = CompetitivePositioning(), SurprisesAndAbsences()
    fetch >> pain >> variant >> positioning >> surprises
    return Flow(start=fetch)



def prompt_plan(args, crawled):
    """Four prompts, each carrying the whole bundle once. No overview node here,
    and every count is fixed. None of these templates carries the house style
    slot; each writes its own instructions."""
    from .nodes import PROMPTS_DIR
    codebase, _stats = crawled
    body = len(codebase)
    return [Prompt(t, shell_chars(PROMPTS_DIR, t, ("codebase",)), body, (1, 1))
            for t in ("pain-scene.md", "variant-sentence.md",
                      "competitive-positioning.md", "surprises-and-absences.md")]


def run(args) -> None:
    require_directory(args.repo_path)
    run_analysis(sys.modules[__name__], args)
