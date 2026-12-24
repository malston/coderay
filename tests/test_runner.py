import contextlib
import errno
import io
import json
import os
import stat
import subprocess
import sys
import textwrap
import types

import pytest

from crawl.analyses import ANALYSES
from crawl.core.redact import Counts
from crawl.core.render import Section, Theme, render_html, render_markdown
from crawl.core.runner import keeping_results, report_redactions, run_analysis, run_flow


@pytest.fixture(autouse=True)
def _a_priced_provider(monkeypatch):
    """run_analysis resolves the provider before the flow, to ask for an
    unpriced model's price (PR 194 review). These tests fake the flow and need
    no key, but resolving one does: a provider with a priced default model."""
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)


def test_run_flow_dumps_state_and_reraises_on_failure():
    class FailingFlow:
        def run(self, shared):
            raise RuntimeError("boom")

    dumped = {}

    def dump_state(shared, out_dir):
        dumped["shared"], dumped["out_dir"] = shared, out_dir
        return "/tmp/run_state.json"

    with pytest.raises(RuntimeError):
        run_flow(FailingFlow(), {"x": 1}, "/tmp", dump_state)

    assert dumped == {"shared": {"x": 1}, "out_dir": "/tmp"}


def test_run_flow_does_not_call_dump_state_on_success():
    class OkFlow:
        def run(self, shared):
            pass

    calls = []
    run_flow(OkFlow(), {}, "/tmp", lambda *a: calls.append(a))
    assert calls == []


class _Args:
    def __init__(self, repo_path, out=None):
        self.repo_path = repo_path
        self.out = out


def _fake_analysis(env_defaults_dict=None, record=None):
    class Flow:
        def run(self, shared):
            shared["body_md"] = "### A\ntext"
            if record is not None:
                record["max_tokens"] = os.environ.get("LLM_MAX_OUTPUT_TOKENS")

    class Analysis:
        NAME = "demo"
        SECTIONS = [Section("01", "Only", "note", "rail", 400, "body_md")]
        THEME = Theme(
            title_suffix="demo", eyebrow="Demo", accent="#000", accent_soft="#eee",
            hero_from="#111", hero_to="#222", eyebrow_color="#333", eyebrow_bar="#444",
            sub_color="#555", card_top_from="#666",
            subtitle=lambda sh: "sub", footer=lambda sh: "foot",
            md_preamble=lambda sh: "")
        init_shared = staticmethod(lambda args: {"repo_path": args.repo_path})
        build_flow = staticmethod(Flow)
        sent = staticmethod(lambda shared: {"files": []})

    Analysis.INPUT_KEYS = frozenset()
    if env_defaults_dict:
        Analysis.ENV_DEFAULTS = env_defaults_dict
    return Analysis


def test_report_redactions_prints_breakdown(capsys):
    c = Counts()
    c.bump("aws-key")
    c.bump("aws-key")
    c.bump("github-token")
    report_redactions({"redactions": c})
    out = capsys.readouterr().out
    assert "Redacted 3 secrets" in out
    assert "2 aws-key, 1 github-token" in out


def test_report_redactions_silent_when_none(capsys):
    report_redactions({"redactions": Counts()})
    assert capsys.readouterr().out == ""


def test_report_redactions_missing_key_is_safe(capsys):
    report_redactions({})
    assert capsys.readouterr().out == ""


def test_run_analysis_writes_both_index_files(tmp_path):
    out = tmp_path / "out"
    run_analysis(_fake_analysis(), _Args(str(tmp_path), out=str(out)))
    assert (out / "index.html").read_text(encoding="utf-8").startswith("<!doctype html>")
    assert (out / "index.md").read_text(encoding="utf-8").startswith("# ")


def test_run_analysis_defaults_the_output_dir_to_cwd_output(tmp_path, monkeypatch):
    repo = tmp_path / "toy_repo"
    repo.mkdir()
    monkeypatch.chdir(tmp_path)
    out = run_analysis(_fake_analysis(), _Args(str(repo)))
    assert out == os.path.join(str(tmp_path), "output", "toy_repo-demo")
    assert os.path.isfile(os.path.join(out, "index.html"))


def _usage_record(label):
    return {"provider": "anthropic", "model": "claude-sonnet-5",
            "input_tokens": 100, "output_tokens": 10,
            "cache_read_tokens": 0, "cache_write_tokens": 0,
            "duration_s": 1.0, "cached": False, "label": label}


def test_run_analysis_prints_a_session_summary_of_its_own_calls(tmp_path, monkeypatch, capsys):
    """run_analysis does not reset the usage list, so a call made before it
    started must stay out of its summary, as it stays out of its manifest."""
    call_llm = sys.modules["crawl.core.call_llm"]  # the package re-exports a function by this name
    monkeypatch.setattr(call_llm, "_usage_log", [_usage_record("an-earlier-run")])

    class Flow:
        def run(self, shared):
            call_llm._usage_log.append(_usage_record("this-run"))
            shared["body_md"] = "### A\ntext"

    analysis = _fake_analysis()
    analysis.build_flow = staticmethod(Flow)
    run_analysis(analysis, _Args(str(tmp_path), out=str(tmp_path / "o")))

    out = capsys.readouterr().out
    assert "Session\nTotal cost:            $0.0003" in out
    assert "this-run" in out
    assert "an-earlier-run" not in out


