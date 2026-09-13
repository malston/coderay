"""Advice for a user whose budget or filter dropped a large share of a repo.

Fires only past a threshold that keeps it out of the common case: a run that
drops a handful of files needs no advice, and a run that drops a small share
of a huge repo is not the case this exists for either (coderay-9d0.3).
"""
import os

from .files import matching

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


def significant_drop(dropped: int, readable: int) -> bool:
    """Whether a drop is worth surfacing advice about."""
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


def recommend_excludes(file_chars, limit=3):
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
    """
    candidates = list(_weighted_candidates(file_chars, _top_level_dir,
                                           lambda k: f"{_literal(k)}/**"))
    candidates += list(_weighted_candidates(file_chars, _extension,
                                            lambda k: f"**/*{_literal(k)}"))
    candidates.sort(key=lambda c: -c[1])

    chosen, chosen_covered = [], []
    for pattern, chars, covered in candidates:
        if any(covered <= already for already in chosen_covered):
            continue
        if matching([pattern], file_chars) != set(covered):
            continue
        chosen.append((pattern, chars))
        chosen_covered.append(covered)
        if len(chosen) >= limit:
            break
    return chosen
