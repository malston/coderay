"""Advice for a user whose budget or filter dropped a large share of a repo.

Fires only past a threshold that keeps it out of the common case: a run that
drops a handful of files needs no advice, and a run that drops a small share
of a huge repo is not the case this exists for either (coderay-9d0.3).
"""
import os
import shlex

from .files import matching
from .text import printable

# Characters that mean something other than themselves in a .gitignore-style
# pattern. A POSIX file name may hold any of them, so a name carrying one has
# to be escaped before it becomes part of a pattern: raw, a directory named
# `a[bc]` yields a character class matching a/, b/ and c/ but not itself, and
# one named `a*` yields a pattern that also swallows the sibling `ab/`
# (Codex adversarial review). `!` and `#` only bite at the start of a line,
# but escaping them everywhere costs nothing and keeps the rule one rule.
_PATTERN_META = "\\*?[]!#"

# Both required at once: a share alone fires on a 4-file repo that dropped 1,
# and a floor alone fires on a 2,000-file repo where 30 dropped and the advice
# would be noise.
SIGNIFICANT_SHARE = 0.25
SIGNIFICANT_FLOOR = 25

# A group has to explain more than a single file before it is worth an
# --exclude pattern of its own.
MIN_GROUP_SIZE = 2

# A candidate covering less than this share of the bundle isn't a lever worth
# naming: excluding it would not free enough room to matter, even if it is
# the largest group that clears MIN_GROUP_SIZE (coderay-9d0.3, second review
# round: a candidate at 0% of the bundle was still claimed to "free that
# room for the dropped files").
MEANINGFUL_SHARE = 0.05


def significant_drop(dropped: int, kept: int) -> bool:
    """Whether a drop is worth surfacing advice about.

    The share is of everything the crawl had to choose from, which is what
    was kept plus what was dropped, so the total is computed here rather than
    at each caller. Nine call sites each building it by hand is nine chances
    to divide by the kept side alone, which reads high and fires the advice
    on a drop that is not significant: 30 dropped against 100 kept is 23% of
    the choice and 30% of the kept (PR #133 review)."""
    readable = kept + dropped
    return readable > 0 and dropped >= SIGNIFICANT_FLOOR and dropped / readable >= SIGNIFICANT_SHARE


def _top_level_dir(rel_path):
    head, _, tail = rel_path.partition("/")
    return head if tail else None


def _extension(rel_path):
    _, ext = os.path.splitext(rel_path)
    return ext or None


def _literal(name):
    """`name` as a pattern fragment that matches itself and nothing else."""
    return "".join("\\" + ch if ch in _PATTERN_META else ch for ch in name)


def _weighted_candidates(file_chars, key_fn, pattern_of):
    groups = {}
    for rel, chars in file_chars.items():
        key = key_fn(rel)
        if key is not None:
            groups.setdefault(key, {})[rel] = chars
    for key, members in groups.items():
        if len(members) >= MIN_GROUP_SIZE:
            yield pattern_of(key), sum(members.values()), frozenset(members)


def recommend_excludes(file_chars, limit=3, avoid=()):
    """(pattern, chars) for whichever directories or extensions IN THE
    BUNDLE consume the most characters, ranked by total size. `chars` is the
    real total that pattern's group accounts for, so a caller can state a
    checkable percentage rather than an unverifiable "biggest" claim -- a
    dominant single file below MIN_GROUP_SIZE is never returned at all, so
    nothing here should be read as "the largest thing in the bundle."

    Excluding an already-dropped file frees nothing -- bundle() never spent
    budget on it, so a pattern aimed at the dropped side is a no-op regardless
    of how wholly that side was dropped. The only files whose exclusion frees
    room for something currently dropped are files already in the bundle
    (coderay-9d0.3, PR review that found the first version recommended
    excluding files that cost nothing).

    Never --include: a whitelist starves the bundle silently on one wrong
    guess, and a user cannot tell that from a small repo.

    A candidate covering a set of files already covered by a broader,
    higher-ranked candidate is redundant and dropped -- if every file in two
    directories shares one extension, the single extension pattern frees the
    same room as both narrower directory patterns combined.

    Every pattern is checked against the bundle before it is offered: it has
    to match exactly the files its size was summed from, or it is dropped
    rather than handed to the user. Escaping a name is what usually makes
    that true, but a name no pattern can express safely exists, and quoting
    a figure beside a pattern that would cover something else is the failure
    this guards (Codex adversarial review).

    `avoid` is paths a candidate must not match -- the dropped files, for
    every caller that has them. A candidate covering one of those frees no
    room for it, since the exclusion takes it out of the pool as well
    (coderay-46b.13). It is rejected here rather than by the caller because
    the redundancy rule below would otherwise discard a narrower candidate
    that is safe, on the strength of a broader one that is not.
    """
    candidates = list(_weighted_candidates(file_chars, _top_level_dir,
                                           lambda k: f"{_literal(k)}/**"))
    candidates += list(_weighted_candidates(file_chars, _extension,
                                            lambda k: f"**/*{_literal(k)}"))
    candidates.sort(key=lambda c: -c[1])

    chosen, chosen_covered = [], []
    for pattern, chars, covered in candidates:
        if avoid and matching([pattern], avoid):
            continue
        if any(covered <= already for already in chosen_covered):
            continue
        if matching([pattern], file_chars) != set(covered):
            continue
        chosen.append((pattern, chars))
        chosen_covered.append(covered)
        if len(chosen) >= limit:
            break
    return chosen


