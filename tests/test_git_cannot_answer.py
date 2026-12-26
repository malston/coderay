"""A checkout whose ignored files git cannot list (agent-projects-rc1j).

crawl then stops before the first model call and says why and what to do, and
the estimate prints the same as a note, with no price. Every failure here is a
real one, made with the git on this machine. The tests run the real command with
a faked model."""
import ast
import os
import pty
import re
import shlex
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from crawl import cli
from crawl.analyses.interfaces import nodes, routes_find
from test_credentials_in_prompts import FakeModel, Repo, crawl_with_fake_model, leave_this_machine_out
from test_git_ignored import BODY, NAME, NEIGHBOR, READS_FILES, SRC, area, checkout

files = sys.modules["crawl.core.files"]

WITHOUT_GIT = ("To crawl without git, use a copy without the .git. "
               "The files that git ignores are then read too.")


@pytest.fixture
def command(tmp_path, monkeypatch, capsys):
    """The real command: `run` gives every prompt it sent, as one lower-case
    text, `stops` the message of a run that sent none, and `estimate` the report."""
    leave_this_machine_out(tmp_path, monkeypatch)
    sent, answer = [], FakeModel.__call__
    monkeypatch.setattr(FakeModel, "__call__", lambda self, prompt: sent.append(prompt) or answer(self, prompt))

    def run(analysis, path, args=(), **answers):
        crawl_with_fake_model(analysis, path, tmp_path / "out", monkeypatch, args, **answers)
        return "\n".join(sent).lower()

    def stops(analysis, path, args=()):
        with pytest.raises(SystemExit) as stop:
            run(analysis, path, args)
        assert sent == [], "a prompt was sent before the run stopped"
        assert_none_of_gits_text(capsys.readouterr())
        assert_no_command_runs_a_program_of_the_target(str(stop.value))
        return str(stop.value)

    def estimate(analysis, path, args=()):
        capsys.readouterr()
        monkeypatch.setattr(sys, "argv", ["crawl", "estimate-token-usage", analysis, str(path), *args])
        cli.main()
        printed = capsys.readouterr()
        assert_none_of_gits_text(printed)
        return printed.out
    return SimpleNamespace(run=run, stops=stops, estimate=estimate)


def assert_none_of_gits_text(printed):
    for said in ("fatal:", "error:", "dubious", "index file"):
        assert said not in printed.out + printed.err


def commands(message):
    return [line.strip() for line in message.splitlines() if line.startswith("    ")]


# What keeps a git command from running a program that the config of the
# repository names: its pager, its core.fsmonitor and the program of a remote.
GUARDS = "GIT_NO_LAZY_FETCH=1 git --no-pager -c core.fsmonitor= -C "


def assert_no_command_runs_a_program_of_the_target(message):
    for line in commands(message):
        line = re.sub(r"^env (-u GIT_\w+ )+", "", line)
        assert line.startswith((GUARDS, "git config --global --add safe.directory ")), line


def at(folder):
    """The Repo of a folder that is there already."""
    repo = Repo.__new__(Repo)
    repo.path = folder
    return repo


def one_line(text):
    return " ".join(text.split())


def assert_the_estimate_says(report, analysis, path, message):
    """The report is the note and nothing else, so it holds no price, and a
    command in the message stands set in between two empty lines, to copy."""
    assert one_line(report) == one_line(f"{analysis}: {path} NOTE: A real run stops here: {message}")
    assert "\n\n\n" not in report
    for line in commands(message):
        assert f"\n\n{' ' * 12}{line}\n\n" in report


# ---- ways for git to fail, and what crawl says

def not_installed(folder, tmp_path, monkeypatch):
    (tmp_path / "empty").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))


def cannot_be_started(folder, tmp_path, monkeypatch):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "git").write_text("no program\n")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))


