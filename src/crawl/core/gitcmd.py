"""Run a git command against a target repository.

A target's own .git/config can name commands git runs on read paths, so
crawling a downloaded checkout could run them (agent-projects-eae7). Each was
reproduced against git 2.56:

  core.fsmonitor     runs while `git grep` scans the working tree.
  log.showSignature  with gpg.program, runs for any commit carrying a
                     gpgsig header, which anyone can write, on every
                     `git log`/`git show`.
  lazy fetch         a partial clone fetches a missing blob from its promisor
                     remote, running remote.<name>.uploadpack over a local one.

`core.fsmonitor=` is empty rather than false: before git 2.36 the key was a
hook path, and `false` would be looked up as a program. Lazy fetching has no
config key that stops it on every transport, so GIT_NO_LAZY_FETCH (git 2.45
and later) goes in the environment.

textconv is turned off where a diff is read, in gitlog.show_diff, since it is
a flag of the diff commands rather than a config key.

tests/test_gitcmd.py fails on a git argv built by hand anywhere else.
"""
import os
import subprocess

_OVERRIDES = ("-c", "core.fsmonitor=", "-c", "log.showSignature=false")


def _argv(repo, args):
    return ["git", *_OVERRIDES, "-C", repo, *args]


def _env():
    return {**os.environ, "GIT_NO_LAZY_FETCH": "1"}


def run(repo, *args, **kwargs):
    """subprocess.run for `git -C repo *args`."""
    return subprocess.run(_argv(repo, args), env=_env(), **kwargs)


def output(repo, *args, **kwargs):
    """subprocess.check_output for `git -C repo *args`."""
    return subprocess.check_output(_argv(repo, args), env=_env(), **kwargs)
