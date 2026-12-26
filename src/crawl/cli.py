"""crawl: dispatches to a named analysis subcommand."""
import argparse
import contextlib
import sys
from importlib.metadata import version

from crawl.analyses import ANALYSES
from crawl.core.call_llm import max_output_tokens, resolve_provider_and_model
from crawl.core.env import env_defaults, load_dotenv
from crawl.core.estimate import estimate, format_estimate, resolve_for_estimate
from crawl.core.files import GitCannotAnswer
from crawl.core.preview import LaidOut, aborted, aborts, format_preview
from crawl.core.runner import require_directory
from crawl.core.text import printable
from crawl.core.token_count import CountError, measure

ESTIMATE = "estimate-token-usage"

UNMEASURED_NOTE = (
    "Token counts are not measured: this analysis has no repository text to "
    "sample before a run, so --count-tokens fell back to the provider's default "
    "chars-per-token ratio.")

# A flag a real run takes that has no meaning here: nothing is written, so
# accepting it would promise the user an output that never appears.
NOT_PREVIEWABLE = ("--out",)


def _add_analysis_parsers(subparsers, previewing):
    """One subparser per analysis, reusing each analysis's own add_arguments so a
    flag is declared once. The preview parsers then drop the flags that only a
    real run can honor."""
    for name, analysis in ANALYSES.items():
        sub = subparsers.add_parser(name)
        sub.add_argument("repo_path")
        if not previewing:
            sub.add_argument("--out", default=None)
        analysis.add_arguments(sub)
        if previewing:
            # Declared here rather than in any analysis's add_arguments: it
            # changes how this command prints a Preview, and a real run has no
            # Preview to print (coderay-05w.3).
            sub.add_argument("--verbose", action="store_true",
                             help="list the files behind each count, not just how many")
            sub.add_argument("--count-tokens", action="store_true",
                             help="measure tokens-per-char on a sample of the repository "
                                  "text with the provider's own tokenizer, instead of "
                                  "assuming the provider's default chars-per-token "
                                  "ratio. Needs the provider's API key "
                                  "(and network) for Anthropic and Gemini")
            _drop_arguments(sub, NOT_PREVIEWABLE)


def _drop_arguments(parser, flags):
    """Remove flags an analysis declared for its real run, so the preview refuses
    them with argparse's own "unrecognized arguments" rather than accepting one
    and silently doing nothing with it."""
    for action in [a for a in parser._actions if set(a.option_strings) & set(flags)]:
        parser._remove_action(action)
        for group in parser._action_groups:
            if action in group._group_actions:
                group._group_actions.remove(action)
        for option in action.option_strings:
            parser._option_string_actions.pop(option, None)


def _resolve_for_count():
    """The provider and model a count is asked of, exiting where none resolves."""
    try:
        return resolve_provider_and_model()
    except RuntimeError as err:
        sys.exit(f"crawl: --count-tokens needs a provider to ask. {err}")


def _outbound_note(name, args):
    """crawl.outbound's note for a target below a repository root, in both the
    estimate and the real run (coderay-ful.3). git-history refuses a
    subdirectory, so it never gets one."""
    if name == "git-history":
        return None
    from crawl.outbound import note
    try:
        return note(args.repo_path, getattr(args, "include", None), getattr(args, "exclude", None))
    except (Exception, GitCannotAnswer) as e:  # advice only: it must never stop the run (PR review)
        print(f"crawl: could not check for imports outside the target: {e}", file=sys.stderr)
        return None


def _measure(provider, model, text):
    try:
        return measure(provider, model, text)
    except CountError as err:
        sys.exit(f"crawl: --count-tokens could not count. {err}")


def main():
    # Before any provider is resolved, so the key can live in .env rather than
    # in the shell where every other process would inherit it (coderay-ebq).
    load_dotenv()

    parser = argparse.ArgumentParser(prog="crawl")
    parser.add_argument("--version", action="version", version=f"crawl {version('crawl')}")
    subparsers = parser.add_subparsers(dest="analysis", required=True)
    _add_analysis_parsers(subparsers, previewing=False)

    # The same table again, one level down, so each analysis's own flags reach
    # its crawl step and the preview reflects the run it previews. A flag the
    # crawl step ignores is still accepted, so the command line matches a real
    # run -- tour's --codebase-budget sizes prompts no file crawl reaches.
    estimate_parser = subparsers.add_parser(ESTIMATE)
    _add_analysis_parsers(
        estimate_parser.add_subparsers(dest="estimate_analysis", required=True),
        previewing=True)

    args = parser.parse_args()
    if args.analysis == ESTIMATE:
        analysis = ANALYSES[args.estimate_analysis]
        require_directory(args.repo_path)
        # The crawlers print progress in-band with a real run's log. Here stdout
        # is a single formatted report, so their chatter goes to stderr and the
        # report stays pipeable (coderay-pqj).
        with contextlib.redirect_stdout(sys.stderr):
            # One crawl, two projections of it (coderay-lfd). The crawl result's
            # shape is private to its analysis; only its own preview and
            # prompt_plan read it.
            try:
                crawled = analysis.crawl(args)
                result = analysis.preview(args, crawled)
                plan = None if aborted(result) else analysis.prompt_plan(args, crawled)
                outside = _outbound_note(analysis.NAME, args)
            except GitCannotAnswer as stop:
                crawled = plan = outside = None
                result = {"counts": {}, "files": {}, "notes": [LaidOut(aborts(str(stop)))]}
            if outside:
                result["notes"].append(outside)
            # The files the preview says a run would send (coderay-ful.2).
            from crawl.core import injection
            try:
                flagged = injection.note(injection.scan(args.repo_path, result.get("included", [])))
            except Exception as e:  # advice only, as in runner.flag_instructions (PR review)
                flagged = f"Could not scan for instruction-shaped text: {printable(str(e), 200)}."
            if flagged:
                result["notes"].append(flagged)
        # A crawl that found nothing has no run to size, and a zero-dollar
        # estimate under an abort note would read as a real answer.
        measurement, assumed = None, False
        if args.count_tokens:
            provider, model = _resolve_for_count()
            sample = (analysis.sample_text(crawled)
                      if plan is not None and hasattr(analysis, "sample_text") else "")
            # Empty while a --propose-patterns call is pending: no source is
            # known until the model answers, so the default ratio stands and
            # UNMEASURED_NOTE says so (coderay-ful.6).
            if sample:
                measurement = _measure(provider, model, sample)
        elif plan is not None:
            provider, model, assumed = resolve_for_estimate()
        print(format_preview(analysis.NAME, args.repo_path, result, verbose=args.verbose))
        if plan is not None:
            # The real run wraps its whole flow in these, so the estimate has to
            # see the same LLM_MAX_OUTPUT_TOKENS or its worst case is wrong for
            # the four analyses that raise it (coderay-5wu.26).
            with env_defaults(getattr(analysis, "ENV_DEFAULTS", {})):
                cap = max_output_tokens()
            unmeasured = [UNMEASURED_NOTE] if args.count_tokens and measurement is None else []
            print(format_estimate(estimate(plan, provider, model, cap, assumed, measurement,
                                           unmeasured),
                                  getattr(args, "codebase_budget", None)))
        return
    outside = _outbound_note(args.analysis, args)
    if outside:
        print(f"  NOTE: {outside}", flush=True)
    ANALYSES[args.analysis].run(args)

if __name__ == "__main__":
    main()
