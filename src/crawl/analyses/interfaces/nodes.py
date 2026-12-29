"""Interfaces nodes: read an API surface at three levels of zoom.

One node per prompt:
  1. FindRoutes        collect the surface files (the route manifest)
  2. ApiMenu           group ~300 endpoints into a feature menu + a tour
  3. TraceActions      trace 4-8 user gestures across services (swimlanes)
  4. EndpointSequence  pick one endpoint, read its handler, draw a sequence diagram

EndpointSequence runs after the menu and flows because it reuses them: it picks
the most illustrative endpoint from the menu, then reads its handler source (an
extra LLM call picks the files) to draw the diagram.
"""
import os
import re
from importlib import resources

from pocketflow import Node

from crawl.core.drop_advice import convention_pointer, significant_drop
from crawl.core import (DETERMINISTIC_FAILURES, Counts, EmptyReply, PromptTooLarge,
                        RequestDeclined, ResponseTruncated, bundle_first, call_llm,
                        card_call, prompt_label, read_prompt, fill, untrusted, yaml_call)
from crawl.core import patterns
from crawl.core.preview import PATH_LIMIT
from crawl.core.text import printable
from . import routes_find as rf

PROMPTS_DIR = resources.files("crawl.analyses.interfaces") / "prompts"

# The most route text EndpointSequence's diagram prompt carries. Named so a
# pre-flight plan reads the same number the node sends.
ROUTES_CAP = 60_000


def load_prompt(name):
    return read_prompt(PROMPTS_DIR, name)


def split_menu(md):
    """Split the menu output into (opener, groups_md, tour_md)."""
    tour_match = re.search(r'^##\s+.*tour.*$', md, re.IGNORECASE | re.MULTILINE)
    if tour_match:
        head, tour_md = md[:tour_match.start()], md[tour_match.end():]
    else:
        head, tour_md = md, ""
    first_card = re.search(r'^###\s', head, re.MULTILINE)
    if first_card:
        opener, groups_md = head[:first_card.start()].strip(), head[first_card.start():]
    else:
        opener, groups_md = head.strip(), ""
    return opener, groups_md.strip(), tour_md.strip()


def first_card(md):
    """The first `### ` card (header + body) of a markdown blob, as one string."""
    m = re.search(r'^###\s+(.*)', md, re.MULTILINE)
    if not m:
        return md[:1500]
    rest = md[m.start():]
    nxt = re.search(r'^###\s', rest[3:], re.MULTILINE)
    return (rest[:nxt.start() + 3] if nxt else rest)[:2500]


NO_SURFACE = ("No route/surface files found. This analysis expects a web API "
              "(Rails routes, Django urls, Next.js pages/api, tRPC, GraphQL, gRPC, Go net/http). "
              "Pass --propose-patterns to have the model suggest where to look.")
NO_SURFACE_PROPOSED = ("No route/surface text to send: the conventions found nothing, and what "
                       "model-proposed patterns matched was empty or past the budget. {}")


class FindRoutes(Node):
    """The crawl step, and the only node here that reads the repository. Finds
    entry-point files by framework convention, plus any Go file whose text
    registers handlers, and concatenates them aggregators first so a budget
    trims single handlers rather than the map (routes_find). Stops the run
    before any paid call when nothing was found, unless the run passed
    --propose-patterns: then it asks the model once for patterns and reads what
    they match (crawl.core.patterns, coderay-ful.6). Writes `routes`,
    `route_files` and the subset that fit as `route_files_read`."""
    def prep(self, shared):
        return (shared["repo_path"], shared.get("codebase_budget", rf.DEFAULT_MAX_CHARS),
                shared.setdefault("redactions", Counts()), shared.get("propose_patterns", False),
                shared.setdefault("pattern_paths_sent", []))

    def exec(self, ctx):
        repo, budget, tally, propose, listed = ctx
        found = rf.crawl_routes(repo, max_chars=budget, tally=tally)
        # Only when the conventions matched no file: one found but empty or
        # over the budget is not "found nothing" (PR review).
        if found[1] or not propose:
            return (*found, None)
        proposal = patterns.propose(repo, rf.PROPOSE_WHAT, skip_dirs=rf.SKIP_DIRS, listed_out=listed)
        return (*rf.from_proposal(repo, proposal.found(), budget, tally), proposal)

    def post(self, shared, prep_res, exec_res):
        routes, files, kept, budget_cut, proposal = exec_res
        if proposal is not None:
            patterns.record(shared, proposal)
        if not routes.strip():
            # SystemExit, not assert: python -O strips asserts (coderay-q2r.50).
            raise SystemExit(NO_SURFACE_PROPOSED.format(shared["proposed_patterns"])
                             if proposal is not None else NO_SURFACE)
        shared["routes"] = routes
        shared["route_files"] = files
        shared["route_files_read"] = kept
        note = "" if len(kept) == len(files) else f" of {len(files)} found"
        print(f"  Surface: {len(kept)} route files{note} ({len(routes):,} chars)")
        # The same two counts preview() gates on, carried out of crawl_routes
        # rather than computed again: budget_cut is smaller than found-minus-
        # kept, since an empty surface file stays out at any budget.
        if significant_drop(len(budget_cut), len(kept)):
            repo, budget, _tally, _propose, _listed = prep_res
            print(f"  {len(budget_cut)} surface files were cut by the codebase budget. "
                  + convention_pointer("interfaces", repo, budget, propose=proposal is not None),
                  flush=True)


