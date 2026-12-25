import pytest

from crawl.analyses.backend import nodes as n

CARDS = "### Route\nbody\n\n### Handler\nbody\n"

def test_build_bundle_populates_codebase_and_counts(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "urls.py").write_text("urlpatterns = []\n", encoding="utf-8")
    shared = {"repo_path": str(tmp_path)}
    n.BuildBundle().run(shared)
    assert "urlpatterns" in shared["codebase"]
    assert shared["layer_counts"]["route"] == 1

def test_build_bundle_rejects_a_repo_with_no_backend(tmp_path):
    """Was coderay-q2r.8, fixed upstream and re-ported at pin 34f0ad2.

    BuildBundle.post asserts `bundle.strip()` to reject a repo with no
    server-side backend, but build_bundle used to prepend a six-line layer-count
    header unconditionally, so the bundle was never empty, the guard never
    fired, and the run spent three LLM calls on a bundle of "0 files" lines.
    build_bundle now returns "" when it kept no files, so the guard stops the
    run. This matches the behavior architecture has always had.
    """
    (tmp_path / "README.md").write_text("# hi\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="No backend source found"):
        n.BuildBundle().run({"repo_path": str(tmp_path)})


def test_build_bundle_still_builds_a_bundle_when_it_finds_one_layer(tmp_path):
    """The empty-bundle return must not swallow a real, partial backend."""
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "models.py").write_text("class User: pass\n", encoding="utf-8")
    shared = {"repo_path": str(tmp_path)}
    n.BuildBundle().run(shared)
    assert shared["layer_counts"] == {"database": 1}
    assert "class User" in shared["codebase"]

def test_pipeline_stores_markdown_and_the_diagram(monkeypatch):
    reply = "```mermaid\nflowchart LR\n  a --> b\n```\n\n" + CARDS
    monkeypatch.setattr("crawl.core.llm.call_llm", lambda prompt: reply)
    shared = {"codebase": "x"}
    n.Pipeline().run(shared)
    assert shared["pipeline_md"].startswith("```mermaid")
    assert shared["pipeline_diagram"] == "flowchart LR\n  a --> b"

def test_pipeline_leaves_the_diagram_empty_when_none_is_drawn(monkeypatch):
    monkeypatch.setattr("crawl.core.llm.call_llm", lambda prompt: CARDS)
    shared = {"codebase": "x"}
    n.Pipeline().run(shared)
    assert shared["pipeline_diagram"] == ""

def test_pipeline_retries_a_reply_with_no_cards(monkeypatch):
    calls = []

    def reply(prompt):
        calls.append(prompt)
        return "no cards here" if len(calls) < 3 else CARDS

    monkeypatch.setattr("crawl.core.llm.call_llm", reply)
    node = n.Pipeline()
    node.wait = 0
    shared = {"codebase": "x"}
    node.run(shared)
    assert len(calls) == 3
    assert shared["pipeline_md"] == CARDS.strip()

def test_layer_code_stores_markdown(monkeypatch):
    monkeypatch.setattr("crawl.core.llm.call_llm", lambda prompt: CARDS)
    shared = {"codebase": "x"}
    n.LayerCode().run(shared)
    assert shared["layercode_md"] == CARDS.strip()

def test_trace_pulls_the_endpoint_out_of_the_reply(monkeypatch):
    reply = "**Endpoint:** POST /json/messages\n\n" + CARDS
    monkeypatch.setattr("crawl.core.llm.call_llm", lambda prompt: reply)
    shared = {"codebase": "x"}
    n.Trace().run(shared)
    assert shared["trace_endpoint"] == "POST /json/messages"

def test_trace_tolerates_a_reply_with_no_endpoint_line(monkeypatch):
    monkeypatch.setattr("crawl.core.llm.call_llm", lambda prompt: CARDS)
    shared = {"codebase": "x"}
    n.Trace().run(shared)
    assert shared["trace_endpoint"] == ""

@pytest.mark.parametrize("name", ["pipeline.md", "layer-code.md", "trace.md"])
def test_every_prompt_loads_and_leaves_the_bundle_to_bundle_first(name):
    text = n.load_prompt(name)
    assert text.strip()
    assert "{codebase}" not in text

def test_the_codebase_slot_is_filled(monkeypatch):
    seen = {}

    def capture(prompt):
        seen["p"] = prompt
        return CARDS

    monkeypatch.setattr("crawl.core.llm.call_llm", capture)
    n.Pipeline().run({"codebase": "MARKER_TEXT"})
    assert "MARKER_TEXT" in seen["p"]
    assert "{codebase}" not in seen["p"]


