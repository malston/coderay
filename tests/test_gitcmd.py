"""Every git command crawl runs against a target repository goes through
crawl.core.gitcmd (agent-projects-eae7). The target's own .git/config can name
commands git runs on read paths, and a call site that builds its own argv
forgets the overrides that stop them."""
import pathlib
import re
import subprocess

from crawl.core import gitcmd

SRC = pathlib.Path(__file__).resolve().parent.parent / "src" / "crawl"


def test_run_and_output_carry_the_overrides_and_the_environment(monkeypatch):
    seen = []
    monkeypatch.setenv("GIT_DIFF_OPTS", "-u0")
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
        assert kw["env"]["GIT_NO_LAZY_FETCH"] == "1" and "GIT_DIFF_OPTS" not in kw["env"]
    assert seen[0][1]["capture_output"] is True and seen[1][1]["text"] is True


def test_no_module_builds_a_git_command_by_hand():
    by_hand = [f"{p.relative_to(SRC)}:{n}"
               for p in SRC.rglob("*.py") if p.name != "gitcmd.py"
               for n, line in enumerate(p.read_text().splitlines(), 1)
               if re.search(r"""\[\s*["']git["']""", line)]
    assert by_hand == []
