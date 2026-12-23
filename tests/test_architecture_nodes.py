import os

import pytest

from crawl.analyses.architecture import nodes as n

CARDS = "### 1 · Gateway\nThe front door.\n\n### 2 · Auth\nAuth0.\n"


def _repo(tmp_path, files):
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return str(tmp_path)


def test_build_bundle_populates_the_codebase_and_the_stats(tmp_path):
    repo = _repo(tmp_path, {"docker-compose.yml": "services:\n  api:\n    image: api\n"})
    shared = {"repo_path": repo}
    n.BuildBundle().run(shared)
    assert "image: api" in shared["codebase"]
    assert shared["arch_stats"]["config_files"] == 1


def test_build_bundle_prints_why_sdk_imports_were_unavailable(tmp_path, capsys):
    """coderay-q2r.15: the run's own stats line names the missing evidence."""
    repo = _repo(tmp_path, {"docker-compose.yml": "services:\n  api:\n    image: api\n"})
    n.BuildBundle().run({"repo_path": repo})
    assert "SDK imports unavailable: not a git repository" in capsys.readouterr().out


def test_build_bundle_prints_when_config_files_were_found_but_not_included(tmp_path, capsys):
    """coderay-5wu.6. config_files_found was computed but never shown anywhere
    a human reads."""
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n",
                            "docker-compose.override.yml": ""})
    n.BuildBundle().run({"repo_path": repo})
    assert "more config files found but not in the bundle" in capsys.readouterr().out


def test_build_bundle_prints_when_a_package_json_was_malformed(tmp_path, capsys):
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n", "package.json": "{not json"})
    n.BuildBundle().run({"repo_path": repo})
    assert "package.json file could not be parsed as JSON" in capsys.readouterr().out


def test_build_bundle_prints_when_a_package_json_was_unreadable(tmp_path, capsys):
    outside = tmp_path / "outside.json"
    outside.write_text('{"dependencies": {"left-out": "^1"}}', encoding="utf-8")
    repo = _repo(tmp_path / "repo", {"docker-compose.yml": "services: {}\n"})
    os.symlink(outside, os.path.join(repo, "package.json"))
    n.BuildBundle().run({"repo_path": repo})
    assert "package.json file was unreadable or refused" in capsys.readouterr().out


def test_build_bundle_prints_when_a_package_json_was_truncated(tmp_path, capsys):
    """coderay-6ts.12. Give the truncated case the same console signal every
    other manifest problem gets. This package.json's cut fragment fails to
    parse (found=None), so the note is the "no dependencies were parsed"
    wording, not "only what fit was parsed" (coderay-ziw.6)."""
    import json
    huge_deps = {f"pkg-{i}": "^1.0.0" for i in range(20_000)}
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n",
                            "package.json": json.dumps({"dependencies": huge_deps})})
    n.BuildBundle().run({"repo_path": repo})
    # coderay-6ts.12 review. Must match the footer's wording exactly (the
    # earlier _count_note fix, coderay-6ts.14, exists specifically to stop
    # these two surfaces drifting apart).
    assert ("package.json file was truncated by the read limit; the cut text "
            "could not be parsed as JSON, so no dependencies were parsed") \
        in capsys.readouterr().out


