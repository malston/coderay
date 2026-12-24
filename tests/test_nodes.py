import pytest

import crawl.core.llm as llm_module
import crawl.analyses.tour.nodes as nodes_module
from crawl.analyses.tour.nodes import CHAPTER_RANGE, Analyze, ExtractGraph, PipelineState, Relate, SmartCrawl


def test_pipeline_state_documents_every_key_the_nodes_use():
    expected = {
        "repo_path", "instructions", "include", "exclude", "estimating",
        "preview_budget", "target_files", "codebase_budget", "chapter_context_window",
        # Written by SmartCrawl.prep. previewed_files has been in sent() and the
        # manifest since coderay-3eu without ever being declared here;
        # source_files_found joins it for the pre-flight preview.
        "previewed_files", "source_files_found",
        "unmatched_patterns",
        "codebase", "selected_files", "selection_reasoning",
        "symbol_graph",
        "summary", "abstractions", "order",
        "relationships",
        "chapters", "filenames",
    }
    assert set(PipelineState.__annotations__) == expected


def test_extract_graph_builds_edges_for_known_extensions(tmp_path):
    (tmp_path / "main.py").write_text("from pkg.helper import go\n")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "helper.py").write_text("def go(): pass\n")
    shared = {
        "repo_path": str(tmp_path),
        "selected_files": ["main.py", "pkg/helper.py"],
    }
    prep_res = ExtractGraph().prep(shared)
    exec_res = ExtractGraph().exec(prep_res)
    ExtractGraph().post(shared, prep_res, exec_res)
    assert shared["symbol_graph"] == [{"from": "main.py", "to": "pkg/helper.py", "kind": "imports"}]


def test_extract_graph_hands_the_repo_root_to_the_extractor_so_go_resolves_by_go_mod(tmp_path):
    """coderay-d5f. The Go extractor needs go.mod at the repo root to tell the
    module's own packages from third-party ones; ExtractGraph passes `root`."""
    (tmp_path / "go.mod").write_text("module github.com/acme/app\n")
    (tmp_path / "main.go").write_text('package main\n\nimport "github.com/acme/app/pkg/types"\n')
    (tmp_path / "pkg" / "types").mkdir(parents=True)
    (tmp_path / "pkg" / "types" / "t.go").write_text("package types\n")
    shared = {"repo_path": str(tmp_path), "selected_files": ["main.go", "pkg/types/t.go"]}
    prep_res = ExtractGraph().prep(shared)
    exec_res = ExtractGraph().exec(prep_res)
    ExtractGraph().post(shared, prep_res, exec_res)
    assert shared["symbol_graph"] == [{"from": "main.go", "to": "pkg/types/t.go", "kind": "imports"}]


def _extract(tmp_path, selected):
    shared = {"repo_path": str(tmp_path), "selected_files": selected}
    prep_res = ExtractGraph().prep(shared)
    exec_res = ExtractGraph().exec(prep_res)   # must not raise
    ExtractGraph().post(shared, prep_res, exec_res)
    return shared, exec_res


def _registry_raising(monkeypatch, exc, on="broken.py"):
    """Swap the .py extractor for one that raises `exc` on a single file and
    delegates every other file to the real one."""
    real = nodes_module.REGISTRY[".py"]

    class Raising:
        @staticmethod
        def imports(path, text, selected_files, root=None):
            if path == on:
                raise exc
            return real.imports(path, text, selected_files)

    monkeypatch.setitem(nodes_module.REGISTRY, ".py", Raising)


def test_an_unparsable_file_is_skipped_quietly(tmp_path, monkeypatch, capsys):
    """coderay-b9w, the half that stays quiet.

    UnparsableSource means the file defeated the parser and no user action
    would change that. There is nothing to do about it, so there is nothing to
    say per file -- the count in the summary line is the whole report.
    """
    # Readable on disk -- safe_read's own decode skip is a different gate, and
    # a file it drops never reaches an extractor at all. What is pinned here is
    # the extractor itself reporting that it could not parse what it was given.
    (tmp_path / "broken.py").write_text("import os\n")
    (tmp_path / "main.py").write_text("from pkg.helper import go\n")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "helper.py").write_text("def go(): pass\n")
    _registry_raising(monkeypatch, nodes_module.UnparsableSource("not valid utf-8"))

    shared, (_edges, covered, _un, _fail) = _extract(tmp_path, ["broken.py", "main.py", "pkg/helper.py"])
    out = capsys.readouterr().out
    assert covered == 2, "an unparsable file must not count toward coverage"
    assert shared["symbol_graph"] == [{"from": "main.py", "to": "pkg/helper.py", "kind": "imports"}]
    # Quiet per file, visible in aggregate.
    assert "broken.py" not in out
    assert "1 unparsable" in out


