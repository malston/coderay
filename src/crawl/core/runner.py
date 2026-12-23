"""Runs a pipeline flow against a shared state dict, common to any analysis."""
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone

from .call_llm import (cache_enabled, forget_unguarded_reports, get_usage,
                       open_prompt_log, resolve_provider_and_model)
from .env import env_defaults
from .files import append_log, start_log, write_text_atomic
from .preview import PATH_LIMIT
from .pricing import cost_for, ensure_priced
from .render import render_html, render_markdown
from .text import printable

def require_directory(repo_path):
    """SystemExit unless `repo_path` is a directory a crawl can walk.

    Exit code 1, no usage line -- not argparse's ap.error() (code 2, usage
    printed), a sanctioned exception (see Global Constraints): the callers have
    no parser in scope, and threading one through isn't worth it for one check.
    Without it os.walk's default onerror=None swallows the OSError and a typo'd
    path reports the same clean zeros as a repo that really is empty."""
    if not os.path.isdir(repo_path):
        raise SystemExit(f"{repo_path} is not a directory")
    # isdir() is True for a directory with no read or execute permission, and
    # os.walk then swallows the PermissionError and yields nothing -- the same
    # clean zeros this guard exists to prevent.
    if not os.access(repo_path, os.R_OK | os.X_OK):
        raise SystemExit(f"{repo_path} cannot be read")


def run_flow(flow, shared, out_dir, dump_state, log=None):
    """Run `flow` against `shared`, keeping its partial progress on failure
    (see keeping_results)."""
    keeping_results(lambda: flow.run(shared), shared, out_dir, dump_state, log)


def keeping_results(step, shared, out_dir, dump_state, log=None):
    """Call `step()`. On an unhandled exception, or Ctrl-C, call
    `dump_state(shared, out_dir)` to write whatever results `shared` holds,
    say where they landed on stderr beside the traceback, and re-raise (an
    interrupt keeps its exit status). A dump that fails is
    reported the same way, and when the response cache is on the report adds
    that a rerun does not pay again (agent-projects-8c3n); the step's own error
    is still the one that propagates. A dump that returns None had nothing to
    write and says nothing. Covers the report write as well as the flow: once the flow has
    returned, `shared` holds every paid result, and a renderer error loses
    them just as a failed node would (coderay-5wu.4)."""
    try:
        step()
    except (Exception, SystemExit, KeyboardInterrupt) as why:
        what = "Run interrupted" if isinstance(why, KeyboardInterrupt) else "Run failed"
        try:
            state_path = dump_state(shared, out_dir)
        except Exception as e:  # the dump's own error is printed here; the step's is what propagates
            print(f"\n{what}, and the partial run state could not be written to {out_dir}: {type(e).__name__}: {e}",
                  file=sys.stderr)
            if cache_enabled():
                print("The replies received so far are in the response cache: the same command with "
                      "--out naming another folder does not pay for them again.", file=sys.stderr)
        else:
            if state_path:
                print(f"\n{what}. Wrote partial run state to {state_path}", file=sys.stderr)
        # The run log otherwise ends at its header and reads like a run still
        # going. The message carries model output and repository text, so it
        # goes through printable() as the chapter titles do (coderay-189).
        append_run_log(log, f"failed:   {printable(f'{type(why).__name__}: {why}', PATH_LIMIT)}")
        raise

def write_run_state(shared, out_dir, skip=frozenset()):
    """Write `shared`, minus the keys in `skip`, to run_state.json in out_dir
    and return the path, or None when nothing is left to write.

    Every LLM result a pipeline has produced so far lives in `shared`, so this
    is what the user gets back when a later node fails (coderay-q2r.49). The
    caller passes the pipeline's input keys as `skip`: the source bundle is
    free to regenerate and can be most of a megabyte. Values JSON cannot
    represent are written as their str(). Serialized in full before the file
    is opened, so a serialization error cannot leave a truncated file."""
    results = {k: v for k, v in shared.items() if k not in skip}
    if not results:
        return None
    return _write_json(os.path.join(out_dir, "run_state.json"), results)


def _write_json(path, obj):
    """Serialize in full before any file is touched, so a serialization error
    cannot leave a truncated or empty file passing for a record; the write
    itself is atomic for the same reason."""
    return write_text_atomic(path, json.dumps(obj, indent=2, default=str))