def test_run_analysis_applies_env_defaults_during_the_flow(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_MAX_OUTPUT_TOKENS", raising=False)
    before = os.environ.get("LLM_MAX_OUTPUT_TOKENS")
    record = {}
    analysis = _fake_analysis({"LLM_MAX_OUTPUT_TOKENS": "32768"}, record)
    run_analysis(analysis, _Args(str(tmp_path), out=str(tmp_path / "o")))
    assert record["max_tokens"] == "32768"
    assert os.environ.get("LLM_MAX_OUTPUT_TOKENS") == before


def test_run_analysis_creates_the_output_dir_before_the_flow_runs(tmp_path):
    out = tmp_path / "o"
    seen = {}

    class Flow:
        def run(self, shared):
            seen["existed"] = out.is_dir()
            shared["body_md"] = "### A\nt"

    analysis = _fake_analysis()
    analysis.build_flow = staticmethod(Flow)
    run_analysis(analysis, _Args(str(tmp_path), out=str(out)))
    assert seen["existed"] is True


def test_run_analysis_writes_utf8_output_under_the_c_locale(tmp_path):
    """A monkeypatched locale does not reproduce this: index.md/index.html
    must open for writing with an explicit encoding, or a real C-locale
    process (the container/CI default) raises UnicodeEncodeError after every
    LLM call in the run has already been paid for."""
    out = tmp_path / "out"
    script = tmp_path / "run_it.py"
    script.write_text(textwrap.dedent(f"""
        from crawl.core.render import Section, Theme
        from crawl.core.runner import run_analysis

        class Flow:
            def run(self, shared):
                shared["body_md"] = "### A\\ntext with an em dash \\u2014 end"

        class Analysis:
            NAME = "demo"
            SECTIONS = [Section("01", "Only", "note", "rail", 400, "body_md")]
            THEME = Theme(
                title_suffix="demo", eyebrow="Demo", accent="#000", accent_soft="#eee",
                hero_from="#111", hero_to="#222", eyebrow_color="#333", eyebrow_bar="#444",
                sub_color="#555", card_top_from="#666",
                subtitle=lambda sh: "sub", footer=lambda sh: "foot",
                md_preamble=lambda sh: "")
            init_shared = staticmethod(lambda args: {{"repo_path": args.repo_path}})
            build_flow = staticmethod(Flow)
            sent = staticmethod(lambda shared: {{"files": []}})

        class Args:
            repo_path = {str(tmp_path)!r}
            out = {str(out)!r}

        run_analysis(Analysis, Args())
        """), encoding="utf-8")
    env = dict(os.environ, LC_ALL="C", LANG="C", PYTHONUTF8="0")
    result = subprocess.run(
        [sys.executable, str(script)], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "—" in (out / "index.md").read_text(encoding="utf-8")


def test_run_flow_dumps_state_when_a_node_exits_deliberately():
    """coderay-q2r.46: a truncated chapter exits the run via SystemExit so
    the node does not retry it; the partial state must still be written."""
    class ExitingFlow:
        def run(self, shared):
            raise SystemExit("cap too low")

    dumped = {}
    with pytest.raises(SystemExit):
        run_flow(ExitingFlow(), {"x": 1}, "/tmp", lambda s, o: dumped.setdefault("s", s) and "/tmp/x")
    assert dumped == {"s": {"x": 1}}


def test_write_report_is_the_one_place_index_files_are_written(tmp_path):
    """run_analysis and scripts/regen_golden.py both write index.md and
    index.html through this helper, so a fixture and a real run cannot drift."""
    from crawl.core.runner import write_report
    analysis = _fake_analysis()
    out = write_report(analysis, "toy", {"x": 1}, tmp_path / "out")
    assert out == tmp_path / "out"
    assert (tmp_path / "out" / "index.md").read_text(encoding="utf-8") == render_markdown(analysis, "toy", {"x": 1})
    assert (tmp_path / "out" / "index.html").read_text(encoding="utf-8") == render_html(analysis, "toy", {"x": 1})


def _failing_analysis(fail=RuntimeError("boom"), produce=True):
    """The first node stores the bundle, as every real analysis does, so the
    skip set must come from the analysis's declared INPUT_KEYS, not from what
    init_shared happened to set."""
    class FailingFlow:
        def run(self, shared):
            shared["codebase"] = "x" * 1000
            if produce:
                shared["pipeline_md"] = "paid prose"
                shared["odd"] = {"a-set"}
            raise fail

    analysis = _fake_analysis()
    analysis.INPUT_KEYS = frozenset({"codebase"})
    analysis.build_flow = staticmethod(FailingFlow)
    return analysis


def test_run_analysis_writes_partial_state_when_a_later_node_fails(tmp_path, capsys):
    """coderay-q2r.49. Every earlier LLM result is in `shared` when a late node
    exhausts its retries; the user paid for it and must get it back. The
    pipeline's inputs are not results: the source bundle is left out, since it
    is free to regenerate and can be most of a megabyte."""
    out = tmp_path / "out"
    with pytest.raises(RuntimeError):
        run_analysis(_failing_analysis(), _Args(str(tmp_path), out=str(out)))
    state = json.loads((out / "run_state.json").read_text(encoding="utf-8"))
    assert state["pipeline_md"] == "paid prose"
    assert "a-set" in state["odd"]
    assert "codebase" not in state and "repo_path" not in state
    assert not (out / "index.html").exists() and not (out / "index.md").exists()
    assert f"Wrote partial run state to {out / 'run_state.json'}" in capsys.readouterr().err


def test_a_failing_dump_keeps_the_pipeline_error_and_leaves_no_half_written_file(tmp_path, monkeypatch, capsys):
    """If the state file cannot be written, the traceback the user reads must
    still end in the pipeline's own error, the notice must say the state was
    lost, and no truncated run_state.json may pass for partial state."""
    import crawl.core.runner as runner
    out = tmp_path / "out"
    monkeypatch.setattr(runner.json, "dumps", lambda *a, **k: (_ for _ in ()).throw(TypeError("unserializable")))
    with pytest.raises(RuntimeError, match="boom"):
        run_analysis(_failing_analysis(), _Args(str(tmp_path), out=str(out)))
    assert not (out / "run_state.json").exists()
    assert "partial run state could not be written" in capsys.readouterr().err


def test_a_later_successful_run_removes_the_stale_state_file(tmp_path):
    """The default output dir is deterministic, so a state file from an earlier
    failure would sit beside a fresh index.html and read as a second failure."""
    out = tmp_path / "out"
    with pytest.raises(RuntimeError):
        run_analysis(_failing_analysis(), _Args(str(tmp_path), out=str(out)))
    assert (out / "run_state.json").exists()
    run_analysis(_fake_analysis(), _Args(str(tmp_path), out=str(out)))
    assert (out / "index.html").exists() and not (out / "run_state.json").exists()


def test_a_failure_before_any_result_writes_no_state_file(tmp_path, capsys):
    """Every analysis has a pre-flight guard that raises before the first LLM
    call. With nothing produced there is nothing to keep, so no run_state.json
    and no partial-state notice above the real diagnostic."""
    out = tmp_path / "out"
    with pytest.raises(RuntimeError):
        run_analysis(_failing_analysis(produce=False), _Args(str(tmp_path), out=str(out)))
    assert not (out / "run_state.json").exists()
    assert "partial run state" not in capsys.readouterr().err


def test_run_analysis_writes_partial_state_when_the_report_write_fails(tmp_path, monkeypatch, capsys):
    """coderay-5wu.4. After the flow succeeds `shared` holds every paid result;
    a renderer bug or a full disk while writing index.html must not lose them
    one step after the flow's own failure would have kept them."""
    import crawl.core.runner as runner
    monkeypatch.setattr(runner, "render_html", lambda *a: (_ for _ in ()).throw(KeyError("evidence")))
    out = tmp_path / "out"
    with pytest.raises(KeyError, match="evidence"):
        run_analysis(_fake_analysis(), _Args(str(tmp_path), out=str(out)))
    state = json.loads((out / "run_state.json").read_text(encoding="utf-8"))
    assert state == {"body_md": "### A\ntext"}
    assert f"Run failed. Wrote partial run state to {out / 'run_state.json'}" in capsys.readouterr().err


def test_an_interrupt_keeps_the_results_and_still_propagates(capsys):
    """coderay-5wu.2 (Mark's call): Ctrl-C on chapter 9 of 10 has paid for
    eight chapters. Dump them, say so, and re-raise so the interrupt exits
    the process the way an interrupt does."""
    def step():
        raise KeyboardInterrupt

    dumped = {}

    def dump_state(shared, out_dir):
        dumped["shared"], dumped["out_dir"] = shared, out_dir
        return "/tmp/x"

    with pytest.raises(KeyboardInterrupt):
        keeping_results(step, {}, "/tmp", dump_state)
    assert dumped == {"shared": {}, "out_dir": "/tmp"}
    assert "Run interrupted. Wrote partial run state to /tmp/x" in capsys.readouterr().err


def test_an_interrupt_whose_dump_fails_still_propagates_and_says_the_state_was_lost(tmp_path, monkeypatch, capsys):
    import crawl.core.runner as runner
    out = tmp_path / "out"
    monkeypatch.setattr(runner.json, "dumps", lambda *a, **k: (_ for _ in ()).throw(TypeError("unserializable")))
    with pytest.raises(KeyboardInterrupt):
        run_analysis(_failing_analysis(fail=KeyboardInterrupt()), _Args(str(tmp_path), out=str(out)))
    assert not (out / "run_state.json").exists()
    assert "Run interrupted, and the partial run state could not be written" in capsys.readouterr().err


# coderay-3eu: a successful run records what left the machine.
def test_run_analysis_writes_a_manifest_of_what_was_sent(tmp_path):
    analysis = _fake_analysis()
    analysis.sent = staticmethod(lambda shared: {"files": ["a.py", "b.py"]})
    out = tmp_path / "out"
    run_analysis(analysis, _Args(str(tmp_path), out=str(out)))
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["analysis"] == "demo" and manifest["repo"] == tmp_path.name
    assert manifest["files"] == ["a.py", "b.py"]
    assert manifest["generated_at"].endswith("+00:00")
    assert manifest["llm"] == []  # no call_llm ran in this fake


def test_a_failed_run_writes_no_manifest(tmp_path):
    out = tmp_path / "out"
    with pytest.raises(RuntimeError):
        run_analysis(_failing_analysis(), _Args(str(tmp_path), out=str(out)))
    assert not (out / "manifest.json").exists()


def test_the_manifest_lists_this_runs_provider_and_model_pairs_once_each(tmp_path):
    import importlib
    llm = importlib.import_module("crawl.core.call_llm")  # crawl.core re-exports a function of that name
    llm._record_usage("gemini", "stale-from-an-earlier-run", 1, 1, 0, 0, 0.0, False)

    class Flow:
        def run(self, shared):
            shared["body_md"] = "### A\ntext"
            llm._record_usage("openai", "n", 1, 1, 0, 0, 0.0, False)
            llm._record_usage("anthropic", "m", 1, 1, 0, 0, 0.0, False)
            llm._record_usage("anthropic", "m", 1, 1, 0, 0, 0.0, True)

    analysis = _fake_analysis()
    analysis.build_flow = staticmethod(Flow)
    out = tmp_path / "out"
    run_analysis(analysis, _Args(str(tmp_path), out=str(out)))
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["llm"] == [{"provider": "anthropic", "model": "m"}, {"provider": "openai", "model": "n"}]


def test_a_rerun_that_fails_leaves_no_earlier_manifest_behind(tmp_path):
    """The output directory is the same run to run; a manifest from an earlier
    successful run beside a fresh run_state.json would describe the wrong run."""
    out = tmp_path / "out"
    run_analysis(_fake_analysis(), _Args(str(tmp_path), out=str(out)))
    assert (out / "manifest.json").exists()
    with pytest.raises(RuntimeError):
        run_analysis(_failing_analysis(), _Args(str(tmp_path), out=str(out)))
    assert not (out / "manifest.json").exists()


def test_the_manifest_separates_live_calls_from_cache_hits(tmp_path):
    """A rerun served from the LLM disk cache sends nothing; the manifest must
    not read like a live run."""
    import importlib
    llm = importlib.import_module("crawl.core.call_llm")

    class Flow:
        def run(self, shared):
            shared["body_md"] = "### A\ntext"
            llm._record_usage("anthropic", "m", 0, 0, 0, 0, 0.0, True)
            llm._record_usage("anthropic", "m", 0, 0, 0, 0, 0.0, True)

    analysis = _fake_analysis()
    analysis.build_flow = staticmethod(Flow)
    out = tmp_path / "out"
    run_analysis(analysis, _Args(str(tmp_path), out=str(out)))
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["llm"] == [] and manifest["cached_calls"] == 2


def test_an_interrupt_inside_the_dump_write_leaves_no_state_file_and_no_temporary(tmp_path, monkeypatch, capsys):
    """coderay-5wu.23, the bead's own scene: a second Ctrl-C lands while the
    state is being written. The write is atomic, so nothing partial remains;
    the second interrupt propagates over the first and no notice prints."""
    import crawl.core.files as files

    class Interrupted:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def write(self, text): raise KeyboardInterrupt

    monkeypatch.setattr(files.os, "fdopen", lambda fd, *a, **k: (files.os.close(fd), Interrupted())[1])
    out = tmp_path / "out"
    with pytest.raises(KeyboardInterrupt):
        run_analysis(_failing_analysis(), _Args(str(tmp_path), out=str(out)))
    assert not (out / "run_state.json").exists()
    assert list(out.iterdir()) == []
    assert "run state" not in capsys.readouterr().err


# ---- coderay-189: the plain-text run log

def test_open_run_log_writes_the_header_before_anything_else_runs(tmp_path):
    from crawl.core.runner import open_run_log

    path = open_run_log(str(tmp_path), "crawl tour\ntarget:  /somewhere")
    assert path == str(tmp_path / "run.log")
    assert (tmp_path / "run.log").read_text(encoding="utf-8") == "crawl tour\ntarget:  /somewhere\n"


def test_open_run_log_replaces_the_log_an_earlier_run_left(tmp_path):
    """The default output directory is the same run to run, so an earlier
    run's log would sit beside this run's report and read as this one's."""
    from crawl.core.runner import open_run_log

    (tmp_path / "run.log").write_text("an earlier run\n", encoding="utf-8")
    open_run_log(str(tmp_path), "crawl tour")
    assert (tmp_path / "run.log").read_text(encoding="utf-8") == "crawl tour\n"


def test_open_run_log_says_so_on_stderr_and_returns_none_when_it_cannot_write(tmp_path, capsys):
    from crawl.core.runner import open_run_log

    assert open_run_log(str(tmp_path / "missing"), "crawl tour") is None
    assert "run log" in capsys.readouterr().err


def test_append_run_log_adds_a_line_and_keeps_what_is_there(tmp_path):
    from crawl.core.runner import append_run_log, open_run_log

    path = open_run_log(str(tmp_path), "crawl tour")
    append_run_log(path, "chapters:")
    append_run_log(path, "  1. Engine")
    assert (tmp_path / "run.log").read_text(encoding="utf-8") == "crawl tour\nchapters:\n  1. Engine\n"


def test_append_run_log_does_nothing_without_a_log(tmp_path):
    from crawl.core.runner import append_run_log

    append_run_log(None, "chapters:")
    assert list(tmp_path.iterdir()) == []


def test_append_run_log_says_so_on_stderr_when_the_write_fails(tmp_path, capsys):
    """The run's paid results are already on disk by the time anything is
    appended, so the append cannot abort the run -- but losing the cost record
    silently is the thing this log exists to prevent."""
    from crawl.core.runner import append_run_log

    append_run_log(str(tmp_path / "missing" / "run.log"), "Total cost: $1.00")
    assert "run log" in capsys.readouterr().err


def test_run_analysis_asks_for_an_unpriced_models_price_before_the_flow(tmp_path, monkeypatch):
    """PR 194 review. The Session summary prints a cost for every analysis
    now, and tour asks for an unpriced model's price before its first call;
    run_analysis printed `unknown` instead, without ever asking."""
    from crawl.core import pricing
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_MODEL", "no-such-model-x1")
    asked = []
    monkeypatch.setattr(pricing, "prompt_for_pricing", lambda provider, model: asked.append((provider, model)))

    analysis = _fake_analysis()
    ran_after = []

    class Flow:
        def run(self, shared):
            ran_after.append(list(asked))
            shared["body_md"] = "### A\ntext"

    analysis.build_flow = staticmethod(Flow)
    run_analysis(analysis, _Args(str(tmp_path), out=str(tmp_path / "o")))
    assert ran_after == [[("openai", "no-such-model-x1")]]


def test_run_analysis_warns_about_an_unguarded_model_once_per_run(tmp_path, monkeypatch):
    """coderay-6dl. The 'no input ceiling recorded' warning prints once per
    (provider, model), remembered in a set only reset_usage cleared, and
    run_analysis never calls reset_usage, so in an embedding process runs
    after the first said nothing. Each run now starts with the set empty,
    while the usage log is left alone."""
    call_llm = sys.modules["crawl.core.call_llm"]
    monkeypatch.setattr(call_llm, "_unguarded_reported", {("anthropic", "earlier-run-model")})
    monkeypatch.setattr(call_llm, "_usage_log", [_usage_record("an-earlier-run")])
    seen = {}

    class Flow:
        def run(self, shared):
            seen["reported"] = set(call_llm._unguarded_reported)
            seen["usage"] = len(call_llm._usage_log)
            shared["body_md"] = "### A\ntext"

    analysis = _fake_analysis()
    analysis.build_flow = staticmethod(Flow)
    run_analysis(analysis, _Args(str(tmp_path), out=str(tmp_path / "o")))
    assert seen == {"reported": set(), "usage": 1}


def test_reset_usage_lets_an_unguarded_model_warn_again(monkeypatch):
    """tour's run starts with reset_usage rather than run_analysis, so the
    per-run warning depends on it clearing the set too (coderay-6dl)."""
    call_llm = sys.modules["crawl.core.call_llm"]
    monkeypatch.setattr(call_llm, "_unguarded_reported", {("anthropic", "x")})
    monkeypatch.setattr(call_llm, "_usage_log", [])
    call_llm.reset_usage()
    assert call_llm._unguarded_reported == set()


# ---- coderay-ful.6 review: a run that stops after a paid call still says so

def _paid_then_stopped(reason="No route/surface text to send."):
    import importlib
    llm = importlib.import_module("crawl.core.call_llm")

    class Flow:
        def run(self, shared):
            shared["pattern_paths_sent"] = ["api/users.py"]
            llm._record_usage("anthropic", "m", 1200, 40, 0, 0, 0.0, False)
            raise SystemExit(reason)

    analysis = _fake_analysis()
    analysis.build_flow = staticmethod(Flow)
    analysis.sent = staticmethod(lambda shared: {"files": [], "paths_listed": shared["pattern_paths_sent"]})
    return analysis


def test_a_run_that_stops_after_a_paid_call_writes_the_manifest_and_the_cost(tmp_path, capsys):
    """The pattern fallback can stop after its call; a stop used to cost
    nothing, and the runner wrote the manifest and the cost only on success."""
    out = tmp_path / "out"
    with pytest.raises(SystemExit, match="No route/surface text"):
        run_analysis(_paid_then_stopped(), _Args(str(tmp_path), out=str(out)))
    # Under its own name: beside an earlier run's index.html in a reused
    # --out, a manifest.json would read as that run's (PR review).
    assert not (out / "manifest.json").exists()
    manifest = json.loads((out / "manifest.stopped.json").read_text(encoding="utf-8"))
    assert manifest["paths_listed"] == ["api/users.py"]
    assert manifest["stopped_early"] is True
    assert manifest["llm"] == [{"provider": "anthropic", "model": "m"}]
    assert "Total cost:" in capsys.readouterr().out


def test_a_run_that_stops_before_any_call_still_writes_no_manifest(tmp_path, capsys):
    out = tmp_path / "out"
    with pytest.raises(RuntimeError):
        run_analysis(_failing_analysis(), _Args(str(tmp_path), out=str(out)))
    assert not (out / "manifest.json").exists()
    assert "Total cost:" not in capsys.readouterr().out


def test_the_next_run_clears_a_stopped_manifest(tmp_path):
    out = tmp_path / "out"
    with pytest.raises(SystemExit):
        run_analysis(_paid_then_stopped(), _Args(str(tmp_path), out=str(out)))
    run_analysis(_fake_analysis(), _Args(str(tmp_path), out=str(out)))
    assert not (out / "manifest.stopped.json").exists() and (out / "manifest.json").exists()


# ---- agent-projects-fqos: a run's output folder and logs

def _tree(root):
    """Every path below `root`, with the text of each file."""
    return {str(p.relative_to(root)): p.read_text(encoding="utf-8") if p.is_file() else None
            for p in sorted(root.rglob("*"))}


@pytest.fixture
def in_a_repo(tmp_path, monkeypatch):
    """A git repository as the working directory, a fake key, and a provider
    SDK that records being reached instead of calling anything. Returns the
    repository and that record."""
    repo = tmp_path / "work" / "toy_repo"
    repo.mkdir(parents=True)
    (repo / "server.py").write_text("def handler():\n    return 1\n", encoding="utf-8")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
           "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "first"]):
        subprocess.run([*git, *args], check=True)

    reached = []

    class Anthropic:
        def __init__(self, *a, **k):
            reached.append("anthropic")
            raise SystemExit("a model call was made")

    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=Anthropic))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("LLM_CACHE", "0")
    monkeypatch.chdir(repo)
    return repo, reached


