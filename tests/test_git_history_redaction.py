"""What git-history lets out of a repository: every credential below is made up,
put together from pieces so that no scanner flags this file, and committed to a
real git repository. The model is faked at the call_llm boundary and the
prompts are read as they reach it (agent-projects-k6hz)."""
import argparse
import json
import os
import pathlib
import random
import subprocess
import time

import pytest

import crawl.core.llm as llm_module
from crawl.analyses import git_history
from crawl.analyses.git_history import gitlog as gl
from crawl.analyses.git_history import nodes as n
from crawl.core import gitcmd
from crawl.core.redact import (Counts, blank_key_bodies, redact_config, redact_config_and_secrets,
                               redact_config_lines, redact_for_path, redact_secrets)


def _aws(tail):
    """An AWS-shaped key ending in `tail`, distinct per place it is planted."""
    return "AKIA" + "Q7RZT4WNB2XK9LMD"[:16 - len(tail)] + tail


KEY = _aws("")
MARK = "AKIA[REDACTED:aws-key]"
PASSWORD = "hunter2" + "zz"
# 164 characters, longer than the 80 bytes git keeps of a line after `@@`.
OPENAI = "sk-" + "proj-" + "aB3dE5gH7j" * 7 + "kLmN" + "T3Blbk" + "FJ" + "pQ9rS2tU4v" * 7 + "wXyZ"


def _git(repo, *args, **env):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          env={**os.environ, **env}).stdout.decode("utf-8", "replace")


def _init(tmp_path, name="repo"):
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Tester")
    _git(repo, "config", "core.autocrlf", "false")   # a user's own setting would rewrite the CRLF files
    return repo


def _commit(repo, message, writes=None, removes=(), **env):
    """Commit `writes` (path to str or bytes) and `removes`; returns the hash."""
    for rel, body in (writes or {}).items():
        p = pathlib.Path(repo, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body if isinstance(body, bytes) else body.encode("utf-8"))
    for rel in removes:
        pathlib.Path(repo, rel).unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", message, **env)
    return _git(repo, "rev-parse", "HEAD").strip()


def _show(repo, commit="HEAD", **kw):
    return gl.show_diff(str(repo), _git(repo, "rev-parse", commit).strip(),
                        **{"max_chars": 10**9, **kw})


def _raw(repo, commit="HEAD"):
    """What git prints for show_diff, before anything reads it."""
    return _git(repo, *gitcmd._OVERRIDES, "show", "-p", "--no-color", "--stat", commit)


def _leaked(secret, text, longest=4):
    """The longest piece of `secret` in `text` that is over `longest` characters
    (what the rule keeps of the key), or None."""
    for size in range(len(secret), longest, -1):
        for i in range(len(secret) - size + 1):
            if secret[i:i + size] in text:
                return secret[i:i + size]
    return None


# ---- whole runs ----

PLANTED = {
    "author name": _aws("A1"), "author email": _aws("B2"), "subject": _aws("C3"),
    "message body": _aws("D4"), "folder name": _aws("E5"), "file name": _aws("F6"),
    "source file": _aws("G7"), "compose file": PASSWORD, "private key": "MIIE" + "k" * 60,
}


def _planted_repo(tmp_path):
    repo = _init(tmp_path)
    env = {"GIT_AUTHOR_NAME": f"Al {PLANTED['author name']}",
           "GIT_AUTHOR_EMAIL": f"{PLANTED['author email']}@example.com"}
    message = f"add {PLANTED['subject']}\n\nbody {PLANTED['message body']}\n"
    folder = f"feat/{PLANTED['folder name']}"
    files = {f"{folder}/f{i}.py": f'K = "{PLANTED["source file"]}"\n' for i in range(10)}
    files[f"{folder}/{PLANTED['file name']}.py"] = "x = 1\n"
    files[f"{folder}/pem.py"] = "\n".join(
        ['K = """-----BEGIN ' + "PRIVATE KEY-----", PLANTED["private key"], "-----END " + 'PRIVATE KEY-----"""', ""])
    files[f"{folder}/docker-compose.yml"] = (
        f"services:\n  db:\n    environment:\n      POSTGRES_PASSWORD: {PASSWORD}\n")
    _commit(repo, message, files, **env)
    _commit(repo, message.replace("add", "drop"), removes=list(files), **env)
    return repo


