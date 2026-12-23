"""Schema nodes: project a flat schema file into four focused views.

One node per prompt:
  1. FindSchema     locate + read the schema file and migration history
  2. SchemaTour     narrate it as a story + a Mermaid ERD
  3. TraceFlows     trace 3-6 user actions across the tables
  4. TableDeepDive  read the columns + indexes of the ~20 core tables
  5. MigrationActs  cluster the migration folder into product eras

SchemaTour runs first because its ERD names the ~20 core tables that the flows
and deep-dive passes then reuse. Each LLM node uses Node(max_retries=3, wait=2).
"""
import re
from importlib import resources

from pocketflow import Node

from crawl.core.drop_advice import convention_pointer, significant_drop
from crawl.core import CARD_START, Counts, bundle_first, card_call, untrusted, prompt_label, read_prompt, fill, extract_mermaid
from crawl.core import patterns
from crawl.core.runner import repo_name_of
from . import schema_find as sf

PROMPTS_DIR = resources.files("crawl.analyses.schema") / "prompts"

# Below this many migrations MigrationActs skips its LLM call rather than
# inviting the model to invent a roadmap. The section's skip note reads it
# too, so the note can tell that deliberate skip apart from a pass that ran
# and produced nothing (coderay-q2r.23).
MIGRATION_FLOOR = 4

# TableDeepDive sends its prompt once per BATCH tables, and the table list comes
# from SchemaTour's diagram, which schema-tour.md asks to cover this many. A
# pre-flight estimate has no table list, so it sizes the batch count from this.
# tests/test_call_bounds.py pins it to what that prompt still says.
TABLE_ESTIMATE = 20



def load_prompt(name):
    return read_prompt(PROMPTS_DIR, name)


def schema_table_names(schema_text):
    """Every table/model name declared in the schema, lowercased, for filtering."""
    names = set()
    # The Rails pattern is separate from the SQL one on purpose: schema.rb
    # writes create_table "users", with an underscore where CREATE TABLE has a
    # space, so \\s+ never matched it and Rails repos came back empty
    # (coderay-q2r.22).
    # The SQL pattern skips an optional IF NOT EXISTS, an optional schema
    # qualifier, and accepts ", ` or [ quoting. Without those, IF NOT EXISTS
    # put "if" in the set and public.orders put "public" -- worse than a miss,
    # because known filters the ER diagram against it (coderay-q2r.26).
    for pat in (r'\bmodel\s+(\w+)',
                r'CREATE\s+(?:\w+\s+)*?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?'
                r'(?:[`"\[]?\w+[`"\]]?\s*\.\s*)?[`"\[]?(\w+)[`"\]]?',
                r'\bcreate_table\s+["\':]?(\w+)',
                r'class\s+(\w+)\s*\([^)]*Model'):
        names |= {m.group(1).lower() for m in re.finditer(pat, schema_text, re.IGNORECASE)}
    return names


# Declarations in the ORMs a --propose-patterns schema tends to be written in
# (coderay-ful.6): a class (SQLAlchemy, TypeORM), a Go struct (GORM), a table
# name given as a string (SQLAlchemy __tablename__ and Table(), Drizzle's
# pgTable/mysqlTable/sqliteTable) and a Mongoose model.
_ORM_DECLARATIONS = (r'\bclass\s+(\w+)',
                     r'\btype\s+(\w+)\s+struct\b',
                     r'__tablename__\s*=\s*["\'](\w+)',
                     r'\b(?:pg|mysql|sqlite)?[Tt]able\(\s*["\'](\w+)',
                     r'\bmodel\(\s*["\'](\w+)')


def proposed_table_names(schema_text):
    """Names declared in a schema found by model-proposed patterns, lowercased."""
    return {m.group(1).lower() for pat in _ORM_DECLARATIONS
            for m in re.finditer(pat, schema_text)}


