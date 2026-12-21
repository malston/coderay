"""Read a backend as the six layers every request flows through."""

import sys

from pocketflow import Flow

from crawl.core import Counts, OverviewNode, citations
from crawl.core.nodes import CheckCitations
from crawl.core.render import Section, Theme, esc
from crawl.core.runner import repo_name_of, require_directory, run_analysis
from crawl.core.text import (add_pattern_arguments, codebase_budget_argument,
                             pattern_flags, pattern_record, unmatched_notes)
from crawl.core.drop_advice import drop_note, significant_drop
from crawl.core.preview import Preview, aborts
from crawl.core.estimate import Prompt, cached_prefix_chars, overview_prompt, shell_chars
from .backend_crawl import DEFAULT_MAX_CHARS, LAYERS, SKIP_DIRS, SRC_EXT, build_bundle
from crawl.core import patterns
from .nodes import BuildBundle, Pipeline, LayerCode, Trace, empty_bundle_reason

NAME = "backend"
# What the first node reads from the repo; left out of run_state.json on failure.
INPUT_KEYS = frozenset({"codebase"})

# The pipeline and layer-code passes emit a card per layer with code excerpts,
# which is more output than the default cap allows.
ENV_DEFAULTS = {"LLM_MAX_OUTPUT_TOKENS": "32768"}

SECTIONS = [
    Section("01", "The pipeline",
            "route · middleware · handler · service · database · response",
            "pipe", 400, "pipeline_md"),
    Section("02", "The code",
            "only the layers the team built in a non-standard way",
            "code", 520, "layercode_md"),
    Section("03", "The trace",
            "one request, all six layers, and where state changes",
            "trace", 460, "trace_md"),
]

def _subtitle(shared):
    from crawl.core.render import md
    welcome = (shared.get("overview") or {}).get("welcome", "")
    endpoint = shared.get("trace_endpoint", "")
    return md(welcome) or (
        f"Every request flows through the same six layers. Core endpoint: {md(endpoint)}"
        if endpoint else "Every backend request flows through the same six layers.")

def _hero_prefix(shared):
    diagram = shared.get("pipeline_diagram", "")
    if not diagram:
        return ""
    return ('    <section class="hero-diagram">\n'
            '      <div class="hero-diagram-cap">The request pipeline &mdash; six layers, every time</div>\n'
            f'      <div class="diagram"><pre class="mermaid">{esc(diagram)}</pre></div>\n'
            '    </section>\n')

def _footer(shared):
    c = shared.get("layer_counts", {})
    base = (f"Read as six layers &middot; {c.get('route', 0)} routes &middot; "
            f"{c.get('handler', 0)} handlers &middot; {c.get('service', 0)} services "
            f"&middot; {c.get('database', 0)} models.")
    if pattern_record(shared):
        base += " Counts are for a filtered walk; see manifest.json for the patterns."
    return base + patterns.footer_note(shared) + citations.footer_note(shared)

def _md_preamble(shared):
    endpoint = shared.get("trace_endpoint")
    return ((f"_Core endpoint: {endpoint}_\n" if endpoint else "") + patterns.md_note(shared)
            + citations.md_note(shared))

THEME = Theme(
    title_suffix="backend", eyebrow="Backend",
    accent="#4f46e5", accent_soft="#eef2ff",
    hero_from="#1e1b4b", hero_to="#0f0d2b",
    eyebrow_color="#a5b4fc", eyebrow_bar="#818cf8",
    sub_color="#d6d8f5", card_top_from="#fafaff",
    subtitle=_subtitle, footer=_footer, md_preamble=_md_preamble,
    hero_prefix=_hero_prefix,
)

def sent(shared):
    """What left the machine: the source files whose text reached the bundle
    (coderay-3eu), and the pattern flags that narrowed the walk (coderay-46b.6)."""
    return patterns.sent_paths(shared, {"files": shared.get("bundle_files", []),
                                        **pattern_record(shared)})


def crawl(args):
    """The crawl step, run once and projected two ways by preview and
    prompt_plan. Returns what build_bundle returns; the shape stays private to
    this analysis (coderay-lfd)."""
    include, exclude = pattern_flags(args)
    bundle, stats = build_bundle(args.repo_path, max_chars=args.codebase_budget,
                                 include=include, exclude=exclude)
    # The paths a pattern call would list, when a real run would make one: no
    # model call here (coderay-ful.6).
    stats["pattern_paths"] = (
        patterns.walk_paths(args.repo_path, keep_ext=SRC_EXT, skip_dirs=SKIP_DIRS,
                            keep_names=frozenset(), include=include, exclude=exclude)
        if getattr(args, "propose_patterns", False) and not stats["counts"] else None)
    return bundle, stats