def test_an_extractor_bug_is_reported_as_a_bug(tmp_path, monkeypatch, capsys):
    """coderay-b9w, the half that is loud.

    An extractor raising anything but UnparsableSource is broken, not fed a
    hard file. Before this, both printed the same 'Skipping ...' line, so a
    regression that broke one language entirely showed up as a slightly lower
    coverage number and nothing else.
    """
    (tmp_path / "broken.py").write_text("import os\n")
    (tmp_path / "main.py").write_text("from pkg.helper import go\n")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "helper.py").write_text("def go(): pass\n")
    _registry_raising(monkeypatch, AttributeError("'NoneType' object has no attribute 'text'"))

    shared, (_edges, covered, _un, _fail) = _extract(tmp_path, ["broken.py", "main.py", "pkg/helper.py"])
    out = capsys.readouterr().out
    assert covered == 2
    # Named, with its class, its file and its extension, and called a bug.
    assert "broken.py" in out and "AttributeError" in out
    assert "import extractor for .py" in out.lower()
    assert "1 extractor failure" in out
    # The two outcomes must not read alike.
    assert "unparsable" not in out


def test_one_broken_extractor_does_not_read_as_lower_coverage(tmp_path, monkeypatch, capsys):
    """The bead's own scenario: a regression that breaks ONE language entirely.
    Every .py file fails, and the summary has to say that rather than quietly
    reporting 0/3 covered."""
    for name in ("a.py", "b.py", "c.py"):
        (tmp_path / name).write_text("import os\n")
    class AlwaysBroken:
        @staticmethod
        def imports(path, text, selected_files, root=None):
            raise TypeError("argument of type 'NoneType' is not iterable")

    monkeypatch.setitem(nodes_module.REGISTRY, ".py", AlwaysBroken)
    _shared, (_edges, covered, _un, _fail) = _extract(tmp_path, ["a.py", "b.py", "c.py"])
    out = capsys.readouterr().out
    assert covered == 0
    assert "3 extractor failures" in out
    # One line for the language, not one per file: the bead's own scenario is a
    # whole extractor broken, and sixty copies bury the summary (PR #189 review).
    assert out.count("BUG: the import extractor") == 1


def test_the_bug_line_keeps_the_whole_path(tmp_path, monkeypatch, capsys):
    """A path truncated at 80 characters loses its tail, which in a monorepo is
    the filename -- the one part that says which file set the bug off
    (PR #189 review)."""
    deep = "packages/very/deep/nested/path/that/keeps/going/and/going/for/a/while/component"
    (tmp_path / deep).mkdir(parents=True)
    (tmp_path / deep / "index.py").write_text("import os\n")
    rel = f"{deep}/index.py"
    assert len(rel) > 80
    _registry_raising(monkeypatch, TypeError("boom"), on=rel)

    _extract(tmp_path, [rel])
    assert rel in capsys.readouterr().out


def test_one_raising_extractor_never_costs_the_rest_of_the_graph(tmp_path, monkeypatch, capsys):
    """Whatever an extractor throws, exec returns and the other files' edges
    survive. The WORDING of the two outcomes is pinned by the two tests above;
    this pins the invariant underneath both, which is that a single bad file
    cannot take the import graph down with it.
    """
    (tmp_path / "broken.py").write_text("this won't actually parse but that's fine\n")
    (tmp_path / "main.py").write_text("from pkg.helper import go\n")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "helper.py").write_text("def go(): pass\n")
    _registry_raising(monkeypatch, ValueError("simulated parse failure"))

    shared, (_edges, covered, _un, failures) = _extract(
        tmp_path, ["broken.py", "main.py", "pkg/helper.py"])
    assert shared["symbol_graph"] == [{"from": "main.py", "to": "pkg/helper.py", "kind": "imports"}]
    assert covered == 2, "a failed file must not count toward coverage"
    assert [rel for _ext, rel, _e in failures] == ["broken.py"]
    assert "simulated parse failure" in capsys.readouterr().out


def test_extract_graph_skips_files_with_no_registered_extractor(tmp_path):
    (tmp_path / "main.unknownlang").write_text("whatever this language is\n")
    shared = {
        "repo_path": str(tmp_path),
        "selected_files": ["main.unknownlang"],
    }
    prep_res = ExtractGraph().prep(shared)
    exec_res = ExtractGraph().exec(prep_res)
    ExtractGraph().post(shared, prep_res, exec_res)
    assert shared["symbol_graph"] == []


def _make_files(tmp_path, count, size=2000):
    for i in range(count):
        (tmp_path / f"file_{i}.py").write_text("x" * size)