def test_build_bundle_names_the_files_it_found_when_none_could_be_read(tmp_path):
    """coderay-q2r.57. safe_read leaves out a file that is not UTF-8, so a
    backend whose every layer file is Latin-1 gives non-zero counts and an
    empty bundle. The abort used to say "no routes/views/models", which its
    own counts contradicted."""
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "urls.py").write_bytes(b"urlpatterns = [] # caf\xe9\n")
    with pytest.raises(SystemExit, match=r"1 file.* route.*none .*unreadable or not UTF-8") as info:
        n.BuildBundle().run({"repo_path": str(tmp_path)})
    assert "No backend source found" not in str(info.value)


def test_build_bundle_abort_does_not_blame_encoding_for_an_unreadable_file(tmp_path):
    """PR #30 review. safe_read also drops a file it cannot open (permission
    denied, vanished), so the abort must not name UTF-8 as the only cause."""
    (tmp_path / "app").mkdir()
    p = tmp_path / "app" / "urls.py"
    p.write_text("urlpatterns = []\n", encoding="utf-8")
    p.chmod(0)
    try:
        with pytest.raises(SystemExit, match=r"Found 1 file in route.*unreadable"):
            n.BuildBundle().run({"repo_path": str(tmp_path)})
    finally:
        p.chmod(0o644)


def test_the_no_backend_message_names_go_among_the_frameworks(tmp_path):
    """docs/analyses.md lists Go net/http services as supported; the message a Go user
    reads when nothing classified must not contradict it."""
    (tmp_path / "README.md").write_text("x\n")
    with pytest.raises(SystemExit) as e:
        n.BuildBundle().run({"repo_path": str(tmp_path)})
    assert "Go" in str(e.value) and "Django" in str(e.value)


def test_sent_names_the_files_the_bundle_carried(tmp_path):
    """coderay-3eu: the manifest reads what BuildBundle stored."""
    from crawl.analyses import backend
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "urls.py").write_text("urlpatterns = []\n", encoding="utf-8")
    (tmp_path / "app" / "models.py").write_text("class User: pass\n", encoding="utf-8")
    shared = {"repo_path": str(tmp_path)}
    n.BuildBundle().run(shared)
    assert sorted(backend.sent(shared)["files"]) == ["app/models.py", "app/urls.py"]


def test_build_bundle_honors_the_patterns_a_run_was_given(tmp_path):
    """coderay-0u7.2: a real run reads --include/--exclude off shared, not just
    the preview."""
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "urls.py").write_text("urlpatterns = []\n", encoding="utf-8")
    (tmp_path / "app" / "models.py").write_text("class User: pass\n", encoding="utf-8")
    shared = {"repo_path": str(tmp_path), "exclude": ["app/models.py"]}
    n.BuildBundle().run(shared)
    assert shared["bundle_files"] == ["app/urls.py"]


def test_the_no_backend_message_names_the_patterns_that_left_nothing(tmp_path):
    """A pattern that matched nothing must not read as a repo with no backend
    and nothing more: the user's own flag is the likelier cause."""
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "urls.py").write_text("urlpatterns = []\n", encoding="utf-8")
    with pytest.raises(SystemExit, match=r"include=\['docs/\*\*'\], exclude=none"):
        n.BuildBundle().run({"repo_path": str(tmp_path), "include": ["docs/**"]})


def test_build_bundle_points_a_spent_run_at_the_pre_flight_command(tmp_path, capsys):
    """coderay-0u7.3. The money for this run is gone; the useful thing left to
    say is how to check before the next one, with this run's own budget and
    filters, not a generic hint that arrives too late to act on."""
    (tmp_path / "app" / "routes").mkdir(parents=True)
    for i in range(40):
        (tmp_path / "app" / "routes" / f"r{i:02d}.py").write_text("x = 1\n" * 200,
                                                                  encoding="utf-8")
    n.BuildBundle().run({"repo_path": str(tmp_path), "codebase_budget": 6_000,
                         "exclude": ["vendor/**"]})
    out = capsys.readouterr().out
    assert "crawl estimate-token-usage backend " in out
    assert "--codebase-budget 6000" in out
    assert "--exclude 'vendor/**'" in out
    assert out.rstrip().endswith("--verbose' before a real run to see which files "
                                 "and get --exclude suggestions.")