def _run(monkeypatch, tmp_path, repo, graveyard=None):
    """One whole run. The fake model repeats every prompt it is given in its
    reply, so repository text that reached one prompt comes back as model text
    and goes on to the later prompts and the report. Returns the prompts and
    the output folder."""
    prompts = []

    def reply(prompt):
        prompts.append(prompt)
        if len(prompts) == 1:
            return "```json\n" + json.dumps([{
                "name": "Early", "start": "2000-01-01", "end": "2100-01-01",
                "description": prompt, "turning_point": prompt}]) + "\n```"
        return "```json\n" + json.dumps({
            "cast": {"narrative": prompt, "contributors": []},
            "mood": {"narrative": prompt, "patterns": []}}) + "\n```"

    def prose(prompt):
        prompts.append(prompt)
        return prompt

    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")   # names the provider; nothing here calls it
    for name in ("LLM_PROVIDER", "LLM_MODEL", "ANTHROPIC_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr(llm_module, "call_llm", reply)
    monkeypatch.setattr(n, "call_llm", graveyard or prose)
    monkeypatch.setattr("crawl.core.overview.call_llm", prose)
    out = tmp_path / "out"
    git_history.run(argparse.Namespace(repo_path=str(repo), out=str(out)))
    return prompts, out


def _places(text):
    return [place for place, secret in PLANTED.items() if secret in text]


def test_no_planted_credential_reaches_a_prompt_a_file_or_the_console(monkeypatch, tmp_path, capsys):
    prompts, out = _run(monkeypatch, tmp_path, _planted_repo(tmp_path))
    console = "".join(capsys.readouterr())
    assert len(prompts) == 4      # the eras, one profile, one grave, the overview
    reached = {f"prompt {i}": _places(p) for i, p in enumerate(prompts, 1)}
    for name in ("index.md", "index.html", "manifest.json"):
        reached[name] = _places((out / name).read_text(encoding="utf-8"))
    reached["console"] = _places(console)
    assert {where: places for where, places in reached.items() if places} == {}


def test_no_planted_credential_reaches_run_state_when_the_graveyard_fails(monkeypatch, tmp_path, capsys):
    repo = _planted_repo(tmp_path)
    other = {f"other/g{i}.py": f"y = {i}\n" for i in range(9)}
    _commit(repo, "add other", other)
    _commit(repo, "drop other", removes=list(other))
    written = []

    def one_entry_then_fail(prompt):
        if written:
            raise RuntimeError("the model is down")
        written.append(prompt)
        return prompt

    with pytest.raises(RuntimeError, match="the model is down"):
        _run(monkeypatch, tmp_path, repo, graveyard=one_entry_then_fail)
    capsys.readouterr()
    text = (tmp_path / "out" / "run_state.json").read_text(encoding="utf-8")
    state = json.loads(text)
    assert set(state) == {"shallow", "partial", "eras", "survey_commits_sent", "profiles", "graves"}
    assert len(state["graves"]) == 1 and "drop AKIA[REDACTED" in state["graves"][0]["commit"]["subject"]
    assert _places(text) == []


# ---- the log ----

def test_the_log_blanks_the_author_the_subject_and_each_path(tmp_path):
    repo = _init(tmp_path)
    _commit(repo, f"use {KEY}", {f"keys/{KEY}/x.py": "1\n", f"src/{KEY}.py": "2\n", "a.py": "3\n"},
            GIT_AUTHOR_NAME=f"Al {KEY}")
    tally = Counts()
    log = gl.git_log_commits(str(repo), tally=tally)
    bulk = gl.bulk_changes(str(repo), "A", min_files=1)
    for commit in (*log, *bulk):
        assert commit["author"] == f"Al {MARK}"
        assert commit["subject"] == f"use {MARK}"
        assert commit["files"] == ["a.py", f"keys/{MARK}/x.py", f"src/{MARK}.py"]
    assert len(log) == len(bulk) == 1
    assert tally.describe() == "4 aws-key"


def test_a_key_right_after_a_wide_character_in_a_path_is_blanked(tmp_path):
    repo = _init(tmp_path)
    path = f"d\u00e9{KEY}/\u00e9{KEY}.py"
    blanked = f"d\u00e9{MARK}/\u00e9{MARK}.py"
    _commit(repo, "one", {path: "1\n"})
    log = gl.git_log_commits(str(repo))
    assert log[0]["files"] == [blanked] == gl.bulk_changes(str(repo), "A", 1)[0]["files"]
    stat, _, diff = _show(repo).partition("\ndiff --git ")
    assert f" {blanked} | 1 +\n" in stat
    assert diff.startswith(f"a/{blanked} b/{blanked}\n") and f"\n+++ b/{blanked}\n" in diff


def test_a_key_after_a_tab_or_a_leading_hyphen_in_a_file_name_is_blanked(tmp_path):
    """git writes the tab as `\t` and puts the name in quotes."""
    repo = _init(tmp_path)
    _commit(repo, "one", {f"a\t{KEY}.py": "1\n", f"-{KEY}.py": "2\n"})
    tabbed, hyphen = f"a\\t{MARK}.py", f"-{MARK}.py"
    names = [hyphen, f'"{tabbed}"']
    assert gl.git_log_commits(str(repo))[0]["files"] == names
    assert gl.bulk_changes(str(repo), "A", 1)[0]["files"] == names
    out = _show(repo)
    assert not _leaked(KEY, out)
    lines = out.split("\n")
    for line in (f' "{tabbed}" | 1 +', f'diff --git "a/{tabbed}" "b/{tabbed}"', f'+++ "b/{tabbed}"',
                 f"diff --git a/{hyphen} b/{hyphen}", f"+++ b/{hyphen}"):
        assert line in lines
    assert any(line.startswith(f" {hyphen} ") and line.endswith("| 1 +") for line in lines)


def test_a_key_after_a_leading_hyphen_in_a_commit_message_is_blanked(tmp_path):
    repo = _init(tmp_path)
    _commit(repo, f"-{KEY}\n\nremove these:\n-{KEY}\n", {"a.py": "1\n"})
    assert gl.git_log_commits(str(repo))[0]["subject"] == f"-{MARK}"
    out = _show(repo)
    assert not _leaked(KEY, out)
    assert out.count(f"\n    -{MARK}\n") == 2


def test_an_author_and_subject_that_together_look_like_a_url_password_keep_their_commit(tmp_path):
    """Redacting the raw log would blank from the author into the subject,
    take the `|` between them, and the record would no longer validate."""
    repo = _init(tmp_path)
    _commit(repo, "fix@home", {"a.py": "1\n"}, GIT_AUTHOR_NAME="ftp://al:x")
    assert [(c["author"], c["subject"]) for c in gl.git_log_commits(str(repo))] == [("ftp://al:x", "fix@home")]


# ---- a diff: markers, headers and cuts ----

def _diff_lines(text):
    """The lines of `text` from the first `@@` line on."""
    lines = text.split("\n")
    return lines[next(i for i, l in enumerate(lines) if l.startswith("@@")):]


def test_a_key_straight_after_a_line_marker_is_blanked_and_the_marker_stays(tmp_path):
    """The markers come off so that each version is read as the file has it,
    and they are no part of the key or of what replaces it."""
    repo = _init(tmp_path)
    kept, old, new = _aws("K1"), _aws("L2"), _aws("M3")
    _commit(repo, "one", {"a.txt": f"{kept}\n{old}\n"})
    _commit(repo, "two", {"a.txt": f"{kept}\n{new}\n"})
    assert _diff_lines(_show(repo)) == ["@@ -1,2 +1,2 @@", f" {MARK}", f"-{MARK}", f"+{MARK}", ""]


def _merge(repo, path, base, ours, theirs, merged):
    """A merge commit that resolves `path` to `merged`, so git prints it as a
    combined diff with one marker column per parent."""
    _commit(repo, "base", {path: base})
    main = _git(repo, "symbolic-ref", "--short", "HEAD").strip()
    _git(repo, "checkout", "-qb", "side")
    _commit(repo, "side", {path: theirs})
    _git(repo, "checkout", "-q", main)
    _commit(repo, "main", {path: ours})
    subprocess.run(["git", "-C", str(repo), "merge", "side"], capture_output=True)
    return _commit(repo, "merged", {path: merged})


def test_a_key_in_any_column_of_a_combined_diff_is_blanked_and_the_columns_stay(tmp_path):
    repo = _init(tmp_path)
    ctx, ours, theirs, both = (_aws(t) for t in ("K1", "L2", "M3", "N4"))
    _merge(repo, "a.txt", f"{ctx}\nbase\n", f"{ctx}\n{ours}\n", f"{ctx}\n{theirs}\n", f"{ctx}\n{both}\n")
    assert _diff_lines(_show(repo)) == [
        "@@@ -1,2 -1,2 +1,2 @@@", f"  {MARK}", f"- {MARK}", f" -{MARK}", f"++{MARK}", ""]


def _changed_far_below(first_line):
    """(before, after): a change far enough below `first_line` that git shows
    that line only as the text after `@@`."""
    rows = [f"  row {i}\n" for i in range(9)]
    return (f"{first_line}\n" + "".join(rows) + "  old\n", f"{first_line}\n" + "".join(rows) + "  new\n")


def test_a_key_git_cut_in_the_text_after_the_hunk_header_is_dropped(tmp_path):
    repo = _init(tmp_path)
    assert len(OPENAI) == 164
    before, after = _changed_far_below(f'K = "{OPENAI}"')
    _commit(repo, "one", {"a.py": before})
    _commit(repo, "two", {"a.py": after})
    assert _leaked(OPENAI, _raw(repo), 20)          # git shows part of it
    diff = _show(repo)
    assert _leaked(OPENAI, diff, 3) is None
    assert "\n@@ -8,4 +8,4 @@\n" in diff


@pytest.mark.parametrize("size,stays", [(76, True), (77, False), (80, False), (81, False)])
def test_the_text_after_a_hunk_header_goes_only_where_git_may_have_cut_it(tmp_path, size, stays):
    repo = _init(tmp_path)
    line = ("x." * 50)[:size]
    before, after = _changed_far_below(line)
    _commit(repo, "one", {"a.py": before})
    _commit(repo, "two", {"a.py": after})
    assert (f"@@ {line[:80]}\n" in _show(repo)) is stays
    assert f"@@ {line[:80]}\n" in _raw(repo)


@pytest.mark.parametrize("before_at", range(1, 5))
def test_a_password_git_cut_beside_a_wide_character_is_dropped(tmp_path, before_at):
    """git 2.56 never cuts inside a character: it goes back to the end of the
    last whole one, so a cut text can be up to 3 bytes short of 80."""
    repo = _init(tmp_path)
    password = "p" * 9 + "\U0001f600" * 30
    before, after = _changed_far_below("d" * before_at + f"b://me:{password}@host/x")
    _commit(repo, "one", {"a.py": before})
    _commit(repo, "two", {"a.py": after})
    assert "ppppppppp" in _raw(repo)
    assert "ppppp" not in _show(repo)


def test_a_short_text_after_a_hunk_header_stays_and_is_redacted(tmp_path):
    repo = _init(tmp_path)
    before, after = _changed_far_below(f'K = "{KEY}"')
    _commit(repo, "one", {"a.py": before})
    _commit(repo, "two", {"a.py": after})
    assert f'@@ -8,4 +8,4 @@ K = "{MARK}"\n' in _show(repo)


def test_the_text_after_a_combined_hunk_header_is_always_dropped(tmp_path):
    """In a combined diff git cuts that text at 39 bytes and leaves its last
    character out whatever the length, so a key at the end of even a short
    line is one character short of every rule."""
    repo = _init(tmp_path)
    before, after = _changed_far_below(f"K = {KEY}")
    _merge(repo, "a.py", before, after, before.replace("old", "theirs"), before.replace("old", "both"))
    assert f"@@@ K = {KEY[:-1]}\n" in _raw(repo)
    diff = _show(repo)
    assert _leaked(KEY, diff) is None
    assert "\n@@@ -8,4 -8,4 +8,4 @@@\n" in diff


@pytest.mark.parametrize("secret,line", [(KEY, f'K = "{KEY}"\n'), (OPENAI, f'K = "{OPENAI}"\n')])
def test_a_key_across_the_length_cut_never_goes_out_in_part(tmp_path, secret, line):
    repo = _init(tmp_path)
    _commit(repo, "one", {"a.py": line})
    start = _raw(repo).index(secret)
    for cut in range(start - 2, start + len(secret) + 40, 7):
        diff = _show(repo, max_chars=cut)
        assert _leaked(secret, diff) is None, cut
        assert diff.endswith("\n... [diff truncated]") or len(diff) <= cut


def test_a_key_in_a_path_is_blanked_in_every_line_that_names_the_path(tmp_path):
    repo = _init(tmp_path)
    body = "".join(f"line {i}\n" for i in range(20))
    _commit(repo, "one", {f"k/{_aws('A1')}/old.py": body, f"k/{_aws('B2')}.py": "1\n"})
    _commit(repo, "two", {f"k/{_aws('C3')}/new.py": body + "more\n", f"k/{_aws('B2')}.py": "2\n"},
            removes=[f"k/{_aws('A1')}/old.py"])
    diff = _show(repo, stat=False)
    assert "AKIAQ" not in diff
    for line in (f"diff --git a/k/{MARK}.py b/k/{MARK}.py", f"--- a/k/{MARK}.py", f"+++ b/k/{MARK}.py",
                 f"diff --git a/k/{MARK}/old.py b/k/{MARK}/new.py",
                 f"rename from k/{MARK}/old.py", f"rename to k/{MARK}/new.py"):
        assert f"\n{line}\n" in diff
    stat = _show(repo).split("\ndiff --git")[0]
    assert "AKIAQ" not in stat
    assert f" k/{{{MARK}/old.py => {MARK}/new.py}} | " in stat


def _hunk(path, context, *rows):
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -8,9 +8,9 @@{context and ' ' + context}\n"
            + "\n".join(rows) + "\n")


