"""Rules nodes: mine the business rules out of the code into cited cards.

  1. FetchCode      the repository's source code, whole files, under a budget
  2. ExtractRules   three lens passes over the same bundle: calculations,
                    validations and eligibility, state and lifecycle
  3. VerifyRules    find each rule's quote in its file, compute file:line,
                    drop and count the rest, number and write the cards

The lenses send the bundle first, through bundle_first, so on Anthropic the
second and third read it back from the cache (coderay-ful.1). Each lens node
uses Node(max_retries=3, wait=2).
"""
from importlib import resources

from pocketflow import Node

from crawl.core import Counts, bundle_first, fill, prompt_label, read_prompt, yaml_call
from crawl.core.drop_advice import drop_pointer, significant_drop
from crawl.core.text import describe_patterns, unmatched_notes
from . import rules_crawl as rc
from . import verify as v

PROMPTS_DIR = resources.files("crawl.analyses.rules") / "prompts"
# Rules one lens may return. Each runs to a few hundred tokens, and a reply
# past LLM_MAX_OUTPUT_TOKENS is cut off and ends the run after the bundle was
# paid for, so the prompt asks for the most important first and the parser
# keeps the first MAX_RULES (PR review).
MAX_RULES = 40
TEMPLATE = "extract-rules.md"

# The plugin's three lenses (its Method B), one pass each over one bundle.
LENSES = {
    "calculation": ("Calculations",
                    "Find every formula, rate, threshold and computed value: what it computes, "
                    "the inputs, the exact formula and the edge cases handled."),
    "validation": ("Validations and eligibility",
                   "Find every validation, eligibility check and guard: what is checked, and what "
                   "happens when it passes and when it fails."),
    "lifecycle": ("State and lifecycle",
                  "Find every status field, state machine and lifecycle transition: the states, "
                  "what triggers each transition, and what side effects fire."),
}


def no_source_reason(repo_path, include, exclude):
    """Why a rules crawl had nothing to send; shared with preview()."""
    return (f"No source code found under {repo_path} ({describe_patterns(include, exclude)}). "
            "This analysis reads programming-language files, tests left out.")


def lens_prompt(category):
    name, brief = LENSES[category]
    return fill(read_prompt(PROMPTS_DIR, TEMPLATE), lens_name=name, lens_brief=brief,
                category=category, max_rules=str(MAX_RULES))


class FetchCode(Node):
    """The crawl step, and the only node here that reads the repository.
    Stops the run before any paid call when the bundle is empty. Writes
    `codebase`, `bundle_files` and `file_texts`."""
    def prep(self, shared):
        return (shared["repo_path"], shared.get("include"), shared.get("exclude"),
                shared.get("codebase_budget", rc.DEFAULT_MAX_CHARS))

    def exec(self, ctx):
        repo, include, exclude, budget = ctx
        return rc.bundle(repo, include=include, exclude=exclude, max_chars=budget)

    def post(self, shared, prep_res, exec_res):
        codebase, stats = exec_res
        repo, include, exclude, budget = prep_res
        for line in unmatched_notes(stats["unmatched_patterns"]):
            print(f"  {line}", flush=True)
        if not codebase.strip():
            # SystemExit, not assert: python -O strips asserts (coderay-q2r.50).
            raise SystemExit(no_source_reason(repo, include, exclude))
        shared["codebase"] = codebase
        shared["bundle_files"] = stats["files"]
        shared["file_texts"] = stats["file_texts"]
        shared.setdefault("redactions", Counts()).merge(stats["redactions"])
        print(f"  Crawled {len(stats['files'])} source files ({len(codebase):,} chars)")
        if significant_drop(len(stats["dropped_files"]), len(stats["files"])):
            print(f"  Dropped {len(stats['dropped_files'])} files over the codebase budget. "
                  + drop_pointer("rules", repo, budget, include, exclude), flush=True)


def _normalize(reply):
    """The reply's rule list. A reply that is not a mapping with a `rules` key
    is retried: read as "no rules" it would hide what the model found (PR
    review). An empty or null `rules` is a real "none". Per-rule checks happen
    in VerifyRules, which drops and counts a bad rule instead of retrying."""
    if not isinstance(reply, dict) or "rules" not in reply:
        raise ValueError("reply with a mapping holding a `rules` list")
    rules = reply["rules"]
    if rules is None:
        return []
    if not isinstance(rules, list):
        raise ValueError("`rules` must be a list")
    return rules[:MAX_RULES]


class ExtractRules(Node):
    """One lens: one yaml_call over the bundle. Writes `raw_rules_<category>`."""
    def __init__(self, category):
        super().__init__(max_retries=3, wait=2)
        self.category = category

    def prep(self, shared):
        return bundle_first(shared["codebase"], lens_prompt(self.category))

    def exec(self, prompt):
        with prompt_label(f"extract-rules ({self.category})"):
            return yaml_call(prompt, _normalize)

    def post(self, shared, prep_res, exec_res):
        # The lens decides the category, not the model's string: a rule filed
        # as "validations" was counted but shown in no section (PR review).
        shared[f"raw_rules_{self.category}"] = [
            {**rule, "category": self.category} if isinstance(rule, dict) else rule
            for rule in exec_res]
        print(f"  {LENSES[self.category][0]}: {len(exec_res)} candidate rules")


class VerifyRules(Node):
    """No model call. Checks every candidate's citation against the text the
    model was sent, numbers the rules that resolve and writes the section
    markdown. Writes `rules`, `rules_dropped`, one `<category>_md` per lens
    and `sme_md`."""
    def prep(self, shared):
        raw = [r for c in v.CATEGORIES for r in shared.get(f"raw_rules_{c}", [])]
        return raw, shared["file_texts"]

    def exec(self, inputs):
        raw, file_texts = inputs
        return v.verify(raw, file_texts)

    def post(self, shared, prep_res, exec_res):
        kept, dropped = exec_res
        shared["rules"] = kept
        shared["rules_dropped"] = dropped
        for category in v.CATEGORIES:
            shared[f"{category}_md"] = v.cards(kept, category)
        shared["sme_md"] = v.sme_cards(kept)
        lost = sum(dropped.values())
        print(f"  Rules: {len(kept)} with resolved citations"
              + (f"; {lost} dropped (" + ", ".join(f"{n} {why}" for why, n in sorted(dropped.items()))
                 + ")" if lost else ""))
