import argparse
import os

import pytest

from crawl.analyses.tour import run
from crawl.core.runner import run_flow


def test_run_exits_with_message_when_repo_path_is_not_a_directory(tmp_path):
    args = argparse.Namespace(repo_path=str(tmp_path / "missing"), out=None,
                               instructions="beginner-tutorial", dry_run=False)
    with pytest.raises(SystemExit, match="is not a directory"):
        run(args)



# coderay-5wu.15: the codebase budget is settable from the command line and the
# environment. Flag over env over the constant.
def _parse(argv, monkeypatch, env=None):
    from crawl.analyses.tour import add_arguments
    monkeypatch.delenv("CODEBASE_BUDGET", raising=False)
    if env is not None:
        monkeypatch.setenv("CODEBASE_BUDGET", env)
    parser = argparse.ArgumentParser(prog="crawl tour")
    parser.add_argument("repo_path")
    add_arguments(parser)
    return parser.parse_args(["repo", *argv])


def test_codebase_budget_defaults_to_the_constant(monkeypatch):
    from crawl.analyses.tour import init_shared
    from crawl.analyses.tour.nodes import CODEBASE_BUDGET
    args = _parse([], monkeypatch)
    assert args.codebase_budget == CODEBASE_BUDGET
    assert init_shared(args)["codebase_budget"] == CODEBASE_BUDGET


def test_init_shared_carries_the_pattern_flags(monkeypatch):
    """The estimate tests reach this only through the crawl; pin it directly
    (coderay-46b.11)."""
    from crawl.analyses.tour import init_shared
    args = _parse(["--include", "src/**", "--exclude", "*.md", "--exclude", "vendor/"], monkeypatch)
    shared = init_shared(args)
    assert shared["include"] == ["src/**"]
    assert shared["exclude"] == ["*.md", "vendor/"]
    unfiltered = init_shared(_parse([], monkeypatch))
    assert unfiltered["include"] == [] and unfiltered["exclude"] == []


def test_an_empty_codebase_budget_env_var_means_unset(monkeypatch):
    """.env.example ships `CODEBASE_BUDGET=`; sourcing it exports the empty string,
    which the rest of the project reads as unset."""
    from crawl.analyses.tour.nodes import CODEBASE_BUDGET
    assert _parse([], monkeypatch, env="").codebase_budget == CODEBASE_BUDGET


def test_codebase_budget_env_var_applies_when_the_flag_is_absent(monkeypatch):
    assert _parse([], monkeypatch, env="2000000").codebase_budget == 2_000_000


def test_codebase_budget_flag_wins_over_the_env_var(monkeypatch):
    from crawl.analyses.tour import init_shared
    args = _parse(["--codebase-budget", "300"], monkeypatch, env="2000000")
    assert args.codebase_budget == 300
    assert init_shared(args)["codebase_budget"] == 300


def test_run_hands_the_parsed_budget_to_the_flow(tmp_path, monkeypatch):
    """The dry run reporting a budget is not the same as the real run using it."""
    import crawl.analyses.tour as tour

    class Stop(Exception):
        pass

    seen = {}

    def fake_run_flow(flow, shared, out, dump, log=None):
        seen.update(shared)
        raise Stop

    monkeypatch.setattr(tour, "resolve_provider_and_model", lambda: ("anthropic", "m"))
    monkeypatch.setattr(tour, "ensure_priced", lambda p, m: None)
    monkeypatch.setattr(tour, "run_flow", fake_run_flow)
    args = argparse.Namespace(repo_path=str(tmp_path), out=str(tmp_path / "o"),
                              instructions="beginner-tutorial", dry_run=False, codebase_budget=4242)
    with pytest.raises(Stop):
        run(args)
    assert seen["codebase_budget"] == 4242


@pytest.mark.parametrize("bad", ["abc", "1.5", "0", "-7"])
def test_codebase_budget_rejects_a_bad_value_at_parse_time(monkeypatch, capsys, bad):
    with pytest.raises(SystemExit) as e:
        _parse(["--codebase-budget", bad], monkeypatch)
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert "--codebase-budget" in err and "CODEBASE_BUDGET" in err and repr(bad) in err


