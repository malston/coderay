"""Tour the data model and the migrations that shaped it."""

import sys

from pocketflow import Flow

from crawl.core import Counts, OverviewNode
from crawl.core.render import Section, Theme, esc, md
from crawl.core.runner import repo_name_of, require_directory, run_analysis
from crawl.core.text import codebase_budget_argument
from .schema_find import (PROPOSE_EXT, SCHEMA_BUDGET, SKIP_DIRS, TRUNCATION_MARKER,
                          find_migrations, find_schema)
from crawl.core import patterns
from crawl.core.drop_advice import CONVENTION_NOTE, significant_drop
from crawl.core.preview import Preview, aborts
from crawl.core.estimate import Prompt, cached_prefix_chars, overview_prompt, shell_chars
from .nodes import (FindSchema, SchemaTour, TraceFlows, TableDeepDive,
                    MigrationActs, MIGRATION_FLOOR, NO_SCHEMA)

NAME = "schema"
# What the first node reads from the repo; left out of run_state.json on failure.
INPUT_KEYS = frozenset({"schema"})

ENV_DEFAULTS = {}

def _migration_skip_note(shared):
    n = len(shared.get("migration_names", []))
    if n < MIGRATION_FLOOR:
        return (f"skipped &mdash; only {n} migrations found "
                "(too few, or history squashed)")
    return f"no acts written &mdash; the pass over {n} migrations produced none"

def _migration_md_skip_note(shared):
    n = len(shared.get("migration_names", []))
    if n < MIGRATION_FLOOR:
        return f"_Skipped: only {n} migrations found._\n"
    return f"_No acts written: the pass over {n} migrations produced none._\n"

SECTIONS = [
    Section("01", "The tour",
            "the schema as a story, one cluster at a time",
            "tour", 400, "tour_md"),
    Section("02", "The flows",
            "one user action, many tables, in order",
            "flows", 400, "flows_md"),
    Section("03", "Table deep dive",
            "columns are decisions, indexes are the hot queries",
            "deep", 480, "deepdive_md"),
    Section("04", "Migration history",
            "the roadmap the live schema erases",
            "acts", 420, "migration_md",
            when_empty="skip-note",
            skip_note=_migration_skip_note,
            md_skip_note=_migration_md_skip_note),
]

def _page_name(shared, name):
    return shared.get("product_name") or name

def _subtitle(shared):
    welcome = (shared.get("overview") or {}).get("welcome", "")
    return (md(welcome) or md(shared.get("one_liner", ""))
            or "The data model, read four ways.")

def _hero_prefix(shared):
    erd = shared.get("erd", "")
    if not erd:
        return ""
    n_tables = len(shared.get("table_list", []))
    return ('    <section class="hero-diagram">\n'
            f'      <div class="hero-diagram-cap">The whole schema at a glance &mdash; '
            f'{n_tables} core tables and how they connect</div>\n'
            f'      <div class="diagram"><pre class="mermaid">{esc(erd)}</pre></div>\n'
            '    </section>\n')

def _footer(shared):
    # The path already says "N files of M found" where files were left out; the
    # footer adds why, as interfaces' does (coderay-2o3.3).
    cut = len(shared.get("schema_budget_cut", []))
    return (f"Read from {esc(shared.get('schema_path', ''))} &middot; "
            f"{len(shared.get('table_list', []))} core tables &middot; "
            f"{len(shared.get('migration_names', []))} migrations."
            + (f" {cut} schema file{'s' if cut != 1 else ''} {'were' if cut != 1 else 'was'} "
               "cut by the codebase budget." if cut else "")
            + (" The schema was truncated at the codebase budget, so the model read less "
               "than the whole file." if TRUNCATION_MARKER in shared.get("schema", "") else "")
            + patterns.footer_note(shared))

def _md_preamble(shared):
    one_liner = shared.get("one_liner")
    return (f"_{one_liner}_\n" if one_liner else "") + patterns.md_note(shared)

