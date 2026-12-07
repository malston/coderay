import argparse
import os

import pytest

from crawl.analyses import ANALYSES, interfaces
from budget_cli import BAD_BUDGET_VALUES, assert_rejects_bad_budget, assert_rejects_bad_budget_env, parse_with_budget


def test_interfaces_is_registered():
    assert ANALYSES["interfaces"] is interfaces
    assert interfaces.NAME == "interfaces"


def test_interfaces_satisfies_the_analysis_interface():
    for attr in ("NAME", "build_flow", "add_arguments", "init_shared", "run"):
        assert hasattr(interfaces, attr), attr


def test_interfaces_declares_the_card_family_contract():
    assert len(interfaces.SECTIONS) == 4
    assert [s.key for s in interfaces.SECTIONS] == [
        "groups_md", "tour_md", "flows_md", "sequence_md"]
    assert [s.number for s in interfaces.SECTIONS] == ["01", "02", "03", "04"]
    assert [s.width for s in interfaces.SECTIONS] == [380, 380, 440, 560]
    assert interfaces.THEME.title_suffix == "interfaces"


def test_the_tour_section_is_omitted_when_the_model_wrote_no_tour():
    """The only section of the four that disappears rather than rendering empty."""
    tour = next(s for s in interfaces.SECTIONS if s.key == "tour_md")
    assert tour.when_empty == "omit"
    assert [s.when_empty for s in interfaces.SECTIONS if s.key != "tour_md"] == \
        ["always", "always", "always"]


def test_the_sequence_section_builds_its_own_card_and_prefix():
    seq = next(s for s in interfaces.SECTIONS if s.key == "sequence_md")
    assert seq.prefix is interfaces._sequence_prefix
    assert seq.cards is interfaces._sequence_cards
    assert seq.md_note is interfaces._sequence_note


def test_the_sequence_markdown_note_reaches_the_page():
    """coderay-5wu.10. render_markdown never calls `cards`, so the q2r.25
    ungrounded note and the 5wu.1 fallback note reach only the HTML page
    without this hook, leaving a reader of index.md a diagram with no
    marker at all."""
    from crawl.core.render import render_markdown

    ungrounded = {"sequence_grounded": False, "sequence_endpoint": "POST /x",
                  "sequence_md": "```mermaid\nsequenceDiagram\n  a->>b: x\n```"}
    out = render_markdown(interfaces, "repo", ungrounded)
    assert "No handler source was read" in out

    fallback = {"sequence_grounded": True, "sequence_endpoint": "POST /x",
                "sequence_fallback": "app/urls.py", "sequence_dropped": [],
                "sequence_md": "```mermaid\nsequenceDiagram\n  a->>b: x\n```"}
    out = render_markdown(interfaces, "repo", fallback)
    assert "The model named no source files" in out


def test_interfaces_raises_more_output_tokens():
    assert interfaces.ENV_DEFAULTS == {"LLM_MAX_OUTPUT_TOKENS": "32768"}


def test_add_arguments_adds_only_codebase_budget():
    parser = argparse.ArgumentParser()
    parser.add_argument("repo_path")
    parser.add_argument("--out", default=None)
    before = {a.dest for a in parser._actions}
    interfaces.add_arguments(parser)
    assert {a.dest for a in parser._actions} - before == {"codebase_budget"}


def test_init_shared_carries_the_repo_path_and_budget():
    args = argparse.Namespace(repo_path="/tmp/toy_repo", out=None, codebase_budget=900_000)
    shared = interfaces.init_shared(args)
    assert shared["repo_path"] == "/tmp/toy_repo"
    assert shared["codebase_budget"] == 900_000
    assert not shared["redactions"]


# coderay-mlb: the codebase budget is settable from the command line and the
# environment, like tour's.
def _parse(argv, monkeypatch, env=None):
    return parse_with_budget(interfaces.add_arguments, "crawl interfaces", argv, monkeypatch, env)


