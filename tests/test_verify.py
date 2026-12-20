"""scripts/verify.py decides the verdict the verify skill reports (coderay-ful.8).

The rule it is built on: a model may propose anything, but a script decides.
So the counts come from the JUnit XML pytest writes, not from text a model
reads back, and a run that executed nothing fails. These tests run the script
the way the skill does, against small real suites in a temporary directory.
"""
import pathlib
import subprocess
import sys

SCRIPT = pathlib.Path(__file__).parent.parent / "scripts" / "verify.py"


def _suite(root, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _repo(root, files):
    """A git checkout on `main` holding `files`, for the base comparison."""
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "Tester")
    _git(root, "config", "commit.gpgsign", "false")
    _suite(root, files)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")


def _verify(root, *args):
    return subprocess.run([sys.executable, str(SCRIPT), "--tests", "tests", "--base", "main",
                           "--log-dir", str(root / "logs"), *args],
                          cwd=root, capture_output=True, text=True)


def _reasons(stdout):
    """The lines listed under "needs a stated reason", without the log path."""
    after = stdout.split("needs a stated reason", 1)[1].splitlines()[1:]
    return "\n".join(line for line in after if line.startswith("  "))


PASSING = {"tests/test_a.py": "def test_one():\n    pass\n\ndef test_two():\n    pass\n",
           "tests/test_b.py": "import pytest\n\n@pytest.mark.skip\ndef test_skipped():\n    pass\n"}