def _default_folder_name(analysis):
    return "toy_repo-beginner-tutorial-tour" if analysis == "tour" else f"toy_repo-{analysis}"


def _crawl(monkeypatch, *argv):
    from crawl import cli
    monkeypatch.setattr(sys, "argv", ["crawl", *argv])
    cli.main()


@pytest.mark.parametrize("linked", ["output", "the folder inside it"])
@pytest.mark.parametrize("analysis", list(ANALYSES))
def test_a_run_stops_when_a_default_output_folder_is_a_symlink(
        in_a_repo, tmp_path, monkeypatch, analysis, linked):
    repo, reached = in_a_repo
    monkeypatch.setenv("CRAWL_PROMPT_LOG", "1")
    elsewhere = tmp_path / "elsewhere"
    inner = _default_folder_name(analysis)
    if linked == "output":
        link, filled = repo / "output", elsewhere / inner
    else:
        (repo / "output").mkdir()
        link, filled = repo / "output" / inner, elsewhere
    filled.mkdir(parents=True)
    for name in ("keep.txt", "manifest.json", "run_state.json", "01_keep.md",
                 "run.log", "prompt_log.jsonl"):
        (filled / name).write_text("keep", encoding="utf-8")
    link.symlink_to(elsewhere)
    before = _tree(elsewhere)

    with pytest.raises(SystemExit) as stop:
        _crawl(monkeypatch, analysis, ".")

    assert _tree(elsewhere) == before
    assert str(stop.value) == (
        f"crawl: {os.path.join(os.getcwd(), link.relative_to(repo))} is a symlink, and crawl does "
        "not follow one to its default output folder. If you made it, name the folder with --out.")
    assert reached == []