def test_smart_crawl_caps_file_count_to_budget(tmp_path):
    _make_files(tmp_path, count=50)
    shared = {"repo_path": str(tmp_path), "preview_budget": 4000}
    prompt, files, root = SmartCrawl().prep(shared)
    # budget=4000 // PREVIEW_CHARS_PER_FILE(800) = 5 files max, regardless of the
    # 50 files on disk -- this is the fix for the preview-budget floor bug.
    assert len(files) == 5
    assert len(prompt) < 4000 + 2000  # manifest bounded, not proportional to 50 files


def test_smart_crawl_post_enforces_codebase_budget(tmp_path):
    _make_files(tmp_path, count=10, size=1000)
    selected = sorted(tmp_path.glob("file_*.py"))
    shared = {"repo_path": str(tmp_path), "codebase_budget": 3000}
    SmartCrawl().prep(shared)
    SmartCrawl().post(shared, None, (selected, "because"))
    assert len(shared["codebase"]) < 10 * 1000
    assert len(shared["selected_files"]) < 10


def test_smart_crawl_post_never_sends_more_than_the_budget(tmp_path):
    """coderay-op6. post tested the running total before appending, so the last
    file went in whole and carried the bundle past the budget; a recorded run
    sent 1,056,827 chars against 1,000,000. It now tests the next block."""
    _make_files(tmp_path, count=10, size=1000)
    selected = sorted(tmp_path.glob("file_*.py"))
    shared = {"repo_path": str(tmp_path), "codebase_budget": 3000}
    SmartCrawl().prep(shared)
    SmartCrawl().post(shared, None, (selected, "because"))
    assert 0 < len(shared["codebase"]) <= 3000
    assert len(shared["selected_files"]) >= 2  # every pick that fit, not one file


def test_smart_crawl_post_keeps_the_first_file_even_when_it_alone_is_over_budget(tmp_path):
    """A budget smaller than every file still sends the first one rather than
    an empty bundle (coderay-op6)."""
    _make_files(tmp_path, count=3, size=5000)
    selected = sorted(tmp_path.glob("file_*.py"))
    shared = {"repo_path": str(tmp_path), "codebase_budget": 1000}
    SmartCrawl().prep(shared)
    SmartCrawl().post(shared, None, (selected, "because"))
    assert shared["selected_files"] == ["file_0.py"]


def test_smart_crawl_post_points_a_spent_run_at_the_pre_flight_command(tmp_path, capsys):
    """coderay-0u7.3. The manifest cap has already decided what the model could
    pick from, and this run's money is gone. The pointer carries this run's own
    budget and filters, since a command with bare defaults would report on a
    different pool. In post, not prep: crawl() runs prep, and the estimate must
    not tell a user to re-run the estimate."""
    _make_files(tmp_path, count=50)
    shared = {"repo_path": str(tmp_path), "preview_budget": 4000,
              "codebase_budget": 3000, "exclude": ["vendor/**"]}
    SmartCrawl().prep(shared)
    capsys.readouterr()
    SmartCrawl().post(shared, None, (sorted(tmp_path.glob("file_*.py"))[:2], "because"))
    out = capsys.readouterr().out
    assert "crawl estimate-token-usage tour " in out
    assert "--codebase-budget 3000" in out
    assert "--exclude 'vendor/**'" in out
    assert "before a real run to see which files and get --exclude suggestions." in out


def test_smart_crawl_post_says_nothing_when_the_cap_dropped_little(tmp_path, capsys):
    """A real cap drop under the 25-file floor. A fixture that dropped nothing
    would pass even if the threshold check were a bare truth test."""
    _make_files(tmp_path, count=30)
    shared = {"repo_path": str(tmp_path), "preview_budget": 800 * 20}
    SmartCrawl().prep(shared)
    assert len(shared["preview_dropped_files"]) == 10, "fixture drifted"
    capsys.readouterr()
    SmartCrawl().post(shared, None, (sorted(tmp_path.glob("file_*.py"))[:2], "because"))
    assert "estimate-token-usage" not in capsys.readouterr().out


def test_smart_crawl_post_redacts_a_secret_before_it_reaches_the_codebase(tmp_path):
    """A secret in a file the model picks must not survive into shared["codebase"];
    safe_read redacts at the read seam SmartCrawl.post reads through."""
    secret = "AKIAABCDEFGHIJKLMNOP"
    (tmp_path / "file_0.py").write_text(f"AWS_KEY = '{secret}'\n")
    selected = [tmp_path / "file_0.py"]
    shared = {"repo_path": str(tmp_path)}
    SmartCrawl().prep(shared)
    SmartCrawl().post(shared, None, (selected, "because"))
    assert secret not in shared["codebase"]
    assert "[REDACTED:aws-key]" in shared["codebase"]
    # 2: prep's manifest preview and post's full read each redact their own copy.
    assert shared["redactions"].total() == 2