def tables_from_erd(erd, known):
    """Ordered, de-duplicated entity names appearing in an erDiagram's
    relationship lines, kept only if they match a real table in the schema."""
    seen, out = set(), []
    for a, b in re.findall(r'^\s*(\w+)\s+[|}o{.\-]+\s+(\w+)\s*:', erd, re.MULTILINE):
        for name in (a, b):
            if name.lower() in known and name.lower() not in seen:
                seen.add(name.lower())
                out.append(name)
    return out


def tables_from_headers(md, known=None):
    """Fallback: backticked table names inside `### Step ... (`A`, `B`)` headers.

    `known` filters against the tables the schema really declares, the same way
    tables_from_erd does. Without it the fallback path -- taken exactly when the
    ERD was unparseable -- let invented names into table_list, where they drive
    the flows and deep-dive prompts and are rendered as schema facts
    (coderay-q2r.32). A header also backticks column names and types, so this
    filters more than hallucinations.
    """
    seen, out = set(), []
    for line in md.splitlines():
        if line.startswith("###"):
            for name in re.findall(r'`(\w+)`', line):
                if name.lower() in seen:
                    continue
                if known is not None and name.lower() not in known:
                    continue
                seen.add(name.lower())
                out.append(name)
    return out


NO_SCHEMA = ("No schema file found. Point --schema at it "
             "(e.g. packages/prisma/schema.prisma), or pass --propose-patterns to have "
             "the model suggest where to look.")
NO_SCHEMA_PROPOSED = ("No schema text to send: the conventions found nothing, and what "
                      "model-proposed patterns matched was empty or unreadable. {}")


class FindSchema(Node):
    """The crawl step, and the only node here that reads the repository. Locates
    the schema by convention or by --schema, reads it within the budget, and
    finds the migration directory with the most timestamped entries
    (schema_find). When the conventions found nothing and the run passed
    --propose-patterns, asks the model once for patterns and reads what they
    match (crawl.core.patterns, coderay-ful.6). Otherwise stops the run before
    any paid call when no schema text was read. Writes `schema`, `schema_kind`,
    `schema_path`, `schema_files`, `migration_dir` and `migration_names`, and
    `proposed_patterns` and `pattern_paths_sent` after a pattern call."""
    def prep(self, shared):
        return (shared["repo_path"], shared.get("schema_override"),
                shared.get("codebase_budget", sf.SCHEMA_BUDGET),
                shared.setdefault("redactions", Counts()),
                shared.get("propose_patterns", False),
                shared.setdefault("pattern_paths_sent", []))

    def exec(self, inputs):
        repo, override, budget, redactions, propose, listed = inputs
        schema = sf.find_schema(repo, override, budget, tally=redactions)
        proposal = None
        # Only when the conventions matched no file: a schema found but empty
        # or unreadable is not "found nothing" (PR review).
        if propose and not override and not schema["files"]:
            proposal = patterns.propose(repo, sf.PROPOSE_WHAT, keep_ext=sf.PROPOSE_EXT,
                                        skip_dirs=sf.SKIP_DIRS, listed_out=listed)
            schema = sf.from_proposal(repo, proposal.found(), budget, redactions)
        mig_dir, mig_names, _mig_paths = sf.find_migrations(repo)
        return schema, mig_dir, mig_names, proposal

    def post(self, shared, prep_res, exec_res):
        schema, mig_dir, mig_names, proposal = exec_res
        if proposal is not None:
            patterns.record(shared, proposal)
        if not schema["text"]:
            # SystemExit, not assert: python -O strips asserts (coderay-q2r.50).
            raise SystemExit(NO_SCHEMA_PROPOSED.format(shared["proposed_patterns"])
                             if proposal is not None else NO_SCHEMA)
        shared["schema"] = schema["text"]
        shared["schema_kind"] = schema["kind"]
        shared["schema_path"] = schema["path"]
        shared["schema_files"] = schema["files"]
        shared["schema_budget_cut"] = schema["budget_cut"]
        shared["migration_dir"] = mig_dir
        shared["migration_names"] = mig_names
        print(f"  Schema: {schema['path']} ({schema['kind']}, {len(schema['text']):,} chars); "
              f"{len(mig_names)} migrations")
        if sf.TRUNCATION_MARKER in schema["text"]:
            # preview()'s other half of the same fact: a single-file schema is
            # truncated rather than dropped, so budget_cut below never fires for
            # it and the run would otherwise read as complete (coderay-2o3.2).
            _repo, _override, budget, _tally, _propose, _listed = prep_res
            print(f"  The schema was truncated at the {budget:,}-char budget; "
                  "the model reads less than the whole file.", flush=True)
        # The same two counts preview() gates on. It reads them as
        # `schema["files"] if schema["text"] else []`; the empty-text case has
        # already raised above, so the files list alone is that same number.
        cut = schema["budget_cut"]
        if significant_drop(len(cut), len(schema["files"])):
            _repo, override, budget, _tally, _propose, _listed = prep_res
            print(f"  {len(cut)} schema files were cut by the codebase budget. "
                  + convention_pointer("schema", shared["repo_path"], budget, schema=override,
                                       propose=proposal is not None),
                  flush=True)


