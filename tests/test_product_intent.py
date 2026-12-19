import argparse
import os
import re
import shlex

import pytest

from crawl.analyses import ANALYSES, product_intent
from budget_cli import BAD_BUDGET_VALUES, assert_rejects_bad_budget, assert_rejects_bad_budget_env, parse_with_budget


def test_product_intent_is_registered_under_its_hyphenated_name():
    assert ANALYSES["product-intent"] is product_intent
    assert product_intent.NAME == "product-intent"


def test_product_intent_satisfies_the_analysis_interface():
    for attr in ("NAME", "build_flow", "add_arguments", "init_shared", "run"):
        assert hasattr(product_intent, attr), attr


def test_product_intent_brings_its_own_renderer_instead_of_the_card_contract():
    assert callable(product_intent.render_html)
    assert callable(product_intent.render_markdown)
    assert not hasattr(product_intent, "SECTIONS")
    assert not hasattr(product_intent, "THEME")


def test_product_intent_does_not_raise_the_output_token_ceiling():
    assert product_intent.ENV_DEFAULTS == {}


def test_add_arguments_adds_repeatable_include_and_exclude():
    parser = argparse.ArgumentParser()
    parser.add_argument("repo_path")
    product_intent.add_arguments(parser)
    args = parser.parse_args(["/tmp/repo", "--include", "src/**", "--include", "go.mod",
                              "--exclude", "**/*_test.go"])
    assert args.include == ["src/**", "go.mod"]
    assert args.exclude == ["**/*_test.go"]
    assert parser.parse_args(["/tmp/repo"]).include == []


def test_init_shared_carries_the_repo_path_and_the_filters():
    args = argparse.Namespace(repo_path="/tmp/toy_repo", out=None,
                              include=["src/**"], exclude=["**/gen/**"], codebase_budget=650_000)
    shared = product_intent.init_shared(args)
    redactions = shared.pop("redactions")
    assert shared == {
        "repo_path": "/tmp/toy_repo", "include": ["src/**"], "exclude": ["**/gen/**"],
        "codebase_budget": 650_000}
    assert redactions.total() == 0


def test_init_shared_tolerates_an_args_without_the_filters():
    shared = product_intent.init_shared(
        argparse.Namespace(repo_path="/tmp/toy_repo", out=None, codebase_budget=650_000))
    assert shared["include"] == [] and shared["exclude"] == []


# coderay-mlb: the codebase budget is settable from the command line and the
# environment, like tour's.
def _parse(argv, monkeypatch, env=None):
    return parse_with_budget(product_intent.add_arguments, "crawl product-intent", argv, monkeypatch, env)


def test_codebase_budget_defaults_to_the_product_intent_constant(monkeypatch):
    from crawl.analyses.product_intent.nodes import DEFAULT_MAX_CHARS
    args = _parse([], monkeypatch)
    assert args.codebase_budget == DEFAULT_MAX_CHARS
    assert product_intent.init_shared(args)["codebase_budget"] == DEFAULT_MAX_CHARS


@pytest.mark.parametrize("bad", BAD_BUDGET_VALUES)
def test_codebase_budget_rejects_a_bad_value_at_parse_time(monkeypatch, capsys, bad):
    assert_rejects_bad_budget(product_intent.add_arguments, "crawl product-intent", monkeypatch, capsys, bad)


def test_codebase_budget_rejects_a_bad_env_value_at_parse_time(monkeypatch, capsys):
    assert_rejects_bad_budget_env(product_intent.add_arguments, "crawl product-intent", monkeypatch, capsys)


def test_fetch_repo_prep_reads_the_budget_from_shared():
    from crawl.analyses.product_intent.nodes import DEFAULT_MAX_CHARS, FetchRepo
    node = FetchRepo()
    ctx = node.prep({"repo_path": "/tmp/x", "codebase_budget": 4242})
    assert ctx["codebase_budget"] == 4242
    ctx = node.prep({"repo_path": "/tmp/x"})
    assert ctx["codebase_budget"] == DEFAULT_MAX_CHARS


