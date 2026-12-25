"""Turn a repo's git log into structured data the git-history prompts can read.

`git_log_commits` is the twenty-line crawler: one dict per commit (hash, date,
period, author, subject, files). A period is the commit's month, or its day
when the whole history covers fewer than DAY_UNIT_BELOW_MONTHS months.
Everything else here is the compression the three prompts need:

  - name-eras   wants a bird's-eye view: directory-by-period activity, when each
                directory was born or went silent, and the biggest bulk
                additions/deletions (`heatmap`, `pivots`, `bulk_changes`).
  - profile-era wants one era's commits as a stream plus a few landmark diffs
                sampled across its arc (`era_commits`, `landmarks`, `show_diff`).
  - graveyard   wants the full diff of one bulk deletion (`show_diff`).

Everything reads git through `crawl.core.gitcmd`; nothing here calls an LLM.
"""
import os
import posixpath
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timezone

from crawl.core import credential_named
from crawl.core import gitcmd
from crawl.core.redact import (Counts, blank_key_lines, ends_a_key, is_key_line, is_structural_config,
                               redact_config_lines, redact_lines, redact_secrets)

# coderay-q2r.35. The record separator is NUL: git refuses it in a commit
# message and no filesystem stores it in a path, so a hostile subject cannot
# split one log entry into two and choose the fields of the second (0x1e, the
# ASCII record separator, was allowed inside a subject and did exactly that).
# Each record head is then validated whole before anything is unpacked or
# parsed: a hash of 40 hex (SHA-1) or 64 hex (SHA-256), a numeric timestamp,
# an author without `|`, and the subject. show_diff peels its argument to a
# commit and passes --end-of-options, so a hash could neither be read as a git
# option nor name a blob (`git show <blob>` prints it raw, with no diff header
# for the redactor to anchor on).
SEP = "\x00"
HEX_HASH = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_RECORD_HEAD = re.compile(r"([0-9a-f]{40}(?:[0-9a-f]{24})?)\|(\d{1,12})\|([^|]*)\|(.*)", re.DOTALL)

# coderay-q2r.36. Every header form `git show -p` emits for a file: plain diffs,
# and the combined diffs a merge prints. Anchored to line start so a removed
# body line that happens to read `-diff --git ...` is not mistaken for one.
_HUNK_HEADER = re.compile(r"(?m)^(diff --(?:git|cc|combined) )")


def _log(repo_path, *args):
    """`git log` of records for `_records`. Bytes, not text=True, which turns a
    lone carriage return in a subject into a line break, and what follows it
    into a file name."""
    raw = gitcmd.output(repo_path, "log", *args, "--name-only", "--pretty=format:%x00%H|%at|%an|%s")
    return raw.decode("utf-8", errors="replace")


def _records(raw, tally=None):
    """(hash, timestamp, author, subject, files) per validated record.

    Recognized credentials are blanked here, where the text enters, so every
    prompt, report and console line built from a record is covered. Field by
    field and after the head has validated: the URL password rule can match
    across the `|` between author and subject, and a head that lost its `|`
    is a commit dropped from the history (agent-projects-k6hz). `tally`, if
    given, collects the counts."""
    def clean(text):
        text, counts = redact_secrets(text)
        if tally is not None:
            tally.merge(counts)
        return text.replace("\r", " ")    # a record is one line wherever it is printed

    for entry in raw.split(SEP)[1:]:
        head, *files = entry.strip("\n").split("\n")
        m = _RECORD_HEAD.fullmatch(head)
        if not m:
            continue
        h, ts, author, subject = m.groups()
        yield h, int(ts), clean(author), clean(subject), [clean(f) for f in files if f]


# `git rev-parse --verify --quiet HEAD` exits 1 for an unborn HEAD and 128 for
# a repository git cannot read at all. Only the first means "no commits yet".
_UNBORN_HEAD = 1


def has_commits(repo_path):
    """False for a checkout with no commits yet, which has no HEAD.

    `git log` exits 128 there rather than printing nothing, so every log query
    asks this first. A repository git cannot read at all is a different
    problem and is left to fail loudly in the log call below, rather than
    passing for a repo whose history is simply empty."""
    return gitcmd.run(repo_path, "rev-parse", "--verify", "--quiet", "HEAD",
                      capture_output=True).returncode != _UNBORN_HEAD