def preview(args, crawled=None) -> Preview:
    """What the crawl step found, before any LLM call. A file can match a layer
    and still not reach the bundle: it can be empty, unreadable, past the budget,
    or past its layer's sample cap (PER_LAYER_SAMPLE, applied to handler, service
    and database). So the matched counts sit beside the bundle
    count, never instead of it.

    `dropped` is those four outcomes as one set, not bucketed by reason: a user
    steering the budget acts on which files missed it, not on why.

    The --exclude advice counts only the budget's own cuts, which is a smaller
    set: a file held out by its layer's sample cap, or one with no text, stays
    out at any budget (coderay-0u7.3). That set is smaller again than every
    file the budget kept out, because `build_bundle` trims it to the room each
    layer's sample still has -- past that, the cap is what holds a file out
    however much budget arrives.

    Whether a candidate would help is measured rather than reasoned about: the
    crawl runs again with the pattern applied, and the candidate is offered
    only if a cut file actually returns and the bundle is no smaller. Each
    layer takes an equal share of what is left when its turn comes, so
    removing a layer changes the arithmetic for every layer after it, and no
    rule over the bundle can predict the result (coderay-46b.17)."""
    bundle, stats = crawl(args) if crawled is None else crawled
    counts = {"files in the bundle": len(stats["files"]),
              # The note is sized from this set, so it needs a count and a list
              # of its own: a reader given only the larger matched-but-not-
              # bundled group cannot tell which files the note means, and the
              # preview contract says a count and its list cannot disagree
              # (PR #133 review).
              "files dropped by the budget": len(stats["budget_cut"])}
    counts.update({f"matched as {layer}": stats["counts"].get(layer, 0) for layer in LAYERS})
    # First, because a pattern that matched nothing explains both branches
    # below: an empty bundle and a drop the user meant to have steered.
    notes = unmatched_notes(stats["unmatched_patterns"])
    if not bundle.strip() and stats.get("pattern_paths") is not None:
        notes.append(patterns.preview_note(len(stats["pattern_paths"])))
    elif not bundle.strip():
        notes.append(aborts(empty_bundle_reason(stats["counts"], *pattern_flags(args))))
    elif significant_drop(len(stats["budget_cut"]), len(stats["files"])):
        include, exclude = pattern_flags(args)

        def helps(pattern):
            """Whether excluding this leaves the model with more than it has.

            Measured rather than reasoned about: each layer takes an equal
            share of what is left when its turn comes, so removing a layer
            changes the arithmetic for every layer after it, and the freed
            characters can buy fewer, larger files. One more crawl, no LLM
            call and no network, on the estimate path only -- a real run
            prints a pointer to this command rather than repeating the search
            (PR #133 round 3)."""
            _, after = build_bundle(args.repo_path, max_chars=args.codebase_budget,
                                    include=include, exclude=[*exclude, pattern])
            # Two conditions, because either alone can be satisfied by a trade
            # that helps nobody. A cut file has to actually come back, since
            # budget_cut also falls when the excluded files simply leave the
            # pool; and the bundle may not end up smaller, since the freed
            # characters can buy fewer, larger files. Equal is enough: swapping
            # excluded files for cut ones at the same count is what the note
            # offers.
            rescued = set(stats["budget_cut"]) & set(after["files"])
            return bool(rescued) and len(after["files"]) >= len(stats["files"])

        notes.append(drop_note(stats["budget_cut"], stats["file_chars"], helps=helps))
    return {"counts": counts,
            "files": {"bundle": stats["files"],
                      "matched but not bundled": stats["dropped_files"],
                      "dropped by the budget": stats["budget_cut"]},
            "included": stats["files"], "dropped": stats["dropped_files"],
            "notes": notes}



def init_shared(args):
    include, exclude = pattern_flags(args)
    return {"repo_path": args.repo_path, "codebase_budget": args.codebase_budget,
            "include": include, "exclude": exclude,
            "propose_patterns": getattr(args, "propose_patterns", False), "redactions": Counts()}

def build_flow():
    bundle, pipeline = BuildBundle(), Pipeline()
    layercode, trace = LayerCode(), Trace()
    overview = OverviewNode(overview_spec)
    check = CheckCitations([s.key for s in SECTIONS])
    bundle >> pipeline >> layercode >> trace >> check >> overview
    return Flow(start=bundle)

def overview_spec(shared):
    name = repo_name_of(shared["repo_path"]) or shared["repo_path"]
    c = shared.get("layer_counts", {})
    return {
        "name": name,
        "what": "a backend as the six layers every request flows through",
        "sections": [
            ("The pipeline", "the six layers every request flows through, with a count for each"),
            ("The code", "the one or two layers the team built in an unusual way, worth reading closely"),
            ("The trace", "one real request walked through all six layers, and where its data becomes durable"),
        ],
        "facts": (f"Core endpoint: {shared.get('trace_endpoint', '')}. "
                  f"Layer file counts — route {c.get('route', 0)}, middleware {c.get('middleware', 0)}, "
                  f"handler {c.get('handler', 0)}, service {c.get('service', 0)}, "
                  f"database {c.get('database', 0)}, response {c.get('response', 0)}."),
    }

def add_arguments(parser) -> None:
    add_pattern_arguments(parser)
    parser.add_argument("--codebase-budget", **codebase_budget_argument(DEFAULT_MAX_CHARS))
    parser.add_argument(patterns.FLAG, action="store_true", **patterns.flag_help("backend source"))


def sample_text(crawled):
    """The repository text a token count samples."""
    # Source only, as interfaces' (PR review).
    bundle, _stats = crawled
    return bundle


def prompt_plan(args, crawled):
    """Three prompts, each carrying the whole bundle once, then the overview.
    Every count is fixed: no node here branches on what the model answered."""
    from .nodes import PROMPTS_DIR
    bundle, stats = crawled
    body = len(bundle)
    first, note = [], ""
    if stats.get("pattern_paths"):
        # The model sorts the files: sized at the budget, a ceiling (coderay-ful.6).
        first, body, note = ([patterns.estimate_prompt(stats["pattern_paths"], LAYERS)],
                             args.codebase_budget, patterns.CEILING_NOTE)
    return first + [Prompt(t, shell_chars(PROMPTS_DIR, t, (), bundled=True), body, (1, 1),
                           cached_chars=cached_prefix_chars(body), note=note)
                    for t in ("pipeline.md", "layer-code.md", "trace.md")] + [overview_prompt()]


def run(args) -> None:
    require_directory(args.repo_path)
    run_analysis(sys.modules[__name__], args)