def another_owner(folder, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")


def damaged_index(folder, tmp_path, monkeypatch):
    (folder / ".git" / "index").write_bytes(b"garbage")


def too_slow(folder, tmp_path, monkeypatch):
    """A git that sleeps when it lists files in `folder`, and answers else."""
    (tmp_path / "bin").mkdir()
    script = tmp_path / "bin" / "git"
    script.write_text(f"#!/bin/sh\ncase \"$*\" in *' -C {folder} '*ls-files*) exec sleep 30;; esac\n"
                      f"exec {shlex.quote(shutil.which('git'))} \"$@\"\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(files, "GIT_IGNORE_TIMEOUT", 1)


def cannot_tell(folder, why):
    return f"crawl cannot tell which files git ignores in {folder}: {why}"


ANOTHER_OWNER = ("another user owns the folder, so git refuses to read it. Trusting the folder also lets settings "
                 "in its .git run programs.")
NO_COMMAND = ("The path holds a character that would make a command given here act on another folder, so rename that "
              "part of it and run crawl again.")


def shows_why(folder, asked=None):
    """The command asks in the folder that crawl asked in, which can be below `folder`."""
    return cannot_tell(folder, "git cannot read the repository there. This shows why:\n\n"
                               f"    {GUARDS}{asked or folder} ls-files --others --ignored --exclude-standard "
                               f"--directory\n\n{WITHOUT_GIT}")


def not_one_git_can_use(folder):
    return cannot_tell(folder, f"the .git there is not one that git can use. {WITHOUT_GIT}")


def a_bare_one(folder):
    return cannot_tell(folder, "git has the repository there as a bare one, which has no files of its own. If it has "
                               f"worktrees, run crawl on one of them. {WITHOUT_GIT}")


def not_there(folder):
    return cannot_tell(folder, "its .git points to a repository that is not there, as in a linked worktree or a "
                               "submodule without its main checkout. Run crawl where the main checkout is too, or "
                               f"mount both at the same paths. {WITHOUT_GIT}")


SAYS = {
    not_installed: lambda folder: cannot_tell(folder, f"git is not installed. Install git. {WITHOUT_GIT}"),
    cannot_be_started: lambda folder: cannot_tell(
        folder, f"git cannot be started. Check the git on your PATH. {WITHOUT_GIT}"),
    another_owner: lambda folder: cannot_tell(
        folder, f"{ANOTHER_OWNER} If you trust it, run this as the user who runs crawl:\n\n"
                f"    git config --global --add safe.directory {folder}\n\n{WITHOUT_GIT}"),
    damaged_index: shows_why,
    too_slow: lambda folder: cannot_tell(
        folder, "git took longer than 1 seconds. Try again, since a second time is often faster, "
                "or crawl a folder inside it."),
}


def the_target(tmp_path):
    repo = checkout(tmp_path / "repo", "private/\n", area("app", NEIGHBOR))
    repo.write(area(f"private/{NAME}", BODY))
    return repo.path, repo.path


def _with_a_clone(repo):
    repo.write({"libs/a.txt": "x\n"})
    clone = checkout(repo.path / "libs" / "sub", "private/\n", area("app", NEIGHBOR))
    clone.write(area(f"private/{NAME}", BODY))
    return repo.path, clone.path


def a_clone_in_a_checkout(tmp_path):
    return _with_a_clone(checkout(tmp_path / "repo", "nothing\n", {"a.txt": "x\n"}))


def a_clone_in_a_plain_folder(tmp_path):
    """Where git fails for every folder, the clone is the first checkout it is asked about."""
    return _with_a_clone(Repo(tmp_path / "repo"))


@pytest.mark.parametrize("broken, place", [
    *((broken, the_target) for broken in (not_installed, another_owner, damaged_index, too_slow)),
    *((broken, a_clone_in_a_plain_folder) for broken in (not_installed, another_owner)),
    *((broken, a_clone_in_a_checkout) for broken in (damaged_index, too_slow))])
@pytest.mark.parametrize("analysis", READS_FILES)
def test_a_run_stops_before_the_first_model_call_and_the_estimate_says_so(
        command, tmp_path, monkeypatch, analysis, broken, place):
    path, folder = place(tmp_path)
    broken(folder, tmp_path, monkeypatch)
    message = SAYS[broken](folder)
    assert command.stops(analysis, path) == message
    assert_the_estimate_says(command.estimate(analysis, path), analysis, path, message)


def test_git_that_cannot_be_started(command, tmp_path, monkeypatch):
    path, folder = the_target(tmp_path)
    cannot_be_started(folder, tmp_path, monkeypatch)
    message = SAYS[cannot_be_started](folder)
    assert command.stops("rules", path) == message
    assert_the_estimate_says(command.estimate("rules", path), "rules", path, message)


def a_worktree(tmp_path):
    repo = checkout(tmp_path / "zqmain", "private/\n", area("app", NEIGHBOR))
    repo.git("worktree", "add", "-q", str(tmp_path / "tree"))
    return repo, tmp_path / "tree"


def a_submodule(tmp_path):
    inner = checkout(tmp_path / "inner", "private/\n", area("app", NEIGHBOR))
    repo = checkout(tmp_path / "repo", "nothing\n", {"a.txt": "x\n"})
    repo.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(inner.path), "libs/sub")
    return repo.path, repo.path / "libs" / "sub"


def test_a_worktree_whose_main_checkout_is_gone(command, tmp_path):
    repo, tree = a_worktree(tmp_path)
    repo.path.rename(tmp_path / "moved")
    assert command.stops("rules", tree) == not_there(tree)
    report = command.estimate("rules", tree)
    assert_the_estimate_says(report, "rules", tree, not_there(tree))
    assert "zqmain" not in report, "the path in the .git file is the target's text"


@pytest.mark.parametrize("target_is", ["the submodule", "the checkout around it"])
def test_a_submodule_whose_repository_is_gone(command, tmp_path, target_is):
    around, folder = a_submodule(tmp_path)
    shutil.rmtree(around / ".git" / "modules")
    path = folder if target_is == "the submodule" else around
    assert command.stops("rules", path) == not_there(folder)


def test_a_git_link_that_leads_nowhere(command, tmp_path):
    path, folder = the_target(tmp_path)
    (path / ".git").rename(tmp_path / "moved")
    (path / ".git").symlink_to(tmp_path / "zqgone")
    assert command.stops("rules", path) == not_there(folder)


def test_git_dir_is_set_and_there_is_no_checkout(command, tmp_path, monkeypatch):
    elsewhere, _ = the_target(tmp_path)
    folder = Repo(tmp_path / "plain")
    folder.write(area("app", NEIGHBOR))
    monkeypatch.setenv("GIT_DIR", str(elsewhere / ".git"))
    message = (f"GIT_DIR is set in the environment, and crawl does not use it. There is no .git in {folder.path} "
               "or in a folder above it. Unset GIT_DIR, or run crawl on a checkout with a .git.")
    assert command.stops("rules", folder.path) == message
    assert_the_estimate_says(command.estimate("rules", folder.path), "rules", folder.path, message)


def test_git_dir_stops_nothing_where_it_is_empty(command, tmp_path, monkeypatch):
    path, _ = the_target(tmp_path)
    shutil.rmtree(path / ".git")
    monkeypatch.setenv("GIT_DIR", "")
    assert NEIGHBOR in command.run("rules", path)


@pytest.mark.parametrize("names", ["the checkout", "another one"])
@pytest.mark.parametrize("target", [".", "app"])
def test_git_dir_stops_nothing_where_the_target_is_a_checkout_and_its_own_rules_hold(
        command, tmp_path, monkeypatch, target, names):
    path, folder = the_target(tmp_path)
    at(path).write(area(f"app/private/{NAME}", BODY))
    other = checkout(tmp_path / "other", "nothing\n", {"a.txt": "x\n"})
    monkeypatch.setenv("GIT_DIR", str((folder if names == "the checkout" else other.path) / ".git"))
    assert_goes_on(command, "rules", path / target, without=[BODY])


def test_a_target_below_the_top_of_a_checkout_names_the_folder_with_the_git(command, tmp_path, monkeypatch):
    path, folder = the_target(tmp_path)
    another_owner(folder, tmp_path, monkeypatch)
    assert command.stops("rules", path / "app") == SAYS[another_owner](folder)


def test_a_repository_that_is_too_new_for_this_git(command, tmp_path):
    path, folder = the_target(tmp_path)
    for key, value in (("core.repositoryformatversion", "1"), ("extensions.madeup", "1")):
        subprocess.run(["git", "-C", str(path), "config", key, value], check=True)
    assert command.stops("rules", path) == shows_why(folder)


@pytest.mark.parametrize("place", [the_target, a_clone_in_a_checkout])
def test_a_credential_that_git_quotes_from_the_config_is_not_printed(command, tmp_path, place):
    path, folder = place(tmp_path)
    (folder / ".git" / "config").write_text("[core]\n\trepositoryformatversion = zqcredential\n")
    said = subprocess.run(["git", "-C", str(folder), "status"], capture_output=True, text=True)
    assert "zqcredential" in said.stderr, "git no longer quotes the value, so this test shows nothing"
    message = command.stops("rules", path)
    assert message == shows_why(folder)
    assert_the_estimate_says(command.estimate("rules", path), "rules", path, message)


@pytest.mark.parametrize("broken", [damaged_index, another_owner])
@pytest.mark.parametrize("name", ["with space", "it's; touch zq", "$(id)*b"])
def test_a_folder_name_is_quoted_in_a_command(command, tmp_path, monkeypatch, name, broken):
    repo = checkout(tmp_path / name, "nothing\n", area("app", NEIGHBOR))
    broken(repo.path, tmp_path, monkeypatch)
    [line] = commands(command.stops("rules", repo.path))
    assert str(repo.path) in shlex.split(line)
    assert line in [printed.strip() for printed in command.estimate("rules", repo.path).splitlines()]


@pytest.mark.parametrize("broken, why", [(damaged_index, "git cannot read the repository there."),
                                         (another_owner, ANOTHER_OWNER)])
@pytest.mark.parametrize("name", ["a\nb", "two  spaces", "lib\u200b", "lib\u00a0b", "end ", "\u202elib"])
def test_a_folder_whose_name_is_not_shown_as_it_is_gets_no_command(
        command, tmp_path, monkeypatch, name, broken, why):
    """The name that is shown can be that of another folder."""
    repo = checkout(tmp_path / name, "nothing\n", area("app", NEIGHBOR))
    broken(repo.path, tmp_path, monkeypatch)
    message = command.stops("rules", repo.path)
    assert commands(message) == []
    shown = one_line(str(repo.path).replace("\u200b", "").replace("\u202e", ""))
    assert message == cannot_tell(shown, f"{why} {NO_COMMAND} {WITHOUT_GIT}")


def test_a_target_below_the_top_whose_name_is_not_shown_as_it_is_gets_no_command(command, tmp_path, monkeypatch):
    """The message names the top of the checkout, so it says which path is meant."""
    path, folder = the_target(tmp_path)
    at(path).write(area("lib\u200b", NEIGHBOR))
    damaged_index(folder, tmp_path, monkeypatch)
    assert command.stops("rules", path / "lib\u200b") == cannot_tell(
        folder, "git cannot read the repository there. "
                f"{NO_COMMAND.replace('The path', f'The path {folder}/lib')} {WITHOUT_GIT}")


def test_a_target_whose_name_is_shown_as_it_is_gets_a_command_below_a_top_whose_name_is_not(
        command, tmp_path, monkeypatch):
    """The command names the target alone."""
    repo = checkout(tmp_path / "end ", "nothing\n", area("app", NEIGHBOR))
    damaged_index(repo.path, tmp_path, monkeypatch)
    [line] = commands(command.stops("rules", repo.path / "app"))
    assert str(repo.path / "app") in shlex.split(line)


def test_a_folder_named_like_a_pattern_is_not_named_as_a_safe_directory(command, tmp_path, monkeypatch):
    """git takes /* at the end of a safe.directory for all the folders there."""
    repo = checkout(tmp_path / "*", "nothing\n", area("app", NEIGHBOR))
    (repo.path / ".git" / "index").rename(tmp_path / "index")
    damaged_index(repo.path, tmp_path, monkeypatch)
    [line] = commands(command.stops("rules", repo.path))
    assert str(repo.path) in shlex.split(line)
    (tmp_path / "index").replace(repo.path / ".git" / "index")
    another_owner(repo.path, tmp_path, monkeypatch)
    assert command.stops("rules", repo.path) == cannot_tell(
        repo.path, f"{ANOTHER_OWNER} {NO_COMMAND} {WITHOUT_GIT}")


def _in_a_terminal(line):
    """Run a command line with its output on a terminal, where git starts a pager."""
    outside, inside = pty.openpty()
    try:
        subprocess.run(["sh", "-c", line], stdin=subprocess.DEVNULL, stdout=inside, stderr=inside, timeout=30)
    finally:
        os.close(inside)
        os.close(outside)


def _names_a_program(repo, setting, program, tmp_path):
    """Give `repo` a setting that names `program`, and what git needs to come to it."""
    if setting == "remote.origin.uploadpack":
        # A .gitignore that git has to fetch before it can read it.
        blob = repo.git("rev-parse", ":.gitignore")
        repo.git("clone", "-q", "--bare", str(repo.path), str(tmp_path / "remote"))
        repo.git("remote", "add", "origin", f"file://{tmp_path / 'remote'}")
        repo.git("config", "remote.origin.promisor", "true")
        repo.git("update-index", "--skip-worktree", ".gitignore")
        (repo.path / ".gitignore").unlink()
        (repo.path / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    if setting == "core.pager":
        repo.git("config", "pager.ls-files", "true")
    repo.git("config", setting, str(program))


@pytest.mark.parametrize("setting", ["core.pager", "pager.ls-files", "core.fsmonitor", "remote.origin.uploadpack"])
def test_the_command_that_shows_why_runs_no_program_that_the_target_names(command, tmp_path, monkeypatch, setting):
    repo = checkout(tmp_path / "repo", "*.log\n", area("app", NEIGHBOR))
    repo.write({"run.log": "x\n"})
    program, ran = tmp_path / "program", tmp_path / "ran"
    program.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(ran))}\n")
    program.chmod(0o755)
    _names_a_program(repo, setting, program, tmp_path)
    index = (repo.path / ".git" / "index").read_bytes()
    damaged_index(repo.path, tmp_path, monkeypatch)
    [line] = commands(command.stops("rules", repo.path))
    assert not ran.exists()
    _in_a_terminal(line)
    # Where the index is whole, git comes further.
    (repo.path / ".git" / "index").write_bytes(index)
    _in_a_terminal(line)
    version = re.search(r"(\d+)\.(\d+)", repo.git("version")).groups()
    if setting == "remote.origin.uploadpack" and tuple(map(int, version)) < (2, 45):
        pytest.skip("this git does not know GIT_NO_LAZY_FETCH")
    assert not ran.exists()
    _in_a_terminal(line.replace("GIT_NO_LAZY_FETCH=1", "").replace("--no-pager -c core.fsmonitor=", ""))
    assert ran.exists(), "git no longer runs the program, so this test shows nothing"


