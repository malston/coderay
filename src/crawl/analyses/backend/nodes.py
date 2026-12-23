"""Backend nodes: read a backend as the same six layers, every time.

  1. BuildBundle   crawl the source, grouped into the six layers
  2. Pipeline      draw the six-layer pipeline, a count per layer
  3. LayerCode     show the code only at the layers built in a non-standard way
  4. Trace         trace the core request through all six layers

The three passes are independent reads of the same bundle. Each LLM node uses
Node(max_retries=3, wait=2).
"""
import re
from importlib import resources

from pocketflow import Node

from crawl.core.drop_advice import drop_pointer, significant_drop
from crawl.core.text import describe_patterns, unmatched_notes
from crawl.core import Counts, bundle_first, card_call, prompt_label, read_prompt, extract_mermaid
from crawl.core import patterns
from . import backend_crawl as bc

PROMPTS_DIR = resources.files("crawl.analyses.backend") / "prompts"

def load_prompt(name):
    return read_prompt(PROMPTS_DIR, name)


def empty_bundle_reason(counts, include=None, exclude=None):
    """Why a backend crawl came back with nothing to send. Shared with this
    analysis's preview(), so the pre-flight report and the run agree."""
    if counts:
        # Files matched the layers but every body was left out: empty,
        # unreadable, or not UTF-8 (safe_read drops those whole,
        # coderay-q2r.57). The patterns go unnamed here on purpose: they
        # matched these files, so they are not the cause, and naming them
        # would point the reader at the wrong flag. The branch below names
        # them because there a pattern is the likelier cause (coderay-46b.10).
        found = ", ".join(f"{v} file{'s' if v != 1 else ''} in {k}" for k, v in sorted(counts.items()))
        return f"Found {found}, but none had readable text: each is empty, unreadable or not UTF-8."
    reason = ("No backend source found (no routes/views/models). This analysis "
              "expects a server-side backend (Django, Express, Rails, FastAPI, Go net/http, …).")
    if include or exclude:
        reason += f" The crawl ran with {describe_patterns(include, exclude)}."
    return reason + " Pass --propose-patterns to have the model suggest where to look."


NO_BACKEND_PROPOSED = ("No backend text to send: no file matched a layer by name, and what "
                        "model-proposed patterns matched was empty or unreadable. {}")


class BuildBundle(Node):
    """The crawl step, and the only node here that reads the repository. Walks
    the repo, classifies files into the six layers by name, and samples an equal
    share of the budget per layer into one bundle (backend_crawl). When no file
    matched a layer and the run passed --propose-patterns, asks the model once
    for patterns per layer and sorts the files by those instead
    (crawl.core.patterns, coderay-ful.6). Otherwise stops the run before any
    paid call when nothing matched. Writes `codebase`, `layer_counts` and
    `bundle_files`."""
    def prep(self, shared):
        return (shared["repo_path"], shared.get("codebase_budget", bc.DEFAULT_MAX_CHARS),
                shared.get("include"), shared.get("exclude"), shared.get("propose_patterns", False),
                shared.setdefault("pattern_paths_sent", []))

    def exec(self, ctx):
        repo, budget, include, exclude, propose, listed = ctx
        bundle, stats = bc.build_bundle(repo, max_chars=budget, include=include, exclude=exclude)
        if stats["counts"] or not propose:
            return bundle, stats, None
        proposal = patterns.propose(repo, bc.PROPOSE_WHAT, groups=bc.LAYERS, keep_ext=bc.SRC_EXT,
                                    skip_dirs=bc.SKIP_DIRS, keep_names=frozenset(),
                                    include=include, exclude=exclude, listed_out=listed)
        return (*bc.build_bundle(repo, max_chars=budget, include=include, exclude=exclude,
                                 layers=proposal.files), proposal)

    def post(self, shared, prep_res, exec_res):
        bundle, stats, proposal = exec_res
        c = stats["counts"]
        repo, budget, include, exclude, _propose, _listed = prep_res
        if proposal is not None:
            patterns.record(shared, proposal)
        # Before the refusal below, not after: a pattern that matched nothing is
        # the likeliest reason no layer did (coderay-46b.5).
        for line in unmatched_notes(stats["unmatched_patterns"]):
            # Flushed: the refusal below leaves on stderr, and a redirected
            # stdout is block-buffered, so unflushed the reason would reach the
            # log after the refusal it explains (PR #138 review).
            print(f"  {line}", flush=True)
        if not bundle.strip():
            why = (NO_BACKEND_PROPOSED.format(shared["proposed_patterns"]) if proposal is not None
                   else empty_bundle_reason(c, include, exclude))
            # SystemExit, not assert: python -O strips asserts, and three paid
            # passes would run over nothing (coderay-q2r.50).
            raise SystemExit(why)
        shared["codebase"] = bundle
        shared["layer_counts"] = c
        shared["bundle_files"] = stats["files"]
        shared.setdefault("redactions", Counts()).merge(stats["redactions"])
        print(f"  Bundle: {len(stats['files'])} files ({len(bundle):,} chars). Layers — "
              + ", ".join(f"{k}:{c.get(k, 0)}" for k in bc.LAYERS))
        cut = stats["budget_cut"]
        if significant_drop(len(cut), len(stats["files"])):
            # backend's crawl() calls build_bundle directly, so the estimate
            # never reaches this node: the pointer has to live here or a real
            # run says nothing (coderay-0u7.3).
            print(f"  Dropped {len(cut)} files over the codebase budget. "
                  + drop_pointer("backend", repo, budget, include, exclude,
                                 propose=proposal is not None))


