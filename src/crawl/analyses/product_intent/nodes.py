"""Product-intent nodes: extract a product story from a codebase.

Four independent extractions:
  - Pain scene (Curse of Knowledge)
  - Variant sentence (reproduce-it test)
  - Competitive positioning (counter-positioning)
  - Surprises and absences (Slack-and-Flickr signals)

Each is its own node with max_retries so bad LLM output retries cleanly.

The port source also has an IllustratePain node that asks Gemini for a
before/after cartoon and writes pain.png beside the report. It is not ported:
coderay ships this analysis text-only, so shared core needs no image provider
and the renderer's image slot stays empty (the port source already renders
cleanly without one).
"""
import os
from importlib import resources

from pocketflow import Node

from crawl.core import Counts, bundle_first, call_llm, list_files, prompt_label, read_prompt, safe_read, yaml_call
from crawl.core.files import CODE_EXT
from crawl.core.render import printable
from crawl.core.text import describe_patterns, unmatched_notes
from crawl.core.drop_advice import drop_pointer, significant_drop

PROMPTS_DIR = resources.files("crawl.analyses.product_intent") / "prompts"


def load_prompt(name):
    return read_prompt(PROMPTS_DIR, name)


DEFAULT_MAX_CHARS = 650_000


# One file past this share of the budget is spent last, whatever its kind: a
# root lockfile or changelog, or a generated bundle, would otherwise take most
# of the budget on its own (PR review).
BIG_FILE_SHARE = 0.10


def _kind(repo, path, max_chars):
    """0 a top-level file, 1 code, 2 anything else, 3 a file too big to go first,
    or one gone since the walk, which safe_read then counts as unreadable."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return 3
    if size > max_chars * BIG_FILE_SHARE:
        return 3
    rel = os.path.relpath(path, repo)
    if os.sep not in rel:
        return 0
    return 1 if os.path.splitext(rel)[1].lower() in CODE_EXT else 2


def bundle(repo, include=None, exclude=None, max_chars=DEFAULT_MAX_CHARS):
    """Every kept file, whole, with a header, until the budget is spent.

    The port source concatenated the entire repo with no cap (coderay-q2r.47).
    The budget caps how many FILES go in, never how much of each: a file cut
    mid-way reads as a finished one to the model. Files come from list_files,
    which already refuses symlinks that resolve outside the repo, and are
    spent in four kinds, each in walk order: top-level files (the README,
    the specs, the manifest), then code (CODE_EXT, programming languages
    only), then everything else, then any one file bigger than
    BIG_FILE_SHARE of the budget. In walk order alone a data directory that
    sorted first took the whole budget, and on a real repo no file from src/
    was sent (agent-projects-c9oy).
    """
    parts, total, files, dropped, unreadable = [], 0, [], [], 0
    file_chars = {}
    redactions = Counts()
    unmatched = []
    walked = list_files(repo, include=include or None, exclude=exclude or None, unmatched=unmatched)
    for path in sorted(walked, key=lambda p: _kind(repo, p, max_chars)):
        text = safe_read(path, tally=redactions, repo=repo)
        if text is None:
            unreadable += 1
            continue
        rel = os.path.relpath(path, repo)
        block = f"{'=' * 60}\nFile: {rel}\n{'=' * 60}\n{text}\n"
        if total + len(block) + 1 > max_chars:
            # Named, not just counted: a user asked to steer the budget needs to
            # know which files it kept out (coderay-05w.4).
            dropped.append(rel)
            continue
        parts.append(block)
        total += len(block) + 1
        files.append(rel)
        # Only an included file spent any budget -- a recommendation to
        # exclude something has to be grounded in what actually costs
        # anything (coderay-9d0.3).
        file_chars[rel] = len(block)
    return "\n".join(parts), {"included": len(files), "dropped": len(dropped), "unreadable": unreadable,
                              "files": files, "dropped_files": dropped, "file_chars": file_chars,
                              "redactions": redactions, "unmatched_patterns": unmatched}


def no_source_reason(repo_path, include, exclude):
    """Why a product-intent crawl came back with nothing to send. Shared with
    this analysis's preview(), so the pre-flight report and the run agree."""
    return (f"No source found under {repo_path} "
            f"({describe_patterns(include, exclude)}). "
            "Nothing to read a product story from.")