def test_smart_crawl_sends_no_part_of_a_key_that_lies_across_a_previews_cut(tmp_path):
    secret = "ghp_" + "aB3dE5gH7jK9mN1pQ3sT5vW7yZ9bC1dF3g"
    for i in range(45):     # the key starts 41 characters before the cut to 3 after it
        head = nodes_module.PREVIEW_CHARS_PER_FILE - 41 + i - len('\nK = "')
        (tmp_path / f"file_{i:02d}.py").write_text("#" * head + f'\nK = "{secret}"\n' + "#" * 900)
    prompt, files, _root = SmartCrawl().prep({"repo_path": str(tmp_path)})
    assert len(files) == 45
    assert "ghp_[REDACTED:github-token]" in prompt
    assert "ghp_a" not in prompt
    assert not [secret[i:i + 5] for i in range(4, len(secret) - 4) if secret[i:i + 5] in prompt]


def test_smart_crawl_blanks_a_kubernetes_secret_by_its_place_in_the_repo(tmp_path):
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "app.yaml").write_text(
        "data:\n" + "".join(f"  item{i}: zW6qJ8vXk3Hn\n" for i in range(60)) + "kind: Secret\n")
    prompt, _files, _root = SmartCrawl().prep({"repo_path": str(tmp_path)})
    assert "item0: [REDACTED]" in prompt and "zW6qJ" not in prompt


def test_smart_crawl_manifest_holds_the_first_characters_of_each_file(tmp_path):
    texts = {"a.py": "x = 1\n" * 400, "b.py": "y = 2\n", "c.py": "é漢😀\n" * 400}
    for name, text in texts.items():
        (tmp_path / name).write_text(text)
    shared = {"repo_path": str(tmp_path)}
    prompt, _files, _root = SmartCrawl().prep(shared)
    manifest = "\n".join(f"  [{i}] {name}\n{text[:800]}\n" for i, (name, text) in enumerate(texts.items()))
    assert manifest in prompt
    assert shared["preview_manifest_chars"] == len(manifest)
    assert shared["redactions"].total() == 0


def test_a_tour_counts_a_file_once_for_its_preview_and_once_for_each_full_read(tmp_path):
    key = 'K = "AKIA' + 'Q7RZT4WNB2XK9LMD"\n'
    (tmp_path / "app.py").write_text(key + "x = 1\n")
    # Only a full read reaches this one's key.
    (tmp_path / "deep.py").write_text("x = 1\n" * 900 + key)
    shared = {"repo_path": str(tmp_path)}
    SmartCrawl().prep(shared)
    assert shared["redactions"].total() == 1
    SmartCrawl().post(shared, None, ([tmp_path / "app.py"], "because"))
    graph = ExtractGraph()
    graph.exec(graph.prep(shared))
    assert shared["redactions"].total() == 3


def test_smart_crawl_lists_a_file_that_stops_being_utf_8_without_a_preview(tmp_path):
    (tmp_path / "app.py").write_text("x = 1\n")
    (tmp_path / "legacy.py").write_bytes(b"y = 2\n" * 5000 + b"\xff\n")
    prompt, files, _root = SmartCrawl().prep({"repo_path": str(tmp_path)})
    assert len(files) == 2
    assert "  [1] legacy.py\n\n" in prompt and "y = 2" not in prompt


def test_analyze_rejects_duplicate_abstraction_names(monkeypatch):
    yaml_text = (
        "```yaml\n"
        "abstractions:\n"
        "  - name: Foo\n"
        "    description: a\n"
        "    files: []\n"
        "  - name: Foo\n"
        "    description: b\n"
        "    files: []\n"
        "learning_order:\n"
        "  - Foo\n"
        "  - Foo\n"
        "```"
    )
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: yaml_text)
    with pytest.raises(AssertionError, match="duplicate abstraction names"):
        Analyze().exec(("prompt", set()))


def test_analyze_rejects_abstraction_file_outside_selected_files(monkeypatch):
    yaml_text = (
        "```yaml\n"
        "summary: a codebase\n"
        "abstractions:\n"
        "  - name: Foo\n"
        "    description: a\n"
        "    files:\n"
        "      - not_selected.py\n"
        "learning_order:\n"
        "  - Foo\n"
        "```"
    )
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: yaml_text)
    with pytest.raises(AssertionError, match="not_selected.py"):
        Analyze().exec(("prompt", {"foo.py"}))


def test_analyze_rejects_non_list_abstractions(monkeypatch):
    yaml_text = (
        "```yaml\n"
        "summary: a codebase\n"
        "abstractions: not_a_list\n"
        "learning_order: []\n"
        "```"
    )
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: yaml_text)
    with pytest.raises(AssertionError, match="must be a list"):
        Analyze().exec(("prompt", set()))


