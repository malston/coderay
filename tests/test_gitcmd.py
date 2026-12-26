"""Every git command crawl runs against a target repository goes through
crawl.core.gitcmd (agent-projects-eae7). The target's own .git/config can name
commands git runs on read paths, and a call site that builds its own argv
forgets the overrides that stop them."""
import os
import pathlib
import re
import subprocess

from crawl.core import gitcmd

SRC = pathlib.Path(__file__).resolve().parent.parent / "src" / "crawl"


def test_run_and_output_carry_the_overrides_and_the_environment(monkeypatch):
    seen = []
    left_out = {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_CONFIG", "GIT_DIFF_OPTS", "GIT_DIR",
        "GIT_GRAFT_FILE", "GIT_IMPLICIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_INTERNAL_SUPER_PREFIX",
        "GIT_NO_REPLACE_OBJECTS", "GIT_OBJECT_DIRECTORY", "GIT_PREFIX", "GIT_REFERENCE_BACKEND",
        "GIT_REPLACE_REF_BASE", "GIT_SHALLOW_FILE", "GIT_WORK_TREE"}
    for name in left_out:
        monkeypatch.setenv(name, "x")
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: seen.append((argv, kw)))
    monkeypatch.setattr(subprocess, "check_output", lambda argv, **kw: seen.append((argv, kw)))
    gitcmd.run("/r", "rev-parse", "HEAD", capture_output=True)
    gitcmd.output("/r", "grep", "-n", "x", text=True)
    for (argv, kw), tail in zip(seen, (["rev-parse", "HEAD"], ["grep", "-n", "x"])):
        assert argv[0] == "git" and argv[argv.index("-C") + 1] == "/r"
        assert argv[argv.index("-C") + 2:] == tail
        assert argv[1:argv.index("-C"):2] == ["-c"] * 13
        assert set(argv[2:argv.index("-C"):2]) == {
            "core.fsmonitor=", "log.showSignature=false", "core.quotePath=false",
            "i18n.logOutputEncoding=UTF-8", "format.pretty=medium", "diff.context=3", "diff.noprefix=false",
            "diff.mnemonicPrefix=false", "diff.srcPrefix=a/", "diff.dstPrefix=b/", "diff.submodule=short",
            "diff.orderFile=/dev/null", "log.showRoot=true"}
        assert kw["env"]["GIT_NO_LAZY_FETCH"] == "1" and not left_out & set(kw["env"])
    assert left_out <= set(os.environ)          # taken out of git's copy alone
    assert seen[0][1]["capture_output"] is True and seen[1][1]["text"] is True


def test_the_list_holds_every_variable_git_calls_local_to_a_repository():
    """An older git prints fewer names, so names on the list that it does not print are fine."""
    local = set(subprocess.run(["git", "rev-parse", "--local-env-vars"],
                               check=True, capture_output=True, text=True).stdout.split())
    assert "GIT_DIR" in local
    assert local - set(gitcmd._REPOSITORY_VARIABLES) <= {"GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"}


def test_the_users_own_settings_in_the_environment_reach_git(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for name, value in {"GIT_CONFIG_PARAMETERS": "'crawl.first=one'", "GIT_CONFIG_COUNT": "1",
                        "GIT_CONFIG_KEY_0": "crawl.second", "GIT_CONFIG_VALUE_0": "two"}.items():
        monkeypatch.setenv(name, value)
    asked = ("config", "--get-regexp", r"^crawl\.")
    ran = gitcmd.run(str(tmp_path), *asked, capture_output=True, text=True).stdout
    assert sorted(ran.splitlines()) == ["crawl.first one", "crawl.second two"]
    assert gitcmd.output(str(tmp_path), *asked, text=True) == ran


def test_a_call_at_the_top_of_a_repository_keeps_gits_own_check_of_the_folder(tmp_path, monkeypatch):
    """git makes it while it looks for the repository, and not where --git-dir names one."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert gitcmd.run(str(tmp_path), "ls-files", at_top=True, capture_output=True).returncode == 0
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
    assert gitcmd.run(str(tmp_path), "ls-files", at_top=True, capture_output=True).returncode == 128


def test_no_module_builds_a_git_command_by_hand():
    by_hand = [f"{p.relative_to(SRC)}:{n}"
               for p in SRC.rglob("*.py") if p.name != "gitcmd.py"
               for n, line in enumerate(p.read_text().splitlines(), 1)
               if re.search(r"""\[\s*["']git["']""", line)]
    assert by_hand == []
