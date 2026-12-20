import pytest

from crawl.analyses.schema import nodes as n

CARDS = "### 1 · users\nbody\n\n### 2 · orders\nbody\n"
ERD = "```mermaid\nerDiagram\n  users ||--o{ orders : places\n```"


def _repo(tmp_path, files):
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return str(tmp_path)


def test_find_schema_populates_the_schema_and_the_migrations(tmp_path):
    repo = _repo(tmp_path, {"db/schema.rb": "create_table :users\n",
                            "db/migrate/20210101120000_create_users.rb": "x\n"})
    shared = {"repo_path": repo}
    n.FindSchema().run(shared)
    assert "create_table :users" in shared["schema"]
    assert shared["schema_kind"] == "rails"
    assert shared["migration_names"] == ["20210101120000_create_users"]


def test_find_schema_refuses_a_repo_with_no_schema(tmp_path):
    repo = _repo(tmp_path, {"README.md": "# a static site\n"})
    with pytest.raises(SystemExit, match="No schema file found"):
        n.FindSchema().run({"repo_path": repo})


@pytest.mark.parametrize("text,expected", [
    ("model User {}", {"user"}),                                    # Prisma
    ('CREATE TABLE "orders" ();', {"orders"}),                      # SQL
    ("class Invoice(models.Model): pass", {"invoice"}),             # Django
    ('create_table "users", force: :cascade do |t|\nend', {"users"}),  # Rails
])
def test_schema_table_names_reads_each_dialect(text, expected):
    """Rails was coderay-q2r.22.

    It is the distinguishing input: the SQL pattern needs CREATE\\s+TABLE, and
    schema.rb writes create_table with an underscore, so Rails came back empty
    while the other three passed. Empty `known` filters every entity out of the
    ER diagram, and the deep dive then reviews no tables at all.
    """
    assert n.schema_table_names(text) == expected


def test_an_empty_table_list_is_what_a_missing_dialect_costs():
    """Why q2r.22 mattered downstream, in one line: nothing survives the filter."""
    erd = "erDiagram\n  users ||--o{ bookings : places"
    assert n.tables_from_erd(erd, set()) == []


def test_tables_from_erd_keeps_only_entities_that_exist_in_the_schema():
    """The model invents entities. An ERD naming a table the schema does not
    declare must not reach the deep dive, which would then describe nothing.
    """
    erd = "erDiagram\n  users ||--o{ orders : places\n  users ||--o{ ghosts : haunts"
    assert n.tables_from_erd(erd, {"users", "orders"}) == ["users", "orders"]


def test_tables_from_erd_keeps_first_appearance_order_without_duplicates():
    erd = "erDiagram\n  orders }o--|| users : placed_by\n  orders ||--o{ items : has"
    assert n.tables_from_erd(erd, {"users", "orders", "items"}) == ["orders", "users", "items"]


def test_tables_from_headers_is_the_fallback_when_no_erd_parsed():
    md = "### Step 1 (`users`, `orders`)\nbody\n\n### Step 2 (`users`)\nbody\n"
    assert n.tables_from_headers(md) == ["users", "orders"]


def test_schema_tour_stores_the_erd_the_product_and_the_tables(monkeypatch):
    reply = ("**Product:** Acme Booking\n"
             "**Schema one-liner:** Bookings against rooms.\n\n"
             + ERD + "\n\n" + CARDS)
    monkeypatch.setattr(n, "call_llm", lambda p: reply)
    shared = {"schema": "model users {}\nmodel orders {}", "repo_path": "/tmp/toy_repo"}
    n.SchemaTour().run(shared)
    assert shared["product_name"] == "Acme Booking"
    assert shared["one_liner"] == "Bookings against rooms."
    assert shared["erd"].startswith("erDiagram")
    assert shared["table_list"] == ["users", "orders"]


def test_schema_tour_takes_the_er_diagram_not_whichever_fence_came_first(monkeypatch):
    """The hero renders an ERD. A reply that opens with a flowchart would
    otherwise put the wrong diagram there with nothing to signal it.
    """
    reply = ("**Product:** Acme\n\n"
             "```mermaid\nflowchart LR\n  a --> b\n```\n\n" + ERD + "\n\n" + CARDS)
    monkeypatch.setattr(n, "call_llm", lambda p: reply)
    shared = {"schema": "model users {}\nmodel orders {}", "repo_path": "/tmp/toy_repo"}
    n.SchemaTour().run(shared)
    assert shared["erd"].startswith("erDiagram")