class FetchRepo(Node):
    """The crawl step, and the only node here that reads the repository. Keeps
    whole files in list_files order, narrowed by --include/--exclude, until the
    budget is spent, and says how many it dropped or could not decode. Stops
    the run before any paid call when the bundle is empty. Writes `codebase`
    and `bundle_files`."""
    def prep(self, shared):
        return {
            "repo_path": shared["repo_path"],
            "include": shared.get("include") or None,
            "exclude": shared.get("exclude") or None,
            "codebase_budget": shared.get("codebase_budget", DEFAULT_MAX_CHARS),
        }

    def exec(self, ctx):
        return bundle(ctx["repo_path"], include=ctx["include"], exclude=ctx["exclude"],
                      max_chars=ctx["codebase_budget"])

    def post(self, shared, prep_res, exec_res):
        codebase, stats = exec_res
        # Before the refusal below, not after: a pattern that matched nothing is
        # the likeliest reason there was nothing to send (coderay-46b.5).
        for line in unmatched_notes(stats["unmatched_patterns"]):
            # Flushed: the refusal below leaves on stderr, and a redirected
            # stdout is block-buffered, so unflushed the reason would reach the
            # log after the refusal it explains (PR #138 review).
            print(f"  {line}", flush=True)
        if not codebase.strip():
            # Before any paid call. SystemExit, not assert: python -O strips
            # asserts, and four LLM passes over nothing would invent a product.
            raise SystemExit(no_source_reason(
                prep_res["repo_path"], prep_res["include"], prep_res["exclude"]))
        shared["codebase"] = codebase
        shared["bundle_files"] = stats["files"]
        shared.setdefault("redactions", Counts()).merge(stats["redactions"])
        print(f"  Crawled {stats['included']} files ({len(codebase):,} chars) from {prep_res['repo_path']}")
        if stats["unreadable"]:
            print(f"  {stats['unreadable']} files could not be read (binary or unreadable) and were skipped")
        if stats["dropped"]:
            if significant_drop(stats["dropped"], stats["included"]):
                # The money for this run is already spent; the useful thing
                # left to say is how to check before the next one, not a
                # generic hint that arrives too late to act on (coderay-9d0.3).
                pointer = drop_pointer("product-intent", prep_res["repo_path"],
                                       prep_res["codebase_budget"],
                                       prep_res["include"], prep_res["exclude"])
                print(f"  Dropped {stats['dropped']} files over the codebase budget. {pointer}")
            else:
                print(f"  Dropped {stats['dropped']} files over the codebase budget; "
                      "use --include/--exclude to steer what goes in")


class PainScene(Node):
    """One LLM call. Asks for the scene a user is in before this product exists,
    as prose. Writes `pain`."""
    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared):
        return bundle_first(shared["codebase"], load_prompt("pain-scene.md"))

    def exec(self, prompt):
        with prompt_label("pain-scene"):
            text = call_llm(prompt).strip()
        assert text, "empty pain scene"  # a blank reply rendered as an empty blockquote
        return text

    def post(self, shared, prep_res, exec_res):
        shared["pain"] = exec_res
        print(f"  Pain scene ({len(exec_res)} chars)")


class VariantSentence(Node):
    """One LLM call. Asks for the one-sentence "It's X, but Y" description that
    someone could repeat back. Writes `variant`."""
    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared):
        return bundle_first(shared["codebase"], load_prompt("variant-sentence.md"))

    def exec(self, prompt):
        with prompt_label("variant-sentence"):
            text = call_llm(prompt).strip()
        assert text, "empty variant sentence"
        return text

    def post(self, shared, prep_res, exec_res):
        shared["variant"] = exec_res
        print(f"  Variant sentence: {printable(exec_res, 80)}...")


