"""Find and read a repo's schema, plus its migration history.

The schema is almost never a file literally called `schema`. Most repos
follow one of a few conventions, so we look for them in priority order:

  Prisma (Node/TS)     packages/**/schema.prisma        one typed DSL file
  Rails (Ruby)         db/schema.rb                     one auto-generated file
  Raw SQL              schema.sql                        one dumped file
  Django / SQLAlchemy  **/models.py                      classes, many files
  Go                   **/*.go                           DDL inside string literals, many files

`find_schema` returns the single most-schema-like text it can (concatenating the
Django/SQLAlchemy model files, or the DDL out of the Go files, when there's no
single-file schema). `find_migrations` returns the timestamped migration names,
the chronological record MigrationActs mines.

Everything here is plain filesystem walking; nothing calls an LLM.
"""
import os
import re

from crawl.core import (
    DEFAULT_MAX_FILE_BYTES, DEFAULT_SKIP_DIR, is_test_file, readable, redact_for_path, walk)
from crawl.core.files import DEFAULT_KEEP_EXT
from crawl.core.gosrc import string_literals

# Directories that never hold a schema: the shared skip set, which does not
# prune `migrations`, the one directory this crawler must find.
SKIP_DIRS = DEFAULT_SKIP_DIR

# Prisma and Rails use 14-digit timestamps; Django numbers its migrations
# 0001_, 0002_, ... Requiring six digits matched the first two and silently
# dropped every Django history (coderay-q2r.21).
# The schema is embedded in the tour prompt, the flows prompt and EVERY
# deep-dive batch, so its size is multiplied by the run. Whole files are kept
# and the file count is capped -- never a per-file floor raised, which inverted
# the same budget twice before (coderay-q2r.29).
SCHEMA_BUDGET = 600_000

TIMESTAMP_RE = re.compile(r'^\d{4,}[_-]')  # 20210605225044_init, 0001_initial, ...

# A Go service often keeps its schema as DDL inside string literals and migrates
# in code (coderay-5wu.13). A literal is schema when it begins with a DDL
# statement; an error message that mentions creating a table is prose. The Go
# around the literals is not the schema, and neither is a comment or a rune.
_DDL_STATEMENT = re.compile(
    r'^\s*(?:CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`"\[]?\w+[`"\]]?\s*\('
    r'|CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?[`"\[]?\w+[`"\]]?\s+ON\b'
    r'|ALTER\s+TABLE\s+[`"\[]?\w+[`"\]]?\s+(?:ADD|DROP|RENAME|ALTER|MODIFY)\b)', re.I)
_CREATE_TABLE = re.compile(r'\bCREATE\s+TABLE\b', re.I)
_DDL_HINT = ("CREATE TABLE", "ALTER TABLE", "CREATE INDEX", "CREATE UNIQUE INDEX")
MAX_SCHEMA_FILES = 40

# Stamped into the text where _read cut a single-file schema at its limit.
# Only that path truncates: _join_within_budget drops whole blocks instead, and
# the embedded-SQL path reads with no limit at all, so a schema longer than the
# budget is not on its own evidence that anything was cut (coderay-05w.1 review).
TRUNCATION_MARKER = "# ===== TRUNCATED"


def embedded_sql(go_text):
    """The string literals of a Go source file that begin with a DDL statement
    (CREATE TABLE, CREATE INDEX, ALTER TABLE), escapes resolved and joined, or
    "" when none do."""
    return "\n".join(lit.strip() for lit in string_literals(go_text) if _DDL_STATEMENT.match(lit))


def _join_within_budget(blocks, marker, budget=SCHEMA_BUDGET):
    """Concatenate (rel, text) blocks under `budget`, whole blocks and fewer of
    them rather than shorter ones (coderay-q2r.29); `marker` is the target
    language's comment lead so the model reads the header as a comment.

    Returns (text, kept_rels, budget_cut_rels). The third is the candidates the
    BUDGET left out, which is a smaller set than everything left out: a
    candidate past MAX_SCHEMA_FILES is never considered at any budget, so
    advising a reader to raise --codebase-budget for it would name a lever that
    admits none of them (PR #133 review)."""
    parts, total, kept = [], 0, []
    considered = blocks[:MAX_SCHEMA_FILES]
    for rel, text in considered:
        block = f"{marker} ===== {rel} =====\n{text}"
        if total + len(block) > budget and parts:
            break
        parts.append(block)
        total += len(block)
        kept.append(rel)
    return ("\n\n".join(parts), kept,
            _left_out([rel for rel, _text in considered], kept))