class SchemaTour(Node):
    """The first LLM pass. Asks for the schema told as a story with an ER diagram,
    a product name and a one-liner. The core tables it names, filtered against
    the tables the schema actually declares, are what TraceFlows and
    TableDeepDive then reuse. Writes `product_name`, `one_liner`, `erd`,
    `tour_md` and `table_list`."""
    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared):
        # The dict counts rejected replies across this run's tries (card_call).
        return bundle_first(shared["schema"], load_prompt("schema-tour.md")), {}

    def exec(self, inputs):
        prompt, rejected = inputs
        with prompt_label("schema-tour"):
            return card_call(prompt, rejected, "tour produced no `###` step cards")

    def post(self, shared, prep_res, exec_res):
        md = exec_res
        prod = re.search(r"\*\*Product:\*\*\s*(.+)", md)
        one = re.search(r"\*\*Schema one-?liner:\*\*\s*(.+)", md, re.IGNORECASE)
        erd = extract_mermaid(md, "erDiagram")
        known = schema_table_names(shared["schema"])
        if shared.get("schema_kind") == "proposed":
            # Model-proposed patterns reach ORMs the declaration patterns above
            # do not know, and a stray match there (`model for` in a comment)
            # must not shut those names out, so the two are combined. Still
            # declarations, not every word: a column or a type is not a table
            # (PR review).
            known |= proposed_table_names(shared["schema"])
        tables = tables_from_erd(erd, known) or tables_from_headers(md, known)

        # repo_name_of, not os.path.basename: the latter yields "." for a
        # relative repo path, which then becomes the page title and is fed
        # to the deep-dive prompt as the product name (coderay-q2r.20).
        shared["product_name"] = (prod.group(1).strip() if prod
                                  else repo_name_of(shared["repo_path"]))
        shared["one_liner"] = one.group(1).strip() if one else ""
        shared["erd"] = erd
        shared["tour_md"] = md
        shared["table_list"] = tables
        print(f"  Tour: {len(tables)} core tables"
              + (f" (ERD: {len(erd.splitlines())} lines)" if erd else " (no ERD parsed)"))


class TraceFlows(Node):
    """One LLM call. Given the schema and SchemaTour's core tables, follows one
    user action across the tables it touches, one card per action. Writes
    `flows_md`."""
    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared):
        # The dict counts rejected replies across this run's tries (card_call).
        return bundle_first(shared["schema"], fill(
            load_prompt("trace-flows.md"),
            table_list=untrusted(", ".join(f"`{t}`" for t in shared["table_list"]), "tables"))), {}

    def exec(self, inputs):
        prompt, rejected = inputs
        with prompt_label("trace-flows"):
            return card_call(prompt, rejected, "flows produced no `###` action cards")

    def post(self, shared, prep_res, exec_res):
        shared["flows_md"] = exec_res
        print(f"  Flows: {exec_res.count(chr(35) + '##')} actions traced")