def test_analyze_rejects_non_list_files(monkeypatch):
    yaml_text = (
        "```yaml\n"
        "summary: a codebase\n"
        "abstractions:\n"
        "  - name: Foo\n"
        "    description: a\n"
        "    files: 5\n"
        "learning_order:\n"
        "  - Foo\n"
        "```"
    )
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: yaml_text)
    with pytest.raises(AssertionError, match="must be a list of strings"):
        Analyze().exec(("prompt", set()))


def test_analyze_rejects_missing_files_key(monkeypatch):
    yaml_text = (
        "```yaml\n"
        "summary: a codebase\n"
        "abstractions:\n"
        "  - name: Foo\n"
        "    description: a\n"
        "learning_order:\n"
        "  - Foo\n"
        "```"
    )
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: yaml_text)
    with pytest.raises(AssertionError, match="missing required field 'files'"):
        Analyze().exec(("prompt", set()))


def test_analyze_accepts_abstraction_files_within_selected_files(monkeypatch):
    yaml_text = (
        "```yaml\n"
        "summary: a codebase\n"
        "abstractions:\n"
        "  - name: Foo\n"
        "    description: a\n"
        "    files:\n"
        "      - foo.py\n"
        "learning_order:\n"
        "  - Foo\n"
        "```"
    )
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: yaml_text)
    result = Analyze().exec(("prompt", {"foo.py"}))
    assert result["abstractions"][0]["files"] == ["foo.py"]


def test_analyze_retry_sends_a_different_prompt_each_time(monkeypatch, tmp_path):
    # Regression for coderay-2t7: the on-disk response cache keys on the exact
    # prompt, so a retry against identical malformed output would previously
    # just replay the same cached bad response. yaml_call varies the prompt
    # tail on each retry, which both produces a fresh call and defeats the
    # cache. Verify the prompts actually differ, not just that we eventually
    # raise.
    import importlib
    call_llm_module = importlib.import_module("crawl.core.call_llm")

    monkeypatch.setattr(call_llm_module, "CACHE_DIR", str(tmp_path))
    prompts_seen = []

    def fake_call_llm(prompt):
        prompts_seen.append(prompt)
        return "not valid yaml, no fence"

    monkeypatch.setattr(llm_module, "call_llm", fake_call_llm)
    with pytest.raises(AssertionError):
        Analyze().exec(("some prompt", set()))
    assert len(prompts_seen) > 1
    assert len(set(prompts_seen)) == len(prompts_seen), \
        "retries sent an identical prompt -- cache would serve the stale bad response"


def test_analyze_accepts_matching_names_and_order(monkeypatch):
    yaml_text = (
        "```yaml\n"
        "summary: a codebase\n"
        "abstractions:\n"
        "  - name: Foo\n"
        "    description: a\n"
        "    files: []\n"
        "  - name: Bar\n"
        "    description: b\n"
        "    files: []\n"
        "learning_order:\n"
        "  - Bar\n"
        "  - Foo\n"
        "```"
    )
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: yaml_text)
    result = Analyze().exec(("prompt", {"Foo.py", "Bar.py"}))
    assert {a["name"] for a in result["abstractions"]} == {"Foo", "Bar"}


def test_relate_rejects_non_list_relationships(monkeypatch):
    yaml_text = (
        "```yaml\n"
        "relationships: not_a_list\n"
        "```"
    )
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: yaml_text)
    with pytest.raises(AssertionError, match="must be a list"):
        Relate().exec(("prompt", [], []))


def test_relate_rejects_edge_missing_a_required_field(monkeypatch):
    # relationships is LLM output (coderay-o41 review): an edge missing from/to/label
    # must fail here, at the point the data enters the pipeline, not crash a
    # downstream renderer that assumes every edge is well-formed.
    yaml_text = (
        "```yaml\n"
        "relationships:\n"
        "  - from: Foo\n"
        "    to: Bar\n"
        "```"
    )
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: yaml_text)
    with pytest.raises(AssertionError, match="label"):
        Relate().exec(("prompt", [], []))


def test_relate_rejects_non_string_label(monkeypatch):
    yaml_text = (
        "```yaml\n"
        "relationships:\n"
        "  - from: Foo\n"
        "    to: Bar\n"
        "    label: 5\n"
        "```"
    )
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: yaml_text)
    with pytest.raises(AssertionError, match="label"):
        Relate().exec(("prompt", [], []))