def _walk(root):
    return walk(root, SKIP_DIRS)


def _read(path, repo=None, limit=None, tally=None):
    # The schema file may be a symlink out of the target repo, and it is
    # embedded in the tour prompt, the flows prompt and every deep-dive batch
    # (coderay-q2r.28), and a symlink to an in-repo credential file is refused
    # by its target name (coderay-q2r.56).
    if repo is not None and not readable(repo, path):
        return ""
    try:
        text = open(path, encoding='utf-8', errors='replace').read()
    except OSError:
        return ""
    text, counts = redact_for_path(path, text, repo=repo)
    if tally is not None:
        tally.merge(counts)
    if limit is not None and len(text) > limit:
        return text[:limit] + f"\n\n{TRUNCATION_MARKER} at {limit:,} chars =====\n"
    return text


def _one_file(kind, repo, path, text):
    """The result for a schema that is one file: `path` and `files` agree. A
    single file is truncated rather than dropped, so nothing is left out by name."""
    rel = os.path.relpath(path, repo)
    return {"kind": kind, "path": rel, "files": [rel], "dropped": [], "budget_cut": [],
            "text": text}


def find_schema(repo, override=None, budget=SCHEMA_BUDGET, tally=None):
    """Return {kind, path, files, dropped, text}: `path` names the schema for a
    reader (a sentence for the models and embedded-SQL cases), `files` lists what
    was read for the manifest and `dropped` the candidates the budget left out of
    a multi-file schema. `override` forces a specific file. `budget` caps the
    text in characters. `tally`, if given, collects the redaction counts from
    every file read (crawl.core.Counts)."""
    if override:
        # No containment check: --schema is the user pointing at their own file,
        # and an absolute path is an advertised feature of the flag. Unlike a
        # path the crawl or the model produced, this one is not untrusted input.
        p = override if os.path.isabs(override) else os.path.join(repo, override)
        return _one_file("override", repo, p, _read(p, repo, budget, tally))

    prisma, rails, sql, models, go_files = [], [], [], [], []
    for dirpath, _dirnames, filenames in _walk(repo):
        for f in filenames:
            full = os.path.join(dirpath, f)
            if f == "schema.prisma":
                prisma.append(full)
            elif f == "schema.rb" and os.path.basename(dirpath) == "db":
                rails.append(full)
            elif f == "schema.sql":
                sql.append(full)
            elif f == "models.py":
                models.append(full)
            elif f.endswith(".go") and not is_test_file(f):
                go_files.append(full)

    if prisma:
        # Prefer the largest schema.prisma (the app's, not a package fixture).
        path = max(prisma, key=lambda p: os.path.getsize(p))
        return _one_file("prisma", repo, path, _read(path, repo, budget, tally))
    if rails:
        path = rails[0]
        return _one_file("rails", repo, path, _read(path, repo, budget, tally))
    if sql:
        path = max(sql, key=lambda p: os.path.getsize(p))
        return _one_file("sql", repo, path, _read(path, repo, budget, tally))
    if models:
        # No single-file schema: concatenate the model files (Django/SQLAlchemy).
        models = sorted(models, key=lambda p: os.path.getsize(p), reverse=True)
        rels = [os.path.relpath(m, repo) for m in models]
        text, kept, budget_cut = _join_within_budget(
            [(rel, _read(m, repo, budget, tally)) for rel, m in zip(rels, models)], "#", budget)
        note = "" if len(kept) == len(models) else f" of {len(models)} found"
        return {"kind": "models", "path": f"{len(kept)} models.py files{note}",
                "files": kept, "dropped": _left_out(rels, kept),
                "budget_cut": budget_cut, "text": text}

    # Go, last: a models.py is a convention, DDL inside string literals is a
    # heuristic, and reading every Go file is the costly part, so it only
    # happens when nothing else was found. A file over the per-file cap is a
    # generated one and is not read.
    embedded = []
    for full in go_files:
        try:
            if os.path.getsize(full) > DEFAULT_MAX_FILE_BYTES:
                continue
        except OSError:
            continue
        text = _read(full, repo, tally=tally)
        if not any(hint in text.upper() for hint in _DDL_HINT):
            continue
        ddl = embedded_sql(text)
        if ddl:
            embedded.append((len(_CREATE_TABLE.findall(ddl)), full, ddl))
    if embedded:
        # The file creating the most tables first; a file of ALTERs follows,
        # since the columns it adds are part of the schema too.
        embedded.sort(key=lambda e: (-e[0], e[1]))
        blocks = [(os.path.relpath(full, repo), ddl) for _c, full, ddl in embedded]
        text, kept, budget_cut = _join_within_budget(blocks, "--", budget)
        note = "" if len(kept) == len(embedded) else f" of {len(embedded)} found"
        return {"kind": "embedded-sql",
                "path": f"{len(kept)} Go file{'s' if len(kept) != 1 else ''} with embedded SQL ({', '.join(kept)}){note}",
                "files": kept, "dropped": _left_out([rel for rel, _ddl in blocks], kept),
                "budget_cut": budget_cut, "text": text}

    return {"kind": None, "path": None, "files": [], "dropped": [], "budget_cut": [],
            "text": ""}


