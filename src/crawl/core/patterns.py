"""File patterns the model proposes when a crawler's conventions found nothing.

backend, interfaces and schema find their files by convention, and stop before
any paid call when none match. With `--propose-patterns` they ask the model
once for .gitignore-style patterns instead (coderay-ful.6). The model supplies
data, never code: it sees the repository's paths and no file contents, and its
patterns are matched against the paths the shared walker already kept, so repo
containment, the credential-name refusal and git-ignore all still apply. A
pattern that reaches outside the repository is refused by name, and one that
matches nothing is named too, so the report can say which files the model's
patterns found and which of its patterns did nothing.
"""
import html
import os
from dataclasses import dataclass, field
from importlib import resources

from .estimate import Prompt, shell_chars
from .files import DEFAULT_KEEP_EXT, DEFAULT_KEEP_NAMES, DEFAULT_SKIP_DIR, list_files, matching
from .llm import fill, read_prompt, untrusted, yaml_call
from .call_llm import prompt_label
from .preview import aborts
from .text import printable

FLAG = "--propose-patterns"
PROMPTS_DIR = resources.files("crawl.core") / "prompts"
TEMPLATE = "propose-patterns.md"
# The path list is the whole prompt body; past this many characters the rest
# of the tree is left out and the prompt says how many paths it shows.
PATHS_CHARS = 60_000
MAX_PATTERNS = 12
MAX_PATTERN_CHARS = 200
# The single group a one-list reply fills.
FILES = "files"
_SLOTS = ("what", "listed", "paths", "answer_shape", "max_patterns", "example")


@dataclass
class Proposal:
    """What one pattern call found. `patterns` and `files` are keyed by group:
    FILES for a one-list request, the analysis's own group names otherwise."""
    patterns: dict = field(default_factory=dict)
    files: dict = field(default_factory=dict)
    refused: list = field(default_factory=list)
    dead: list = field(default_factory=list)
    listed: list = field(default_factory=list)
    # False when the walk kept no file to list, so no call was made.
    asked: bool = True

    def found(self):
        """Every matched file, in group order."""
        return [rel for group in self.files.values() for rel in group]


def refusal(pattern):
    """Why `pattern` cannot be used, or None. A `..` segment, a home-directory
    `~` or a backslash reaches, or tries to reach, outside the repository; an
    empty pattern or a NUL is not a pattern at all. A leading `/` is the
    .gitignore anchor to the repository root, and stays. A pattern is shown in
    the terminal and inside a markdown code span, so a control character (which
    could rewrite a line) or a backtick (which ends the span) is refused, and so
    is one longer than MAX_PATTERN_CHARS (PR review)."""
    if not pattern.strip() or not pattern.isprintable() or "`" in pattern:
        return "not a pattern"
    if len(pattern) > MAX_PATTERN_CHARS:
        return "too long"
    if "\\" in pattern:
        return "a backslash path"
    if pattern.startswith("~"):
        return "outside the repository"
    if ".." in pattern.replace("\\", "/").split("/"):
        return "outside the repository"
    return None


def _walk(repo, keep_ext, skip_dirs, keep_names, include=None, exclude=None):
    # The run's own --include/--exclude bound what the model is shown: a path
    # the user left out never leaves the machine, even as a name (PR review).
    return sorted(os.path.relpath(p, repo).replace(os.sep, "/")
                  for p in list_files(repo, keep_ext=keep_ext, skip_dirs=skip_dirs,
                                      keep_names=keep_names, include=include, exclude=exclude))


def listing(paths):
    """(text, listed): the paths, one per line, up to PATHS_CHARS, taken in
    turn from each top-level directory so a directory late in sort order is
    not cut off by an early one that fills the cap (PR review)."""
    groups = {}
    for rel in paths:
        groups.setdefault(rel.split("/", 1)[0] if "/" in rel else "", []).append(rel)
    queues = [iter(groups[k]) for k in sorted(groups)]
    listed, used = [], 0
    while queues:
        still = []
        for queue in queues:
            rel = next(queue, None)
            if rel is None:
                continue
            if used + len(rel) + 1 > PATHS_CHARS:
                listed.sort()
                return "\n".join(listed), listed
            listed.append(rel)
            used += len(rel) + 1
            still.append(queue)
        queues = still
    listed.sort()
    return "\n".join(listed), listed