# What to tell a user of an analysis that finds its files by convention rather
# than by walking the repository. It is printed past a significant drop by
# each of the three, which is why the reason lives here rather than three
# times beside them: silence would leave someone who just read a
# large drop with nothing to act on, and naming --include/--exclude would tell
# them to run a command that fails: architecture, interfaces and schema do not
# declare those flags (coderay-0u7.1). The levers named here are the ones
# docs/estimate-token-usage.md already points those readers at.
CONVENTION_NOTE = (
    "This analysis finds its files by convention, so pattern flags do not apply to it. "
    "Raise --codebase-budget, or point the command at a subdirectory, to change what goes in.")


def drop_note(dropped, weights, unit="of what is in the bundle", scope="in the bundle",
              cause="the budget", helps=None):
    """One note for a drop worth advising about, in whichever of five shapes
    the evidence supports: a pattern past both gates, a group that exists but
    is too small a share to help, groups that exist but all hold dropped files
    themselves, a group that exists but whose name cannot be printed as a safe
    pattern (coderay-46b.15), or no group of more than one file at all.

    `helps` is an optional check a candidate must pass before it is offered:
    it takes the pattern and answers whether excluding it would actually leave
    the model with more than it has now. Where a crawler spends its budget as
    one queue, that is guaranteed and no check is needed -- freeing characters
    admits the next files waiting. backend does not: each layer takes an equal
    share of what is left when its turn comes, so removing a layer changes the
    arithmetic for every layer after it, and the freed characters can buy
    fewer, larger files. No rule over the bundle can predict that, so backend
    runs the crawl again with the candidate applied and compares. Measured
    over generated repositories, the rule this replaced named eighteen
    patterns of which seven helped (PR #133 round 3).

    `weights` is {included path: how much that file consumed}, so the caller
    decides what is being ranked: characters where the cap is a character
    budget, and 1 per file where it is a file-count cap. `unit` and `scope`
    are the caller's words for the population those weights describe -- a
    note that said "of the bundle" over a selection manifest would quote a
    percentage of something it never measured.

    `cause` names what dropped the files, opening every shape's sentence. It
    defaults to "the budget", true for backend and product-intent where
    --codebase-budget moves the number. tour passes "the file-selection cap":
    it drops files at a cap with no flag, so blaming the budget would send a
    reader to a knob that cannot help (coderay-46b.19).

    `dropped` is the paths that missed the cut, not a count, because the
    claim being made is about them: a pattern that also matches a dropped
    file takes it out of the pool as well, so the room it frees never
    reaches it. recommend_excludes only ever sees the included side and
    cannot make that check (coderay-46b.13). The trade in the partial case
    can run backwards -- a small group can carry more dropped files out than
    the freed room would bring back -- and nothing here can measure the gain,
    so nothing here may promise it. Such a candidate is passed over for the
    next one down.

    Every correction the coderay-9d0.3 reviews produced holds here, once,
    rather than per analysis: the ranking is over the INCLUDED side, since a
    dropped file cost the budget nothing; the note states a checkable
    percentage rather than a "biggest" claim recommend_excludes cannot back;
    it is conditional rather than a command, because ranking by size alone
    can put the repo's real source on top; and the pattern is escaped, then
    compiled and checked, before it is offered.
    """
    # Two passes over the same ranking: what groups exist at all, and which of
    # them leave every dropped file where it is. The difference is what tells
    # an overlap apart from a bundle with no structure to name.
    groups = recommend_excludes(weights)
    safe = recommend_excludes(weights, avoid=dropped)
    total = sum(weights.values())
    shown, share = None, 0
    name_unsafe = False   # a real 2+ group existed but its printable form was refused
    # Ranked by size, so the first candidate that survives is the largest one
    # worth offering and nothing below it can clear the share.
    for pattern, chars in safe:
        printed = printable(pattern, 200)
        # What is offered is the printable form, and printable collapses
        # whitespace: a directory name holding a newline prints as a pattern
        # that matches nothing. Check the string the user would actually run,
        # not the one recommend_excludes validated (Codex adversarial review).
        # A candidate refused here is a real group that just cannot be named
        # safely -- the note must say so, not claim no group exists (coderay-46b.15).
        if matching([printed], weights) != matching([pattern], weights):
            name_unsafe = True
            continue
        # Kept deliberately, though no input is known to reach it: `safe`
        # already refused every candidate matching a dropped path, and the
        # check above refuses a printable form that matches the weights
        # differently. Both known ways printable can change a pattern --
        # collapsing whitespace and truncating at 200 -- narrow it, so they
        # change what it matches in `weights` first and the check above fires.
        # Deleting this passes the suite. It stays because the pattern is built
        # from a repository's own directory names, the reasoning above is a
        # proof about two transformations rather than about `printable`, and
        # the cost is one match against a list already in hand. Any third
        # transformation that widened a pattern would land here (PR #133
        # review).
        if matching([printed], dropped):
            continue
        if helps is not None and not helps(printed):
            continue
        shown, share = printed, (chars / total) if total else 0
        break
    n = len(dropped)
    if shown and share >= MEANINGFUL_SHARE:
        return (f"{n:,} files were dropped by {cause}. "
                f"{shown} accounts for {round(100 * share)}% {unit}; if it is not "
                f"essential, --exclude {shlex.quote(shown)} would free that room for "
                "the dropped files.")
    # Where the largest group of all clears the share gate and was refused for
    # holding dropped files, the reason to report is the overlap, not the size.
    # Saying nothing is large enough contradicts the listing the reader has in
    # front of them, in which that group is most of the bundle. Without this,
    # one tiny safe group elsewhere in the repo decides the wording for the
    # whole note (PR #133 review).
    biggest = groups[0] if groups else None
    overlap = (biggest is not None and biggest not in safe
               and (biggest[1] / total if total else 0) >= MEANINGFUL_SHARE)
    if shown and not overlap:
        # A group of 2+ files exists, but it is too small a share to free
        # meaningful room -- distinct from the no-group case below, and from
        # claiming it "would free that room" when it demonstrably would not
        # (coderay-9d0.3, second review round: a 0% share was still claimed
        # to help).
        return (f"{n:,} files were dropped by {cause}, but "
                f"no directory or extension {scope} is large enough to free "
                "meaningful room by excluding it.")
    if overlap or (not safe and groups):
        return (f"{n:,} files were dropped by {cause}, but the directories and "
                f"extensions {scope} large enough to name also hold the dropped files, "
                "so excluding one would take them out of the pool too.")
    if name_unsafe:
        # A real group of more than one file exists, but its name cannot be
        # turned into a pattern safe to print (a directory name holding a
        # newline, say). Saying no such group exists would be false (coderay-46b.15).
        return (f"{n:,} files were dropped by {cause}. A directory or extension "
                "covers more than one, but its name has characters that cannot go "
                "in an --exclude pattern, so none is named.")
    # No group of more than one file at all.
    return (f"{n:,} files were dropped by {cause}, but "
            f"no directory or extension {scope} covers more than a single file, "
            "so there is no pattern worth naming.")


