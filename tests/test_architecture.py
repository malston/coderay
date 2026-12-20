import argparse
import os

import pytest

from crawl.analyses import ANALYSES, architecture
from budget_cli import BAD_BUDGET_VALUES, assert_rejects_bad_budget, assert_rejects_bad_budget_env, parse_with_budget


def test_architecture_is_registered():
    assert ANALYSES["architecture"] is architecture
    assert architecture.NAME == "architecture"


def test_architecture_satisfies_the_analysis_interface():
    for attr in ("NAME", "build_flow", "add_arguments", "init_shared", "run"):
        assert hasattr(architecture, attr), attr


def test_architecture_declares_the_card_family_contract():
    assert len(architecture.SECTIONS) == 3
    assert [s.key for s in architecture.SECTIONS] == [
        "inventory_md", "techstack_md", "trace_md"]
    assert [s.number for s in architecture.SECTIONS] == ["01", "02", "03"]
    assert [s.width for s in architecture.SECTIONS] == [380, 420, 460]
    assert architecture.THEME.title_suffix == "architecture"


def test_architecture_raises_more_output_tokens():
    assert architecture.ENV_DEFAULTS == {"LLM_MAX_OUTPUT_TOKENS": "32768"}


def test_add_arguments_adds_only_codebase_budget():
    parser = argparse.ArgumentParser()
    parser.add_argument("repo_path")
    parser.add_argument("--out", default=None)
    before = {a.dest for a in parser._actions}
    architecture.add_arguments(parser)
    assert {a.dest for a in parser._actions} - before == {"codebase_budget"}


def test_init_shared_carries_the_repo_path_and_budget():
    args = argparse.Namespace(repo_path="/tmp/toy_repo", out=None, codebase_budget=500_000)
    shared = architecture.init_shared(args)
    redactions = shared.pop("redactions")
    assert shared == {"repo_path": "/tmp/toy_repo", "codebase_budget": 500_000}
    assert redactions.total() == 0


# coderay-mlb: the codebase budget is settable from the command line and the
# environment, like tour's.
def _parse(argv, monkeypatch, env=None):
    return parse_with_budget(architecture.add_arguments, "crawl architecture", argv, monkeypatch, env)


def test_codebase_budget_defaults_to_the_architecture_constant(monkeypatch):
    from crawl.analyses.architecture.arch_crawl import DEFAULT_MAX_CHARS
    args = _parse([], monkeypatch)
    assert args.codebase_budget == DEFAULT_MAX_CHARS
    assert architecture.init_shared(args)["codebase_budget"] == DEFAULT_MAX_CHARS


@pytest.mark.parametrize("bad", BAD_BUDGET_VALUES)
def test_codebase_budget_rejects_a_bad_value_at_parse_time(monkeypatch, capsys, bad):
    assert_rejects_bad_budget(architecture.add_arguments, "crawl architecture", monkeypatch, capsys, bad)


def test_codebase_budget_rejects_a_bad_env_value_at_parse_time(monkeypatch, capsys):
    assert_rejects_bad_budget_env(architecture.add_arguments, "crawl architecture", monkeypatch, capsys)


def test_build_bundle_prep_reads_the_budget_from_shared():
    from crawl.analyses.architecture.arch_crawl import DEFAULT_MAX_CHARS
    from crawl.analyses.architecture.nodes import BuildBundle
    node = BuildBundle()
    assert node.prep({"repo_path": "/tmp/x", "codebase_budget": 4242}) == ("/tmp/x", 4242)
    assert node.prep({"repo_path": "/tmp/x"}) == ("/tmp/x", DEFAULT_MAX_CHARS)


def test_build_bundle_exec_hands_the_budget_to_build_bundle(monkeypatch):
    import crawl.analyses.architecture.nodes as architecture_nodes
    from crawl.analyses.architecture.nodes import BuildBundle
    seen = {}

    def fake_build_bundle(repo, max_chars):
        seen["repo"], seen["max_chars"] = repo, max_chars
        return "bundle", {}

    monkeypatch.setattr(architecture_nodes.ac, "build_bundle", fake_build_bundle)
    BuildBundle().exec(("/tmp/x", 4242))
    assert seen == {"repo": "/tmp/x", "max_chars": 4242}


def test_build_flow_starts_at_build_bundle():
    from crawl.analyses.architecture.nodes import BuildBundle
    assert isinstance(architecture.build_flow().start_node, BuildBundle)


def test_run_rejects_a_path_that_is_not_a_directory(tmp_path):
    f = tmp_path / "a-file"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit, match="is not a directory"):
        architecture.run(argparse.Namespace(repo_path=str(f), out=None))


