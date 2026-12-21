"""Reusable PocketFlow nodes shared across analyses.

So far this holds one node — `OverviewNode`, which writes the friendly-but-
technical page overview (the hero summary + a short intro per section). It's
identical work in every analysis, so it lives here once. Each analysis's flow adds
it at the end and hands it a small `spec(shared)` function that returns the bits
that DO differ per analysis (the product name, what the page maps, the section
list, and a few real findings).

The *analysis* nodes stay in each analysis's own `nodes.py`.
"""
from pocketflow import Node

from . import citations
from .call_llm import DETERMINISTIC_FAILURES
from .overview import write_overview


class CheckCitations(Node):
    """No model call. Flags the file citations in the named sections'
    markdown that do not resolve against the repository, right after each
    one, and records them as `unresolved_citations` for the footer
    (crawl.core.citations, coderay-ful.5). Runs before OverviewNode."""

    def __init__(self, keys):
        super().__init__()
        self._keys = tuple(keys)

    def prep(self, shared):
        return shared["repo_path"], {k: shared[k] for k in self._keys if shared.get(k)}

    def exec(self, inputs):
        repo_path, texts = inputs
        repo = citations.Repo(repo_path)
        flagged, bad = {}, []
        for key, text in texts.items():
            flagged[key], misses = citations.annotate(text, repo_path, repo)
            bad += misses
        return flagged, bad

    def post(self, shared, prep_res, exec_res):
        flagged, bad = exec_res
        shared.update(flagged)
        shared["unresolved_citations"] = bad
        if bad:
            print(f"  Citations: {len(bad)} did not resolve and are flagged in the report")


class OverviewNode(Node):
    """Write the page's welcome + per-section intros (see utils/overview.py).

    Construct with a `spec` callable: `spec(shared) -> {name, what, sections,
    facts}` (facts optional). Runs last in an analysis's flow and stores the result
    at `shared["overview"]`; the renderer reads it. Optional so a failed call
    just leaves the page without the intro copy rather than killing the run."""

    def __init__(self, spec, max_retries=2, wait=2):
        super().__init__(max_retries=max_retries, wait=wait)
        self._spec = spec

    def prep(self, shared):
        return self._spec(shared)

    def exec(self, spec):
        try:
            return write_overview(spec["name"], spec["what"], spec["sections"], spec.get("facts", ""))
        except DETERMINISTIC_FAILURES as e:
            # These skip the retry loop, and exec_fallback with it, so the
            # promise above is kept here or a truncated overview takes the
            # whole run down with it (coderay-n9j).
            return self.exec_fallback(spec, e)

    def exec_fallback(self, prep_res, exc):
        # coderay-q2r.13: non-fatal on purpose, but never silent. Without this
        # line a failed overview leaves no trace on the console at all.
        print(f"  Overview failed ({type(exc).__name__}: {exc}); "
              "the page ships without its intro copy")
        return {"welcome": "", "intros": {}}

    def post(self, shared, prep_res, exec_res):
        shared["overview"] = exec_res
        if exec_res.get("welcome"):
            print("  Overview written")
