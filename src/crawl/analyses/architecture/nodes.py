"""Architecture nodes: map a multi-service architecture in three passes.

  1. BuildBundle   assemble the architecture bundle from the four sources
  2. Inventory     name every node, sort into 4 bands, draw the service graph
  3. TechStack     open each box: the specific tech it's built from
  4. TraceRequest  trace the core action hop by hop, plus its variants

Inventory runs first; its numbered node list (stable IDs) is reused by TechStack
and TraceRequest so all three passes talk about the same graph.
"""
import re
from importlib import resources

from pocketflow import Node

from crawl.core.drop_advice import convention_pointer, significant_drop
from crawl.core import Counts, bundle_first, card_call, prompt_label, read_prompt, fill, extract_mermaid
from . import arch_crawl as ac

PROMPTS_DIR = resources.files("crawl.analyses.architecture") / "prompts"


def load_prompt(name):
    return read_prompt(PROMPTS_DIR, name)


def empty_bundle_reason(sdk_unavailable):
    """Why an architecture crawl came back with nothing to send. Shared with this
    analysis's preview(), so the pre-flight report and the run agree."""
    return ("No architecture sources found (no compose/env/package/IaC). "
            + (f"SDK import evidence was also unavailable: {sdk_unavailable}. " if sdk_unavailable else "")
            + "This analysis expects a multi-service app; a single-binary tool "
            "has no service graph to draw.")


class BuildBundle(Node):
    """The crawl step, and the only node here that reads the repository. Overlays
    process declarations, env var names, declared dependencies,
    infrastructure-as-code and SDK import lines into one text bundle, credential
    values redacted (arch_crawl).
    Stops the run before any paid call when the bundle is empty. Writes
    `codebase`, `arch_stats`, `bundle_files`, `sdk_import_files` and
    `integration_dirs`."""
    def prep(self, shared):
        return shared["repo_path"], shared.get("codebase_budget", ac.DEFAULT_MAX_CHARS)

    def exec(self, ctx):
        repo, budget = ctx
        return ac.build_bundle(repo, max_chars=budget)

    def post(self, shared, prep_res, exec_res):
        bundle, stats = exec_res
        reason = stats.get("sdk_unavailable")
        if not bundle.strip():
            # SystemExit, not assert: python -O strips asserts (coderay-q2r.50).
            raise SystemExit(empty_bundle_reason(reason))
        shared["codebase"] = bundle
        shared["arch_stats"] = stats
        shared.setdefault("redactions", Counts()).merge(stats["redactions"])
        shared["bundle_files"] = stats["files"]
        shared["sdk_import_files"] = stats["sdk_import_files"]
        shared["integration_dirs"] = stats["integration_dirs"]
        excluded = stats.get("config_files_found", stats["config_files"]) - stats["config_files"]
        manifest_notes = ac.manifest_problem_notes(stats.get("manifest_problems", {}))
        unreadable_env = ac._count_note(stats.get("env_files_unreadable", 0),
                                        "env file", "{be} unreadable or refused")
        truncated_env = ac._count_note(stats.get("env_files_truncated", 0),
                                       "env file", "{be} truncated by the read limit; only what fit was parsed")
        unreadable_config = ac._count_note(stats.get("config_files_unreadable", 0),
                                           "config file", "{be} unreadable or refused")
        truncated_config = ac._count_note(stats.get("config_files_truncated", 0),
                                          "config file", "{be} truncated by the read limit; only what fit was parsed")
        print(f"  Bundle: {stats['config_files']} config files, {stats['env_vars']} env vars, "
              f"{stats['deps']} deps, {stats['integrations']} integrations, {stats['sdk_lines']} SDK imports"
              + (f" ({excluded} more config files found but not in the bundle)" if excluded > 0 else "")
              + "".join(f" ({note})" for note in manifest_notes)
              + (f" ({unreadable_env})" if unreadable_env else "")
              + (f" ({truncated_env})" if truncated_env else "")
              + (f" ({unreadable_config})" if unreadable_config else "")
              + (f" ({truncated_config})" if truncated_config else "")
              + (" (capped, more exist)" if stats.get("sdk_capped") else "")
              + (f" (SDK imports unavailable: {stats['sdk_unavailable']})" if stats.get("sdk_unavailable") else ""))
        # Found or not, on its own line: the Bundle line above counts config
        # files without saying whether any of them described a topology, and a
        # repo whose IaC this crawl cannot see must not read as a repo with
        # none (coderay-q2r.10).
        print("  " + ac.iac_note(stats["iac_frameworks"], stats["iac_declared"],
                                 stats["iac_candidates_unreadable"],
                                 stats["iac_capped"]), flush=True)
        if stats["truncated"]:
            # preview()'s other half of the same fact: this crawler caps the
            # assembled bundle mid-line as well as dropping whole files, and the
            # per-file truncated_env/truncated_config counts above say nothing
            # about that cut (coderay-2o3.2).
            repo, budget = prep_res
            print(f"  The bundle was truncated at the {budget:,}-char budget; "
                  "the model sees less than the counts above describe.", flush=True)
        cut = stats["dropped_files"]
        # The same two counts preview() gates on, both already on `stats`.
        if significant_drop(len(cut), len(stats["files"])):
            repo, budget = prep_res
            # Files, not sections: every env file shares one section and every
            # dependency manifest another, so the two counts diverge as soon as
            # a repo has more than a handful of either (PR #141 review).
            print(f"  {len(cut)} files were cut by the codebase budget. "
                  + convention_pointer("architecture", repo, budget), flush=True)


