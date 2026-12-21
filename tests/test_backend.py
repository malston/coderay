import argparse
import os

import pytest

from crawl.analyses import ANALYSES
from crawl.analyses import backend
from crawl.analyses.backend.backend_crawl import PER_LAYER_SAMPLE
from crawl.core.drop_advice import significant_drop
from budget_cli import BAD_BUDGET_VALUES, assert_rejects_bad_budget, assert_rejects_bad_budget_env, parse_with_budget

def test_backend_is_registered():
    assert ANALYSES["backend"] is backend
    assert backend.NAME == "backend"

def test_backend_satisfies_the_analysis_interface():
    for attr in ("NAME", "build_flow", "add_arguments", "init_shared", "run"):
        assert hasattr(backend, attr), attr

def test_backend_declares_the_card_family_contract():
    assert len(backend.SECTIONS) == 3
    assert [s.key for s in backend.SECTIONS] == ["pipeline_md", "layercode_md", "trace_md"]
    assert [s.number for s in backend.SECTIONS] == ["01", "02", "03"]
    assert backend.THEME.title_suffix == "backend"

def test_backend_raises_more_output_tokens():
    assert backend.ENV_DEFAULTS == {"LLM_MAX_OUTPUT_TOKENS": "32768"}

def test_add_arguments_adds_the_budget_and_the_pattern_flags():
    parser = argparse.ArgumentParser()
    parser.add_argument("repo_path")
    parser.add_argument("--out", default=None)
    before = {a.dest for a in parser._actions}
    backend.add_arguments(parser)
    assert {a.dest for a in parser._actions} - before == {"codebase_budget", "include", "exclude",
                                                            "propose_patterns"}

def test_init_shared_carries_the_repo_path_budget_and_patterns():
    args = argparse.Namespace(repo_path="/tmp/toy_repo", out=None, codebase_budget=650_000,
                              include=["app/**"], exclude=["app/legacy/**"])
    shared = backend.init_shared(args)
    redactions = shared.pop("redactions")
    assert shared == {"repo_path": "/tmp/toy_repo", "codebase_budget": 650_000,
                      "include": ["app/**"], "exclude": ["app/legacy/**"],
                      "propose_patterns": False}
    assert redactions.total() == 0
    # A Namespace built without the pattern flags still gets empty lists.
    bare = argparse.Namespace(repo_path="/tmp/toy_repo", out=None, codebase_budget=650_000)
    assert backend.init_shared(bare)["include"] == backend.init_shared(bare)["exclude"] == []


# coderay-mlb: the codebase budget is settable from the command line and the
# environment, like tour's.
def _parse(argv, monkeypatch, env=None):
    return parse_with_budget(backend.add_arguments, "crawl backend", argv, monkeypatch, env)


def test_codebase_budget_defaults_to_the_backend_constant(monkeypatch):
    from crawl.analyses.backend.backend_crawl import DEFAULT_MAX_CHARS
    args = _parse([], monkeypatch)
    assert args.codebase_budget == DEFAULT_MAX_CHARS
    assert backend.init_shared(args)["codebase_budget"] == DEFAULT_MAX_CHARS


@pytest.mark.parametrize("bad", BAD_BUDGET_VALUES)
def test_codebase_budget_rejects_a_bad_value_at_parse_time(monkeypatch, capsys, bad):
    assert_rejects_bad_budget(backend.add_arguments, "crawl backend", monkeypatch, capsys, bad)


def test_codebase_budget_rejects_a_bad_env_value_at_parse_time(monkeypatch, capsys):
    assert_rejects_bad_budget_env(backend.add_arguments, "crawl backend", monkeypatch, capsys)


def test_build_bundle_prep_reads_the_budget_from_shared():
    from crawl.analyses.backend.backend_crawl import DEFAULT_MAX_CHARS
    from crawl.analyses.backend.nodes import BuildBundle
    node = BuildBundle()
    assert node.prep({"repo_path": "/tmp/x", "codebase_budget": 4242,
                      "include": ["a/**"], "exclude": ["b/**"]}) == ("/tmp/x", 4242, ["a/**"], ["b/**"], False, [])
    # A shared dict built without going through init_shared (as unit tests do)
    # still gets the crawl module's own default, and no patterns.
    assert node.prep({"repo_path": "/tmp/x"}) == ("/tmp/x", DEFAULT_MAX_CHARS, None, None, False, [])
    # The empty lists init_shared writes pass straight through: list_files
    # treats [] as no filter, so no caller converts them (coderay-46b.1).
    assert node.prep({"repo_path": "/tmp/x", "include": [], "exclude": []}) == (
        "/tmp/x", DEFAULT_MAX_CHARS, [], [], False, [])


