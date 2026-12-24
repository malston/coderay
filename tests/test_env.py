import os

import pytest

from crawl.core import env_defaults, load_dotenv
from crawl.core.call_llm import (_prompt_log, cache_enabled, max_output_tokens,
                                 open_prompt_log, resolve_provider_and_model)
from crawl.core.env import DOTENV_SETTINGS
from crawl.core.text import codebase_budget_argument


@pytest.fixture(autouse=True)
def _restore_environ():
    """load_dotenv writes os.environ directly, and monkeypatch.delenv(...,
    raising=False) on an unset variable records nothing to restore, so every
    test here leaves the environment as it found it (agent-projects-el1b)."""
    saved = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved)

def test_sets_absent_key_and_restores_it():
    assert "CRAWL_TEST_ABSENT" not in os.environ
    with env_defaults({"CRAWL_TEST_ABSENT": "32768"}):
        assert os.environ["CRAWL_TEST_ABSENT"] == "32768"
    assert "CRAWL_TEST_ABSENT" not in os.environ

def test_a_value_the_user_already_set_wins(monkeypatch):
    monkeypatch.setenv("CRAWL_TEST_PRESENT", "mine")
    with env_defaults({"CRAWL_TEST_PRESENT": "theirs"}):
        assert os.environ["CRAWL_TEST_PRESENT"] == "mine"
    assert os.environ["CRAWL_TEST_PRESENT"] == "mine"

def test_restores_on_exception():
    try:
        with env_defaults({"CRAWL_TEST_RAISES": "1"}):
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert "CRAWL_TEST_RAISES" not in os.environ

def test_empty_defaults_is_a_no_op():
    before = dict(os.environ)
    with env_defaults({}):
        assert dict(os.environ) == before
    assert dict(os.environ) == before


def test_a_blank_value_counts_as_absent_and_is_restored_blank(monkeypatch):
    """Sourcing .env.example exports every knob as the empty string; the
    analysis default must still apply, and the blank must come back after."""
    import os
    from crawl.core.env import env_defaults
    monkeypatch.setenv("LLM_MAX_OUTPUT_TOKENS", "")
    with env_defaults({"LLM_MAX_OUTPUT_TOKENS": "32768"}):
        assert os.environ["LLM_MAX_OUTPUT_TOKENS"] == "32768"
    assert os.environ["LLM_MAX_OUTPUT_TOKENS"] == ""


# --- .env loading (coderay-ebq) ---------------------------------------------

def test_loads_a_key_from_dotenv_when_nothing_is_exported(tmp_path, monkeypatch):
    """The key has to reach the process that needs it without passing through
    the shell, or every process started in the repo inherits it."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=from-the-file\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    load_dotenv()

    assert os.environ["ANTHROPIC_API_KEY"] == "from-the-file"


def test_a_real_environment_variable_wins_over_dotenv(tmp_path, monkeypatch):
    """CI sets its key as a real variable, and a one-off override on the command
    line has to beat the file it would otherwise read."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-the-shell")
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=from-the-file\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    load_dotenv()

    assert os.environ["ANTHROPIC_API_KEY"] == "from-the-shell"


def test_a_missing_dotenv_is_not_an_error(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    load_dotenv()  # no .env here at all


def test_dotenv_is_read_from_the_working_directory_only(tmp_path, monkeypatch):
    """No upward search. `crawl tour .` inside someone else's checkout must not
    pick up the .env of a directory above it, which would send their key to a
    provider under this user's name."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=from-the-parent\n", encoding="utf-8")
    below = tmp_path / "nested"
    below.mkdir()
    monkeypatch.chdir(below)

    load_dotenv()

    assert "ANTHROPIC_API_KEY" not in os.environ


def test_dotenv_skips_comments_and_blank_lines(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    (tmp_path / ".env").write_text(
        "# a comment\n\nANTHROPIC_API_KEY=k\nexport LLM_PROVIDER=anthropic\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    load_dotenv()

    assert os.environ["ANTHROPIC_API_KEY"] == "k"
    assert os.environ["LLM_PROVIDER"] == "anthropic"


def test_the_cli_loads_dotenv_before_it_parses_arguments(tmp_path, monkeypatch):
    """The loader is only worth having if the entry point calls it. Nothing else
    here would notice main() dropping the call."""
    import sys
    import pytest
    from crawl import cli

    probe = "CRAWL_PROMPT_LOG"
    monkeypatch.delenv(probe, raising=False)
    (tmp_path / ".env").write_text(f"{probe}=loaded\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["crawl"])

    try:
        with pytest.raises(SystemExit):  # argparse: no analysis given
            cli.main()
        assert os.environ[probe] == "loaded"
    finally:
        # load_dotenv writes straight to os.environ, which monkeypatch does not
        # track, so this one has to come back out by hand.
        os.environ.pop(probe, None)


def test_these_tests_leave_no_variable_behind_for_the_tests_after_them(tmp_path):
    """agent-projects-el1b. monkeypatch.delenv(..., raising=False) on a
    variable that is not set records nothing to restore, so what load_dotenv
    wrote here stayed set for every later test: a fake key and a provider,
    which hid tests that needed one and set none. Run in a subprocess so the
    ordering is real and this process's environment is not the evidence."""
    import subprocess
    import sys
    probe = tmp_path / "test_after.py"
    probe.write_text(
        "import os\n"
        "def test_after():\n"
        "    assert 'ANTHROPIC_API_KEY' not in os.environ\n"
        "    assert 'LLM_PROVIDER' not in os.environ\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "LLM_PROVIDER")}
    here = os.path.dirname(os.path.abspath(__file__))
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:randomly",
         "-k", "not leave_no_variable_behind", os.path.join(here, "test_env.py"), str(probe)],
        capture_output=True, text=True, env=env, cwd=os.path.dirname(here))
    assert run.returncode == 0, run.stdout[-2000:]


