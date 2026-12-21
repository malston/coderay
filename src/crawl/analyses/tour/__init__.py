"""tour: the default analysis. Crawls a repo, extracts a deterministic import
graph, identifies abstractions, relates them, and writes a multi-chapter tour."""
import os
import time
from datetime import date, datetime

from crawl.core import (Counts, ensure_priced, get_usage, open_prompt_log,
                        reset_usage, resolve_provider_and_model)
from crawl.core.env import env_defaults
from crawl.core.text import (add_pattern_arguments, codebase_budget_argument,
                             pattern_flags, pattern_record, printable, unmatched_notes)
from crawl.core.runner import (append_run_log, flag_instructions, format_session_summary,
                                keeping_results, open_run_log,
                                report_redactions, require_directory, run_flow,
                                run_state_writer, write_manifest)
from crawl.analyses.tour.flow import create_tour_flow
from crawl.analyses.tour.nodes import (CODEBASE_BUDGET, ESTIMATING,
                                       PREVIEW_CHARS_PER_FILE, PipelineState,
                                       SmartCrawl)
from crawl.core.drop_advice import drop_note, significant_drop
from crawl.core.preview import PATH_LIMIT, Preview, aborts
from crawl.core.estimate import Prompt, cached_prefix_chars, shell_chars
from crawl.analyses.tour.render import (
    available_lenses,
    build_mermaid,
    clear_chapter_files,
    clear_listed_chapter_files,
    default_output_dir,
    write_chapter_files,
    write_index_html,
    write_index_md,
)

NAME = "tour"

def build_flow():
    return create_tour_flow()

def add_arguments(parser) -> None:
    parser.add_argument("--instructions", default="beginner-tutorial", choices=available_lenses())
    add_pattern_arguments(parser)
    parser.add_argument("--codebase-budget", **codebase_budget_argument(CODEBASE_BUDGET))

# A chapter can run past the 16384-token default on a large abstraction
# (coderay-q2r.46); backend raises its cap the same way.
ENV_DEFAULTS = {"LLM_MAX_OUTPUT_TOKENS": "32768"}

# Left out of the failure dump: the assembled source and the import graph
# both regenerate without an LLM call, and the source can be a megabyte.
INPUT_KEYS = frozenset({"codebase", "symbol_graph"})

def sent(shared):
    """What left the machine: the selected files, whole, every file whose
    preview went into the selection prompt (coderay-3eu), and the pattern flags
    that narrowed the walk (coderay-46b.6)."""
    return {"files": shared.get("selected_files", []),
            "previewed_files": shared.get("previewed_files", []),
            **pattern_record(shared)}


#: What crawl() records on `shared` when SmartCrawl.prep refused the repository,
#: carrying the reason the node raised. prep raises SystemExit rather than
#: returning, and the crawl is a plain function whose caller may be the CLI, so
#: the refusal has to survive as data for preview to report it.
CRAWL_REFUSED = "crawl_refused"


def crawl(args):
    """The crawl step, run once and projected two ways by preview and
    prompt_plan. Returns SmartCrawl's own `shared`; the shape stays private to
    this analysis (coderay-lfd).

    Reuses SmartCrawl's prep(), which records the previewed files, the dropped
    files and the manifest length on `shared`, rather than rebuilding its
    preview-manifest logic here."""
    shared = init_shared(args)
    shared[ESTIMATING] = True
    try:
        SmartCrawl().prep(shared)
    except SystemExit as no_source:
        shared[CRAWL_REFUSED] = str(no_source)
    return shared