def _texts(tree):
    """Each string in the source but the docstrings, an f-string with {} for what it fills in."""
    inner = {id(part) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for part in ast.walk(node)
             if part is not node}
    docs = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    for node in ast.walk(tree):
        if id(node) in inner | docs:
            continue
        if isinstance(node, ast.JoinedStr):
            yield "".join(getattr(part, "value", "{}") if isinstance(part, ast.Constant) else "{}"
                          for part in node.values)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value


def test_no_text_in_the_source_gives_a_git_command_for_a_folder_without_the_guards():
    found = [text for path in SRC.rglob("*.py") for text in _texts(ast.parse(path.read_text(encoding="utf-8")))
             if re.search(r"\bgit\b.* -C ", text)]
    assert found and all(GUARDS in text for text in found), found


def test_a_command_longer_than_a_line_of_the_estimate_stays_whole(command, tmp_path, monkeypatch):
    folder = tmp_path / "-".join(["a folder with a long name"] * 5)
    repo = checkout(folder, "nothing\n", area("app", NEIGHBOR))
    another_owner(folder, tmp_path, monkeypatch)
    assert f"git config --global --add safe.directory '{repo.path}'" in [
        line.strip() for line in command.estimate("rules", folder).splitlines()]


# ---- the target's own .git, in a checkout that answers for it