def test_build_bundle_exec_hands_the_budget_to_build_bundle(monkeypatch):
    import crawl.analyses.backend.nodes as backend_nodes
    from crawl.analyses.backend.nodes import BuildBundle
    seen = {}

    def fake_build_bundle(repo, max_chars, include, exclude):
        seen.update(repo=repo, max_chars=max_chars, include=include, exclude=exclude)
        return "bundle", {"counts": {}}

    monkeypatch.setattr(backend_nodes.bc, "build_bundle", fake_build_bundle)
    BuildBundle().exec(("/tmp/x", 4242, ["a/**"], None, False, []))
    assert seen == {"repo": "/tmp/x", "max_chars": 4242, "include": ["a/**"], "exclude": None}

def test_build_flow_starts_at_build_bundle():
    from crawl.analyses.backend.nodes import BuildBundle
    assert isinstance(backend.build_flow().start_node, BuildBundle)

def test_run_rejects_a_path_that_is_not_a_directory(tmp_path):
    f = tmp_path / "a-file"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit, match="is not a directory"):
        backend.run(argparse.Namespace(repo_path=str(f), out=None))

def test_overview_spec_names_the_three_sections():
    spec = backend.overview_spec({"repo_path": "/tmp/toy_repo", "layer_counts": {"route": 4}})
    assert spec["name"] == "toy_repo"
    assert [t for t, _ in spec["sections"]] == ["The pipeline", "The code", "The trace"]
    assert "route 4" in spec["facts"]


def test_overview_spec_name_matches_the_name_the_page_is_rendered_with(tmp_path, monkeypatch):
    """The overview prompt and the page title must name the same repo.

    run_analysis hands the renderer repo_name_of(args.repo_path) as the page
    title. If overview_spec computed the name differently, the LLM-written copy
    would name a different repo than the heading above it. "." is the case that
    exposes a divergence.
    """
    from crawl.core.runner import repo_name_of

    repo = tmp_path / "toy_repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    spec = backend.overview_spec({"repo_path": ".", "layer_counts": {}})
    assert spec["name"] == repo_name_of(".") == "toy_repo"
    # "." is the shape that separates the two implementations: a naive
    # os.path.basename(repo_path) returns "." here, not the directory name.
    assert spec["name"] != os.path.basename(".")


# coderay-0u7.3: past a significant budget cut, the preview names an --exclude
# candidate grounded in the bundle, the same advice product-intent gives.

def _drop_repo(tmp_path, count=40):
    """A repo whose route layer is uncapped, so a small budget cuts whole files
    rather than hitting the per-layer sample. The budget keeps aaa_lib/ and
    cuts zzz_app/, two separate top-level directories, so a pattern aimed at
    what is in the bundle leaves every cut file where it is."""
    (tmp_path / "aaa_lib" / "routes").mkdir(parents=True)
    for i in range(3):
        (tmp_path / "aaa_lib" / "routes" / f"r{i:02d}.py").write_text("x = 1\n" * 200,
                                                                      encoding="utf-8")
    (tmp_path / "zzz_app" / "routes").mkdir(parents=True)
    for i in range(count):
        (tmp_path / "zzz_app" / "routes" / f"r{i:02d}.py").write_text("x = 1\n" * 200,
                                                                      encoding="utf-8")
    return str(tmp_path)


def _args(repo_path, codebase_budget, include=None, exclude=None):
    return argparse.Namespace(repo_path=repo_path, include=include or [],
                              exclude=exclude or [], codebase_budget=codebase_budget)


