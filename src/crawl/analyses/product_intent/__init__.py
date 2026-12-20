"""Reverse engineer the product story from the source."""
import sys

from pocketflow import Flow

from crawl.core import Counts
from crawl.core.runner import require_directory, run_analysis
from crawl.core.text import (add_pattern_arguments, codebase_budget_argument,
                             pattern_flags, pattern_record, unmatched_notes)
from crawl.core.preview import Preview, aborts
from crawl.core.drop_advice import drop_note, significant_drop
from crawl.core.estimate import Prompt, cached_prefix_chars, shell_chars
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
    add_pattern_arguments(parser)
    parser.add_argument("--codebase-budget", **codebase_budget_argument(DEFAULT_MAX_CHARS))


def crawl(args):
    """The crawl step, run once and projected two ways by preview and
    prompt_plan. Returns what bundle returns; the shape stays private to this
    analysis (coderay-lfd)."""
    include, exclude = pattern_flags(args)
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
    # First, because a pattern that matched nothing explains both branches
    # below: an empty bundle and a drop the user meant to have steered.
    notes = unmatched_notes(stats["unmatched_patterns"])
    if not codebase.strip():
        # The reason names the patterns that produced the empty bundle, so it
        # reads them off args rather than off the bundle it did not get.
        notes.append(aborts(no_source_reason(args.repo_path, *pattern_flags(args))))
    elif significant_drop(len(stats["dropped_files"]), len(stats["files"])):
        # Excluding an already-dropped file frees nothing -- bundle() never
        # spent budget on it. The only files whose exclusion frees room for
        # something currently dropped are files already IN the bundle, so the
        # pattern is grounded in what is included, not what was dropped
        # (coderay-9d0.3; a PR review caught the first version recommending a
        # pattern that would have been a no-op). Shared with every other
        # analysis that can offer a pattern (coderay-0u7.3).
        notes.append(drop_note(stats["dropped_files"], stats["file_chars"]))
    return {"counts": {"files in the bundle": len(stats["files"]),
                       "dropped by the budget": len(stats["dropped_files"]),
                       "unreadable": stats["unreadable"]},
            "files": {"bundle": stats["files"], "dropped by the budget": stats["dropped_files"]},
            "included": stats["files"], "dropped": stats["dropped_files"],
            "notes": notes}


def sent(shared):
    """What left the machine: every source file the bundle carried whole
    (coderay-3eu), and the pattern flags that narrowed the walk (coderay-46b.6)."""
    return {"files": shared.get("bundle_files", []), **pattern_record(shared)}


def init_shared(args):
    include, exclude = pattern_flags(args)
    return {
        "repo_path": args.repo_path,
        "include": include,
        "exclude": exclude,
        "codebase_budget": args.codebase_budget,
        "redactions": Counts(),
    }

def build_flow():
    fetch, pain, variant = FetchRepo(), PainScene(), VariantSentence()
    positioning, surprises = CompetitivePositioning(), SurprisesAndAbsences()
    fetch >> pain >> variant >> positioning >> surprises
    return Flow(start=fetch)



def sample_text(crawled):
    """The repository text a token count samples."""
    codebase, _stats = crawled
    return codebase


def prompt_plan(args, crawled):
    """Four prompts, each carrying the whole bundle once. No overview node here,
    and every count is fixed. None of these templates carries the house style
    slot; each writes its own instructions."""
    from .nodes import PROMPTS_DIR
    codebase, _stats = crawled
    body = len(codebase)
    return [Prompt(t, shell_chars(PROMPTS_DIR, t, (), bundled=True), body, (1, 1),
                   cached_chars=cached_prefix_chars(body))
            for t in ("pain-scene.md", "variant-sentence.md",
                      "competitive-positioning.md", "surprises-and-absences.md")]


def run(args) -> None:
    require_directory(args.repo_path)
    run_analysis(sys.modules[__name__], args)