# What --propose-patterns asks the model for, and the extensions its patterns
# may reach: the walker's defaults plus Prisma's, which is not among them
# (coderay-ful.6).
PROPOSE_WHAT = ("the files that define the database schema: table or model definitions, "
                "SQL DDL, ORM model classes, or a schema DSL file")
PROPOSE_EXT = DEFAULT_KEEP_EXT | {".prisma"}


def from_proposal(repo, rels, budget=SCHEMA_BUDGET, tally=None):
    """The schema record for files model-proposed patterns matched, read and
    joined like a multi-file schema: whole files, fewer of them, under budget."""
    # The conventions never read a test file, and a fixture class would read
    # as a table (PR review), so the proposal's matches are filtered the same way.
    rels = [rel for rel in rels if not is_test_file(os.path.basename(rel))]
    # Read no more than the join could keep: at most MAX_SCHEMA_FILES, and none
    # past the point the budget is spent, however broad the pattern (PR review).
    blocks, total, reached = [], 0, 0
    for rel in rels[:MAX_SCHEMA_FILES]:
        if total >= budget:
            break
        reached += 1
        text = _read(os.path.join(repo, rel), repo, budget, tally)
        if text.strip():
            blocks.append((rel, text))
            total += len(text)
    text, kept, budget_cut = _join_within_budget(blocks, "#", budget)
    # A match the read never reached is out for the budget's sake too, and the
    # drop note is sized from this list (PR review). Past MAX_SCHEMA_FILES it is
    # the cap's doing, which no budget would undo, as in _join_within_budget.
    budget_cut = budget_cut + rels[reached:MAX_SCHEMA_FILES]
    note = "" if len(kept) == len(rels) else f" of {len(rels)} matched"
    return {"kind": "proposed",
            "path": f"{len(kept)} file{'s' if len(kept) != 1 else ''} found by model-proposed patterns{note}",
            "files": kept, "dropped": _left_out(rels, kept), "budget_cut": budget_cut, "text": text}


def _left_out(candidates, kept):
    """The candidate files the budget (or MAX_SCHEMA_FILES) left out of the
    concatenation, in candidate order (coderay-05w.4)."""
    chosen = set(kept)
    return [rel for rel in candidates if rel not in chosen]


def find_migrations(repo):
    """Return (dir_relpath, [names oldest-first], [paths]) for the repo's
    migration history.

    Handles Prisma (a `migrations/` dir of timestamped subfolders), Rails
    (`db/migrate/*.rb`), Django (`**/migrations/0*.py`), and the goose and
    golang-migrate `.sql` layouts, counting an up/down pair once. Picks the
    migration directory with the most timestamped entries.

    The names are for display and the prompt: an extension stripped and an
    up/down pair folded into one. `paths` holds the repo-relative entry behind
    each name, the `.up` file for a pair, so --verbose lists something a reader
    can open and its count still equals the names' (coderay-878.6)."""
    best = None  # (count, reldir, names, paths)
    for dirpath, _dirnames, filenames in _walk(repo):
        base = os.path.basename(dirpath)
        if base not in ("migrations", "migrate"):
            continue
        reldir = os.path.relpath(dirpath, repo)
        found = []      # (name, entry)
        for entry in sorted(os.listdir(dirpath)):
            if not TIMESTAMP_RE.match(entry):
                continue
            # Prisma: subdirs. Rails/Django: files. Strip a file extension for display.
            name = os.path.splitext(entry)[0] if "." in entry else entry
            # golang-migrate: 000001_init.up.sql and .down.sql are one migration.
            if name.endswith(".down"):
                continue
            if name.endswith(".up"):
                name = name[:-3]
            if name and not name.startswith("__"):
                found.append((name, entry))
        if len(found) > (best[0] if best else 0):
            best = (len(found), reldir, [n for n, _ in found],
                    [os.path.normpath(os.path.join(reldir, e)) for _, e in found])
    if not best:
        return None, [], []
    return best[1], best[2], best[3]