def _ask(what, groups):
    if groups is None:
        return ("Give one list of patterns under `patterns`.",
                '```yaml\npatterns:\n  - "src/api/**/*.py"\n```')
    names = ", ".join(f"`{g}`" for g in groups)
    return (f"Give one list of patterns per group, under `patterns`, using only these "
            f"group names: {names}. A file two groups claim goes to the first. Leave out "
            "a group with no files.",
            "```yaml\npatterns:\n" + "".join(f'  {g}: ["..."]\n' for g in groups[:2]) + "```")


def _normalize(groups):
    def normalize(reply):
        raw = reply["patterns"]
        if groups is None:
            if not isinstance(raw, list):
                raise ValueError("`patterns` must be a list")
            by_group = {FILES: raw}
        elif raw in ([], None):
            # The prompt's "nothing here" answer is an empty list either way.
            by_group = {g: [] for g in groups}
        else:
            if not isinstance(raw, dict):
                raise ValueError("`patterns` must map group names to lists")
            unknown = sorted(set(raw) - set(groups))
            if unknown:
                raise ValueError(f"unknown group(s) {unknown}; use only {list(groups)}")
            by_group = {g: raw.get(g) or [] for g in groups}
        total = 0
        for g, items in by_group.items():
            if not isinstance(items, list) or not all(isinstance(p, str) for p in items):
                raise ValueError(f"the patterns for {g!r} must be a list of strings")
            total += len(items)
        if total > MAX_PATTERNS:
            raise ValueError(f"{total} patterns; return at most {MAX_PATTERNS}")
        return by_group
    return normalize


def prompt_text(what, paths, groups=None):
    """The filled prompt, and the paths it lists."""
    text, listed = listing(paths)
    shape, example = _ask(what, groups)
    shown = (f"all {len(paths)}" if len(listed) == len(paths)
             else f"{len(listed)} of {len(paths)}, taken across the top-level directories")
    return fill(read_prompt(PROMPTS_DIR, TEMPLATE), what=what, listed=shown,
                paths=untrusted(text, "paths"), answer_shape=shape,
                max_patterns=str(MAX_PATTERNS), example=example), listed


def propose(repo, what, *, groups=None, keep_ext=DEFAULT_KEEP_EXT,
            skip_dirs=DEFAULT_SKIP_DIR, keep_names=DEFAULT_KEEP_NAMES,
            include=None, exclude=None, listed_out=None):
    """Ask once for patterns selecting `what`, and match them against the
    walker's own paths. `groups`, when given, asks for one list per group
    (backend's layers); a file is placed in the first group that claims it.
    `listed_out`, a list, is filled with the paths sent BEFORE the call, so a
    call that fails still leaves a record of what left the machine (PR review)."""
    paths = _walk(repo, keep_ext, skip_dirs, keep_names, include, exclude)
    if not paths:
        # Nothing to list: a call could only cost money (PR review).
        return Proposal(patterns={g: [] for g in (groups or (FILES,))},
                        files={g: [] for g in (groups or (FILES,))}, asked=False)
    prompt, listed = prompt_text(what, paths, groups)
    if listed_out is not None:
        listed_out[:] = listed
    with prompt_label("propose-patterns"):
        proposed = yaml_call(prompt, _normalize(groups))

    result = Proposal(listed=listed)
    claimed = set()
    for group, items in proposed.items():
        kept = []
        for pattern in items:
            if refusal(pattern):
                result.refused.append(pattern)
            else:
                kept.append(pattern)
                # A negation compiled alone matches nothing whatever it does
                # in the list, so it is probed without its "!" (PR review).
                if not matching([pattern[1:] if pattern.startswith("!") else pattern], paths):
                    result.dead.append(pattern)
        result.patterns[group] = kept
        matched = matching(kept, paths)
        hits = [rel for rel in paths if rel in matched and rel not in claimed]
        claimed.update(hits)
        result.files[group] = hits
    return result