@pytest.mark.parametrize("text,stays", [
    ("u = https://me:" + "hunter22", False), ("u = redis://:" + "hunter22", False),
    ("u = https://me:" + "hunter22/x", True), ("see https://example.com", True), ("def f(a: int)", True),
])
def test_a_url_password_with_no_host_behind_it_after_the_hunk_header_is_dropped(text, stays):
    assert (f"@@ {text}\n" in gl.redact_diff(_hunk("a.py", text, "-a", "+b"))[0]) is stays


def test_a_byte_that_is_no_utf_8_is_replaced_and_the_key_after_it_blanked(tmp_path):
    repo = _init(tmp_path)
    (repo / "a.txt").write_bytes(b"\xff" + KEY.encode() + b"\n")
    _commit(repo, "one")
    assert _diff_lines(_show(repo)) == ["@@ -0,0 +1 @@", f"+\ufffd{MARK}", ""]


def test_a_file_name_git_cut_in_the_stat_is_dropped_and_a_cut_at_a_slash_stays(tmp_path):
    repo = _init(tmp_path)
    inside = "d/" + "p" * 60 + KEY + "s" * 40 + ".py"
    at_slash = "folder/" * 12 + "name.py"
    _commit(repo, "one", {inside: "1\n", at_slash: "2\n"})
    raw_stat, stat = _raw(repo).split("\ndiff --git")[0], _show(repo).split("\ndiff --git")[0]
    assert _leaked(KEY, raw_stat)                    # git shows part of it
    assert _leaked(KEY, stat) is None
    assert " ... | 1 +\n" in stat
    kept = next(l for l in raw_stat.split("\n") if l.startswith(" .../"))
    assert kept in stat.split("\n")


def test_body_lines_that_look_like_headers_are_still_body(tmp_path):
    """A removed `-- a/x` prints as `--- a/x` and a removed `@@ ...` as
    `-@@ ...`; neither ends the hunk, so the lines after it still lose their
    marker before they are redacted."""
    repo = _init(tmp_path)
    _commit(repo, "one", {"q.sql": f"-- a/x\n{KEY}\n@@ -1 +1 @@ {KEY}\n{KEY}\n++ b/x\n"})
    _commit(repo, "two", {"q.sql": "select 1\n"})
    assert _diff_lines(_show(repo)) == [
        "@@ -1,5 +1 @@", "--- a/x", f"-{MARK}", f"-@@ -1 +1 @@ {MARK}", f"-{MARK}", "-++ b/x", "+select 1", ""]


def test_crlf_files_are_redacted_and_read_as_lines(tmp_path):
    repo = _init(tmp_path)
    _commit(repo, "one", {"a.txt": f"{KEY}\r\nx\r\n".encode()})
    _commit(repo, "two", {"a.txt": b"y\r\nx\r\n"})
    assert _diff_lines(_show(repo)) == ["@@ -1,2 +1,2 @@", f"-{MARK}", "+y", " x", ""]


def test_each_piece_between_lone_carriage_returns_is_a_line_with_the_same_marker(tmp_path):
    repo = _init(tmp_path)
    _commit(repo, "one", {"a.txt": f"one\r{KEY}\rthree\n".encode()})
    _commit(repo, "two", removes=["a.txt"])
    assert _diff_lines(_show(repo)) == ["@@ -1 +0,0 @@", "-one", f"-{MARK}", "-three", ""]


def test_a_carriage_return_in_a_credential_file_cannot_start_a_new_file(tmp_path):
    repo = _init(tmp_path)
    _commit(repo, "one", {".env": b"A=1\rdiff --git a/x b/x\rTOKEN=plain" + b"value\n"})
    diff = _show(repo)
    assert "plain" + "value" not in diff
    assert "[contents omitted: credential-bearing file]" in diff


def test_lines_a_git_setting_adds_are_redacted_too(tmp_path):
    repo = _init(tmp_path)
    head = _commit(repo, "one", {"a.py": "1\n"})
    _git(repo, "tag", f"rel-/{KEY}")
    _git(repo, "notes", "add", "-m", f"note {KEY}", head)
    _git(repo, "config", "log.decorate", "short")
    diff = _show(repo)
    assert KEY in _raw(repo)
    assert KEY not in diff
    assert f"note {MARK}" in diff and f"rel-/{MARK}" in diff


def test_a_blank_unchanged_line_without_its_marker_does_not_end_the_hunk(tmp_path):
    """diff.suppressBlankEmpty prints an unchanged blank line with no marker."""
    repo = _init(tmp_path)
    _git(repo, "config", "diff.suppressBlankEmpty", "true")
    _commit(repo, "one", {"a.txt": f"x\n\n{KEY}\n"})
    _commit(repo, "two", {"a.txt": "y\n\nz\n"})
    assert _diff_lines(_show(repo)) == ["@@ -1,3 +1,3 @@", "-x", "+y", "", f"-{MARK}", "+z", ""]


def test_a_diff_with_nothing_to_blank_comes_back_byte_for_byte(tmp_path):
    repo = _init(tmp_path)
    body = "".join(f"    line {i}\n" for i in range(30))
    _commit(repo, "one", {"a.py": "def f():\n" + body, "old.py": body, "b.bin": b"\0\1", "u.txt": "caf\u00e9\x0cx\n"})
    second = _commit(repo, "two\n\nwith a body\n", {
        "a.py": "def f():\n" + body.replace("line 20", "line twenty"), "new.py": body + "end",
        "b.bin": b"\0\2", "d\u00e9.txt": "\n\n x \u2028 y\n", "docker-compose.yml": "services:\n  db:\n    image: x\n"},
        removes=["old.py"])
    diff, counts = gl.redact_diff(_raw(repo))
    assert diff == _raw(repo) == _show(repo)
    assert "@@ def f():" in diff and "rename from old.py" in diff and "\\ No newline" in diff
    assert not counts
    merged = _merge(_init(tmp_path, "m"), "a.txt", "a\nb\n", "a\nc\n", "a\nd\n", "a\ne\n")
    assert _show(tmp_path / "m", merged) == _raw(tmp_path / "m")
    assert "@@@ -1,2 -1,2 +1,2 @@@" in _raw(tmp_path / "m") and second


def test_redact_diff_counts_each_place_once():
    diff = (f"commit abc\n\n    use {KEY}\n\ndiff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n"
            f"@@ -1,2 +1,2 @@ K = {KEY}\n {KEY}\n-{KEY}\n+{KEY} {KEY}\n")
    assert gl.redact_diff(diff)[1].describe() == "6 aws-key"


def test_a_partial_clone_still_gives_the_note_and_counts_nothing(tmp_path):
    repo = _init(tmp_path)
    _commit(repo, KEY, {"a.py": KEY})
    _git(repo, "config", "remote.origin.promisor", "true")
    tally = Counts()
    assert _show(repo, tally=tally) == gl.PARTIAL_CLONE_DIFF
    assert not tally


# ---- config files, by key name ----

def test_the_line_form_of_redact_config_gives_one_item_per_line():
    lines = ["password: |\n", "  line one\n", "\n", "  line two\n", "image: x\n"]
    out, counts = redact_config_lines(lines)
    assert out == ["password: [REDACTED]\n", "", "\n", "", "image: x\n"]
    assert (("".join(out), counts.describe())
            == (redact_config("".join(lines))[0], redact_config("".join(lines))[1].describe()))


def _config_hunk(repo, path, before, after):
    _commit(repo, "one", {path: before})
    _commit(repo, "two", {path: after} if after is not None else None, removes=[] if after is not None else [path])
    return _diff_lines(_show(repo))


def test_a_compose_password_is_blanked_by_its_key_name_old_and_new(tmp_path):
    repo = _init(tmp_path)
    compose = "db:\n  environment:\n    DB_PASSWORD: {}\n    MODE: fast\n"
    assert _config_hunk(repo, "docker-compose.yml", compose.format(PASSWORD), compose.format("other" + "pw")) == [
        "@@ -1,4 +1,4 @@", " db:", "   environment:", "-    DB_PASSWORD: [REDACTED]",
        "+    DB_PASSWORD: [REDACTED]", "     MODE: fast", ""]


def test_a_changed_default_inside_a_reference_is_blanked_old_and_new(tmp_path):
    repo = _init(tmp_path)
    compose = "db:\n  environment:\n    DB_PASSWORD: ${{DB_PASSWORD:-{}}}\n    API_TOKEN: ${{API_TOKEN}}\n"
    assert _config_hunk(repo, "docker-compose.yml", compose.format(PASSWORD), compose.format("other" + "pw")) == [
        "@@ -1,4 +1,4 @@", " db:", "   environment:", "-    DB_PASSWORD: [REDACTED]",
        "+    DB_PASSWORD: [REDACTED]", "     API_TOKEN: ${API_TOKEN}", ""]


