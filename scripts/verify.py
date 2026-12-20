#!/usr/bin/env python3
"""Run the test suite and decide whether a change is verified.

When to use: after a code change, before committing or opening a PR. The
verify skill (.claude/skills/verify/SKILL.md) runs this and reports its
verdict as printed. `make verify` runs it with the defaults.

What it decides, and from what:
  * The counts and the verdict come from the JUnit XML pytest writes, never
    from text a model reads back. Any failure or error fails the run, and so
    does a run that executed no tests at all.
  * A failing golden test (tests/test_golden.py, tests/test_tour_golden.py) is
    a byte-for-byte page comparison that -q cuts short, so it is rerun with
    -vv and the lines that differ are printed.
  * Edits to golden fixtures, and test files deleted or renamed out of
    collection, are listed under "needs a stated reason", counted from where
    the branch left --base. They do not fail the run: whether a
    change may touch its own checks is the task's call, and a fixture edit
    needs the reason written down beside it.

The full pytest output goes to a log file whose path is printed, so the
summary stays short.

Exit status: 0 verified, 1 not verified, 2 the run itself could not be made.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

GOLDEN_MODULES = ("test_golden", "test_tour_golden")
FIXTURE_DIRS = ("tests/fixtures/golden/", "tests/fixtures/golden_tour/")
SHOW_FAILED = 20          # failing test ids printed before "and N more"
SHOW_DIFF_LINES = 40      # differing lines printed per golden failure
SHOW_GOLDEN = 3           # golden failures rerun for a diff
# pytest's default python_files patterns; pyproject sets none.
_TEST_FILE = re.compile(r"test_.*\.py|.*_test\.py")
# A line pytest's -vv diff marks as removed, added or pointed at. The marker
# sits at one column per failure, and every unchanged line is indented two
# past it, so an unchanged "- item" only looks like a marker further in.
_DIFF_LINE = re.compile(r"^E( +)[-+?] ")


def _differing(text):
    """The lines of a -vv failure that pytest marks, at the marker column alone."""
    marked = [(len(m.group(1)), line) for line in text.splitlines()
              if (m := _DIFF_LINE.match(line))]
    column = min((indent for indent, _ in marked), default=0)
    return [line for indent, line in marked if indent == column]


def _parse_args(argv):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--tests", default="tests/", help="the test path to run (default: tests/)")
    p.add_argument("--base", default="origin/main",
                   help="the branch's base: edits are counted from where HEAD left it (default: origin/main)")
    p.add_argument("--log-dir", default=None,
                   help="where the full pytest output is written (default: a temporary directory)")
    return p.parse_args(argv)


def _pytest(args, log):
    """Run pytest with `args`, appending its output to `log`; return its exit code."""
    result = subprocess.run([sys.executable, "-m", "pytest", *args, "-p", "no:cacheprovider"],
                            capture_output=True, text=True)
    with open(log, "a", encoding="utf-8") as f:
        f.write(result.stdout + result.stderr)
    return result.returncode, result.stdout


def _node_id(case):
    """A pytest node id from a JUnit testcase: classname is the dotted module
    path (plus any class), name the test function with its parameters. A
    collection error has no classname and the dotted module in name."""
    if not case.get("classname"):
        return case.get("name", "").replace(".", "/") + ".py"
    parts = case.get("classname", "").split(".")
    # The module is the last part named like a test file; anything after it is a class.
    idx = max((i for i, part in enumerate(parts) if _TEST_FILE.fullmatch(part + ".py")),
              default=len(parts) - 1)
    path = "/".join(parts[:idx + 1]) + ".py"
    return "::".join([path, *parts[idx + 1:], case.get("name", "")])


def read_results(xml_path):
    """Counts and failing node ids out of pytest's JUnit XML."""
    root = ET.parse(xml_path).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    counts = {key: sum(int(s.get(key, 0)) for s in suites)
              for key in ("tests", "failures", "errors", "skipped")}
    failed = [_node_id(case) for s in suites for case in s.iter("testcase")
              if case.find("failure") is not None or case.find("error") is not None]
    return counts, failed


def verdict(counts, exit_code):
    """(verified, reason). Both pytest's exit status and its XML must agree."""
    # JUnit counts a skipped case as a test, so a suite skipped whole ran nothing.
    if counts["tests"] - counts["skipped"] == 0:
        return False, "no tests ran"
    if counts["failures"] or counts["errors"]:
        return False, "tests failed"
    if exit_code != 0:
        return False, f"pytest exited {exit_code} with no failure in its results"
    return True, "all tests passed"


def _golden_diffs(failed, log):
    """The differing lines of the first SHOW_GOLDEN failing golden tests, rerun
    with -vv. A renderer change fails dozens at once, and the regen tests
    compare the same pages as bytes, whose diff is shifted chunks, so those
    come last and the rest are named with the command that shows one."""
    golden = [node for node in failed
              if node.split("::", 1)[0].rsplit("/", 1)[-1].removesuffix(".py") in GOLDEN_MODULES]
    golden.sort(key=lambda node: "::test_regen" in node)
    out = []
    for node in golden[:SHOW_GOLDEN]:
        _, text = _pytest([node, "-vv"], log)
        lines = _differing(text)
        out.append(f"  {node}:")
        out.extend(f"    {line}" for line in lines[:SHOW_DIFF_LINES])
        if len(lines) > SHOW_DIFF_LINES:
            out.append(f"    ... {len(lines) - SHOW_DIFF_LINES} more differing lines in the log")
    if len(golden) > SHOW_GOLDEN:
        out.append(f"  {len(golden) - SHOW_GOLDEN} more golden failures not diffed; "
                   f"show one with: uv run pytest {golden[SHOW_GOLDEN]} -vv")
    return out


