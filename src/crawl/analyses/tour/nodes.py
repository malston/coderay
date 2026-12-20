"""Tour nodes.

Five steps (plus a deterministic graph-extraction step):
  1. SmartCrawl    walk repo, then ask the LLM which files matter
  1.5 ExtractGraph parse selected files for a deterministic import graph
  2. Analyze       extract 5-10 core abstractions as YAML
  3. Relate        map abstractions to each other as YAML edges
  4. WriteChapters one chapter per abstraction, with SEQUENTIAL CONTEXT
  5. (rendering happens in crawl/analyses/tour/render.py)

Notes on reliability:
  - SmartCrawl, Analyze, and Relate parse a ```yaml reply through crawl.core.yaml_call,
    which already retries (with a varied prompt tail) on bad output, so their
    Node max_retries stays at 1 -- a second retry layer on top would multiply
    LLM calls for a genuinely bad reply without adding anything.
  - WriteChapters doesn't parse structured output, so it keeps Node(max_retries=3,
    wait=2) as its only retry layer, for transient call_llm failures. A
    truncated chapter is not transient and exits the run instead.
  - File reads in the main path raise. The only swallowed errors are per file decode
    errors inside crawl.core.safe_read(), which is correct: we don't want one binary blob
    to kill a walk over 10,000 files.
  - No node defines a PocketFlow exec_fallback, on purpose. Each step's output is
    the next step's input, so a fallback result (no abstractions, no relationships,
    a placeholder chapter) would carry into a report that reads as complete.
    Exhausted retries end the run instead, and the run-state dump keeps what the
    run had already paid for (coderay-nqw).
"""
import os
import re
from importlib import resources
from typing import TypedDict

from pocketflow import Node

from crawl.core import (Counts, DEFAULT_MAX_FILE_BYTES, ResponseTruncated, bundle_first, call_llm,
                        escape_boundary, fill, list_files, prompt_label, read_prompt, safe_read,
                        untrusted, yaml_call)
from crawl.core.drop_advice import drop_pointer, significant_drop
from crawl.core.text import describe_patterns, printable, unmatched_notes
from crawl.core.preview import PATH_LIMIT
from crawl.analyses.tour.graph.languages import REGISTRY, UnparsableSource

PROMPTS_DIR = resources.files("crawl.analyses.tour") / "prompts"
INSTRUCTIONS_DIR = resources.files("crawl.analyses.tour") / "instructions"

PREVIEW_CHARS_PER_FILE = 800
# How much of the repository the file-selection prompt may show the model.
# The dry-run estimator counts from the same population, so it reads the
# same default rather than repeating the number.
PREVIEW_BUDGET = 1_000_000

#: The separator between two files in a codebase bundle.
BLOCK_JOIN = "\n\n"


def block_for(rel, text):
    """One file as it appears in the bundle a run sends."""
    return f"{'=' * 60}\nFile: {rel}\n{'=' * 60}\n{text}"


