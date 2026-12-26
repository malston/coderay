"""List which files in a repo are worth sending to an LLM.

The defaults aim for "good baseline for most repos": keep common source
extensions, skip the noise (tests, docs, examples, locales, vendored code,
caches, build artifacts).

Override any default by passing your own set. The exposed constants are
frozensets so you can union or difference them:

    from crawl.core import list_files, DEFAULT_SKIP_DIR
    # add to defaults:
    list_files("repo/", skip_dirs=DEFAULT_SKIP_DIR | {"my-generated-dir"})
    # restrict to one language:
    list_files("repo/", keep_ext={".py"})

For path-aware filtering (subpaths, specific file patterns, recursive subdirs)
pass `include` and `exclude` as lists of .gitignore-style patterns:

    # only keep files under src/core/ or pkg/
    list_files("repo/", include=["src/core/**", "pkg/**"])
    # drop everything matching these patterns
    list_files("repo/", exclude=["**/old/**", "**/*_test.go", "examples/legacy/**"])

Patterns are matched against the path relative to `root`. Both lists default
to empty (no path filtering). Patterns follow the same rules as `.gitignore`.
"""
import bisect
import contextlib
import os
import shlex
import subprocess
import sys
import tempfile
import unicodedata
from typing import NamedTuple

import pathspec

from crawl.core import gitcmd
from crawl.core.redact import redact_config_lines, redact_for_path


# Source extensions across the common stacks.
# DEFAULT_KEEP_EXT in named groups, so a caller can tell a programming
# language from a document, a stylesheet or a template without a second list
# (agent-projects-c9oy).
CODE_EXT = frozenset({
    # web / scripting
    '.py', '.js', '.mjs', '.cjs', '.ts', '.tsx', '.jsx',
    '.vue', '.svelte', '.astro',
    '.rb', '.php', '.lua', '.pl',
    '.sh', '.bash', '.zsh', '.fish',
    # systems / compiled
    '.c', '.h', '.cpp', '.hpp', '.cc', '.cxx', '.hh',
    '.go', '.rs', '.zig', '.nim',
    '.java', '.kt', '.kts', '.scala', '.groovy',
    '.cs', '.fs', '.fsx',
    '.swift', '.m', '.mm',
    '.dart',
    # functional / niche
    '.ex', '.exs', '.erl', '.hs', '.clj', '.cljs',
    '.ml', '.mli', '.r', '.jl', '.cr',
    # smart contracts
    '.sol',
})
SCHEMA_EXT = frozenset({'.sql', '.proto', '.graphql', '.gql', '.thrift'})
# markup / docs / config (often the architecture)
DOC_EXT = frozenset({
    '.md', '.mdx', '.rst', '.adoc', '.txt',
    '.yaml', '.yml', '.json', '.toml', '.ini', '.cfg', '.conf',
    '.xml', '.html', '.htm',
})
STYLE_EXT = frozenset({'.css', '.scss', '.sass', '.less', '.styl'})
TEMPLATE_EXT = frozenset({'.ejs', '.hbs', '.handlebars', '.erb', '.jinja', '.j2', '.liquid'})
DEFAULT_KEEP_EXT = CODE_EXT | SCHEMA_EXT | DOC_EXT | STYLE_EXT | TEMPLATE_EXT

# Committed dotenv templates: variable names with placeholder values. The only
# `.env*` files a crawler reads (coderay-q2r.60).
DOTENV_TEMPLATES = frozenset({'.env.example', '.env.sample'})

# Extensionless filenames that ARE source. Without this set,
# os.path.splitext('Dockerfile')[1] == '' silently drops them.
DEFAULT_KEEP_NAMES = DOTENV_TEMPLATES | frozenset({
    'Dockerfile', 'Containerfile', '.dockerignore',
    'Makefile', 'GNUmakefile', 'Justfile',
    'Rakefile', 'Gemfile', 'Procfile', 'Vagrantfile', 'Brewfile',
    'CMakeLists.txt',
    'README', 'LICENSE', 'NOTICE',
    '.gitignore', '.gitattributes', '.editorconfig',
})

# Directories to skip. Covers the usual noise categories:
# tests, docs, examples, locales, vendored code, build, caches.
DEFAULT_SKIP_DIR = frozenset({
    # vcs
    '.git', '.hg', '.svn',
    # python
    '__pycache__', 'venv', '.venv', 'env', '.tox', '.nox',
    '.pytest_cache', '.mypy_cache', '.ruff_cache', '.cache',
    # js / ts
    'node_modules', 'dist', 'build', '.next', '.nuxt', '.svelte-kit',
    '.turbo', '.parcel-cache', '.vercel', '.netlify', '.output',
    # go / rust / java / swift
    'target', 'vendor', '.gradle', 'Pods', 'DerivedData',
    # tests, docs, examples, i18n: the usual noise categories
    'test', 'tests', '__tests__', 'spec',
    'docs', 'examples',
    'locales', 'translations', 'i18n',
    # generated assets
    'assets', 'generated', '__generated__', 'codegen',
    # coverage
    'coverage', 'htmlcov', '.nyc_output',
    # editors (debatable; usually noise)
    '.idea', '.vscode',
    # fixtures and mocks, named the way Go projects name them
    'testdata', 'testutil', 'testutils', 'httptest', 'factorytest',
})