def test_a_changed_item_that_ends_in_two_equals_signs_goes_with_its_key(tmp_path):
    repo = _init(tmp_path)
    compose = "tokens:\n  - {}\nimage: x\n"
    assert _config_hunk(repo, "docker-compose.yml", compose.format("b2xkMTIz" + "MQ=="), compose.format("bmV3MTIz" + "MQ==")) == [
        "@@ -1,3 +1,3 @@", " tokens: [REDACTED]", " image: x", ""]


@pytest.mark.parametrize("end", ["\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"])
@pytest.mark.parametrize("rows,left", [
    (["+tokens:", '+  password="x"@note: "V"', "+image: x"],
     ["+tokens: [REDACTED]", '+note: "[REDACTED:secret]"', "+image: x", ""]),
    (["   secrets:", '-    ghp_K_token="V"@- "V"', '+    ghp_K_token="V"@- "V"', " image: x"],
     ["   secrets: [REDACTED]", '-- "[REDACTED:secret]"', '+- "[REDACTED:secret]"', " image: x", ""]),
], ids=["a word", "a word at the end of a key"])
def test_a_piece_of_a_row_that_goes_with_the_key_above_still_marks_a_quoted_value_there(rows, left, end):
    rows = [row.replace("K", "aB3dE5gH7j" * 3).replace("V", "Zq4" * 14).replace("@", end) for row in rows]
    assert _diff_lines(gl.redact_diff(_hunk("docker-compose.yml", "", *rows))[0])[1:] == left


def test_a_word_in_a_row_that_goes_whole_marks_nothing_in_the_next_row():
    rows = ["+tokens:", '+  password="x"\f    y', '+note: "' + "Zq4" * 14 + '"']
    assert _diff_lines(gl.redact_diff(_hunk("docker-compose.yml", "", *rows))[0])[1:] == [
        "+tokens: [REDACTED]", rows[2], ""]


def test_a_word_in_a_row_that_loses_its_value_leaves_a_long_name_there():
    rows = ['+"a_secret_with_a_name_of_forty_characters": "token=abc"']
    assert _diff_lines(gl.redact_diff(_hunk("docker-compose.yml", "", *rows))[0])[1:] == [
        '+"a_secret_with_a_name_of_forty_characters": [REDACTED]', ""]


def test_a_key_named_value_in_an_ordinary_file_stays(tmp_path):
    repo = _init(tmp_path)
    before = 'keywords = ["a"]\npassword = "{}"\n'
    assert _config_hunk(repo, "pyproject.toml", before.format("x"), before.format("y")) == [
        "@@ -1,2 +1,2 @@", ' keywords = ["a"]', '-password = "x"', '+password = "y"', ""]


def test_an_env_pair_whose_name_line_did_not_change_loses_both_values(tmp_path):
    repo = _init(tmp_path)
    pair = "env:\n  - name: API_TOKEN\n    value: {}\n  - name: MODE\n    value: fast\n"
    assert _config_hunk(repo, "k8s/app.yaml", pair.format("old" + "pw"), pair.format("new" + "pw")) == [
        "@@ -1,5 +1,5 @@", " env:", "   - name: API_TOKEN", "-    value: [REDACTED]", "+    value: [REDACTED]",
        "   - name: MODE", "     value: fast", ""]


def test_a_value_line_whose_name_line_is_just_out_of_view_is_blanked(tmp_path):
    """A change three lines below it is enough: git shows three lines around a
    change, and the `name:` is the fourth. The next pair shows its name."""
    repo = _init(tmp_path)
    pod = ("spec:\n  env:\n  - name: API_TOKEN\n    value: " + PASSWORD +
           "\n  - name: MODE\n    value: fast\n  image: {}\n")
    assert _config_hunk(repo, "k8s/app.yaml", pod.format("a"), pod.format("b")) == [
        "@@ -4,4 +4,4 @@ spec:", "     value: [REDACTED]", "   - name: MODE", "     value: fast",
        "-  image: a", "+  image: b", ""]


def test_the_lines_under_a_blanked_block_go_whichever_side_the_key_is_on(tmp_path):
    """The unchanged line under the key is the value on the old side alone, so
    reading either side by itself would let it through."""
    repo = _init(tmp_path)
    assert _config_hunk(repo, "docker-compose.yml",
                        "password: |\n  plain-one\n  plain-two\nimage: x\n",
                        "about: |\n  plain-one\n  plain-three\nimage: x\n") == [
        "@@ -1,4 +1,4 @@", "-password: [REDACTED]", "+about: |", "+  plain-three", " image: x", ""]


@pytest.mark.parametrize("old,new", [("password", "about"), ("about", "password")])
@pytest.mark.parametrize("below", ["_token: ${X:-y}", "_token:\n    aGVsbG8" + "MQ==", "_token:\n    https://x/y"],
                         ids=["a default", "padded base64", "a url"])
def test_a_line_of_a_blanked_block_stays_gone_where_the_other_side_reads_it_as_a_key(tmp_path, below, old, new):
    repo = _init(tmp_path)
    block = f": |\n  {PASSWORD}{below}\nimage: x\n"
    rows = _config_hunk(repo, "docker-compose.yml", old + block, new + block)
    shown = {"password": "password: [REDACTED]", "about": "about: |"}
    assert rows[1:] == ["-" + shown[old], "+" + shown[new], " image: x", ""]


@pytest.mark.parametrize("rows", [
    ["-- name: DB_PASSWORD", "+- name: DB_HOST", f"   value: {PASSWORD}"],
    ["-kind: Secret", "+kind: ConfigMap", " data:", f"   a: {PASSWORD}"],
], ids=["a name above it", "a Secret"])
def test_a_line_blanked_in_the_old_version_stays_blanked_where_the_new_one_leaves_it(rows):
    text = gl.redact_diff(_hunk("docker-compose.yml", "", *rows))[0]
    assert PASSWORD not in text
    assert text.count("[REDACTED]") == 1


def test_the_missing_newline_note_does_not_end_a_blanked_block(tmp_path):
    repo = _init(tmp_path)
    assert _config_hunk(repo, "docker-compose.yml", "password: |\n    plain-one",
                        "password: |\n    plain-two\n    plain-three") == [
        "@@ -1,2 +1,3 @@", " password: [REDACTED]", "\\ No newline at end of file",
        "\\ No newline at end of file", ""]


SECRET = "apiVersion: v1\nkind: Secret\nmetadata:\n  name: s\ndata:\n"


def test_a_deleted_kubernetes_secret_loses_every_value(tmp_path):
    repo = _init(tmp_path)
    assert _config_hunk(repo, "k8s/s.yaml", SECRET + "  plain: aHVudGVy\n", None) == [
        "@@ -1,6 +0,0 @@", "-apiVersion: v1", "-kind: Secret", "-metadata:", "-  name: s", "-data:",
        "-  plain: [REDACTED]", ""]


@pytest.mark.parametrize("section", ["data", "stringData"])
def test_a_secret_whose_kind_line_is_out_of_view_loses_its_values(tmp_path, section):
    repo = _init(tmp_path)
    head = SECRET.replace("data", section) + "".join(f"  k{i}: v\n" for i in range(9))
    assert _config_hunk(repo, "k8s/s.yaml", head + "  plain: old\n", head + "  plain: new\n") == [
        f"@@ -12,4 +12,4 @@ {section}:", "   k6: [REDACTED]", "   k7: [REDACTED]", "   k8: [REDACTED]",
        "-  plain: [REDACTED]", "+  plain: [REDACTED]", ""]


def test_a_secret_whose_kind_line_is_below_the_hunk_loses_its_values(tmp_path):
    """A serializer that sorts keys writes `data:` first, so a change near the
    top shows `data:` in the hunk and `kind: Secret` nowhere."""
    repo = _init(tmp_path)
    tail = "".join(f"  k{i}: v\n" for i in range(9)) + "kind: Secret\n"
    assert _config_hunk(repo, "k8s/s.yaml", "data:\n  plain: old\n" + tail, "data:\n  plain: new\n" + tail) == [
        "@@ -1,5 +1,5 @@", " data:", "-  plain: [REDACTED]", "+  plain: [REDACTED]",
        "   k0: [REDACTED]", "   k1: [REDACTED]", "   k2: [REDACTED]", ""]


def test_a_config_map_that_shows_its_kind_keeps_its_values(tmp_path):
    repo = _init(tmp_path)
    cm = "kind: ConfigMap\ndata:\n  mode: {}\n"
    assert _config_hunk(repo, "k8s/c.yaml", cm.format("slow"), cm.format("fast")) == [
        "@@ -1,3 +1,3 @@", " kind: ConfigMap", " data:", "-  mode: slow", "+  mode: fast", ""]


def test_a_compose_volume_named_data_is_no_secret(tmp_path):
    repo = _init(tmp_path)
    compose = "volumes:\n  data:\n    driver: {}\n"
    assert _config_hunk(repo, "docker-compose.yml", compose.format("local"), compose.format("nfs")) == [
        "@@ -1,3 +1,3 @@", " volumes:", "   data:", "-    driver: local", "+    driver: nfs", ""]