def _around(tmp_path, target_is):
    """A checkout around the target. `target_is` says what the target is to it."""
    around = checkout(tmp_path / "around", "*\n" if target_is == "ignored" else "nothing\n", {"a.txt": "x\n"})
    repo = checkout(around.path / "proj", "private/\n", area("app", NEIGHBOR))
    repo.write(area(f"private/{NAME}", BODY))
    if target_is == "a submodule":
        as_a_submodule(around, "proj")
    return repo.path


def _without_objects(folder):
    shutil.rmtree(folder / ".git" / "objects")


def _with_an_empty_head(folder):
    (folder / ".git" / "HEAD").write_text("")


def _with_an_empty_git(folder):
    shutil.rmtree(folder / ".git")
    (folder / ".git").mkdir()


@pytest.mark.parametrize("target", [".", "app"])
@pytest.mark.parametrize("damage", [_without_objects, _with_an_empty_head, _with_an_empty_git])
@pytest.mark.parametrize("target_is", ["ignored", "untracked", "a submodule"])
def test_a_target_whose_own_git_is_damaged_in_a_checkout_that_answers(command, tmp_path, target_is, damage, target):
    folder = _around(tmp_path, target_is)
    damage(folder)
    path = folder / target
    assert command.stops("rules", path) == not_one_git_can_use(folder)
    assert_the_estimate_says(command.estimate("rules", path), "rules", path, not_one_git_can_use(folder))


