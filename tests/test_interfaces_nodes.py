import pytest

import crawl.core.llm as llm_module
from crawl.core.call_llm import (CACHE_BREAKPOINT, DETERMINISTIC_FAILURES, EmptyReply,
                                 PromptTooLarge, ResponseTruncated, _active_label)
from crawl.analyses.interfaces import nodes as n

CARDS = "### Booking (12)\nbody\n\n### Auth (3)\nbody\n"


def _fake_llm(monkeypatch, fn):
    """Fake the LLM at both boundaries the node calls through.

    EndpointSequence reaches the model two ways: directly via call_llm for the
    diagram, and via crawl.core.yaml_call for the endpoint pick. yaml_call
    resolves call_llm in its own module, so patching only this module's name
    would leave the pick calling the real API.
    """
    monkeypatch.setattr(n, "call_llm", fn)
    monkeypatch.setattr(llm_module, "call_llm", fn)


def _sequence_node():
    node = n.EndpointSequence()
    node.wait = 0
    return node


def _repo(tmp_path, files):
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return str(tmp_path)


def test_find_routes_populates_the_surface(tmp_path):
    repo = _repo(tmp_path, {"config/routes.rb": "Rails.routes.draw\n"})
    shared = {"repo_path": repo}
    n.FindRoutes().run(shared)
    assert "Rails.routes.draw" in shared["routes"]
    assert shared["route_files"] == ["config/routes.rb"]


def test_find_routes_refuses_a_repo_with_no_surface_files(tmp_path):
    repo = _repo(tmp_path, {"README.md": "# a library\n"})
    with pytest.raises(SystemExit, match="No route/surface files found"):
        n.FindRoutes().run({"repo_path": repo})


def test_split_menu_separates_the_opener_the_groups_and_the_tour():
    opener, groups, tour = n.split_menu(
        "This API is about booking.\n\n"
        "### Booking (12)\nbody\n\n"
        "## A short tour\n\n### Step 1\nbody\n")
    assert opener == "This API is about booking."
    assert groups.startswith("### Booking (12)")
    assert "Step 1" in tour
    assert "Step 1" not in groups


def test_split_menu_keeps_every_group_when_the_model_wrote_no_tour():
    """The tour heading is optional; without it nothing may be cut."""
    opener, groups, tour = n.split_menu("Opener.\n\n### Booking (12)\nbody\n\n### Auth (3)\nbody\n")
    assert opener == "Opener."
    assert tour == ""
    assert "### Booking (12)" in groups and "### Auth (3)" in groups


def test_split_menu_matches_the_tour_heading_at_any_case():
    _opener, _groups, tour = n.split_menu("### G (1)\nbody\n\n## THE GUIDED TOUR\n\n### Step\nx\n")
    assert "Step" in tour


def test_split_menu_does_not_treat_a_group_card_as_the_tour():
    """`##` is the tour heading; `###` is a group. A regex that matched `#+`
    would cut the first group card whose name mentions a tour."""
    _opener, groups, tour = n.split_menu("### Tour management (4)\nbody\n")
    assert "### Tour management (4)" in groups
    assert tour == ""


def test_first_card_returns_only_the_first_card():
    md = "### One\nbody one\n\n### Two\nbody two\n"
    out = n.first_card(md)
    assert "body one" in out
    assert "body two" not in out


def test_first_card_falls_back_to_a_prefix_when_there_are_no_cards():
    assert n.first_card("just prose, no cards") == "just prose, no cards"


def test_api_menu_stores_the_split_and_the_group_names(monkeypatch):
    reply = "Opener line.\n\n### Booking (12)\nbody\n\n### Auth (3)\nbody\n"
    _fake_llm(monkeypatch, lambda p: reply)
    shared = {"routes": "x"}
    n.ApiMenu().run(shared)
    assert shared["opener"] == "Opener line."
    assert shared["group_names"] == ["Booking (12)", "Auth (3)"]
    assert shared["menu_md"] == reply.strip()


@pytest.mark.parametrize("node_cls,key", [(n.ApiMenu, "menu_md"), (n.TraceActions, "flows_md")])
def test_the_card_nodes_retry_a_reply_with_no_cards(monkeypatch, node_cls, key):
    calls = []

    def reply(prompt):
        calls.append(prompt)
        return "prose, no cards" if len(calls) < 3 else CARDS

    _fake_llm(monkeypatch, reply)
    node = node_cls()
    node.wait = 0
    shared = {"routes": "x", "group_names": ["Booking (12)"]}
    node.run(shared)
    assert len(calls) == 3
    assert shared[key] == CARDS.strip()


def test_trace_actions_is_given_the_group_names(monkeypatch):
    prompts = []
    _fake_llm(monkeypatch, lambda p: prompts.append(p) or CARDS)
    n.TraceActions().run({"routes": "ROUTE-BUNDLE", "group_names": ["Booking (12)"]})
    assert "Booking (12)" in prompts[0]
    assert "ROUTE-BUNDLE" in prompts[0]


def test_trace_actions_falls_back_to_the_groups_markdown_when_no_names_parsed(monkeypatch):
    prompts = []
    _fake_llm(monkeypatch, lambda p: prompts.append(p) or CARDS)
    n.TraceActions().run({"routes": "x", "group_names": [], "groups_md": "### Fallback group\n"})
    assert "Fallback group" in prompts[0]