# What show_diff returns on a partial clone in place of a diff.
PARTIAL_CLONE_DIFF = ("[diff not read: this is a partial clone, and reading a file's "
                      "contents would fetch it from the clone's remote]")


def is_partial_clone(repo_path):
    """True for a partial clone (`--filter=blob:none` and the like), which
    fetches a missing blob from its promisor remote when a command needs one.
    That fetch runs remote.<name>.uploadpack from the target's own config,
    and GIT_NO_LAZY_FETCH stops it only on git 2.45 and later, so nothing here
    asks for a blob on one (agent-projects-eae7). git marks one with
    remote.<name>.promisor, or extensions.partialClone before git 2.27-ish."""
    probe = gitcmd.run(repo_path, "config", "--get-regexp",
                       r"^(remote\..*\.promisor|extensions\.partialclone)$",
                       capture_output=True, text=True, errors="replace")
    return any(line.partition(" ")[2].strip().lower() != "false"
               for line in probe.stdout.splitlines())


# A history across fewer distinct months than this is read by day. name-eras
# asks for up to five eras, and a month-wide unit gives a short history fewer
# periods than that, so every era it named was the same window: the whole log
# (agent-projects-nm3y).
DAY_UNIT_BELOW_MONTHS = 6
# By day, a directory went silent when it was quiet through the final
# 1/SILENT_TAIL of the history's span (PR review).
SILENT_TAIL = 5


def within(value, start, end):
    """True when a YYYY-MM or YYYY-MM-DD `value`, cut to the bounds' length,
    falls in [start, end]. A full date against month bounds compares by month."""
    return start <= value[:len(start)] <= end


def git_log_commits(repo_path, tally=None):
    """One dict per commit: hash, date, period, author, subject, files, with
    recognized credentials blanked and counted in `tally` if given.

    Rename detection compares blob contents, so a partial clone's log runs
    with `--no-renames`: a moved file lists its old path as well as its new."""
    if not has_commits(repo_path):
        return []
    renames = ["--no-renames"] if is_partial_clone(repo_path) else []
    commits = []
    for h, ts, author, subject, files in _records(_log(repo_path, *renames), tally):
        dt = datetime.fromtimestamp(ts, timezone.utc)
        commits.append({
            "hash": h, "date": dt.strftime("%Y-%m-%d"),
            "author": author, "subject": subject,
            "files": files,
        })
    by_day = len({c["date"][:7] for c in commits}) < DAY_UNIT_BELOW_MONTHS
    for c in commits:
        c["period"] = c["date"] if by_day else c["date"][:7]
    return commits


def scope_of(files, depth=2):
    """The most-specific folder the files in a commit share.

    A commit that only touches `core/server/services/members/*` scopes to
    `core/server`; one that sprawls across the repo scopes to the top-level dir
    they share (often ``""`` for a repo-wide change). `depth` caps how deep a
    single shared prefix is reported so the label stays readable.

    Git paths are always forward-slash, regardless of the host OS, so the
    split/join here goes through `posixpath` rather than `os.path`/`os.sep` --
    on Windows `os.path` is `ntpath` and would both mis-split the shared
    prefix and rejoin it with backslashes (coderay-q2r.44).
    """
    dirs = [posixpath.dirname(f) for f in files if f]
    if not dirs:
        return ""
    common = posixpath.commonpath(dirs) if len(dirs) > 1 else dirs[0]
    parts = common.split("/")
    return "/".join(parts[:depth])