DEFAULT_MAX_FILE_BYTES = 500_000

# Credential-shaped files. Never sent to the LLM or cached, regardless of
# keep_ext/keep_names — these are excluded even if a caller explicitly asks
# for their extension.
DEFAULT_SKIP_NAMES = frozenset({
    '.netrc', '.npmrc', '.pypirc',
    'credentials', 'credentials.json', 'service-account.json', 'client_secret.json',
    'id_rsa', 'id_ed25519', 'id_ecdsa', 'id_dsa', '.htpasswd', 'terraform.tfvars',
    # coderay-q2r.37: pure-credential names the list missed while it was only
    # crawler noise. Never source, so skipping them costs the crawl nothing.
    'secrets.yml', 'secrets.yaml', 'secrets.json', 'secrets.toml', 'secret.json',
    'credentials.yml', 'credentials.yaml', 'token.json', '.git-credentials', '.pgpass', 'kubeconfig',
})
DEFAULT_SKIP_SUFFIXES = ('.pem', '.key', '.p12', '.pfx', '.keystore', '.jks', '.ppk',
                         '.tfvars', '.tfstate', '.tfstate.backup')


# Names that mark a file as test scaffolding rather than request-path code:
# the markers every language shares, Rails specs, Go's test-helper names, and
# pytest's own test_*.py (agent-projects-wo2x). A name that merely begins with
# "test", like testimonials.go or testing.py, is source.
_TEST_MARKERS = ('.test.', '.spec.', '_test.', '.stories.')
_GO_TEST_PREFIXES = ('testhelper', 'testutil', 'testing.', 'testserver', 'testmock', 'test_')


def is_test_file(filename):
    """True if `filename` (a basename) is a test, spec, story or test helper."""
    base = filename.lower()
    return (any(m in base for m in _TEST_MARKERS) or base.endswith('_spec.rb')
            or (base.endswith('.go') and base.startswith(_GO_TEST_PREFIXES))
            or (base.endswith('.py') and base.startswith('test_')))


def _contained(root, target):
    """True if resolved `target` is resolved `root` or lies under it. The one
    containment predicate, so the walk and the read-time check cannot drift."""
    return target == root or target.startswith(root + os.sep)


def readable(repo, path, *, credential_names=False):
    """True if a file a crawler discovered in `repo` may be read into a prompt.

    The target repo is untrusted, and its contents go into a prompt sent to a
    third-party LLM, so two checks run on the one resolved target. Containment:
    a checked-in `urls.py` or `docker-compose.yml` that is a symlink to
    /etc/passwd or ~/.aws/credentials is refused (os.walk does not follow
    directory symlinks, but open() follows file ones; coderay-q2r.16,
    coderay-q2r.28). Name: containment alone lets `app/urls.py -> ../.env`
    through, since the target is inside the repo, so the target's own name has
    to clear the credential skip as well, the rule list_files already applies
    at walk time (coderay-q2r.52), and a model-named `.env` is refused the
    same way (coderay-q2r.56). One function for reads, on the one containment
    predicate the walk uses too, so no crawler reaches for a weaker half
    (coderay-q2r.63).

    `credential_names=True` lets a crawler read a credential-named file it
    walked to itself (the architecture crawler reads a real `.env` for variable
    names); a symlink to one is still refused.
    """
    target = os.path.realpath(path)
    if not _contained(os.path.realpath(repo), target):
        return False
    if credential_names and not os.path.islink(path):
        return True
    return not credential_named(os.path.basename(target))


def credential_named(filename):
    """True if a file's name marks it as credential-bearing: a dotenv file other
    than the committed templates (DOTENV_TEMPLATES), a name on DEFAULT_SKIP_NAMES,
    or a DEFAULT_SKIP_SUFFIXES suffix (keys, certs, Terraform state and vars).
    The one rule every crawler and the git-history redaction apply; a crawler
    that reads a credential-named file on purpose opts in through `readable`."""
    # Case-folded so `credentials.JSON` is refused the same way `credentials.json` is.
    lowered = filename.lower()
    if lowered.startswith('.env'):
        return lowered not in DOTENV_TEMPLATES
    return lowered in DEFAULT_SKIP_NAMES or lowered.endswith(DEFAULT_SKIP_SUFFIXES)