def test_codebase_budget_defaults_to_the_interfaces_constant(monkeypatch):
    from crawl.analyses.interfaces.routes_find import DEFAULT_MAX_CHARS
    args = _parse([], monkeypatch)
    assert args.codebase_budget == DEFAULT_MAX_CHARS
    assert interfaces.init_shared(args)["codebase_budget"] == DEFAULT_MAX_CHARS


@pytest.mark.parametrize("bad", BAD_BUDGET_VALUES)
def test_codebase_budget_rejects_a_bad_value_at_parse_time(monkeypatch, capsys, bad):
    assert_rejects_bad_budget(interfaces.add_arguments, "crawl interfaces", monkeypatch, capsys, bad)


def test_codebase_budget_rejects_a_bad_env_value_at_parse_time(monkeypatch, capsys):
    assert_rejects_bad_budget_env(interfaces.add_arguments, "crawl interfaces", monkeypatch, capsys)


def test_find_routes_prep_reads_the_budget_from_shared():
    from crawl.analyses.interfaces.routes_find import DEFAULT_MAX_CHARS
    from crawl.analyses.interfaces.nodes import FindRoutes
    from crawl.core import Counts
    node = FindRoutes()
    repo, budget, tally = node.prep({"repo_path": "/tmp/x", "codebase_budget": 4242})
    assert (repo, budget) == ("/tmp/x", 4242)
    assert isinstance(tally, Counts)
    repo, budget, tally = node.prep({"repo_path": "/tmp/x"})
    assert (repo, budget) == ("/tmp/x", DEFAULT_MAX_CHARS)


def test_find_routes_exec_hands_the_budget_to_crawl_routes(monkeypatch):
    import crawl.analyses.interfaces.nodes as interfaces_nodes
    from crawl.analyses.interfaces.nodes import FindRoutes
    from crawl.core import Counts
    seen = {}

    def fake_crawl_routes(repo, max_chars, tally=None):
        seen["repo"], seen["max_chars"], seen["tally"] = repo, max_chars, tally
        return "routes", [], [], []

    monkeypatch.setattr(interfaces_nodes.rf, "crawl_routes", fake_crawl_routes)
    tally = Counts()
    FindRoutes().exec(("/tmp/x", 4242, tally))
    assert (seen["repo"], seen["max_chars"], seen["tally"]) == ("/tmp/x", 4242, tally)


def test_build_flow_starts_at_find_routes():
    from crawl.analyses.interfaces.nodes import FindRoutes
    assert isinstance(interfaces.build_flow().start_node, FindRoutes)


def test_endpoint_sequence_exec_retry_does_not_double_count(monkeypatch):
    """FIX 5 (coderay-l1f.1): exec can run more than once on the same prep_res
    when a retry fires (max_retries=3). Merging straight into
    shared["redactions"] during exec tallied every retry's re-read; exec now
    tallies into a fresh local Counts() per attempt and post() merges once."""
    import crawl.analyses.interfaces.nodes as interfaces_nodes
    from crawl.analyses.interfaces.nodes import EndpointSequence
    from crawl.core import Counts

    def fake_pick_endpoint(menu, routes):
        return "GET /api/x", ["handler.ts"]

    def fake_read_files(repo, paths, tally=None, **kw):
        if tally is not None:
            tally.bump("aws-key")
        return "const x = 1", ["handler.ts"], []

    def fake_call_llm(prompt):
        return "```mermaid\nsequenceDiagram\n  a->>b: x\n```"

    monkeypatch.setattr(interfaces_nodes, "_pick_endpoint", fake_pick_endpoint)
    monkeypatch.setattr(interfaces_nodes.rf, "read_files", fake_read_files)
    monkeypatch.setattr(interfaces_nodes, "call_llm", fake_call_llm)

    node = EndpointSequence()
    ctx = node.prep({"repo_path": "/tmp/x", "routes": "r", "menu_md": "m",
                     "flows_md": "", "route_files": []})
    first = node.exec(ctx)
    second = node.exec(ctx)   # simulates pocketflow retrying the same ctx

    shared = {}
    node.post(shared, ctx, second)
    assert shared["redactions"].total() == 1


