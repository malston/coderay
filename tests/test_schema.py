import argparse

import pytest

from crawl.analyses import ANALYSES, schema
from budget_cli import BAD_BUDGET_VALUES, assert_rejects_bad_budget, assert_rejects_bad_budget_env, parse_with_budget


def test_schema_is_registered():
    assert ANALYSES["schema"] is schema
    assert schema.NAME == "schema"


def test_schema_satisfies_the_analysis_interface():
    for attr in ("NAME", "build_flow", "add_arguments", "init_shared", "run"):
        assert hasattr(schema, attr), attr


def test_schema_declares_the_card_family_contract():
    assert len(schema.SECTIONS) == 4
    assert [s.key for s in schema.SECTIONS] == [
        "tour_md", "flows_md", "deepdive_md", "migration_md"]
    assert [s.width for s in schema.SECTIONS] == [400, 400, 480, 420]
    assert schema.THEME.title_suffix == "schema"


def test_schema_does_not_raise_the_output_token_ceiling():
    """The deep dive batches four tables per call instead, so the default cap
    is enough. The other card analyses raise it; this one must not, or the
    batching is paying for nothing."""
    assert schema.ENV_DEFAULTS == {}


def test_the_migration_section_renders_a_note_rather_than_vanishing():
    """A missing history is a finding about the repo, so unlike the interfaces
    tour it stays on the page and explains itself."""
    migration = next(s for s in schema.SECTIONS if s.key == "migration_md")
    assert migration.when_empty == "skip-note"
    assert "only 2 migrations found" in migration.skip_note({"migration_names": ["a", "b"]})
    assert "only 2 migrations found" in migration.md_skip_note({"migration_names": ["a", "b"]})


def test_add_arguments_adds_the_schema_override_and_budget_flags(monkeypatch):
    # A developer's shell may export CODEBASE_BUDGET for interactive runs, and
    # it supplies the flag's default -- isolate it, as the budget-parsing
    # helpers do, or this asserts against that value.
    monkeypatch.delenv("CODEBASE_BUDGET", raising=False)
    parser = argparse.ArgumentParser()
    parser.add_argument("repo_path")
    parser.add_argument("--out", default=None)
    schema.add_arguments(parser)
    args = parser.parse_args(["/tmp/repo", "--schema", "db/schema.rb"])
    assert args.schema == "db/schema.rb"
    assert args.codebase_budget == schema.SCHEMA_BUDGET


def test_init_shared_carries_the_repo_path_and_the_override():
    args = argparse.Namespace(repo_path="/tmp/toy_repo", out=None, schema="db/schema.rb",
                              codebase_budget=600_000)
    shared = schema.init_shared(args)
    assert shared["repo_path"] == "/tmp/toy_repo"
    assert shared["schema_override"] == "db/schema.rb"
    assert shared["codebase_budget"] == 600_000
    assert not shared["redactions"]


def test_init_shared_tolerates_an_args_without_the_flag():
    """run_analysis is shared, and other callers build args without --schema."""
    args = argparse.Namespace(repo_path="/tmp/toy_repo", out=None, codebase_budget=600_000)
    assert schema.init_shared(args)["schema_override"] is None


# coderay-mlb: the codebase budget is settable from the command line and the
# environment, like tour's.
def _parse(argv, monkeypatch, env=None):
    return parse_with_budget(schema.add_arguments, "crawl schema", argv, monkeypatch, env)


def test_codebase_budget_defaults_to_the_schema_constant(monkeypatch):
    args = _parse([], monkeypatch)
    assert args.codebase_budget == schema.SCHEMA_BUDGET
    assert schema.init_shared(args)["codebase_budget"] == schema.SCHEMA_BUDGET


@pytest.mark.parametrize("bad", BAD_BUDGET_VALUES)
def test_codebase_budget_rejects_a_bad_value_at_parse_time(monkeypatch, capsys, bad):
    assert_rejects_bad_budget(schema.add_arguments, "crawl schema", monkeypatch, capsys, bad)


def test_codebase_budget_rejects_a_bad_env_value_at_parse_time(monkeypatch, capsys):
    assert_rejects_bad_budget_env(schema.add_arguments, "crawl schema", monkeypatch, capsys)