_STATUS = {"M": "changed", "A": "added", "D": "deleted", "C": "copied", "T": "changed"}


def _git(*args, env=None):
    return subprocess.run(["git", *args], capture_output=True, text=True, env=env)


def _collected(path):
    """Whether pytest's default patterns collect `path` (pyproject sets none)."""
    return path.startswith("tests/") and _TEST_FILE.fullmatch(path.rsplit("/", 1)[-1]) is not None


def _changes(fork):
    """(status, old, new) for each path the working tree changed since `fork`.

    Untracked files under tests/ are included, so a test moved with a plain mv
    pairs up as a rename rather than reading as a deletion. They are marked
    intent-to-add in a throwaway copy of the index, never the developer's own.
    -z keeps a path git would otherwise quote (a non-ASCII name) as it is.
    Returns None when git cannot make the comparison."""
    index = os.path.abspath(_git("rev-parse", "--git-path", "index").stdout.strip())
    with tempfile.TemporaryDirectory(prefix="crawl-verify-index-") as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmp, "index"))
        if os.path.exists(index):
            # copy2 keeps the index's mtime: git rereads a file edited in the
            # same second as the index was written only when the index looks
            # no newer than it, and a fresh mtime hid same-size edits.
            shutil.copy2(index, env["GIT_INDEX_FILE"])
        untracked = [p for p in _git("ls-files", "-z", "--others", "--exclude-standard", "--", "tests/",
                                     env=env).stdout.split("\0") if p]
        if untracked:
            _git("--literal-pathspecs", "add", "-N", "--", *untracked, env=env)
        diff = _git("diff", "-z", "--name-status", "-M", fork, "--", env=env)
    if diff.returncode != 0:
        return None
    tokens, out, i = diff.stdout.split("\0"), [], 0
    while i < len(tokens) and tokens[i]:
        status = tokens[i]
        if status[0] in "RC":
            out.append((status, tokens[i + 1], tokens[i + 2]))
            i += 3
        else:
            out.append((status, tokens[i + 1], tokens[i + 1]))
            i += 2
    return out


def edited_checks(base):
    """(lines, note): golden fixtures this branch changed, added or renamed, and
    test files it deleted or renamed out of collection, working tree included.
    Measured from where the branch left `base`, so what `base` gained since is
    not reported as this branch's edit. note is set when that point cannot be found."""
    fork = _git("merge-base", base, "HEAD")
    changes = _changes(fork.stdout.strip()) if fork.returncode == 0 else None
    if changes is None:
        return [], f"could not compare against {base}"
    lines = []
    for status, old, new in changes:
        if status.startswith("R"):
            if old.startswith(FIXTURE_DIRS) or new.startswith(FIXTURE_DIRS):
                lines.append(f"fixture renamed: {old} -> {new}")
            elif _collected(old) and not _collected(new):
                lines.append(f"renamed out of collection: {old} -> {new}")
        elif new.startswith(FIXTURE_DIRS):
            lines.append(f"fixture {_STATUS.get(status[0], status)}: {new}")
        elif status.startswith("D") and old.startswith("tests/") and old.endswith(".py"):
            lines.append(f"deleted: {old}")
    return lines, None


def main(argv=None):
    args = _parse_args(argv)
    log_dir = args.log_dir or tempfile.mkdtemp(prefix="crawl-verify-")
    os.makedirs(log_dir, exist_ok=True)
    # A log of its own, and results in a directory no other run writes to, so
    # a run that wrote no results can never read an earlier run's.
    fd, log = tempfile.mkstemp(prefix=time.strftime("verify-%Y%m%d-%H%M%S-"), suffix=".log", dir=log_dir)
    os.close(fd)
    with tempfile.TemporaryDirectory(prefix="crawl-verify-results-") as results:
        xml_path = os.path.join(results, "junit.xml")
        exit_code, _ = _pytest([args.tests, "-q", f"--junitxml={xml_path}"], log)
        if not os.path.exists(xml_path):
            print(f"verify: could not run the suite (pytest exited {exit_code}); see {log}")
            return 2
        counts, failed = read_results(xml_path)
    ok, reason = verdict(counts, exit_code)
    passed = counts["tests"] - counts["failures"] - counts["errors"] - counts["skipped"]

    print(f"verify: {'PASS' if ok else 'FAIL'} ({reason})")
    print(f"  {passed} passed, {counts['failures']} failed, {counts['errors']} errors, "
          f"{counts['skipped']} skipped, read from pytest's JUnit XML")
    if failed:
        print("failing:")
        for node in failed[:SHOW_FAILED]:
            print(f"  {node}")
        if len(failed) > SHOW_FAILED:
            print(f"  ... and {len(failed) - SHOW_FAILED} more")
        diffs = _golden_diffs(failed, log)
        if diffs:
            # Both golden modules assert `rendered == fixture`, and pytest
            # marks the right-hand side with "-".
            print("golden differences (- expected fixture, + rendered now):")
            print("\n".join(diffs))

    edits, note = edited_checks(args.base)
    if note:
        print(f"note: {note}, so edits to fixtures and tests are not listed")
    if edits:
        print(f"needs a stated reason (changed since {args.base}):")
        for line in edits:
            print(f"  {line}")
    print(f"full output: {log}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
