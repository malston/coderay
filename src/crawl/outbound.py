"""Imports that reach outside the target when it sits below a repository root.

Pointed at a subdirectory of a larger repository, an analysis reads only that
subdirectory and cannot see the code it depends on next door. This finds the
imports that resolve into the enclosing repository outside the target, for
the languages tour already parses, and names them in a note the estimate and
the real run both print (coderay-ful.3). A standalone repository, or a target
that is the repository root, gets no note.

What counts as reaching outside (Mark's decision on coderay-ful.3):
  * a relative import (JS/TS `../x`, Python `from ..x import y`) whose path
    lands outside the target;
  * a Python absolute import whose first segment names a directory or `.py`
    file at the enclosing root, outside the target;
  * a Go import under the module path in the enclosing root's go.mod.
Third-party packages are never named: they resolve to nothing in the repo.
No model call, and no file outside the target is read; a path is only checked
for existence.
"""
import os
import subprocess
import sys
from typing import NamedTuple

from crawl.analyses.tour.graph.languages import REGISTRY
from crawl.core import gitcmd, safe_read
from crawl.core.files import list_files
from crawl.core.text import printable

# Enough to cover a service directory; past it the note says the scan stopped.
MAX_FILES = 3000
# Imports named in the note before "and N more".
SHOW = 8
PATH_CHARS = 120

_JS_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")


class Import(NamedTuple):
    importer: str    # the importing file, relative to the enclosing root
    specifier: str   # the import as written
    target: str      # where it resolves, relative to the enclosing root