def test_endpoint_sequence_reads_the_files_the_model_picks(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"pages/api/book.ts": "export default function book() {}\n"})
    replies = [
        '```yaml\nendpoint: "POST /api/book"\nfiles:\n  - pages/api/book.ts\n```',
        "```mermaid\nsequenceDiagram\n  client->>api: POST /api/book\n```",
    ]
    prompts = []

    def reply(p):
        prompts.append(p)
        return replies[len(prompts) - 1]

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m",
              "flows_md": "### F\nbody\n", "route_files": ["pages/api/book.ts"]}
    _sequence_node().run(shared)
    assert shared["sequence_endpoint"] == "POST /api/book"
    assert shared["sequence_files"] == ["pages/api/book.ts"]
    # The handler source reached the diagram prompt, which is the point of step 1.
    assert "export default function book" in prompts[1]
    # A clean pick -- the model's own file was read -- has no fallback and drops nothing.
    assert shared["sequence_fallback"] is None and shared["sequence_dropped"] == []


def test_endpoint_sequence_falls_back_to_the_largest_handler_when_the_pick_is_unusable(
        tmp_path, monkeypatch, capsys):
    """The pick giving up must not cost the section, and must not be silent.

    Two distinguishing choices in one repo. The small handler sorts first
    alphabetically, so picking the largest is what separates the fallback from
    taking whatever comes first. And pages/api sits at the repository root,
    which is the layout Next.js generates and the one the candidate filter used
    to miss for want of a leading slash (coderay-q2r.17): nested under src/ the
    old filter passed and this test would prove nothing.
    """
    repo = _repo(tmp_path, {
        "pages/api/aaa.ts": "small\n",
        "pages/api/zzz.ts": "much longer handler body\n" * 20,
    })

    def reply(prompt):
        if "sequence diagram" in prompt:      # the pick, never usable here
            return "not yaml at all"
        return "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": ["pages/api/aaa.ts", "pages/api/zzz.ts"]}
    _sequence_node().run(shared)
    assert shared["sequence_files"] == ["pages/api/zzz.ts"]
    assert shared["sequence_endpoint"] == "pages/api/zzz.ts"
    assert "falling back" in capsys.readouterr().out


@pytest.mark.parametrize("failure", list(DETERMINISTIC_FAILURES))
def test_endpoint_sequence_falls_back_when_the_pick_hits_a_deterministic_failure(
        tmp_path, monkeypatch, capsys, failure):
    """A truncated or size-refused pick must reach the fallback, not end the run.

    DETERMINISTIC_FAILURES derive from SystemExit, so they pass straight
    through the node's retry loop, which catches Exception, and the default
    exec_fallback only re-raises. The docstring promises the diagram is drawn
    from the largest route file whenever the pick is unusable, and a reply that
    overran the output cap is exactly that -- but catching AssertionError alone
    let it end the run before write_report, costing the diagram, the overview
    and the report itself. keeping_results still dumps what shared holds, so
    the earlier sections survive in run_state.json (coderay-mvy).
    """
    repo = _repo(tmp_path, {
        "pages/api/aaa.ts": "small\n",
        "pages/api/zzz.ts": "much longer handler body\n" * 20,
    })

    def reply(prompt):
        if "sequence diagram" in prompt:      # the pick
            raise failure("the model hit the cap")
        return "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": ["pages/api/aaa.ts", "pages/api/zzz.ts"]}
    _sequence_node().run(shared)
    assert shared["sequence_files"] == ["pages/api/zzz.ts"]
    assert shared["sequence_endpoint"] == "pages/api/zzz.ts"
    assert shared["sequence_grounded"] is True
    assert shared["sequence_fallback"] == "pages/api/zzz.ts"
    # The reason travels to post so the card can say it. "The model named no
    # source files" would be false here: with PromptTooLarge the model was
    # never called at all (PR #187 review).
    assert shared["sequence_pick_error"] == failure.__name__
    out = capsys.readouterr().out
    # Named, not just "unusable": a cap overrun and a ragged reply are
    # different problems and the console is the only place that says which.
    assert failure.__name__ in out and "falling back" in out
    assert "the endpoint pick failed" in out
    assert "named no source files" not in out


def test_endpoint_sequence_retries_a_reply_with_no_diagram(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"pages/api/book.ts": "export default book\n"})
    pick = '```yaml\nendpoint: "POST /x"\nfiles:\n  - pages/api/book.ts\n```'
    calls = []

    def reply(p):
        calls.append(p)
        return pick if "sequence diagram" in p else (
            "no diagram" if len(calls) < 5 else "```mermaid\nsequenceDiagram\n  a->>b: hi\n```")

    _fake_llm(monkeypatch, reply)
    node = _sequence_node()
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": ["pages/api/book.ts"]}
    node.run(shared)
    assert "sequenceDiagram" in shared["sequence_md"]


@pytest.mark.parametrize("name", ["api-menu.md", "endpoint-sequence.md", "trace-action.md"])
def test_every_prompt_loads(name):
    assert n.load_prompt(name).strip()