def test_overview_spec_names_the_three_sections_and_counts_the_nodes():
    spec = architecture.overview_spec({
        "repo_path": "/tmp/toy_repo",
        "shape_verdict": "A gateway in front of four services.",
        "inventory_md": "### 1 · Gateway\nbody\n\n### 2 · Auth\nbody\n",
    })
    assert spec["name"] == "toy_repo"
    assert [t for t, _ in spec["sections"]] == ["The inventory", "Tech stack", "The trace"]
    assert "2 nodes on the map" in spec["facts"]
    assert "A gateway in front of four services." in spec["facts"]


def test_overview_spec_counts_only_headers_that_start_a_line():
    """A `###` in the middle of a line is not a node card.

    The regex anchors to the start of a line and knows nothing about fences, so
    a `### foo` at the start of a line inside a fenced block IS counted. The
    distinguishing input is the mid-line `###` below: drop the anchor and the
    count reads three nodes here, not two.
    """
    spec = architecture.overview_spec({
        "repo_path": "/tmp/toy_repo",
        "inventory_md": ("### 1 · Gateway\nbody\n\n"
                         "```\ncomment ### not a header\n```\n\n"
                         "### 2 · Auth\nbody\n"),
    })
    assert "2 nodes on the map" in spec["facts"]


def test_overview_spec_name_matches_the_name_the_page_is_rendered_with(tmp_path, monkeypatch):
    """The overview prompt and the page title must name the same repo.

    run_analysis hands the renderer repo_name_of(args.repo_path) as the page
    title. "." is the case that exposes a divergence from a naive basename.
    """
    from crawl.core.runner import repo_name_of

    repo = tmp_path / "toy_repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    spec = architecture.overview_spec({"repo_path": ".", "inventory_md": ""})
    assert spec["name"] == repo_name_of(".") == "toy_repo"
    assert spec["name"] != os.path.basename(".")


def test_the_hero_diagram_is_escaped_before_it_reaches_the_page():
    """The diagram is LLM-authored from repo content, so it is untrusted."""
    html = architecture._hero_prefix({"arch_diagram": "graph LR;\n</pre><script>alert(1)</script>"})
    assert "</pre><script>" not in html
    assert "&lt;/pre&gt;&lt;script&gt;" in html


def test_the_hero_diagram_block_is_omitted_when_no_graph_was_parsed():
    assert architecture._hero_prefix({"arch_diagram": ""}) == ""
    assert architecture._hero_prefix({}) == ""


def test_the_subtitle_falls_back_from_the_welcome_to_the_verdict_to_a_default():
    assert architecture._subtitle(
        {"overview": {"welcome": "NATS runs four services."},
         "shape_verdict": "unused"}) == "NATS runs four services."
    assert architecture._subtitle(
        {"shape_verdict": "A gateway in front of four services."}
    ) == "A gateway in front of four services."
    assert architecture._subtitle({}) == "A multi-service architecture, read three ways."


def test_the_footer_reports_the_crawl_stats():
    footer = architecture._footer({"arch_stats": {"config_files": 9, "deps": 42,
                                                  "integrations": 6}})
    assert "9 config files" in footer
    assert "42 dependencies" in footer
    assert "6 integrations" in footer


def test_the_footer_says_when_sdk_import_evidence_was_unavailable():
    """coderay-q2r.15: a report built on configuration alone must say so."""
    stats = {"config_files": 9, "deps": 42, "integrations": 6, "sdk_lines": 0,
             "sdk_unavailable": "not a git repository"}
    footer = architecture._footer({"arch_stats": stats})
    assert "SDK import evidence unavailable (not a git repository)" in footer
    assert "unavailable" not in architecture._footer({"arch_stats": {**stats, "sdk_unavailable": None}})


def test_the_footer_says_when_config_files_were_found_but_not_included():
    """coderay-5wu.6. config_files_found already carries the discrepancy in
    stats, but neither the footer nor the console line showed it."""
    stats = {"config_files": 1, "config_files_found": 3, "deps": 0, "integrations": 0}
    footer = architecture._footer({"arch_stats": stats})
    assert "2 more config files" in footer and "did not reach the bundle" in footer
    quiet_footer = architecture._footer({"arch_stats": {**stats, "config_files_found": 1}})
    assert "did not reach the bundle" not in quiet_footer


def _problems(**by_kind):
    """A manifest_problems dict with only the given kind(s) populated, e.g.
    _problems(package={"malformed": 2}) -- every other kind and field
    defaults to 0."""
    zero = {"unreadable": 0, "malformed": 0, "truncated": 0}
    problems = {kind: dict(zero) for kind in ("package", "go_mod", "pyproject", "requirements")}
    for kind, counts in by_kind.items():
        problems[kind].update(counts)
    return problems