def enclosing_root(target):
    """The git top level `target` sits below, or None when it is the top level
    itself, is not in a git checkout, or git cannot answer."""
    real = os.path.realpath(target)
    if not os.path.isdir(real):
        return None
    try:
        top = gitcmd.output(real, "rev-parse", "--show-toplevel", text=True,
                            stderr=subprocess.DEVNULL).strip()
    except (OSError, ValueError, subprocess.CalledProcessError):
        return None
    top = os.path.realpath(top)
    # The common case: the target is the repository, nothing is outside it,
    # and the scan would parse every source file for no note.
    if top == real:
        return None
    # A target the enclosing checkout ignores (a tarball unpacked into its
    # tmp/) is not part of that repository (PR review).
    ignored = gitcmd.run(top, "check-ignore", "-q", real,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return None if ignored.returncode == 0 else top


def _inside(path, directory):
    path = os.path.realpath(path)
    return path == directory or path.startswith(directory + os.sep)


def _python_module(base):
    """`base`.py, or `base` as a directory holding Python, or None. A bare
    directory of the same name (an empty platform/, a types/ of .d.ts files)
    is not a module (PR review)."""
    if os.path.isfile(f"{base}.py"):
        return f"{base}.py"
    if os.path.isdir(base) and any(name.endswith(".py") for name in os.listdir(base)):
        return base
    return None


def _resolve_python(spec, importer, target, root):
    if spec.startswith("."):
        level = len(spec) - len(spec.lstrip("."))
        here = os.path.dirname(importer)
        for _ in range(level - 1):
            here = os.path.dirname(here)
        rest = spec[level:]
        if not rest:
            # `from .. import x` names the package, not where x lives; left
            # unresolved rather than reported as the whole directory (PR review).
            return None
        return _python_module(os.path.join(here, *rest.split(".")))
    segments = spec.split(".")
    if segments[0] in sys.stdlib_module_names:
        return None
    # A module the target itself provides is inside: from the importer's own
    # directory, any directory between it and the target, or a src layout, so
    # a same-named directory at the root is not mistaken for it (PR review).
    bases, here = [], os.path.dirname(importer)
    while _inside(here, target):
        bases.append(here)
        if here == target:
            break
        here = os.path.dirname(here)
    bases.append(os.path.join(target, "src"))
    for base in bases:
        for n in range(len(segments), 0, -1):
            if _python_module(os.path.join(base, *segments[:n])):
                return None
    for n in range(len(segments), 0, -1):
        hit = _python_module(os.path.join(root, *segments[:n]))
        if hit:
            return hit
    return None


def _resolve_js(spec, importer):
    # A bare specifier ("react") joined to the importer's directory stays in
    # the target, so only a relative one can resolve outside it.
    base = os.path.normpath(os.path.join(os.path.dirname(importer), spec))
    candidates = [base] + [base + ext for ext in _JS_EXTS] + [
        os.path.join(base, "index" + ext) for ext in _JS_EXTS]
    stem, ext = os.path.splitext(base)
    if ext in (".js", ".jsx", ".mjs", ".cjs"):
        # TypeScript's ESM imports name the emitted .js file (PR review).
        candidates += [stem + ".ts", stem + ".tsx"]
    return next((c for c in candidates if os.path.exists(c)), None)


def _resolve_go(spec, modules):
    """Where `spec` lands under the longest module path it falls under, or None."""
    for module, module_dir in modules:
        if spec == module:
            return module_dir
        if spec.startswith(module + "/"):
            path = os.path.join(module_dir, *spec[len(module) + 1:].split("/"))
            return path if os.path.isdir(path) else None
    return None


def _go_modules(target, root):
    """(module path, directory) for every go.mod from `target` up to `root`,
    longest module path first, so a target with its own go.mod still resolves
    imports of the root module (PR review). Asked only where a go.mod exists,
    since module_path prints a note when it is missing."""
    from crawl.core.gosrc import module_path
    found, here = [], target
    while _inside(here, root):
        if os.path.isfile(os.path.join(here, "go.mod")):
            module = module_path(here)
            if module:
                found.append((module, here))
        if here == root:
            break
        here = os.path.dirname(here)
    return sorted(found, key=lambda m: -len(m[0]))


def outbound_imports(target, stats=None, include=None, exclude=None):
    """Every import in `target`'s source that resolves into the enclosing
    repository outside `target`, in file order; [] when there is no
    enclosing repository. `stats`, a dict, gets `truncated` when the scan
    stopped at MAX_FILES. `include`/`exclude` are the run's own patterns:
    a file the analysis never reads is not a gap in what it sends (PR review)."""
    root = enclosing_root(target)
    if root is None:
        return []
    real = os.path.realpath(target)
    # No keep_names: a Makefile or README has no extractor (PR review).
    files = list_files(real, keep_ext=set(REGISTRY), keep_names=frozenset(),
                       include=include, exclude=exclude)
    if stats is not None:
        stats["truncated"] = len(files) > MAX_FILES
    files = files[:MAX_FILES]
    modules = _go_modules(real, root) if any(f.lower().endswith(".go") for f in files) else []
    found, seen = [], set()
    for path in files:
        ext = os.path.splitext(path)[1].lower()
        # The walk keeps only the registry's extensions, case-folded.
        language = REGISTRY[ext]
        text = safe_read(path, repo=real)
        if not text:
            continue
        for spec in language.specifiers(path, text):
            if ext == ".py":
                hit = _resolve_python(spec, path, real, root)
            elif ext == ".go":
                hit = _resolve_go(spec, modules)
            else:
                hit = _resolve_js(spec, path)
            if hit and _inside(hit, root) and not _inside(hit, real):
                edge = (os.path.relpath(path, root), os.path.relpath(os.path.realpath(hit), root))
                if edge in seen:   # one file naming one module twice is one edge
                    continue
                seen.add(edge)
                found.append(Import(edge[0], spec, edge[1]))
    return found


def note(target, include=None, exclude=None):
    """The note naming outbound imports, or None when there are none."""
    stats = {}
    found = outbound_imports(target, stats, include, exclude)
    if not found:
        return None
    root = enclosing_root(target)
    shown = "; ".join(f"{printable(i.importer, PATH_CHARS)} imports {printable(i.target, PATH_CHARS)}"
                      for i in found[:SHOW])
    more = f"; and {len(found) - SHOW} more" if len(found) > SHOW else ""
    where = printable(os.path.relpath(os.path.realpath(target), root), PATH_CHARS)
    return (f"This analysis reads only {where}, which sits inside a larger repository, and "
            f"{len(found)} import{'s' if len(found) != 1 else ''} there reach code outside it "
            f"that the model will not see: {shown}{more}."
            + (f" The scan stopped after the first {MAX_FILES:,} source files, so there may be more."
               if stats.get("truncated") else ""))