def test_bundle_redacts_and_counts(tmp_path):
    from crawl.analyses.product_intent.nodes import bundle
    (tmp_path / "settings.py").write_text('KEY = "AKIAIOSFODNN7EXAMPLE"\n')
    text, stats = bundle(str(tmp_path))
    assert "AKIAIOSFODNN7EXAMPLE" not in text
    assert stats["redactions"].total() == 1


def test_bundle_structurally_redacts_a_compose_file(tmp_path):
    # coderay-68e: a plain credential-named value in a compose file is caught
    # even in a non-architecture analysis, via the structural pass at the seam.
    from crawl.analyses.product_intent.nodes import bundle
    (tmp_path / "docker-compose.yml").write_text(
        "services:\n  db:\n    environment:\n      POSTGRES_PASSWORD: hunter2\n")
    text, stats = bundle(str(tmp_path))
    assert "hunter2" not in text
    assert stats["redactions"].total() >= 1


def test_bundle_leaves_pyproject_keywords_alone(tmp_path):
    # The precision guard: pyproject.toml is not structural config, so the
    # SECRET_KEY_RE `key` inside `keywords = [...]` is never redacted.
    from crawl.analyses.product_intent.nodes import bundle
    (tmp_path / "pyproject.toml").write_text('keywords = ["secret", "token"]\n')
    text, stats = bundle(str(tmp_path))
    assert 'keywords = ["secret", "token"]' in text
    assert stats["redactions"].total() == 0


def test_fetch_repo_exec_hands_the_budget_to_bundle(monkeypatch):
    import crawl.analyses.product_intent.nodes as pi_nodes
    from crawl.analyses.product_intent.nodes import FetchRepo
    seen = {}

    def fake_bundle(repo, include, exclude, max_chars):
        seen.update(repo=repo, include=include, exclude=exclude, max_chars=max_chars)
        return "text", {"included": 0, "dropped": 0, "unreadable": 0, "files": []}

    monkeypatch.setattr(pi_nodes, "bundle", fake_bundle)
    FetchRepo().exec({"repo_path": "/tmp/x", "include": None, "exclude": None, "codebase_budget": 4242})
    assert seen == {"repo": "/tmp/x", "include": None, "exclude": None, "max_chars": 4242}


def test_build_flow_is_the_four_text_passes_after_the_crawl():
    """The image node is not ported: text-only by decision, so no out_dir and
    no image provider in shared core."""
    from crawl.analyses.product_intent import nodes as n
    node = product_intent.build_flow().start_node
    seen = [type(node).__name__]
    while node.successors:
        node = node.successors["default"]
        seen.append(type(node).__name__)
    assert seen == ["FetchRepo", "PainScene", "VariantSentence",
                    "CompetitivePositioning", "SurprisesAndAbsences"]
    assert not hasattr(n, "IllustratePain")


def test_run_rejects_a_path_that_is_not_a_directory(tmp_path):
    f = tmp_path / "a-file"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit, match="is not a directory"):
        product_intent.run(argparse.Namespace(repo_path=str(f), out=None))


