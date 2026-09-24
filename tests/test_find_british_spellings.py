"""scripts/find_british_spellings.py is the check two hand sweeps failed. The
first read prose and missed every identifier, because an underscore is a word
character and `\\bcolour\\b` never sees LITERAL_COLOUR. The second matched
substrings and had to sort real hits out of `specialist` and `analyses`.

So the tests here pin the two properties that make it worth running: it looks
inside identifiers, and a spelling allowed in one file is still reported in
every other one. The third holds KEEP itself honest, since an entry naming a
word that is no longer there silently covers the next one that appears.
"""
import pathlib
import subprocess
import sys

import pytest

SCRIPT = pathlib.Path(__file__).parent.parent / "scripts" / "find_british_spellings.py"
ROOT = pathlib.Path(__file__).parent.parent

sys.path.insert(0, str(SCRIPT.parent))
import find_british_spellings as fbs  # noqa: E402


def _run(root):
    return subprocess.run([sys.executable, str(SCRIPT), "--root", str(root)],
                          capture_output=True, text=True)


def _repo(tmp_path, files):
    """A git repository holding `files`, since the script reads git ls-files."""
    run = lambda *a: subprocess.run(["git", "-C", str(tmp_path), *a],
                                    check=True, capture_output=True)
    run("init", "-q")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "Tester")
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    run("add", "-A")
    run("commit", "-qm", "fixture")
    return tmp_path


@pytest.mark.parametrize("source,found", [
    ("LITERAL_COLOUR = 1", "COLOUR"),
    ("def test_head_assets_initialises_mermaid(): pass", "initialises"),
    ("sanitiseLabel = 1", "sanitise"),
    ("# the behaviour here", "behaviour"),
])
def test_a_spelling_is_found_wherever_it_is_written(tmp_path, source, found):
    """An underscore and a camelCase hump are both word characters to a regex,
    which is how a constant, a helper and ten test names survived a sweep that
    read every line of prose in the repository."""
    result = _run(_repo(tmp_path, {"a.py": source + "\n"}))
    assert result.returncode == 1, result.stdout
    assert f"{found} ->" in result.stdout, result.stdout


def test_a_word_allowed_in_one_file_is_still_reported_in_another(tmp_path):
    """KEEP is keyed by path on purpose. Allowing a word everywhere would let
    the next real use of it through, and `grey` is allowed only because one
    file needs it as a CSS keyword."""
    allowed = next(iter(fbs.KEEP))
    word = next(iter(fbs.KEEP[allowed]))
    repo = _repo(tmp_path, {allowed: f"{word}\n", "elsewhere.md": f"{word}\n"})

    result = _run(repo)

    assert result.returncode == 1, result.stdout
    assert f"elsewhere.md:1: {word} ->" in result.stdout, result.stdout
    assert f"{allowed}:1:" not in result.stdout, result.stdout


def test_every_kept_spelling_is_still_in_the_file_that_keeps_it():
    """An entry for a word that has since been removed hides the next one to
    appear in that file, and nothing else would report it."""
    stale = [(rel, word) for rel, words in fbs.KEEP.items() for word in words
             if word not in (ROOT / rel).read_text(encoding="utf-8").lower()]
    assert not stale, f"KEEP names spellings that are no longer there: {stale}"


def test_every_self_skipped_file_is_still_there():
    """SELF silences a whole file, so an entry naming one that has been renamed
    leaves the new name unchecked and says nothing about it."""
    missing = sorted(rel for rel in fbs.SELF if not (ROOT / rel).exists())
    assert not missing, f"SELF names files that do not exist: {missing}"


def test_the_repository_is_written_in_american_english():
    """The check's own subject. It runs in CI through `make spelling` too; here
    it also proves the script exits zero on a repository that is clean."""
    result = _run(ROOT)
    assert result.returncode == 0, result.stdout