def test_the_routes_slot_is_filled_before_the_prompt_goes_out(monkeypatch):
    prompts = []
    _fake_llm(monkeypatch, lambda p: prompts.append(p) or CARDS)
    n.ApiMenu().run({"routes": "ROUTE-BUNDLE"})
    assert "{routes}" not in prompts[0]
    assert "ROUTE-BUNDLE" in prompts[0]


def test_the_endpoint_pick_retries_a_malformed_reply_instead_of_giving_up(tmp_path, monkeypatch):
    """The pick goes through crawl.core.yaml_call, which retries a bad reply
    with a varied tail rather than accepting the first failure.

    The distinguishing input is a first reply that is not YAML followed by a
    good one: swallowing the parse error would take the fallback and lose the
    endpoint the model went on to name correctly.
    """
    repo = _repo(tmp_path, {"pages/api/book.ts": "export default book\n",
                            "pages/api/other.ts": "x\n" * 50})
    replies = [
        "sorry, here is prose instead of yaml",
        '```yaml\nendpoint: "POST /api/book"\nfiles:\n  - pages/api/book.ts\n```',
        "```mermaid\nsequenceDiagram\n  a->>b: hi\n```",
    ]
    _fake_llm(monkeypatch, lambda p: replies.pop(0))
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": ["pages/api/book.ts", "pages/api/other.ts"]}
    _sequence_node().run(shared)
    assert shared["sequence_endpoint"] == "POST /api/book"
    assert shared["sequence_files"] == ["pages/api/book.ts"]


def test_a_network_error_during_the_pick_is_not_turned_into_a_silent_fallback(
        tmp_path, monkeypatch):
    """A blanket `except Exception` around the pick swallowed transport errors
    too, quietly degrading the diagram instead of letting the node retry.

    yaml_call catches only parse and validation failures, so this propagates.
    """
    repo = _repo(tmp_path, {"pages/api/book.ts": "export default book\n"})

    def reply(prompt):
        # Only the pick call fails. The diagram call succeeds, so a swallowed
        # transport error would look like a clean run that merely fell back --
        # which is exactly the failure this test exists to catch.
        if "sequence diagram" in prompt:
            raise RuntimeError("connection reset")
        return "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"

    _fake_llm(monkeypatch, reply)
    node = _sequence_node()
    with pytest.raises(RuntimeError, match="connection reset"):
        node.run({"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
                  "route_files": ["pages/api/book.ts"]})


def test_the_endpoint_pick_retries_well_formed_yaml_that_names_nothing(tmp_path, monkeypatch):
    """A reply can parse cleanly and still be useless.

    `endpoint: ""` with no files is valid YAML, so a parse-only check accepts
    it, read_files gets an empty list, and the run drops to the fallback
    without ever asking the model again. The pick is validated, not just
    parsed, so yaml_call retries and the second reply is used. The fallback
    would have chosen zzz.ts, so taking book.ts is what proves the retry.
    """
    repo = _repo(tmp_path, {"pages/api/book.ts": "export default book\n",
                            "pages/api/zzz.ts": "much longer handler\n" * 20})
    replies = [
        '```yaml\nendpoint: ""\nfiles: []\n```',
        '```yaml\nendpoint: "POST /api/book"\nfiles:\n  - pages/api/book.ts\n```',
        "```mermaid\nsequenceDiagram\n  a->>b: hi\n```",
    ]
    _fake_llm(monkeypatch, lambda p: replies.pop(0))
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": ["pages/api/book.ts", "pages/api/zzz.ts"]}
    _sequence_node().run(shared)
    assert shared["sequence_endpoint"] == "POST /api/book"
    assert shared["sequence_files"] == ["pages/api/book.ts"]


def test_the_module_does_not_carry_its_own_yaml_parser():
    """CLAUDE.md: LLM YAML parsing goes through crawl.core, not a local copy.

    The duplicate was a real cache/retry defect once before.
    """
    assert not hasattr(n, "parse_yaml")


@pytest.mark.parametrize("body,shape", [
    ("- a\n- b", "list"),
    ("just a bare string", "scalar"),
    ("42", "number"),
])
def test_a_pick_that_is_not_a_mapping_retries_and_then_falls_back(
        tmp_path, monkeypatch, body, shape):
    """Well-formed YAML of the wrong shape must not kill the run.

    `data or {}` guards None but not shape: a list is truthy, so .get() raised
    AttributeError, which yaml_call does not catch and exec's `except
    AssertionError` did not either. PocketFlow then re-raised it and the whole
    interfaces run died on a bad endpoint pick that the fallback exists to
    absorb. The diagram call below succeeds, so a surviving crash can only come
    from the pick.
    """
    repo = _repo(tmp_path, {"pages/api/book.ts": "export default book\n"})

    def reply(prompt):
        if "sequence diagram" in prompt:
            return f"```yaml\n{body}\n```"
        return "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": ["pages/api/book.ts"]}
    _sequence_node().run(shared)
    assert "sequenceDiagram" in shared["sequence_md"]
    assert shared["sequence_files"] == ["pages/api/book.ts"]