def preview(args, crawled=None) -> Preview:
    """What the crawl step found, before any LLM call: every file whose head goes
    into the file-selection prompt, and every file the preview cap kept out of it.

    "Source files found" is what list_files returned, not what is on disk: it has
    already dropped unrecognized extensions, skipped directories, anything over
    the size ceiling, what git ignores, and anything --include/--exclude ruled out.
    The model cannot pick a file it never saw, so the cap is the number that
    decides whether this analysis reads the repo or a slice of it.

    --codebase-budget is accepted and does not move these counts: it sizes the
    analyze, relate and chapter prompts, which no file crawl reaches.
    --include/--exclude do move them: they narrow the files list_files returns,
    which is the pool the manifest is cut from. Past a significant drop that is
    what the advice names: the cap is a file-count cap, so the ranking is by
    file count and the note says it is measuring the pool the model may pick
    from rather than a bundle it never sized (coderay-0u7.3)."""
    shared = crawl(args) if crawled is None else crawled
    if CRAWL_REFUSED in shared:
        return {"counts": {"source files found": 0, "read into the selection pass": 0,
                           "dropped before the model saw them": 0},
                "files": {"previewed": [], "dropped before the model saw them": []},
                "included": [], "dropped": [],
                "notes": [*unmatched_notes(shared["unmatched_patterns"]),
                          aborts(shared[CRAWL_REFUSED])]}
    previewed = shared["previewed_files"]
    dropped = shared["preview_dropped_files"]
    found = shared["source_files_found"]
    notes = unmatched_notes(shared["unmatched_patterns"])
    if dropped:
        notes.append(
            f"{len(dropped):,} of {found:,} source files never reach the file-selection "
            f"prompt: it holds {len(previewed):,} at {PREVIEW_CHARS_PER_FILE:,} chars "
            "each. The model cannot pick a file it never saw.")
    if significant_drop(len(dropped), len(previewed)):
        # One slot per file, because that is what the cap spends: every
        # manifest entry is capped at the same PREVIEW_CHARS_PER_FILE, so
        # ranking by characters would order the same groups while quoting a
        # share of something the cap never measured.
        notes.append(drop_note(dropped, {rel: 1 for rel in previewed},
                               unit="of the files the model may pick from",
                               scope="among the files the model may pick from",
                               cause="the file-selection cap"))
    return {"counts": {"source files found": found,
                       "read into the selection pass": len(previewed),
                       "dropped before the model saw them": len(dropped)},
            "files": {"previewed": previewed, "dropped before the model saw them": dropped},
            "included": previewed, "dropped": dropped, "notes": notes}



def init_shared(args) -> PipelineState:
    include, exclude = pattern_flags(args)
    return {"repo_path": args.repo_path, "instructions": args.instructions,
            "codebase_budget": args.codebase_budget, "include": include, "exclude": exclude,
            "redactions": Counts()}


def prompt_plan(args, crawled):
    """Five prompts. The file-selection prompt is sized from the manifest the
    crawl assembled. The other three carry the codebase bundle, which is built
    from files the model picks, so no pre-flight step can size it: they are
    sized by estimated_codebase_chars, with a note saying so (coderay-3le)."""
    from .nodes import CHAPTER_RANGE, PROMPTS_DIR, load_instructions
    from .render import estimated_codebase_chars
    # A run bundles the target_files the model picks, not every readable file.
    # estimated_codebase_chars models that (coderay-3le): `likely` prices the
    # run and `most` is the ceiling no run can exceed.
    #
    # This opens every previewed file again, and that is not a repeat of the
    # crawl's read. What it keeps is each file's character count and whether the
    # file decodes at all; reading is how it learns both, and it discards the
    # text. The crawl's safe_read(path, max_chars=PREVIEW_CHARS_PER_FILE) calls
    # f.read(n), which stops early, so it never had a length to hand over.
    #
    # os.path.getsize is not the shortcut it looks like. Measured on 1,250 files
    # from a real repository: the byte size differs from the character count for
    # 761 of them, worst gap 1,054 characters, and a stat cannot tell you a file
    # fails to decode -- which the note below reports on purpose. The read it
    # would replace costs 2.4 ms more than the crawl's own read over those files.
    paths = [os.path.join(args.repo_path, f)
             for f in crawled.get("previewed_files", [])]
    bundle = estimated_codebase_chars(paths, args.repo_path, args.codebase_budget)
    # The lens fills {instructions} in every chapter prompt, and the lenses
    # differ by hundreds of bytes, so --instructions moves this number.
    lens = len(load_instructions(args.instructions))
    # The bead is coderay-3le. It belongs in this comment, not in the note: a
    # reader sizing a run has no use for an issue id.
    guess = ("the codebase figure models the files a run sends rather than the whole "
             "repository, but which files the model picks is not knowable in advance. "
             "Against five recorded runs it landed between 0.7x and 2.3x the real "
             "bundle. The input-ceiling check below uses the most a run could send "
             "instead, since a guard that predicts a refusal must not read low")
    # A run is not refused for an unreadable repository: post skips every file
    # it cannot read, and Analyze, Relate and every chapter call go out against
    # an empty codebase, paid for at the figure above. Nothing else says so.
    if bundle.readable != bundle.previewed:
        guess += (
            f". None of the {bundle.previewed} source files here could be read, so a "
            "real run would send an empty codebase to every call and pay for it"
            if bundle.readable == 0 else
            f". Only {bundle.readable} of {bundle.previewed} source files could be "
            "read, so the figure rests on that much of the repository")
    return [
        Prompt("select-files.md",
               shell_chars(PROMPTS_DIR, "select-files.md",
                           ("manifest", "target_count", "chars_per_file")),
               crawled.get("preview_manifest_chars", 0), (1, 1)),
        Prompt("identify-abstractions.md",
               shell_chars(PROMPTS_DIR, "identify-abstractions.md",
                           ("selected_files",), bundled=True),
               bundle.likely, (1, 1), note=guess, body_max_chars=bundle.most,
               cached_chars=cached_prefix_chars(bundle.likely)),
        Prompt("analyze-relationships.md",
               shell_chars(PROMPTS_DIR, "analyze-relationships.md",
                           ("abstractions",), bundled=True),
               bundle.likely, (1, 1), body_max_chars=bundle.most,
               cached_chars=cached_prefix_chars(bundle.likely)),
        Prompt("write-chapter.md",
               shell_chars(PROMPTS_DIR, "write-chapter.md",
                           ("instructions", "name", "description", "chapter_num",
                            "total", "prev_chapters", "chapter_list"), bundled=True),
               bundle.likely + lens, CHAPTER_RANGE,
               body_max_chars=bundle.most + lens,
               cached_chars=cached_prefix_chars(bundle.likely),
               note=f"one call per chapter; identify-abstractions.md asks for "
                    f"{CHAPTER_RANGE[0]} to {CHAPTER_RANGE[1]} abstractions"),
    ]