@pytest.mark.parametrize("linked", ["output", "output/toy_repo-demo"])
def test_a_dangling_link_at_a_default_output_folder_stops_the_run_too(tmp_path, monkeypatch, linked):
    repo = tmp_path / "toy_repo"
    repo.mkdir()
    monkeypatch.chdir(tmp_path)
    link = tmp_path / linked
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(tmp_path / "nowhere")

    with pytest.raises(SystemExit, match="is a symlink, and crawl does not follow one"):
        run_analysis(_fake_analysis(), _Args(str(repo)))

    assert not (tmp_path / "nowhere").exists()


def test_a_link_to_a_folder_in_the_same_working_directory_stops_the_run(tmp_path, monkeypatch):
    repo = tmp_path / "toy_repo"
    repo.mkdir()
    (tmp_path / "reports").mkdir()
    monkeypatch.chdir(tmp_path)
    (tmp_path / "output").symlink_to("reports")

    with pytest.raises(SystemExit, match="name the folder with --out"):
        run_analysis(_fake_analysis(), _Args(str(repo)))

    assert list((tmp_path / "reports").iterdir()) == []


def test_the_symlink_stop_is_one_line_whatever_the_folder_is_called(tmp_path, monkeypatch):
    repo = tmp_path / "toy\nrepo\x1b[2J"
    repo.mkdir()
    (tmp_path / "output").mkdir()
    (tmp_path / "reports").mkdir()
    monkeypatch.chdir(tmp_path)
    (tmp_path / "output" / f"{repo.name}-demo").symlink_to(tmp_path / "reports")

    with pytest.raises(SystemExit) as stop:
        run_analysis(_fake_analysis(), _Args(str(repo)))

    assert "is a symlink" in str(stop.value)
    assert str(stop.value).isprintable()