def test_relate_accepts_well_formed_relationships(monkeypatch):
    yaml_text = (
        "```yaml\n"
        "relationships:\n"
        "  - from: Foo\n"
        "    to: Bar\n"
        "    label: uses\n"
        "```"
    )
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: yaml_text)
    result = Relate().exec(("prompt", [], []))
    assert result == [{"from": "Foo", "to": "Bar", "label": "uses", "source": "INFERRED"}]


def test_relate_tags_extracted_when_edge_matches_direction(monkeypatch):
    yaml_text = (
        "```yaml\n"
        "relationships:\n"
        "  - from: Foo\n"
        "    to: Bar\n"
        "    label: uses\n"
        "```"
    )
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: yaml_text)
    abstractions = [{"name": "Foo", "files": ["foo.py"]}, {"name": "Bar", "files": ["bar.py"]}]
    symbol_graph = [{"from": "foo.py", "to": "bar.py", "kind": "imports"}]
    result = Relate().exec(("prompt", abstractions, symbol_graph))
    assert result == [{"from": "Foo", "to": "Bar", "label": "uses", "source": "EXTRACTED"}]


def test_relate_ignores_non_import_edge_kind(monkeypatch):
    # symbol_graph only ever holds "imports" edges today, but the check must
    # not silently trust a future edge kind (e.g. "calls") as EXTRACTED evidence.
    yaml_text = (
        "```yaml\n"
        "relationships:\n"
        "  - from: Foo\n"
        "    to: Bar\n"
        "    label: uses\n"
        "```"
    )
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: yaml_text)
    abstractions = [{"name": "Foo", "files": ["foo.py"]}, {"name": "Bar", "files": ["bar.py"]}]
    symbol_graph = [{"from": "foo.py", "to": "bar.py", "kind": "calls"}]
    result = Relate().exec(("prompt", abstractions, symbol_graph))
    assert result == [{"from": "Foo", "to": "Bar", "label": "uses", "source": "INFERRED"}]


def test_relate_does_not_tag_extracted_for_reverse_direction_edge(monkeypatch):
    # bar.py imports foo.py is evidence for "Bar uses Foo", not "Foo uses Bar" --
    # tagging this EXTRACTED would be a wrong tag (post-review fix).
    yaml_text = (
        "```yaml\n"
        "relationships:\n"
        "  - from: Foo\n"
        "    to: Bar\n"
        "    label: uses\n"
        "```"
    )
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: yaml_text)
    abstractions = [{"name": "Foo", "files": ["foo.py"]}, {"name": "Bar", "files": ["bar.py"]}]
    symbol_graph = [{"from": "bar.py", "to": "foo.py", "kind": "imports"}]  # reverse
    result = Relate().exec(("prompt", abstractions, symbol_graph))
    assert result == [{"from": "Foo", "to": "Bar", "label": "uses", "source": "INFERRED"}]


def test_relate_tags_inferred_when_no_matching_edge(monkeypatch):
    yaml_text = (
        "```yaml\n"
        "relationships:\n"
        "  - from: Foo\n"
        "    to: Bar\n"
        "    label: uses\n"
        "```"
    )
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: yaml_text)
    abstractions = [{"name": "Foo", "files": ["foo.py"]}, {"name": "Bar", "files": ["bar.py"]}]
    result = Relate().exec(("prompt", abstractions, []))
    assert result == [{"from": "Foo", "to": "Bar", "label": "uses", "source": "INFERRED"}]


def test_relate_tags_inferred_when_relationship_names_unknown_abstraction(monkeypatch):
    # "Baz" isn't in abstractions -- build_mermaid already drops this edge downstream
    # (crawl/analyses/tour/render.py:68); the rollup has no file set to check, so INFERRED,
    # not an assertion (post-review fix).
    yaml_text = (
        "```yaml\n"
        "relationships:\n"
        "  - from: Foo\n"
        "    to: Baz\n"
        "    label: uses\n"
        "```"
    )
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: yaml_text)
    abstractions = [{"name": "Foo", "files": ["foo.py"]}]
    result = Relate().exec(("prompt", abstractions, []))
    assert result == [{"from": "Foo", "to": "Baz", "label": "uses", "source": "INFERRED"}]


def test_extract_graph_reads_an_uppercase_source_extension(tmp_path):
    """list_files accepts `.PY`, so a selected MAIN.PY must reach the Python
    extractor instead of falling through the unsupported-language branch."""
    (tmp_path / "MAIN.PY").write_text("from pkg.helper import go\n")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "helper.py").write_text("def go(): pass\n")
    shared = {
        "repo_path": str(tmp_path),
        "selected_files": ["MAIN.PY", "pkg/helper.py"],
    }
    prep_res = ExtractGraph().prep(shared)
    exec_res = ExtractGraph().exec(prep_res)
    ExtractGraph().post(shared, prep_res, exec_res)
    assert shared["symbol_graph"] == [{"from": "MAIN.PY", "to": "pkg/helper.py", "kind": "imports"}]


