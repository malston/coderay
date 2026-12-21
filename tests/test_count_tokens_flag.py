"""`crawl estimate-token-usage <analysis> <repo> --count-tokens`: the opt-in mode
that measures tokens-per-char on a sample of the repository text instead of
assuming four chars to the token.

The default estimate promises no key and no network
(tests/test_estimate_token_usage.py), so everything here is about the flag
leaving that promise alone when absent and saying what it did when present.
"""
import argparse
import re
import subprocess
import sys
import types

import pytest

from crawl import cli
from crawl.analyses import ANALYSES
from crawl.core.estimate import Prompt, estimate, format_estimate
from crawl.core.pricing import input_ceiling
from crawl.core.token_count import Measurement

SAMPLED = ["architecture", "backend", "interfaces", "product-intent", "rules", "schema"]
UNSAMPLED = ["git-history", "tour"]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for var in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY",
                "LLM_PROVIDER", "CODEBASE_BUDGET", "LLM_MAX_OUTPUT_TOKENS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)


def _repo(tmp_path):
    """Something every sampled analysis finds, as in test_estimate_token_usage."""
    repo = tmp_path / "sample_repo"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "views.py").write_text(
        "def index(request):\n    return render(request, 'i.html')\n" * 40, encoding="utf-8")
    (repo / "app" / "models.py").write_text(
        "class User(Model):\n    name = CharField()\n" * 40, encoding="utf-8")
    (repo / "app" / "urls.py").write_text(
        "urlpatterns = [path('', index)]\n" * 40, encoding="utf-8")
    (repo / "schema.sql").write_text(
        "CREATE TABLE users (id INT PRIMARY KEY, name TEXT);\n" * 40, encoding="utf-8")
    (repo / "package.json").write_text('{"dependencies": {"express": "^4"}}\n', encoding="utf-8")
    (repo / "docker-compose.yml").write_text(
        "services:\n  web:\n    image: python\n", encoding="utf-8")
    return repo


def _fake_tiktoken(monkeypatch, tokens_per_char):
    class Encoding:
        name = "fake_base"

        def encode(self, text, **kwargs):
            return [0] * int(len(text) * tokens_per_char)

    mod = types.ModuleType("tiktoken")
    mod.encoding_for_model = lambda model: Encoding()
    mod.get_encoding = lambda name: Encoding()
    monkeypatch.setitem(sys.modules, "tiktoken", mod)


def _run(monkeypatch, capsys, *argv):
    monkeypatch.setattr(sys, "argv", ["crawl", "estimate-token-usage", *argv])
    cli.main()
    return capsys.readouterr()


def _input_tokens(out):
    """The low end of the 'Input tokens:' line."""
    line = next(l for l in out.splitlines() if "Input tokens:" in l)
    return int(re.search(r"([\d,]+)", line.split(":", 1)[1]).group(1).replace(",", ""))


@pytest.mark.parametrize("name", SAMPLED)
def test_a_sampled_analysis_is_measured_at_the_ratio_the_tokenizer_reports(
        name, tmp_path, monkeypatch, capsys):
    """OpenAI's default is 4 chars per token; a tokenizer reporting two to the token
    must roughly double the input figure, for every analysis that can sample."""
    repo = _repo(tmp_path)
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    default = _run(monkeypatch, capsys, name, str(repo)).out
    _fake_tiktoken(monkeypatch, tokens_per_char=0.5)
    counted = _run(monkeypatch, capsys, name, str(repo), "--count-tokens").out

    assert _input_tokens(counted) == pytest.approx(2 * _input_tokens(default), rel=0.02)
    assert "measured" in counted.lower()
    assert "tiktoken" in counted


def test_the_default_estimate_neither_measures_nor_says_it_did(tmp_path, monkeypatch, capsys):
    """Without the flag no tokenizer is touched: a key-less, offline machine
    still gets an answer, which is the promise docs/estimate-token-usage.md makes."""
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setitem(sys.modules, "tiktoken", None)
    out = _run(monkeypatch, capsys, "schema", str(_repo(tmp_path))).out
    assert "Input tokens" in out
    assert "measured" not in out.lower()