@pytest.mark.parametrize("target_is", ["ignored", "untracked", "a submodule"])
def test_a_healthy_target_in_another_checkout(command, tmp_path, target_is):
    assert_goes_on(command, "rules", _around(tmp_path, target_is), without=[BODY])


def test_a_target_that_git_does_not_take_for_a_part_of_the_checkout_above_it(command, tmp_path, monkeypatch):
    path, folder = the_target(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(folder))
    message = command.stops("rules", path / "app")
    assert message == shows_why(folder, path / "app")
    [line] = commands(message)
    shown = subprocess.run(["sh", "-c", line], capture_output=True, text=True)
    assert shown.returncode != 0 and "not a git repository" in shown.stderr


def test_a_target_that_is_a_link_to_a_folder_below_the_top_of_a_checkout(command, tmp_path, monkeypatch):
    path, folder = the_target(tmp_path)
    (tmp_path / "link").symlink_to(path / "app")
    damaged_index(folder, tmp_path, monkeypatch)
    assert command.stops("rules", tmp_path / "link") == shows_why(folder, path / "app")


@pytest.mark.parametrize("git_dir", ["another repository's", ""])
def test_the_command_that_shows_why_asks_about_the_target_whatever_the_environment_names(
        command, tmp_path, monkeypatch, git_dir):
    """git fails on an empty GIT_DIR too, and for that reason alone."""
    path, folder = the_target(tmp_path)
    other = checkout(tmp_path / "other", "nothing\n", {"a.txt": "x\n"})
    damaged_index(folder, tmp_path, monkeypatch)
    monkeypatch.setenv("GIT_DIR", git_dir and str(other.path / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(other.path / ".git" / "index"))
    message = command.stops("rules", path)
    assert message == shows_why(folder).replace(GUARDS, f"env -u GIT_DIR -u GIT_INDEX_FILE {GUARDS}")
    [line] = commands(message)
    shown = subprocess.run(["sh", "-c", line], capture_output=True, text=True)
    assert shown.returncode != 0 and "index file" in shown.stderr


def test_the_command_that_shows_why_takes_out_a_variable_that_is_set_without_git_dir(command, tmp_path, monkeypatch):
    path, folder = the_target(tmp_path)
    damaged_index(folder, tmp_path, monkeypatch)
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "gone"))
    assert command.stops("rules", path) == shows_why(folder).replace(GUARDS, f"env -u GIT_INDEX_FILE {GUARDS}")


# ---- a bare repository in the target

def _bare_with_a_worktree(tmp_path, bare):
    """A folder in a plain one, with a bare repository and one of its worktrees in it."""
    repo = checkout(tmp_path / "repo", "private/\n", area("app", NEIGHBOR))
    folder = tmp_path / "plain" / "all"
    repo.git("clone", "-q", "--bare", str(repo.path), str(folder / bare))
    if bare != ".git":
        (folder / ".git").write_text(f"gitdir: ./{bare}\n")
    at(folder).git("worktree", "add", "-q", "tree")
    at(folder / "tree").write(area(f"private/{NAME}", BODY))
    return folder


@pytest.mark.parametrize("bare", [".git", ".bare"])
def test_the_folder_of_a_bare_repository_and_its_worktrees(command, tmp_path, bare):
    folder = _bare_with_a_worktree(tmp_path, bare)
    assert command.stops("rules", folder) == a_bare_one(folder)
    assert_the_estimate_says(command.estimate("rules", folder), "rules", folder, a_bare_one(folder))
    for goes_on in (folder / "tree", folder.parent):
        assert_goes_on(command, "rules", goes_on, without=[BODY])


@pytest.mark.parametrize("target", [".", "app"])
def test_a_checkout_that_its_config_calls_bare(command, tmp_path, target):
    path, folder = the_target(tmp_path)
    at(folder).git("config", "core.bare", "true")
    assert command.stops("rules", path / target) == a_bare_one(folder)


# ---- where it must not stop

def assert_goes_on(command, analysis, path, *, without=()):
    text = command.run(analysis, path)
    assert NEIGHBOR in text, "the file that git does not ignore reached no prompt"
    for mark in without:
        assert mark not in text
    assert "A real run stops here" not in command.estimate(analysis, path)