def test_codebase_budget_rejects_a_bad_env_value_at_parse_time(monkeypatch, capsys):
    with pytest.raises(SystemExit) as e:
        _parse([], monkeypatch, env="lots")
    assert e.value.code == 2
    assert "CODEBASE_BUDGET" in capsys.readouterr().err


def test_run_keeps_the_run_state_when_a_tour_file_write_fails(tmp_path, monkeypatch, capsys):
    """coderay-5wu.4. After the flow returns, shared holds every paid result;
    a failed chapter or index write must leave run_state.json behind as a
    failed node would."""
    import json
    import crawl.analyses.tour as tour

    def fake_run_flow(flow, shared, out, dump, log=None):
        shared.update(selected_files=["a.py"], selection_reasoning="", abstractions=[{"name": "Engine"}],
                      relationships=[], order=[0], chapters=[{"name": "Engine"}], summary="s",
                      codebase="x" * 1000, symbol_graph=[{"from": "a.py", "to": "b.py"}])

    monkeypatch.setattr(tour, "resolve_provider_and_model", lambda: ("anthropic", "m"))
    monkeypatch.setattr(tour, "ensure_priced", lambda p, m: None)
    monkeypatch.setattr(tour, "run_flow", fake_run_flow)
    monkeypatch.setattr(tour, "write_chapter_files", lambda *a: None)
    monkeypatch.setattr(tour, "write_index_md", lambda *a: None)
    monkeypatch.setattr(tour, "write_index_html", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    out = tmp_path / "o"
    args = argparse.Namespace(repo_path=str(tmp_path), out=str(out), instructions="beginner-tutorial",
                              dry_run=False, codebase_budget=1_000_000)
    with pytest.raises(OSError, match="disk full"):
        run(args)
    state = json.loads((out / "run_state.json").read_text(encoding="utf-8"))
    assert state["chapters"] == [{"name": "Engine"}] and state["summary"] == "s"
    for key in ("codebase", "symbol_graph", "repo_path", "instructions", "codebase_budget"):
        assert key not in state, key
    assert f"Wrote partial run state to {out / 'run_state.json'}" in capsys.readouterr().err


def test_run_removes_a_stale_state_file_and_writes_none_on_success(tmp_path, monkeypatch):
    """The tour's output directory is the same run to run, so a state file from
    an earlier failure would sit beside fresh chapters and read as a failure."""
    import crawl.analyses.tour as tour

    def fake_run_flow(flow, shared, out, dump, log=None):
        shared.update(selected_files=[], selection_reasoning="", abstractions=[], relationships=[],
                      order=[], chapters=[], summary="s")

    monkeypatch.setattr(tour, "resolve_provider_and_model", lambda: ("anthropic", "m"))
    monkeypatch.setattr(tour, "ensure_priced", lambda p, m: None)
    monkeypatch.setattr(tour, "run_flow", fake_run_flow)
    for w in ("write_chapter_files", "write_index_md", "write_index_html"):
        monkeypatch.setattr(tour, w, lambda *a: None)
    out = tmp_path / "o"
    out.mkdir()
    (out / "run_state.json").write_text("{}", encoding="utf-8")
    args = argparse.Namespace(repo_path=str(tmp_path), out=str(out), instructions="beginner-tutorial",
                              dry_run=False, codebase_budget=1_000_000)
    run(args)
    assert not (out / "run_state.json").exists()


def test_sent_names_the_selected_files_and_the_previewed_ones():
    from crawl.analyses.tour import sent
    shared = {"selected_files": ["a.py"], "previewed_files": ["a.py", "b.py"], "codebase": "x"}
    assert sent(shared) == {"files": ["a.py"], "previewed_files": ["a.py", "b.py"]}


def test_run_writes_a_manifest_beside_the_tour(tmp_path, monkeypatch):
    import json
    import crawl.analyses.tour as tour

    def fake_run_flow(flow, shared, out, dump, log=None):
        shared.update(selected_files=["a.py"], previewed_files=["a.py", "b.py"], selection_reasoning="",
                      abstractions=[], relationships=[], order=[], chapters=[], summary="s")

    monkeypatch.setattr(tour, "resolve_provider_and_model", lambda: ("anthropic", "m"))
    monkeypatch.setattr(tour, "ensure_priced", lambda p, m: None)
    monkeypatch.setattr(tour, "run_flow", fake_run_flow)
    for w in ("write_chapter_files", "write_index_md", "write_index_html"):
        monkeypatch.setattr(tour, w, lambda *a: None)
    out = tmp_path / "o"
    args = argparse.Namespace(repo_path=str(tmp_path), out=str(out), instructions="beginner-tutorial",
                              dry_run=False, codebase_budget=1_000_000)
    run(args)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["analysis"] == "tour" and manifest["repo"] == tmp_path.name
    assert manifest["files"] == ["a.py"] and manifest["previewed_files"] == ["a.py", "b.py"]







# ---- coderay-46b.9 / PR #143 review: whose directory is being swept

def _tour_run(tmp_path, monkeypatch, out_flag, default_dir):
    """Drive run() to the write step with the flow faked, as the run_state
    tests above do."""
    import crawl.analyses.tour as tour

    def fake_run_flow(flow, shared, out, dump, log=None):
        shared.update(selected_files=[], selection_reasoning="", abstractions=[],
                      relationships=[], order=[], chapters=[], summary="s")

    monkeypatch.setattr(tour, "resolve_provider_and_model", lambda: ("anthropic", "m"))
    monkeypatch.setattr(tour, "ensure_priced", lambda p, m: None)
    monkeypatch.setattr(tour, "run_flow", fake_run_flow)
    monkeypatch.setattr(tour, "default_output_dir", lambda *a: str(default_dir))
    for w in ("write_chapter_files", "write_index_md", "write_index_html", "write_manifest"):
        monkeypatch.setattr(tour, w, lambda *a, **k: None)
    args = argparse.Namespace(repo_path=str(tmp_path), out=out_flag,
                              instructions="beginner-tutorial", dry_run=False,
                              codebase_budget=1_000_000)
    run(args)


def test_run_clears_an_earlier_runs_chapters_from_the_directory_crawl_named(tmp_path, monkeypatch, capsys):
    out = tmp_path / "o"
    out.mkdir()
    (out / "09_gone.md").write_text("from the run before", encoding="utf-8")

    _tour_run(tmp_path, monkeypatch, out_flag=None, default_dir=out)

    assert not (out / "09_gone.md").exists()
    assert "Removed 1 chapter file an earlier run left" in capsys.readouterr().out


def test_run_does_not_sweep_a_directory_the_user_chose(tmp_path, monkeypatch, capsys):
    """PR #143 review. 'NN_slug.md' is a shared namespace -- ADRs, numbered
    notes and tutorial steps use it -- so sweeping a --out the user gave would
    destroy their files, silently and beyond recovery. Crawl sweeps only the
    directory it named itself."""
    out = tmp_path / "adr"
    out.mkdir()
    (out / "0001_use_postgres.md").write_text("theirs", encoding="utf-8")
    (out / "01_getting_started.md").write_text("theirs", encoding="utf-8")

    _tour_run(tmp_path, monkeypatch, out_flag=str(out), default_dir=tmp_path / "unused")

    assert (out / "0001_use_postgres.md").read_text(encoding="utf-8") == "theirs"
    assert (out / "01_getting_started.md").read_text(encoding="utf-8") == "theirs"
    assert "Removed" not in capsys.readouterr().out


def test_run_clears_only_the_chapters_crawls_last_index_listed_in_a_chosen_out(tmp_path, monkeypatch, capsys):
    """coderay-2o3.7. Running a shorter tour into the same --out twice left the
    earlier chapters beside the new index. The previous index.md crawl wrote is
    the record of what it wrote, so only those go; the user's ADRs stay."""
    from crawl.analyses.tour.render import write_index_md
    out = tmp_path / "adr"
    out.mkdir()
    (out / "0001_use_postgres.md").write_text("theirs", encoding="utf-8")
    (out / "01_gone.md").write_text("from the run before", encoding="utf-8")
    write_index_md([{"name": "Gone", "filename": "01_gone.md", "content": ""}],
                   "repo", "beginner-tutorial", "s", "graph TD", str(out), "2026-12-01")

    _tour_run(tmp_path, monkeypatch, out_flag=str(out), default_dir=tmp_path / "unused")

    assert not (out / "01_gone.md").exists()
    assert (out / "0001_use_postgres.md").read_text(encoding="utf-8") == "theirs"
    assert "Removed 1 chapter file an earlier run left" in capsys.readouterr().out


def test_run_says_nothing_when_the_directory_held_no_earlier_chapters(tmp_path, monkeypatch, capsys):
    out = tmp_path / "o"
    out.mkdir()
    _tour_run(tmp_path, monkeypatch, out_flag=None, default_dir=out)
    assert "Removed" not in capsys.readouterr().out


# ---- coderay-189: the plain-text run log

def _tour_run_writing_a_log(tmp_path, monkeypatch, chapters, flow=None):
    """Drive run() with the flow and the writers faked, as the tests above do,
    and hand back the run.log it left."""
    import crawl.analyses.tour as tour

    def fake_run_flow(flow_, shared, out, dump, log=None):
        shared.update(selected_files=["a.py"], previewed_files=["a.py"], selection_reasoning="",
                      abstractions=[], relationships=[], order=[], chapters=chapters, summary="s")

    monkeypatch.setattr(tour, "resolve_provider_and_model", lambda: ("anthropic", "claude-x"))
    monkeypatch.setattr(tour, "ensure_priced", lambda p, m: None)
    monkeypatch.setattr(tour, "run_flow", flow or fake_run_flow)
    for w in ("write_chapter_files", "write_index_md", "write_index_html", "write_manifest"):
        monkeypatch.setattr(tour, w, lambda *a, **k: None)
    out = tmp_path / "o"
    args = argparse.Namespace(repo_path=str(tmp_path), out=str(out), instructions="beginner-tutorial",
                              dry_run=False, codebase_budget=1_000_000)
    return out, args


def test_run_writes_a_run_log_naming_the_target_the_output_and_the_chapters(tmp_path, monkeypatch):
    out, args = _tour_run_writing_a_log(
        tmp_path, monkeypatch, [{"name": "Engine"}, {"name": "Storage"}])
    run(args)
    log = (out / "run.log").read_text(encoding="utf-8")
    assert "crawl tour" in log
    assert str(tmp_path.resolve()) in log, "the target's full path, which manifest.json holds only the basename of"
    assert str(out) in log
    assert "beginner-tutorial" in log and "anthropic/claude-x" in log
    assert "1. Engine" in log and "2. Storage" in log


def test_run_log_carries_the_session_summary_the_run_printed(tmp_path, monkeypatch, capsys):
    """The cost breakdown is printed and otherwise gone; nothing else on disk
    records it."""
    out, args = _tour_run_writing_a_log(tmp_path, monkeypatch, [{"name": "Engine"}])
    run(args)
    printed = capsys.readouterr().out
    log = (out / "run.log").read_text(encoding="utf-8")
    assert "Total cost:" in log
    summary = printed[printed.index("Session"):].rstrip("\n")
    assert summary in log, "the log carries the same block the run printed, not a second wording"


def test_run_log_keeps_its_header_when_the_first_node_fails(tmp_path, monkeypatch):
    """run_state.json needs a result to write anything and manifest.json is
    only written on success, so a run that dies in SmartCrawl otherwise leaves
    an empty directory."""
    def dies(flow_, shared, out, dump, log=None):
        raise RuntimeError("no source files")

    out, args = _tour_run_writing_a_log(tmp_path, monkeypatch, [], flow=dies)
    with pytest.raises(RuntimeError, match="no source files"):
        run(args)
    log = (out / "run.log").read_text(encoding="utf-8")
    assert str(tmp_path.resolve()) in log and "beginner-tutorial" in log
    assert "Total cost:" not in log


def test_run_log_flattens_a_chapter_title_that_would_forge_a_line(tmp_path, monkeypatch):
    """A chapter title is LLM output written over repository text. One holding
    a newline would otherwise write its own line into the log."""
    out, args = _tour_run_writing_a_log(
        tmp_path, monkeypatch, [{"name": "Engine\nTotal cost:            $99.00"}])
    run(args)
    log = (out / "run.log").read_text(encoding="utf-8")
    assert "1. Engine Total cost: $99.00" in log
    assert sum(1 for line in log.splitlines() if line.startswith("Total cost:")) == 1


class _FlowThatDies:
    """A flow whose first node raises, driven through the real run_flow so the
    failure travels the path a run's does."""

    def __init__(self, why):
        self.why = why

    def run(self, shared):
        raise RuntimeError(self.why)


def _tour_run_that_dies(tmp_path, monkeypatch, why):
    import crawl.analyses.tour as tour

    out, args = _tour_run_writing_a_log(tmp_path, monkeypatch, [])
    monkeypatch.setattr(tour, "run_flow", run_flow)
    monkeypatch.setattr(tour, "build_flow", lambda: _FlowThatDies(why))
    return out, args


def test_run_log_says_the_run_failed_rather_than_stopping_mid_record(tmp_path, monkeypatch):
    """A log that ends at the header reads exactly like a run still going. The
    bead asks for a record on success or failure."""
    out, args = _tour_run_that_dies(tmp_path, monkeypatch, "the model returned nothing")
    with pytest.raises(RuntimeError):
        run(args)
    log = (out / "run.log").read_text(encoding="utf-8")
    assert "failed:" in log and "RuntimeError: the model returned nothing" in log


def test_run_log_says_the_run_failed_when_the_report_write_does(tmp_path, monkeypatch):
    """The second failure path: the flow returned and the chapters are paid
    for, and writing them out is what failed."""
    import crawl.analyses.tour as tour

    out, args = _tour_run_writing_a_log(tmp_path, monkeypatch, [{"name": "Engine"}])
    monkeypatch.setattr(tour, "write_index_html",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        run(args)
    assert "failed:" in (out / "run.log").read_text(encoding="utf-8")


def test_run_log_flattens_a_failure_message_that_would_forge_a_line(tmp_path, monkeypatch):
    """An error message carries model output and repository text."""
    out, args = _tour_run_that_dies(tmp_path, monkeypatch,
                                    "bad reply\nTotal cost:            $0.0000")
    with pytest.raises(RuntimeError):
        run(args)
    log = (out / "run.log").read_text(encoding="utf-8")
    assert "bad reply Total cost: $0.0000" in log
    assert not any(line.startswith("Total cost:") for line in log.splitlines())


def test_the_selection_share_the_docs_quote_is_the_one_target_count_asks_for():
    """The docs said the model picks '~0.1-2% of files'; target_count asks for
    5% of the manifest held between 20 and 50, which is 20% of a 100-file repo
    (coderay-46b.20). Each place now quotes the bounds the code uses."""
    import pathlib
    from crawl.analyses.tour.nodes import SmartCrawl, target_count
    low, high = target_count(0), target_count(10**9)
    phrase = f"{low} to {high} files"
    root = pathlib.Path(__file__).parent.parent
    for doc in ("CLAUDE.md", "AGENTS.md", "docs/analyses.md"):
        text = (root / doc).read_text(encoding="utf-8")
        assert "0.1-2%" not in text and phrase in text, doc
    assert phrase in SmartCrawl.__doc__


# ---- agent-projects-fqos: the tour's output folder and run.log

@pytest.mark.parametrize("below", ["", "new/tour"])
def test_run_takes_an_out_folder_that_is_a_link_or_below_one(tmp_path, monkeypatch, below):
    _, args = _tour_run_writing_a_log(tmp_path, monkeypatch, [{"name": "Engine"}])
    (tmp_path / "disk").mkdir()
    (tmp_path / "named").symlink_to(tmp_path / "disk")
    args.out = str(tmp_path / "named" / below)
    run(args)
    assert "Engine" in (tmp_path / "disk" / below / "run.log").read_text(encoding="utf-8")


def test_a_second_run_into_the_default_folder_replaces_what_the_first_left(tmp_path, monkeypatch):
    """Two whole runs with only the model faked, the second one shorter."""
    import json
    import crawl.analyses.tour as tour
    repo = tmp_path / "toy_repo"
    repo.mkdir()
    monkeypatch.chdir(tmp_path)

    def run_with(*names):
        def fake_run_flow(flow, shared, out, dump, log=None):
            shared.update(selected_files=names, previewed_files=[], selection_reasoning="",
                          abstractions=[{"name": n} for n in names], relationships=[], summary="s",
                          chapters=[{"name": n, "filename": f"{i:02d}_{n}.md", "content": n}
                                    for i, n in enumerate(names, 1)])
        monkeypatch.setattr(tour, "resolve_provider_and_model", lambda: ("anthropic", "m"))
        monkeypatch.setattr(tour, "ensure_priced", lambda p, m: None)
        monkeypatch.setattr(tour, "run_flow", fake_run_flow)
        run(argparse.Namespace(repo_path=str(repo), out=None, instructions="beginner-tutorial",
                               codebase_budget=1_000_000))

    out = tmp_path / "output" / "toy_repo-beginner-tutorial-tour"
    run_with("engine", "storage")
    assert (out / "02_storage.html").is_file()
    (out / "run_state.json").write_text("{}", encoding="utf-8")
    run_with("parser")

    assert sorted(p.name for p in out.iterdir()) == [
        "01_parser.html", "01_parser.md", "index.html", "index.md", "manifest.json", "run.log"]
    log = (out / "run.log").read_text(encoding="utf-8")
    assert "parser" in log and "engine" not in log and log.count("started:") == 1
    assert json.loads((out / "manifest.json").read_text(encoding="utf-8"))["files"] == ["parser"]


# ---- agent-projects-8c3n: the tour's folder stops being writable during the run

@pytest.mark.skipif(os.geteuid() == 0, reason="root writes to a read-only folder")
@pytest.mark.parametrize("cache, said", [("1", 1), ("0", 0)])
def test_a_tour_that_loses_its_folder_says_whether_saved_replies_can_be_reused(
        tmp_path, monkeypatch, capsys, cache, said):
    import crawl.analyses.tour as tour
    from crawl.core.files import write_text_atomic
    monkeypatch.setenv("LLM_CACHE", cache)
    out, args = _tour_run_writing_a_log(tmp_path, monkeypatch, [{"name": "Engine"}])

    def write_after_the_folder_closes(*a, **k):
        out.chmod(0o500)
        write_text_atomic(str(out / "index.html"), "a report")

    monkeypatch.setattr(tour, "write_index_html", write_after_the_folder_closes)
    try:
        with pytest.raises(PermissionError, match="index.html"):
            run(args)
    finally:
        out.chmod(0o700)

    err = capsys.readouterr().err
    assert "the partial run state could not be written" in err
    assert err.count("Replies saved in the response cache can be reused: run the same command with "
                     "--out naming another folder.\n") == said


def test_run_asks_for_an_unpriced_models_price_before_the_flow(tmp_path, monkeypatch):
    import crawl.analyses.tour as tour
    from crawl.core import pricing
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_MODEL", "no-such-model-x1")
    asked = []
    monkeypatch.setattr(pricing, "prompt_for_pricing", lambda *pair: asked.append(pair))

    class Stop(Exception):
        pass

    def fake_run_flow(*args):
        assert asked == [("anthropic", "no-such-model-x1")]
        raise Stop

    monkeypatch.setattr(tour, "run_flow", fake_run_flow)
    with pytest.raises(Stop):
        run(argparse.Namespace(repo_path=str(tmp_path), out=str(tmp_path / "o"),
                               instructions="beginner-tutorial", codebase_budget=1_000_000))