class TableDeepDive(Node):
    """Review the core tables in small batches, not all at once.

    A single call for 20 detailed cards overflows the model's output budget
    (a chatty model spends most of it 'thinking' and truncates the cards
    mid-table). Batching a few tables per call keeps every card complete."""
    BATCH = 4

    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared):
        # Each batch is a paid call, so finished ones land in shared as they
        # arrive: a failure that ends the run leaves the cards already bought
        # for the run-state dump, and a retry attempt resumes after them
        # instead of buying them again (coderay-5wu.3). post joins them into
        # the markdown the renderer reads. exec sees no shared, so it is
        # handed the list.
        shared["deepdive_cards"] = []
        return {
            "schema": shared["schema"],
            "product_name": shared["product_name"],
            "one_liner": shared["one_liner"],
            "tables": shared["table_list"],
            "template": load_prompt("table-deep-dive.md"),
            "cards": shared["deepdive_cards"],
            # Counts rejected replies across this run's tries, each batch's
            # prompt apart (card_call).
            "rejected": {},
        }

    def exec(self, ctx):
        tables = ctx["tables"]
        cards = ctx["cards"]
        for batch_no, i in enumerate(range(0, len(tables), self.BATCH)):
            if batch_no < len(cards):
                continue  # bought on an earlier attempt
            batch = tables[i:i + self.BATCH]
            print(f"  Deep dive: tables {i+1}-{i+len(batch)} of {len(tables)}")
            prompt = bundle_first(ctx["schema"], fill(
                ctx["template"],
                product_name=ctx["product_name"],
                one_liner=ctx["one_liner"],
                table_list=untrusted(", ".join(f"`{t}`" for t in batch), "tables")))
            with prompt_label("table-deep-dive"):
                md = card_call(prompt, ctx["rejected"],
                               f"deep-dive produced no `###` cards for {batch}")
            # Keep only from the first card header on, so any preamble is dropped
            # and the batches concatenate into one clean stream of cards. The
            # search finds one, since card_call accepted the reply by it.
            cards.append(md[CARD_START.search(md).start():])
        return "\n\n".join(cards)

    def post(self, shared, prep_res, exec_res):
        shared["deepdive_md"] = exec_res
        print(f"  Deep dive: {exec_res.count(chr(35) + '##')} tables reviewed")



# How many TableDeepDive calls a run makes: TABLE_ESTIMATE tables over its own
# BATCH. The real count comes from SchemaTour's diagram, which no pre-flight
# step has, so a plan built from this says so in its note.
BATCH_ESTIMATE = -(-TABLE_ESTIMATE // TableDeepDive.BATCH)


class MigrationActs(Node):
    """One LLM call, or none. Below MIGRATION_FLOOR migrations there is no roadmap
    to reconstruct, so it skips the call rather than ask the model to invent
    one, and the page says so. Otherwise it hands over the migration names
    alone, not their text, and asks for them clustered into product eras.
    Writes `migration_md` and `migrations_sent`."""
    def __init__(self):
        super().__init__(max_retries=3, wait=2)

    def prep(self, shared):
        # The dict counts rejected replies across this run's tries (card_call).
        return shared["migration_names"], {}

    def exec(self, inputs):
        migration_names, rejected = inputs
        if len(migration_names) < MIGRATION_FLOOR:
            # Too few (or squashed) to reconstruct a roadmap; don't ask the LLM
            # to hallucinate one.
            return None
        prompt = fill(load_prompt("migration-acts.md"),
                      migration_names=untrusted("\n".join(migration_names), "migrations"))
        # Without the card check an empty reply would pass for a history that is
        # too short, and post would give that false reason (coderay-q2r.23).
        with prompt_label("migration-acts"):
            return card_call(prompt, rejected, "migration-acts produced no `###` act cards")

    def post(self, shared, prep_res, exec_res):
        migration_names, _rejected = prep_res
        shared["migration_md"] = exec_res
        # Below the floor no prompt carried the names (coderay-3eu).
        shared["migrations_sent"] = migration_names if exec_res is not None else []
        if exec_res:
            print(f"  Migrations: {exec_res.count(chr(35) + '##')} acts")
        else:
            print(f"  Migrations: skipped ({len(migration_names)} migrations, too few to cluster)")