def run(args) -> None:
    require_directory(args.repo_path)

    provider, model = resolve_provider_and_model()
    ensure_priced(provider, model)

    name = os.path.basename(os.path.abspath(args.repo_path))
    out = args.out or default_output_dir(args.repo_path, args.instructions)
    os.makedirs(out, exist_ok=True)

    reset_usage()
    open_prompt_log(out)
    log = open_run_log(out, "\n".join([
        f"crawl {NAME}",
        f"started:  {datetime.now().astimezone().isoformat(timespec='seconds')}",
        f"target:   {os.path.abspath(args.repo_path)}",
        f"output:   {os.path.abspath(out)}",
        f"lens:     {args.instructions}",
        f"model:    {provider}/{model}",
    ]))
    wall_start = time.perf_counter()

    shared = init_shared(args)
    dump_run_state = run_state_writer(out, shared, INPUT_KEYS)
    with env_defaults(ENV_DEFAULTS):
        run_flow(build_flow(), shared, out, dump_run_state, log)

    def write_tour():
        chapters = shared["chapters"]
        mermaid = build_mermaid(shared["abstractions"], shared["relationships"])
        generated_at = date.today().isoformat()
        # A --out the user chose loses only what crawl's last index listed:
        # see clear_chapter_files for why it is not swept whole.
        removed = clear_listed_chapter_files(out) if args.out else clear_chapter_files(out)
        if removed:
            print(f"  Removed {len(removed)} chapter file{'s' if len(removed) != 1 else ''} "
                  f"an earlier run left in {out}: {', '.join(printable(n, PATH_LIMIT) for n in removed)}")
        write_chapter_files(chapters, name, out, shared["relationships"], generated_at)
        write_index_md(chapters, name, args.instructions, shared["summary"], mermaid, out, generated_at)
        write_index_html(
            chapters, name, args.instructions, shared["summary"], mermaid,
            shared["selected_files"], shared["selection_reasoning"], out, generated_at,
        )
        write_manifest(NAME, name, flag_instructions(args.repo_path, sent(shared)), out, get_usage())

    # shared holds every paid result by now; a failed write, or an interrupt,
    # keeps it as a failed node would.
    keeping_results(write_tour, shared, out, dump_run_state, log)
    wall_seconds = time.perf_counter() - wall_start

    append_run_log(log, "\n".join(
        ["chapters:"] + [f"  {i}. {printable(ch['name'], PATH_LIMIT)}"
                         for i, ch in enumerate(shared["chapters"], 1)]))

    report_redactions(shared)
    print(f"\nWrote tour to {out}/")
    print(f"  Open {out}/index.html in a browser")
    print()
    summary = format_session_summary(get_usage(), wall_seconds)
    print(summary)
    append_run_log(log, f"wrote:    {os.path.abspath(out)}/index.html\n\n{summary}")