class Pipeline(Node):
    """One LLM call. Asks for one card per layer describing how a request moves
    through it, with a Mermaid diagram of the six layers. Writes `pipeline_md`
    and `pipeline_diagram`."""
    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared):
        # The dict counts rejected replies across this run's tries (card_call).
        return bundle_first(shared["codebase"], load_prompt("pipeline.md")), {}

    def exec(self, prep_res):
        prompt, rejected = prep_res
        with prompt_label("pipeline"):
            return card_call(prompt, rejected, "pipeline produced no `### Layer` cards")

    def post(self, shared, prep_res, exec_res):
        shared["pipeline_md"] = exec_res
        shared["pipeline_diagram"] = extract_mermaid(exec_res)
        n = len(re.findall(r'^###\s', exec_res, re.MULTILINE))
        print(f"  Pipeline: {n} layer cards"
              + (" (diagram drawn)" if shared["pipeline_diagram"] else " (no diagram parsed)"))


class LayerCode(Node):
    """One LLM call. Asks for the code at each layer boundary, marking the layers
    the team built in a non-standard way. Writes `layercode_md`."""
    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared):
        # The dict counts rejected replies across this run's tries (card_call).
        return bundle_first(shared["codebase"], load_prompt("layer-code.md")), {}

    def exec(self, prep_res):
        prompt, rejected = prep_res
        with prompt_label("layer-code"):
            return card_call(prompt, rejected, "layer-code produced no `### Layer` cards")

    def post(self, shared, prep_res, exec_res):
        shared["layercode_md"] = exec_res
        n_novel = len(re.findall(r'###.*novel', exec_res, re.IGNORECASE))
        print(f"  Layer code: {exec_res.count(chr(35) + '##')} layers ({n_novel} novel)")


class Trace(Node):
    """One LLM call. Follows one request through all six layers and names where
    state changes. Writes `trace_md` and the endpoint it chose as
    `trace_endpoint`."""
    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared):
        # The dict counts rejected replies across this run's tries (card_call).
        return bundle_first(shared["codebase"], load_prompt("trace.md")), {}

    def exec(self, prep_res):
        prompt, rejected = prep_res
        with prompt_label("trace"):
            return card_call(prompt, rejected, "trace produced no `###` cards")

    def post(self, shared, prep_res, exec_res):
        ep = re.search(r"\*\*Endpoint:\*\*\s*(.+)", exec_res)
        shared["trace_md"] = exec_res
        shared["trace_endpoint"] = ep.group(1).strip() if ep else ""
        print(f"  Trace: {exec_res.count(chr(35) + '##')} cards"
              + (f" ({shared['trace_endpoint']})" if shared["trace_endpoint"] else ""))