def test_schema_tour_names_the_product_after_the_directory_for_a_relative_path(
        tmp_path, monkeypatch):
    """Was coderay-q2r.20: a naive basename yields "." for a relative repo path.

    product_name is not cosmetic: THEME.page_name prefers it over the name the
    renderer is given, so the page title became a dot, and it is interpolated
    into the deep-dive prompt as the product's name. "." is the input where
    basename and repo_name_of disagree.
    """
    repo = tmp_path / "toy_repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    monkeypatch.setattr(n, "call_llm", lambda p: ERD + "\n\n" + CARDS)  # no **Product:** line
    shared = {"schema": "model users {}", "repo_path": "."}
    n.SchemaTour().run(shared)
    assert shared["product_name"] == "toy_repo"


def test_trace_flows_is_given_the_table_list(monkeypatch):
    prompts = []
    monkeypatch.setattr(n, "call_llm", lambda p: prompts.append(p) or CARDS)
    n.TraceFlows().run({"schema": "SCHEMA-TEXT", "table_list": ["users", "orders"]})
    assert "`users`, `orders`" in prompts[0]
    assert "SCHEMA-TEXT" in prompts[0]


def test_table_deep_dive_batches_the_tables(monkeypatch):
    """One call per BATCH tables, not one call for all of them: a single call
    for twenty detailed cards overflows the output budget and truncates."""
    prompts = []
    monkeypatch.setattr(n, "call_llm", lambda p: prompts.append(p) or CARDS)
    shared = {"schema": "s", "product_name": "Acme", "one_liner": "x",
              "table_list": [f"t{i}" for i in range(9)]}
    n.TableDeepDive().run(shared)
    assert len(prompts) == 3          # 4 + 4 + 1
    assert "`t0`, `t1`, `t2`, `t3`" in prompts[0]
    assert "`t8`" in prompts[2]


def test_table_deep_dive_drops_each_batch_preamble_so_the_cards_concatenate(monkeypatch):
    """A model that opens with prose would otherwise wedge it between batches."""
    monkeypatch.setattr(n, "call_llm", lambda p: "Here are the tables:\n\n" + CARDS)
    shared = {"schema": "s", "product_name": "Acme", "one_liner": "x",
              "table_list": ["a", "b", "c", "d", "e"]}
    n.TableDeepDive().run(shared)
    assert shared["deepdive_md"].startswith("###")
    assert "Here are the tables" not in shared["deepdive_md"]


def test_migration_acts_skips_a_history_too_short_to_cluster(monkeypatch):
    """Fewer than four migrations is not a roadmap, and asking anyway invites
    the model to invent one. The LLM must not be called at all."""
    calls = []
    monkeypatch.setattr(n, "call_llm", lambda p: calls.append(p) or CARDS)
    shared = {"migration_names": ["0001_initial", "0002_more"]}
    n.MigrationActs().run(shared)
    assert calls == []
    assert shared["migration_md"] is None
    assert shared["migrations_sent"] == []  # nothing went, so the manifest says none


def test_migration_acts_clusters_a_real_history(monkeypatch):
    prompts = []
    monkeypatch.setattr(n, "call_llm", lambda p: prompts.append(p) or CARDS)
    names = [f"0{i:03d}_change" for i in range(1, 7)]
    shared = {"migration_names": names}
    n.MigrationActs().run(shared)
    assert shared["migration_md"] == CARDS.strip()
    assert "0001_change" in prompts[0] and "0006_change" in prompts[0]
    assert shared["migrations_sent"] == names