def test_a_scalar_files_reply_is_rejected_rather_than_iterated_per_character(
        tmp_path, monkeypatch):
    """`files: path/to/one.ts` is a plausible reply, and iterating a string
    yields its characters.

    Those one-character paths reach read_files' matcher, which resolves each
    against the repo index -- "s" matches a file at path `s` -- so the diagram
    gets drawn from files unrelated to the endpoint, with a card header naming
    the endpoint and a stdout line reporting a plausible file count. The file
    `s` below is what a per-character read would pull in; the fallback picks
    the largest pages/api handler instead.
    """
    repo = _repo(tmp_path, {"pages/api/aaa.ts": "small\n",
                            "pages/api/zzz.ts": "much longer handler\n" * 20,
                            "s": "unrelated\n"})

    def reply(prompt):
        if "sequence diagram" in prompt:
            return '```yaml\nendpoint: "POST /x"\nfiles: src/pages/api/checkout.ts\n```'
        return "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": ["pages/api/aaa.ts", "pages/api/zzz.ts"]}
    _sequence_node().run(shared)
    assert shared["sequence_files"] == ["pages/api/zzz.ts"]
    assert "s" not in shared["sequence_files"]


def test_a_valid_pick_whose_files_all_miss_says_so_before_falling_back(
        tmp_path, monkeypatch, capsys):
    """The pick names an endpoint and files that resolve to nothing in the repo.
    The fallback draws the diagram from the largest route file, so the terminal
    must say which model-named files were dropped; otherwise a card titled with
    the model's endpoint is drawn from an unrelated file with no marker."""
    repo = _repo(tmp_path, {"pages/api/aaa.ts": "small\n",
                            "pages/api/zzz.ts": "much longer handler\n" * 20})

    def reply(prompt):
        if "sequence diagram" in prompt:
            return '```yaml\nendpoint: "POST /api/book"\nfiles:\n  - nope/none.py\n  - gone.ts\n```'
        return "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": ["pages/api/aaa.ts", "pages/api/zzz.ts"]}
    _sequence_node().run(shared)
    out = capsys.readouterr().out
    assert shared["sequence_files"] == ["pages/api/zzz.ts"]
    assert "nope/none.py" in out and "gone.ts" in out and "falling back" in out
    # coderay-5wu.1: the card needs the same facts, so they travel in shared.
    assert shared["sequence_fallback"] == "pages/api/zzz.ts"
    assert shared["sequence_dropped"] == ["nope/none.py", "gone.ts"]


def test_a_partial_miss_records_the_dropped_files_without_a_fallback(tmp_path, monkeypatch):
    """coderay-5wu.1. Two of three model-named files resolve: the diagram is
    drawn from the two, no fallback fires, and the one not found is recorded
    so the card can say the diagram covers a subset."""
    repo = _repo(tmp_path, {"pages/api/a.ts": "export const a = 1;\n",
                            "pages/api/b.ts": "export const b = 2;\n"})

    def reply(prompt):
        if "sequence diagram" in prompt:
            return '```yaml\nendpoint: "POST /api/a"\nfiles:\n  - pages/api/a.ts\n  - pages/api/b.ts\n  - pages/api/missing.ts\n```'
        return "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": ["pages/api/a.ts", "pages/api/b.ts"]}
    _sequence_node().run(shared)
    assert shared["sequence_files"] == ["pages/api/a.ts", "pages/api/b.ts"]
    assert shared["sequence_fallback"] is None
    assert shared["sequence_dropped"] == ["pages/api/missing.ts"]


def test_a_pick_with_an_endpoint_and_no_files_announces_the_fallback(tmp_path, monkeypatch, capsys):
    """`assert endpoint or paths` accepts a reply that names an endpoint and no
    files. The fallback fires and the card says so; stdout must too, or the
    run reads as clean while the page says otherwise."""
    repo = _repo(tmp_path, {"pages/api/a.ts": "export const a = 1;\n"})

    def reply(prompt):
        if "sequence diagram" in prompt:
            return '```yaml\nendpoint: "POST /api/book"\nfiles: []\n```'
        return "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": ["pages/api/a.ts"]}
    _sequence_node().run(shared)
    assert shared["sequence_fallback"] == "pages/api/a.ts" and shared["sequence_dropped"] == []
    assert shared["sequence_endpoint"] == "POST /api/book"
    assert "falling back to pages/api/a.ts" in capsys.readouterr().out


def test_a_partial_miss_is_announced_on_stdout(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path, {"pages/api/a.ts": "export const a = 1;\n"})

    def reply(prompt):
        if "sequence diagram" in prompt:
            return '```yaml\nendpoint: "POST /api/a"\nfiles:\n  - pages/api/a.ts\n  - pages/api/missing.ts\n```'
        return "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": ["pages/api/a.ts"]}
    _sequence_node().run(shared)
    assert "1 named file not read (pages/api/missing.ts)" in capsys.readouterr().out


def test_a_named_file_that_read_empty_counts_as_not_read(tmp_path, monkeypatch):
    """`read_files` skips an empty file; it exists, so the card wording is
    "not read", and it is recorded as dropped."""
    repo = _repo(tmp_path, {"pages/api/a.ts": "export const a = 1;\n", "pages/api/empty.ts": "   \n"})

    def reply(prompt):
        if "sequence diagram" in prompt:
            return '```yaml\nendpoint: "POST /api/a"\nfiles:\n  - pages/api/a.ts\n  - pages/api/empty.ts\n```'
        return "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": ["pages/api/a.ts"]}
    _sequence_node().run(shared)
    assert shared["sequence_dropped"] == ["pages/api/empty.ts"]