@pytest.mark.parametrize("below", ["", "new/report"])
def test_an_out_folder_the_user_names_may_be_a_link_or_below_one(tmp_path, monkeypatch, below):
    """The default folder being a link as well does not matter: --out is the way
    past it."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "disk").mkdir()
    (tmp_path / "named").symlink_to(tmp_path / "disk")
    (tmp_path / "output").symlink_to(tmp_path / "disk")
    out = os.path.join(str(tmp_path), "named", below)

    assert run_analysis(_fake_analysis(), _Args(str(tmp_path), out=out)) == out

    assert (tmp_path / "disk" / below / "index.html").is_file()
    assert (tmp_path / "disk" / below / "manifest.json").is_file()


def _link_at(path, kind, keep):
    """Put a link at `path`: to the file `keep`, or to a name beside it that
    does not exist."""
    if kind == "symlink":
        path.symlink_to(keep)
    elif kind == "hard link":
        os.link(keep, path)
    else:
        path.symlink_to(keep.with_name("nowhere.txt"))


@pytest.fixture
def out_and_keep(tmp_path):
    """An output folder, and a file outside it that has to stay as it is."""
    out = tmp_path / "out"
    out.mkdir()
    (tmp_path / "kept").mkdir()
    keep = tmp_path / "kept" / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    return out, keep


@pytest.mark.parametrize("kind", ["symlink", "hard link", "dangling symlink"])
def test_the_run_log_replaces_a_link_and_leaves_its_target_alone(out_and_keep, kind):
    from crawl.core.runner import append_run_log, open_run_log
    out, keep = out_and_keep
    _link_at(out / "run.log", kind, keep)

    append_run_log(open_run_log(str(out), "crawl tour"), "chapters:")

    assert not (out / "run.log").is_symlink()
    assert (out / "run.log").read_text(encoding="utf-8") == "crawl tour\nchapters:\n"
    assert _tree(keep.parent) == {"keep.txt": "keep"}


def test_the_run_log_replaces_a_named_pipe_without_waiting_for_a_reader(tmp_path):
    os.mkfifo(tmp_path / "run.log")
    # In a process of its own: opening a pipe nobody reads never returns.
    subprocess.run(
        [sys.executable, "-c",
         "import sys; from crawl.core.runner import open_run_log; open_run_log(sys.argv[1], 'crawl tour')",
         str(tmp_path)], check=True, timeout=30)
    assert (tmp_path / "run.log").is_file()
    assert (tmp_path / "run.log").read_text(encoding="utf-8") == "crawl tour\n"


@pytest.mark.parametrize("kind", ["symlink", "dangling symlink"])
def test_append_run_log_does_not_follow_a_link_put_there_after_the_start(out_and_keep, capsys, kind):
    from crawl.core.runner import append_run_log, open_run_log
    out, keep = out_and_keep
    path = open_run_log(str(out), "crawl tour")
    (out / "run.log").unlink()
    _link_at(out / "run.log", kind, keep)

    append_run_log(path, "Total cost: $1.00")

    assert _tree(keep.parent) == {"keep.txt": "keep"}
    err = capsys.readouterr().err
    assert err.startswith("Could not write the run log at ") and err.count("\n") == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes to a read-only folder")
@pytest.mark.parametrize("kind", ["symlink", "hard link"])
def test_a_run_log_link_that_cannot_be_removed_is_not_written_through(out_and_keep, capsys, kind):
    from crawl.core.runner import append_run_log, open_run_log
    out, keep = out_and_keep
    _link_at(out / "run.log", kind, keep)
    out.chmod(0o500)
    try:
        path = open_run_log(str(out), "crawl tour")
        append_run_log(path, "chapters:")
    finally:
        out.chmod(0o700)

    assert path is None
    assert keep.read_text(encoding="utf-8") == "keep"
    err = capsys.readouterr().err
    assert err.startswith("Could not open the run log at ") and err.count("\n") == 1
    assert "PermissionError" in err, "the reason is the removal that failed"


@pytest.mark.parametrize("kind", ["symlink", "hard link", "dangling symlink"])
def test_the_run_log_does_not_open_a_link_that_appears_as_it_starts(out_and_keep, monkeypatch, capsys, kind):
    from crawl.core import files
    from crawl.core.runner import open_run_log
    out, keep = out_and_keep
    remove = os.remove
    (out / "run.log").write_text("an earlier run\n", encoding="utf-8")

    def remove_then_link(path):
        remove(path)
        _link_at(out / "run.log", kind, keep)

    monkeypatch.setattr(files.os, "remove", remove_then_link)
    assert open_run_log(str(out), "crawl tour") is None
    assert _tree(keep.parent) == {"keep.txt": "keep"}
    assert capsys.readouterr().err.startswith("Could not open the run log at ")


def test_the_run_log_gets_the_mode_the_umask_asks_for(tmp_path):
    from crawl.core.runner import open_run_log
    before = os.umask(0o027)
    try:
        open_run_log(str(tmp_path), "crawl tour")
    finally:
        os.umask(before)
    assert stat.S_IMODE((tmp_path / "run.log").stat().st_mode) == 0o640


@pytest.mark.parametrize("kind", ["symlink", "hard link", "dangling symlink"])
def test_the_report_and_its_records_replace_a_link_and_leave_its_target_alone(out_and_keep, tmp_path, kind):
    out, keep = out_and_keep
    names = ("index.md", "index.html", "manifest.json", "manifest.stopped.json", "run_state.json")
    for name in names:
        _link_at(out / name, kind, keep)

    run_analysis(_fake_analysis(), _Args(str(tmp_path), out=str(out)))
    with pytest.raises(SystemExit):
        run_analysis(_paid_then_stopped(), _Args(str(tmp_path), out=str(out)))

    for name in ("index.md", "index.html", "manifest.stopped.json", "run_state.json"):
        assert (out / name).is_file() and not (out / name).is_symlink(), name
    assert _tree(keep.parent) == {"keep.txt": "keep"}


# ---- agent-projects-8c3n: the output folder is tried before the first model call

needs_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root writes to a read-only folder")


@contextlib.contextmanager
def _read_only(folder):
    folder.chmod(0o500)
    try:
        yield
    finally:
        folder.chmod(0o700)


def _refusal(folder, reason):
    return (f"crawl: cannot write to the output folder {folder}: {reason}. "
            "No model was called. Name another folder with --out.")


@pytest.fixture
def pricing_questions(monkeypatch):
    """A model crawl has no price for, and the (provider, model) pairs it asks
    the user to price."""
    from crawl.core import pricing
    monkeypatch.setenv("ANTHROPIC_MODEL", "no-such-model-x1")
    asked = []
    monkeypatch.setattr(pricing, "prompt_for_pricing", lambda *pair: asked.append(pair))
    return asked


@needs_permissions
@pytest.mark.parametrize("named", [False, True], ids=["default", "--out"])
@pytest.mark.parametrize("analysis", ["backend", "tour"])
def test_a_run_stops_before_it_asks_or_calls_when_its_folder_is_read_only(
        in_a_repo, tmp_path, monkeypatch, pricing_questions, analysis, named):
    repo, reached = in_a_repo
    if named:
        folder, flags = tmp_path / "reports", ["--out", str(tmp_path / "reports")]
    else:
        folder, flags = repo / "output" / _default_folder_name(analysis), []
    folder.mkdir(parents=True)
    # Files a run removes or replaces when it starts.
    for name in ("index.html", "manifest.json", "run_state.json", "run.log"):
        (folder / name).write_text("an earlier run", encoding="utf-8")
    before = _tree(folder)

    with _read_only(folder), pytest.raises(SystemExit) as stop:
        _crawl(monkeypatch, analysis, ".", *flags)

    shown = folder if named else os.path.join(os.getcwd(), folder.relative_to(repo))
    assert str(stop.value) == _refusal(shown, "Permission denied")
    assert (reached, pricing_questions) == ([], [])
    assert _tree(folder) == before


@needs_permissions
@pytest.mark.parametrize("analysis", ["backend", "tour"])
def test_a_run_stops_when_its_default_folder_cannot_be_created(
        in_a_repo, monkeypatch, pricing_questions, analysis):
    repo, reached = in_a_repo
    (repo / "output").mkdir()

    with _read_only(repo / "output"), pytest.raises(SystemExit) as stop:
        _crawl(monkeypatch, analysis, ".")

    folder = os.path.join(os.getcwd(), "output", _default_folder_name(analysis))
    assert str(stop.value) == _refusal(folder, "Permission denied")
    assert (reached, pricing_questions) == ([], [])


@pytest.mark.parametrize("out, reason", [
    ("a-file", "File exists"),
    ("a-file/report", "Not a directory"),
    ("dangling", "File exists"),
    ("n" * 300, "File name too long"),
], ids=["a file", "below a file", "a dangling link", "a name too long"])
@pytest.mark.parametrize("analysis", ["backend", "tour"])
def test_an_out_that_cannot_be_a_folder_stops_the_run_with_the_reason(
        in_a_repo, tmp_path, monkeypatch, pricing_questions, analysis, out, reason):
    _, reached = in_a_repo
    (tmp_path / "a-file").write_text("keep", encoding="utf-8")
    (tmp_path / "dangling").symlink_to(tmp_path / "nowhere")
    before = sorted(os.listdir(tmp_path))

    with pytest.raises(SystemExit) as stop:
        _crawl(monkeypatch, analysis, ".", "--out", str(tmp_path / out))

    assert str(stop.value) == _refusal(tmp_path / out, reason)
    assert (reached, pricing_questions) == ([], [])
    assert sorted(os.listdir(tmp_path)) == before
    assert (tmp_path / "a-file").read_text(encoding="utf-8") == "keep"


@needs_permissions
def test_an_out_link_to_a_folder_that_cannot_be_written_stops_the_run(tmp_path):
    (tmp_path / "disk").mkdir()
    (tmp_path / "named").symlink_to(tmp_path / "disk")
    out = str(tmp_path / "named")

    with _read_only(tmp_path / "disk"), pytest.raises(SystemExit) as stop:
        run_analysis(_fake_analysis(), _Args(str(tmp_path), out=out))

    assert str(stop.value) == _refusal(out, "Permission denied")


@pytest.mark.parametrize("error, reason", [
    (OSError(errno.ENOSPC, os.strerror(errno.ENOSPC)), "No space left on device"),
    (OSError(), "OSError"),
], ids=["a full disk", "an error with no reason"])
def test_a_write_that_fails_stops_the_run(tmp_path, monkeypatch, error, reason):
    """A full disk can still create an empty file, and its mode bits are fine.
    The write fails when the buffer is flushed, as it does on a real one."""
    import crawl.core.runner as runner

    class FullDisk(io.RawIOBase):
        def writable(self):
            return True

        def write(self, data):
            raise error

    monkeypatch.setattr(runner.tempfile, "TemporaryFile", lambda **kwargs: io.BufferedWriter(FullDisk()))
    out = str(tmp_path / "out")

    with pytest.raises(SystemExit) as stop:
        run_analysis(_fake_analysis(), _Args(str(tmp_path), out=out))

    assert str(stop.value) == _refusal(out, reason)


def test_the_check_leaves_a_folder_as_it_found_it(out_and_keep):
    from crawl.core.runner import make_output_dir
    out, keep = out_and_keep
    (out / "index.html").write_text("an earlier run", encoding="utf-8")
    (out / "notes.txt").write_text("the user's own", encoding="utf-8")
    (out / "linked.txt").symlink_to(keep)
    before = _tree(out)

    assert make_output_dir(str(out), "unused") == str(out)
    new = make_output_dir(str(out.parent / "new" / "report"), "unused")

    assert _tree(out) == before
    assert (out / "linked.txt").is_symlink()
    assert _tree(keep.parent) == {"keep.txt": "keep"}
    assert os.listdir(new) == []


def test_the_check_never_uses_the_same_file_name_twice(tmp_path):
    """A fixed name could be one the user already has. In a process of its own,
    because an audit hook cannot be removed."""
    script = textwrap.dedent("""
        import os, sys
        from crawl.core.runner import make_output_dir
        folder, opened = sys.argv[1], []
        def hook(event, args):
            if event == "open" and isinstance(args[0], str) and os.path.dirname(args[0]) == folder:
                opened.append(args[0])
        sys.addaudithook(hook)
        make_output_dir(folder, "unused")
        first = set(opened)
        opened.clear()
        make_output_dir(folder, "unused")
        print(sorted(first & set(opened)))
    """)
    folder = tmp_path / "out"
    folder.mkdir()
    ran = subprocess.run([sys.executable, "-c", script, str(folder)],
                         check=True, capture_output=True, text=True, timeout=30)
    assert (ran.stdout, ran.stderr) == ("[]\n", "")


def test_the_refusal_is_one_line_whatever_the_folder_is_called(tmp_path):
    named = tmp_path / "re\nport\x1b[2J"
    named.write_text("keep", encoding="utf-8")

    with pytest.raises(SystemExit) as stop:
        run_analysis(_fake_analysis(), _Args(str(tmp_path), out=str(named)))

    assert str(stop.value) == _refusal(tmp_path / "re port[2J", "File exists")
    assert str(stop.value).isprintable()


@needs_permissions
@pytest.mark.parametrize("analysis", ["backend", "tour"])
def test_the_symlink_stop_comes_before_the_check_and_the_pricing_question(
        in_a_repo, tmp_path, monkeypatch, pricing_questions, analysis):
    repo, reached = in_a_repo
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (repo / "output").mkdir()
    (repo / "output" / _default_folder_name(analysis)).symlink_to(elsewhere)

    with _read_only(elsewhere), pytest.raises(SystemExit, match="is a symlink, and crawl does not follow"):
        _crawl(monkeypatch, analysis, ".")

    assert (reached, pricing_questions) == ([], [])


@pytest.mark.parametrize("analysis", ["backend", "tour"])
def test_a_run_with_no_key_creates_no_folder(in_a_repo, monkeypatch, analysis):
    repo, _ = in_a_repo
    for name in ("LLM_PROVIDER", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises((SystemExit, RuntimeError), match="ANTHROPIC_API_KEY"):
        _crawl(monkeypatch, analysis, ".")

    assert not (repo / "output").exists()


@needs_permissions
@pytest.mark.parametrize("analysis", ["backend", "tour"])
def test_an_estimate_does_not_need_a_folder_it_can_write_to(in_a_repo, monkeypatch, capsys, analysis):
    repo, reached = in_a_repo
    monkeypatch.delenv("CODEBASE_BUDGET", raising=False)
    (repo / "output").mkdir()

    with _read_only(repo / "output"):
        _crawl(monkeypatch, "estimate-token-usage", analysis, ".")

    assert capsys.readouterr().out.startswith(f"{analysis}: .\n")
    assert (reached, os.listdir(repo / "output")) == ([], [])


CACHED = ("Replies saved in the response cache can be reused: run the same command with --out "
          "naming another folder.\n")


def _analysis_that_loses_its_folder(out, step=lambda: None):
    """The demo analysis, whose flow runs `step` and then makes `out` read-only."""
    class Flow:
        def run(self, shared):
            step()
            shared["body_md"] = "### A\ntext"
            out.chmod(0o500)

    analysis = _fake_analysis()
    analysis.build_flow = staticmethod(Flow)
    return analysis


@needs_permissions
@pytest.mark.parametrize("cache, said", [("1", True), (None, True), ("", True), ("0", False)])
def test_a_run_that_loses_its_folder_says_whether_saved_replies_can_be_reused(
        tmp_path, monkeypatch, capsys, cache, said):
    if cache is None:
        monkeypatch.delenv("LLM_CACHE", raising=False)
    else:
        monkeypatch.setenv("LLM_CACHE", cache)
    out = tmp_path / "out"
    out.mkdir()

    with _read_only(out):
        out.chmod(0o700)
        with pytest.raises(PermissionError, match="index.md"):
            run_analysis(_analysis_that_loses_its_folder(out), _Args(str(tmp_path), out=str(out)))

    err = capsys.readouterr().err
    assert f"the partial run state could not be written to {out}: PermissionError" in err
    assert err.endswith("\n" + CACHED) == said and err.count(CACHED) == said


def test_a_failed_run_whose_results_were_kept_says_nothing_about_the_cache(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LLM_CACHE", "1")
    with pytest.raises(RuntimeError, match="boom"):
        run_analysis(_failing_analysis(), _Args(str(tmp_path), out=str(tmp_path / "out")))
    err = capsys.readouterr().err
    assert "Wrote partial run state" in err and "response cache" not in err


@needs_permissions
def test_the_rerun_that_sentence_offers_makes_no_new_call(tmp_path, monkeypatch, capsys):
    llm = sys.modules["crawl.core.call_llm"]
    monkeypatch.setattr(llm, "CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LLM_CACHE", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    sent = []

    class Anthropic:
        def __init__(self):
            self.messages = self

        @contextlib.contextmanager
        def stream(self, messages, **kwargs):
            sent.append(messages[0]["content"])
            reply = types.SimpleNamespace(
                usage=types.SimpleNamespace(input_tokens=1, output_tokens=1), stop_reason="end_turn",
                content=[types.SimpleNamespace(type="text", text="a reply")])
            yield types.SimpleNamespace(get_final_message=lambda: reply)

    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=Anthropic))

    def two_calls():
        assert [llm.call_llm("one"), llm.call_llm("two")] == ["a reply", "a reply"]

    lost, good = tmp_path / "lost", tmp_path / "good"
    lost.mkdir()
    good.mkdir()
    with _read_only(lost):
        lost.chmod(0o700)
        with pytest.raises(PermissionError):
            run_analysis(_analysis_that_loses_its_folder(lost, two_calls), _Args(str(tmp_path), out=str(lost)))
    assert CACHED in capsys.readouterr().err
    assert sent == ["one", "two"]

    analysis = _fake_analysis()
    inner = analysis.build_flow

    class Flow:
        def run(self, shared):
            two_calls()
            inner().run(shared)

    analysis.build_flow = staticmethod(Flow)
    run_analysis(analysis, _Args(str(tmp_path), out=str(good)))
    assert sent == ["one", "two"]
    assert (good / "index.html").is_file()


# ---- agent-projects-undd: a reply that cannot be saved is used anyway

@pytest.fixture
def unsaved(tmp_path, monkeypatch):
    """A stubbed model whose every reply is a card, and a response cache that
    is on and cannot be created. Returns the prompts sent and the warning a
    run prints."""
    folder = tmp_path / "blocked"
    folder.write_text("a file", encoding="utf-8")
    monkeypatch.setattr(sys.modules["crawl.core.call_llm"], "CACHE_DIR", str(folder))
    monkeypatch.setenv("LLM_CACHE", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    sent = []

    class Anthropic:
        def __init__(self):
            self.messages = self

        @contextlib.contextmanager
        def stream(self, messages, **kwargs):
            content = messages[0]["content"]
            sent.append(content if isinstance(content, str) else "".join(part["text"] for part in content))
            reply = types.SimpleNamespace(
                usage=types.SimpleNamespace(input_tokens=1, output_tokens=1), stop_reason="end_turn",
                content=[types.SimpleNamespace(type="text", text="### A card\n\nIts text.")])
            yield types.SimpleNamespace(get_final_message=lambda: reply)

    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=Anthropic))
    return sent, (
        f"Warning: could not save a reply in the response cache {folder}: File exists. The run goes on "
        "with the reply, but a rerun pays again for any reply that is not saved.\n")


def _ask_twice():
    from crawl.core import call_llm
    call_llm("one")
    call_llm("two")


def test_each_run_in_one_process_warns_once_that_replies_are_not_saved(tmp_path, capsys, unsaved):
    sent, warning = unsaved

    class Flow:
        def run(self, shared):
            _ask_twice()
            shared["body_md"] = "### A\ntext"

    analysis = _fake_analysis()
    analysis.build_flow = staticmethod(Flow)
    for run in ("first", "second"):
        run_analysis(analysis, _Args(str(tmp_path), out=str(tmp_path / run)))
        assert capsys.readouterr().err == warning, run
    assert sent == ["one", "two"] * 2


def test_a_whole_run_whose_replies_cannot_be_saved_writes_its_report(
        in_a_repo, tmp_path, monkeypatch, capsys, unsaved):
    sent, warning = unsaved
    monkeypatch.delenv("CODEBASE_BUDGET", raising=False)
    (in_a_repo[0] / "routes").mkdir()
    (in_a_repo[0] / "routes" / "users.py").write_text("def users():\n    return []\n", encoding="utf-8")

    _crawl(monkeypatch, "backend", ".", "--out", str(tmp_path / "report"))

    assert len(sent) == 4 and len(set(sent)) == 4, "each prompt is paid for once"
    assert "A card" in (tmp_path / "report" / "index.html").read_text(encoding="utf-8")
    assert capsys.readouterr().err == warning


@needs_permissions
def test_a_run_that_can_save_neither_replies_nor_its_report_says_both(tmp_path, capsys, unsaved):
    _, warning = unsaved
    out = tmp_path / "out"
    out.mkdir()

    with _read_only(out):
        out.chmod(0o700)
        with pytest.raises(PermissionError, match="index.md"):
            run_analysis(_analysis_that_loses_its_folder(out, _ask_twice), _Args(str(tmp_path), out=str(out)))

    err = capsys.readouterr().err
    assert err.startswith(warning) and "\n" + CACHED in err
    assert err.count(warning) == err.count(CACHED) == 1