def test_build_bundle_prints_when_a_pyproject_toml_was_malformed(tmp_path, capsys):
    """coderay-6ts.13. Named specifically as pyproject.toml, not a generic
    "other manifest"."""
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n", "pyproject.toml": "not [ valid toml"})
    n.BuildBundle().run({"repo_path": repo})
    assert "pyproject.toml file could not be parsed as TOML" in capsys.readouterr().out


def test_build_bundle_prints_when_a_go_mod_was_unreadable(tmp_path, capsys):
    """coderay-6ts.13. Named specifically as go.mod, not a generic "other
    manifest"."""
    outside = tmp_path / "outside.mod"
    outside.write_text("module example.com/app\n\nrequire github.com/x/y v1.0.0\n", encoding="utf-8")
    repo = _repo(tmp_path / "repo", {"docker-compose.yml": "services: {}\n"})
    os.symlink(outside, os.path.join(repo, "go.mod"))
    n.BuildBundle().run({"repo_path": repo})
    assert "go.mod file was unreadable or refused" in capsys.readouterr().out


def test_build_bundle_prints_when_an_env_file_was_unreadable(tmp_path, capsys):
    outside = tmp_path / "outside.env"
    outside.write_text("STRIPE_SECRET_KEY=sk_live_x\n", encoding="utf-8")
    repo = _repo(tmp_path / "repo", {"docker-compose.yml": "services: {}\n"})
    os.symlink(outside, os.path.join(repo, ".env"))
    n.BuildBundle().run({"repo_path": repo})
    assert "env file was unreadable or refused" in capsys.readouterr().out


def test_build_bundle_prints_when_a_config_file_was_unreadable(tmp_path, capsys):
    """coderay-6ts.16 review. Every sibling counter (package.json, other
    manifests, env files) gets a console segment; config_files_unreadable
    was missing one. A legitimate k8s manifest keeps the bundle non-empty
    (an empty bundle raises SystemExit before this print statement runs),
    alongside the refused compose file that trips the new counter."""
    repo = _repo(tmp_path / "repo", {"deploy/k8s/api.yaml": "kind: Deployment\n",
                                     "id_rsa": "BEGIN-HUNTER2-PRIVATE-KEY\n"})
    os.symlink(os.path.join(repo, "id_rsa"), os.path.join(repo, "docker-compose.yml"))
    n.BuildBundle().run({"repo_path": repo})
    assert "config file was unreadable or refused" in capsys.readouterr().out


def test_build_bundle_omits_the_capped_note_when_the_budget_slice_cut_every_sdk_line(tmp_path, monkeypatch, capsys):
    """coderay-6ts.8. git-grep hitting its own cap and the bundle budget then
    cutting every survivor before the model saw it are both individually
    true, but "0 SDK imports (capped, more exist)" reads as a contradiction."""
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n"})
    monkeypatch.setattr(n.ac, "_sdk_grep", lambda repo, max_lines=n.ac.SDK_GREP_MAX_LINES:
                         ("a.ts:1: stripe\nb.ts:2: stripe", None, True))
    full_bundle, full_stats = n.ac.build_bundle(repo)
    assert full_stats["sdk_capped"] is True
    cutoff = full_bundle.index("a.ts:1: stripe")
    n.BuildBundle().run({"repo_path": repo, "codebase_budget": cutoff})
    out = capsys.readouterr().out
    assert "0 SDK imports" in out
    assert "capped" not in out


def test_build_bundle_prints_when_sdk_imports_were_capped(tmp_path, capsys, monkeypatch):
    """coderay-5wu.7. The console line reports an exact count with no sign
    the git-grep line cap actually cut real evidence."""
    from crawl.analyses.architecture import arch_crawl as ac
    repo = _repo(tmp_path, {"docker-compose.yml": "services:\n  api:\n    image: api\n"})
    monkeypatch.setattr(ac, "_sdk_grep", lambda repo, max_lines=ac.SDK_GREP_MAX_LINES:
                         ("a.ts:1: stripe", None, True))
    n.BuildBundle().run({"repo_path": repo})
    assert "capped" in capsys.readouterr().out


def test_build_bundle_refuses_a_repo_with_no_architecture_sources(tmp_path):
    """arch_crawl prepends no header, so an ordinary single-binary repo really
    does produce an empty bundle and the assertion stops the run before it
    spends three LLM calls on nothing.

    Backend's guard was dead for the opposite reason until coderay-q2r.8 was
    fixed upstream and re-ported; both are live now, and
    test_backend_nodes.py holds the other half of the pair.
    """
    repo = _repo(tmp_path, {"README.md": "# a single-binary tool\n"})
    with pytest.raises(SystemExit, match="No architecture sources found"):
        n.BuildBundle().run({"repo_path": repo})


def test_the_no_sources_guard_names_missing_sdk_evidence_too(tmp_path):
    """coderay-q2r.15. A code-only repo with SDK imports runs as a checkout
    (the bundle is the SDK section) and fails as a tarball; the guard must say
    the import evidence was unavailable, not only list four config sources
    that were never the problem."""
    repo = _repo(tmp_path, {"src/pay.ts": "import Stripe from 'stripe';\n"})
    with pytest.raises(SystemExit, match="SDK import evidence was also unavailable: not a git repository"):
        n.BuildBundle().run({"repo_path": repo})


def test_inventory_stores_the_markdown_the_diagram_and_the_verdict(monkeypatch):
    reply = ("**Shape verdict:** A gateway in front of four services.\n\n"
             "```mermaid\ngraph LR;\ngateway-->auth;\n```\n\n" + CARDS)
    monkeypatch.setattr("crawl.core.llm.call_llm", lambda prompt: reply)
    shared = {"codebase": "x"}
    n.Inventory().run(shared)
    assert shared["inventory_md"].startswith("**Shape verdict:**")
    assert shared["arch_diagram"] == "graph LR;\ngateway-->auth;"
    assert shared["shape_verdict"] == "A gateway in front of four services."


def test_inventory_takes_the_verdict_line_and_not_another_bold_run(monkeypatch):
    """The reply is full of bold text; only the labeled line is the verdict.

    The decoy comes first, so a naive "first **...**" read picks it up.
    """
    reply = ("**Note:** read the bands first.\n\n"
             "**Shape verdict:** A monolith with one worker.\n\n" + CARDS)
    monkeypatch.setattr("crawl.core.llm.call_llm", lambda prompt: reply)
    shared = {"codebase": "x"}
    n.Inventory().run(shared)
    assert shared["shape_verdict"] == "A monolith with one worker."


def test_inventory_leaves_the_verdict_and_diagram_empty_when_the_reply_has_neither(monkeypatch):
    monkeypatch.setattr("crawl.core.llm.call_llm", lambda prompt: CARDS)
    shared = {"codebase": "x"}
    n.Inventory().run(shared)
    assert shared["shape_verdict"] == ""
    assert shared["arch_diagram"] == ""


@pytest.mark.parametrize("node_cls,key", [
    (n.Inventory, "inventory_md"),
    (n.TechStack, "techstack_md"),
    (n.TraceRequest, "trace_md"),
])
def test_every_llm_node_retries_a_reply_with_no_cards(monkeypatch, node_cls, key):
    calls = []

    def reply(prompt):
        calls.append(prompt)
        return "prose, no cards" if len(calls) < 3 else CARDS

    monkeypatch.setattr("crawl.core.llm.call_llm", reply)
    node = node_cls()
    node.wait = 0
    shared = {"codebase": "x", "inventory_md": CARDS}
    node.run(shared)
    assert len(calls) == 3
    assert shared[key] == CARDS.strip()


@pytest.mark.parametrize("node_cls,key", [
    (n.TechStack, "techstack_md"),
    (n.TraceRequest, "trace_md"),
])
def test_the_later_passes_are_given_the_inventory_so_all_three_name_the_same_nodes(
        monkeypatch, node_cls, key):
    prompts = []
    monkeypatch.setattr("crawl.core.llm.call_llm", lambda p: prompts.append(p) or CARDS)
    inventory = "### 1 · Gateway\nThe front door.\n"
    node_cls().run({"codebase": "COMPOSE-BUNDLE", "inventory_md": inventory})
    assert inventory in prompts[0]
    assert "COMPOSE-BUNDLE" in prompts[0]


@pytest.mark.parametrize("name", ["inventory.md", "tech-stack.md", "trace-request.md"])
def test_every_prompt_loads_and_leaves_the_bundle_to_bundle_first(name):
    text = n.load_prompt(name)
    assert text.strip()
    assert "{codebase}" not in text


def test_the_codebase_slot_is_filled_before_the_prompt_goes_out(monkeypatch):
    prompts = []
    monkeypatch.setattr("crawl.core.llm.call_llm", lambda p: prompts.append(p) or CARDS)
    n.Inventory().run({"codebase": "COMPOSE-BUNDLE"})
    assert "{codebase}" not in prompts[0]
    assert "COMPOSE-BUNDLE" in prompts[0]


def test_the_no_sources_guard_speaks_to_the_reader_not_to_a_book(tmp_path):
    """coderay-5wu.17. The message reaches the user; a section marker from the
    course the analysis was ported from means nothing to them."""
    repo = _repo(tmp_path, {"README.md": "x\n"})
    with pytest.raises(SystemExit) as e:
        n.BuildBundle().run({"repo_path": repo})
    assert "§" not in str(e.value) and "single-binary tool" in str(e.value)


def test_build_bundle_merges_redactions_onto_shared(tmp_path):
    """The node's post routes stats["redactions"] onto shared["redactions"],
    the same seeded-Counts merge pattern every other analysis's BuildBundle
    node uses."""
    from crawl.core import Counts
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services:\n  api:\n    image: nginx\n    command: run AKIAIOSFODNN7EXAMPLE\n",
    })
    shared = {"repo_path": repo, "redactions": Counts()}
    n.BuildBundle().run(shared)
    assert shared["redactions"].total() == 1