def test_smart_crawl_records_the_files_whose_previews_it_sent(tmp_path):
    """coderay-3eu: the preview manifest sends the head of every file it lists,
    up to the preview budget, so those files left the machine whether or not
    the model then selected them."""
    _make_files(tmp_path, count=50)
    shared = {"repo_path": str(tmp_path), "preview_budget": 4000}
    SmartCrawl().prep(shared)
    assert len(shared["previewed_files"]) == 5
    assert all(f.startswith("file_") and "/" not in f for f in shared["previewed_files"])


def test_smart_crawl_honors_include_and_exclude(tmp_path):
    """coderay-0u7.2: the patterns narrow the pool the model may pick from, and
    source_files_found counts what survived them."""
    _make_files(tmp_path, count=4, size=100)
    (tmp_path / "extra").mkdir()
    (tmp_path / "extra" / "lib.py").write_text("y" * 100)

    excluded = {"repo_path": str(tmp_path), "exclude": ["extra/**"]}
    SmartCrawl().prep(excluded)
    assert excluded["source_files_found"] == 4
    assert "extra/lib.py" not in excluded["previewed_files"]

    only = {"repo_path": str(tmp_path), "include": ["extra/**"]}
    SmartCrawl().prep(only)
    assert only["previewed_files"] == ["extra/lib.py"]


def test_smart_crawl_refusal_names_the_patterns_that_left_nothing(tmp_path):
    _make_files(tmp_path, count=2, size=10)
    with pytest.raises(SystemExit, match=r"include=\['docs/\*\*'\], exclude=none"):
        SmartCrawl().prep({"repo_path": str(tmp_path), "include": ["docs/**"]})


# ---- coderay-46b.5 / .7 / .8: what the walk did with the pattern flags

def test_smart_crawl_names_a_pattern_that_matched_nothing(tmp_path, capsys):
    """Printed from prep, not post: post runs after the file-selection call,
    and the point of the warning is to arrive before the money is spent."""
    _make_files(tmp_path, count=2, size=10)
    SmartCrawl().prep({"repo_path": str(tmp_path), "include": ["file_0.py", "pkg/**"]})
    assert "--include 'pkg/**' matched no file" in capsys.readouterr().out


def test_smart_crawl_names_the_skipped_directory_behind_a_dead_include(tmp_path, capsys):
    """coderay-46b.7: 'tests' is pruned before --include is applied, so the
    pattern can never match however many files sit there."""
    _make_files(tmp_path, count=2, size=10)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text("x = 1\n")
    SmartCrawl().prep({"repo_path": str(tmp_path), "exclude": ["tests/**"]})
    out = capsys.readouterr().out
    assert "--exclude 'tests/**' matched no file" in out
    assert "every 'tests' directory is left out of the walk" in out


def test_smart_crawl_says_how_many_files_the_walk_kept_and_the_manifest_held(tmp_path, capsys):
    """coderay-46b.8: the run's log said only what the model picked, so a
    filtered walk and a capped manifest were both invisible."""
    _make_files(tmp_path, count=50)
    SmartCrawl().prep({"repo_path": str(tmp_path), "preview_budget": 4000})
    assert "50 source files kept by the walk; 5 read into the selection manifest" \
        in capsys.readouterr().out


def test_smart_crawl_names_the_pattern_even_when_the_walk_kept_nothing(tmp_path, capsys):
    _make_files(tmp_path, count=2, size=10)
    with pytest.raises(SystemExit):
        SmartCrawl().prep({"repo_path": str(tmp_path), "include": ["docs/**"]})
    assert "--include 'docs/**' matched no file" in capsys.readouterr().out


def test_smart_crawl_records_the_unmatched_patterns_for_the_preview(tmp_path):
    _make_files(tmp_path, count=2, size=10)
    shared = {"repo_path": str(tmp_path), "include": ["file_0.py", "pkg/**"]}
    SmartCrawl().prep(shared)
    assert [u.pattern for u in shared["unmatched_patterns"]] == ["pkg/**"]


def test_tour_sent_records_the_patterns_a_run_used():
    from crawl.analyses import tour
    assert tour.sent({"selected_files": ["a.py"], "previewed_files": ["a.py", "b.py"],
                      "include": ["src/**"]}) == {
        "files": ["a.py"], "previewed_files": ["a.py", "b.py"], "include": ["src/**"]}
    assert tour.sent({"selected_files": ["a.py"], "previewed_files": []}) == {
        "files": ["a.py"], "previewed_files": []}