def test_paths_past_the_file_cap_are_recorded_as_not_read(tmp_path, monkeypatch):
    files = {f"pages/api/f{i}.ts": f"export const f{i} = 1;\n" for i in range(10)}
    repo = _repo(tmp_path, files)

    def reply(prompt):
        if "sequence diagram" in prompt:
            return "```yaml\nendpoint: \"POST /x\"\nfiles:\n" + "".join(f"  - {p}\n" for p in sorted(files)) + "```"
        return "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": list(files)}
    _sequence_node().run(shared)
    assert len(shared["sequence_files"]) == 8
    assert shared["sequence_dropped"] == ["pages/api/f8.ts", "pages/api/f9.ts"]


def test_a_fallback_that_reads_nothing_is_not_recorded_as_the_source(tmp_path, monkeypatch):
    """The named file is empty and it is also the only route file, so the
    fallback reads nothing; sequence_fallback must not claim a source."""
    repo = _repo(tmp_path, {"pages/api/a.ts": "  \n"})

    def reply(prompt):
        if "sequence diagram" in prompt:
            return '```yaml\nendpoint: "POST /x"\nfiles:\n  - pages/api/a.ts\n```'
        return "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": ["pages/api/a.ts"]}
    _sequence_node().run(shared)
    assert shared["sequence_grounded"] is False and shared["sequence_fallback"] is None


def test_a_valid_pick_with_no_fallback_candidates_is_ungrounded_and_records_the_dropped_files(
        tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"README.md": "x\n"})

    def reply(prompt):
        if "sequence diagram" in prompt:
            return '```yaml\nendpoint: "POST /x"\nfiles:\n  - nope.py\n```'
        return "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "", "route_files": []}
    _sequence_node().run(shared)
    assert shared["sequence_grounded"] is False
    assert shared["sequence_fallback"] is None and shared["sequence_dropped"] == ["nope.py"]


def test_the_node_and_the_card_agree_on_the_fallback(tmp_path, monkeypatch):
    """The two halves share key names by contract; this runs the node and
    renders the card from what it stored."""
    from crawl.analyses import interfaces
    repo = _repo(tmp_path, {"pages/api/zzz.ts": "much longer handler\n" * 20})

    def reply(prompt):
        if "sequence diagram" in prompt:
            return '```yaml\nendpoint: "POST /api/book"\nfiles:\n  - nope/none.py\n```'
        return "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": ["pages/api/zzz.ts"]}
    _sequence_node().run(shared)
    html = interfaces._sequence_cards(shared, shared["sequence_md"])
    assert "Drawn from <code>pages/api/zzz.ts</code>" in html and "nope/none.py" in html


def test_the_sequence_fallback_uses_a_non_nextjs_route_file(tmp_path, monkeypatch):
    """coderay-q2r.25. Rails, Django, Go, tRPC and GraphQL had no candidates.

    This repo has no pages/api at all, so the old filter returned nothing and
    the diagram was drawn from the route list with no source. Both files are
    route files; the larger one must win.
    """
    repo = _repo(tmp_path, {"config/routes.rb": "Rails.routes\n",
                            "app/urls.py": "urlpatterns = []\n" * 40})

    def reply(prompt):
        if "sequence diagram" in prompt:
            return "not yaml at all"
        return "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": ["config/routes.rb", "app/urls.py"]}
    _sequence_node().run(shared)
    assert shared["sequence_files"] == ["app/urls.py"]
    assert shared["sequence_grounded"] is True


def test_a_diagram_drawn_with_no_handler_source_is_marked_ungrounded(tmp_path, monkeypatch):
    """With no route file readable at all there is nothing to ground it in, and
    that fact has to reach the page rather than only stdout."""
    repo = _repo(tmp_path, {"config/routes.rb": "Rails.routes\n"})

    def reply(prompt):
        if "sequence diagram" in prompt:
            return "not yaml at all"
        return "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": []}          # nothing to fall back to
    _sequence_node().run(shared)
    assert shared["sequence_grounded"] is False


def test_the_no_routes_message_names_go_among_the_frameworks(tmp_path):
    """A Go CLI with no HTTP registrations has no surface; the user who reads
    this message must not conclude Go is unsupported."""
    _repo(tmp_path, {"cmd/tool/main.go": "func main() { cmd.Execute() }\n"})
    with pytest.raises(SystemExit) as e:
        n.FindRoutes().run({"repo_path": str(tmp_path)})
    assert "Go" in str(e.value) and "Rails" in str(e.value)


def test_the_sequence_summary_line_strips_control_characters_from_the_endpoint(tmp_path, monkeypatch, capsys):
    """coderay-q2r.55. The endpoint is model text printed to the terminal."""
    repo = _repo(tmp_path, {"pages/api/a.ts": "export const a = 1;\n"})

    def reply(prompt):
        if "sequence diagram" in prompt:
            return '```yaml\nendpoint: "POST /api/a\x1b[2K\rFAKE"\nfiles:\n  - pages/api/a.ts\n```'
        return "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "", "route_files": ["pages/api/a.ts"]}
    _sequence_node().run(shared)
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\r" not in out.replace("\r\n", "\n")