def run_state_writer(out_dir, shared, input_keys):
    """Remove the run_state.json and manifest.json an earlier run left in
    out_dir (the default output directory is the same run to run, and either
    would describe the wrong run beside this one's output) and return the dump
    callable keeping_results takes: `shared` minus the keys present before the
    flow ran and the analysis's INPUT_KEYS, which regenerate without an LLM
    call and can be most of a megabyte."""
    for stale in ("run_state.json", "manifest.json", STOPPED_MANIFEST):
        if os.path.exists(os.path.join(out_dir, stale)):
            os.remove(os.path.join(out_dir, stale))
    inputs = frozenset(shared) | input_keys
    return lambda s, o: write_run_state(s, o, skip=inputs)


def repo_name_of(repo_path):
    """The repo's directory name, used for the output folder and the page title.

    One helper so the name the overview prompt is given always matches the name
    rendered on the page. Resolving to an absolute path first keeps a relative
    repo_path (".", "../thing/") from yielding a useless name."""
    return os.path.basename(os.path.abspath(repo_path))

def default_output_dir(repo_path, analysis_name):
    """Anchored on the current working directory, not this file's location, so
    output lands in the same place whether crawl runs from an editable checkout
    or as an installed tool."""
    name = repo_name_of(repo_path)
    return os.path.join(os.getcwd(), "output", f"{name}-{analysis_name}")


def make_output_dir(named, default):
    """Create the folder a run writes into and return it: `named`, the --out the
    user gave, or else `default`, the folder crawl names under output/.

    `named` is taken as given, links included. A default folder that is a
    symlink, or that sits in an output/ that is one, a dangling one included,
    stops the run before anything under it is created, removed or written:
    --out is how the user says a linked folder is the one they mean.

    Then it tries a write in the folder, which leaves nothing there, and stops
    the run when that fails, so callers call this before the first model call
    (agent-projects-8c3n).

    This checks what is there when the run starts (agent-projects-fqos)."""
    if not named:
        for folder in (os.path.dirname(default), default):
            if os.path.islink(folder):
                raise SystemExit(
                    f"crawl: {printable(folder, PATH_LIMIT)} is a symlink, and crawl does not "
                    "follow one to its default output folder. If you made it, name the folder "
                    "with --out.")
    out_dir = named or default
    try:
        os.makedirs(out_dir, exist_ok=True)
        # A write, since os.access reads the mode bits and misses a full disk;
        # a byte, since a full disk can still create an empty file.
        with tempfile.TemporaryFile(dir=out_dir) as probe:
            probe.write(b"x")
    except OSError as e:
        # Not str(e): it can hold the probe's random name.
        raise SystemExit(
            f"crawl: cannot write to the output folder {printable(out_dir, PATH_LIMIT)}: "
            f"{e.strerror or type(e).__name__}. No model was called. Name another folder "
            "with --out.") from None
    return out_dir


def write_report(analysis, name, shared, out_dir):
    """Render the analysis and write index.md and index.html into out_dir.

    The one write path for a real run and for the golden fixtures, so the two
    cannot drift. Returns out_dir."""
    os.makedirs(out_dir, exist_ok=True)
    write_text_atomic(os.path.join(out_dir, "index.md"), render_markdown(analysis, name, shared))
    write_text_atomic(os.path.join(out_dir, "index.html"), render_html(analysis, name, shared))
    return out_dir


# A stopped run's record of what left the machine, under its own name: in a
# reused --out a manifest.json would sit beside an earlier run's index.html
# and read as that run's (PR review).
STOPPED_MANIFEST = "manifest.stopped.json"


def flag_instructions(repo_path, described):
    """`described` (an analysis's sent() record) with `instruction_shaped`
    added when the files it lists hold lines that read like instructions
    aimed at an AI, and the note printed; unchanged otherwise (coderay-ful.2).
    Every path that writes a manifest goes through this."""
    from . import injection
    if "files" not in described:
        return {**described, "instruction_scan": injection.NOT_SCANNED}
    # The tour also sends the head of every file it previewed for selection.
    rels = [*described["files"], *described.get("previewed_files", [])]
    try:
        hits = injection.scan(repo_path, rels)
    except Exception as e:  # advice only: a failure must not fail a run that succeeded (PR review)
        print(f"crawl: could not scan for instruction-shaped text: {e}", file=sys.stderr)
        return {**described, "instruction_scan": f"failed: {printable(str(e), 200)}"}
    if not hits:
        return described
    print(f"  NOTE: {injection.note(hits)}", flush=True)
    return {**described, "instruction_shaped": injection.records(hits)}