def bulk_changes(repo_path, status, min_files=10):
    """Commits that added (status='A') or deleted (status='D') >= min_files files.

    `--diff-filter` restricts BOTH which commits appear and which file paths are
    listed, so with `status='D'` the file list is exactly the deleted files.

    `--no-renames`: git's default rename detection reports a directory move as
    status R, not D or A, so a bulk move of graveyard size was invisible to
    both `bulk_dels` and `bulk_adds` (coderay-q2r.44). With detection off, a
    move is exactly the D-old-paths + A-new-paths pair the caller expects --
    the old paths did stop existing under this history, whatever renamed them
    in. `show_diff` (used on the commit afterward) keeps rename detection on,
    so the model still sees `rename from/to` and can tell a move from a kill.

    These are commits `git_log_commits` has read and counted, so credentials
    are blanked here and not counted again.
    """
    if not has_commits(repo_path):
        return []
    out = []
    for h, ts, author, subject, files in _records(_log(repo_path, "--no-renames", f"--diff-filter={status}")):
        if len(files) < min_files:
            continue
        dt = datetime.fromtimestamp(ts, timezone.utc)
        out.append({
            "hash": h, "date": dt.strftime("%Y-%m-%d"),
            "author": author, "subject": subject,
            "files": files, "count": len(files), "scope": scope_of(files),
        })
    return out


def dir_period_counts(commits, depth=2):
    """{directory: Counter(period -> commit count)}. One commit counts once per
    distinct directory it touches, so a repo-wide commit doesn't dwarf the rest."""
    counts = defaultdict(Counter)
    for c in commits:
        touched = {scope_of([f], depth=depth) for f in c["files"]}
        for d in touched:
            if d:
                counts[d][c["period"]] += 1
    return counts


def _top_dirs(counts, k):
    """The k busiest directories, ties broken by name.

    `counts` is keyed in the order `dir_period_counts` first saw each directory,
    which comes from iterating a set and so varies between processes. Without
    the name in the key, a stable sort settles ties by that order and the same
    repository yields a different summary run to run (coderay-cxi).
    """
    return sorted(counts, key=lambda d: (-sum(counts[d].values()), d))[:k]


def heatmap_summary(commits, top_k=25, depth=2):
    """Compact directory-by-period view: for each busy directory, its active span,
    peak period, and total commits. Stands in for the full (too big to paste) matrix."""
    counts = dir_period_counts(commits, depth=depth)
    lines = []
    for d in _top_dirs(counts, top_k):
        periods = counts[d]
        peak_period, peak = periods.most_common(1)[0]
        span = sorted(periods)
        lines.append(
            f"{d}/  active {span[0]}..{span[-1]}  peak {peak_period} ({peak} commits)  "
            f"total {sum(periods.values())}"
        )
    return "\n".join(lines)


def pivots_summary(commits, top_k=25, depth=2):
    """When each busy directory was born and when it went quiet: the signal for a
    directory appearing (a new bet) or falling silent (an abandoned one)."""
    counts = dir_period_counts(commits, depth=depth)
    all_periods = sorted({c["period"] for c in commits})
    quiet_before = all_periods[-1] if all_periods else ""
    if len(quiet_before) == len("YYYY-MM-DD"):
        # By day the final period is one day, and "not active in it" flagged
        # nearly every directory as abandoned (PR review). Silence by day is
        # quiet through the final SILENT_TAIL of the span.
        first, last_day = date.fromisoformat(all_periods[0]), date.fromisoformat(quiet_before)
        quiet_before = (last_day - (last_day - first) / SILENT_TAIL).isoformat()
    lines = []
    for d in _top_dirs(counts, top_k):
        span = sorted(counts[d])
        born, last = span[0], span[-1]
        flag = "  <- went silent" if last < quiet_before else ""
        lines.append(f"{d}/  born {born}  last active {last}{flag}")
    return "\n".join(lines)


def top_changes(changes, top_k=20):
    """The bulk changes the survey prompt lists, biggest first."""
    return sorted(changes, key=lambda c: c["count"], reverse=True)[:top_k]


def _changes_summary(changes, top_k=20):
    return "\n".join(f"{c['hash']}  {c['date']}  {c['count']} files  {c['scope']}/  {c['subject']}"
                     for c in top_changes(changes, top_k))


def additions_summary(repo_path, min_files=10, top_k=20):
    return _changes_summary(bulk_changes(repo_path, "A", min_files), top_k)


def deletions_summary(repo_path, min_files=10, top_k=20):
    return _changes_summary(bulk_changes(repo_path, "D", min_files), top_k)


def commits_ascending(commits):
    """git log is newest-first; the era passes read the story oldest-first."""
    return list(reversed(commits))


