"""Mine the business rules out of the code into cited Given/When/Then cards.

Three lens passes over one cached bundle (calculations, validations and
eligibility, state and lifecycle) return candidate rules, each naming its file
and quoting the lines it rests on. Crawl finds each quote in the text the model
was sent and computes file:line itself, so a citation is never the model's own
number, and a rule whose quote is not there is dropped and counted
(coderay-ful.1). The model to study was the code-modernization plugin's
extract-rules workflow; this keeps its lenses and card fields and replaces its
referee agents with the deterministic quote check.
"""
import sys

from pocketflow import Flow

from crawl.core import Counts, OverviewNode
from crawl.core.drop_advice import drop_note, significant_drop
from crawl.core.estimate import Prompt, bundle_shell_chars, cached_prefix_chars, overview_prompt
from crawl.core.preview import Preview, aborts
from crawl.core.render import Section, Theme, esc, md
from crawl.core.runner import repo_name_of, require_directory, run_analysis
from crawl.core.text import (add_pattern_arguments, codebase_budget_argument,
                             pattern_flags, pattern_record, unmatched_notes)
from .nodes import (LENSES, TEMPLATE, ExtractRules, FetchCode, VerifyRules, lens_prompt,
                    no_source_reason)
from .rules_crawl import DEFAULT_MAX_CHARS, bundle
from .verify import CATEGORIES

NAME = "rules"
# What the first node reads from the repo; left out of run_state.json on failure.
INPUT_KEYS = frozenset({"codebase", "file_texts"})

ENV_DEFAULTS = {"LLM_MAX_OUTPUT_TOKENS": "32768"}


def _skip(label):
    return lambda shared: f"none found &mdash; no {label} rule's citation resolved"


def _md_skip(label):
    return lambda shared: f"_None found: no {label} rule's citation resolved._\n"


SECTIONS = [
    Section("01", "Calculations", "formulas, rates and thresholds, each cited to its lines",
            "calc", 460, "calculation_md", when_empty="skip-note",
            skip_note=_skip("calculation"), md_skip_note=_md_skip("calculation")),
    Section("02", "Validations and eligibility", "what is checked, and what a pass or a fail does",
            "valid", 460, "validation_md", when_empty="skip-note",
            skip_note=_skip("validation"), md_skip_note=_md_skip("validation")),
    Section("03", "State and lifecycle", "the states, the transitions and what fires on each",
            "state", 460, "lifecycle_md", when_empty="skip-note",
            skip_note=_skip("lifecycle"), md_skip_note=_md_skip("lifecycle")),
    Section("04", "Needs a subject-matter expert", "every rule below High confidence, with its question",
            "sme", 420, "sme_md", when_empty="skip-note",
            skip_note=lambda shared: "none &mdash; every rule is High confidence",
            md_skip_note=lambda shared: "_None: every rule is High confidence._\n"),
]


def _dropped_sentence(shared):
    dropped = shared.get("rules_dropped") or {}
    lost = sum(dropped.values())
    if not lost:
        return ""
    reasons = ", ".join(f"{n} {why}" for why, n in sorted(dropped.items()))
    return f" {lost} candidate rule{'s were' if lost != 1 else ' was'} dropped ({reasons})."


def _footer(shared):
    rules = shared.get("rules", [])
    return (f"{len(rules)} rules from {len(shared.get('bundle_files', []))} source files, "
            "each cited to lines crawl found in the file itself."
            + esc(_dropped_sentence(shared)))


def _subtitle(shared):
    welcome = (shared.get("overview") or {}).get("welcome", "")
    return md(welcome) or "The business rules in the code, each one cited."


def _md_preamble(shared):
    sentence = _dropped_sentence(shared).strip()
    return f"_{sentence}_\n" if sentence else ""


THEME = Theme(
    title_suffix="rules", eyebrow="Business rules",
    accent="#b45309", accent_soft="#fff7ed",
    hero_from="#431407", hero_to="#1c0a03",
    eyebrow_color="#fdba74", eyebrow_bar="#fb923c",
    sub_color="#fde7cf", card_top_from="#fffaf5",
    subtitle=_subtitle, footer=_footer, md_preamble=_md_preamble,
)