def test_the_footer_says_when_a_package_json_was_malformed():
    stats = {"config_files": 1, "config_files_found": 1, "deps": 0, "integrations": 0,
             "manifest_problems": _problems(package={"malformed": 2})}
    footer = architecture._footer({"arch_stats": stats})
    assert "2 package.json files could not be parsed as JSON" in footer
    quiet_footer = architecture._footer({"arch_stats": {**stats, "manifest_problems": _problems()}})
    assert "could not be parsed" not in quiet_footer


def test_the_footer_says_when_a_package_json_was_unreadable():
    """coderay-5wu.6 review. config_files_found never covers package.json, so
    a refused/unreadable manifest needs its own note or it has zero
    visibility anywhere."""
    stats = {"config_files": 1, "config_files_found": 1, "deps": 0, "integrations": 0,
             "manifest_problems": _problems(package={"unreadable": 1})}
    footer = architecture._footer({"arch_stats": stats})
    assert "1 package.json file was unreadable or refused" in footer
    quiet_footer = architecture._footer({"arch_stats": {**stats, "manifest_problems": _problems()}})
    assert "unreadable or refused" not in quiet_footer


def test_the_footer_says_when_a_package_json_was_truncated(tmp_path):
    """coderay-6ts.12. A truncated manifest had zero visibility in stats or
    the footer; give it the same signal every other manifest problem gets."""
    stats = {"config_files": 1, "config_files_found": 1, "deps": 0, "integrations": 0,
             "manifest_problems": _problems(package={"truncated": 1})}
    footer = architecture._footer({"arch_stats": stats})
    assert "1 package.json file was truncated by the read limit" in footer
    quiet_footer = architecture._footer({"arch_stats": {**stats, "manifest_problems": _problems()}})
    assert "truncated by the read limit" not in quiet_footer


def test_the_footer_names_the_specific_kind_of_manifest_that_was_truncated(tmp_path):
    """coderay-6ts.13. go.mod, pyproject.toml and requirements.txt each get
    named specifically -- none of them collapse into an anonymous "other
    manifest" bucket the way they used to."""
    stats = {"config_files": 1, "config_files_found": 1, "deps": 0, "integrations": 0,
             "manifest_problems": _problems(go_mod={"truncated": 1})}
    footer = architecture._footer({"arch_stats": stats})
    assert "1 go.mod file was truncated by the read limit" in footer
    quiet_footer = architecture._footer({"arch_stats": {**stats, "manifest_problems": _problems()}})
    assert "truncated by the read limit" not in quiet_footer


def test_the_footer_names_the_specific_kind_of_manifest_that_was_malformed():
    """Only package.json and pyproject.toml can ever be malformed (go.mod and
    requirements.txt are regex-based and never raise), and each gets its own
    format named -- "as JSON" vs "as TOML" -- not a generic "could not be
    parsed"."""
    stats = {"config_files": 1, "config_files_found": 1, "deps": 0, "integrations": 0,
             "manifest_problems": _problems(pyproject={"malformed": 2})}
    footer = architecture._footer({"arch_stats": stats})
    assert "2 pyproject.toml files could not be parsed as TOML" in footer
    quiet_footer = architecture._footer({"arch_stats": {**stats, "manifest_problems": _problems()}})
    assert "could not be parsed" not in quiet_footer


def test_the_footer_names_the_specific_kind_of_manifest_that_was_unreadable():
    stats = {"config_files": 1, "config_files_found": 1, "deps": 0, "integrations": 0,
             "manifest_problems": _problems(requirements={"unreadable": 1})}
    footer = architecture._footer({"arch_stats": stats})
    assert "1 requirements.txt file was unreadable or refused" in footer
    quiet_footer = architecture._footer({"arch_stats": {**stats, "manifest_problems": _problems()}})
    assert "unreadable or refused" not in quiet_footer


def test_the_footer_names_every_kind_with_a_problem_when_more_than_one_has_one():
    stats = {"config_files": 1, "config_files_found": 1, "deps": 0, "integrations": 0,
             "manifest_problems": _problems(package={"unreadable": 1}, go_mod={"truncated": 1})}
    footer = architecture._footer({"arch_stats": stats})
    assert "1 package.json file was unreadable or refused" in footer
    assert "1 go.mod file was truncated by the read limit" in footer


def test_the_footer_says_when_an_env_file_was_unreadable():
    stats = {"config_files": 1, "config_files_found": 1, "deps": 0, "integrations": 0,
             "env_files_unreadable": 2}
    footer = architecture._footer({"arch_stats": stats})
    assert "2 env files were unreadable or refused" in footer
    quiet_footer = architecture._footer({"arch_stats": {**stats, "env_files_unreadable": 0}})
    assert "unreadable or refused" not in quiet_footer