def era_commits(commits_asc, start, end):
    """Every commit whose period falls in [start, end], inclusive (see `within`)."""
    return [c for c in commits_asc if within(c["period"], start, end)]


def sample_commits(commits, max_n):
    """Thin a long era to at most max_n commits by even stride, keeping the first
    and last. A 17k-commit era pasted whole overwhelms the model; an evenly
    sampled slice keeps the same shape (who, what, when) at a size it reads well."""
    if not max_n or len(commits) <= max_n:
        return commits, False
    if max_n == 1:
        return commits[:1], True
    # max_n points spread evenly from the first index to the last, both ends
    # included, so the count never passes max_n: forcing the last on top of
    # max_n stride points sampled one over the cap (agent-projects-4sl3).
    last = len(commits) - 1
    idx = sorted({round(i * last / (max_n - 1)) for i in range(max_n)})
    return [commits[i] for i in idx], True


def commit_stream(commits):
    """One line per commit: `period | author | scope | subject`."""
    return "\n".join(
        f"{c['period']} | {c['author']} | {scope_of(c['files'])}/ | {c['subject']}"
        for c in commits
    )


def landmarks(era):
    """Five commits sampled across an era's arc: opening, a peak in each third,
    and closing. Each anchors a real diff so the model can't guess from subjects."""
    if not era:
        return []
    picks = [("opening", era[0])]
    n = len(era)
    for label, chunk in (("early", era[:n // 3 or 1]),
                         ("mid", era[n // 3:2 * n // 3] or era),
                         ("late", era[2 * n // 3:] or era)):
        peak_period = Counter(c["period"] for c in chunk).most_common(1)[0][0]
        rep = max((c for c in chunk if c["period"] == peak_period),
                  key=lambda c: len(c["files"]))
        picks.append((label, rep))
    picks.append(("closing", era[-1]))
    # De-dup by hash while preserving the five slots (tiny eras can repeat commits).
    return picks


def is_secret_path(path):
    """True if a file's CONTENTS must never reach a prompt.

    The crawlers' own credential-name rule, so the graveyard redacts every
    file a crawler refuses by name (coderay-q2r.62).
    """
    return credential_named(os.path.basename(path))


def redact_secret_files(diff_text):
    """Drop the body of every file hunk whose path is credential-bearing.

    The graveyard reads bulk DELETIONS, and deleting a committed secret is one
    of the ordinary reasons a file gets deleted -- so `git show -p` on exactly
    the commits this analysis is most interested in hands the model a .env or a
    .pem in full, and it goes to a third-party API (coderay-q2r.34).

    The path stays, and so does the `--stat` summary above it: that a secret
    file was removed is real signal the analysis should report. Only the
    contents go. Filtering here rather than with a git pathspec keeps the stat
    intact, which an `:(exclude)` would also strip.
    """
    parts = _HUNK_HEADER.split(diff_text)  # [preamble, header, hunk, header, hunk, ...]
    out = [parts[0]]
    for header, hunk in zip(parts[1::2], parts[2::2]):
        path = hunk.split("\n", 1)[0]
        if any(is_secret_path(p) for p in _hunk_paths(header, hunk)):
            out.append(f"{header}{path}\n[contents omitted: credential-bearing file]\n")
        else:
            out.append(header + hunk)
    return "".join(out)


def _hunk_paths(header, hunk):
    """Every path a hunk header names, spaces intact.

    git never quotes a space, so `diff --git a/x y b/x y` cannot be tokenized;
    splitting on the last ` b/` recovers both sides whole, and a combined
    (`--cc`) header carries its one path as the rest of the line. The tokenized
    form stays as a fallback.
    """
    first = hunk.split("\n", 1)[0]
    paths = set()
    if header.startswith("diff --git "):
        a, sep, b = first.rpartition(" b/")
        if sep:
            paths.update((_unquote(a), _unquote(b)))
    else:
        paths.add(_unquote(first))
    paths.update(_unquote(p) for p in first.split() if p)
    # A quoted path keeps its spaces too, and only one side may be quoted.
    paths.update(_unquote(p) for p in re.split(r'(?<=") | (?=")', first))
    return {p for p in paths if p}


def _unquote(token):
    """A header path token as a plain path: git C-quotes paths with non-ASCII,
    quotes or control characters, and a/ b/ are prefixes, not a character set."""
    return token.strip('"').removeprefix("a/").removeprefix("b/")


# One hunk of a diff. `at` is the run of @ signs, one more than the hunk has
# marker columns: two in a plain diff, one per parent plus one in a merge's
# combined diff. `context` is the line of the file git copies after them. Every
# line of `body` starts with a marker, but for a blank one under
# diff.suppressBlankEmpty, so no line of the file can end the hunk.
_HUNK = re.compile(r"(?m)^(?P<at>@@+) (?:-\d+(?:,\d+)? )+\+\d+(?:,\d+)? (?P=at)(?P<context>.*)"
                   r"(?P<body>(?:\n(?:[ +\-\\].*)?)*)")

# git cuts the line it copies after `@@` at 80 bytes, and git 2.56 then goes
# back to the end of the last whole character, which is up to 3 bytes shorter.
# A text this long may be a cut one.
_CUT_CONTEXT_BYTES = 80 - 3

# A URL with a password and no `@host` behind it, which no shape rule knows.
_CUT_URL = re.compile(r"://[^\s:/@]*:[^\s/@]+$")

# A `--stat` name git shortened to `...` from inside a file or folder name. It
# starts again at a `/` where there is one, and what follows that is whole.
_CUT_STAT_NAME = re.compile(r"(?m)^ \.\.\.(?!/).*( \| )")


def redact_diff(diff_text):
    """`git show` output with recognized credentials blanked, and their Counts.

    `redact_secret_files` goes first, so a file named like a credential still
    loses its whole body. Then the shared shape rules run on everything that is
    left, headers and message included. They are not enough on their own
    (agent-projects-k6hz):

      - Some of them read from line to line, and need the lines as the file has
        them. A removed line that starts with `--` would have three hyphens
        before its key. So the markers come off a hunk's lines, the content is
        redacted, and the markers go back.
      - git cuts two texts itself, and a key cut short matches no rule: the
        line it copies after `@@` (`_context`) and a long name in `--stat`.
      - A password under a credential's key name in a config file has no shape.
        A config file's hunks get the structural pass as well, as in
        `redact_for_path`.
      - That pass and the one for a private key's body read from line to line,
        and a hunk mixes the lines of several versions of the file. They read
        each version by itself (`_side_by_side`), and the one for a key's body
        then reads the hunk as it stands too.

    The other passes read each line before the one for private keys changes it,
    and a line loses what any of them blanked (`redact_lines`).

    Known limits: a hunk that starts inside a block value (`password: |` with
    the value on the lines under it) or inside a list (`tokens:` with its items
    under it) shows no key name, so the structural pass cannot tell what it is,
    unless git copied that key's line after the `@@`.
    Lines from the middle of a private key, with neither its BEGIN nor its END
    line in the hunk or after the `@@`, are not recognized either. Nor is a very
    short key, or one in pieces of under 40 characters, with more other text
    than key between its BEGIN and END lines. A Secret nested in a list is
    recognized only where its `kind:` and `data:` lines are both in view.

    Pass the text with its carriage returns, decoded from git's bytes: a lone
    one read as a line break leaves the rest of its line without a marker, or
    lets a credential file's body pass for the start of another file. Each
    piece between two becomes a line with the same marker here.
    """
    counts = Counts()
    parts = _HUNK_HEADER.split(redact_secret_files(diff_text.replace("\r\n", "\n")))
    out = [_redact_section(parts[0], counts)]
    for header, section in zip(parts[1::2], parts[2::2]):
        config = any(is_structural_config(p) for p in _hunk_paths(header, section))
        out.append(_redact_section(header + section, counts, config))
    return "".join(out), counts


def _redact_shapes(text, counts):
    text, found = redact_secrets(text)
    counts.merge(found)
    return text


def _redact_section(text, counts, config=False):
    """One file's part of a diff, or the commit header, message and stat."""
    def outside(lines):
        return _redact_shapes(_CUT_STAT_NAME.sub(r" ...\1", lines).replace("\r", "\n"), counts)

    out, end = [], 0
    for hunk in _HUNK.finditer(text):
        out += [outside(text[end:hunk.start()]), _redact_hunk(hunk, counts, config)]
        end = hunk.end()
    return "".join(out) + outside(text[end:])


def _context(hunk):
    """The text after a hunk's second `@@`, or "" where git may have cut it.

    A combined diff cuts it at 39 bytes and leaves the last character out
    whatever the length, so there it always goes. So does a line of a private
    key's body, which git copies with nothing around it to say what it is: a
    full line, or any text where the hunk opens with a key's END line, since it
    may be the short one above that. And so does a text that ends in a URL
    whose password has no `@` after it."""
    text = hunk["context"]
    first = hunk["body"].removeprefix("\n").partition("\n")[0]
    if (len(hunk["at"]) > 2 or len(text.removeprefix(" ").encode("utf-8")) >= _CUT_CONTEXT_BYTES
            or is_key_line(text) or ends_a_key(first) or _CUT_URL.search(text)):
        return ""
    return text


def _redact_hunk(hunk, counts, config):
    width = len(hunk["at"]) - 1
    rows = [(line[:width], piece) for line in hunk["body"].split("\n")[1:]
            for piece in line[width:].split("\r")]
    context = _context(hunk)
    # The line after `@@` is the nearest one above the hunk that starts in the
    # first column, so what the hunk opens with is nested under it. The passes
    # read it as one more line, in every version, also where it is not shown.
    markers = [" " * width, *(marker for marker, _ in rows)]
    lines = [context + "\n", *(content + "\n" for _, content in rows)]
    named = lines
    if config:
        above = hunk["context"].strip()
        if width > 1:   # its last character is missing: `data:` reads `data`
            above = above.split(" #")[0].rstrip().removesuffix(":")
            above = "" if ":" in above else above + ":"
        cleaned, *named = _side_by_side(markers, [above + "\n", *lines[1:]],
                                        lambda version: redact_config_lines(version, partial=True)[0])
        named = [" " + cleaned if context and cleaned != above + "\n" else lines[0], *named]

    def blank_keys(lines):
        """Each version of the file by itself, then the hunk as it stands."""
        if "PRIVATE KEY-----" not in hunk[0]:
            return lines
        above = lines[0] if context else hunk["context"] + "\n"
        first, *rest = blank_key_lines(_side_by_side(markers, [above, *lines[1:]], blank_key_lines))
        return [first if context else lines[0], *rest]

    context, *contents = redact_lines(lines, named, counts, blank_keys).split("\n")[:-1]
    markers = [marker for marker, line in zip(markers[1:], named[1:]) if line]
    head = hunk[0][:hunk.start("context") - hunk.start()] + context
    return "\n".join([head, *(marker + content for marker, content in zip(markers, contents))])


def _side_by_side(markers, lines, clean):
    """A hunk's lines, each with its marker, after `clean`, which takes a list
    of lines that keep their line ends and returns one item for each. A line
    that is "" is gone and is not read.

    A hunk mixes the lines of two versions of a file, or of one more than a
    merge has parents. `clean` gets each version by itself, afresh in every
    hunk. A line changed in any of them is changed, and one gone in any of them
    is gone, whatever the others make of it."""
    # Split at every line break Python knows, as the shared passes split a file.
    pieces = [(i, piece) for i, line in enumerate(lines) for piece in line.splitlines(keepends=True)]
    result = [piece for _, piece in pieces]
    for parent in (*range(len(markers[0])), None):
        mine = [k for k, (i, _) in enumerate(pieces) if _is_in(markers[i].ljust(len(markers[0])), parent)]
        for k, new in zip(mine, clean([pieces[k][1] for k in mine])):
            if result[k] and new != pieces[k][1]:
                result[k] = new
    contents = [[] for _ in lines]
    for (i, _), piece in zip(pieces, result):
        contents[i].append(piece)
    # A line whose last piece is gone still ends.
    return [line and line.removesuffix("\n") + "\n" for line in map("".join, contents)]


def _is_in(marker, parent):
    """True when a hunk line with this marker is in the given parent's version
    of the file, or in the commit's own when `parent` is None. git's note about
    a missing newline (`\\ No newline at end of file`) is in neither."""
    if marker.startswith("\\"):
        return False
    if parent is None:
        return "-" not in marker
    return marker[parent] == ("-" if "-" in marker else " ")


def show_diff(repo_path, commit_hash, max_chars=4000, stat=True, tally=None):
    """`git show` for one commit, truncated. `stat=True` prepends the file summary.

    The text is redacted before truncation (`redact_diff`), so neither a
    credential-bearing file nor part of a recognized key reaches the caller
    wherever the cut lands: a key cut in half no longer matches any rule.
    `tally`, if given, collects the counts, which are of the whole diff.
    """
    # --no-textconv: a .gitattributes driver whose command the target's own
    # .git/config names would otherwise run for every diff read (agent-projects-eae7).
    if is_partial_clone(repo_path):
        return PARTIAL_CLONE_DIFF
    # Bytes, not text=True, which turns a lone carriage return into a line break.
    raw, counts = redact_diff(gitcmd.output(
        repo_path, "show", "-p", "--no-color", "--no-textconv", *(["--stat"] if stat else []),
        "--end-of-options", f"{commit_hash}^{{commit}}").decode("utf-8", errors="replace"))
    if tally is not None:
        tally.merge(counts)
    if len(raw) > max_chars:
        raw = raw[:max_chars] + "\n... [diff truncated]"
    return raw


def is_pure_rename(repo_path, commit_hash, diff_filter):
    """True if this commit's `diff_filter`-status changes are entirely renames:
    with rename detection forced on, none of the paths git would otherwise
    report under that status remain unpaired.

    `bulk_changes` runs with `--no-renames`, so a directory move is visible as
    a bulk deletion on its old paths and a bulk addition on its new ones
    (coderay-q2r.44, coderay-ziw.2) -- but a move isn't a killed feature or a
    real launch, and neither the graveyard nor the era survey should describe
    one as either. `diff_filter` must match the status the candidate was
    collected under: "D" for a bulk_dels candidate, "A" for a bulk_adds one --
    the two aren't interchangeable, since a genuine bulk addition has no "D"
    paths at all and would otherwise look like a pure rename by that filter.
    Required rather than defaulted, since that mismatch fails silently: no
    default status is safe for every caller.

    Assumes `commit_hash` is never a merge commit: every caller sources it
    from `bulk_changes`, and plain `git log --diff-filter --name-only`
    (no `-m`/`--cc`) never emits a diff for a merge commit, so one never
    reaches `bulk_changes`' output in the first place (coderay-6ts.7). A
    merge commit's `-M --diff-filter=<X>` semantics differ from a plain
    commit's (multiple base diffs, not one), so `is_pure_rename` must not be
    pointed at one without reviewing that difference first.
    """
    if is_partial_clone(repo_path):
        return False    # -M reads blob contents; without them a move reads as a real change
    raw = gitcmd.output(
        repo_path, "show", "-M", f"--diff-filter={diff_filter}", "--name-only",
        "--pretty=format:", "--end-of-options", f"{commit_hash}^{{commit}}",
        text=True, errors="replace",
    )
    return not raw.strip()


def repo_root(repo_path):
    """The repository root, or SystemExit if `repo_path` is not it.

    `git -C` walks up to the enclosing .git, so a plain folder inside any repo
    would otherwise be analyzed as its parent, under the wrong name, and the
    parent's full history would go to the model (coderay-q2r.38).
    """
    probe = gitcmd.run(repo_path, "rev-parse", "--show-toplevel",
                       capture_output=True, text=True)
    if probe.returncode != 0:
        raise SystemExit(f"{repo_path}: {probe.stderr.strip() or 'not a git repository'}")
    top = probe.stdout.strip()
    # samefile, not string equality: a case-insensitive filesystem accepts
    # ~/Code/repo for an on-disk ~/code/repo, and git reports the on-disk case.
    if not os.path.samefile(top, repo_path):
        raise SystemExit(f"{repo_path} is not the root of a git repository "
                         f"(git resolves it to {top}); pass the repository root")
    return os.path.realpath(top)


def is_shallow(repo_path):
    """True for a --depth clone, whose log is a fragment of the history (coderay-q2r.38)."""
    return gitcmd.output(repo_path, "rev-parse", "--is-shallow-repository",
                         text=True).strip() == "true"
