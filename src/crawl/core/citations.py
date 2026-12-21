"""File citations in a report's prose, checked against the repository.

The backend, architecture and interfaces prompts ask the model to cite files
(evidence-discipline.md), and nothing checked them. This finds the inline code
spans in a section's markdown that name a file, optionally with `:N` or
`:N-M`, and checks that the file exists inside the repository and that any
line range fits in it. One that does not resolve is flagged right after the
span, where a reader would trust it; one that resolves is left exactly as it
was (coderay-ful.5). No model call.

A span counts as a file citation when it is one path-shaped token ending in an
extension or a name the walker keeps (crawl.core.files), so a route
(`/api/users`), a field (`order.total`), a call (`Order.save()`) or a URL is
not mistaken for one. Fenced code, diagrams included, is never touched.
"""
import html
import os
import re

from .files import DEFAULT_KEEP_EXT, DEFAULT_KEEP_NAMES, readable

_SPAN = re.compile(r"`([^`\n]+)`")
_FENCE = re.compile(r"^(`{3,}|~{3,})(.*)$")
_CITATION = re.compile(r"(?P<path>[\w./@+-]+?)(?::(?P<first>\d+)(?:-(?P<last>\d+))?)?")

NOT_FOUND = "not found"
OUTSIDE = "outside the repository"


def _is_file_path(path):
    # A URL never gets here: _CITATION admits ":" only before a line number.
    name = os.path.basename(path)
    ext = os.path.splitext(name)[1].lower()
    return (ext in DEFAULT_KEEP_EXT or name in DEFAULT_KEEP_NAMES
            or name.lower().startswith(".env"))


def _inside(path, repo):
    return path == repo or path.startswith(repo + os.sep)


# Directories a bare-name lookup does not walk: git's own, and installed
# packages, which no report cites by bare name and can hold a million files.
_UNWALKED = frozenset({".git", "node_modules"})


class Repo:
    """The repository, with its file names indexed once for bare names. The
    index is a plain walk, not the crawler's filtered one: a file in tests/,
    a large one or an ignored one still exists (PR review)."""
    def __init__(self, root):
        self.root = os.path.realpath(root)
        self._by_name = None

    def by_name(self, name):
        if self._by_name is None:
            self._by_name = {}
            for dirpath, dirnames, filenames in os.walk(self.root):
                dirnames[:] = [d for d in dirnames if d not in _UNWALKED]
                for f in filenames:
                    self._by_name.setdefault(f, []).append(os.path.join(dirpath, f))
        return sorted(self._by_name.get(name, ()))


def _line_count(path):
    """Lines on disk, counted in the raw bytes: no decoding to fail and no
    redaction to shorten a config file (PR review)."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def _check(span, repo):
    """The reason `span` does not resolve, or None when it does or is not a
    file citation."""
    m = _CITATION.fullmatch(span.strip())
    if not m or not _is_file_path(m["path"]):
        return None
    rel = m["path"].removeprefix("./")
    # A leading "/" is a repo-relative path if one resolves, and otherwise as
    # likely a route (`/api/orders.json`) as a file, so it is not flagged.
    rooted, rel = rel.startswith("/"), rel.lstrip("/")
    bare = "/" not in rel
    # Containment on the path as written, not through symlinks: an in-repo
    # link to a file elsewhere is still in the tree the model was shown (PR
    # review). readable() below refuses reading through such a link.
    full = os.path.normpath(os.path.join(repo.root, rel))
    if not _inside(full, repo.root):
        return OUTSIDE
    if os.path.isfile(full):
        target = full
    elif bare:
        # With no "/" and nothing of that name on disk, a dotted token is as
        # likely a module or a member (`django.conf`, `res.json`, `Node.js`)
        # as a file, so it is not flagged (PR review).
        found = repo.by_name(rel)
        if not found:
            return None
        target = found[0] if len(found) == 1 else None
    elif rooted:
        return None
    else:
        return NOT_FOUND
    if m["first"] and target and readable(repo.root, target):
        last = int(m["last"] or m["first"])
        lines = _line_count(target)
        if lines is not None and last > lines:
            return f"line {last} is past the end; the file has {lines} line{'s' if lines != 1 else ''}"
    return None


def annotate(markdown, repo_path, repo=None):
    """(markdown with each unresolved citation flagged after its span,
    [(span, reason)]). Fenced code is left as it is. `repo`, a Repo for
    repo_path, lets several sections share one file-name lookup."""
    repo = repo or Repo(repo_path)
    out, bad, fence = [], [], None      # fence: the opening marker while inside one
    for line in str(markdown or "").split("\n"):
        m = _FENCE.match(line.lstrip())
        if fence is None and m:
            fence = m.group(1)
            out.append(line)
            continue
        if fence is not None:
            # CommonMark: closed only by the opening character, at least as
            # long, with nothing after it (PR review).
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2).strip():
                fence = None
            out.append(line)
            continue

        def flag(m):
            reason = _check(m.group(1), repo)
            if reason is None:
                return m.group(0)
            bad.append((m.group(1), reason))
            return f"{m.group(0)} *({reason})*"
        out.append(_SPAN.sub(flag, line))
    return "\n".join(out), bad


def footer_note(shared):
    """The note for an HTML footer, escaped, or ""."""
    text = note(shared.get("unresolved_citations") or [])
    return f" {html.escape(text)}" if text else ""


def md_note(shared):
    """The note for the markdown report, or ""."""
    text = note(shared.get("unresolved_citations") or [])
    return f"\n_{text}_\n" if text else ""


def note(bad):
    """The footer's sentence about unresolved citations, or None."""
    if not bad:
        return None
    n = len(bad)
    return (f"{n} file citation{'s' if n != 1 else ''} in this report did not resolve against "
            f"the repository; {'each is' if n != 1 else 'it is'} flagged where it appears.")