@pytest.mark.parametrize("git", ["works", not_installed, cannot_be_started])
@pytest.mark.parametrize("analysis", READS_FILES)
def test_a_folder_that_is_no_checkout(command, tmp_path, monkeypatch, capsys, analysis, git):
    folder = Repo(tmp_path / "plain")
    folder.write({**area("app", NEIGHBOR), **area("private", "zqunfiltered"), ".gitignore": "private/\n"})
    if git != "works":
        git(folder.path, tmp_path, monkeypatch)
    text = command.run(analysis, folder.path)
    assert NEIGHBOR in text and "zqunfiltered" in text
    printed = capsys.readouterr()
    assert "git ignores" not in printed.out + printed.err
    assert ("sdk imports unavailable" in text) == (analysis == "architecture")
    assert "A real run stops here" not in command.estimate(analysis, folder.path)


@pytest.mark.parametrize("below", ["work", "work/a", "work/a/b"])
def test_a_target_in_an_ignored_folder(command, tmp_path, below):
    repo = checkout(tmp_path / "repo", "work/\n", {"a.txt": "x\n"})
    repo.write(area(f"{below}/app", NEIGHBOR))
    assert_goes_on(command, "rules", repo.path / below)


def test_a_target_that_is_a_link_to_a_folder_below_an_ignored_one(command, tmp_path):
    """git is asked about the folder that the link leads to."""
    repo = checkout(tmp_path / "repo", "work/\n", {"a.txt": "x\n"})
    repo.write(area("work/a/app", NEIGHBOR))
    (tmp_path / "link").symlink_to(repo.path / "work" / "a")
    assert_goes_on(command, "rules", tmp_path / "link")


def test_a_target_in_an_ignored_folder_stops_when_git_cannot_say_that_it_is(command, tmp_path, monkeypatch):
    repo = checkout(tmp_path / "repo", "work/\n", {"a.txt": "x\n"})
    repo.write(area("work/a/b/app", NEIGHBOR))
    another_owner(repo.path, tmp_path, monkeypatch)
    assert command.stops("rules", repo.path / "work/a/b") == SAYS[another_owner](repo.path)


def test_a_submodule_that_was_never_fetched(command, tmp_path):
    repo = checkout(tmp_path / "repo", "nothing\n", area("app", NEIGHBOR))
    (repo.path / "libs" / "sub").mkdir(parents=True)
    as_a_submodule(repo, "libs/sub")
    assert_goes_on(command, "rules", repo.path)


def test_a_healthy_clone_in_a_folder_that_is_no_checkout(command, tmp_path):
    path, _ = a_clone_in_a_plain_folder(tmp_path)
    assert_goes_on(command, "rules", path, without=[BODY])


def test_a_bare_repository(command, tmp_path):
    subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / "bare")], check=True)
    for rel, text in area("app", NEIGHBOR).items():
        (tmp_path / "bare" / rel).parent.mkdir(exist_ok=True)
        (tmp_path / "bare" / rel).write_text(text)
    assert_goes_on(command, "rules", tmp_path / "bare")


def shallow(repo, tmp_path):
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo.path}", str(tmp_path / "copy")], check=True)
    return tmp_path / "copy"


def sparse(repo, tmp_path):
    repo.git("sparse-checkout", "set", "app")
    return repo.path


def without_an_index(repo, tmp_path):
    (repo.path / ".git" / "index").unlink()
    return repo.path


def linked(repo, tmp_path):
    repo.git("worktree", "add", "-q", str(tmp_path / "tree"))
    return tmp_path / "tree"


@pytest.mark.parametrize("kind", [shallow, sparse, without_an_index, linked])
def test_a_healthy_checkout_of_another_kind(command, tmp_path, kind):
    path = kind(checkout(tmp_path / "repo", "private/\n", {**area("app", NEIGHBOR), "docs/a.txt": "x\n"}), tmp_path)
    copy = at(path)
    copy.write(area(f"private/{NAME}", BODY))
    assert_goes_on(command, "rules", path, without=[BODY])


@pytest.mark.parametrize("folder, ignore", [("node_modules/p", "nothing\n"), ("private/p", "private/\n")])
@pytest.mark.parametrize("analysis", READS_FILES)
def test_a_broken_repository_in_a_folder_that_is_not_read(command, tmp_path, monkeypatch, analysis, folder, ignore):
    repo = checkout(tmp_path / "repo", ignore, area("app", NEIGHBOR))
    (repo.path / folder).parent.mkdir()
    inner = checkout(repo.path / folder, "nothing\n", area("app", BODY))
    damaged_index(inner.path, tmp_path, monkeypatch)
    assert_goes_on(command, analysis, repo.path, without=[BODY])


# ---- a .git inside the target that git does not take for a repository

def empty_folder(dot_git):
    dot_git.mkdir()


def other_text(dot_git):
    dot_git.write_text("other: ../zqnowhere\n")


def line_that_leads_nowhere(dot_git):
    dot_git.write_text("gitdir: ../zqnowhere\n")


def link_that_leads_nowhere(dot_git):
    dot_git.symlink_to("zqnowhere")


def without_its_head(dot_git):
    subprocess.run(["git", "init", "-q", str(dot_git.parent)], check=True)
    (dot_git / "HEAD").unlink()


STRAYS = [empty_folder, other_text, line_that_leads_nowhere, link_that_leads_nowhere, without_its_head]


def as_a_submodule(repo, rel):
    repo.git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},{rel}")


def with_a_stray(repo, rel, stray):
    repo.write({**area(f"{rel}/app", NEIGHBOR), f"{rel}/run.log.py": f"x = '{BODY}'\n"})
    stray(repo.path / rel / ".git")
    return repo.path / rel