def test_build_bundle_does_not_point_at_a_drop_the_sample_cap_made(tmp_path, capsys):
    """No pattern frees room for a file the per-layer sample kept out, so a
    run whose only drops are sample-cap drops has nothing to point at."""
    (tmp_path / "app" / "views").mkdir(parents=True)
    for i in range(50):
        (tmp_path / "app" / "views" / f"v{i:02d}.py").write_text(f"def v{i}(): pass\n",
                                                                 encoding="utf-8")
    n.BuildBundle().run({"repo_path": str(tmp_path)})
    assert "estimate-token-usage" not in capsys.readouterr().out


def test_build_bundle_says_nothing_about_excludes_when_the_budget_held(tmp_path, capsys):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "urls.py").write_text("urlpatterns = []\n", encoding="utf-8")
    n.BuildBundle().run({"repo_path": str(tmp_path)})
    assert "estimate-token-usage" not in capsys.readouterr().out


def test_build_bundle_stays_silent_on_a_real_but_small_budget_cut(tmp_path, capsys):
    """A real cut under the 25-file floor. The two other negatives here drop
    nothing and a sample cap respectively, so both would pass even if the
    threshold check were replaced by a bare truth test."""
    (tmp_path / "app" / "routes").mkdir(parents=True)
    for i in range(60):
        (tmp_path / "app" / "routes" / f"r{i:02d}.py").write_text("x = 1\n" * 30,
                                                                  encoding="utf-8")
    shared = {"repo_path": str(tmp_path), "codebase_budget": 12_000}
    n.BuildBundle().run(shared)
    out = capsys.readouterr().out
    assert len(shared["bundle_files"]) == 52, "wanted a small real cut; fixture drifted"
    assert "estimate-token-usage" not in out, out


# ---- coderay-46b.5: a pattern that matched nothing is named before the money

def _backend_repo(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "routes.py").write_text("# route\nx = 1\n")
    (tmp_path / "app" / "views.py").write_text("# handler\ny = 2\n")
    return str(tmp_path)


def test_build_bundle_names_a_pattern_that_matched_nothing(tmp_path, capsys):
    repo = _backend_repo(tmp_path)
    n.BuildBundle().run({"repo_path": repo, "include": ["app/**", "pkg/**"], "exclude": []})
    assert "--include 'pkg/**' matched no file" in capsys.readouterr().out


def test_build_bundle_names_the_pattern_even_when_nothing_matched_a_layer(tmp_path, capsys):
    repo = _backend_repo(tmp_path)
    with pytest.raises(SystemExit):
        n.BuildBundle().run({"repo_path": repo, "include": ["pkg/**"], "exclude": []})
    assert "--include 'pkg/**' matched no file" in capsys.readouterr().out


def test_build_bundle_says_nothing_when_every_pattern_worked(tmp_path, capsys):
    repo = _backend_repo(tmp_path)
    n.BuildBundle().run({"repo_path": repo, "include": ["app/**"], "exclude": []})
    assert "matched no file" not in capsys.readouterr().out


def test_sent_records_the_patterns_a_run_used():
    from crawl.analyses import backend
    assert backend.sent({"bundle_files": ["a.py"], "include": ["src/**"], "exclude": []}) == {
        "files": ["a.py"], "include": ["src/**"]}
    assert backend.sent({"bundle_files": ["a.py"]}) == {"files": ["a.py"]}


def test_footer_flags_a_filtered_walk():
    from crawl.analyses.backend import THEME
    filtered = THEME.footer({"layer_counts": {"route": 1}, "include": ["src/**"]})
    assert "filtered" in filtered.lower() and "manifest" in filtered.lower()
    plain = THEME.footer({"layer_counts": {"route": 1}})
    assert "filtered" not in plain.lower()


def test_the_unreadable_refusal_does_not_blame_the_patterns():
    """coderay-46b.10. When files matched and none had readable text, the
    patterns matched them and are not the cause, so the refusal leaves them
    out; when nothing matched, it names them."""
    from crawl.analyses.backend.nodes import empty_bundle_reason
    unreadable = empty_bundle_reason({"route": 2}, include=["src/**"], exclude=None)
    assert "include=" not in unreadable and "none had readable text" in unreadable
    nothing = empty_bundle_reason({}, include=["src/**"], exclude=None)
    assert "include=['src/**']" in nothing