def _abstractions_reply(n):
    names = [f"A{i}" for i in range(n)]
    items = "".join(f"  - name: {a}\n    description: d\n    files: []\n" for a in names)
    order = "".join(f"  - {a}\n" for a in names)
    return f"```yaml\nsummary: s\nabstractions:\n{items}learning_order:\n{order}```"


def test_analyze_retries_more_abstractions_than_the_chapter_ceiling_and_says_why(monkeypatch):
    """agent-projects-p45y. The prompt asks for 5 to 10 and a real run got 11:
    one chapter call past the estimate's worst case. A reply over the ceiling
    retries, and the retry tells the model what was wrong, or a model that
    wants 11 answers 11 on every try."""
    high = CHAPTER_RANGE[1]
    replies = iter([_abstractions_reply(high + 1), _abstractions_reply(high)])
    calls = []
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: calls.append(prompt) or next(replies))
    result = Analyze().exec(("prompt", set()))
    assert len(result["abstractions"]) == high
    assert len(calls) == 2
    assert f"at most {high} abstractions, got {high + 1}" in calls[1]


def test_analyze_accepts_fewer_abstractions_than_the_prompt_asks_for(monkeypatch):
    """PR review. A two-file repo can honestly have three; the floor of five
    stays guidance in the prompt, since enforcing it failed small tours."""
    calls = []
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: calls.append(prompt) or _abstractions_reply(3))
    assert len(Analyze().exec(("prompt", set()))["abstractions"]) == 3
    assert len(calls) == 1


def test_no_tour_node_degrades_on_exhausted_retries():
    """coderay-nqw. Each step's output is the next one's input, so a fallback
    result would carry into a report that reads as complete; exhausted retries
    end the run instead. Pinned so adding a fallback is a decision."""
    import inspect
    from pocketflow import Node
    import crawl.analyses.tour.nodes as tn
    # Every Node the module defines, so ExtractGraph and any node added later
    # are covered without a list to keep in step (PR review).
    nodes = [cls for _, cls in inspect.getmembers(tn, inspect.isclass)
             if issubclass(cls, Node) and cls.__module__ == tn.__name__]
    assert {c.__name__ for c in nodes} >= {"SmartCrawl", "ExtractGraph", "Analyze",
                                           "Relate", "WriteChapters"}
    for cls in nodes:
        assert "exec_fallback" not in vars(cls), cls.__name__
    assert "exec_fallback" in tn.__doc__


def test_smart_crawl_post_counts_the_separator_between_blocks(tmp_path):
    """One character short of two blocks and the join between them sends one
    block: the separator is part of the bundle the budget caps (coderay-op6)."""
    import os
    from crawl.analyses.tour.nodes import BLOCK_JOIN, block_for
    _make_files(tmp_path, count=3, size=1000)
    selected = sorted(tmp_path.glob("file_*.py"))
    blocks = [block_for(os.path.relpath(p, tmp_path), p.read_text(encoding="utf-8")) for p in selected[:2]]
    budget = len(blocks[0]) + len(BLOCK_JOIN) + len(blocks[1]) - 1
    shared = {"repo_path": str(tmp_path), "codebase_budget": budget}
    SmartCrawl().prep(shared)
    SmartCrawl().post(shared, None, (selected, "because"))
    assert len(shared["codebase"]) <= budget
    assert shared["selected_files"] == ["file_0.py"]


def test_smart_crawl_post_skips_a_file_that_does_not_fit_and_keeps_packing(tmp_path):
    """One large pick early in the model's list emptied the rest of the bundle
    under a prefix cut; the list is unranked, so later picks that fit go in
    (coderay-op6, PR review)."""
    for name, size in (("a.py", 500), ("big.py", 5000), ("c.py", 500), ("d.py", 500)):
        (tmp_path / name).write_text("x" * size, encoding="utf-8")
    selected = [tmp_path / n for n in ("a.py", "big.py", "c.py", "d.py")]
    shared = {"repo_path": str(tmp_path), "codebase_budget": 2500}
    SmartCrawl().prep(shared)
    SmartCrawl().post(shared, None, (selected, "because"))
    assert shared["selected_files"] == ["a.py", "c.py", "d.py"]
    assert len(shared["codebase"]) <= 2500


def test_smart_crawl_post_sends_an_oversized_first_pick_only_when_nothing_fits(tmp_path):
    for name, size in (("big.py", 5000), ("b.py", 500)):
        (tmp_path / name).write_text("x" * size, encoding="utf-8")
    shared = {"repo_path": str(tmp_path), "codebase_budget": 1000}
    SmartCrawl().prep(shared)
    SmartCrawl().post(shared, None, ([tmp_path / "big.py", tmp_path / "b.py"], "because"))
    assert shared["selected_files"] == ["b.py"]