def test_the_footer_says_when_an_env_file_was_truncated():
    stats = {"config_files": 1, "config_files_found": 1, "deps": 0, "integrations": 0,
             "env_files_truncated": 1}
    footer = architecture._footer({"arch_stats": stats})
    assert "1 env file was truncated by the read limit; only what fit was parsed" in footer
    quiet_footer = architecture._footer({"arch_stats": {**stats, "env_files_truncated": 0}})
    assert "truncated by the read limit" not in quiet_footer


def test_the_footer_says_when_a_config_file_was_truncated():
    stats = {"config_files": 1, "config_files_found": 1, "deps": 0, "integrations": 0,
             "config_files_truncated": 1}
    footer = architecture._footer({"arch_stats": stats})
    assert "1 config file was truncated by the read limit; only what fit was parsed" in footer
    quiet_footer = architecture._footer({"arch_stats": {**stats, "config_files_truncated": 0}})
    assert "truncated by the read limit" not in quiet_footer


def test_the_footer_says_when_sdk_import_evidence_was_capped():
    """coderay-5wu.7. sdk_lines == the cap reads as a precise count with
    nothing telling the reader the list was cut."""
    stats = {"config_files": 9, "deps": 42, "integrations": 6, "sdk_lines": 400,
             "sdk_capped": True}
    footer = architecture._footer({"arch_stats": stats})
    assert "capped" in footer
    assert "capped" not in architecture._footer({"arch_stats": {**stats, "sdk_capped": False}})




def test_the_footer_escapes_the_unavailable_note():
    """Defense in depth: the crawler never passes git text through, and the
    footer escapes what it is handed anyway, since it lands in HTML."""
    footer = architecture._footer({"arch_stats": {"sdk_unavailable": "<script>x</script>"}})
    assert "<script>" not in footer and "&lt;script&gt;" in footer


def test_the_footer_says_which_iac_formats_were_found():
    """coderay-q2r.10. The footer names the formats so a reader can tell a
    CDK repo the crawl mapped from one it saw nothing of."""
    footer = architecture._footer({"arch_stats": {
        "config_files": 4, "deps": 0, "integrations": 0,
        "iac_frameworks": ["AWS CDK"]}})
    assert "Infrastructure-as-code found: AWS CDK." in footer


def test_the_footer_says_when_no_iac_was_found_and_what_it_looked_for():
    footer = architecture._footer({"arch_stats": {
        "config_files": 1, "deps": 0, "integrations": 0, "iac_frameworks": []}})
    assert "No infrastructure-as-code was found (looked for " in footer
    assert "AWS CDK" in footer and "CloudFormation" in footer


def test_the_footer_says_when_declared_iac_did_not_reach_the_bundle():
    """PR #188 review. A marker the crawl could not read still proves its
    framework is there, so reporting only what the model received would turn a
    read failure into a clean 'no IaC found'."""
    footer = architecture._footer({"arch_stats": {
        "config_files": 1, "deps": 0, "integrations": 0,
        "iac_frameworks": [], "iac_declared": ["AWS CDK"]}})
    assert "Infrastructure-as-code is present (AWS CDK) but none of it reached the bundle." in footer


def test_the_footer_says_when_template_candidates_were_unreadable():
    footer = architecture._footer({"arch_stats": {
        "config_files": 1, "deps": 0, "integrations": 0,
        "iac_frameworks": [], "iac_declared": [], "iac_candidates_unreadable": 2}})
    assert "No infrastructure-as-code was found" in footer
    assert "2 template candidates could not be read, so this is not a complete picture." in footer


def test_the_footer_says_when_the_program_cap_was_reached():
    footer = architecture._footer({"arch_stats": {
        "config_files": 40, "deps": 0, "integrations": 0,
        "iac_frameworks": ["AWS CDK"], "iac_declared": ["AWS CDK"], "iac_capped": True}})
    assert "program files was reached" in footer


def test_the_footer_says_how_many_config_files_the_budget_cut():
    """coderay-2o3.3: interfaces' footer already says 'of N found'; the
    architecture footer claimed every config file it found."""
    stats = {"config_files": 6, "config_files_found": 40, "config_files_cut": 30,
             "deps": 0, "integrations": 0, "truncated": True}
    footer = architecture._footer({"arch_stats": stats})
    assert "Overlaid from 6 config files of 40 found" in footer
    assert "30 more config files were cut by the codebase budget" in footer
    assert "4 more config files were found but did not reach the bundle (empty)" in footer
    assert "incomplete" in footer


def test_the_footer_says_nothing_extra_when_every_config_file_reached_the_model():
    footer = architecture._footer({"arch_stats": {"config_files": 3, "config_files_found": 3,
                                                  "deps": 0, "integrations": 0}})
    assert "Overlaid from 3 config files," in footer
    assert "cut by the codebase budget" not in footer and "incomplete" not in footer