def test_the_measurement_names_its_sample(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    _fake_tiktoken(monkeypatch, tokens_per_char=0.5)
    out = _run(monkeypatch, capsys, "schema", str(_repo(tmp_path)), "--count-tokens").out
    assert re.search(r"[\d,]+-char sample", out)


@pytest.mark.parametrize("name", UNSAMPLED)
def test_an_analysis_with_no_body_text_falls_back_and_says_so(
        name, tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path)
    if name == "git-history":
        run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True,
                                        capture_output=True)
        run("init", "-q")
        run("config", "user.email", "t@example.com")
        run("config", "user.name", "Tester")
        run("config", "commit.gpgsign", "false")
        run("add", "-A")
        run("commit", "-qm", "first")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    _fake_tiktoken(monkeypatch, tokens_per_char=0.5)
    default = _run(monkeypatch, capsys, name, str(repo)).out
    counted = _run(monkeypatch, capsys, name, str(repo), "--count-tokens").out

    assert _input_tokens(counted) == _input_tokens(default)
    assert "not measured" in counted.lower()
    assert "default chars-per-token ratio" in counted


@pytest.mark.parametrize("name", ["schema", "tour"])
def test_the_flag_without_a_key_exits_naming_what_to_set_and_prints_nothing(
        name, tmp_path, monkeypatch, capsys):
    """The default falls back to an assumed model. The flag cannot: a count
    needs the provider whose tokenizer it is. It fails before the preview
    prints, so a script gets a failure and no half a report. The analyses that
    cannot sample fail the same way, since the provider is still unknown."""
    with pytest.raises(SystemExit) as exit_:
        _run(monkeypatch, capsys, name, str(_repo(tmp_path)), "--count-tokens")
    assert "ANTHROPIC_API_KEY" in str(exit_.value)
    assert capsys.readouterr().out == ""


def test_a_failed_count_exits_and_prints_no_number(tmp_path, monkeypatch, capsys):
    """An opt-in that quietly downgraded itself would print a default-ratio figure
    that looks measured."""
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setitem(sys.modules, "tiktoken", None)
    monkeypatch.setattr(sys, "argv", ["crawl", "estimate-token-usage", "schema",
                                      str(_repo(tmp_path)), "--count-tokens"])
    with pytest.raises(SystemExit) as exit_:
        cli.main()
    assert "tiktoken" in str(exit_.value)
    assert capsys.readouterr().out == ""


def test_no_key_exits_even_when_the_crawl_found_nothing_to_size(tmp_path, monkeypatch, capsys):
    """An aborted crawl has no run to size, but the flag still assumes no
    model: it must not print a preview and exit 0 where a sizable repo exits 1."""
    empty = tmp_path / "empty_repo"
    empty.mkdir()
    monkeypatch.setattr(sys, "argv", ["crawl", "estimate-token-usage", "backend",
                                      str(empty), "--count-tokens"])
    with pytest.raises(SystemExit) as exit_:
        cli.main()
    assert "--count-tokens needs a provider" in str(exit_.value)
    assert capsys.readouterr().out == ""


def test_a_real_run_does_not_take_the_flag(tmp_path, monkeypatch, capsys):
    """A real run counts nothing, so accepting the flag would promise a
    measurement that never happens."""
    monkeypatch.setattr(sys, "argv", ["crawl", "schema", str(_repo(tmp_path)), "--count-tokens"])
    with pytest.raises(SystemExit) as exit_:
        cli.main()
    assert exit_.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err


@pytest.mark.parametrize("name,marker", [
    ("architecture", "services:"),
    ("backend", "def index(request)"),
    ("interfaces", "urlpatterns"),
    ("product-intent", "CREATE TABLE users"),
    ("schema", "CREATE TABLE users"),
])
def test_a_sampled_analysis_hands_over_its_own_body_text(name, marker, tmp_path):
    parser = argparse.ArgumentParser()
    parser.add_argument("repo_path")
    analysis = ANALYSES[name]
    analysis.add_arguments(parser)
    args = parser.parse_args([str(_repo(tmp_path))])
    assert marker in analysis.sample_text(analysis.crawl(args))