@pytest.mark.parametrize("node_cls,key,extra", [
    (n.SchemaTour, "tour_md", {"repo_path": "/tmp/toy_repo"}),
    (n.TraceFlows, "flows_md", {"table_list": ["users"]}),
])
def test_the_card_nodes_retry_a_reply_with_no_cards(monkeypatch, node_cls, key, extra):
    calls = []

    def reply(prompt):
        calls.append(prompt)
        return "prose, no cards" if len(calls) < 3 else CARDS

    monkeypatch.setattr(n, "call_llm", reply)
    node = node_cls()
    node.wait = 0
    shared = {"schema": "model users {}", **extra}
    node.run(shared)
    assert len(calls) == 3


@pytest.mark.parametrize("name", ["schema-tour.md", "trace-flows.md",
                                  "table-deep-dive.md", "migration-acts.md"])
def test_every_prompt_loads(name):
    assert n.load_prompt(name).strip()


def test_migration_acts_retries_a_reply_with_no_act_cards(monkeypatch):
    """coderay-q2r.23. This was the only LLM node in the three ports with no
    assertion on its output.

    Without it an empty reply flowed through to the renderer, which keys its
    skip note on the section being empty and so announced the deliberate
    too-few reason for a history that was not too few.
    """
    calls = []

    def reply(prompt):
        calls.append(prompt)
        return "" if len(calls) < 3 else CARDS

    monkeypatch.setattr(n, "call_llm", reply)
    node = n.MigrationActs()
    node.wait = 0
    shared = {"migration_names": [f"0{i:03d}_change" for i in range(1, 7)]}
    node.run(shared)
    assert len(calls) == 3
    assert shared["migration_md"] == CARDS.strip()


@pytest.mark.parametrize("text,expected", [
    ("CREATE TABLE IF NOT EXISTS users (id int);", {"users"}),
    ("CREATE TABLE public.orders (id int);", {"orders"}),
    ("CREATE TABLE `items` (id int);", {"items"}),
    ('CREATE TABLE "public"."evts" (id int);', {"evts"}),
    ("CREATE UNLOGGED TABLE jobs (id int);", {"jobs"}),
])
def test_schema_table_names_reads_the_ordinary_sql_spellings(text, expected):
    """coderay-q2r.26.

    Two of these were worse than a miss: IF NOT EXISTS put "if" in the set and
    public.orders put "public". `known` filters the ER diagram entities against
    this set, so a keyword in it drops every real table and the deep dive falls
    back to whatever the model happened to backtick.
    """
    assert n.schema_table_names(text) == expected


def test_the_header_fallback_drops_names_the_schema_never_declares():
    """coderay-q2r.32. The fallback runs when the ERD was unparseable, which is
    also when the model is least reliable.

    `invented_table` is the distinguishing input: unfiltered, it reaches
    table_list and drives the flows prompt, every deep-dive batch, the hero
    caption and the overview facts, presented throughout as a schema fact.
    """
    md = "### Step 1 (`users`, `invented_table`, `created_at`)\nbody\n"
    assert n.tables_from_headers(md, {"users"}) == ["users"]
    # Unfiltered it still returns everything, which is what the ERD path needs.
    assert n.tables_from_headers(md) == ["users", "invented_table", "created_at"]


def test_schema_tour_filters_the_fallback_when_the_erd_will_not_parse(monkeypatch):
    """End to end: a malformed ERD forces the header fallback, and the invented
    table must not survive into table_list."""
    reply = ("**Product:** Acme\n\n"
             "```mermaid\nerDiagram\n  totally malformed\n```\n\n"
             "### Step 1 (`users`, `invented_table`)\nbody\n")
    monkeypatch.setattr(n, "call_llm", lambda p: reply)
    shared = {"schema": "model users {}", "repo_path": "/tmp/toy_repo"}
    n.SchemaTour().run(shared)
    assert shared["table_list"] == ["users"]


def test_sent_names_the_schema_files_and_the_migration_names(tmp_path):
    """coderay-3eu: the manifest reads what FindSchema stored."""
    from crawl.analyses import schema
    repo = _repo(tmp_path, {"db/schema.rb": "create_table :users\n",
                            "db/migrate/20210101120000_create_users.rb": "x\n"})
    shared = {"repo_path": repo}
    n.FindSchema().run(shared)
    # one migration is below the floor, so its name never reaches a prompt
    assert schema.sent(shared) == {"files": ["db/schema.rb"], "migration_names": []}