def says_of_a_stray(stray, folder):
    return (not_there if stray in (line_that_leads_nowhere, link_that_leads_nowhere) else not_one_git_can_use)(folder)


@pytest.mark.parametrize("rel", ["sub", "libs/sub"])
@pytest.mark.parametrize("stray", STRAYS)
def test_a_stray_git_in_a_checkout_leaves_the_rules_of_the_checkout_in_force(command, tmp_path, stray, rel):
    repo = checkout(tmp_path / "repo", "*.log.py\n", {"a.txt": "x\n"})
    with_a_stray(repo, rel, stray)
    assert_goes_on(command, "rules", repo.path, without=[BODY])


def test_a_stray_git_in_a_folder_with_files_that_the_checkout_tracks(command, tmp_path):
    """The checkout tracks what is in the folder, and not the folder as a submodule."""
    repo = checkout(tmp_path / "repo", "*.log.py\n", area("sub/app", NEIGHBOR))
    with_a_stray(repo, "sub", empty_folder)
    assert_goes_on(command, "rules", repo.path, without=[BODY])


@pytest.mark.parametrize("rel", ["sub", "libs/sub"])
@pytest.mark.parametrize("stray", STRAYS)
def test_a_stray_git_in_a_submodule_stops_the_run(command, tmp_path, stray, rel):
    repo = checkout(tmp_path / "repo", "*.log.py\n", {"a.txt": "x\n"})
    folder = with_a_stray(repo, rel, stray)
    as_a_submodule(repo, rel)
    assert command.stops("rules", repo.path) == says_of_a_stray(stray, folder)


@pytest.mark.parametrize("rel", ["sub", "libs/sub"])
@pytest.mark.parametrize("stray", STRAYS)
def test_a_stray_git_in_a_folder_that_is_no_checkout_stops_the_run(command, tmp_path, stray, rel):
    repo = Repo(tmp_path / "plain")
    folder = with_a_stray(repo, rel, stray)
    assert command.stops("rules", repo.path) == says_of_a_stray(stray, folder)


@pytest.mark.parametrize("below", ["work", "work/a/b"])
def test_a_stray_git_in_an_ignored_target_stops_the_run(command, tmp_path, below):
    repo = checkout(tmp_path / "repo", "work/\n", {"a.txt": "x\n"})
    folder = with_a_stray(repo, f"{below}/sub", empty_folder)
    assert command.stops("rules", repo.path / below) == not_one_git_can_use(folder)


def test_a_stray_git_goes_by_the_clone_right_around_it(command, tmp_path):
    """The target is no checkout, and the clone in it is."""
    path, folder = a_clone_in_a_plain_folder(tmp_path)
    clone = at(folder)
    with_a_stray(clone, "private/sub", empty_folder)
    with_a_stray(clone, "own", empty_folder)
    (folder / ".git" / "info" / "exclude").write_text("*.log.py\n")
    assert_goes_on(command, "rules", path, without=[BODY])


def test_a_stray_git_that_is_a_submodule_only_to_a_checkout_further_out(command, tmp_path):
    """The clone right around it has judged the files there."""
    path, folder = a_clone_in_a_checkout(tmp_path)
    with_a_stray(at(folder), "own", empty_folder)
    (folder / ".git" / "info" / "exclude").write_text("*.log.py\n")
    as_a_submodule(at(path), "libs/sub/own")
    assert_goes_on(command, "rules", path, without=[BODY])


@pytest.mark.parametrize("place", [a_clone_in_a_checkout, a_clone_in_a_plain_folder])
def test_a_stray_git_in_a_submodule_of_a_clone_stops_the_run(command, tmp_path, place):
    """The repository right around it is asked, and not the target."""
    path, folder = place(tmp_path)
    clone = at(folder)
    inside = with_a_stray(clone, "own", empty_folder)
    as_a_submodule(clone, "own")
    assert command.stops("rules", path) == not_one_git_can_use(inside)


# ---- after the first model call, and beside the crawl

def _picked(tmp_path):
    repo = checkout(tmp_path / "repo", "private/\n",
                    {"app/urls.py": "urlpatterns = []\n", "svc/good.py": f"x = '{NEIGHBOR}'\n"})
    repo.write({"zlib/a.txt": "x\n"})
    clone = checkout(repo.path / "zlib" / "sub", "private/\n", {"deep/far.py": f"x = '{BODY}'\n"})
    return repo, clone


@pytest.mark.parametrize("broken, picks, reads", [
    ("the target", ["svc/good.py"], False),
    ("the clone", ["zlib/sub/deep/far.py", "svc/good.py"], True),
    ("the clone", ["far.py", "svc/good.py"], True),
    ("the clone", ["far.py", "good.py"], True)],
    ids=["no rules", "a pick by its path", "a pick by its name", "both by their names"])