class Inventory(Node):
    """The first LLM pass. Asks for every node in the system as a numbered card,
    banded run/rent/call/client, with a Mermaid graph and a one-line shape
    verdict. Runs before TechStack and TraceRequest because both reuse its
    numbered list, so all three name the same graph. Writes `inventory_md`,
    `arch_diagram` and `shape_verdict`."""
    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared):
        # The dict counts rejected replies across this run's tries (card_call).
        return bundle_first(shared["codebase"], load_prompt("inventory.md")), {}

    def exec(self, prep_res):
        prompt, rejected = prep_res
        with prompt_label("inventory"):
            return card_call(prompt, rejected, "inventory produced no `### N · node` cards")

    def post(self, shared, prep_res, exec_res):
        md = exec_res
        verdict = re.search(r"\*\*Shape verdict:\*\*\s*(.+)", md)
        shared["inventory_md"] = md
        shared["arch_diagram"] = extract_mermaid(md)
        shared["shape_verdict"] = verdict.group(1).strip() if verdict else ""
        n_nodes = len(re.findall(r'^###\s', md, re.MULTILINE))
        print(f"  Inventory: {n_nodes} nodes"
              + (" (graph drawn)" if shared["arch_diagram"] else " (no graph parsed)"))


class TechStack(Node):
    """One LLM call. Given the bundle and Inventory's card list, names the real
    technology behind each node's label. Writes `techstack_md`."""
    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared):
        # The dict counts rejected replies across this run's tries (card_call).
        return bundle_first(shared["codebase"], fill(load_prompt("tech-stack.md"),
                                                inventory=shared["inventory_md"])), {}

    def exec(self, prep_res):
        prompt, rejected = prep_res
        with prompt_label("tech-stack"):
            return card_call(prompt, rejected, "tech-stack produced no `### N · node` cards")

    def post(self, shared, prep_res, exec_res):
        shared["techstack_md"] = exec_res
        print(f"  Tech stack: {exec_res.count(chr(35) + '##')} nodes documented")


class TraceRequest(Node):
    """One LLM call. Given the bundle and Inventory's card list, follows one
    request hop by hop through the graph, with its variants. Writes
    `trace_md`."""
    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared):
        # The dict counts rejected replies across this run's tries (card_call).
        return bundle_first(shared["codebase"], fill(load_prompt("trace-request.md"),
                                                inventory=shared["inventory_md"])), {}

    def exec(self, prep_res):
        prompt, rejected = prep_res
        with prompt_label("trace-request"):
            return card_call(prompt, rejected, "trace produced no `###` cards")

    def post(self, shared, prep_res, exec_res):
        shared["trace_md"] = exec_res
        print(f"  Trace: {exec_res.count(chr(35) + '##')} cards (trace + variants)")