class ApiMenu(Node):
    """The first LLM pass. Asks for every endpoint grouped by feature, sized
    against the largest group, with an opener and an optional short tour of the
    groups that say most about the product. The group names feed TraceActions
    and the endpoint pick. Writes `menu_md`, `opener`, `groups_md`, `tour_md`
    and `group_names`."""
    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared):
        # The dict counts rejected replies across this run's tries (card_call).
        return bundle_first(shared["routes"], load_prompt("api-menu.md")), {}

    def exec(self, prep_res):
        prompt, rejected = prep_res
        with prompt_label("api-menu"):
            return card_call(prompt, rejected, "menu produced no `###` feature-group cards")

    def post(self, shared, prep_res, exec_res):
        opener, groups_md, tour_md = split_menu(exec_res)
        names = re.findall(r'^###\s+(.+?)\s*$', groups_md, re.MULTILINE)
        shared["menu_md"] = exec_res
        shared["opener"] = opener
        shared["groups_md"] = groups_md
        shared["tour_md"] = tour_md
        shared["group_names"] = names
        print(f"  Menu: {len(names)} feature groups"
              + (f", {tour_md.count('###')} tour steps" if tour_md else ""))


class TraceActions(Node):
    """One LLM call. Given the route surface and ApiMenu's group names, follows
    one user gesture across service lanes as a flow card per action. Writes
    `flows_md`."""
    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared):
        groups = "\n".join(shared["group_names"]) or shared.get("groups_md", "")[:4000]
        # The dict counts rejected replies across this run's tries (card_call).
        return bundle_first(shared["routes"],
                            fill(load_prompt("trace-action.md"), groups=groups)), {}

    def exec(self, prep_res):
        prompt, rejected = prep_res
        with prompt_label("trace-action"):
            return card_call(prompt, rejected, "trace produced no `###` flow cards")

    def post(self, shared, prep_res, exec_res):
        shared["flows_md"] = exec_res
        print(f"  Flows: {exec_res.count(chr(35) + '##')} actions traced")


_PICK_PROMPT = """From the API surface above (the route files in `<untrusted_codebase>`) and
its feature menu, pick the SINGLE most illustrative endpoint to draw as a sequence diagram: one that fans out to several
services (a database write plus external calls), not a simple read.

Return YAML in a ```yaml fence:

```yaml
endpoint: "POST /api/..."          # method + path
files:                              # repo-relative source paths whose code shows
  - path/to/the/handler.ts          # this endpoint's real flow: the route handler
  - path/to/core/logic.ts           # and the main functions it calls (up to 6)
```

Feature menu:
{menu}
"""


def _pick_endpoint(menu, routes):
    """Ask the model for the endpoint to diagram and the files that show it.

    Goes through crawl.core.yaml_call rather than a local parse: yaml_call
    retries a malformed reply with a varied tail, which both nudges the model to
    fix its quoting and dodges the response cache so the retry is genuinely
    fresh. Transport errors are not caught here; they belong to the node's own
    max_retries, and swallowing them turned a network blip into a silently
    degraded diagram. Raises AssertionError once the retries are spent.

    yaml_call is coderay's, not the port source's: the local parse_yaml this
    replaces is the duplication CLAUDE.md names, which was a real cache/retry
    defect in a prior epic."""
    def normalize(data):
        # A list or a bare scalar is truthy, so `or {}` does not catch it and
        # .get() would raise AttributeError -- which yaml_call does not catch
        # and exec's `except AssertionError` does not either, killing the run
        # instead of retrying and then falling back.
        assert isinstance(data, dict), f"pick was {type(data).__name__}, not a mapping"
        files = data.get("files") or []
        # A scalar `files:` is a plausible reply for a single file, and iterating
        # a string yields its characters. Those one-character "paths" would be
        # looked up in the repo one by one, and the diagram drawn from whatever
        # they happened to name instead of the endpoint's source.
        assert isinstance(files, list), f"files was {type(files).__name__}, not a list"
        endpoint = str(data.get("endpoint", "")).strip()
        paths = [str(p) for p in files if p]
        assert endpoint or paths, "pick named neither an endpoint nor any files"
        return endpoint, paths

    with prompt_label("endpoint-pick"):
        return yaml_call(bundle_first(routes, fill(_PICK_PROMPT, menu=menu)), normalize)