def test_find_schema_prep_reads_the_budget_from_shared():
    from crawl.analyses.schema.nodes import FindSchema
    node = FindSchema()
    repo, override, budget, redactions, propose, _listed = node.prep({"repo_path": "/tmp/x", "codebase_budget": 4242})
    assert (repo, override, budget, propose) == ("/tmp/x", None, 4242, False)
    assert not redactions
    repo, override, budget, redactions, propose, _listed = node.prep({"repo_path": "/tmp/x"})
    assert (repo, override, budget) == ("/tmp/x", None, schema.SCHEMA_BUDGET)
    assert not redactions


def test_find_schema_exec_hands_the_budget_to_find_schema(monkeypatch):
    import crawl.analyses.schema.nodes as schema_nodes
    from crawl.analyses.schema.nodes import FindSchema
    from crawl.core import Counts
    seen = {}

    def fake_find_schema(repo, override, budget, tally=None):
        seen["repo"], seen["override"], seen["budget"], seen["tally"] = repo, override, budget, tally
        return {"kind": None, "path": None, "files": [], "text": "x"}

    monkeypatch.setattr(schema_nodes.sf, "find_schema", fake_find_schema)
    monkeypatch.setattr(schema_nodes.sf, "find_migrations", lambda repo: (None, [], []))
    redactions = Counts()
    FindSchema().exec(("/tmp/x", None, 4242, redactions, False, []))
    assert (seen["repo"], seen["override"], seen["budget"]) == ("/tmp/x", None, 4242)
    assert seen["tally"] is redactions


def test_build_flow_starts_at_find_schema():
    from crawl.analyses.schema.nodes import FindSchema
    assert isinstance(schema.build_flow().start_node, FindSchema)


def test_run_rejects_a_path_that_is_not_a_directory(tmp_path):
    f = tmp_path / "a-file"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit, match="is not a directory"):
        schema.run(argparse.Namespace(repo_path=str(f), out=None, schema=None))


def test_the_page_is_named_after_the_product_when_the_model_found_one():
    """The only analysis that retitles the page from LLM output."""
    assert schema._page_name({"product_name": "Acme Booking"}, "toy_repo") == "Acme Booking"
    assert schema._page_name({}, "toy_repo") == "toy_repo"
    assert schema._page_name({"product_name": ""}, "toy_repo") == "toy_repo"


def test_overview_spec_names_the_four_sections():
    spec = schema.overview_spec({
        "repo_path": "/tmp/toy_repo", "product_name": "Acme Booking",
        "one_liner": "Bookings against rooms.",
        "table_list": ["users", "orders"], "migration_names": ["a", "b", "c"]})
    assert spec["name"] == "Acme Booking"
    assert [t for t, _ in spec["sections"]] == [
        "The tour", "The flows", "Table deep dive", "Migration history"]
    assert "2 core tables" in spec["facts"]
    assert "3 migrations" in spec["facts"]


def test_the_hero_diagram_escapes_the_erd_it_is_handed():
    html = schema._hero_prefix({"erd": "erDiagram\n</pre><script>alert(1)</script>",
                                "table_list": ["users"]})
    assert "</pre><script>" not in html
    assert "&lt;/pre&gt;&lt;script&gt;" in html


def test_the_hero_diagram_is_omitted_when_no_erd_parsed():
    assert schema._hero_prefix({"erd": "", "table_list": ["users"]}) == ""


def test_the_footer_escapes_the_schema_path():
    """schema_path comes off the filesystem, and a repo names its own files."""
    footer = schema._footer({"schema_path": "db/<script>alert(1)</script>.rb",
                             "table_list": [], "migration_names": []})
    assert "<script>" not in footer
    assert "&lt;script&gt;" in footer


def test_the_migration_note_says_which_of_the_two_reasons_applies():
    """coderay-q2r.23. The note is rendered whenever the section is empty, so
    it must not claim the deliberate reason for the other case.

    A count at or above the floor is the distinguishing input: below it, both
    the old and the new note read the same.
    """
    migration = next(s for s in schema.SECTIONS if s.key == "migration_md")
    few = {"migration_names": ["a", "b"]}
    many = {"migration_names": [f"m{i}" for i in range(300)]}

    assert "too few" in migration.skip_note(few)
    assert "too few" not in migration.skip_note(many)
    assert "300" in migration.skip_note(many)
    assert "too few" not in migration.md_skip_note(many)
    assert "300" in migration.md_skip_note(many)