THEME = Theme(
    title_suffix="schema", eyebrow="Schema",
    accent="#6941c6", accent_soft="#f4f0ff",
    hero_from="#2b1c4d", hero_to="#12091f",
    eyebrow_color="#c4b5fd", eyebrow_bar="#a78bfa",
    sub_color="#d6cff0", card_top_from="#fbfaff",
    subtitle=_subtitle, footer=_footer, md_preamble=_md_preamble,
    hero_prefix=_hero_prefix, page_name=_page_name,
)

def add_arguments(parser):
    parser.add_argument("--schema", default=None,
                        help="path to the schema file, relative to the repo "
                             "(overrides autodetect)")
    parser.add_argument("--codebase-budget", **codebase_budget_argument(SCHEMA_BUDGET))
    parser.add_argument(patterns.FLAG, action="store_true", **patterns.flag_help("a schema"))

def crawl(args):
    """The crawl step, run once and projected two ways by preview and
    prompt_plan. Returns the schema record, the migration names the prompt
    carries, and the repo-relative file behind each; the shape stays private
    to this analysis (coderay-lfd)."""
    schema = find_schema(args.repo_path, args.schema, args.codebase_budget)
    _mig_dir, mig_names, mig_paths = find_migrations(args.repo_path)
    # What a pattern call would list, when a real run would make one: no
    # model call here, only the walk it would send (coderay-ful.6).
    pattern_paths = (patterns.walk_paths(args.repo_path, keep_ext=PROPOSE_EXT, skip_dirs=SKIP_DIRS)
                     if _proposes(args, schema) else None)
    return schema, mig_names, mig_paths, pattern_paths


def _proposes(args, schema):
    """Whether a real run would ask the model for patterns."""
    return getattr(args, "propose_patterns", False) and not args.schema and not schema["files"]


def preview(args, crawled=None) -> Preview:
    """What the crawl step found, before any LLM call: the schema files read (by
    convention, or named by --schema) and the migration directory with the most
    timestamped entries.

    find_schema names a file before it reads it, so a --schema path that is
    missing, unreadable or refused comes back named with empty text. Counting the
    name would report a file this command never read."""
    schema, mig_names, mig_paths, pattern_paths = crawl(args) if crawled is None else crawled
    read = schema["files"] if schema["text"] else []
    notes = []
    if schema["files"] and not schema["text"]:
        notes.append(f"{schema['path']} could not be read: missing, unreadable, "
                     "or refused as credential-named.")
    elif TRUNCATION_MARKER in schema["text"]:
        notes.append(f"The schema was truncated at the {args.codebase_budget:,}-char budget; "
                     "the model reads less than the whole file.")
    if read:
        notes.append(f"Schema read from {schema['path']} ({schema['kind']}).")
        # The budget's own cuts, not everything left out: a candidate past
        # MAX_SCHEMA_FILES is never considered at any budget, so naming
        # --codebase-budget for it would be a lever that admits none of them
        # (PR #133 review).
        cut = schema["budget_cut"]
        if significant_drop(len(cut), len(read)):
            notes.append(CONVENTION_NOTE)
    elif pattern_paths is not None:
        notes.append(patterns.preview_note(len(pattern_paths)))
    else:
        notes.append(aborts(NO_SCHEMA))
    if mig_names and len(mig_names) < MIGRATION_FLOOR:
        notes.append(f"{len(mig_names)} migrations is below the floor of {MIGRATION_FLOOR}; "
                     "a real run skips the migration pass entirely.")
    return {"counts": {"schema files read": len(read), "migrations found": len(mig_paths)},
            "files": {"schema": read, "migrations": mig_paths,
                      "left out of the schema": schema["dropped"]},
            "included": read, "dropped": schema["dropped"], "notes": notes}


def sent(shared):
    """What left the machine: the schema files read, and the names (not the
    bodies) of the migrations the acts prompt listed; below MIGRATION_FLOOR
    that prompt is never built and none go (coderay-3eu)."""
    return patterns.sent_paths(shared, {"files": shared.get("schema_files", []),
                                        "migration_names": shared.get("migrations_sent", [])})