def test_find_routes_counts_a_secret_in_a_surfaced_route_file(tmp_path):
    # FIX 2 (coderay-l1f.1): the {routes} bundle is redacted but was never
    # tallied on shared["redactions"] -- crawl_routes/_surface/_read now take
    # an optional tally that FindRoutes threads through.
    from crawl.analyses.interfaces.nodes import FindRoutes
    pages_api = tmp_path / "pages" / "api"
    pages_api.mkdir(parents=True)
    (pages_api / "users.ts").write_text(
        'const key = "AKIAIOSFODNN7EXAMPLE";\nexport default function handler() {}\n')
    shared = {"repo_path": str(tmp_path)}
    FindRoutes().run(shared)
    assert shared["redactions"].total() == 1
    assert "AKIAIOSFODNN7EXAMPLE" not in shared["routes"]


def test_run_rejects_a_path_that_is_not_a_directory(tmp_path):
    f = tmp_path / "a-file"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit, match="is not a directory"):
        interfaces.run(argparse.Namespace(repo_path=str(f), out=None))


def test_overview_spec_names_the_four_sections():
    spec = interfaces.overview_spec({
        "repo_path": "/tmp/toy_repo", "opener": "A booking API.",
        "group_names": ["Booking (12)", "Auth (4)"],
        "sequence_endpoint": "POST /api/book",
    })
    assert spec["name"] == "toy_repo"
    assert [t for t, _ in spec["sections"]] == [
        "Feature menu", "The tour", "Action flows", "Endpoint sequence"]
    assert "2 feature groups" in spec["facts"]
    assert "POST /api/book" in spec["facts"]


def test_overview_spec_name_matches_the_name_the_page_is_rendered_with(tmp_path, monkeypatch):
    from crawl.core.runner import repo_name_of
    repo = tmp_path / "toy_repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    spec = interfaces.overview_spec({"repo_path": "."})
    assert spec["name"] == repo_name_of(".") == "toy_repo"
    assert spec["name"] != os.path.basename(".")


def test_the_hero_chart_sizes_each_group_against_the_biggest():
    html = interfaces._hero_prefix({"group_names": ["Booking (12 endpoints)", "Auth (3)"]})
    assert "12 endpoints across 2 feature groups" not in html  # 12 + 3 = 15 total
    assert "15 endpoints across 2 feature groups" in html
    assert 'style="width:100%">12<' in html
    assert 'style="width:25%">3<' in html


def test_the_hero_chart_gives_a_tiny_group_a_visible_bar():
    """A group with one endpoint against a hundred would round to a 1% sliver."""
    html = interfaces._hero_prefix({"group_names": ["Big (100)", "Tiny (1)"]})
    assert 'style="width:7%">1<' in html


def test_the_hero_chart_escapes_the_group_names_it_is_handed():
    """Group names are parsed straight out of LLM output."""
    html = interfaces._hero_prefix({"group_names": ["<script>alert(1)</script> (3)"]})
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_the_hero_chart_is_omitted_when_no_group_carries_a_count():
    assert interfaces._hero_prefix({"group_names": ["Booking", "Auth"]}) == ""
    assert interfaces._hero_prefix({}) == ""


def test_the_sequence_prefix_escapes_the_diagram_it_extracts():
    html = interfaces._sequence_prefix(
        {"sequence_md": "```mermaid\nsequenceDiagram\n</pre><script>alert(1)</script>\n```"})
    assert "</pre><script>" not in html
    assert "&lt;/pre&gt;&lt;script&gt;" in html


def test_the_sequence_card_drops_the_fence_and_escapes_its_header():
    """The card body must not repeat the diagram the prefix already drew."""
    shared = {"sequence_endpoint": "POST /api/<script>alert(1)</script>"}
    body = "```mermaid\nsequenceDiagram\n  a->>b: hi\n```\n\nThe write commits here."
    html = interfaces._sequence_cards(shared, body)
    assert "sequenceDiagram" not in html
    assert "The write commits here." in html
    assert "<script>" not in html


def test_the_sequence_card_is_omitted_when_the_body_is_only_a_diagram():
    body = "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"
    assert interfaces._sequence_cards({"sequence_endpoint": "POST /x"}, body) == ""


