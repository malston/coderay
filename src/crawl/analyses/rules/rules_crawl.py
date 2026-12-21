"""The rules analysis's crawl: the repository's source code, whole files,
under a budget.

Business rules live in code -- the pricing function, the validator, the
state machine -- so the bundle carries programming-language files only
(crawl.core.files.CODE_EXT) and leaves tests out: a test restates a rule
rather than implementing it, and its fixtures would read as rules. A file
bigger than BIG_FILE_SHARE of the budget goes last, so one generated file
cannot spend the budget on its own. --include/--exclude steer it, as the
plugin's module pattern does. Nothing here calls an LLM (coderay-ful.1).
"""
import os
import re

from crawl.core import Counts, is_test_file, safe_read
from crawl.core.files import CODE_EXT, list_files

DEFAULT_MAX_CHARS = 650_000
BIG_FILE_SHARE = 0.10


# Test names is_test_file leaves to each crawler: Django's tests.py, pytest's
# conftest.py and JVM/.NET test classes. Here a test's asserted values would
# read as rules, so this crawler leaves them out too.
_MORE_TESTS = re.compile(r"tests?\.py|conftest\.py|.*(?:Tests?|IT)\.(?:java|kt|scala|cs)")


def _is_test(name):
    return is_test_file(name) or _MORE_TESTS.fullmatch(name) is not None


def _header(rel):
    return f"{'=' * 60}\nFile: {rel}\n{'=' * 60}\n"


def bundle(repo, include=None, exclude=None, max_chars=DEFAULT_MAX_CHARS):
    """(text, stats). stats: `files` bundled and `dropped_files` the budget
    left out, both repo-relative; `file_texts`, each bundled file's text as
    the model was sent it, which the citation check searches; `file_chars`,
    `unreadable`, `redactions` and `unmatched_patterns`."""
    unmatched = []
    walked = [p for p in list_files(repo, keep_ext=CODE_EXT, keep_names=frozenset(),
                                    include=include, exclude=exclude, unmatched=unmatched)
              if not _is_test(os.path.basename(p))]

    def big(path):
        try:
            return os.path.getsize(path) > max_chars * BIG_FILE_SHARE
        except OSError:
            return False

    parts, total, files, dropped, unreadable = [], 0, [], [], 0
    file_texts, file_chars = {}, {}
    redactions = Counts()
    for path in sorted(walked, key=big):           # stable: walk order within each kind
        text = safe_read(path, tally=redactions, repo=repo)
        if text is None:
            unreadable += 1
            continue
        rel = os.path.relpath(path, repo)
        block = f"{_header(rel)}{text}\n"
        if total + len(block) + 1 > max_chars:
            dropped.append(rel)
            continue
        parts.append(block)
        total += len(block) + 1
        files.append(rel)
        file_texts[rel] = text
        file_chars[rel] = len(block)
    return "\n".join(parts), {"files": files, "dropped_files": dropped, "file_texts": file_texts,
                              "file_chars": file_chars, "unreadable": unreadable,
                              "redactions": redactions, "unmatched_patterns": unmatched}