class CompetitivePositioning(Node):
    """One LLM call, parsed through yaml_call. Asks for the real competitors, the
    dimensions they differ on, one verdict cell per competitor per dimension,
    what the product gives up and gains, why incumbents cannot copy the move,
    and an optional Mermaid diagram. normalize() checks every shape the
    renderer trusts, so a ragged table retries instead of rendering. Writes
    `positioning`."""
    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared):
        return bundle_first(shared["codebase"], load_prompt("competitive-positioning.md"))

    def exec(self, prompt):
        def normalize(result):
            assert "competitors" in result and len(result["competitors"]) >= 2
            assert "dimensions" in result and len(result["dimensions"]) >= 3
            for k in ("sacrifices", "gains", "why_incumbents_cannot_copy"):
                assert k in result, f"missing {k} in positioning"
            # Shapes the renderer trusts. A string here iterates as characters
            # and None crashes render_markdown after every call is paid for.
            for k in ("sacrifices", "gains"):
                assert isinstance(result[k], list) and result[k], f"{k} must be a non-empty list"
            why = result["why_incumbents_cannot_copy"]
            assert isinstance(why, str) and why.strip(), "why_incumbents_cannot_copy must be prose"
            if result.get("diagram") is not None:
                assert isinstance(result["diagram"], str), "diagram must be Mermaid source text"
            # Each dimension must be {name, definition}: the renderer reads both,
            # so a bare string would pass validation and raise in render.py.
            for d in result["dimensions"]:
                assert isinstance(d, dict) and "name" in d and "definition" in d, \
                    f"dimension missing name/definition: {d!r}"
            for c in result["competitors"]:
                # coderay-q2r.48: the renderer reads c["name"] after the call is paid for.
                assert isinstance(c, dict) and "name" in c, f"competitor missing name: {c!r}"
                # One cell per dimension, or the table renders ragged with no warning.
                assert isinstance(c.get("cells"), list) and len(c["cells"]) == len(result["dimensions"]), \
                    f"{c['name']} needs one cell per dimension ({len(result['dimensions'])}): {c.get('cells')!r}"
                # Each cell must be {verdict, detail}. Reject the old flat-string shape so a retry kicks in.
                for cell in c["cells"]:
                    assert isinstance(cell, dict) and "verdict" in cell and "detail" in cell, \
                        f"cell missing verdict/detail in {c['name']}: {cell!r}"
                    assert isinstance(cell["verdict"], str) and isinstance(cell["detail"], str), \
                        f"verdict and detail must be text in {c['name']}: {cell!r}"
            return result
        with prompt_label("competitive-positioning"):
            return yaml_call(prompt, normalize)

    def post(self, shared, prep_res, exec_res):
        shared["positioning"] = exec_res
        print(f"  Positioning: {len(exec_res['competitors'])} competitors, "
              f"{len(exec_res['dimensions'])} dimensions"
              + ("" if (exec_res.get("diagram") or "").strip() else "; no diagram returned, the page omits it"))


class SurprisesAndAbsences(Node):
    """One LLM call, parsed through yaml_call. Asks what is surprisingly present
    in the code and what is missing on purpose, each read as a bet with its
    evidence. Writes `surprises`."""
    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared):
        return bundle_first(shared["codebase"], load_prompt("surprises-and-absences.md"))

    def exec(self, prompt):
        def normalize(result):
            assert "present" in result and "absent" in result
            # Non-empty lists of objects: `"headline" in "some string"` is a
            # substring test that passed, then p["headline"] crashed the renderer.
            for k in ("present", "absent"):
                assert isinstance(result[k], list) and result[k], f"{k} must be a non-empty list"
            for p in result["present"]:
                assert isinstance(p, dict), f"present item must be an object: {p!r}"
                for k in ("headline", "where", "bet"):
                    assert k in p, f"present item missing {k}: {p!r}"
            for a in result["absent"]:
                assert isinstance(a, dict), f"absent item must be an object: {a!r}"
                for k in ("headline", "evidence", "tradeoff"):
                    assert k in a, f"absent item missing {k}: {a!r}"
            return result
        with prompt_label("surprises-and-absences"):
            return yaml_call(prompt, normalize)

    def post(self, shared, prep_res, exec_res):
        shared["surprises"] = exec_res
        print(f"  Surprises: {len(exec_res['present'])} present, "
              f"{len(exec_res['absent'])} absent")