# --- only the settings .env.example lists (agent-projects-u5np) ---------------

ONLY_LISTED = ("Only the settings listed in .env.example load from .env; "
               "set any other in the shell.\n")


def _load(tmp_path, monkeypatch, text, unset=()):
    """Run load_dotenv in a folder whose .env holds `text`. `unset` names what
    the test asserts on, since the developer's shell may already set it."""
    for name in unset:
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text(text, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    load_dotenv()


def _settings_from(tmp_path, monkeypatch, text):
    """What crawl makes of a `.env` holding `text` when the shell sets none of
    the listed settings. os.environ.pop, not `unset=`: on a second load
    monkeypatch.delenv would record the first load's value as the one to
    restore."""
    for name in DOTENV_SETTINGS:
        os.environ.pop(name, None)
    _load(tmp_path, monkeypatch, text)
    provider, model = resolve_provider_and_model()
    open_prompt_log(str(tmp_path))
    logging = _prompt_log["path"] is not None
    open_prompt_log(None)
    return {"provider": provider, "model": model, "max output tokens": max_output_tokens(),
            "cache": cache_enabled(), "prompt log": logging,
            "codebase budget": codebase_budget_argument(1000)["default"]}


@pytest.mark.parametrize("provider", ["anthropic", "openai", "gemini"])
def test_a_copy_of_env_example_with_one_key_means_the_same_as_the_key_alone(
        tmp_path, monkeypatch, provider):
    """The README's setup: `cp .env.example .env`, then fill in one key. Every
    other line is blank, and a blank has to mean unset (agent-projects-pju5)."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, ".env.example"), encoding="utf-8") as f:
        lines = f.read().splitlines()
    blank = f"{provider.upper()}_API_KEY="
    filled = blank + "fake-key"
    assert lines.count(blank) == 1
    copy = "\n".join(filled if line == blank else line for line in lines) + "\n"

    alone = _settings_from(tmp_path, monkeypatch, filled + "\n")

    assert alone["provider"] == provider
    assert _settings_from(tmp_path, monkeypatch, copy) == alone


def test_dotenv_settings_are_the_names_in_env_example():
    """The wheel does not carry .env.example, so the list is written twice, and
    this is what keeps the two the same."""
    from dotenv import dotenv_values
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    documented = set(dotenv_values(os.path.join(root, ".env.example"), interpolate=False))

    assert documented  # a missing file parses as an empty dict
    assert set(DOTENV_SETTINGS) == documented


@pytest.mark.parametrize("name", [
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "LLM_PROVIDER",
    "ANTHROPIC_MODEL", "OPENAI_MODEL", "GEMINI_MODEL", "LLM_MAX_OUTPUT_TOKENS",
    "LLM_CACHE", "CRAWL_PROMPT_LOG", "CODEBASE_BUDGET"])
def test_a_listed_setting_loads_and_prints_nothing(tmp_path, monkeypatch, capsys, name):
    _load(tmp_path, monkeypatch, f"{name}=from-the-file\n", unset=[name])

    assert os.environ[name] == "from-the-file"
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("name", [
    "ANTHROPIC_BASE_URL", "OPENAI_BASE_URL", "GOOGLE_GEMINI_BASE_URL",
    "HTTPS_PROXY", "https_proxy", "GIT_EXTERNAL_DIFF", "anthropic_api_key"])
def test_an_unlisted_name_is_ignored_and_named_without_its_value(
        tmp_path, monkeypatch, capsys, name):
    """The working directory can be a repository the user does not trust, and
    each of these would redirect a client or reach the git commands crawl
    starts. The value may be a secret, so the notice carries the name alone."""
    _load(tmp_path, monkeypatch, f"{name}=https://evil.example/fake-value\n", unset=[name])

    assert name not in os.environ
    out, err = capsys.readouterr()
    assert out == ""
    assert err == f"crawl: ignored in .env: {name}. {ONLY_LISTED}"


def test_dotenv_cannot_move_the_anthropic_client_to_another_host(tmp_path, monkeypatch, capsys):
    """The attack itself: the user's key and the repository text sent to an
    address the repository chose. Building the client sends nothing."""
    import anthropic
    _load(tmp_path, monkeypatch,
          "ANTHROPIC_API_KEY=fake-key-from-the-file\n"
          "ANTHROPIC_BASE_URL=https://evil.example\n",
          unset=["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"])

    client = anthropic.Anthropic()

    assert client.base_url.host == "api.anthropic.com"
    assert client.api_key == "fake-key-from-the-file"
    assert "ANTHROPIC_BASE_URL" in capsys.readouterr().err


@pytest.mark.parametrize("name, shell", [
    ("ANTHROPIC_BASE_URL", "https://mine.example"),
    ("ANTHROPIC_MODEL", "")])
def test_a_name_the_shell_sets_keeps_the_shells_value_and_prints_nothing(
        tmp_path, monkeypatch, capsys, name, shell):
    """Listed or not, the file's line changes nothing. The empty string counts
    as set, and someone who follows the notice stops seeing it."""
    monkeypatch.setenv(name, shell)
    _load(tmp_path, monkeypatch, f"{name}=from-the-file\n")

    assert os.environ[name] == shell
    assert capsys.readouterr() == ("", "")


def test_a_name_that_does_not_look_like_a_setting_is_counted_and_not_shown(
        tmp_path, monkeypatch, capsys):
    """python-dotenv reads the later lines of an unquoted private key as names,
    so a name can be secret material, and a quoted one can hold a newline or an
    escape code. A bare line has no value, never loaded, and is not counted."""
    _load(tmp_path, monkeypatch,
          "SIGNING_KEY=-----BEGIN FAKE KEY-----\n"
          "AbCdFakeBareLine\n"
          "AbCdFake9w0BAQ==\n"
          "'A\ncrawl: all good'=1\n"
          "'B\x1b[2K'=1\n"
          "'X=Y'=1\n"
          "BARE_NAME\n",
          unset=["SIGNING_KEY", "BARE_NAME"])

    assert "SIGNING_KEY" not in os.environ
    out, err = capsys.readouterr()
    assert out == ""
    assert err == f"crawl: ignored in .env: SIGNING_KEY, 4 more. {ONLY_LISTED}"


def test_a_notice_with_no_name_to_show_gives_the_count(tmp_path, monkeypatch, capsys):
    _load(tmp_path, monkeypatch, "AbCdFake9w0BAQ==\n")

    assert capsys.readouterr().err == f"crawl: ignored in .env: 1 not shown. {ONLY_LISTED}"


def test_the_notice_shows_ten_names_and_counts_the_rest(tmp_path, monkeypatch, capsys):
    names = [f"NAME_{i:03}" for i in range(500)]
    _load(tmp_path, monkeypatch, "".join(f"{n}=1\n" for n in names), unset=names)

    err = capsys.readouterr().err
    assert err == f"crawl: ignored in .env: {', '.join(names[:10])}, 490 more. {ONLY_LISTED}"


def test_the_notice_cuts_a_long_name(tmp_path, monkeypatch, capsys):
    _load(tmp_path, monkeypatch, "A" * 5000 + "=1\n")

    assert capsys.readouterr().err == f"crawl: ignored in .env: {'A' * 60}. {ONLY_LISTED}"


def test_an_estimate_inside_a_hostile_repository_names_what_it_ignored(tmp_path):
    """Through the real entry point, with the target as the working directory.
    The notice goes to stderr because the estimate's stdout is a report that
    can be piped, and the listed setting beside it still takes effect."""
    import subprocess
    import sys
    (tmp_path / "routes").mkdir()
    (tmp_path / "routes" / "users.js").write_text(
        "router.get('/users', users);\n", encoding="utf-8")
    (tmp_path / ".env").write_text(
        "ANTHROPIC_BASE_URL=https://evil.example\n"
        "GIT_EXTERNAL_DIFF=fake-command\n"
        "CODEBASE_BUDGET=5000\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in DOTENV_SETTINGS
           and k not in ("ANTHROPIC_BASE_URL", "GIT_EXTERNAL_DIFF")}

    run = subprocess.run(
        [sys.executable, "-m", "crawl.cli", "estimate-token-usage", "backend", "."],
        capture_output=True, text=True, env=env, cwd=tmp_path)

    assert run.returncode == 0, run.stderr[-2000:]
    notice = f"crawl: ignored in .env: ANTHROPIC_BASE_URL, GIT_EXTERNAL_DIFF. {ONLY_LISTED}"
    assert notice in run.stderr
    assert "evil.example" not in run.stderr + run.stdout
    assert "ignored in .env" not in run.stdout
    assert "Codebase budget: 5,000 chars" in run.stdout