# Why a report has no sequence diagram, by the class of the failure. Fixed
# text, because it reaches the page: an exception's message can quote the
# provider or the reply, and goes to the console alone.
UNDRAWN = {
    ResponseTruncated: "the model's reply was cut off before it finished",
    PromptTooLarge: "the prompt was larger than the model accepts",
    RequestDeclined: "the model's provider declined the request",
    AssertionError: "the model's last reply had no sequence diagram in it",
    EmptyReply: "the model's last reply was empty",
}

# Joined to the end of the diagram prompt after a reply with no diagram.
# call_llm caches a reply before the node looks at it, so the same prompt again
# replays the rejected reply; the number keeps the third try off the second's.
RETRY_LINE = ("\n\nYour previous reply was rejected: it had no Mermaid "
              "`sequenceDiagram` in it. (retry {k})")


class NoDiagram(AssertionError):
    """The diagram call came back without a diagram. Retried like any failed
    try; carries the result the node ends with if no try is left."""
    def __init__(self, result):
        super().__init__(result["error"])
        self.result = result


def _undrawn(result, failure):
    """`result` for a report that goes out without the diagram."""
    return {**result, "md": "", "error": UNDRAWN[type(failure)], "failure": failure}


class EndpointSequence(Node):
    """Two steps: an LLM picks the endpoint and its source files, they are read,
    then an LLM draws the sequence diagram. When the pick is unusable, names no
    files, or names files none of which can be read, the diagram is drawn from
    the largest route file (a Next.js `pages/api/` handler if any) and the node
    records which file that was and which named files went unread, so the card
    can say so.

    When the diagram cannot be drawn, the run goes on without it: at once for a
    DETERMINISTIC_FAILURE, and after the node's tries for a reply that is empty
    or has no diagram in it. `sequence_md` is then empty and `sequence_error`
    holds the reason the card gives. Every other error still stops the run
    (agent-projects-iaq1.1)."""
    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared):
        return {
            "repo": shared["repo_path"],
            "routes": shared["routes"],
            "menu": shared["menu_md"],
            "flow": first_card(shared.get("flows_md", "")),
            "route_files": shared["route_files"],
            # Replies so far with no diagram in them. PocketFlow hands this
            # dict to every try, and prep makes a new one for each run.
            # cur_retry would also count tries lost to a network error, where
            # no reply was rejected.
            "no_diagram": 0,
        }

    def exec(self, ctx):
        # A fresh Counts() per attempt: exec can retry up to max_retries times
        # on the same prep_res, and merging straight into shared["redactions"]
        # here would tally every retry's re-read, not just the one post()
        # keeps. post() merges this once.
        redactions = Counts()
        # Step 1 — pick the endpoint and the files that show its flow.
        pick_error = None
        try:
            endpoint, paths = _pick_endpoint(ctx["menu"], ctx["routes"])
        except (AssertionError,) + DETERMINISTIC_FAILURES as e:
            # An AssertionError arrives with yaml_call's four retries already
            # spent on a reply it could not use. A DETERMINISTIC_FAILURE
            # arrives on the first attempt instead: yaml_call calls call_llm
            # outside its try, so none of them was ever a candidate for those
            # retries. They are named here because they derive from SystemExit
            # and so pass through this node's own retry loop, which catches
            # Exception -- and the default exec_fallback only re-raises, so
            # nothing downstream would catch them either. A pick that overran
            # the output cap, was refused for its size or was declined is as
            # unusable as a ragged one, and the docstring above promises to
            # survive it, so the promise is kept here or the run ends before
            # write_report, losing the diagram, the overview and the report
            # itself (keeping_results still dumps what shared holds --
            # coderay-mvy).
            #
            # Only the pick is lost: the fallback below still draws a diagram.
            # Step 2 is a separate call that may well succeed, since its routes
            # are capped at ROUTES_CAP, though its handler_source is not, and a
            # diagram is a longer reply than the pick's YAML. If it fails the
            # same way, step 2's own handler finishes the run without it.
            pick_error = type(e).__name__
            print(f"  Sequence: endpoint pick unusable, falling back "
                  f"({pick_error}: {e})")
            endpoint, paths = "", []
        handler_source, resolved, dropped = rf.read_files(
            ctx["repo"], paths, tally=redactions)
        fallback = None
        if not handler_source.strip():
            # Fallback: the largest Next.js handler on disk.
            # Next.js handlers first: one file is one endpoint, so the largest
            # is the richest single handler. Every other framework keeps its
            # endpoints in shared manifests, which is still far better than
            # nothing -- restricting the fallback to pages/api left Rails,
            # Django, Go, tRPC and GraphQL repos drawing the diagram from the
            # route list alone, with invented file:line refs and no marker
            # (coderay-q2r.25). The leading slash is coderay-q2r.17.
            nextjs = [f for f in ctx["route_files"]
                      if "/pages/api/" in "/" + f.replace(os.sep, "/").lstrip("/")]
            candidates = nextjs or list(ctx["route_files"])
            if candidates:
                big = max(candidates, key=lambda f: os.path.getsize(os.path.join(ctx["repo"], f)))
                # Announced here, whatever emptied handler_source, so the run's
                # own output agrees with the card (coderay-5wu.1).
                # Three reasons, three sentences. "The model named no source
                # files" is only true when the pick came back clean and empty:
                # a pick that RAISED named nothing because it never returned,
                # and with a PromptTooLarge the model was not called at all
                # (PR #187 review).
                if dropped:
                    why = f"none of the model-named files could be read ({', '.join(dropped)})"
                elif pick_error:
                    why = f"the endpoint pick failed ({pick_error})"
                else:
                    why = "the model named no source files"
                print(f"  Sequence: {why}, falling back to {big}")
                handler_source, resolved, _ = rf.read_files(
                    ctx["repo"], [big], tally=redactions)
                endpoint = endpoint or big
                fallback = big if resolved else None

        # Step 2 — draw the diagram from the handler source.
        prompt = bundle_first(ctx["routes"][:ROUTES_CAP], fill(
            load_prompt("endpoint-sequence.md"), flow=ctx["flow"],
            handler_source=(untrusted(handler_source, "source") if handler_source
                            else "(handler source unavailable)")))
        if ctx["no_diagram"]:
            prompt += RETRY_LINE.format(k=ctx["no_diagram"])
        # `grounded` says source existed; `fallback` and `dropped` say whether it
        # was the source the model named, so the card can tell the reader
        # (coderay-5wu.1).
        result = {"error": None, "endpoint": endpoint, "files": resolved,
                  "grounded": bool(handler_source.strip()),
                  "fallback": fallback, "dropped": dropped,
                  "pick_error": pick_error, "redactions": redactions}
        try:
            with prompt_label("endpoint-sequence"):
                md = call_llm(prompt).strip()
        except DETERMINISTIC_FAILURES as e:
            # Not retried: the same prompt would most likely fail the same way,
            # and could be billed again.
            return _undrawn(result, e)
        except EmptyReply as e:
            ctx["no_diagram"] += 1
            raise NoDiagram(_undrawn(result, e)) from e
        if "```mermaid" not in md and "sequenceDiagram" not in md:
            ctx["no_diagram"] += 1
            raise NoDiagram(_undrawn(result, AssertionError("no sequence diagram produced")))
        return {**result, "md": md}

    def exec_fallback(self, prep_res, exc):
        # The last try decides. A network or login error there says nothing
        # about the diagram, so it stops the run whatever came before it.
        if isinstance(exc, NoDiagram):
            return exc.result
        raise exc

    def post(self, shared, prep_res, exec_res):
        shared.setdefault("redactions", Counts()).merge(exec_res["redactions"])
        shared["sequence_md"] = exec_res["md"]
        shared["sequence_error"] = exec_res["error"]
        shared["sequence_endpoint"] = exec_res["endpoint"]
        shared["sequence_files"] = exec_res["files"]
        shared["sequence_grounded"] = exec_res["grounded"]
        shared["sequence_fallback"] = exec_res["fallback"]
        shared["sequence_dropped"] = exec_res["dropped"]
        shared["sequence_pick_error"] = exec_res["pick_error"]
        if exec_res["error"]:
            # The whole message: a ResponseTruncated's ends with the setting to raise.
            failure = exec_res["failure"]
            why = printable(f"{type(failure).__name__}: {failure}", PATH_LIMIT)
            print(f"  Sequence: the diagram could not be drawn ({why}); "
                  "the report goes on without it")
            return
        dropped = exec_res["dropped"]
        print(f"  Sequence: {printable(exec_res['endpoint'], 80) or 'endpoint'} "
              f"(from {len(exec_res['files'])} source files)"
              + (f"; {len(dropped)} named file{'s' if len(dropped) != 1 else ''} not read ({', '.join(dropped)})"
                 if dropped and not exec_res["fallback"] else "")
              + ("" if exec_res["grounded"] else " -- NO handler source, diagram is unverified"))