def test_a_secret_in_a_combined_diff_loses_its_values_on_every_side(tmp_path):
    """git leaves the last character of the text after `@@@` out, so `data:`
    prints as `data`."""
    repo = _init(tmp_path)
    head = SECRET + "".join(f"  k{i}: v\n" for i in range(9))
    _merge(repo, "k8s/s.yaml", head + "  plain: base\n", *(head + f"  plain: {v}\n" for v in ("ours", "theirs", "both")))
    assert "@@@ data\n" in _raw(repo)
    assert _diff_lines(_show(repo))[1:] == [
        "    k6: [REDACTED]", "    k7: [REDACTED]", "    k8: [REDACTED]",
        "-   plain: [REDACTED]", " -  plain: [REDACTED]", "++  plain: [REDACTED]", ""]


def test_a_top_level_block_value_in_a_merge_is_blanked(tmp_path):
    """git leaves the `|` out, so the text after `@@@` ends in `:`."""
    repo = _init(tmp_path)
    head = "tlsKey: |\n" + "".join(f"  part{i}\n" for i in range(9))
    _merge(repo, "helm/values.yaml", head + "  base\n", *(head + f"  {v}\n" for v in ("ours", "theirs", "both")))
    assert "@@@ tlsKey: \n" in _raw(repo)
    assert len(_diff_lines(_raw(repo))) > 2 and _diff_lines(_show(repo))[1:] == [""]


@pytest.mark.parametrize("rows,left", [
    # The key's line came from the second parent, which alone has the old value.
    (["+ password: |", " -  old value"], ["+ password: [REDACTED]"]),
    # `mode:` is the first parent's alone, and the old value the second's.
    (["  password: |", "- mode: x", " -  old value"], ["  password: [REDACTED]", "- mode: x"]),
])
def test_each_line_of_a_merge_is_read_with_the_parents_that_have_it(rows, left):
    diff = "\n".join(["diff --cc fly.toml", "--- a/fly.toml", "+++ b/fly.toml", "@@@ -1,2 -1,2 +1,1 @@@", *rows, ""])
    assert _diff_lines(gl.redact_diff(diff)[0]) == ["@@@ -1,2 -1,2 +1,1 @@@", *left, ""]


def test_a_top_level_block_value_is_blanked_when_git_names_its_key_after_the_hunk_header(tmp_path):
    repo = _init(tmp_path)
    head = "tlsKey: |\n" + "".join(f"  part{i}\n" for i in range(9))
    assert _config_hunk(repo, "helm/values.yaml", head + "  old\n", head + "  new\n") == [
        "@@ -8,4 +8,4 @@ tlsKey: [REDACTED]", ""]


# In the texts of the tests below `@` and `%` stand for made-up values, and `*`
# for the marker (agent-projects-qdg3).
def _filled(text):
    return text.replace("@", PASSWORD).replace("%", "Zebra" + "Pw9").replace("*", "[REDACTED]")


def _filled_hunk(repo, before, after):
    """The rows of a changed compose file's one hunk, without its `@@` line."""
    return _config_hunk(repo, "docker-compose.yml", _filled(before), _filled(after))[1:-1]


@pytest.mark.parametrize("before,after,left", [
    ("tokens:\n- @\nimage: x\n", "tokens:\n- @\n- %\nimage: x\n", [" tokens: *", " image: x"]),
    ("tokens:\n- @\n- %\nimage: x\n", "tokens:\n- @\n- new%\nimage: x\n", [" tokens: *", " image: x"]),
    ("tokens:\n  - @\n  - %\nimage: x\n", "tokens:\n- @\n- %\nimage: x\n", [" tokens: *", " image: x"]),
    ("tokens: [@]\nimage: x\n", "tokens: [\n  @,\n  %\n]\nimage: x\n",
     ["-tokens: *", "+tokens: *", "+]", " image: x"]),
    ("tokens:\n  - @\nimage: x\n", "tokens: # a note\n  - @\nimage: x\n",
     ["-tokens: *", "+tokens: *", " image: x"]),
    ("- name: DB_PASSWORD\n  value: |\n    @\n- image: x\n", "- name: DB_PASSWORD\n  value: |\n    %\n- image: x\n",
     [" - name: DB_PASSWORD", "   value: *", " - image: x"]),
    ("- name: DB_PASSWORD\n  # 1\n  # 2\n  # 3\n  value: |\n    @\n- image: x\n",
     "- name: DB_PASSWORD\n  # 1\n  # 2\n  # 3\n  value: |\n    @\n    %\n- image: x\n",
     ["   # 3", "   value: *", " - image: x"]),
], ids=["an item added", "an item changed", "a list moved to the indent of its key", "one line made several",
        "a comment added to the key", "a block in a pair", "a block in a pair whose name is out of view"])
def test_the_lines_below_a_credential_key_go_from_a_hunk_old_and_new(tmp_path, before, after, left):
    assert _filled_hunk(_init(tmp_path), before, after) == [_filled(row) for row in left]


@pytest.mark.parametrize("key,item,tail", [
    ("tokens:", "- {}", "image: x"), ("tokens: [", "  {},", "]"), ("tokens: # a note", "  - {}", "image: x"),
])
def test_the_items_far_below_a_key_go_when_git_names_it_after_the_hunk_header(tmp_path, key, item, tail):
    head = f"{key}\n" + "".join(item.format(f"{PASSWORD}{i}") + "\n" for i in range(9))
    rows = _config_hunk(_init(tmp_path), "docker-compose.yml", f"{head}{tail}\n",
                        head + item.format("Zebra" + "Pw9") + f"\n{tail}\n")
    assert rows == ["@@ -8,4 +8,5 @@ tokens: [REDACTED]", f" {tail}", ""]


def test_the_name_below_a_value_that_a_hunk_opens_on_stays(tmp_path):
    text = "- name: MODE\n  value: fast\n- value: @\n  name: B\n  port: 1\n  size: {}\n"
    assert _filled_hunk(_init(tmp_path), text.format(1), text.format(2)) == [
        " - value: [REDACTED]", "   name: B", "   port: 1", "-  size: 1", "+  size: 2"]


def test_the_name_of_a_pair_still_counts_when_its_row_goes_with_a_value(tmp_path):
    """The hunk shows another pair first, so no `value:` is taken for one whose
    name is out of view."""
    text = "env:\n- name: MODE\n  value: fast\ntokens:\n- {}\n- name: API_TOKEN\nvalue: @\n"
    repo = _init(tmp_path)
    assert _filled_hunk(repo, text.format("a"), text.format("b")) == [
        " - name: MODE", "   value: fast", " tokens: [REDACTED]", " value: [REDACTED]"]
    assert gl.redact_diff(_raw(repo))[1].describe() == "2 config"


def test_the_name_of_a_pair_above_the_hunk_still_counts_below_a_list_with_a_value_line(tmp_path):
    text = ("env:\n- name: DB_PASSWORD\n  a: 1\n  b: 1\n  c: 1\n"
            "  tokens:\n  - {}\n  - value: x\n  value: @\n  image: x\n")
    assert _filled_hunk(_init(tmp_path), text.format("a"), text.format("b")) == [
        "   b: 1", "   c: 1", "   tokens: [REDACTED]", "   value: [REDACTED]", "   image: x"]


@pytest.mark.parametrize("old,new,below,left", [
    ("tokens:", "hosts:", "- @\n- %\nimage: x\n", ["-tokens: *", "+hosts:", " image: x"]),
    ("hosts:", "tokens:", "- @\n- %\nimage: x\n", ["-hosts:", "+tokens: *", " image: x"]),
    ("tokens: [", "hosts: [", "  @,\n  %\n]\n", ["-tokens: *", "+hosts: [", " ]"]),
    ("hosts: [", "tokens: [", "  @,\n  %\n]\n", ["-hosts: [", "+tokens: *", " ]"]),
    ("- name: DB_PASSWORD", "- name: PORT", "  value: |\n    @\n    %\n- image: x\n",
     ["-- name: DB_PASSWORD", "+- name: PORT", "   value: *"]),
    ("- name: PORT", "- name: DB_PASSWORD", "  value: |\n    @\n    %\n- image: x\n",
     ["-- name: PORT", "+- name: DB_PASSWORD", "   value: *"]),
], ids=["a list", "a list, the other way", "brackets", "brackets, the other way", "a pair", "a pair, the other way"])
def test_a_value_below_a_renamed_key_goes_where_either_version_calls_it_a_secret(tmp_path, old, new, below, left):
    assert _filled_hunk(_init(tmp_path), f"{old}\n{below}", f"{new}\n{below}") == [_filled(row) for row in left]