def add_arguments(parser):
    add_pattern_arguments(parser)
    parser.add_argument("--codebase-budget", **codebase_budget_argument(DEFAULT_MAX_CHARS))


def crawl(args):
    """The crawl step, run once and projected two ways by preview and
    prompt_plan; the shape stays private to this analysis (coderay-lfd)."""
    include, exclude = pattern_flags(args)
    return bundle(args.repo_path, include=include, exclude=exclude, max_chars=args.codebase_budget)


def preview(args, crawled=None) -> Preview:
    """What the crawl found, before any LLM call: the source files bundled and
    the ones the budget dropped, named."""
    codebase, stats = crawl(args) if crawled is None else crawled
    notes = unmatched_notes(stats["unmatched_patterns"])
    if not codebase.strip():
        notes.append(aborts(no_source_reason(args.repo_path, *pattern_flags(args))))
    elif significant_drop(len(stats["dropped_files"]), len(stats["files"])):
        notes.append(drop_note(stats["dropped_files"], stats["file_chars"]))
    return {"counts": {"source files in the bundle": len(stats["files"]),
                       "dropped by the budget": len(stats["dropped_files"]),
                       "unreadable": stats["unreadable"]},
            "files": {"bundle": stats["files"], "dropped by the budget": stats["dropped_files"]},
            "included": stats["files"], "dropped": stats["dropped_files"], "notes": notes}


def sent(shared):
    """What left the machine: the source files the bundle carried whole, and
    the pattern flags that narrowed the walk."""
    return {"files": shared.get("bundle_files", []), **pattern_record(shared)}


def init_shared(args):
    include, exclude = pattern_flags(args)
    return {"repo_path": args.repo_path, "include": include, "exclude": exclude,
            "codebase_budget": args.codebase_budget, "redactions": Counts()}


def build_flow():
    fetch = FetchCode()
    lenses = [ExtractRules(c) for c in CATEGORIES]
    verify, overview = VerifyRules(), OverviewNode(overview_spec)
    node = fetch
    for lens in lenses:
        node = node >> lens
    node >> verify >> overview
    return Flow(start=fetch)


def overview_spec(shared):
    """The analysis-specific bits the shared OverviewNode needs."""
    name = repo_name_of(shared["repo_path"]) or shared["repo_path"]
    rules = shared.get("rules", [])
    by = {c: sum(1 for r in rules if r["category"] == c) for c in CATEGORIES}
    return {
        "name": name,
        "what": "the business rules locked in a codebase, as testable Given/When/Then cards",
        "sections": [(LENSES[c][0], LENSES[c][1]) for c in CATEGORIES]
                    + [("Needs a subject-matter expert", "the rules below High confidence and the question each raises")],
        "facts": (f"{len(rules)} rules: {by['calculation']} calculations, {by['validation']} "
                  f"validations, {by['lifecycle']} lifecycle. "
                  f"{sum(1 for r in rules if str(r.get('priority', '')).upper() == 'P0')} are P0."),
    }


def sample_text(crawled):
    """The repository text a token count samples."""
    codebase, _stats = crawled
    return codebase


def prompt_plan(args, crawled):
    """Three lens prompts over one bundle, then the overview. Every count is
    fixed; VerifyRules makes no call."""
    codebase, _stats = crawled
    body = len(codebase)
    # Each lens fills the same template differently, so each is sized from its
    # own filled text, plus the boundary bundle_first puts around the bundle.
    return [Prompt(f"{TEMPLATE} ({c})", len(lens_prompt(c)) + bundle_shell_chars(),
                   body, (1, 1), cached_chars=cached_prefix_chars(body))
            for c in CATEGORIES] + [overview_prompt()]


def run(args) -> None:
    require_directory(args.repo_path)
    run_analysis(sys.modules[__name__], args)
