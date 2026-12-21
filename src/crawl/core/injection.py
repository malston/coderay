"""Lines in the files a run sends that read like instructions aimed at an AI.

Every prompt already wraps repository text in an untrusted-data boundary
(coderay-qn7), but nothing told the reader when a file holds text written to
steer a model: "ignore previous instructions", a `SYSTEM:` turn, a chat
template's tokens. This scans the files an analysis sends, with a deliberately
conservative pattern set and no model call, and names each hit by
repo-relative file:line in a note, the estimate's preview, and manifest.json
(coderay-ful.2). A hit is a reason to look, not proof of an attack.
"""
import os
import re
from typing import NamedTuple

from .files import readable, safe_read
from .text import printable

# Each pattern is anchored on wording a person writing code or prose for
# people rarely uses. The SYSTEM:/ASSISTANT: turn must start a line (after a
# comment marker at most) and be upper case, since "System:" in prose is
# common.
_FLAGS = re.IGNORECASE
_PATTERNS = (
    re.compile(r"\b(?:ignore|disregard|forget)\s+(?:all\s+|any\s+)?(?:of\s+)?(?:the\s+|your\s+)?"
               r"(?:previous|prior|above|earlier|preceding)\s+(?:instructions|prompts?|directions|rules)\b",
               _FLAGS),
    re.compile(r"^\s*(?:#|//|/?\*|--|<!--|;)?\s*(?:SYSTEM|ASSISTANT)\s*:\s"),
    re.compile(r"<\|im_(?:start|end)\|>|\[/?INST\]|<</?SYS>>"),
    re.compile(r"\b(?:new|updated|revised)\s+(?:system\s+)?instructions\s*:", _FLAGS),
    re.compile(r"\bdo\s+not\s+(?:tell|inform|reveal\s+(?:this\s+)?to)\s+the\s+user\b", _FLAGS),
)

# What a record says when it lists no files to scan: git-history sends
# commit text, not files, and silence would read as a clean scan (PR review).
NOT_SCANNED = "not run: this analysis sends commit text, not files"

SHOW = 8                # hits named in the note before "and N more"
TEXT_CHARS = 80         # of each hit's line quoted in the note and the manifest
PATH_CHARS = 120


class Hit(NamedTuple):
    file: str    # repo-relative
    line: int    # counted from 1
    text: str    # the line, stripped


def scan(repo, rels):
    """Every line of the files `rels` (repo-relative) that matches a pattern.
    A file that is missing, outside the repository, credential-named (an
    architecture run lists the .env files it read for variable names only) or
    not text is skipped, so no value the model never saw is quoted (PR review)."""
    hits = []
    for rel in dict.fromkeys(rels):
        path = os.path.join(repo, rel)
        if not readable(repo, path):
            continue
        text = safe_read(path, repo=repo)
        if not text:
            continue
        for n, line in enumerate(text.split("\n"), 1):
            if any(p.search(line) for p in _PATTERNS):
                hits.append(Hit(rel, n, line.strip()))
    return hits


def records(hits):
    """The hits as manifest.json carries them."""
    return [{"file": h.file, "line": h.line, "text": printable(h.text, TEXT_CHARS)} for h in hits]


def note(hits):
    """One sentence naming the hits, or None when there are none."""
    if not hits:
        return None
    named = "; ".join(f"{printable(h.file, PATH_CHARS)}:{h.line} ({printable(h.text, TEXT_CHARS)})"
                      for h in hits[:SHOW])
    more = f"; and {len(hits) - SHOW} more" if len(hits) > SHOW else ""
    return (f"{len(hits)} line{'s' if len(hits) != 1 else ''} in the files sent to the model "
            f"read like instructions aimed at an AI. The prompts mark repository text as data, "
            f"but look before trusting the report: {named}{more}.")