def target_count(previewed):
    """How many files the selection prompt asks the model for."""
    return min(50, max(20, previewed // 20))

# How many chapters a run writes: one per abstraction, and identify-abstractions.md
# asks the model for this many. WriteChapters sends its prompt once per chapter,
# so a pre-flight estimate reports the range rather than a single number.
# tests/test_call_bounds.py pins this to what that prompt still says.
CHAPTER_RANGE = (5, 10)

NO_SOURCE = ("No source files found. list_files keeps recognized source "
             "extensions outside the skipped directories, under "
             f"{DEFAULT_MAX_FILE_BYTES:,} bytes each; nothing here passed.")
CODEBASE_BUDGET = 1_000_000

# Marks a `shared` built for the pre-flight estimate rather than a run. crawl()
# sets it so SmartCrawl.prep does its work without narrating it: the estimate
# says the same things as notes under its own counts.
ESTIMATING = "estimating"
CHAPTER_CONTEXT_WINDOW = 3


class PipelineState(TypedDict, total=False):
    """The dict threaded through create_tour_flow()'s nodes (SmartCrawl >>
    ExtractGraph >> Analyze >> Relate >> WriteChapters), and read afterward by
    crawl.analyses.tour.render's renderers. Not validated at runtime -- documents the contract each node's
    untyped `shared[...]` subscripts rely on. Every key is optional at the type
    level (total=False): the caller's keys are there from the start, and the
    rest only once the node that writes them has run.

    Set by the caller before the flow runs:
      repo_path               str   directory to analyze
      instructions             str   instructions/<name>.md lens to use
      codebase_budget          int   SmartCrawl.post: char budget for the assembled codebase
                                     (--codebase-budget, CODEBASE_BUDGET env, or the constant)
      include                  list[str]  SmartCrawl.prep: --include patterns passed to list_files
      exclude                  list[str]  SmartCrawl.prep: --exclude patterns passed to list_files
      estimating               bool  set by this analysis's crawl(), which runs SmartCrawl.prep
                                     for the pre-flight estimate. The estimate reports what prep
                                     found as notes under its own counts, so prep stays quiet
                                     (coderay-46b.5)

    Optional overrides read via shared.get(...) (all have defaults):
      preview_budget           int   SmartCrawl.prep: char budget for the file preview manifest
      target_files             int   SmartCrawl.prep: target selected-file count
      chapter_context_window   int   WriteChapters.prep: # of prior chapters kept as context

    Written by SmartCrawl.prep; read by crawl.analyses.tour.sent, the manifest
    writer, and this analysis's preview():
      previewed_files          list[str]  files whose head went into the selection prompt
      source_files_found       int        files list_files kept, before the preview cap
      preview_dropped_files    list[str]  files the preview cap kept out of that prompt
      preview_manifest_chars   int        length of the manifest those heads built
      preview_file_chars       dict[str, int]  the length of each previewed file's entry in
                                     that manifest; recorded, read by no node (coderay-46b.14)
      unmatched_patterns       list[UnmatchedPattern]  --include/--exclude patterns that matched
                                     no file, for preview() to name (coderay-46b.5)

    Written by SmartCrawl.post; read by Analyze/Relate/WriteChapters.prep and
    crawl.analyses.tour.render's renderers:
      codebase                 str
      selected_files           list[str]
      selection_reasoning      str

    Written by ExtractGraph.post; read by Relate.prep:
      symbol_graph            list[dict]

    Written by Analyze.post; read by Relate/WriteChapters.prep and
    crawl.analyses.tour.render's renderers:
      summary                  str
      abstractions             list[dict]  # each with "files": list[str]
      order                    list[str]

    Written by Relate.post; read by crawl.analyses.tour.render.build_mermaid:
      relationships            list[dict]  # each with "source": "EXTRACTED" | "INFERRED"

    Written by WriteChapters; read by crawl.analyses.tour.render's renderers:
      chapters                 list[dict]  # grows one chapter at a time during exec: a failure
                                           # leaves the finished ones for the dump, a retry resumes after them
      filenames                dict[str, str]
    """
    repo_path: str
    instructions: str
    include: list
    exclude: list
    preview_budget: int
    target_files: int
    codebase_budget: int
    chapter_context_window: int
    estimating: bool
    previewed_files: list
    source_files_found: int
    preview_file_chars: dict
    unmatched_patterns: list
    codebase: str
    selected_files: list
    selection_reasoning: str
    symbol_graph: list
    summary: str
    abstractions: list
    order: list
    relationships: list
    chapters: list
    filenames: dict


def load_instructions(name):
    return read_prompt(INSTRUCTIONS_DIR, f"{name}.md")


def slug(s):
    return re.sub(r'[^a-z0-9]+', '_', s.lower()).strip('_')


# Step 1. Smart crawl: pick the files that matter
class SmartCrawl(Node):
    """First filter by extension and size (prune the obvious),
    then ask the LLM to pick the 20 to 50 files that capture the architecture
    (target_count: 5% of the manifest, held between those bounds).

    Two sizes govern that pick, and no flag or environment variable sets
    either: PREVIEW_BUDGET, which prep divides by PREVIEW_CHARS_PER_FILE into a
    cap on how many files the manifest may list, and target_count(), how many
    of those the prompt asks the model for. Each entry carries an index and a
    path on top of its capped preview, so the manifest runs a little past the
    character figure the cap was derived from. prep reads both off `shared` so
    a test can drive the crawl at a small size, and nothing on the CLI path
    writes either key, so a run gets the defaults (coderay-hr9). README.md and
    docs/estimate-token-usage.md say the same, and tests/test_main.py pins the
    keys `shared` arrives with.

    The manifest budget stays off the command line because the whole manifest
    goes out as one prompt, and nothing downstream can split it: a flag would
    let a user push that single call past the provider's input ceiling, where
    the pre-flight guard refuses it and the run ends with nothing. At the 2.5
    chars-per-token divisor call_llm measures with, the 1,000,000-char default
    already estimates around 400,000 input tokens against the 1,000,000-token
    ceiling recorded for claude-sonnet-5-5, and a smaller ceiling leaves less
    room than that. When an estimate reports files dropped before the model saw
    them, --include and --exclude are what move that count, by narrowing the
    pool the manifest is cut from. --codebase-budget does not: it sizes post's
    bundle, over files the model has already picked.

    The selection count is a request rather than a limit. prompts/select-files.md
    asks for target_count files "or fewer" and exec's normalize() checks only
    that the indices are in range. What bounds a longer answer is post's
    codebase budget, which stops reading once its characters are spent, so
    truncating the model's list here would be a second guard over one spend.
    """
    def __init__(self):
        super().__init__(max_retries=1)

    def prep(self, shared: PipelineState):
        root = shared["repo_path"]
        include, exclude = shared.get("include"), shared.get("exclude")
        unmatched = []
        all_files = list_files(root, include=include, exclude=exclude, unmatched=unmatched)
        shared["unmatched_patterns"] = unmatched
        # The pre-flight estimate runs this prep too, and reports the same facts
        # as notes under its own counts; printing here as well would put them
        # several hundred lines above (coderay-0u7.3 made the same call for the
        # drop pointer, in the other direction: that one lives in post).
        speaking = not shared.get(ESTIMATING)
        if speaking:
            # Before the refusal below: a pattern that matched nothing is the
            # likeliest reason the walk kept nothing (coderay-46b.5).
            for line in unmatched_notes(unmatched):
                # Flushed: the refusal below leaves on stderr, and a redirected
                # stdout is block-buffered, so unflushed the reason would reach
                # the log after the refusal it explains (PR #138 review).
                print(f"  {line}", flush=True)
        if not all_files:
            # SystemExit, not assert: python -O strips asserts. Without it the
            # empty manifest reaches the model, and every index it answers with
            # is out of range, so yaml_call burns its retries at full price.
            raise SystemExit(f"{NO_SOURCE} The crawl ran with {describe_patterns(include, exclude)}."
                             if include or exclude else NO_SOURCE)
        budget = shared.get("preview_budget", PREVIEW_BUDGET)
        chars_per_file = PREVIEW_CHARS_PER_FILE
        max_files = max(1, budget // chars_per_file)
        files = all_files[:max_files]
        if speaking:
            # The walk and the manifest cap both move this count, and
            # neither is visible from the selection the model returns
            # (coderay-46b.8).
            print(f"  {len(all_files):,} source files kept by the walk; "
                  f"{len(files):,} read into the selection manifest", flush=True)
        # The head of each of these goes to the model whether or not it is then
        # selected, so the manifest lists them too (coderay-3eu). The total is
        # recorded beside them because the cap above is silent: without it the
        # count of what was read cannot be told from the count list_files kept.
        shared["previewed_files"] = [os.path.relpath(p, root) for p in files]
        shared["source_files_found"] = len(all_files)
        # The cap is silent, so the files past it are named as well as counted:
        # the model cannot pick a file it never saw (coderay-05w.4).
        shared["preview_dropped_files"] = [os.path.relpath(p, root) for p in all_files[max_files:]]
        target = shared.get("target_files", target_count(len(files)))
        # Recorded so a dry run models the count this prep settled on
        # rather than recomputing the default and ignoring an override.
        shared["target_files_used"] = target

        manifest_parts = []
        # Each entry measured, not assumed at chars_per_file: a short file costs
        # the manifest less, and only a previewed file cost it anything
        # (coderay-0u7.2).
        file_chars = {}
        tally = shared.setdefault("redactions", Counts())
        for i, path in enumerate(files):
            preview = safe_read(path, max_chars=chars_per_file, tally=tally, repo=root) or ""
            rel = os.path.relpath(path, root)
            entry = f"  [{i}] {rel}\n{preview}\n"
            manifest_parts.append(entry)
            file_chars[rel] = len(entry)
        manifest = "\n".join(manifest_parts)
        shared["preview_manifest_chars"] = len(manifest)
        shared["preview_file_chars"] = file_chars

        prompt = fill(
            read_prompt(PROMPTS_DIR, "select-files.md"),
            chars_per_file=chars_per_file,
            target_count=target,
            manifest=escape_boundary(manifest),  # last, so no slot inside it is filled
        )
        return prompt, files, root

    def exec(self, inputs):
        prompt, files, root = inputs

        def normalize(result):
            indices = result["selected"]
            if not all(0 <= i < len(files) for i in indices):
                raise ValueError(f"LLM returned out of range indices: {indices}")
            return [files[i] for i in indices], result.get("reasoning", "")

        with prompt_label("select-files"):
            return yaml_call(prompt, normalize)

    def post(self, shared: PipelineState, prep_res, exec_res):
        selected, reasoning = exec_res
        root = shared["repo_path"]
        budget = shared.get("codebase_budget", CODEBASE_BUDGET)
        parts = []
        included = []
        total_chars = 0
        tally = shared.setdefault("redactions", Counts())
        # A hard cap: each block is tested before it goes in, so the bundle
        # never passes the budget, as the other budget loops already ensure
        # (coderay-op6). A block that does not fit is skipped and the later,
        # smaller picks still go in: select-files.md does not ask the model to
        # rank, so the order of its list gives no reason to stop at the first
        # file that is too big. An over-budget file is sent alone only when
        # nothing fits, rather than send nothing.
        first = None
        for p in selected:
            text = safe_read(p, tally=tally, repo=root)
            if text is None:
                continue
            block = block_for(os.path.relpath(p, root), text)
            first = first or (p, block)
            grows_by = len(block) + (len(BLOCK_JOIN) if parts else 0)
            if total_chars + grows_by > budget:
                continue
            parts.append(block)
            included.append(p)
            total_chars += grows_by
        if not parts and first:
            included.append(first[0])
            parts.append(first[1])
        shared["codebase"] = BLOCK_JOIN.join(parts)
        shared["selected_files"] = [os.path.relpath(p, root) for p in included]
        shared["selection_reasoning"] = reasoning
        dropped = len(selected) - len(included)
        if dropped:
            print(f"  Dropped {dropped} files over codebase budget ({budget:,} chars)")
        print(f"  Selected {len(included)} files ({len(shared['codebase']):,} chars)")
        # The manifest cap, not the codebase budget: files the model never saw.
        # Reported here rather than in prep because crawl() runs prep, and the
        # estimate must not answer itself with a pointer to the estimate
        # (coderay-0u7.3).
        # Read hard, like tour's own preview does: prep writes both keys
        # unconditionally before it can return, so a default here would turn
        # a rename into silence rather than an error (PR #133 review).
        never_seen = shared["preview_dropped_files"]
        if significant_drop(len(never_seen), len(shared["previewed_files"])):
            print(f"  {len(never_seen)} files never reached the file-selection prompt. "
                  + drop_pointer("tour", root, budget,
                                 shared.get("include"), shared.get("exclude")))


# Step 1.5. Extract a deterministic import graph as ground truth for Relate
class ExtractGraph(Node):
    """Parses each selected file with a per-extension tree-sitter extractor
    (src/crawl/analyses/tour/graph/languages/) and records import edges that land inside
    selected_files. A file whose extension has no registered extractor
    produces no edges -- Relate falls back to LLM-INFERRED only for
    relationships that only touch it (imports-only, Python/JS/TS/Go; see
    docs/superpowers/specs/2026-08-31-deterministic-import-graph-design.md)."""
    def __init__(self):
        super().__init__(max_retries=1)

    def prep(self, shared: PipelineState):
        return shared["repo_path"], shared["selected_files"], shared.setdefault("redactions", Counts())

    def exec(self, inputs):
        root, selected, tally = inputs
        selected_set = set(selected)
        edges = []
        covered = 0
        unparsable = 0
        failures = []       # (ext, rel_path, exception) -- extractor bugs, not hard files
        reported_exts = set()   # one full BUG line per extension; post carries the rest
        for rel_path in selected:
            ext = os.path.splitext(rel_path)[1].lower()
            extractor = REGISTRY.get(ext)
            if extractor is None:
                continue
            text = safe_read(os.path.join(root, rel_path), tally=tally, repo=root)
            if text is None:
                continue
            try:
                targets = extractor.imports(rel_path, text, selected_set, root)
            except UnparsableSource:
                # A property of the file. Nothing to act on, so nothing to say
                # per file -- post's count is the whole report (coderay-b9w).
                unparsable += 1
                continue
            except Exception as e:
                # A bug in the extractor. Named here, counted in post, and
                # worded so it cannot be mistaken for a file that would not
                # parse: a regression that broke one language entirely used to
                # read as a slightly lower coverage number (coderay-b9w).
                #
                # ONCE per extension, because the bead's own scenario is a
                # whole language broken, and sixty identical lines bury the
                # summary they are meant to lead to. post() carries the count.
                # The path and the message are repository text, so both go
                # through printable(); the path at PATH_LIMIT, since a deep
                # monorepo path truncated at 80 loses the filename, which is
                # the one part the reader needs (PR #189 review).
                if ext not in reported_exts:
                    reported_exts.add(ext)
                    print(f"  BUG: the import extractor for {ext} failed on "
                          f"{printable(rel_path, PATH_LIMIT)}: {type(e).__name__}: "
                          f"{printable(str(e), 200)}")
                failures.append((ext, rel_path, e))
                continue
            covered += 1
            for target in targets:
                edges.append({"from": rel_path, "to": target, "kind": "imports"})
        return edges, covered, unparsable, failures

    def post(self, shared: PipelineState, prep_res, exec_res):
        edges, covered, unparsable, failures = exec_res
        shared["symbol_graph"] = edges
        total = len(prep_res[1])
        # The two reasons a selected file is missing from the graph, reported
        # apart. Without the second half the coverage figure alone carried a
        # broken extractor and a repo full of hard files identically.
        line = f"  {covered}/{total} selected files covered by a deterministic import graph"
        if unparsable:
            line += f" ({unparsable} unparsable)"
        if failures:
            exts = ", ".join(sorted({ext for ext, _rel, _e in failures}))
            line += (f" -- {len(failures)} extractor failure"
                     f"{'' if len(failures) == 1 else 's'} in {exts}; "
                     "this is a bug in crawl, not in the repository")
        print(line)


# Step 2. Identify the abstractions
class Analyze(Node):
    """One LLM call, parsed through yaml_call. Given the selected files whole,
    asks for five to ten abstractions (CHAPTER_RANGE; the ceiling is enforced), each naming the
    files it lives in, and a learning order. normalize() rejects an abstraction that names a file outside
    the selection or an order that disagrees with the list. Writes `summary`,
    `abstractions` and `order`."""
    def __init__(self):
        super().__init__(max_retries=1)

    def prep(self, shared: PipelineState):
        selected = shared["selected_files"]
        files_list = "\n".join(f"- {f}" for f in selected)
        prompt = bundle_first(shared["codebase"], fill(
            read_prompt(PROMPTS_DIR, "identify-abstractions.md"),
            selected_files=untrusted(files_list, "paths"),
        ))
        return prompt, set(selected)

    def exec(self, inputs):
        prompt, selected_files = inputs

        def normalize(result):
            abstractions = result["abstractions"]
            assert isinstance(abstractions, list) and all(isinstance(a, dict) for a in abstractions), \
                f"abstractions must be a list of objects: {abstractions!r}"
            names = [a["name"] for a in abstractions]
            order = result["learning_order"]
            assert len(names) == len(set(names)), f"duplicate abstraction names: {names}"
            assert sorted(names) == sorted(order), \
                f"abstractions and learning_order disagree: {set(names) ^ set(order)}"
            for a in abstractions:
                assert "files" in a, f"{a['name']!r} is missing required field 'files'"
                files = a["files"]
                assert isinstance(files, list) and all(isinstance(f, str) for f in files), \
                    f"{a['name']!r} files must be a list of strings: {files!r}"
                bad = [f for f in files if f not in selected_files]
                assert not bad, f"{a['name']!r} files not in selected_files: {bad}"
            # One chapter per abstraction, and the estimate's worst case assumes
            # the prompt's ceiling holds; a real run got 11 (agent-projects-p45y).
            # The floor stays guidance: a two-file repo can honestly have three.
            assert len(names) <= CHAPTER_RANGE[1], \
                f"expected at most {CHAPTER_RANGE[1]} abstractions, got {len(names)}"
            return result

        with prompt_label("identify-abstractions"):
            return yaml_call(prompt, normalize)

    def post(self, shared: PipelineState, prep_res, exec_res):
        shared["summary"] = exec_res["summary"]
        shared["abstractions"] = exec_res["abstractions"]
        shared["order"] = exec_res["learning_order"]
        print(f"  Found {len(exec_res['abstractions'])} abstractions")


# Step 3. Map relationships
class Relate(Node):
    """One LLM call, parsed through yaml_call. Asks for the relationships between
    Analyze's abstractions, then tags each EXTRACTED when ExtractGraph found a
    real import edge between their files and INFERRED otherwise, so the reader
    can tell evidence from the model's reading. Writes `relationships`."""
    def __init__(self):
        super().__init__(max_retries=1)

    def prep(self, shared: PipelineState):
        listing = "\n".join(
            f"- {a['name']}: {a['description'].strip()}" for a in shared["abstractions"]
        )
        prompt = bundle_first(shared["codebase"], fill(
            read_prompt(PROMPTS_DIR, "analyze-relationships.md"),
            abstractions=listing,
        ))
        return prompt, shared["abstractions"], shared.get("symbol_graph", [])

    def exec(self, inputs):
        prompt, abstractions, symbol_graph = inputs
        files_by_name = {a["name"]: set(a.get("files", [])) for a in abstractions}

        def normalize(result):
            relationships = result["relationships"]
            assert isinstance(relationships, list) and all(isinstance(r, dict) for r in relationships), \
                f"relationships must be a list of objects: {relationships!r}"
            for r in relationships:
                for field in ("from", "to", "label"):
                    assert isinstance(r.get(field), str) and r[field], \
                        f"relationship missing/invalid {field!r}: {r!r}"
                from_files = files_by_name.get(r["from"])
                to_files = files_by_name.get(r["to"])
                extracted = bool(from_files and to_files and any(
                    edge["kind"] == "imports" and edge["from"] in from_files and edge["to"] in to_files
                    for edge in symbol_graph
                ))
                r["source"] = "EXTRACTED" if extracted else "INFERRED"
            return relationships

        with prompt_label("analyze-relationships"):
            return yaml_call(prompt, normalize)

    def post(self, shared: PipelineState, prep_res, exec_res):
        shared["relationships"] = exec_res
        print(f"  Found {len(exec_res)} relationships")


# Step 4. Write chapters SEQUENTIALLY, passing prior chapters as context
class WriteChapters(Node):
    """NOT a BatchNode. Each chapter needs the previous chapters as context so the
    tour reads as a narrative, not a pile of disconnected pages."""
    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared: PipelineState):
        by_name = {a["name"]: a for a in shared["abstractions"]}
        order = shared["order"]
        filenames = {n: f"{i+1:02d}_{slug(n)}.md" for i, n in enumerate(order)}
        chapter_list = "\n".join(f"- [{n}]({filenames[n]})" for n in order)
        instructions = load_instructions(shared.get("instructions", "beginner-tutorial"))
        # Finished chapters land in shared one at a time, so a failure that
        # ends the run leaves every body written so far for the run-state
        # dump, and a retry attempt resumes after them instead of buying them
        # again (coderay-5wu.3). exec sees no shared, so it is handed the list.
        shared["chapters"] = []
        return {
            "by_name": by_name,
            "order": order,
            "filenames": filenames,
            "chapter_list": chapter_list,
            "codebase": shared["codebase"],
            "instructions": instructions,
            "context_window": shared.get("chapter_context_window", CHAPTER_CONTEXT_WINDOW),
            "chapters": shared["chapters"],
        }

    def exec(self, ctx):
        chapters = ctx["chapters"]
        prev_chapters = [c["content"] for c in chapters]
        total = len(ctx["order"])
        window = ctx["context_window"]
        for i, name in enumerate(ctx["order"]):
            if i < len(chapters):
                continue  # finished on an earlier attempt
            print(f"  Chapter {i+1}/{total}: {printable(name, 80)}")
            recent = prev_chapters[-window:] if window else prev_chapters
            prev = "\n\n---\n\n".join(recent) if recent else "(This is the first chapter.)"
            prompt = bundle_first(ctx["codebase"], fill(
                read_prompt(PROMPTS_DIR, "write-chapter.md"),
                name=name,
                description=ctx["by_name"][name]["description"],
                chapter_num=i + 1,
                total=total,
                prev_chapters=prev,
                chapter_list=ctx["chapter_list"],
                instructions=ctx["instructions"],
            ))
            try:
                with prompt_label("write-chapter"):
                    content = call_llm(prompt)
            except ResponseTruncated as e:
                # Re-raised only to name which chapter of how many overran;
                # staying out of the node's retry loop is the exception class's
                # own doing (coderay-q2r.46, coderay-n9j).
                raise ResponseTruncated(
                    f"Chapter {i+1}/{total} ({name}) overran the output cap: {e}") from e
            chapters.append({"name": name, "filename": ctx["filenames"][name], "content": content})
            prev_chapters.append(content)

    def post(self, shared: PipelineState, prep_res, exec_res):
        shared["filenames"] = prep_res["filenames"]