def test_the_footer_says_which_schema_files_the_budget_cut_and_when_it_truncated():
    """coderay-2o3.3: the footer read 'Read from <path>' even when the budget
    left schema files out or cut the one schema short."""
    from crawl.analyses.schema import schema_find as sf
    cut = schema._footer({"schema_path": "app/models", "table_list": [], "migration_names": [],
                          "schema_files": ["a.py", "b.py"], "schema_budget_cut": ["c.py", "d.py"],
                          "schema": "x"})
    assert "2 schema files were cut by the codebase budget" in cut
    short = schema._footer({"schema_path": "db/schema.rb", "table_list": [], "migration_names": [],
                            "schema_files": ["db/schema.rb"], "schema_budget_cut": [],
                            "schema": "x" + sf.TRUNCATION_MARKER})
    assert "truncated at the codebase budget" in short
    whole = schema._footer({"schema_path": "db/schema.rb", "table_list": [], "migration_names": [],
                            "schema_files": ["db/schema.rb"], "schema_budget_cut": [], "schema": "x"})
    assert "cut" not in whole and "truncated" not in whole


def _args(repo):
    return argparse.Namespace(repo_path=str(repo), schema=None, codebase_budget=200_000)


def test_the_migrations_group_lists_repo_relative_paths(tmp_path):
    """coderay-878.6: every other --verbose group holds repo-relative paths a
    reader can open; migrations held bare names, with the directory the crawl
    had already found thrown away."""
    (tmp_path / "db" / "migrate").mkdir(parents=True)
    for name in ("20240101000000_create_users.rb", "20240102000000_add_email.rb"):
        (tmp_path / "db" / "migrate" / name).write_text("class M; end\n", encoding="utf-8")
    (tmp_path / "db" / "schema.rb").write_text('create_table "users" do |t|\nend\n', encoding="utf-8")
    result = ANALYSES["schema"].preview(_args(tmp_path))
    migrations = result["files"]["migrations"]
    assert migrations == ["db/migrate/20240101000000_create_users.rb",
                          "db/migrate/20240102000000_add_email.rb"]
    assert result["counts"]["migrations found"] == len(migrations)
    for rel in migrations:
        assert (tmp_path / rel).exists()


# ---- coderay-ful.6: --propose-patterns in the preview and the estimate

_MISSED = {"storage/defs/accounts.sql": "CREATE TABLE accounts (id int);\n",
           "app/main.py": "print('hi')\n"}


def _missed_repo(tmp_path):
    for rel, text in _MISSED.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    return tmp_path


def test_the_preview_says_a_run_would_ask_for_patterns_instead_of_stopping(tmp_path):
    args = argparse.Namespace(**vars(_args(_missed_repo(tmp_path))), propose_patterns=True)
    notes = " ".join(ANALYSES["schema"].preview(args)["notes"])
    assert "--propose-patterns" in notes and "file patterns" in notes
    assert "stops" not in notes.lower()


def test_without_the_flag_the_preview_abort_names_it(tmp_path):
    notes = " ".join(ANALYSES["schema"].preview(_args(_missed_repo(tmp_path)))["notes"])
    assert "--propose-patterns" in notes


def test_the_estimate_prices_the_pattern_call_and_the_rest_at_the_budget(tmp_path):
    from crawl.core import patterns
    analysis = ANALYSES["schema"]
    args = argparse.Namespace(**vars(_args(_missed_repo(tmp_path))), propose_patterns=True)
    plan = analysis.prompt_plan(args, analysis.crawl(args))
    assert plan[0].template == patterns.TEMPLATE and plan[0].calls == (1, 1)
    assert plan[0].body_chars >= len("storage/defs/accounts.sql\napp/main.py")
    tour = next(p for p in plan if p.template == "schema-tour.md")
    assert tour.body_chars == args.codebase_budget
    assert patterns.CEILING_NOTE in tour.note


def test_without_the_flag_the_estimate_has_no_pattern_call(tmp_path):
    from crawl.core import patterns
    analysis = ANALYSES["schema"]
    args = _args(_missed_repo(tmp_path))
    plan = analysis.prompt_plan(args, analysis.crawl(args))
    assert all(p.template != patterns.TEMPLATE for p in plan)


def test_the_flag_parses(tmp_path):
    import argparse as ap
    parser = ap.ArgumentParser()
    ANALYSES["schema"].add_arguments(parser)
    assert parser.parse_args(["--propose-patterns"]).propose_patterns is True
    assert parser.parse_args([]).propose_patterns is False