def _plan_between_the_guards_divisor_and_a_dense_one():
    """One prompt of twice the ceiling's worth of chars: under the ceiling at
    the guard's 2.5 chars per token, over it at 1.5."""
    ceiling = input_ceiling("anthropic", "claude-sonnet-5")
    return [Prompt("t", 0, int(ceiling * 2), (1, 1))]


def test_a_denser_measured_ratio_flags_provider_risk_without_claiming_a_refusal():
    """Measured at 1.5 chars per token the prompt is over the ceiling, though
    the guard's 2.5 lets it through. The estimate says the provider may reject
    it and does not say the run would be refused before its first call."""
    plan = _plan_between_the_guards_divisor_and_a_dense_one()
    assert estimate(plan, "anthropic", "claude-sonnet-5", 16384)["over_ceiling"] is False
    measured = Measurement("tiktoken fake", 100_000, 1.5)
    e = estimate(plan, "anthropic", "claude-sonnet-5", 16384, measurement=measured)
    assert e["over_ceiling"] is False
    assert e["measured_over_ceiling"] is True
    out = " ".join(format_estimate(e).split())
    assert "may reject" in out and "1.50 chars per token" in out
    assert "refused before its first call" not in out


def test_a_sparser_measured_ratio_leaves_the_guards_verdict_alone():
    plan = _plan_between_the_guards_divisor_and_a_dense_one()
    without = estimate(plan, "anthropic", "claude-sonnet-5", 16384)
    measured = Measurement("tiktoken fake", 100_000, 3.8)
    e = estimate(plan, "anthropic", "claude-sonnet-5", 16384, measurement=measured)
    assert e["largest_prompt_tokens"] == without["largest_prompt_tokens"]
    assert e["over_ceiling"] == without["over_ceiling"]
    assert e["measured_over_ceiling"] is False


def test_a_guard_refusal_stays_a_refusal_under_a_measurement():
    ceiling = input_ceiling("anthropic", "claude-sonnet-5")
    plan = [Prompt("t", 0, int(ceiling * 4), (1, 1))]
    measured = Measurement("tiktoken fake", 100_000, 4.0)
    e = estimate(plan, "anthropic", "claude-sonnet-5", 16384, measurement=measured)
    assert e["over_ceiling"] is True
    assert "refused before its first call" in " ".join(format_estimate(e).split())


def test_openai_counts_with_no_key_once_the_provider_is_named(tmp_path, monkeypatch, capsys):
    """tiktoken counts locally, so naming the provider is all it needs."""
    _fake_tiktoken(monkeypatch, tokens_per_char=0.5)
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    out = _run(monkeypatch, capsys, "schema", str(_repo(tmp_path)), "--count-tokens").out
    assert "Token counts:    measured with" in out


@pytest.mark.parametrize("name", UNSAMPLED)
def test_an_analysis_with_no_body_text_does_not_pretend_to_have_some(name):
    assert not hasattr(ANALYSES[name], "sample_text")


@pytest.mark.parametrize("name", ["backend", "interfaces", "schema"])
def test_a_pending_pattern_proposal_keeps_the_default_ratio_and_says_so(
        name, tmp_path, monkeypatch, capsys):
    """With --propose-patterns on a repo the conventions miss there is no source
    to sample until the model answers; the estimate must still print rather
    than exit on an empty sample (coderay-ful.6, PR review)."""
    (tmp_path / "svc").mkdir()
    (tmp_path / "svc/odd_name.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    _fake_tiktoken(monkeypatch, tokens_per_char=0.5)
    out = _run(monkeypatch, capsys, name, str(tmp_path), "--propose-patterns", "--count-tokens").out
    assert "Input tokens" in out
    assert cli.UNMEASURED_NOTE.split(":")[0] in " ".join(out.split())