@pytest.mark.parametrize("kept,left", [
    ("tokens", [" -hosts:{}", " +tokens: [REDACTED]"]),
    ("hosts", ["- tokens: [REDACTED]", "+ hosts:{}"]),
])
@pytest.mark.parametrize("bracket,item,tail", [("", "- {}\n", ""), (" [", "  {},\n", "]\n")], ids=["a list", "brackets"])
def test_a_merge_loses_the_lines_below_a_key_that_only_one_parent_calls_a_secret(tmp_path, bracket, item, tail, kept, left):
    """The merge adds an item of its own, under the key it keeps."""
    repo = _init(tmp_path)
    both, added = item.format(PASSWORD), item.format("Zebra" + "Pw9") if kept == "tokens" else ""
    files = [f"{key}:{bracket}\n{both}{more}{tail}image: {image}\n" for key, more, image in (
        ("about", "", "a"), ("tokens", "", "b"), ("hosts", "", "c"), (kept, added, "d"))]
    _merge(repo, "docker-compose.yml", *files)
    raw = _diff_lines(_raw(repo))
    assert raw[0].startswith("@@@") and "  " + both.strip("\n") in raw and (not added or "++" + added.strip("\n") in raw)
    assert _diff_lines(_show(repo))[1:] == [
        *(row.format(bracket) for row in left), *["  ]"] * bool(tail), "- image: b", " -image: c", "++image: d", ""]


@pytest.mark.parametrize("end", ["\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"])
@pytest.mark.parametrize("rows,left", [
    (['+db_token:@- data: "V"', "+image: x"], ['+db_token:@- data: "[REDACTED:secret]"', "+image: x", ""]),
    (["+tokens: [@  V", "+]", "+image: x"], ["+tokens: [REDACTED]", "+]", "+image: x", ""]),
    (["+tokens:@- V", "+image: x"], ["+tokens: [REDACTED]", "+image: x", ""]),
], ids=["an entry", "brackets", "a list at the same indent"])
def test_a_value_past_an_unusual_line_end_goes_with_the_key_on_its_row(rows, left, end):
    rows = [row.replace("V", "Zq4" * 14).replace("@", end) for row in rows]
    left = [row.replace("@", end) for row in left]
    assert _diff_lines(gl.redact_diff(_hunk("docker-compose.yml", "", *rows))[0])[1:] == left


def test_nothing_carries_from_one_hunk_to_the_next(tmp_path):
    """The first hunk ends inside a blanked block. The second starts deeper
    than that block's key, in another entry, and git names no line for it."""
    repo = _init(tmp_path)
    entries = ("- mode: {0}\n  password: |\n    b1\n    b2\n    b3\n- big:\n"
               "    a1: v\n    a2: v\n    a3: v\n    a4: v\n    deep: {0}\n")
    assert _config_hunk(repo, "docker-compose.yml", entries.format("old"), entries.format("new")) == [
        "@@ -1,4 +1,4 @@", "-- mode: old", "+- mode: new", "   password: [REDACTED]",
        "@@ -8,4 +8,4 @@", "     a2: v", "     a3: v", "     a4: v", "-    deep: old", "+    deep: new", ""]


def test_a_config_line_split_by_a_form_feed_is_read_as_the_two_lines_it_is(tmp_path):
    """redact_config splits a file at every line break Python knows, so a diff
    of the same file must not hide the second half."""
    repo = _init(tmp_path)
    assert _config_hunk(repo, "docker-compose.yml", f"a: 1\x0cpassword: {PASSWORD}\n", None) == [
        "@@ -1 +0,0 @@", "-a: 1\x0cpassword: [REDACTED]", ""]


def test_a_secret_whose_data_line_has_a_comment_loses_its_values(tmp_path):
    repo = _init(tmp_path)
    head = SECRET.replace("data:", "data: # the values") + "".join(f"  k{i}: v\n" for i in range(9))
    blanked = ["    k6: [REDACTED]", "    k7: [REDACTED]", "    k8: [REDACTED]"]
    assert _config_hunk(repo, "k8s/s.yaml", head + "  plain: old\n", head + "  plain: new\n") == [
        "@@ -12,4 +12,4 @@ data: # the values", *[line[1:] for line in blanked],
        "-  plain: [REDACTED]", "+  plain: [REDACTED]", ""]
    merged = _init(tmp_path, "merged")
    _merge(merged, "k8s/s.yaml", head + "  plain: base\n",
           *(head + f"  plain: {v}\n" for v in ("ours", "theirs", "both")))
    assert "@@@ data: # the value\n" in _raw(merged)
    assert _diff_lines(_show(merged))[1:4] == blanked


def test_a_line_of_many_tiny_pieces_costs_no_time():
    diff = "diff --git a/fly.toml b/fly.toml\n--- a/fly.toml\n+++ b/fly.toml\n@@ -0,0 +1 @@\n+"
    started = time.perf_counter()
    gl.redact_diff(diff + "a\u2028" * 750_000 + "\n")
    assert time.perf_counter() - started < 10


def test_a_config_diff_counts_each_changed_line_once(tmp_path):
    """The unchanged lines are read once for each side."""
    repo = _init(tmp_path)
    same = "a_token: same\npassword: |\n  under\nmode: {}\napi_token: {}\n"
    _commit(repo, "one", {"docker-compose.yml": same.format("x", "x")})
    _commit(repo, "two", {"docker-compose.yml": same.format("y", KEY)})
    assert gl.redact_diff(_raw(repo))[1].describe() == "4 config"


def test_the_line_after_a_hunk_header_is_counted_only_where_it_is_shown():
    diff = ("diff --git a/fly.toml b/fly.toml\n--- a/fly.toml\n+++ b/fly.toml\n"
            "@@ -8,1 +8,1 @@ {}\n-a = 1\n+a = 2\n")
    shown, counts = gl.redact_diff(diff.format("password = x"))
    assert "@@ password = [REDACTED]\n" in shown and counts.describe() == "1 config"
    dropped, counts = gl.redact_diff(diff.format("password = " + "x" * 80))
    assert "@@\n" in dropped and not counts


@pytest.mark.parametrize("path", ["helm/my chart/d\u00e9.yaml", "helm/a b/values.yaml", "k8s/x.yaml"])
def test_a_config_path_is_recognized_however_git_writes_it(tmp_path, path):
    repo = _init(tmp_path)
    assert _config_hunk(repo, path, f"password: {PASSWORD}\n", None) == ["@@ -1 +0,0 @@", "-password: [REDACTED]", ""]


def test_a_carriage_return_in_a_subject_adds_no_files_and_hides_no_key(tmp_path):
    repo = _init(tmp_path)
    subject = "\r".join(["add it", BEGIN, *_key_body("a"), END, "done"])
    _commit(repo, "one", {"a.py": "1\n"})
    _commit(repo, subject, {"b.py": "1\n"})
    log = gl.git_log_commits(str(repo))
    for record in (log[0], gl.bulk_changes(str(repo), "A", 1)[0]):
        assert record["files"] == ["b.py"]
        assert record["subject"] == " ".join(["add it", BEGUN, BLANK, BLANK, BLANK, END, "done"])
    assert [c["files"] for c in log] == [["b.py"], ["a.py"]]


def test_a_message_with_crlf_line_ends_gives_a_plain_subject(tmp_path):
    repo = _init(tmp_path)
    _commit(repo, "one\r\n\r\nbody\r\n", {"a.py": "1\n"})
    assert [(c["subject"], c["files"]) for c in gl.git_log_commits(str(repo))] == [("one", ["a.py"])]


def test_a_carriage_return_in_a_commit_message_is_a_line_break(tmp_path):
    repo = _init(tmp_path)
    _commit(repo, f"one\n\nfirst\r{KEY}\rlast\n", {"a.py": "1\n"})
    assert f"\n    first\n{MARK}\nlast\n" in _show(repo)


# ---- git settings, of the target or of whoever runs crawl ----

def _read(repo):
    """All that git-history reads of a repository: the log, the bulk changes
    and every commit's diff."""
    log = gl.git_log_commits(str(repo))
    return log, gl.bulk_changes(str(repo), "A", 1), [_show(repo, c["hash"]) for c in log]


def _repo_to_read(tmp_path):
    repo = _init(tmp_path)
    rows = [f"  row {i}\n" for i in range(30)]
    _commit(repo, "one", {"a.py": "def f():\n" + "".join(rows), "d\u00e9/z.txt": "z\n"}, GIT_AUTHOR_NAME="Zo\u00e9")
    rows[9], rows[20] = "  new 9\n", "  new 20\n"
    head = _commit(repo, "caf\u00e9, a subject of some length\n\nwith a body\n",
                   {"a.py": "def f():\n" + "".join(rows), "d\u00e9/z.txt": "y\n", "b.txt": "b\n"})
    _git(repo, "notes", "add", "-m", "a note", head)
    return repo


@pytest.mark.parametrize("name,value", [
    ("core.quotePath", "true"), ("i18n.logOutputEncoding", "UTF-7"), ("i18n.logOutputEncoding", "UTF-16"),
    ("format.pretty", "email"), ("format.pretty", "%B"), ("format.pretty", "%<(12,trunc)%s"),
    ("diff.context", "0"), ("diff.context", "9"), ("diff.noprefix", "true"), ("diff.mnemonicPrefix", "true"),
    ("diff.srcPrefix", "x/"), ("diff.dstPrefix", "x/"), ("diff.orderFile", "no-such-file"),
    ("log.showRoot", "false"),
])
def test_a_git_setting_does_not_change_what_is_read(tmp_path, name, value):
    repo = _repo_to_read(tmp_path)
    before = _read(repo)
    assert len(before[0]) == 2 and "    a note\n" in before[2][0]
    _git(repo, "config", name, value)
    assert _read(repo) == before