def init_shared(args):
    return {"repo_path": args.repo_path,
            "schema_override": getattr(args, "schema", None),
            "codebase_budget": args.codebase_budget,
            "propose_patterns": getattr(args, "propose_patterns", False),
            "redactions": Counts()}

def build_flow():
    find, tour = FindSchema(), SchemaTour()
    flows, deep = TraceFlows(), TableDeepDive()
    migrations = MigrationActs()
    overview = OverviewNode(overview_spec)
    find >> tour >> flows >> deep >> migrations >> overview
    return Flow(start=find)

def overview_spec(shared):
    """The analysis-specific bits the shared OverviewNode needs (see crawl/core/nodes.py)."""
    name = shared.get("product_name") or repo_name_of(shared["repo_path"]) or shared["repo_path"]
    return {
        "name": name,
        "what": "a database schema as a map of the business",
        "sections": [
            ("The tour", "the schema told as a story, one cluster of tables at a time, with a diagram"),
            ("The flows", "which tables a single user action reads and writes, in order"),
            ("Table deep dive", "the columns and indexes that carry each table's real decisions"),
            ("Migration history", "the product eras the live schema hides"),
        ],
        "facts": (f"{name}: {shared.get('one_liner', '')}. "
                  f"{len(shared.get('table_list', []))} core tables, "
                  f"{len(shared.get('migration_names', []))} migrations."),
    }



def sample_text(crawled):
    """The repository text a token count samples."""
    # Source only, as interfaces' (PR review).
    schema, _migrations, _paths, _pattern_paths = crawled
    return schema["text"]


def prompt_plan(args, crawled):
    """Four prompts plus the overview. Two counts are not fixed: the deep dive
    batches the tables SchemaTour names, and the migration pass does not run at
    all below MIGRATION_FLOOR. The crawl already found the migrations, so that
    second one is known exactly.

    The body is the schema text alone. The migration names also reach a prompt,
    but as names, not text, and they are sized separately below."""
    from .nodes import (BATCH_ESTIMATE, MIGRATION_FLOOR, PROMPTS_DIR,
                        TABLE_ESTIMATE, TableDeepDive)
    schema, migrations, _paths, pattern_paths = crawled
    body = len(schema["text"])
    acts = 1 if len(migrations) >= MIGRATION_FLOOR else 0
    first, note = [], ""
    if pattern_paths:
        # The model picks the files, so the schema is sized at the most the
        # budget lets it be: a ceiling, not an expectation (coderay-ful.6).
        first, body, note = ([patterns.estimate_prompt(pattern_paths)], args.codebase_budget,
                             patterns.CEILING_NOTE)
    return first + [
        Prompt("schema-tour.md", shell_chars(PROMPTS_DIR, "schema-tour.md", (), bundled=True),
               body, (1, 1), cached_chars=cached_prefix_chars(body), note=note),
        Prompt("trace-flows.md",
               shell_chars(PROMPTS_DIR, "trace-flows.md", ("table_list",), bundled=True),
               body, (1, 1), cached_chars=cached_prefix_chars(body), note=note),
        Prompt("table-deep-dive.md",
               shell_chars(PROMPTS_DIR, "table-deep-dive.md",
                           ("table_list", "product_name", "one_liner"), bundled=True),
               body, (BATCH_ESTIMATE, BATCH_ESTIMATE),
               cached_chars=cached_prefix_chars(body),
               note=f"assumes the {TABLE_ESTIMATE} core tables schema-tour.md asks for, "
                    f"{TableDeepDive.BATCH} per call; the real count is that pass's answer"
                    + (f"; {note}" if note else "")),
        Prompt("migration-acts.md",
               shell_chars(PROMPTS_DIR, "migration-acts.md", ("migration_names",)),
               sum(len(m) + 1 for m in migrations), (acts, acts)),
    ] + [overview_prompt()]


def run(args) -> None:
    require_directory(args.repo_path)
    run_analysis(sys.modules[__name__], args)