def test_the_footer_counts_the_route_files_and_the_groups():
    footer = interfaces._footer({"route_files": ["a.rb", "b.py"], "group_names": ["G (1)"]})
    assert "2 route files" in footer
    assert "1 feature groups" in footer


def test_the_footer_says_how_many_route_files_were_actually_read():
    """coderay-q2r.24. Files dropped by the size cap were counted as read.

    The distinguishing input is a run where the two differ; when they agree the
    footer reads the same either way.
    """
    footer = interfaces._footer({"route_files": ["a.rb", "b.py", "c.ts"],
                                 "route_files_read": ["a.rb"],
                                 "group_names": ["G (1)"]})
    assert "Read from 1 route files of 3 found" in footer


def test_the_footer_stays_quiet_when_every_route_file_was_read():
    footer = interfaces._footer({"route_files": ["a.rb"], "route_files_read": ["a.rb"],
                                 "group_names": []})
    assert "of 1 found" not in footer
    assert "Read from 1 route files" in footer


def test_the_sequence_card_says_when_the_diagram_had_no_handler_source():
    """coderay-q2r.25. An ungrounded diagram renders identically to a real one.

    The model writes it from the route list and invents its file:line refs, so
    the page has to say so -- stdout scrolls past during a multi-minute run.
    """
    shared = {"sequence_endpoint": "POST /api/book", "sequence_grounded": False}
    html = interfaces._sequence_cards(shared, "```mermaid\nsequenceDiagram\n  a->>b: x\n```")
    assert "No handler source was read" in html
    assert html, "an ungrounded diagram must still render a card carrying the warning"


def test_the_sequence_card_carries_no_warning_on_a_grounded_run():
    shared = {"sequence_endpoint": "POST /api/book", "sequence_grounded": True}
    html = interfaces._sequence_cards(shared, "The write commits here.")
    assert "No handler source" not in html
    assert "The write commits here." in html
    assert "not the files the model named" not in html and "not found" not in html


def test_the_sequence_card_says_when_the_diagram_came_from_the_fallback_file():
    """coderay-5wu.1. A valid pick whose files all miss falls back to the
    largest route file; sequence_grounded is True because source exists, so the
    card was titled with the model's endpoint over unrelated source with no
    marker. The card names the file it was drawn from and the files it was not."""
    shared = {"sequence_endpoint": "POST /api/book", "sequence_grounded": True,
              "sequence_fallback": "app/urls.py",
              "sequence_dropped": ["api/book.py", "<b>x</b>.py"]}
    html = interfaces._sequence_cards(shared, "The write commits here.")
    assert "Drawn from <code>app/urls.py</code>, not the files the model named" in html
    assert "api/book.py" in html and "&lt;b&gt;x&lt;/b&gt;.py" in html and "<b>x</b>" not in html
    assert "none of which could be read" in html and "do not exist" not in html


def test_the_sequence_card_says_the_pick_failed_rather_than_naming_no_files():
    """PR #187 review. A pick that RAISED named nothing because it never
    returned, and with PromptTooLarge the model was never called at all, so
    "the model named no source files" is a claim about an answer that does not
    exist. The note says which failure it was instead."""
    shared = {"sequence_endpoint": "pages/api/zzz.ts", "sequence_grounded": True,
              "sequence_fallback": "pages/api/zzz.ts", "sequence_dropped": [],
              "sequence_pick_error": "PromptTooLarge"}
    html = interfaces._sequence_cards(shared, "Body.")
    assert "The endpoint pick failed (PromptTooLarge)." in html
    assert "named no source files" not in html
    assert "<code>pages/api/zzz.ts</code>" in html


def test_the_sequence_card_still_names_an_empty_pick_when_nothing_raised():
    """The other arm: the pick came back clean and simply listed no files, so
    the original wording is the true one and must survive the fix above."""
    shared = {"sequence_endpoint": "POST /api/a", "sequence_grounded": True,
              "sequence_fallback": "app/urls.py", "sequence_dropped": [],
              "sequence_pick_error": None}
    html = interfaces._sequence_cards(shared, "Body.")
    assert "The model named no source files." in html
    assert "pick failed" not in html