def write_manifest(analysis_name, repo_name, described, out_dir, usage, filename="manifest.json"):
    """Write manifest.json beside the report: which repo content the prompts
    carried, as the analysis's own sent(shared) describes it (`described`:
    file paths for most, commit hashes for git-history, plus the
    --include/--exclude a filtered run used, coderay-46b.6); `llm`, the provider
    and model pairs this run called live (`usage` is its slice of the usage
    log); `cached_calls`, how many prompts the local response cache answered,
    which never left the machine; and when. Repo content leaves the machine on
    a live run, and this is the record of what did (coderay-3eu). Returns the
    path."""
    live = {(u["provider"], u["model"]) for u in usage if not u["cached"]}
    manifest = {
        "analysis": analysis_name,
        "repo": repo_name,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "llm": [{"provider": p, "model": m} for p, m in sorted(live)],
        "cached_calls": sum(1 for u in usage if u["cached"]),
        **described,
    }
    return _write_json(os.path.join(out_dir, filename), manifest)


def open_run_log(out_dir, header):
    """Start run.log in out_dir with `header` and return its path, or None when
    it cannot be written.

    Opened before the first node runs, so a run that dies early still leaves a
    record of what was attempted: write_run_state has nothing to write until a
    node has produced a result, and manifest.json is only written once the
    report is. A log an earlier run left is replaced by a new file, since the
    default out_dir is the same one run to run and that log would read as this
    one's; `tail -F` follows from one run to the next and `tail -f` does not.
    Appended to from then on, not written atomically as manifest.json is: a
    rename swaps the file out from under a reader following it (coderay-189)."""
    path = os.path.join(out_dir, "run.log")
    try:
        start_log(path, header)
    except OSError as e:
        print(f"Could not open the run log at {path}: {type(e).__name__}: {e}",
              file=sys.stderr, flush=True)
        return None
    return path


def append_run_log(path, text):
    """Add `text` to the run log at `path`, or do nothing when there is none.

    A failure prints and the run carries on: everything appended is written
    after the report is, so there is no paid result left to lose. It is not
    swallowed the way _log_prompt swallows one, though -- the cost figure this
    carries is recorded nowhere else, and a log that quietly stopped short
    reads exactly like a run that did."""
    if not path:
        return
    try:
        append_log(path, text)
    except OSError as e:
        print(f"Could not write the run log at {path}: {type(e).__name__}: {e}",
              file=sys.stderr, flush=True)


#: What a call made outside any prompt_label block is listed as. The record
#: carries None there; the summary needs a name to print.
UNLABELED = "unlabeled"


def _cost_of(records):
    """Dollar cost of these records, or 'unknown' when any record's
    (provider, model) has no pricing entry."""
    costs = [cost_for(r["provider"], r["model"], r) for r in records]
    return "unknown" if any(c is None for c in costs) else f"${sum(costs):.4f}"


def _token_counts(records):
    return (f"{sum(r['input_tokens'] for r in records)} input, "
            f"{sum(r['output_tokens'] for r in records)} output, "
            f"{sum(r['cache_read_tokens'] for r in records)} cache read, "
            f"{sum(r['cache_write_tokens'] for r in records)} cache write")


def _cached_note(records):
    """How many of these calls the local response cache answered. call_llm
    records a hit as a zero-token call, so without this '6 calls' could be one
    live call and five cached ones (coderay-fxs.1)."""
    cached = sum(1 for r in records if r.get("cached"))
    return f" ({cached} cached)" if cached else ""


def _by_call(usage_records):
    """One line per prompt label, in the order the labels first ran, so the
    list reads as the pipeline's own order (coderay-bz3). Grouped on the label
    call_llm already names each call by, which is the name prompt_log.jsonl
    uses, rather than a second vocabulary for the same calls."""
    groups = {}
    for r in usage_records:
        groups.setdefault(r.get("label") or UNLABELED, []).append(r)
    rows = [(
        label,
        f"{len(records)} call" + ("" if len(records) == 1 else "s") + _cached_note(records),
        _cost_of(records),
        f"{sum(r['duration_s'] for r in records):.0f}s",
        _token_counts(records),
    ) for label, records in groups.items()]
    # Each column is sized from what it holds, not from a guess at it: a tour
    # of ten chapters prints "10 calls", and a fixed width for "9 calls" puts
    # that row one character out of line with every other (PR 154 review).
    widths = [max(len(row[i]) for row in rows) for i in range(4)]
    return ["By call:"] + [
        f"  {label:<{widths[0]}}  {calls:<{widths[1]}}  {cost:<{widths[2]}}  "
        f"{seconds:>{widths[3]}}  {counts}"
        for label, calls, cost, seconds, counts in rows
    ]