def test_sent_lists_the_route_files_read_and_the_sequence_sources_once():
    """coderay-3eu. The sequence view reads model-picked source files after the
    route files; a file in both lists left the machine once."""
    from crawl.analyses.interfaces import sent
    shared = {"route_files_read": ["api/routes.ts", "api/users.ts"], "sequence_files": ["lib/db.ts", "api/users.ts"]}
    assert sent(shared) == {"files": ["api/routes.ts", "api/users.ts", "lib/db.ts"]}
    assert sent({"route_files_read": ["a"]}) == {"files": ["a"]}


# ---- coderay-46b.18: a real run past a significant drop says so

def _many_routes(tmp_path, count=40):
    return _repo(tmp_path, {f"pages/api/r{i:02d}.ts":
                            "export default function h() {}\n" + "// pad\n" * 40
                            for i in range(count)})


def test_find_routes_points_at_the_pre_flight_command_past_a_significant_drop(tmp_path, capsys):
    repo = _many_routes(tmp_path)
    n.FindRoutes().run({"repo_path": repo, "codebase_budget": 1500})
    out = capsys.readouterr().out

    assert "finds its files by convention" in out
    assert "--codebase-budget" in out
    assert "estimate-token-usage interfaces" in out
    assert "--include" not in out, "these analyses declare no pattern flags"


def test_find_routes_says_nothing_extra_when_the_drop_is_small(tmp_path, capsys):
    repo = _many_routes(tmp_path, count=4)
    n.FindRoutes().run({"repo_path": repo, "codebase_budget": 1_000_000})
    assert "estimate-token-usage" not in capsys.readouterr().out


def test_find_routes_does_not_speak_for_files_no_budget_could_admit(tmp_path, capsys):
    """The gate is the budget's own cuts, not found-minus-kept. An empty surface
    file is found and never reaches the bundle at any budget, so naming
    --codebase-budget for it would be a lever that admits none of them -- the
    same reading preview() takes."""
    files = {f"pages/api/empty{i:02d}.ts": "" for i in range(30)}
    files["pages/api/real.ts"] = "export default function h() {}\n"
    repo = _repo(tmp_path, files)

    n.FindRoutes().run({"repo_path": repo, "codebase_budget": 1_000_000})
    assert "estimate-token-usage" not in capsys.readouterr().out


# ---- agent-projects-iaq1.1: the diagram call fails and the run goes on

DIAGRAM = "```mermaid\nsequenceDiagram\n  a->>b: hi\n```"
RETRY_LINE = ("\n\nYour previous reply was rejected: it had no Mermaid "
              "`sequenceDiagram` in it. (retry {})")


def _drawing(tmp_path, monkeypatch, *outcomes):
    """A node whose pick always succeeds and whose diagram calls give
    `outcomes` in order, an exception raised and a string returned. Returns
    the node, its shared state and the list the diagram prompts land in."""
    repo = _repo(tmp_path, {"pages/api/book.ts": 'const k = "AKIAIOSFODNN7EXAMPLE";\n'})
    left, draws = list(outcomes), []

    def reply(prompt):
        if "sequence diagram" in prompt:
            return ('```yaml\nendpoint: "POST /x"\nfiles:\n  - pages/api/book.ts\n'
                    '  - pages/api/gone.ts\n```')
        draws.append(prompt)
        outcome = left.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
              "route_files": ["pages/api/book.ts"]}
    return _sequence_node(), shared, draws


@pytest.mark.parametrize("failure", list(DETERMINISTIC_FAILURES))
def test_a_diagram_call_that_hits_a_deterministic_failure_does_not_end_the_run(
        tmp_path, monkeypatch, capsys, failure):
    """These derive from SystemExit, so neither the retry loop nor
    exec_fallback sees one: only a handler in exec keeps the report. One call,
    since a retry would bill the same failure again."""
    # At least as long as the longest real one, which also ends with the setting.
    message = "the reply\x1b[2K was cut " + "x" * 260 + "; raise LLM_MAX_OUTPUT_TOKENS"
    node, shared, draws = _drawing(tmp_path, monkeypatch, failure(message))
    node.run(shared)
    assert len(draws) == 1
    assert shared["sequence_md"] == ""
    assert shared["sequence_error"] == {
        ResponseTruncated: "the model's reply was cut off before it finished",
        PromptTooLarge: "the prompt was larger than the model accepts"}[failure]
    out = capsys.readouterr().out
    assert out.count("could not be drawn") == 1
    # The message names the setting to raise, so it reaches the console whole.
    assert failure.__name__ in out and "raise LLM_MAX_OUTPUT_TOKENS" in out
    assert "\x1b" not in out
    assert "source files)" not in out


def test_a_failed_diagram_keeps_what_its_try_learned(tmp_path, monkeypatch, capsys):
    """The card titles itself with the endpoint, the manifest lists the files
    the prompt carried, and the redaction count covers them once."""
    node, shared, _draws = _drawing(tmp_path, monkeypatch, "prose", "prose", "prose")
    node.run(shared)
    assert shared["sequence_endpoint"] == "POST /x"
    assert shared["sequence_files"] == ["pages/api/book.ts"]
    assert shared["sequence_grounded"] is True
    assert shared["sequence_fallback"] is None
    assert shared["sequence_dropped"] == ["pages/api/gone.ts"]
    assert shared["sequence_pick_error"] is None
    assert shared["redactions"].total() == 1
    assert "could not be drawn" in capsys.readouterr().out