def _ticks(items):
    # A refused pattern is named too, and it may hold what got it refused: a
    # control character printable() strips, or a backtick that would end the
    # code span it is quoted in, so that becomes a quote (PR review).
    return ", ".join(f"`{printable(p, MAX_PATTERN_CHARS).replace('`', chr(39))}`" for p in items)


def describe(proposal):
    """One sentence for the report: which model-proposed patterns found the
    files, and which were refused or matched nothing."""
    if not proposal.asked:
        return ("The conventions found no files, and the walk found none to list, so no "
                "patterns were asked for.")
    used = [p for group in proposal.patterns.values() for p in group if p not in proposal.dead]
    note = (f"The conventions found no files, so these were found by model-proposed "
            f"patterns: {_ticks(used) or 'none matched'}.")
    if proposal.refused:
        note += f" Patterns refused: {_ticks(proposal.refused)}."
    if proposal.dead:
        note += f" Patterns that matched nothing: {_ticks(proposal.dead)}."
    return note


def estimate_prompt(paths, groups=None):
    """The pattern call, priced for estimate-token-usage from the same path
    list a real run would send."""
    text, listed = listing(paths)
    shape, example = _ask("", groups)
    return Prompt(TEMPLATE, shell_chars(PROMPTS_DIR, TEMPLATE, _SLOTS) + len(shape) + len(example),
                  len(untrusted(text, "paths")), (1, 1),
                  note=f"lists {len(listed)} of {len(paths)} paths; no file contents")


def footer_note(shared):
    """The report footer's sentence, HTML-escaped, or "" when no pattern call ran."""
    note = shared.get("proposed_patterns")
    return f" {html.escape(note)}" if note else ""


def md_note(shared):
    """The same sentence for the markdown report."""
    note = shared.get("proposed_patterns")
    return f"\n_{note}_\n" if note else ""


def record(shared, proposal):
    """Put what a pattern call found where the report and sent() read it."""
    shared["proposed_patterns"] = describe(proposal)
    shared["pattern_paths_sent"] = proposal.listed


def sent_paths(shared, out):
    """Add the paths a pattern call listed to a sent() record. Paths, not
    contents, and only when the call was made."""
    if shared.get("pattern_paths_sent"):
        out["paths_listed"] = shared["pattern_paths_sent"]
    return out


CEILING_NOTE = ("sized at the --codebase-budget ceiling: the files are the model's pick, "
                "unknown until the pattern call answers")


def flag_help(what):
    """The argparse keywords for FLAG, naming what the analysis looks for."""
    return {"help": f"when the conventions find no {what}, ask the model once for file "
                    "patterns (one extra call; it sees file paths, never contents) and "
                    "read what they match"}


def preview_note(n_paths):
    """What preview() says in place of the abort a run without the flag makes."""
    if not n_paths:
        # An abort note, so the estimate stops here as the run does (PR review).
        return aborts(f"The conventions found nothing, and the walk found no files to list, "
                      f"so {FLAG} asks nothing and the run stops before any paid call.")
    return (f"The conventions found nothing. A real run asks the model for file patterns "
            f"once ({FLAG}), listing up to {n_paths:,} paths and no contents, and reads "
            "what they match; the counts above cannot include those files yet.")


def walk_paths(repo, keep_ext=DEFAULT_KEEP_EXT, skip_dirs=DEFAULT_SKIP_DIR,
               keep_names=DEFAULT_KEEP_NAMES, include=None, exclude=None):
    """The paths a pattern call would list, for a crawl that sizes one."""
    return _walk(repo, keep_ext, skip_dirs, keep_names, include, exclude)