def test_a_file_the_model_picked_counts_as_not_read_when_git_stops_answering(
        command, tmp_path, monkeypatch, broken, picks, reads):
    """The calls before this one are paid for, so the run goes on."""
    repo, clone = _picked(tmp_path)
    folder, read_files = repo.path if broken == "the target" else clone.path, routes_find.read_files

    def git_breaks_first(*args, **kwargs):
        damaged_index(folder, tmp_path, monkeypatch)
        return read_files(*args, **kwargs)
    monkeypatch.setattr(nodes.rf, "read_files", git_breaks_first)
    text = command.run("interfaces", repo.path, picks=picks)
    assert BODY not in text
    assert (NEIGHBOR in text) == reads
    report = "\n".join(p.read_text(encoding="utf-8") for p in (tmp_path / "out").rglob("*.md"))
    assert "sequenceDiagram" in report, "the run did not reach its last section"


def test_the_picks_that_git_could_not_judge_are_named_as_not_read(tmp_path, monkeypatch):
    repo, clone = _picked(tmp_path)
    damaged_index(clone.path, tmp_path, monkeypatch)
    text, resolved, skipped = routes_find.read_files(str(repo.path), ["`/zlib/sub/deep/far.py`", "far.py", "good.py"])
    assert (resolved, skipped) == (["svc/good.py"], ["zlib/sub/deep/far.py", "far.py"])
    assert NEIGHBOR in text and BODY not in text
    damaged_index(repo.path, tmp_path, monkeypatch)
    assert routes_find.read_files(str(repo.path), ["`/svc/good.py`", "good.py"]) == ("", [], ["svc/good.py", "good.py"])


@pytest.mark.parametrize("flag", ["--include", "--exclude"])
@pytest.mark.parametrize("analysis", ["tour", "backend", "product-intent"])
def test_a_pattern_that_matches_nothing_does_not_stop_the_run(command, tmp_path, monkeypatch, capsys, analysis, flag):
    """What git ignores is listed once more to word the warning, in folders the
    crawl skips too."""
    repo = checkout(tmp_path / "repo", "private/\n", area("app", NEIGHBOR))
    repo.write({"private/own/a.py": "x = 1\n"})
    (repo.path / "node_modules").mkdir()
    damaged_index(checkout(repo.path / "node_modules" / "p", "nothing\n", {"i.js": "x\n"}).path, tmp_path, monkeypatch)
    args = ["--include", "app/**", flag, "zqnothing/**"]
    assert NEIGHBOR in command.run(analysis, repo.path, args)
    assert f"{flag} 'zqnothing/**' matched no file" in capsys.readouterr().out
    report = command.estimate(analysis, repo.path, args)
    assert f"{flag} 'zqnothing/**' matched no file" in one_line(report)
    assert "A real run stops here" not in report


def test_the_note_on_imports_outside_the_target_does_not_stop_the_run(command, tmp_path, monkeypatch, capsys):
    """Its walk enters a folder that the crawl itself skips."""
    repo = checkout(tmp_path / "repo", "nothing\n", {**area("svc/app", NEIGHBOR), "shared.py": "x = 1\n"})
    skipped = sorted(routes_find.SKIP_DIRS - files.DEFAULT_SKIP_DIR)[0]
    (repo.path / "svc" / skipped).mkdir()
    inner = checkout(repo.path / "svc" / skipped / "p", "nothing\n", {"a.py": "x = 1\n"})
    damaged_index(inner.path, tmp_path, monkeypatch)
    assert NEIGHBOR in command.run("interfaces", repo.path / "svc")
    assert "could not check for imports outside the target" in capsys.readouterr().err
    assert "A real run stops here" not in command.estimate("interfaces", repo.path / "svc")


@pytest.mark.parametrize("analysis", READS_FILES)
def test_a_target_below_the_top_of_a_checkout_stops_with_the_reason_and_not_in_the_note_on_imports(
        command, tmp_path, monkeypatch, analysis):
    path, folder = the_target(tmp_path)
    damaged_index(folder, tmp_path, monkeypatch)
    message = shows_why(folder, path / "app")
    assert command.stops(analysis, path / "app") == message
    assert_the_estimate_says(command.estimate(analysis, path / "app"), analysis, path / "app", message)


# ---- what stays

def test_schema_with_a_named_file_stops_since_the_migrations_come_from_the_walk(command, tmp_path, monkeypatch):
    repo = checkout(tmp_path / "repo", "nothing\n", {"notes/x.sql": f"CREATE TABLE {NEIGHBOR} (id int);\n"})
    damaged_index(repo.path, tmp_path, monkeypatch)
    assert command.stops("schema", repo.path, ["--schema", "notes/x.sql"]) == shows_why(repo.path)


def test_git_history_keeps_its_own_messages(command, tmp_path, monkeypatch):
    path, folder = the_target(tmp_path)
    another_owner(folder, tmp_path, monkeypatch)
    with pytest.raises(SystemExit) as stop:
        command.run("git-history", path)
    assert "which files git ignores" not in str(stop.value)


def test_a_run_that_stops_leaves_what_any_stop_before_the_first_call_leaves(command, tmp_path, monkeypatch):
    path, folder = the_target(tmp_path)
    empty = Repo(tmp_path / "nothing_to_read")

    def left_by(target, out):
        with pytest.raises(SystemExit):
            crawl_with_fake_model("rules", target, tmp_path / out, monkeypatch)
        return sorted(p.relative_to(tmp_path / out).as_posix() for p in (tmp_path / out).rglob("*"))
    no_source = left_by(empty.path, "one")
    damaged_index(folder, tmp_path, monkeypatch)
    assert left_by(path, "two") == no_source