@pytest.mark.parametrize("value", ["-u0", "--unified=0"])
def test_the_diff_options_variable_does_not_change_what_is_read(tmp_path, monkeypatch, value):
    repo = _repo_to_read(tmp_path)
    before = _read(repo)
    monkeypatch.setenv("GIT_DIFF_OPTS", value)
    assert _read(repo) == before


@pytest.mark.parametrize("value", ["log", "diff"])
def test_a_changed_submodule_is_shown_in_the_short_form(tmp_path, value):
    repo = _init(tmp_path)
    sub = _init(repo, "sub")
    first = _commit(sub, "s one", {"s.txt": "1\n"})
    _commit(repo, "one")
    second = _commit(sub, "s two", {"s.txt": "2\n"})
    _commit(repo, "two")
    _git(repo, "config", "diff.submodule", value)
    assert _diff_lines(_show(repo)) == [
        "@@ -1 +1 @@", f"-Subproject commit {first}", f"+Subproject commit {second}", ""]


# ---- private keys, whose body is on many lines ----

BEGIN, END = "-----BEGIN " + "PRIVATE KEY-----", "-----END " + "PRIVATE KEY-----"
BLANK = "[REDACTED:private-key]"
BEGUN = "-----BEGIN " + BLANK


def _key_body(letter):
    """Three lines of base64 like a key's, the last one short; no real key."""
    return [f"MIIE{letter * 60}", f"{letter * 64}", f"{letter * 18}=="]


def _file(*lines):
    return "\n".join(lines) + "\n"


def test_a_deleted_private_key_loses_its_whole_body(tmp_path):
    repo = _init(tmp_path)
    _commit(repo, "one", {"a.py": _file(BEGIN, *_key_body("a"), END, "go()")})
    _commit(repo, "two", removes=["a.py"])
    assert _diff_lines(_show(repo)) == [
        "@@ -1,6 +0,0 @@", f"-{BEGUN}", *[f"-{BLANK}"] * 3, f"-{END}", "-go()", ""]
    assert gl.redact_diff(_raw(repo))[1].describe() == "1 private-key"


def test_a_replaced_private_key_loses_both_bodies(tmp_path):
    """The old key's short last line ends it, and the new one follows under a
    BEGIN line they share, so each side is read by itself."""
    repo = _init(tmp_path)
    _commit(repo, "one", {"a.py": _file(BEGIN, *_key_body("a"), END)})
    _commit(repo, "two", {"a.py": _file(BEGIN, *_key_body("b"), END)})
    assert _diff_lines(_show(repo)) == [
        "@@ -1,5 +1,5 @@", f" {BEGUN}", *[f"-{BLANK}"] * 3, *[f"+{BLANK}"] * 3, f" {END}", ""]


def test_a_private_key_in_a_combined_diff_loses_its_body_on_every_side(tmp_path):
    repo = _init(tmp_path)
    _merge(repo, "a.py", *(_file(BEGIN, *_key_body(c), END) for c in "abcd"))
    lines = _diff_lines(_show(repo))
    assert lines[1:] == [f"  {BEGUN}", *[f"- {BLANK}"] * 3, *[f" -{BLANK}"] * 3, *[f"++{BLANK}"] * 3, f"  {END}", ""]


def test_the_end_of_a_private_key_above_a_change_is_blanked(tmp_path):
    """The hunk shows the end of the key and not its BEGIN line."""
    repo = _init(tmp_path)
    key = _file('K = """', BEGIN, *_key_body("a"), END + '"""')
    _commit(repo, "one", {"a.py": key + "x = 1\n"})
    _commit(repo, "two", {"a.py": key + "x = 2\n"})
    assert "a" * 18 in _raw(repo)
    diff = _show(repo)
    assert "a" * 18 not in diff and "+x = 2" in diff
    assert gl.redact_diff(_raw(repo))[1].describe() == "1 private-key"


def test_a_line_of_a_private_key_that_git_copies_after_the_hunk_header_is_dropped(tmp_path):
    repo = _init(tmp_path)
    before, after = _changed_far_below(_key_body("a")[1])
    _commit(repo, "one", {"a.py": _file(BEGIN, _key_body("a")[0]) + before})
    _commit(repo, "two", {"a.py": _file(BEGIN, _key_body("a")[0]) + after})
    assert "@@ " + "a" * 64 in _raw(repo)
    assert "a" * 18 not in _show(repo)


@pytest.mark.parametrize("line,stays", [("k" * 40, False), ("k" * 39, True), ("call(" + "k" * 40 + ")", True)])
def test_only_a_full_line_of_a_private_key_is_dropped_after_the_hunk_header(line, stays):
    diff = f"diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -8,1 +8,1 @@ {line}\n-a\n+b\n"
    assert (f"@@ {line}\n" in gl.redact_diff(diff)[0]) is stays


@pytest.mark.parametrize("rows,stays", [
    ([f" {END}", " x"], False), ([f"-{END}", " x"], False), ([" x", f" {END}"], True), ([], True),
])
def test_the_last_line_of_a_private_key_after_the_hunk_header_is_dropped(rows, stays):
    assert ("@@ abc==\n" in gl.redact_diff(_hunk("a.py", "abc==", *rows))[0]) is stays


def test_the_end_of_a_private_key_in_a_secret_is_blanked_and_counted_once():
    """Its last line reads as a key and a value, `abc` = `=`."""
    diff, counts = gl.redact_diff(_hunk("k8s/s.yaml", "stringData:", *(f"     {b}" for b in _key_body("a")[:2]),
                                        "     abc==", f"     {END}", "-  other: v", "+  other: w"))
    assert _diff_lines(diff) == ["@@ -8,9 +8,9 @@ stringData:", *[f"     {BLANK}"] * 3, f"     {END}",
                                 "-  other: [REDACTED]", "+  other: [REDACTED]", ""]
    assert counts.describe() == "1 private-key, 2 config"


@pytest.mark.parametrize("rows", [
    [f'+TLS_KEY: "{BEGIN} {" ".join(_key_body("a"))} {END}"'],
    [f'+TLS_KEY: "{BEGIN}', *[f"+  {'a' * 32}"] * 5, "+  aa==", f'+  {END}"'],
], ids=["folded", "32 wide"])
def test_a_private_key_in_a_config_diff_that_begins_beside_a_key_name_is_blanked_and_counted_once(rows):
    diff, counts = gl.redact_diff(_hunk("k8s/s.yaml", "", *rows))
    assert "aa" not in diff and "+TLS_KEY: [REDACTED]\n" in diff
    assert counts.describe() == "1 config"


def test_a_private_key_in_a_config_diff_that_goes_as_the_value_of_a_key_above_it_is_counted_as_that():
    diff, counts = gl.redact_diff(_hunk("k8s/s.yaml", "", "+tls_key: |", *(f"+  {b}" for b in _key_body("a")),
                                        f"+  {END}", "+mode: x"))
    assert _diff_lines(diff)[1:] == ["+tls_key: [REDACTED]", "+mode: x", ""]
    assert counts.describe() == "1 config"


def test_a_diff_that_already_holds_the_marker_of_a_private_key_counts_nothing():
    text = _hunk("a.py", "", f"+{BLANK}", f"+{END}")
    diff, counts = gl.redact_diff(text)
    assert diff == text and not counts


def test_a_begin_line_that_git_copies_after_the_hunk_header_still_starts_a_key(tmp_path):
    """A key indented under its BEGIN line, changed in the middle."""
    repo = _init(tmp_path)
    body = [f"  {c * 64}" for c in "abcdefgh"]
    _commit(repo, "one", {"a.py": _file(f'K = "{BEGIN}', *body, "  old", '"')})
    _commit(repo, "two", {"a.py": _file(f'K = "{BEGIN}', *body, "  new", '"')})
    assert "f" * 64 in _raw(repo) and f'@@ K = "{BEGIN}' in _raw(repo)
    diff = _show(repo)
    assert not [c for c in "fgh" if c * 20 in diff]


def test_a_private_key_in_a_commit_message_loses_its_body(tmp_path):
    repo = _init(tmp_path)
    _commit(repo, _file("add the key", "", BEGIN, *_key_body("a"), END), {"a.py": "1\n"})
    diff = _show(repo)
    assert "a" * 18 not in diff
    assert _file(f"    {BEGUN}", *[f"    {BLANK}"] * 3, f"    {END}") in diff


@pytest.mark.parametrize("before", ["", "a line so long that git may have cut it, " * 2])
def test_a_key_whose_begin_line_is_after_the_hunk_header_is_counted_once(before):
    diff, counts = gl.redact_diff(_hunk("a.py", f'K = "{before}{BEGIN}', *(f" {b}" for b in _key_body("a")), "+b"))
    assert "a" * 18 not in diff and (BEGUN in diff) is (before == "")
    assert counts.describe() == "1 private-key"


def test_a_key_across_the_two_sides_of_a_hunk_goes_however_short_its_lines():
    diff, _ = gl.redact_diff(_hunk("a.py", "", f"-{BEGIN}", *[f" {'a' * 32}"] * 3, f"+{END}"))
    assert _diff_lines(diff)[1:] == [f"-{BEGUN}", *[f" {BLANK}"] * 3, f"+{END}", ""]