def test_sent_names_the_files_the_bundle_carried(tmp_path):
    """coderay-3eu: the manifest reads what BuildBundle stored."""
    from crawl.analyses import architecture
    repo = _repo(tmp_path, {"docker-compose.yml": "services:\n  api:\n    image: api\n",
                            ".env": "APP_KEY=1\n", "integrations/stripe/x.js": "", "integrations/slack/y.js": ""})
    shared = {"repo_path": repo}
    n.BuildBundle().run(shared)
    assert architecture.sent(shared) == {"files": [".env", "docker-compose.yml"], "sdk_import_files": [],
                                         "integration_dirs": ["slack", "stripe"]}


# ---- coderay-46b.18: a real run past a significant drop says so

def _many_configs(tmp_path, count=40):
    files = {f"svc{i:02d}/docker-compose.yml":
             "services:\n  web:\n    image: nginx\n" + "# pad\n" * 40 for i in range(count)}
    files["package.json"] = '{"dependencies": {"express": "1"}}'
    return _repo(tmp_path, files)


def test_build_bundle_points_at_the_pre_flight_command_past_a_significant_drop(tmp_path, capsys):
    """A report built on half the repository reads as a complete one unless
    the run says otherwise, and the dry run is not where a real run's reader
    is looking."""
    repo = _many_configs(tmp_path)
    n.BuildBundle().run({"repo_path": repo, "codebase_budget": 2000})
    out = capsys.readouterr().out

    assert "finds its files by convention" in out
    assert "--codebase-budget" in out
    assert "estimate-token-usage architecture" in out
    assert "--include" not in out, "these analyses declare no pattern flags"