def _refill_repo(tmp_path):
    """Two handler directories of equal size, and a route layer the budget cuts.

    The handler layer fills to its sample cap from either directory alone, so
    excluding one lets the other take the same characters and the cut route
    files stay out. Any pattern aimed at a handler directory here frees
    nothing (coderay-46b.17).
    """
    (tmp_path / "zzz_app" / "routes").mkdir(parents=True)
    for i in range(40):
        (tmp_path / "zzz_app" / "routes" / f"r{i:02d}.py").write_text(
            "# route\n" + "x = 1\n" * 250, encoding="utf-8")
    for d in ("aaa_lib", "mmm_core"):
        (tmp_path / d / "views").mkdir(parents=True)
        for i in range(PER_LAYER_SAMPLE):
            (tmp_path / d / "views" / f"v{i:02d}.py").write_text(
                "# handler\n" + "y = 2\n" * 59, encoding="utf-8")
    return str(tmp_path)


def test_the_advice_is_measured_not_predicted(tmp_path):
    """PR #133 round 3. Each layer takes an equal share of what is left when its
    turn comes, so removing a layer changes the arithmetic for every layer after
    it, and freed characters can buy fewer, larger files. No rule over the
    bundle can predict that. Here excluding the named directory would leave the
    model with less than it started with, so nothing may be named.

    Reviewer measurement over generated repositories: of eighteen patterns the
    old rule named, seven helped and eleven freed nothing, four of those
    shrinking the bundle outright."""
    for d, n, total in (("middleware", 26, 630_500), ("models", 4, 66_500),
                        ("routes", 30, 860_000)):
        (tmp_path / d).mkdir(parents=True)
        per = total // n
        for i in range(n):
            (tmp_path / d / f"f{i:02d}.py").write_text("x = 1\n" * (per // 6),
                                                       encoding="utf-8")

    result = backend.preview(_args(str(tmp_path), codebase_budget=300_000))

    named = [n for n in result["notes"] if "--exclude" in n]
    assert not named, f"named a pattern that leaves the model with less: {named}"


def test_an_empty_file_does_not_disqualify_its_layer_from_the_advice(tmp_path):
    """PR #133 round 3. A layer is left out of the advice when it holds a file
    that would take back any room freed inside it. A file with no text takes
    nothing back: build_bundle skips it however much room there is. Counting
    it as a refill let one empty __init__.py in a routes/ directory suppress a
    working recommendation and replace it with a false one."""
    (tmp_path / "alpha" / "routes").mkdir(parents=True)
    for i in range(20):
        (tmp_path / "alpha" / "routes" / f"r{i:02d}.py").write_text("x = 1\n" * 200,
                                                                    encoding="utf-8")
    (tmp_path / "beta" / "routes").mkdir(parents=True)
    for i in range(38):
        (tmp_path / "beta" / "routes" / f"r{i:02d}.rb").write_text("y = 2\n" * 200,
                                                                    encoding="utf-8")
    (tmp_path / "beta" / "routes" / "__init__.py").write_text("", encoding="utf-8")

    result = backend.preview(_args(str(tmp_path), codebase_budget=42_000))

    note = next(n for n in result["notes"] if "--exclude" in n)
    assert "alpha/**" in note, note


def test_the_note_s_count_has_a_list_beside_it_that_equals_it(tmp_path):
    """PR #133 review. The note is sized from the budget's own cuts, and the
    preview published only the larger matched-but-not-bundled set, so a reader
    saw a list of one length and a note asserting another with no way to tell
    which files it meant. The preview contract says a count and its list cannot
    disagree."""
    repo = _drop_repo(tmp_path)
    # Twenty handlers against a sample cap of eighteen: two are out for the cap,
    # not the budget, so the two sets genuinely differ here.
    (tmp_path / "app" / "views").mkdir(parents=True)
    for i in range(PER_LAYER_SAMPLE + 2):
        (tmp_path / "app" / "views" / f"v{i:02d}.py").write_text("y = 2\n" * 5, encoding="utf-8")
    result = backend.preview(_args(repo, codebase_budget=6_000))
    note = next(n for n in result["notes"] if "--exclude" in n)
    cut = result["files"]["dropped by the budget"]
    assert len(cut) < len(result["dropped"]), "this repo no longer separates the two sets"
    assert f"{len(cut):,} files were dropped by the budget" in note, (note, len(cut))
    assert result["counts"]["files dropped by the budget"] == len(cut)


def test_preview_will_not_name_a_directory_whose_room_its_own_layer_takes_back(tmp_path):
    """coderay-46b.17. Each layer draws from its own queue, so room freed inside
    a layer goes to that layer's own waiting files, never to the layer the
    budget cut. Naming such a directory promises room the exclusion cannot
    deliver, and following the advice leaves the cut count unchanged."""
    repo = _refill_repo(tmp_path)
    result = backend.preview(_args(repo, codebase_budget=30_000))
    # Guard on the set the gate is sized from, not the larger matched-but-not-
    # bundled one: 18 of those are handler files out for their layer's sample
    # cap, which the gate never counts. Guarding on the wrong set let this pass
    # with no note at all if the gate stopped firing (PR #133 round 3).
    assert len(result["files"]["dropped by the budget"]) >= 25, result["counts"]
    assert any("also hold the dropped files" in n for n in result["notes"]), result["notes"]
    named = [n for n in result["notes"] if "--exclude" in n]
    assert not named, f"named a directory its own layer would refill: {named}"


def test_following_the_named_pattern_actually_reduces_the_cut(tmp_path):
    """The advice is only true if acting on it helps: every test before this one
    checked the pattern avoids the cut files, which is a different question
    from whether excluding it brings any of them back. This fixture has one
    uncapped layer, so it is the good case -- the pattern is named and it
    works. The case where naming would be wrong is
    test_the_advice_is_measured_not_predicted."""
    repo = _drop_repo(tmp_path)
    before = backend.preview(_args(repo, codebase_budget=6_000))
    note = next(n for n in before["notes"] if "--exclude" in n)
    assert "aaa_lib/**" in note, note
    after = backend.preview(_args(repo, codebase_budget=6_000, exclude=["aaa_lib/**"]))
    assert len(after["dropped"]) < len(before["dropped"]), (
        f"excluding the named pattern freed nothing: {len(before['dropped'])} "
        f"cut before, {len(after['dropped'])} after")


def test_preview_recommends_a_pattern_when_the_budget_cut_a_large_share(tmp_path):
    repo = _drop_repo(tmp_path)
    result = backend.preview(_args(repo, codebase_budget=6_000))
    assert len(result["dropped"]) >= 25, "the budget kept too much; this tests nothing"
    note = next(n for n in result["notes"] if "--exclude" in n)
    assert "aaa_lib/**" in note, note
    from crawl.core.files import matching
    assert not matching(["aaa_lib/**"], result["dropped"]), "the named pattern covers a cut file"
    assert "% of what is in the bundle" in note
    # Conditional, not a command: ranking is by size alone, so the top group
    # can be the repo's real source.
    assert "if it is not essential" in note


def test_preview_says_nothing_extra_when_the_drop_is_small(tmp_path):
    repo = _drop_repo(tmp_path, count=3)
    result = backend.preview(_args(repo, codebase_budget=650_000))
    assert result["dropped"] == []
    assert not any("--exclude" in n for n in result["notes"])


def test_preview_does_not_advise_on_a_drop_the_sample_cap_made(tmp_path):
    """The per-layer sample is not a budget: no pattern frees room for a file
    the cap kept out, so a note offering one would promise nothing."""
    # Enough over the sample cap that the drop would clear both significance
    # gates if it were counted, so the test fails if the note is sized from
    # dropped_files instead of the budget's own cuts.
    (tmp_path / "app" / "views").mkdir(parents=True)
    for i in range(50):
        (tmp_path / "app" / "views" / f"v{i:02d}.py").write_text(f"def v{i}(): pass\n",
                                                                 encoding="utf-8")
    result = backend.preview(_args(str(tmp_path), codebase_budget=650_000))
    dropped, included = result["dropped"], result["included"]
    assert significant_drop(len(dropped), len(included) + len(dropped)), \
        "the sample cap did not drop a significant share; this tests nothing"
    assert not any("--exclude" in n for n in result["notes"])


def test_preview_will_not_name_a_pattern_that_covers_the_cut_files_too(tmp_path):
    """coderay-46b.13. A repo with one source tree is the ordinary case, not a
    corner: the only group large enough to name is where the cut files live,
    so excluding it takes them out of the bundle instead of making room for
    them. Verified on a real run: following the old advice emptied the bundle
    and the next run aborted."""
    (tmp_path / "app" / "routes").mkdir(parents=True)
    for i in range(40):
        (tmp_path / "app" / "routes" / f"r{i:02d}.py").write_text("x = 1\n" * 200,
                                                                  encoding="utf-8")
    result = backend.preview(_args(str(tmp_path), codebase_budget=6_000))

    assert len(result["dropped"]) >= 25, "the budget kept too much; this tests nothing"
    assert not any("--exclude" in n for n in result["notes"]), result["notes"]
    assert any("also hold the dropped files" in n for n in result["notes"]), result["notes"]


def test_preview_stays_silent_on_a_real_but_small_budget_cut(tmp_path):
    """The threshold is the whole reason this advice is not noise on every
    run. A repo where the budget genuinely cut files, but under the 25-file
    floor, must get no note -- distinct from a repo that dropped nothing,
    which would pass even if the gate were replaced by a bare truth test."""
    (tmp_path / "app" / "routes").mkdir(parents=True)
    for i in range(60):
        (tmp_path / "app" / "routes" / f"r{i:02d}.py").write_text("x = 1\n" * 30,
                                                                  encoding="utf-8")
    result = backend.preview(_args(str(tmp_path), codebase_budget=12_000))
    cut = [f for f in result["dropped"] if f not in result["included"]]
    assert 0 < len(cut) < 25, f"wanted a small real cut, got {len(cut)}"
    assert not any("--exclude" in n or "also hold" in n for n in result["notes"]), result["notes"]


# ---- coderay-46b.5: the preview names a pattern that matched nothing

def test_preview_names_a_pattern_that_matched_nothing(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "routes.py").write_text("# route\nx = 1\n")
    notes = backend.preview(_args(str(tmp_path), 650_000,
                                  include=["app/**", "pkg/**"]))["notes"]
    assert any("--include 'pkg/**' matched no file" in n for n in notes)


# ---- coderay-ful.6: --propose-patterns when no file matches a layer

def _model(monkeypatch, yaml_body=None):
    import crawl.core.llm as llm
    calls = []

    def fake(prompt):
        calls.append(prompt)
        if yaml_body is None:
            raise AssertionError("the model was called")
        return f"```yaml\n{yaml_body}\n```"
    monkeypatch.setattr(llm, "call_llm", fake)
    return calls


def _unconventional(tmp_path):
    """A backend whose file names no layer rule recognizes."""
    for rel, text in {"svc/entry/http_table.py": "ROUTES = [('/pay', pay)]\n",
                      "svc/entry/users_ep.py": "def pay(req): ...\n",
                      "svc/logic/billing_rules.py": "def charge(): ...\n",
                      "svc/persist/ledger_sql.py": "INSERT = 'insert into ledger'\n",
                      "svc/util/strings.py": "def slug(s): ...\n"}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    return str(tmp_path)


LAYERED = ('patterns:\n  route: ["svc/entry/http_table.py"]\n  handler: ["svc/entry/*.py"]\n'
           '  service: ["svc/logic/*.py"]\n  database: ["svc/persist/*.py"]')


def test_proposed_patterns_sort_an_unconventional_backend_into_layers(tmp_path, monkeypatch):
    from crawl.analyses.backend.nodes import BuildBundle
    calls = _model(monkeypatch, LAYERED)
    shared = {"repo_path": _unconventional(tmp_path), "propose_patterns": True}
    BuildBundle().run(shared)
    assert len(calls) == 1 and "route" in calls[0] and "database" in calls[0]
    assert shared["layer_counts"] == {"route": 1, "handler": 1, "service": 1, "database": 1}
    assert "===== LAYER ROUTE: svc/entry/http_table.py" in shared["codebase"]
    assert "svc/util/strings.py" not in shared["codebase"]
    assert "model-proposed patterns" in shared["codebase"].split("\n", 1)[0]
    assert "`svc/logic/*.py`" in shared["proposed_patterns"]
    assert "model-proposed patterns" in backend.THEME.footer(shared)
    assert "model-proposed patterns" in backend.THEME.md_preamble(shared)
    assert backend.sent(shared)["paths_listed"] == shared["pattern_paths_sent"]


def test_include_and_exclude_still_narrow_the_proposed_files(tmp_path, monkeypatch):
    from crawl.analyses.backend.nodes import BuildBundle
    _model(monkeypatch, LAYERED)
    shared = {"repo_path": _unconventional(tmp_path), "propose_patterns": True,
              "include": [], "exclude": ["svc/persist/**"]}
    BuildBundle().run(shared)
    assert "database" not in shared["layer_counts"]
    assert "ledger_sql" not in shared["codebase"]


def test_without_the_flag_an_unconventional_backend_stops_free_and_names_it(tmp_path, monkeypatch):
    from crawl.analyses.backend.nodes import BuildBundle
    _model(monkeypatch)
    with pytest.raises(SystemExit, match="--propose-patterns"):
        BuildBundle().run({"repo_path": _unconventional(tmp_path)})


def test_the_flag_asks_nothing_when_a_layer_matched(tmp_path, monkeypatch):
    from crawl.analyses.backend.nodes import BuildBundle
    (tmp_path / "app").mkdir()
    (tmp_path / "app/urls.py").write_text("urlpatterns = []\n", encoding="utf-8")
    _model(monkeypatch)
    shared = {"repo_path": str(tmp_path), "propose_patterns": True}
    BuildBundle().run(shared)
    assert "proposed_patterns" not in shared


def test_layer_patterns_that_find_nothing_stop_the_run_and_are_named(tmp_path, monkeypatch):
    from crawl.analyses.backend.nodes import BuildBundle
    _model(monkeypatch, 'patterns:\n  route: ["api/**"]')
    with pytest.raises(SystemExit) as stop:
        BuildBundle().run({"repo_path": _unconventional(tmp_path), "propose_patterns": True})
    assert "`api/**`" in str(stop.value)


def test_the_preview_and_the_estimate_account_for_the_pattern_call(tmp_path):
    from crawl.core import patterns
    args = argparse.Namespace(**vars(_args(_unconventional(tmp_path), 650_000)), propose_patterns=True)
    crawled = backend.crawl(args)
    notes = " ".join(backend.preview(args, crawled)["notes"])
    assert "--propose-patterns" in notes and "file patterns" in notes
    plan = backend.prompt_plan(args, crawled)
    assert plan[0].template == patterns.TEMPLATE
    pipeline = next(p for p in plan if p.template == "pipeline.md")
    assert pipeline.body_chars == 650_000 and patterns.CEILING_NOTE in pipeline.note


def test_without_the_flag_the_preview_abort_names_it_and_no_pattern_call_is_priced(tmp_path):
    from crawl.core import patterns
    args = _args(_unconventional(tmp_path), 650_000)
    crawled = backend.crawl(args)
    assert "--propose-patterns" in " ".join(backend.preview(args, crawled)["notes"])
    assert all(p.template != patterns.TEMPLATE for p in backend.prompt_plan(args, crawled))


def test_test_files_stay_out_of_a_bundle_built_from_proposed_patterns(tmp_path, monkeypatch):
    """classify() was the only thing keeping tests out, and the proposal
    replaces it (PR review)."""
    from crawl.analyses.backend.nodes import BuildBundle
    repo = _unconventional(tmp_path)
    (tmp_path / "svc/entry/users_ep_test.py").write_text("def test_pay(): ...\n", encoding="utf-8")
    _model(monkeypatch, 'patterns:\n  handler: ["svc/entry/*.py"]')
    shared = {"repo_path": repo, "propose_patterns": True}
    BuildBundle().run(shared)
    assert "users_ep_test" not in shared["codebase"]


def test_the_pattern_prompt_leaves_out_what_exclude_left_out(tmp_path, monkeypatch):
    from crawl.analyses.backend.nodes import BuildBundle
    repo = _unconventional(tmp_path)
    calls = _model(monkeypatch, LAYERED)
    BuildBundle().run({"repo_path": repo, "propose_patterns": True, "exclude": ["svc/persist/**"]})
    assert "ledger_sql" not in calls[0]
    args = argparse.Namespace(**vars(_args(repo, 650_000, exclude=["svc/persist/**"])),
                              propose_patterns=True)
    _bundle, stats = backend.crawl(args)
    assert "svc/persist/ledger_sql.py" not in stats["pattern_paths"]


def test_a_failed_pattern_call_still_records_the_paths_it_sent(tmp_path, monkeypatch):
    from crawl.analyses.backend.nodes import BuildBundle
    import crawl.core.llm as llm
    monkeypatch.setattr(llm, "call_llm", lambda p: "not yaml at all")
    shared = {"repo_path": _unconventional(tmp_path), "propose_patterns": True}
    with pytest.raises(AssertionError):
        BuildBundle().run(shared)
    assert "svc/entry/http_table.py" in backend.sent(shared)["paths_listed"]