def test_a_replaced_key_with_no_end_line_in_view_loses_both_bodies():
    diff, _ = gl.redact_diff(_hunk("a.py", "", f" {BEGIN}", *(f"-{b}" for b in _key_body("a")), *(f"+{b}" for b in _key_body("b"))))
    assert _diff_lines(diff)[1:] == [f" {BEGUN}", *[f"-{BLANK}"] * 3, *[f"+{BLANK}"] * 3, ""]


def test_a_row_whose_last_piece_goes_with_the_value_above_it_stays_a_row():
    diff, _ = gl.redact_diff(_hunk("k8s/s.yaml", "", f"+password: |\u2028  {PASSWORD}", "-mode: a", "+mode: b"))
    assert _diff_lines(diff)[1:] == ["+password: [REDACTED]", "-mode: a", "+mode: b", ""]


# ---- no pass hides anything from another ----

DIGESTS = ["sha384-" + "a" * 64, "sha384-" + "b" * 64]
PLAIN = "hunter-2" + "-x"   # in pieces no pass takes for part of a key
BETWEEN = {
    "settings": ("next.config.js", [f'  head: "{BEGIN}",', f'  databasePassword: "{PLAIN}",',
                                    *(f'  integrity: "{d}",' for d in DIGESTS), f'  tail: "{END}",']),
    "a Secret": ("k8s/s.yaml", [f"# {BEGIN}", "kind: Secret", "metadata:", "  annotations:",
                                *(f"    checksum: {d}" for d in DIGESTS), f"# {END}", "stringData:", f"  user: {PLAIN}"]),
    "a bad merge": ("k8s/s.yaml", ["kind: Secret", "stringData:", "  a.key: |", f"    {BEGIN}",
                                   *[f"    {'a' * 64}"] * 3, f"  databasePassword: {PLAIN}", "  b.key: |",
                                   *[f"    {'b' * 64}"] * 3, f"    {END}"]),
    "a URL": ("k8s/s.yaml", [f"# {BEGIN}", f"url: db://productionServiceAccount:{PLAIN}@h/x", "a" * 64, "b" * 64, f"# {END}"]),
}


@pytest.mark.parametrize("path,lines", BETWEEN.values(), ids=BETWEEN)
def test_a_password_between_the_two_lines_that_name_a_key_goes(path, lines):
    assert PLAIN not in redact_for_path(path, _file(*lines))[0]
    assert PLAIN not in gl.redact_diff(_hunk(path, "", *(f"+{line}" for line in lines)))[0]


def test_a_password_that_git_copies_after_the_hunk_header_goes_above_a_begin_line():
    diff, counts = gl.redact_diff(_hunk("k8s/s.yaml", f"password: {PLAIN}", f"+# {BEGIN}", "+mode: b"))
    assert "@@ password: [REDACTED]\n" in diff and counts.describe() == "1 private-key, 1 config"


def test_a_begin_line_that_goes_as_part_of_a_value_leaves_the_one_above_it_with_the_end_line():
    diff, _ = gl.redact_diff(_hunk("k8s/s.yaml", "stringData:", f"   # {BEGIN}", "   # see below", *[f"   # {'a' * 64}"] * 2,
                                   "   tls.crt: |", f"     {BEGIN}", f"   # {END}"))
    assert "a" * 16 not in diff


def _damaged_file(r):
    """The lines of a config file with BEGIN and END lines in random places, and
    the credentials and the full lines of keys that are in it."""
    def text(size, letters="abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"):
        return "".join(r.choice(letters) for _ in range(size))

    def secret(*sizes, between="-"):
        planted.append(between.join(text(size) for size in sizes))
        return planted[-1]

    def key():
        keys.extend(text(64) for _ in range(3))
        return [*keys[-3:], text(r.randint(4, 40)) + "="]

    planted, keys = [], []
    name = lambda: r.choice(["databasePassword", "password", "sessionSigningSecretKey", "tokens"])
    kinds = [
        lambda: [f"  {name()}: {secret(4, 4)}"], lambda: [f'{name()} = "{secret(24)}",'],
        lambda: [f"  - name: {name()}", f"    value: {secret(9)}"], lambda: [f"  {name()}: |", f"    {secret(9)}"],
        lambda: [f"  url: db://{r.choice(['app', 'productionServiceAccount'])}:{secret(4, 4)}@h/x"],
        lambda: [f"  t: eyJ{secret(20, 30, 25, between='.')}"],
        lambda: ["---", r.choice(["kind: Secret", "type: Opaque"]), "kind: Secret", "stringData:", f"  user: {secret(9)}"],
        lambda: [f"  checksum: sha384-{text(64)}"] * 2, lambda: ["replicas: 2"], lambda: [""], key, key,
        *[lambda: [r.choice(["", "# ", "  ", 'head: "', "tls_key: ", "  tls.crt: |\n    "]) + r.choice([BEGIN, END])]] * 6,
    ]
    lines = _file(*(line for _ in range(r.randint(4, 9)) for line in r.choice(kinds)())).split("\n")[:-1]
    return lines, planted, keys


def test_whatever_one_pass_blanks_goes_whatever_the_others_blank():
    """In damaged files, where BEGIN and END lines pair up around anything. A
    text that names no key shows what goes without the pass for private keys."""
    r = random.Random(20261224)

    def pieces(secrets):
        return {s[i:i + 6] for s in secrets for i in range(len(s) - 5)}

    for _ in range(400):
        lines, planted, keys = _damaged_file(r)
        text = _file(*lines)
        diff = _hunk("k8s/s.yaml", r.choice(["", "stringData:"]), *(r.choice(" +-") + line for line in lines))
        for redact, whole in ((redact_config_and_secrets, text), (redact_secrets, text), (gl.redact_diff, diff)):
            out, without_keys = redact(whole)[0], redact(whole.replace("PRIVATE KEY-----", ""))[0]
            assert not [p for p in pieces(planted) if p in out and p not in without_keys], whole
            if whole is text:
                assert not [k for k in keys if k in out and k not in blank_key_bodies(text)], whole


# ---- the count ----

def _counted_repo(tmp_path):
    """26 places. The log holds an author and a subject for each of the two
    commits (4). Each diff holds the same two again and nine files' lines (11
    and 11). Both commits are landmarks of the one era, in more than one slot,
    and the second is a grave as well."""
    repo = _init(tmp_path)
    files = {f"feat/f{i}.py": f"K = {KEY}\n" for i in range(9)}
    _commit(repo, f"add {KEY}", files, GIT_AUTHOR_NAME=f"Al {KEY}")
    _commit(repo, f"drop {KEY}", removes=list(files), GIT_AUTHOR_NAME=f"Al {KEY}")
    return repo


def _redacted_lines(out):
    return [line for line in out.splitlines() if "Redacted" in line]


def test_a_run_prints_how_many_places_were_blanked_once_for_each(monkeypatch, tmp_path, capsys):
    _run(monkeypatch, tmp_path, _counted_repo(tmp_path))
    assert _redacted_lines(capsys.readouterr().out) == [
        "  Redacted 26 secrets (26 aws-key) before sending to the LLM."]


def test_the_count_is_the_same_when_a_node_retries(monkeypatch, tmp_path, capsys):
    """Each retry reads its diffs again. json_call is the profile's only way to
    the model, so a failure there is one ProfileEras retries whole."""
    real, failed = n.json_call, []

    def profile_fails_once(prompt, normalize):
        if "cast" in prompt and "profile" not in failed:
            failed.append("profile")
            raise RuntimeError("try again")
        return real(prompt, normalize)

    def grave_fails_once(prompt):
        if "grave" not in failed:
            failed.append("grave")
            raise RuntimeError("try again")
        return "an entry"

    monkeypatch.setattr(n, "json_call", profile_fails_once)
    _run(monkeypatch, tmp_path, _counted_repo(tmp_path), graveyard=grave_fails_once)
    assert failed == ["profile", "grave"]
    assert _redacted_lines(capsys.readouterr().out) == [
        "  Redacted 26 secrets (26 aws-key) before sending to the LLM."]


def test_a_run_that_blanked_nothing_prints_no_count(monkeypatch, tmp_path, capsys):
    repo = _init(tmp_path)
    _commit(repo, "one", {"a.py": "x = 1\n"})
    _run(monkeypatch, tmp_path, repo)
    assert _redacted_lines(capsys.readouterr().out) == []


def test_fetching_the_history_adds_to_the_runs_count_and_leaves_no_other_key(tmp_path, capsys):
    repo = _init(tmp_path)
    _commit(repo, KEY, {"a.py": "1\n"})
    shared = git_history.init_shared(argparse.Namespace(repo_path=str(repo)))
    counts = shared["redactions"]
    counts.bump("jwt")
    before = set(shared)
    n.FetchHistory().run(shared)
    capsys.readouterr()
    assert shared["redactions"] is counts and counts.describe() == "1 aws-key, 1 jwt"
    assert set(shared) - before == {"commits", "commits_asc", "bulk_adds", "bulk_dels", "shallow", "partial"}