def format_session_summary(usage_records, wall_seconds):
    """Render the actual-run Session summary from call_llm.get_usage() records
    and total wall-clock seconds. Cost prints as 'unknown' if any record's
    (provider, model) has no pricing entry."""
    total_api_duration = sum(r["duration_s"] for r in usage_records)

    lines = [
        "Session",
        f"Total cost:            {_cost_of(usage_records)}",
        f"Total duration (API):  {total_api_duration:.0f}s",
        f"Total duration (wall): {wall_seconds:.0f}s",
        f"Usage:                 {_token_counts(usage_records)}",
    ]
    if usage_records:
        lines += _by_call(usage_records)
    return "\n".join(lines)


def report_redactions(shared):
    """Print one line naming how many secrets were stripped before any prompt
    left the machine, or nothing when the tally is empty or absent."""
    counts = shared.get("redactions")
    if not counts:
        return
    print(f"  Redacted {counts.total()} secrets ({counts.describe()}) "
          "before sending to the LLM.")


def _record_a_paid_stop(analysis, name, shared, out_dir, usage, wall_start):
    """For a run that stopped after it made model calls: write manifest.json
    (marked stopped_early) and print the Session summary, which the success
    path alone used to do. A stop before any call left the machine records
    nothing, as before. --propose-patterns made a stop after a paid call a
    likely path rather than a rare one (coderay-ful.6). The run's own error
    is what propagates; a failure here is only reported."""
    if not usage:
        return
    try:
        write_manifest(analysis.NAME, name,
                       {**flag_instructions(shared["repo_path"], analysis.sent(shared)),
                        "stopped_early": True},
                       out_dir, usage, filename=STOPPED_MANIFEST)
    except Exception as e:
        print(f"manifest.json could not be written for the stopped run: {e}", file=sys.stderr)
    print(format_session_summary(usage, time.perf_counter() - wall_start), flush=True)


def run_analysis(analysis, args):
    """Run one analysis, write its index.md, index.html and manifest.json, and
    print the Session summary of the calls it made. Returns out_dir.

    The output directory is created before the flow runs, because an analysis
    may write extra files into it during the run. If the flow or the report
    write raises, whatever the flow added to `shared` is written to
    run_state.json there and the exception propagates (run_state_writer)."""
    provider, model = resolve_provider_and_model()
    out_dir = make_output_dir(args.out, default_output_dir(args.repo_path, analysis.NAME))
    # Before any call, as tour does, so the Session summary prints a cost
    # rather than `unknown` and the run does not stop mid-flight to ask. After
    # the folder, so nobody types prices for a run that cannot start.
    ensure_priced(provider, model)
    open_prompt_log(out_dir)

    name = repo_name_of(args.repo_path)
    shared = analysis.init_shared(args)
    dump = run_state_writer(out_dir, shared, getattr(analysis, "INPUT_KEYS", frozenset()))
    first_call = len(get_usage())  # the manifest records this run's calls, not an embedder's
    forget_unguarded_reports()  # the ceiling warning is per run (coderay-6dl)
    wall_start = time.perf_counter()

    def run_and_report():
        with env_defaults(getattr(analysis, "ENV_DEFAULTS", {})):
            analysis.build_flow().run(shared)
        write_report(analysis, name, shared, out_dir)
        write_manifest(analysis.NAME, name, flag_instructions(args.repo_path, analysis.sent(shared)),
                       out_dir, get_usage()[first_call:])

    try:
        keeping_results(run_and_report, shared, out_dir, dump)
    except (Exception, SystemExit, KeyboardInterrupt):
        _record_a_paid_stop(analysis, name, shared, out_dir, get_usage()[first_call:], wall_start)
        raise

    report_redactions(shared)
    print(f"\nWrote {analysis.NAME} to {out_dir}/")
    print(f"  Open {out_dir}/index.html in a browser")
    print()
    print(format_session_summary(get_usage()[first_call:], time.perf_counter() - wall_start))
    return out_dir