def test_build_bundle_says_nothing_extra_when_the_drop_is_small(tmp_path, capsys):
    repo = _many_configs(tmp_path, count=4)
    n.BuildBundle().run({"repo_path": repo, "codebase_budget": 1_000_000})
    assert "estimate-token-usage" not in capsys.readouterr().out


def test_build_bundle_counts_the_cut_in_files_not_sections(tmp_path, capsys):
    """PR #141 review. dropped_files holds one entry per file, but the bundle
    puts every env file in one section and every dependency manifest in
    another, so the two diverge as soon as a repo has more than a handful of
    either. A fixture where each file is its own section cannot tell them
    apart, and this one is built so it can."""
    files = {f"svc{i}/docker-compose.yml": "services:\n  web:\n    image: nginx\n" + "# pad\n" * 120
             for i in range(2)}
    files.update({f"e{i:02d}/.env": f"VAR{i}=x\n" for i in range(30)})
    repo = _repo(tmp_path, files)

    n.BuildBundle().run({"repo_path": repo, "codebase_budget": 1500})
    out = capsys.readouterr().out

    # The 30 env files are one section between them; the count is of files.
    assert "30 files were cut by the codebase budget" in out


def test_build_bundle_names_the_truncation_a_single_file_drop_note_misses(tmp_path, capsys):
    """The bundle is one file here, so dropped_files is empty and the
    significant-drop print above never fires. arch_crawl still caps the
    assembled text mid-line (stats["truncated"]), and the real run must say so
    on its own, the way preview() already does (coderay-2o3.2)."""
    repo = _repo(tmp_path, {"docker-compose.yml": "s" * 50_000})
    n.BuildBundle().run({"repo_path": repo, "codebase_budget": 1_000})
    out = capsys.readouterr().out
    assert "truncated at the 1,000-char budget" in out
    assert "estimate-token-usage" not in out, "a single file has nothing an --exclude could free"
    assert "sections" not in out


def test_the_bundle_line_says_what_infrastructure_was_found(tmp_path, capsys):
    """One sentence, three places (console, footer, preview). The console is
    where a user watching a paid run finds out the topology was invisible."""
    import json as _json
    for rel, text in {"infra/cdk.json": _json.dumps({"app": "bin/app.ts"}),
                      "infra/lib/api-stack.ts": "export class ApiStack {}\n"}.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    n.BuildBundle().run({"repo_path": str(tmp_path)})
    assert "Infrastructure-as-code found: AWS CDK." in capsys.readouterr().out


def test_the_bundle_line_says_when_no_infrastructure_was_found(tmp_path, capsys):
    (tmp_path / "docker-compose.yml").write_text("services:\n  api:\n    image: api\n",
                                                 encoding="utf-8")
    n.BuildBundle().run({"repo_path": str(tmp_path)})
    out = capsys.readouterr().out
    assert "No infrastructure-as-code was found (looked for " in out
    assert "CloudFormation" in out