def _drop_repo(tmp_path, n_more=30):
    """A small src/ file, a big aaa_big/ chunk sorted ahead of it, and n_more
    small files under zzz_more/ heavy enough and sorted late enough that a
    tight budget drops all of them while keeping everything before it.
    Nothing here is named vendor/ or similar: DEFAULT_SKIP_DIR prunes those
    before the budget ever sees them."""
    # A distinct extension from src/'s .py files, so the extension-level
    # candidate can't trivially subsume both and mask which directory won.
    # Must be a kept extension (DEFAULT_KEEP_EXT) or list_files drops it, and
    # code rather than docs or data, which bundle() spends later
    # (agent-projects-c9oy): generated JS, say. Many files, each under
    # BIG_FILE_SHARE of the budget, since one bigger file is spent last.
    (tmp_path / "aaa_big").mkdir()
    for i in range(12):
        (tmp_path / "aaa_big" / f"f{i:02d}.js").write_text("z" * 400, encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "keep.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "zzz_more").mkdir()
    for i in range(n_more):
        (tmp_path / "zzz_more" / f"f{i}.py").write_text("y = 1\n" * 50, encoding="utf-8")
    return str(tmp_path)


def _args(repo_path, codebase_budget):
    return argparse.Namespace(repo_path=repo_path, include=[], exclude=[],
                              codebase_budget=codebase_budget)


def _budget_covering(repo, *prefixes):
    """The exact budget that keeps every file under `prefixes` and nothing
    past them, used to build a fixture with a known included/dropped split
    without hardcoding bundle()'s block format. The fixture must put those
    files first in bundle() order, which this checks rather than assumes."""
    from crawl.analyses.product_intent.nodes import bundle
    _text, full = bundle(repo, max_chars=10 ** 9)
    kept = [f for f in full["files"] if f.startswith(prefixes)]
    assert full["files"][:len(kept)] == kept, f"fixture order: {full['files']}"
    return sum(full["file_chars"][f] + 1 for f in kept)


def test_preview_recommends_excluding_the_biggest_included_consumer(tmp_path):
    """coderay-9d0.3: past the significant-drop threshold, the note names a
    concrete --exclude pattern grounded in what is actually IN the bundle.
    Excluding an already-dropped file frees nothing (bundle() never spent
    budget on it), so the recommendation has to target the included side --
    here, aaa_big/, which dwarfs src/keep.py in the bundle."""
    repo = _drop_repo(tmp_path)
    budget = _budget_covering(repo, "aaa_big/", "src/")
    result = product_intent.preview(_args(repo, codebase_budget=budget))
    assert not any(f.startswith("zzz_more/") for f in result["included"])
    assert any(f.startswith("zzz_more/") for f in result["dropped"])
    note = next(n for n in result["notes"] if "--exclude" in n)
    assert "aaa_big/**" in note
    # A real, checkable percentage -- not an unverifiable "biggest" claim.
    assert "%" in note
    # Conditional, not imperative: on a repo with no obvious junk left, the
    # biggest consumer can be the actual source, so this states a fact and
    # leaves the judgment call to the user rather than telling them to run it.
    assert "if" in note.lower() and "essential" in note.lower()


def _source_tree(tmp_path, n_dropped=30):
    """A tidy repository: no build output, no vendored copy, no fixture dump.
    Every file is source a reader would want, and the weight sits in the
    Python modules, so the largest group in the bundle is the source itself.
    web/ sorts last and is what a tight budget drops."""
    (tmp_path / "README.md").write_text("# Service\n\nWhat this does.\n" * 20, encoding="utf-8")
    (tmp_path / "app").mkdir()
    for name in ("models", "services", "views", "forms", "signals", "tasks"):
        (tmp_path / "app" / f"{name}.py").write_text(f"# {name}\n" + "def f():\n    return 1\n" * 60,
                                                    encoding="utf-8")
    # Source only: bundle() spends templates and docs after code
    # (agent-projects-c9oy), so a template here would land behind web/.
    (tmp_path / "app" / "urls.py").write_text("urls = []\n" * 30, encoding="utf-8")
    (tmp_path / "lib").mkdir()
    for name in ("clock", "ids", "retry", "text"):
        (tmp_path / "lib" / f"{name}.py").write_text(f"# {name}\n" + "x = 1\n" * 150, encoding="utf-8")
    (tmp_path / "web").mkdir()
    for i in range(n_dropped):
        (tmp_path / "web" / f"handler{i:02d}.py").write_text("def handle():\n    pass\n" * 20,
                                                           encoding="utf-8")
    return str(tmp_path)


def test_preview_note_stays_conditional_when_the_top_group_is_the_source_itself(tmp_path):
    """coderay-0u7.4. recommend_excludes ranks by size alone, so on a tidy repo
    the largest group it can name is the repository's own source. The note
    still states that fact and a checkable percentage, but it must not tell the
    user to exclude it: 'if it is not essential' leaves the judgment with them
    (coderay-9d0.3). Every other fixture plants an obvious junk directory, so
    nothing else would notice the wording turn into a command."""
    repo = _source_tree(tmp_path)
    budget = _budget_covering(repo, "README.md", "app/", "lib/")
    result = product_intent.preview(_args(repo, codebase_budget=budget))

    assert result["dropped"] and all(f.startswith("web/") for f in result["dropped"])
    assert not any(f.startswith("web/") for f in result["included"])
    note = next(n for n in result["notes"] if "--exclude" in n)
    # app/**, not **/*.py: every dropped file here is a .py too, so the
    # extension pattern would have taken them out of the pool along with the
    # source it was meant to free room from (coderay-46b.13).
    assert "app/** accounts for" in note, note
    assert re.search(r"accounts for \d+% of what is in the bundle", note), note
    assert "; if it is not essential, --exclude 'app/**' would free that room" in note, note
    from crawl.core.files import matching
    assert not matching(["app/**"], result["dropped"]), "the named pattern covers a dropped file"


def test_preview_recommendation_sanitizes_a_hostile_directory_name(tmp_path, monkeypatch):
    """PR #127's review found a filename holding a newline or an escape
    sequence could forge a fake NOTE: line or erase its own line. The
    recommendation interpolates a directory/extension name pulled from the
    target repository -- untrusted input -- so it needs the same guard."""
    hostile = "ev\x1b[2K\x1b[31mil"
    files = [f"{hostile}/a.py", f"{hostile}/b.py"]
    monkeypatch.setattr(product_intent, "bundle", lambda *a, **k: (
        "x", {"included": 2, "dropped": 30, "unreadable": 0,
             "files": files, "dropped_files": [f"z{i}.py" for i in range(30)],
             "file_chars": {f: 100 for f in files}, "unmatched_patterns": []}))
    result = product_intent.preview(_args("ignored", codebase_budget=1))
    assert not any("\x1b" in note for note in result["notes"])


def test_preview_recommendation_quotes_a_pattern_containing_a_quote(monkeypatch):
    """A top-level directory named with a single quote produces an --exclude
    pattern the user can paste as-is, not one a shell would split in two."""
    files = ["o'dir/a.py", "o'dir/b.py"]
    monkeypatch.setattr(product_intent, "bundle", lambda *a, **k: (
        "x", {"included": 2, "dropped": 30, "unreadable": 0,
             "files": files, "dropped_files": [f"z{i}.py" for i in range(30)],
             "file_chars": {f: 100 for f in files}, "unmatched_patterns": []}))
    result = product_intent.preview(_args("ignored", codebase_budget=1))
    note = next(n for n in result["notes"] if "--exclude" in n)
    assert "--exclude " + shlex.quote("o'dir/**") in note


def test_preview_gives_no_recommendation_when_the_top_group_is_too_small_a_share(monkeypatch):
    """A group of 2+ files exists, but it is 2 files out of a bundle a huge
    single file dominates -- excluding it would free almost nothing, so the
    note must not claim it "would free that room for the dropped files"
    (second-round review finding: a 0% share still claimed to help)."""
    files = ["schema.sql", "app/a.py", "app/b.py"]
    monkeypatch.setattr(product_intent, "bundle", lambda *a, **k: (
        "x", {"included": 3, "dropped": 60, "unreadable": 0,
             "files": files, "dropped_files": [f"z{i}.py" for i in range(60)],
             "file_chars": {"schema.sql": 300_000, "app/a.py": 100, "app/b.py": 100},
             "unmatched_patterns": []}))
    result = product_intent.preview(_args("ignored", codebase_budget=1))
    assert not any("--exclude" in note for note in result["notes"])
    assert not any("app/**" in note for note in result["notes"])
    assert any("large enough to free meaningful room" in note for note in result["notes"]), result["notes"]


def test_preview_recommends_a_pattern_exactly_at_the_meaningful_share_floor(monkeypatch):
    """MEANINGFUL_SHARE is 5%: a group at exactly that share is worth naming,
    one just under it is not -- the boundary itself, not just either side."""
    from crawl.core.drop_advice import MEANINGFUL_SHARE
    big_chars = 1900
    small_chars = round(big_chars * MEANINGFUL_SHARE / (1 - MEANINGFUL_SHARE))
    # Different extension on the big file, so the two small .py files don't
    # get merged into it by the extension-level candidate.
    file_chars = {"a/x.dat": big_chars, "small/x.py": small_chars // 2, "small/y.py": small_chars - small_chars // 2}
    files = list(file_chars)
    monkeypatch.setattr(product_intent, "bundle", lambda *a, **k: (
        "x", {"included": len(files), "dropped": 30, "unreadable": 0,
             "files": files, "dropped_files": [f"z{i}.py" for i in range(30)],
             "file_chars": file_chars, "unmatched_patterns": []}))
    result = product_intent.preview(_args("ignored", codebase_budget=1))
    assert any("--exclude" in note and "small/**" in note for note in result["notes"]), result["notes"]


def test_preview_names_no_pattern_when_display_would_mangle_it(monkeypatch):
    """printable() collapses whitespace, so a directory name holding a
    newline prints as a pattern that no longer matches the files its size
    was summed from. The broken pattern is never offered as a command; the
    note reports that a group exists but cannot be named safely instead of
    falsely claiming no such group exists (coderay-46b.15)."""
    hostile = "ev\nil"
    files = [f"{hostile}/a.py", f"{hostile}/b.rb"]
    monkeypatch.setattr(product_intent, "bundle", lambda *a, **k: (
        "x", {"included": 2, "dropped": 30, "unreadable": 0,
             "files": files, "dropped_files": [f"z{i}.py" for i in range(30)],
             "file_chars": {f: 500 for f in files}, "unmatched_patterns": []}))
    result = product_intent.preview(_args("ignored", codebase_budget=1))
    notes = " ".join(result["notes"])
    assert "would free that room" not in notes, result["notes"]   # not offered
    assert "cannot go in an --exclude pattern" in notes, result["notes"]


def test_preview_names_no_pattern_when_the_bundle_has_no_meaningful_group(tmp_path):
    """Past the threshold, but every included directory holds exactly one
    file -- no group of two exists to name. The else-branch, not a pattern."""
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "one.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "one.rb").write_text("y = 1\n", encoding="utf-8")
    (tmp_path / "zzz_more").mkdir()
    for i in range(30):
        (tmp_path / "zzz_more" / f"f{i}.py").write_text("y = 1\n" * 50, encoding="utf-8")
    repo = str(tmp_path)
    budget = _budget_covering(repo, "a/", "b/")
    result = product_intent.preview(_args(repo, codebase_budget=budget))
    assert any(f.startswith("zzz_more/") for f in result["dropped"])
    assert not any("--exclude" in note for note in result["notes"])
    # States the real gate (no group covers more than one file), not a size
    # claim the code never actually checked (PR review finding).
    assert any("covers more than a single file" in note for note in result["notes"])
    # coderay-46b.19: product-intent passes no cause, so its note still names
    # the budget -- the knob that moves its number, unlike tour's cap.
    assert any("dropped by the budget" in note for note in result["notes"])


def test_preview_gives_no_recommendation_below_the_significant_drop_threshold(tmp_path):
    """A handful of dropped files is the common case, not the one this advice
    is for."""
    repo = _drop_repo(tmp_path, n_more=5)
    budget = _budget_covering(repo, "aaa_big/", "src/")
    result = product_intent.preview(_args(repo, codebase_budget=budget))
    assert result["dropped"], "fixture must actually drop something to test this"
    assert not any("--exclude" in note for note in result["notes"])


def test_render_markdown_escapes_pipes_and_newlines_in_the_positioning_table_and_headlines():
    """coderay-q2r.55. A pipe or newline in a model-written cell breaks the
    table for every reader; a newline in a headline lets the next line pose as
    a heading of its own."""
    import json, pathlib
    from crawl.analyses.product_intent import render
    shared = json.loads((pathlib.Path(__file__).parent / "fixtures" / "golden" / "product-intent" / "shared.json").read_text())
    shared["positioning"]["dimensions"][0]["name"] = "Speed | Cost"
    comp = shared["positioning"]["competitors"][0]
    comp["name"] = "Acme|Corp"
    comp["cells"][0].update({"verdict": "Weak\nspot", "detail": "a | b"})
    shared["surprises"]["present"][0]["headline"] = "Fast\n# fake"
    shared["surprises"]["absent"][0]["headline"] = "None\nhere"
    md = render.render_markdown("repo", shared)
    table = [l for l in md.splitlines() if l.startswith("|")]
    pipes = [l.count("|") - l.count("\\|") for l in table]
    assert len(set(pipes)) == 1 and pipes[0] >= 3, table
    assert "### Fast # fake" in md and "\n# fake" not in md
    assert "### None here" in md


def test_render_markdown_keeps_quotes_and_list_items_inside_their_blocks():
    """A newline in the pitch, the pain, a sacrifice or a gain would end the
    blockquote or list item and let the rest become top-level markdown."""
    import json, pathlib
    from crawl.analyses.product_intent import render
    shared = json.loads((pathlib.Path(__file__).parent / "fixtures" / "golden" / "product-intent" / "shared.json").read_text())
    shared["variant"] = "Ship faster.\n# fake pitch"
    shared["pain"] = "Signups dropped.\n# fake pain"
    shared["positioning"]["sacrifices"][0] = "Breadth\n# fake sacrifice"
    shared["positioning"]["gains"][0] = "Depth\n# fake gain"
    md = render.render_markdown("repo", shared)
    assert "\n# fake" not in md
    assert "> Ship faster.\n> # fake pitch" in md and "> Signups dropped.\n> # fake pain" in md
    assert "- Breadth # fake sacrifice" in md and "- Depth # fake gain" in md


def test_render_html_keeps_a_headline_inside_its_div(tmp_path):
    """The HTML twin of the markdown headline: a newline in a model-written
    headline must not become a heading element planted inside the card."""
    import json, pathlib
    from crawl.analyses.product_intent import render
    shared = json.loads((pathlib.Path(__file__).parent / "fixtures" / "golden" / "product-intent" / "shared.json").read_text())
    shared["surprises"]["present"][0]["headline"] = "Fast\n# fake"
    html = render.render_html("repo", shared)
    assert "<h1>fake</h1>" not in html and "Fast # fake" in html


def test_render_html_names_the_actual_dimension_count(tmp_path):
    """coderay-q2r.51. The intro sentence hardcoded "Four dimensions" while
    normalize() accepts any count >= 3; the golden fixture has three."""
    import json, pathlib
    from crawl.analyses.product_intent import render
    shared = json.loads((pathlib.Path(__file__).parent / "fixtures" / "golden" / "product-intent" / "shared.json").read_text())
    assert len(shared["positioning"]["dimensions"]) == 3
    html = render.render_html("repo", shared)
    assert "Three dimensions that actually split the field." in html
    assert "Four dimensions" not in html


def test_render_html_names_five_dimensions_when_there_are_five(tmp_path):
    import json, pathlib
    from crawl.analyses.product_intent import render
    shared = json.loads((pathlib.Path(__file__).parent / "fixtures" / "golden" / "product-intent" / "shared.json").read_text())
    dims = shared["positioning"]["dimensions"]
    extra = [dict(dims[0], name=f"Extra {i}") for i in range(2)]
    shared["positioning"]["dimensions"] = dims + extra
    for c in shared["positioning"]["competitors"]:
        c["cells"] = c["cells"] + [dict(c["cells"][0]) for _ in range(2)]
    html = render.render_html("repo", shared)
    assert "Five dimensions that actually split the field." in html


# ---- coderay-46b.5: the preview names a pattern that matched nothing

def test_preview_names_a_pattern_that_matched_nothing(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("x = 1\n")
    args = argparse.Namespace(repo_path=str(tmp_path), include=["src/**", "pkg/**"],
                              exclude=[], codebase_budget=650_000)
    notes = product_intent.preview(args)["notes"]
    assert any("--include 'pkg/**' matched no file" in n for n in notes)


def _write(root, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


def test_bundle_spends_the_budget_on_top_level_files_then_code_then_docs_and_data(tmp_path):
    """agent-projects-c9oy. In walk order a data directory that sorts first
    (evals/ before src/) spent the whole budget, and the four extractions
    described the product from its fixtures without seeing its code."""
    from crawl.analyses.product_intent.nodes import bundle
    _write(tmp_path, {
        "README.md": "what it does\n",
        **{f"evals/e{i}.json": "x" * 200 for i in range(12)},
        "notes/plan.md": "y" * 200,
        "src/app.py": "print(1)\n", "src/cli.py": "print(2)\n",
    })
    _text, stats = bundle(str(tmp_path), max_chars=3000)
    assert stats["files"][:3] == ["README.md", os.path.join("src", "app.py"), os.path.join("src", "cli.py")]
    assert stats["dropped_files"] and all(f.startswith(("evals", "notes")) for f in stats["dropped_files"])


def test_bundle_spends_stylesheets_templates_and_schema_with_docs_not_code(tmp_path):
    """PR review. Only a programming language ranks as code: an assets/ of
    stylesheets sorting ahead of src/ would otherwise take the budget again."""
    from crawl.analyses.product_intent.nodes import bundle
    _write(tmp_path, {
        **{f"assets/s{i}.css": "a{}\n" * 60 for i in range(10)},
        "db/seed.sql": "insert;\n" * 30, "views/page.j2": "{{ x }}\n" * 30,
        "src/app.py": "print(1)\n",
    })
    _text, stats = bundle(str(tmp_path))
    assert stats["files"][0] == os.path.join("src", "app.py")


@pytest.mark.parametrize("big", ["package-lock.json", "src/generated.js"])
def test_bundle_spends_a_file_over_a_tenth_of_the_budget_last(tmp_path, big):
    """PR review. A root lockfile or a generated bundle is one file that can
    take most of the budget; whatever its kind, it waits for everything else."""
    from crawl.analyses.product_intent.nodes import bundle
    _write(tmp_path, {"README.md": "what it does\n", big: "z" * 400,
                      "src/app.py": "print(1)\n", "notes/plan.md": "y\n"})
    _text, stats = bundle(str(tmp_path), max_chars=2000)
    assert stats["files"][-1] == os.path.join(*big.split("/"))
    assert len(stats["files"]) == 4


def test_bundle_keeps_walk_order_inside_each_kind(tmp_path):
    from crawl.analyses.product_intent.nodes import bundle
    _write(tmp_path, {"b/z.py": "1\n", "a/y.py": "2\n", "b/x.md": "3\n", "a/w.md": "4\n"})
    _text, stats = bundle(str(tmp_path))
    assert stats["files"] == [os.path.join("a", "y.py"), os.path.join("b", "z.py"),
                              os.path.join("a", "w.md"), os.path.join("b", "x.md")]


def test_bundle_counts_a_file_gone_since_the_walk_as_unreadable(tmp_path, monkeypatch):
    """PR 202 review. Ranking stats every file before it is read; a file
    deleted after the walk listed it was counted unreadable by safe_read,
    and the stat must not turn that into an OSError that loses the run."""
    from crawl.analyses.product_intent import nodes
    _write(tmp_path, {"src/app.py": "print(1)\n"})
    gone = str(tmp_path / "src" / "gone.py")
    monkeypatch.setattr(nodes, "list_files",
                        lambda repo, **kw: [str(tmp_path / "src" / "app.py"), gone])
    _text, stats = nodes.bundle(str(tmp_path))
    assert stats["files"] == [os.path.join("src", "app.py")]
    assert stats["unreadable"] == 1