def estimate_command(analysis, repo_path, codebase_budget, include=None, exclude=None,
                     schema=None, propose=False):
    """The pre-flight command for THIS run, flags and all.

    Bare defaults would describe a different bundle than the one that just
    dropped files: a custom --codebase-budget or filter is the likeliest
    reason the drop happened, so a command without them reports on something
    else and can show no significant drop at all (Codex adversarial review).
    Shell-quoted, so a path or pattern holding a space or a quote survives
    being pasted.

    On tour the budget is carried to reproduce the run rather than because it
    caused the drop: tour's drop is the manifest cap, which --codebase-budget
    does not reach. The patterns are the lever there, and they are carried too
    (PR #133 review).
    """
    argv = ["crawl", "estimate-token-usage", analysis, repo_path,
            "--codebase-budget", str(codebase_budget)]
    # A schema override names a different bundle from the convention the
    # command would otherwise use to find one (coderay-2o3.5).
    if schema:
        argv += ["--schema", schema]
    for flag, patterns in (("--include", include), ("--exclude", exclude)):
        for pattern in patterns or ():
            argv += [flag, pattern]
    # A run whose files came from model-proposed patterns: without the flag the
    # command reports the empty-crawl stop, not the drop (coderay-ful.6).
    if propose:
        argv.append("--propose-patterns")
    return " ".join(shlex.quote(arg) for arg in argv) + " --verbose"


def convention_pointer(analysis, repo_path, codebase_budget, schema=None, propose=False):
    """The same job as drop_pointer, for the analyses that find their files by
    convention (architecture, interfaces, schema).

    They declare no --include/--exclude, so the command carries none and the
    advice names only the levers they have. The words are CONVENTION_NOTE's,
    which their pre-flight preview already prints, so the dry run and the real
    run say the same thing about a run that left files out (coderay-46b.18).
    """
    return (f"{CONVENTION_NOTE} Run "
            f"'{estimate_command(analysis, repo_path, codebase_budget, schema=schema, propose=propose)}' "
            "before a real run to see which files go in.")


def drop_pointer(analysis, repo_path, codebase_budget, include=None, exclude=None,
                 propose=False):
    """What a run whose money is already spent can usefully say about the next
    one. Repeating the pattern search here would arrive too late to act on
    (coderay-9d0.3), so the run points at the pre-flight command instead, built
    from its own budget and filters.
    """
    return (f"Run '{estimate_command(analysis, repo_path, codebase_budget, include, exclude, propose=propose)}' "
            "before a real run to see which files and get --exclude suggestions.")