def test_deep_dive_keeps_finished_cards_when_a_later_batch_fails(monkeypatch):
    """Each batch is a paid call. A failure on a later one used to discard every
    card bought before it, since exec accumulated locally (coderay-5wu.3)."""
    from crawl.core.call_llm import ResponseTruncated

    calls = []

    def reply(prompt):
        calls.append(prompt)
        if len(calls) == 2:
            raise ResponseTruncated("response truncated")
        return "### one\nbody\n"

    monkeypatch.setattr(n, "call_llm", reply)
    shared = {"schema": "s", "product_name": "p", "one_liner": "o",
              "table_list": [f"t{i}" for i in range(8)]}

    with pytest.raises(ResponseTruncated):
        n.TableDeepDive().run(shared)

    assert shared["deepdive_cards"] == ["### one\nbody"]


def test_deep_dive_resumes_after_the_batches_it_already_bought(monkeypatch):
    calls = []

    def reply(prompt):
        calls.append(prompt)
        if len(calls) == 2:
            raise RuntimeError("connection reset")
        return f"### card {len(calls)}\nbody\n"

    monkeypatch.setattr(n, "call_llm", reply)
    shared = {"schema": "s", "product_name": "p", "one_liner": "o",
              "table_list": [f"t{i}" for i in range(8)]}
    n.TableDeepDive().run(shared)

    # Batch 1, batch 2 (fails), batch 2 again. Batch 1 is not bought twice.
    assert len(calls) == 3
    assert len(shared["deepdive_cards"]) == 2
    assert "### card 1" in shared["deepdive_md"]


# ---- coderay-46b.18: a real run past a significant drop says so

def _many_models(tmp_path, count=40):
    return _repo(tmp_path, {f"app{i:02d}/models.py":
                            "class M(models.Model):\n" + "    f = x\n" * 40
                            for i in range(count)})


def test_find_schema_points_at_the_pre_flight_command_past_a_significant_drop(tmp_path, capsys):
    """A run can leave out most of a concatenated schema and the report still
    reads as complete; the dry run said so and the real run did not."""
    repo = _many_models(tmp_path)
    n.FindSchema().run({"repo_path": repo, "codebase_budget": 1500})
    out = capsys.readouterr().out

    assert "finds its files by convention" in out
    assert "--codebase-budget" in out
    assert "estimate-token-usage schema" in out
    assert "--include" not in out, "these analyses declare no pattern flags"


def test_find_schema_says_nothing_extra_when_the_drop_is_small(tmp_path, capsys):
    repo = _many_models(tmp_path, count=4)
    n.FindSchema().run({"repo_path": repo, "codebase_budget": 1_000_000})
    assert "estimate-token-usage" not in capsys.readouterr().out


def test_find_schema_names_the_truncation_a_single_file_schema_hides(tmp_path, capsys):
    """A single-file schema is truncated rather than dropped, so budget_cut is
    always empty for it and the significant-drop print above never fires. The
    real run must say so on its own, the way preview() already does
    (coderay-2o3.2)."""
    repo = _repo(tmp_path, {"db/schema.rb": "create_table :users\n" * 200})
    n.FindSchema().run({"repo_path": repo, "codebase_budget": 200})
    out = capsys.readouterr().out
    assert "truncated at the 200-char budget" in out
    assert "estimate-token-usage" not in out, "a single file has nothing an --exclude could free"


def test_a_run_with_a_schema_override_points_at_a_command_carrying_it(monkeypatch, capsys):
    """coderay-2o3.5. Latent today, since an override never reaches the
    significance gate; the run passes its override through anyway."""
    monkeypatch.setattr(n, "significant_drop", lambda dropped, total: True)
    shared = {"repo_path": "/r"}
    schema = {"kind": "sql", "path": "db/x.sql", "files": ["db/x.sql"], "dropped": [],
              "budget_cut": ["db/y.sql"], "text": "CREATE TABLE t (id int);"}
    n.FindSchema().post(shared, ("/r", "db/x.sql", 100, None), (schema, None, []))
    assert "--schema db/x.sql" in capsys.readouterr().out
    assert shared["schema_budget_cut"] == ["db/y.sql"]  # what the footer reads (coderay-2o3.3)
