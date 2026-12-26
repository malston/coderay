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

The other overrides pin parts of what `git log` and `git show` print: a setting
of the target's or of the reader's own can change the encoding, the commit
header, the lines around a change, the path prefixes, the form of a submodule's
change, the order of the files or whether the first commit is shown, and gitlog
reads the default form. They are -c options rather than flags of the two
commands, so every call has them, and a git too old to know one ignores it.
GIT_DIFF_OPTS outranks them all for the lines around a change, so it is taken
out of the environment.

The variables git calls local to a repository, such as GIT_DIR and
GIT_INDEX_FILE, are taken out too: they outrank -C, and a call has to answer for
the folder it is given.

textconv is turned off where a diff is read, in gitlog.show_diff, since it is
a flag of the diff commands rather than a config key.

tests/test_gitcmd.py fails on a git argv built by hand anywhere else.
"""
import os
import subprocess

_OVERRIDES = tuple(arg for setting in (
    "core.fsmonitor=",
    "log.showSignature=false",
    "core.quotePath=false",
    "i18n.logOutputEncoding=UTF-8",
    "format.pretty=medium",
    "diff.context=3",
    "diff.noprefix=false",
    "diff.mnemonicPrefix=false",
    "diff.srcPrefix=a/",
    "diff.dstPrefix=b/",
    "diff.submodule=short",
    "diff.orderFile=/dev/null",
    "log.showRoot=true",
) for arg in ("-c", setting))

# What `git rev-parse --local-env-vars` prints, without GIT_CONFIG_PARAMETERS and
# GIT_CONFIG_COUNT, which hold settings of the user's own. Only older gits have
# GIT_INTERNAL_SUPER_PREFIX. git does not print GIT_REFERENCE_BACKEND, which is
# here because it can name another repository's refs.
_REPOSITORY_VARIABLES = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_CONFIG",
    "GIT_DIR",
    "GIT_GRAFT_FILE",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_INTERNAL_SUPER_PREFIX",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_OBJECT_DIRECTORY",
    "GIT_PREFIX",
    "GIT_REFERENCE_BACKEND",
    "GIT_REPLACE_REF_BASE",
    "GIT_SHALLOW_FILE",
    "GIT_WORK_TREE",
)


def _argv(repo, args):
    return ["git", *_OVERRIDES, "-C", repo, *args]


def _env():
    env = {**os.environ, "GIT_NO_LAZY_FETCH": "1"}
    for name in ("GIT_DIFF_OPTS", *_REPOSITORY_VARIABLES):
        env.pop(name, None)
    return env


def run(repo, *args, at_top=False, **kwargs):
    """subprocess.run for `git -C repo *args`.

    `at_top` is for a repository inside the target, with `repo` as its top
    folder. git then works in `repo`, and not in the folder that a core.worktree
    in its config names."""
    if at_top:
        args = ("--work-tree=.", *args)
    return subprocess.run(_argv(repo, args), env=_env(), **kwargs)


def output(repo, *args, **kwargs):
    """subprocess.check_output for `git -C repo *args`."""
    return subprocess.check_output(_argv(repo, args), env=_env(), **kwargs)
