"""The pre-flight preview: what an analysis's crawl step found, before any LLM
call, and how it reads on a terminal.

Each analysis's `preview(args, crawled=None)` returns a `Preview`, projecting the
crawl its `crawl(args)` ran. The counts are deliberately
per-analysis -- only product-intent's crawler tracks included/dropped/unreadable,
and a count no crawler computed would be a number this command invented. Labels
are the reader's phrases, not field names, so each says what it counted.
"""
import textwrap
from typing import Dict, List, NotRequired, TypedDict


class Preview(TypedDict):
    """What a crawl step found. Not validated at runtime -- documents the contract.

    Always present:

    counts: label -> how many, in the order the reader should meet them.
    files:  label -> the repo-relative paths behind it. Most labels are also a
            count, but not all: a dropped list can exist where no count says so.
            Not every count has a list (backend matches a layer without reading
            the file) and not every analysis reads files at all (git-history
            reads commits).
    notes:  what the counts alone would misstate: a budget that capped text
            rather than dropping files, a refusal, or a real run that stops here.

    Present only where the crawler genuinely computes the quantity. The labels
    above are the reader's phrases, so a consumer that needs the kept or dropped
    set cannot find it by matching text; these two keys carry it under a fixed
    name. Absent means "this crawler computes no such quantity", which is the
    honest answer where a zero would be an invented count (coderay-05w.6):

    included: the repo-relative paths whose text reached the prompts.
    dropped:  the repo-relative paths a budget or cap kept out of them. Absent
              for a crawler that reads no files at all (git-history). One file
              can be in `included` and still have reached the prompt cut short,
              where the budget landed inside its text; the truncation note
              covers that.

    This type describes a crawl to a human, and that is all it does. The token
    estimate does not read it: an analysis hands its own crawl result to its own
    prompt_plan, so neither has to be bent to the other's shape (coderay-lfd).
    """
    counts: Dict[str, int]
    files: Dict[str, List[str]]
    notes: List[str]
    # NotRequired per key rather than total=False on the class: the three above
    # are always present, format_preview reads counts unguarded, and a blanket
    # total=False would say otherwise.
    included: NotRequired[List[str]]
    dropped: NotRequired[List[str]]


ABORT_PREFIX = "A real run stops here: "


def aborted(preview: Preview) -> bool:
    """True when the crawl found nothing to send, so there is no run to estimate.

    A caller needs this to decide whether to size a run at all, and matching the
    note text at the call site would scatter that string. It is matched here,
    beside the function that writes it.
    """
    return any(n.startswith(ABORT_PREFIX) for n in preview["notes"])


def aborts(reason: str) -> str:
    """The note for a crawl that found nothing to send. Reporting zero rather than
    raising is right for a preview -- the user came to find out -- but reporting
    zero without saying the real run stops there leaves them guessing, and the
    crawl already knows why (the nodes raise this same reason, coderay-q2r.50)."""
    return f"{ABORT_PREFIX}{reason}"


def format_preview(name: str, repo_path: str, result: Preview, verbose: bool = False) -> str:
    """The report a reader sees: one aligned count per line, then anything the
    counts alone would misstate.

    `verbose` adds the paths behind the counts, one group per `files` entry, under
    that group's own label (coderay-05w.3). A count says how many files crossed
    the budget line; only the paths say which, and a user writing an --exclude
    pattern needs the second. They sit between the counts they expand and the
    notes, so the note that a real run stops here stays last, beside the estimate
    that follows it, rather than under several hundred paths.

    A group with nothing in it is printed as `(none)` rather than omitted: it is
    the answer to "what did the budget drop?", and a missing heading reads as a
    missing section. An analysis that reads no files at all carries no groups and
    gains nothing here, which is the honest report for git-history (coderay-05w.6).
    """
    width = max((len(label) for label in result["counts"]), default=0)
    lines = [f"{name}: {repo_path}", ""]
    lines += [f"  {_titled(label):<{width}}  {count:,}"
              for label, count in result["counts"].items()]
    if verbose:
        for label, paths in result["files"].items():
            lines += ["", f"  {_titled(label)} ({len(paths):,})" if paths
                      else f"  {_titled(label)} (none)"]
            lines += [f"    {rel}" for rel in paths]
    for note in result["notes"]:
        lines += ["", *textwrap.wrap(note, width=76, initial_indent="  NOTE: ",
                                     subsequent_indent="        ")]
    return "\n".join(lines)


def _titled(label: str) -> str:
    """Capitalize the reader's phrase without touching the rest of it: the labels
    carry file names and parenthetical counts that str.title would mangle."""
    return label[0].upper() + label[1:] if label else label