def test_the_sequence_card_says_when_some_named_files_were_not_read():
    """`read_files` leaves a path out for five reasons (missing, empty, past
    the file cap, over the size budget, refused), so the card says "not read",
    which is true of all five, never "not found"."""
    shared = {"sequence_endpoint": "POST /api/a", "sequence_grounded": True,
              "sequence_fallback": None, "sequence_dropped": ["pages/api/missing.ts"]}
    html = interfaces._sequence_cards(shared, "Body.")
    assert "1 of the files the model named was not read" in html
    assert "pages/api/missing.ts" in html
    assert "not found" not in html and "do not exist" not in html


def test_the_sequence_card_says_when_several_named_files_were_not_read():
    """The plural arm of the not-read note: two or more dropped files, no
    fallback (from the /code-review of PR 45, noted on coderay-5wu.10)."""
    shared = {"sequence_endpoint": "POST /api/a", "sequence_grounded": True,
              "sequence_fallback": None, "sequence_dropped": ["pages/api/a.ts", "pages/api/b.ts"]}
    html = interfaces._sequence_cards(shared, "Body.")
    assert "2 of the files the model named were not read" in html
    assert "pages/api/a.ts" in html and "pages/api/b.ts" in html


def test_the_sequence_card_says_when_the_model_named_no_source_files():
    """Both an unusable pick and a pick with an endpoint but no files leave
    nothing to read; one wording covers both without contradicting the title."""
    for endpoint in ("app/urls.py", "POST /api/book"):
        shared = {"sequence_endpoint": endpoint, "sequence_grounded": True,
                  "sequence_fallback": "app/urls.py", "sequence_dropped": []}
        html = interfaces._sequence_cards(shared, "Body.")
        assert "The model named no source files" in html and "<code>app/urls.py</code>" in html
        assert "unusable" not in html


def test_the_sequence_card_keeps_a_dropped_path_with_underscores_literal():
    """Dropped names sit in code spans, so `__init__.py` is not markdown emphasis."""
    for shared in ({"sequence_grounded": True, "sequence_fallback": None, "sequence_dropped": ["api/__init__.py"]},
                   {"sequence_grounded": True, "sequence_fallback": "app/urls.py", "sequence_dropped": ["api/__init__.py"]}):
        html = interfaces._sequence_cards(shared, "Body.")
        assert "<code>api/__init__.py</code>" in html and "<strong>init" not in html


def test_the_sequence_card_survives_a_backtick_in_a_file_name():
    shared = {"sequence_grounded": True, "sequence_fallback": "we`ird.py", "sequence_dropped": ["a`b.py"]}
    html = interfaces._sequence_cards(shared, "Body.")
    assert "<code>we`ird.py</code>" in html and "<code>a`b.py</code>" in html


def test_the_sequence_card_escapes_the_fallback_path():
    """The fallback file name comes from the target repo's own file names."""
    for dropped in ([], ["a.py"]):
        shared = {"sequence_grounded": True, "sequence_fallback": "app/<img src=x onerror=alert(1)>.py",
                  "sequence_dropped": dropped}
        html = interfaces._sequence_cards(shared, "Body.")
        assert "<img" not in html and "&lt;img" in html


def test_the_ungrounded_note_wins_over_the_dropped_files_note():
    shared = {"sequence_grounded": False, "sequence_fallback": None, "sequence_dropped": ["nope.py"]}
    html = interfaces._sequence_cards(shared, "Body.")
    assert "No handler source" in html and "not read" not in html


def test_the_source_note_survives_a_diagram_only_reply():
    """A reply that is a fence and nothing else strips to an empty body; the
    card must still render so the note is not lost while the diagram shows."""
    shared = {"sequence_endpoint": "POST /api/a", "sequence_grounded": True,
              "sequence_fallback": "app/urls.py", "sequence_dropped": ["gone.py"]}
    html = interfaces._sequence_cards(shared, "```mermaid\nsequenceDiagram\n  a->>b: x\n```")
    assert "Drawn from" in html