def _wanted(filename, keep_ext, keep_names):
    # keep_names stays exact (Dockerfile, README); the extension check is
    # case-folded like the credential skip.
    if credential_named(filename):
        return False
    if filename in keep_names:
        return True
    return os.path.splitext(filename.lower())[1] in keep_ext


def _compile(patterns):
    """Compile a list of .gitignore-style patterns into a PathSpec, or None if empty."""
    if not patterns:
        return None
    return pathspec.GitIgnoreSpec.from_lines(patterns)


def matching(patterns, rel_paths):
    """Which of `rel_paths` the .gitignore-style `patterns` match.

    Compiled the same way list_files compiles --include/--exclude, so a
    caller proposing a pattern to a user can check what it would really
    cover rather than trusting the string it built (coderay-9d0.3)."""
    spec = _compile(patterns)
    if spec is None:
        return set()
    return {rel for rel in rel_paths if spec.match_file(rel)}


class UnmatchedPattern(NamedTuple):
    """A pattern the walk gave a chance and that matched no file.

    flag:    "--include" or "--exclude", the words the user typed.
    pattern: the pattern as they typed it.
    skipped: the directory name that explains it, where one does -- the walk
             prunes skip_dirs before either flag is applied, so a pattern aimed
             at one can never match, whichever flag it was given to
             (coderay-46b.7). None otherwise.
    filtered: True when the pattern's only would-be matches are files the walk
             dropped for their extension or name (keep_ext/keep_names), the
             other gate applied before either flag. Distinct from skipped, and
             from a genuine typo that matches nothing on disk (coderay-2o3.1).
    ignored: True when the pattern's only would-be matches are files git
             ignores, which the walk leaves out before either flag
             (agent-projects-s240). Checked after skipped and filtered.
    """
    flag: str
    pattern: str
    skipped: str | None
    filtered: bool = False
    ignored: bool = False


def _skipped_segment(pattern, skip_dirs):
    """The first segment of `pattern` naming a directory the walk prunes, or None."""
    for segment in pattern.split('/'):
        if segment in skip_dirs:
            return segment
    return None


def _unmatched(flag, patterns, rel_paths, skip_dirs, filtered_paths, ignored_paths):
    """Which of `patterns` matched none of `rel_paths`, each with its reason.

    A negation is probed without its leading '!': compiled on its own,
    '!vendor/**' is a rule that un-matches and so matches nothing, which would
    report every working negation as dead. Probing what it negates instead
    stays quiet wherever the answer is uncertain, which is the only direction a
    warning may err in.

    One hit settles a pattern, so the probe stops there rather than building
    the whole matched set the way `matching` does (PR #138 review).

    `filtered_paths` are files the walk found on disk but left out because
    their extension or name is not recognized source. When a pattern matched
    none of the kept files but does match one of these, the user did not
    mistype: they aimed at a real file the walk was never going to keep, so
    the note explains that instead of calling the pattern a typo (coderay-2o3.1).

    `skipped` is checked first: a skipped directory's files are pruned before
    the walk lists them, so they never appear in `filtered_paths`.

    `ignored_paths()` returns the files git ignores. It is called only for a
    pattern no other reason explains, since listing them can be long.
    """
    out = []
    for pattern in patterns or ():
        bare = pattern.lstrip('!')
        spec = _compile([bare])
        if spec is None or not any(spec.match_file(rel) for rel in rel_paths):
            skipped = _skipped_segment(bare, skip_dirs)
            filtered = (skipped is None and spec is not None
                        and any(spec.match_file(rel) for rel in filtered_paths))
            ignored = (skipped is None and not filtered and spec is not None
                       and any(spec.match_file(rel) for rel in ignored_paths()))
            out.append(UnmatchedPattern(flag, pattern, skipped, filtered, ignored))
    return out


GIT_IGNORE_TIMEOUT = 30

_RESOLVE = ("rev-parse", "--resolve-git-dir", ".git")
_NO = 128       # git's exit status when it says no, and not one of a git that broke off


class GitCannotAnswer(SystemExit):
    """git cannot list what a checkout ignores, so the run stops before the
    first model call. The message says why and what to do, in crawl's own words:
    git's can quote the repository's .git/config."""


def checkout_above(folder):
    """The nearest folder that holds a .git, `folder` itself or one above it, or
    None. Like git, this does not look past the edge of a disk."""
    here = os.path.realpath(folder)
    if not os.path.isdir(here):
        return None
    disk = os.stat(here).st_dev
    while not os.path.lexists(os.path.join(here, ".git")):
        up = os.path.dirname(here)
        if up == here or os.stat(up).st_dev != disk:
            return None
        here = up
    return here