@pytest.mark.parametrize("bad,reason,named", [
    ("no diagram here", "the model's last reply had no sequence diagram in it",
     "AssertionError: no sequence diagram produced"),
    (EmptyReply("anthropic returned an empty response"), "the model's last reply was empty",
     "EmptyReply: anthropic returned an empty response"),
])
def test_three_replies_with_no_diagram_are_three_real_tries_and_then_no_diagram(
        tmp_path, monkeypatch, capsys, bad, reason, named):
    """call_llm caches a reply before the node looks at it, so an identical
    prompt replays the rejected one: every try has to differ from the last.
    The text before the breakpoint must not, or the provider's cached prefix
    is lost with it."""
    node, shared, draws = _drawing(tmp_path, monkeypatch, bad, bad, bad)
    node.run(shared)
    assert len(draws) == 3
    first = draws[0]
    assert "previous reply" not in first
    assert draws[1] == first + RETRY_LINE.format(1)
    assert draws[2] == first + RETRY_LINE.format(2)
    assert len({p.partition(CACHE_BREAKPOINT)[0] for p in draws}) == 1
    assert shared["sequence_md"] == "" and shared["sequence_error"] == reason
    out = capsys.readouterr().out
    assert out.count("could not be drawn") == 1 and named in out
    assert "source files)" not in out


def test_the_last_reply_names_the_reason(tmp_path, monkeypatch, capsys):
    node, shared, _draws = _drawing(tmp_path, monkeypatch, EmptyReply("empty"), "prose", "prose")
    node.run(shared)
    assert shared["sequence_error"] == "the model's last reply had no sequence diagram in it"
    assert "AssertionError" in capsys.readouterr().out


@pytest.mark.parametrize("bad", ["no diagram here", EmptyReply("empty")])
def test_a_retry_that_draws_the_diagram_is_a_normal_run(tmp_path, monkeypatch, capsys, bad):
    node, shared, draws = _drawing(tmp_path, monkeypatch, bad, DIAGRAM)
    node.run(shared)
    assert len(draws) == 2
    assert shared["sequence_md"] == DIAGRAM and shared["sequence_error"] is None
    out = capsys.readouterr().out
    assert "could not be drawn" not in out and "(from 1 source files)" in out


@pytest.mark.parametrize("reply", ["```mermaid\nflowchart TD\n```", "sequenceDiagram\n  a->>b: hi"])
def test_either_mark_of_a_diagram_is_enough(tmp_path, monkeypatch, reply):
    """Pins the loose check for a diagram that was here before a failed one could
    be survived. It accepts too much: the unfenced reply draws nothing on the
    page, and neither would prose that only names a `sequenceDiagram`."""
    node, shared, draws = _drawing(tmp_path, monkeypatch, reply)
    node.run(shared)
    assert len(draws) == 1
    assert shared["sequence_md"] == reply and shared["sequence_error"] is None


def test_a_second_run_of_the_node_starts_its_count_again(tmp_path, monkeypatch, capsys):
    """The count lives on the prep result; on the node it would outlast a run."""
    node, shared, draws = _drawing(tmp_path, monkeypatch, "prose", DIAGRAM, DIAGRAM)
    node.run(shared)
    node.run(shared)
    assert draws[2] == draws[0]


@pytest.mark.parametrize("outcomes,error", [
    ([ConnectionError("reset")] * 3, ConnectionError),
    (["prose", "prose", ConnectionError("reset")], ConnectionError),
    ([RuntimeError("Gemini stopped early (finish_reason=SAFETY)")] * 3, RuntimeError),
])
def test_any_other_error_on_the_last_try_still_stops_the_run(
        tmp_path, monkeypatch, outcomes, error):
    node, shared, draws = _drawing(tmp_path, monkeypatch, *outcomes)
    with pytest.raises(error, match="reset|Gemini stopped early"):
        node.run(shared)
    assert len(draws) == 3
    assert "sequence_md" not in shared


def test_a_network_error_adds_no_retry_line(tmp_path, monkeypatch):
    """The line says the last reply was rejected; after a network error there
    was no reply. The count is of rejected replies, not of tries."""
    node, shared, draws = _drawing(
        tmp_path, monkeypatch, ConnectionError("reset"), "prose", DIAGRAM)
    node.run(shared)
    assert draws[1] == draws[0]
    assert draws[2] == draws[0] + RETRY_LINE.format(1)
    assert shared["sequence_error"] is None


def test_a_network_error_does_not_reset_the_count_of_rejected_replies(tmp_path, monkeypatch):
    """The rejected reply is still cached, so a third prompt without the line
    would replay it. The number may repeat: the failed call cached nothing."""
    node, shared, draws = _drawing(
        tmp_path, monkeypatch, "prose", ConnectionError("reset"), DIAGRAM)
    node.run(shared)
    assert len(draws) == 3
    assert draws[2] == draws[0] + RETRY_LINE.format(1)
    assert shared["sequence_md"] == DIAGRAM and shared["sequence_error"] is None