def test_a_passing_suite_passes_with_counts_from_pytests_own_results(tmp_path):
    _repo(tmp_path, PASSING)
    result = _verify(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "verify: PASS" in result.stdout
    assert "2 passed, 0 failed, 0 errors, 1 skipped" in result.stdout


def test_a_failing_test_fails_the_run_and_is_named(tmp_path):
    _repo(tmp_path, {**PASSING, "tests/test_c.py": "def test_broken():\n    assert 1 == 2\n"})
    result = _verify(tmp_path)
    assert result.returncode == 1
    assert "verify: FAIL" in result.stdout
    assert "tests/test_c.py::test_broken" in result.stdout
    assert "golden differences" not in result.stdout, "only golden failures are rerun for a diff"


def test_a_run_that_executed_no_tests_fails(tmp_path):
    """pytest exits 5 with nothing collected, and a green-looking summary of
    nothing would pass for a verified change."""
    _repo(tmp_path, {"tests/helpers.py": "X = 1\n"})
    result = _verify(tmp_path)
    assert result.returncode == 1
    assert "verify: FAIL" in result.stdout
    assert "no tests ran" in result.stdout


def test_a_run_pytest_failed_after_every_test_passed_fails(tmp_path):
    """A plugin can fail the session after the tests themselves pass (a
    coverage threshold, say), so the results file alone is not the verdict:
    pytest's exit status has to agree."""
    _repo(tmp_path, {**PASSING, "tests/conftest.py":
                     "def pytest_sessionfinish(session, exitstatus):\n    session.exitstatus = 1\n"})
    result = _verify(tmp_path)
    assert result.returncode == 1
    assert "verify: FAIL" in result.stdout
    assert "pytest exited 1 with no failure in its results" in result.stdout


def test_a_collection_error_fails_the_run(tmp_path):
    _repo(tmp_path, {**PASSING, "tests/test_bad.py": "def test_x(:\n    pass\n"})
    result = _verify(tmp_path)
    assert result.returncode == 1
    # Read from the results as an error, not inferred from the exit status.
    assert "verify: FAIL (tests failed)" in result.stdout
    assert "1 errors" in result.stdout
    # A collection error carries no classname; the id must still be the file.
    assert "\n  tests/test_bad.py\n" in result.stdout, result.stdout
    assert "test_bad" in result.stdout


def test_a_failing_golden_test_shows_the_lines_that_differ(tmp_path):
    """A golden failure is a byte-for-byte page comparison, which -q cuts
    short. The script reruns it with -vv and shows the differing lines, so
    the reader can name the change that caused it."""
    # Unchanged lines that read like list items must not pass for removals:
    # pytest indents context two columns past its markers (PR review).
    expected = "\n".join(f"<p>line {i}</p>" for i in range(40)) + "\n- keep\n+ also\n? too"
    actual = expected.replace("<p>line 17</p>", "<p>line SEVENTEEN</p>")
    _repo(tmp_path, {**PASSING, "tests/test_golden.py":
                     f"def test_golden_html():\n    assert {actual!r} == {expected!r}\n"})
    result = _verify(tmp_path)
    assert result.returncode == 1
    assert "tests/test_golden.py::test_golden_html" in result.stdout
    assert "line SEVENTEEN" in result.stdout and "line 17" in result.stdout
    assert "line 30" not in result.stdout, "unchanged lines should not be shown"
    for context in ("- keep", "+ also", "? too"):
        assert context not in result.stdout, f"unchanged {context!r} shown as a difference"


def test_a_renderer_change_failing_many_golden_tests_stays_short(tmp_path):
    """A theme edit fails every analysis's pages at once. Only a few are rerun
    for a diff, the bytes-comparing regen tests last, since they compare the
    same pages and their diff is shifted chunks (PR review)."""
    body = "".join(f"def test_regen_golden_reproduces_{i}():\n    assert b'x' == b'y'\n\n" for i in range(2))
    body += "".join(f"def test_golden_html_{i}():\n    assert 'page {i} new' == 'page {i} old'\n\n" for i in range(5))
    _repo(tmp_path, {"tests/test_golden.py": body})
    result = _verify(tmp_path)
    assert result.returncode == 1
    diffed = [line for line in result.stdout.splitlines() if line.startswith("  tests/test_golden.py::") and line.endswith(":")]
    assert diffed == [f"  tests/test_golden.py::test_golden_html_{i}:" for i in range(3)], result.stdout
    assert "4 more golden failures not diffed" in result.stdout
    assert "uv run pytest tests/test_golden.py::test_golden_html_3 -vv" in result.stdout


def test_edits_to_golden_fixtures_and_deleted_tests_are_listed(tmp_path):
    """The change under test must not edit its own checks without saying why,
    so the script names any it finds against the base."""
    _repo(tmp_path, {**PASSING, "tests/test_gone.py": "def test_g():\n    pass\n",
                     "tests/fixtures/golden/backend/index.html": "<p>old</p>\n",
                     "tests/fixtures/golden_tour/index.md": "# old\n"})
    (tmp_path / "tests/fixtures/golden/backend/index.html").write_text("<p>new</p>\n", encoding="utf-8")
    (tmp_path / "tests/fixtures/golden_tour/new.md").write_text("# new\n", encoding="utf-8")
    (tmp_path / "tests/test_gone.py").unlink()
    result = _verify(tmp_path)
    assert result.returncode == 0, result.stdout
    section = _reasons(result.stdout)
    assert "fixture changed: tests/fixtures/golden/backend/index.html" in section
    assert "fixture added: tests/fixtures/golden_tour/new.md" in section
    assert "deleted: tests/test_gone.py" in section


def test_a_run_whose_every_test_was_skipped_fails(tmp_path):
    """JUnit's tests count includes skips, so a suite skipped whole (a
    module-level skip on a missing dependency, say) read as all passed."""
    _repo(tmp_path, {"tests/test_b.py": PASSING["tests/test_b.py"]})
    result = _verify(tmp_path)
    assert result.returncode == 1
    assert "verify: FAIL (no tests ran)" in result.stdout


def test_only_this_branchs_edits_are_listed_not_mains_since(tmp_path):
    """A fixture main regenerated after the branch was cut is not this
    branch's edit, and the skill tells an agent to undo what is listed."""
    _repo(tmp_path, {**PASSING, "tests/fixtures/golden/backend/index.html": "<p>old</p>\n"})
    _git(tmp_path, "checkout", "-q", "-b", "feature")
    _git(tmp_path, "checkout", "-q", "main")
    (tmp_path / "tests/fixtures/golden/backend/index.html").write_text("<p>main</p>\n", encoding="utf-8")
    _git(tmp_path, "commit", "-q", "-am", "main regenerates a fixture")
    _git(tmp_path, "checkout", "-q", "feature")
    result = _verify(tmp_path)
    assert result.returncode == 0, result.stdout
    assert "needs a stated reason" not in result.stdout


def test_renames_that_take_a_check_out_of_play_are_listed(tmp_path):
    """git reports a rename as R with both paths; one whose old path was a
    collected test or a fixture stops checking something without a D."""
    _repo(tmp_path, {**PASSING, "tests/test_golden.py": "def test_g():\n    pass\n",
                     "tests/fixtures/golden/backend/index.html": "<p>page</p>\n"})
    _git(tmp_path, "mv", "tests/test_golden.py", "tests/golden_helpers.py")
    _git(tmp_path, "mv", "tests/fixtures/golden/backend/index.html", "tests/old_page.html")
    result = _verify(tmp_path)
    section = _reasons(result.stdout)
    assert "renamed out of collection: tests/test_golden.py -> tests/golden_helpers.py" in section
    assert "fixture renamed: tests/fixtures/golden/backend/index.html -> tests/old_page.html" in section


def test_a_rename_made_with_plain_mv_is_a_rename_not_a_deletion(tmp_path):
    """The new path is untracked, which a plain diff never sees, so a rename
    read as a deleted test and the skill would have it undone (PR review)."""
    _repo(tmp_path, {**PASSING, "tests/test_c.py": "def test_c():\n    pass\n"})
    (tmp_path / "tests/test_a.py").rename(tmp_path / "tests/test_a2.py")
    (tmp_path / "tests/test_c.py").rename(tmp_path / "tests/c_helpers.py")
    result = _verify(tmp_path)
    section = _reasons(result.stdout)
    assert "test_a" not in section, section
    assert "renamed out of collection: tests/test_c.py -> tests/c_helpers.py" in section
    index = subprocess.run(["git", "-C", str(tmp_path), "status", "--porcelain"],
                           capture_output=True, text=True).stdout
    assert "?? tests/test_a2.py" in index, "the developer's own index must not be touched"


def test_both_of_pytests_default_file_patterns_count_as_collected(tmp_path):
    """pytest collects test_*.py and *_test.py when no python_files is set."""
    _repo(tmp_path, {**PASSING, "tests/helpers_test.py": "def test_h():\n    pass\n",
                     "tests/test_d.py": "def test_d():\n    pass\n",
                     "tests/x_test.py": "def test_f():\n    assert 0\n"})
    _git(tmp_path, "mv", "tests/helpers_test.py", "tests/helpers.py")
    _git(tmp_path, "mv", "tests/test_d.py", "tests/d_test.py")
    result = _verify(tmp_path)
    assert "\n  tests/x_test.py::test_f\n" in result.stdout, result.stdout
    section = _reasons(result.stdout)
    assert "renamed out of collection: tests/helpers_test.py -> tests/helpers.py" in section
    assert "d_test" not in section


def test_a_fixture_with_a_non_ascii_name_is_listed_by_its_name(tmp_path):
    """git quotes such a path unless -z is used, and the quote hid it."""
    _repo(tmp_path, {**PASSING, "tests/fixtures/golden/caf\u00e9.html": "<p>old</p>\n"})
    (tmp_path / "tests/fixtures/golden/caf\u00e9.html").write_text("<p>new</p>\n", encoding="utf-8")
    (tmp_path / "tests/fixtures/golden_tour/na\u00efve.md").parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "tests/fixtures/golden_tour/na\u00efve.md").write_text("x\n", encoding="utf-8")
    result = _verify(tmp_path)
    section = _reasons(result.stdout)
    assert "fixture changed: tests/fixtures/golden/caf\u00e9.html" in section
    assert "fixture added: tests/fixtures/golden_tour/na\u00efve.md" in section