def _ask_git(folder, *args, at_top=False):
    """What git answers in `folder`, or the exception that came in place of an answer."""
    try:
        # Through gitcmd: `ls-files --others` runs the repository's own
        # core.fsmonitor while it lists untracked files (PR 200 review).
        return gitcmd.run(folder, *args, at_top=at_top, capture_output=True, timeout=GIT_IGNORE_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as failed:
        return failed


def _status(answer):
    """The exit status of an answer from _ask_git, or None where there is none."""
    return getattr(answer, "returncode", None)


def _leads_nowhere(dot_git):
    """True if `dot_git` is a link, or a file with a `gitdir:` line, that points
    to nothing."""
    if not os.path.isfile(dot_git):
        return not os.path.exists(dot_git)
    try:
        with open(dot_git, encoding="utf-8", errors="surrogateescape") as f:
            key, _, path = f.read(8192).partition(":")
    except OSError:
        return False
    return key == "gitdir" and not os.path.exists(os.path.join(os.path.dirname(dot_git), path.strip()))


def _shown(folder):
    """The name of `folder` for a message, which can differ from the real one."""
    from crawl.core.text import printable       # that module imports this one
    return printable(os.fsencode(folder).decode("utf-8", "replace"), len(folder))


def _is_bare(top):
    """True if git takes the repository of `top` for one without files of its own."""
    answer = _ask_git(top, "rev-parse", "--is-bare-repository")
    return _status(answer) == 0 and answer.stdout.strip() == b"true"


def _cannot_answer(top, answer, asked=None):
    """The GitCannotAnswer for the checkout at `top`, where git gave `answer`
    when it was asked in `asked`, a folder below `top`, or in `top` itself."""
    asked = asked or top
    shown, shown_asked = _shown(top), _shown(asked)
    no_command = ("holds a character that would make a command given here act on another "
                  "folder, so rename that part of it and run crawl again.")
    copy = ("To crawl without git, use a copy without the .git. "
            "The files that git ignores are then read too.")
    if isinstance(answer, FileNotFoundError):
        why = f"git is not installed. Install git. {copy}"
    elif isinstance(answer, OSError):
        why = f"git cannot be started. Check the git on your PATH. {copy}"
    elif isinstance(answer, subprocess.TimeoutExpired):
        why = (f"git took longer than {GIT_IGNORE_TIMEOUT} seconds. Try again, since a second time is "
               "often faster, or crawl a folder inside it.")
    elif _leads_nowhere(os.path.join(top, ".git")):
        why = ("its .git points to a repository that is not there, as in a linked worktree or a submodule "
               "without its main checkout. Run crawl where the main checkout is too, or mount both at "
               f"the same paths. {copy}")
    elif _status(_ask_git(top, *_RESOLVE)) == _NO:
        why = f"the .git there is not one that git can use. {copy}"
    elif (_status(_ask_git(top, "rev-parse", "--git-dir")) != 0
          # Only to learn why git failed. The call that lists files never gets this.
          and _status(_ask_git(top, "-c", "safe.directory=*", "rev-parse", "--git-dir")) == 0):
        why = ("another user owns the folder, so git refuses to read it. Trusting the folder also lets "
               "settings in its .git run programs. ")
        # git takes a path that ends in /* for every folder there.
        if shown == top and os.path.basename(top) != "*":
            why += ("If you trust it, run this as the user who runs crawl:\n\n"
                    f"    git config --global --add safe.directory {shlex.quote(top)}\n\n{copy}")
        else:
            why += f"The path {no_command} {copy}"
    elif _is_bare(top):
        why = ("git has the repository there as a bare one, which has no files of its own. If it has "
               f"worktrees, run crawl on one of them. {copy}")
    elif shown_asked == asked:
        # Guarded as in gitcmd, and against a pager, which git starts on a
        # terminal: the config of this repository can name a program for each.
        # As in gitcmd too, no variable may name another repository.
        named = "".join(f"-u {name} " for name in gitcmd._REPOSITORY_VARIABLES if name in os.environ)
        why = ("git cannot read the repository there. This shows why:\n\n"
               f"    {named and f'env {named}'}GIT_NO_LAZY_FETCH=1 git --no-pager -c core.fsmonitor= -C {shlex.quote(asked)} "
               f"ls-files --others --ignored --exclude-standard --directory\n\n{copy}")
    else:
        path = "The path" if asked == top else f"The path {shown_asked}"
        why = f"git cannot read the repository there. {path} {no_command} {copy}"
    return GitCannotAnswer(f"crawl cannot tell which files git ignores in {shown}: {why}")


def _ls_files(folder, *args, inside_target):
    """The entries `git ls-files -z` lists in `folder`: '/'-separated paths
    relative to it. None where git has nothing to say about the folder: outside
    a checkout, and below a folder that git ignores, where `ls-files` can fail.
    Raises GitCannotAnswer for any other failure. `inside_target` says that
    `folder` is a repository inside the target, whose answer is held to it."""
    answer = _ask_git(folder, "ls-files", "-z", *args, at_top=inside_target)
    if _status(answer) == 0:
        return [os.fsdecode(e) for e in answer.stdout.split(b"\0") if e]
    top = folder if inside_target else checkout_above(folder)
    if top is None:
        return None
    if (not inside_target and _status(answer) is not None
            and _status(_ask_git(folder, "check-ignore", "-q", os.path.realpath(folder))) == 0):
        return None
    raise _cannot_answer(top, answer, None if inside_target else os.path.realpath(folder))


def _is_repository(folder):
    """True if git takes the .git in `folder` for a repository. Where it does
    not, git asked in `folder` answers for the repository above it. This looks
    at the .git alone; the checks git makes before it reads a repository are
    left to `ls-files`. Raises GitCannotAnswer where git gives no answer."""
    answer = _ask_git(folder, *_RESOLVE)
    if _status(answer) not in (0, _NO):
        raise _cannot_answer(folder, answer)
    return _status(answer) == 0


def _ls_ignored(folder, *, inside_target):
    """What git ignores in `folder`, a folder whose every file is ignored
    standing for all of them, with a trailing slash.

    None where git's ignore rules do not hold: outside a git checkout, and when
    git ignores all of `folder`, since a tarball unpacked into some other
    checkout's ignored tmp/ would otherwise lose every file. git says so with a
    `./` entry, or by refusing to list from below an ignored directory. A
    tracked file is never listed, whatever .gitignore says, because git does not
    ignore what it already tracks."""
    entries = _ls_files(folder, "--others", "--ignored", "--exclude-standard", "--directory",
                        inside_target=inside_target)
    return None if entries is None or "./" in entries else entries


def _one_form(name, any_case):
    """`name` in the form in which names are compared, one for every spelling
    of the same file. On macOS git prints an accented name composed while the
    disk can hold it decomposed; elsewhere those are two files. `any_case` is
    True where the disk takes upper and lower case for the same. The accents are
    taken off the letters first, since the capital of a letter with two of them
    is more than one character."""
    mac = sys.platform == "darwin"
    name = unicodedata.normalize("NFD", name) if mac else name
    name = name.casefold() if any_case else name
    return unicodedata.normalize("NFC", name) if mac else name


def _any_case(folder):
    """True if the disk finds the resolved path `folder` in another letter case."""
    try:
        return os.path.samefile(folder, folder.swapcase())
    except OSError:
        return False


class IgnoreRules:
    """Which paths below `target` git ignores: what .gitignore and
    .git/info/exclude keep out of the repository, such as private notes and run
    logs (agent-projects-s240).

    The one answer for every read of the target, the shared walk and the files a
    crawler reaches in another way (agent-projects-67g4). The rules of each
    repository hold for its own files: the target's, and those of each
    repository inside it, a submodule or a clone, whose files the outer one says
    nothing about. What an outer repository tracks stays, whatever the rules of
    one inside it say.

    git is asked, for the target and for each folder inside it that holds a
    .git, whether that is a repository and, if so, what it ignores. A
    repository that holds one whose rules name something is asked once more. An
    object holds its answers, so make one per crawl and keep none beyond it.

    Raises GitCannotAnswer, when it is made or when it is asked, where the
    target or a folder inside it is a checkout and git cannot answer for it."""

    def __init__(self, target):
        self._target, self._real_target = os.path.abspath(target), os.path.realpath(target)
        self._any_case = _any_case(self._real_target)
        top = checkout_above(target)
        if top is None and os.environ.get("GIT_DIR"):
            raise GitCannotAnswer(
                "GIT_DIR is set in the environment, and crawl does not use it. There is no .git in "
                f"{_shown(self._real_target)} or in a folder above it. "
                "Unset GIT_DIR, or run crawl on a checkout with a .git.")
        if top is not None and not _is_repository(top):
            raise _cannot_answer(top, None)     # git would answer for a repository above it
        listed = _ls_ignored(target, inside_target=False)
        self._holds = listed is not None        # whether git's rules hold for the target
        # Each repository by its path below the target, which is '' itself, in
        # the form names are compared in. _folders has the path as spelled.
        self._ignored = {"": {self._key(e) for e in listed or ()}}
        self._folders = {"": self._real_target}
        self._tracked = {}
        self._links = {}            # path below the target -> whether it is a link
        self._real_folders = {}

    def ignores(self, path, keep=None):
        """True if git ignores `path`, a folder it is in, or, where a link is on
        the way, what it resolves to: git does not ignore a tracked link to an
        ignored file. `keep(name)` says which ignored files are read on purpose,
        by the name of the file and not of a link to it."""
        asked = {(self._target, os.path.abspath(path)), (self._real_target, self._resolve(path))}
        return any(self._listed(at[len(base) + 1:]) and not (keep and keep(os.path.basename(at)))
                   for base, at in asked if at != base and _contained(base, at))

    def _key(self, rel):
        return _one_form(rel.rstrip("/"), self._any_case)

    def _resolve(self, path):
        """os.path.realpath, with the folder's own answer kept for its next file."""
        folder, name = os.path.split(path)
        if folder not in self._real_folders:
            self._real_folders[folder] = os.path.realpath(folder)
        full = os.path.join(self._real_folders[folder], name)
        return os.path.realpath(full) if os.path.islink(full) else full

    def _listed(self, rel):
        """True if a repository on the way to `rel` ignores it or a folder above
        it, and no repository around that one tracks it."""
        here = ""
        around = [""]               # the repositories that `here` is in, outermost first
        ignoring = set()            # the places in `around` of those that ignore `here`
        for part in rel.split(os.sep):
            here = f"{here}/{part}" if here else part
            key = self._key(here)
            ignoring.update(n for n, repo in enumerate(around) if key in self._ignored[repo])
            if any(not self._tracked_by(around[:n], key) for n in ignoring):
                return True
            if key not in self._links:
                self._links[key] = self._look_at(here, around)
            if self._links[key]:
                return False        # what lies past a link is asked by the path it resolves to
            if key in self._ignored:
                # git tracks a submodule as one entry, which stands for all of it.
                ignoring = {n for n in ignoring if not self._tracked_by(around[:n], key, itself=True)}
                around.append(key)
        return False

    def _look_at(self, here, around):
        """Ask git about a repository at `here`, a folder inside the repositories
        `around`. Returns whether `here` is a link."""
        full = os.path.join(self._real_target, here)
        if os.path.islink(full):
            return True
        if os.path.lexists(os.path.join(full, ".git")):
            if _is_repository(full):
                self._folders[self._key(here)] = full
                self._ignored[self._key(here)] = {
                    self._key(f"{here}/{e}") for e in _ls_ignored(full, inside_target=True) or ()}
            elif not self._judged_from_around(full, self._key(here), around):
                raise _cannot_answer(full, None)
        return False

    def _judged_from_around(self, full, key, around):
        """True if the repository right around the folder `full`, whose .git is no
        repository, has said which files in it are ignored. It has when its own
        rules hold and git went into the folder, which git does not do for a
        submodule or for a .git file that it may not read. A .git folder that
        may not be read can be that of a repository with rules of its own."""
        dot_git = os.path.join(full, ".git")
        reads = os.R_OK | os.X_OK if os.path.isdir(dot_git) else os.R_OK
        return ((self._holds or len(around) > 1)
                and not self._tracked_by(around[-1:], key, itself=True)
                and (os.access(dot_git, reads) or not os.path.exists(dot_git)))

    def _tracked_by(self, repos, key, itself=False):
        """True if one of `repos` tracks `key` or, unless `itself`, a file below it."""
        for repo in repos:
            if repo not in self._tracked:
                self._tracked[repo] = sorted(self._key(f"{repo}/{e}" if repo else e) for e in _ls_files(
                    self._folders[repo], inside_target=bool(repo)) or ())
            entries = self._tracked[repo]
            if (_first_from(entries, key) == key
                    or not itself and _first_from(entries, f"{key}/").startswith(f"{key}/")):
                return True
        return False


def _first_from(names, start):
    """The first of the sorted `names` that is `start` or comes after it, or ''."""
    at = bisect.bisect_left(names, start)
    return names[at] if at < len(names) else ""


def walk(root, skip_dirs, *, keep_ignored=None, rules=None):
    """os.walk with `skip_dirs` basenames pruned and every level sorted, so a
    budgeted caller includes the same files on every filesystem; os.walk
    otherwise yields subtrees in scandir order.

    In a git checkout, what git ignores is left out too. `rules` is the
    IgnoreRules of the target, for a walk that starts in a folder below it:
    asked about that folder alone, git may say that all of it is ignored, which
    reads as a target that is. `keep_ignored(name)` keeps an ignored file a
    caller reads on purpose. Such a caller's walk enters ignored directories to
    find them, since git names a directory whose files are all ignored and not
    the files inside it (PR review). Raises GitCannotAnswer, as IgnoreRules does."""
    rules = rules or IgnoreRules(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs
                             and (keep_ignored or not rules.ignores(os.path.join(dirpath, d))))
        yield dirpath, dirnames, sorted(
            f for f in filenames if not rules.ignores(os.path.join(dirpath, f), keep_ignored))


def list_folder(folder, rules):
    """(folders, files) directly in `folder`, sorted, without what git ignores
    by `rules`, the IgnoreRules of the target."""
    _folder, folders, files = next(walk(folder, (), rules=rules), (folder, [], []))
    return folders, files


def list_files(root, *, keep_ext=DEFAULT_KEEP_EXT, skip_dirs=DEFAULT_SKIP_DIR,
               keep_names=DEFAULT_KEEP_NAMES, max_file_bytes=DEFAULT_MAX_FILE_BYTES,
               include=None, exclude=None, unmatched=None):
    """Walk the tree and return paths that pass the filters. No file content read.

    Args:
        root: directory to walk.
        keep_ext: file extensions to keep (DEFAULT_KEEP_EXT covers ~85 languages).
        skip_dirs: directory basenames to prune entirely (DEFAULT_SKIP_DIR covers
            the universal noise: tests, docs, build artifacts, caches, vendored).
        keep_names: extensionless filenames that ARE source (Dockerfile, Makefile).
        max_file_bytes: per-file size cap. Drops generated files and oversized dumps.
        include: list of .gitignore-style patterns. If non-empty, ONLY files whose
            relative path matches at least one pattern are kept. Examples:
                ["src/core/**", "pkg/**"]  # restrict to two subtrees
                ["**/*.go", "go.mod"]      # only Go source + module file
        exclude: list of .gitignore-style patterns. Files whose relative path
            matches any pattern are dropped. Applied after `include`. Examples:
                ["**/*_test.go", "examples/legacy/**"]
                ["docs/old/**", "**/.generated.*"]
        unmatched: optional list, filled with an UnmatchedPattern per pattern
            that matched no file. A typo compiles as happily as a working
            pattern, so without this a dead --exclude sends the whole repository
            to the model at full price and a dead --include quietly narrows it
            further than the user asked (coderay-46b.5).
            Includes are checked against every path the walk offered them;
            excludes against what `include` left, since that is all an exclude
            is ever shown. Both are checked before the size cap: a pattern that
            reached a real file is not a typo, whatever the cap then did with it.
    """
    out = []
    # Filled only when there are patterns to judge. All three callers pass the
    # out-param on every run, and most runs carry no --include/--exclude at all,
    # where two more full lists of paths would buy a report that cannot exist
    # (PR #138 review).
    tracking = unmatched is not None and bool(include or exclude)
    offered = [] if tracking else None
    included = [] if tracking else None
    # Files the walk found on disk but left out because their extension or name
    # is not recognized source. If an --include/--exclude pattern matched none
    # of the kept files but does match one of these, the user aimed at a file
    # that really exists, so it is not a typo (coderay-2o3.1).
    filtered = [] if tracking else None
    skip = set(skip_dirs)
    keep_ext = {e.lower() for e in keep_ext}
    include_spec = _compile(include)
    exclude_spec = _compile(exclude)
    real_root = os.path.realpath(root)
    rules = IgnoreRules(root)
    for dirpath, _dirnames, filenames in walk(root, skip, rules=rules):
        for f in filenames:
            if not _wanted(f, keep_ext, keep_names):
                if filtered is not None:
                    filtered.append(os.path.relpath(os.path.join(dirpath, f), root))
                continue
            path = os.path.join(dirpath, f)
            real = os.path.realpath(path)
            if not _contained(real_root, real):
                continue  # symlink resolving outside the repo root
            # coderay-q2r.52: a symlink can rename a skipped file into a
            # source-looking one (src/config.py -> ../.env), so the target's
            # own name has to pass the filter too.
            if os.path.islink(path) and not _wanted(os.path.basename(real), keep_ext, keep_names):
                continue
            rel = os.path.relpath(path, root)
            if offered is not None:
                offered.append(rel)
            if include_spec is not None and not include_spec.match_file(rel):
                continue
            if included is not None:
                included.append(rel)
            if exclude_spec is not None and exclude_spec.match_file(rel):
                continue
            if max_file_bytes:
                try:
                    size = os.path.getsize(path)
                except OSError:
                    continue
                if size > max_file_bytes:
                    continue
            out.append(path)
    if tracking:
        listed = []

        def ignored_paths():
            if not listed:
                found = []
                listed.append(found)
                # This enters folders that the crawl skips, and only words a
                # warning, so a repository there that git cannot read stops nothing.
                with contextlib.suppress(GitCannotAnswer):
                    for d, _dn, names in walk(root, {'.git'}, keep_ignored=lambda _name: True, rules=rules):
                        paths = (os.path.join(d, f) for f in names)
                        found.extend(os.path.relpath(p, root) for p in paths if rules.ignores(p))
            return listed[0]

        unmatched.extend(_unmatched('--include', include, offered, skip, filtered, ignored_paths))
        # Only where the include left something. An include that matched nothing
        # leaves every exclude nothing to be shown, so judging them against an
        # empty set would report each one dead and name flags with nothing wrong
        # with them -- beside the include that is the real fault (PR #138 review).
        if included:
            unmatched.extend(_unmatched('--exclude', exclude, included, skip, filtered, ignored_paths))
    return out


def _reached(text, redacted, max_chars):
    """The part of `text` that the first `max_chars` characters of `redacted`
    come from, up to the end of the line that the cut falls in.

    Lines are matched, not characters, since a marker is not as long as what it
    stands for. Both texts have the same lines, except in a config file. There
    the lines of a long value go with the key above them, which is allowed for,
    and a rare line break right after a blanked value (a form feed, U+2028) goes
    with it, which is not: two lines become one, and the count can be low."""
    lines = text.splitlines(keepends=True)
    shown = len(redacted[:max_chars].splitlines())
    if len(redacted.splitlines()) < len(lines):
        kept = (n for n, line in enumerate(redact_config_lines(lines)[0], 1) if line)
        shown = [0, *kept][shown]
    return "".join(lines[:shown])


def safe_read(path, max_chars=None, *, tally=None, repo=None):
    """Read a file, skip per-file decode and OS errors (permission denied,
    broken symlink, vanished file).

    One bad file should not kill a walk over 10,000 files.

    The text is redacted (crawl.core.redact.redact_for_path) before it is
    returned: a config file gets the structural pass then the shape pass, any
    other file gets the shape pass. Pass a Counts as `tally` to collect what
    was redacted. Pass `repo` so a k8s/compose config file is recognized by its
    place in the repo rather than the absolute checkout path.

    max_chars, if given, returns only that many characters, the first ones of
    the redacted text -- use this when the caller only needs a preview. The
    whole file is still read and redacted before the cut: a key cut in half
    matches no rule, and the line that marks a value as a secret can stand any
    distance below it. So a file that is not UTF-8 further down is None here too,
    as it is for a full read.

    A preview counts what was blanked in the lines it reaches, up to the end of
    the line that the cut falls in. Known limit: a value blanked only because of
    a line further down is not counted, as in a Kubernetes file whose
    `kind: Secret` comes after the cut. A full read counts it. And a
    `secrets:` line that is the last one reached, but for blank ones, can count
    as one, since the line below it is what says that it only heads a list of names.
    """
    try:
        with open(path, encoding='utf-8') as f:
            text = f.read()
    except (UnicodeDecodeError, OSError):
        return None
    redacted, counts = redact_for_path(path, text, repo=repo)
    if max_chars is not None:
        if counts:
            _, counts = redact_for_path(path, _reached(text, redacted, max_chars), repo=repo)
        redacted = redacted[:max_chars]
    if tally is not None:
        tally.merge(counts)
    return redacted


def _umask_mode():
    """The mode a plain open(path, "w") would give a new file."""
    current = os.umask(0)
    os.umask(current)
    return 0o666 & ~current


def write_text_atomic(path, text, mode=None):
    """Write `text` to `path` whole or not at all: into a temporary file beside
    it, named after it, then one rename over the target. A process crash or a
    Ctrl-C part way leaves the old file (or none), never a truncated one
    passing for a record (coderay-5wu.23). The file gets the mode a plain
    open() would give it unless `mode` says otherwise; the response cache asks
    for owner-only, since it holds repo content. Returns `path`."""
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(path), prefix=os.path.basename(path) + ".")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp_path, _umask_mode() if mode is None else mode)
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)
        raise
    return path


# Windows has no O_NOFOLLOW.
_NO_FOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _write_line(path, flags, line):
    # 0o666 less the umask is the mode a plain open() gives a new file.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | _NO_FOLLOW | flags, 0o666)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(line + "\n")


def start_log(path, line):
    """Create the log at `path` with `line` in it, for a file append_log adds to
    while the run goes on. Whatever was at `path` is removed first, so a link
    there is replaced and its target left alone, as write_text_atomic does.
    Raises OSError, with nothing opened, when it cannot be removed."""
    with contextlib.suppress(FileNotFoundError):
        os.remove(path)
    _write_line(path, os.O_EXCL, line)


def append_log(path, line):
    """Add `line` to the log at `path`, creating it when there is none. Raises
    OSError when `path` is a symlink. In place rather than write_text_atomic's
    rename, which would swap the file out from under a reader following it."""
    _write_line(path, os.O_APPEND, line)