def test_an_empty_reply_to_the_pick_still_stops_the_run(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"pages/api/book.ts": "export default book\n"})
    picks = []

    def reply(prompt):
        if "sequence diagram" in prompt:
            picks.append(prompt)
            raise EmptyReply("anthropic returned an empty response")
        return DIAGRAM

    _fake_llm(monkeypatch, reply)
    with pytest.raises(EmptyReply):
        _sequence_node().run({"repo_path": repo, "routes": "r", "menu_md": "m", "flows_md": "",
                              "route_files": ["pages/api/book.ts"]})
    assert len(picks) == 3


# ---- agent-projects-tdo1.1: a menu or trace reply with no card gets a real retry

CARD_LINE = "\n\nYour previous reply was rejected: it had no `###` card in it. (retry {})"

card_nodes = pytest.mark.parametrize("node_cls,key,message", [
    (n.ApiMenu, "menu_md", "menu produced no `###` feature-group cards"),
    (n.TraceActions, "flows_md", "trace produced no `###` flow cards"),
])


def _carding(monkeypatch, node_cls, *outcomes):
    """A card node whose paid calls give `outcomes` in order, an exception
    raised and a string returned. The fake remembers replies as call_llm's
    cache does: a prompt that got one gets it again, unpaid. Returns the node,
    its shared state and the list the paid prompts land in."""
    left, cache, paid = list(outcomes), {}, []

    def reply(prompt):
        if prompt not in cache:
            paid.append(prompt)
            outcome = left.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            cache[prompt] = outcome
        return cache[prompt]

    _fake_llm(monkeypatch, reply)
    node = node_cls()
    node.wait = 0
    return node, {"routes": "x", "group_names": ["Booking (12)"]}, paid


@card_nodes
def test_a_reply_with_no_card_gets_a_real_second_try(monkeypatch, node_cls, key, message):
    """call_llm caches a reply before the node looks at it, so the same prompt
    again replays the rejected one and a single bad reply ended the run."""
    node, shared, paid = _carding(monkeypatch, node_cls, "prose, no cards", CARDS)
    node.run(shared)
    assert paid[1:] == [paid[0] + CARD_LINE.format(1)]
    assert "previous reply" not in paid[0]
    assert shared[key] == CARDS.strip()


@card_nodes
def test_three_replies_with_no_card_are_three_paid_calls_and_stop_the_run(
        monkeypatch, node_cls, key, message):
    # Two good replies stand behind the three, so a fourth call would show.
    node, shared, paid = _carding(monkeypatch, node_cls, "one", "two", "three", CARDS, CARDS)
    with pytest.raises(AssertionError) as e:
        node.run(shared)
    assert str(e.value) == message
    assert paid == [paid[0], paid[0] + CARD_LINE.format(1), paid[0] + CARD_LINE.format(2)]
    assert len({p.partition(CACHE_BREAKPOINT)[0] for p in paid}) == 1
    assert key not in shared


@card_nodes
def test_a_card_retry_after_only_a_network_error_sends_the_first_prompt_again(
        monkeypatch, node_cls, key, message):
    node, shared, paid = _carding(monkeypatch, node_cls, ConnectionError("reset"), CARDS)
    node.run(shared)
    assert len(paid) == 2 and paid[1] == paid[0]
    assert "previous reply" not in paid[0]


@card_nodes
def test_a_network_error_keeps_the_count_of_rejected_card_replies(
        monkeypatch, node_cls, key, message):
    """The rejected reply is still cached, so a third prompt without the line
    would replay it."""
    node, shared, paid = _carding(
        monkeypatch, node_cls, "prose", ConnectionError("reset"), CARDS)
    node.run(shared)
    assert len(paid) == 3
    assert paid[2] == paid[0] + CARD_LINE.format(1)
    assert shared[key] == CARDS.strip()


@pytest.mark.parametrize("error", [ConnectionError("reset"), EmptyReply("empty response")],
                         ids=lambda e: type(e).__name__)
@card_nodes
def test_three_errors_from_a_card_call_stop_the_run_with_the_error(
        monkeypatch, node_cls, key, message, error):
    node, shared, paid = _carding(monkeypatch, node_cls, *[error] * 3)
    with pytest.raises(type(error)) as e:
        node.run(shared)
    assert e.value is error
    assert paid == [paid[0]] * 3
    assert key not in shared


@card_nodes
def test_a_second_run_of_a_card_node_starts_without_the_line(
        monkeypatch, node_cls, key, message):
    """The count lives on the prep result; on the node it would outlast a run."""
    replies, sent = ["prose", CARDS, CARDS], []
    _fake_llm(monkeypatch, lambda p: sent.append(p) or replies.pop(0))
    node = node_cls()
    node.wait = 0
    node.run({"routes": "x", "group_names": ["Booking (12)"]})
    node.run({"routes": "x", "group_names": ["Booking (12)"]})
    assert sent[1] == sent[0] + CARD_LINE.format(1)
    assert sent[2] == sent[0]


@pytest.mark.parametrize("node_cls,label", [(n.ApiMenu, "api-menu"), (n.TraceActions, "trace-action")])
def test_a_card_node_labels_its_call_on_every_try(monkeypatch, node_cls, label):
    """The prompt log and the per-prompt usage name a call by this label."""
    labels, replies = [], ["prose", CARDS]
    _fake_llm(monkeypatch, lambda p: labels.append(_active_label["v"]) or replies.pop(0))
    node = node_cls()
    node.wait = 0
    node.run({"routes": "x", "group_names": ["Booking (12)"]})
    assert labels == [label, label]