def test_a_clean_change_reports_no_edits_to_its_checks(tmp_path):
    _repo(tmp_path, PASSING)
    (tmp_path / "tests/test_a.py").write_text(PASSING["tests/test_a.py"] + "\ndef test_three():\n    pass\n",
                                              encoding="utf-8")
    _git(tmp_path, "mv", "tests/test_b.py", "tests/test_b_renamed.py")  # still collected
    result = _verify(tmp_path)
    assert result.returncode == 0
    assert "needs a stated reason" not in result.stdout


def test_a_missing_base_is_said_and_does_not_hide_the_verdict(tmp_path):
    _repo(tmp_path, PASSING)
    result = _verify(tmp_path, "--base", "no-such-ref")
    assert result.returncode == 0
    assert "verify: PASS" in result.stdout
    assert "could not compare against no-such-ref" in result.stdout


def test_a_run_that_wrote_no_results_never_reads_an_earlier_runs(tmp_path):
    """Names stamped to the second let a run that wrote no XML read the one
    an earlier run left at the same path in a shared --log-dir (PR review)."""
    _repo(tmp_path, PASSING)
    assert _verify(tmp_path).returncode == 0
    result = _verify(tmp_path, "--tests", "tests/no_such_dir")
    assert result.returncode == 1, result.stdout
    assert "0 passed, 0 failed" in result.stdout, "the earlier run's counts were read"
    assert len(list((tmp_path / "logs").glob("*.log"))) == 2, "each run keeps its own log"
    assert not list((tmp_path / "logs").glob("*.xml")), "results are never left for a later run"


def test_the_full_pytest_output_is_kept_in_a_log(tmp_path):
    _repo(tmp_path, {**PASSING, "tests/test_c.py": "def test_broken():\n    assert 1 == 2\n"})
    result = _verify(tmp_path)
    logs = list((tmp_path / "logs").glob("*.log"))
    assert logs and "assert 1 == 2" in logs[0].read_text(encoding="utf-8")
    assert str(logs[0]) in result.stdout
