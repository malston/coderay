"""tests/test_smoke.py makes real, paid LLM calls, so it has to stay off unless
somebody asked for it: CRAWL_LIVE_TESTS=1 as well as a provider key.

The condition is read from the module's own skip mark, on a copy loaded under a
chosen environment. Nothing here calls the smoke test or starts pytest on it: if
the condition broke, either one would be the paid run these tests exist to stop.
"""
import importlib.util
import pathlib

import pytest

SMOKE_TEST = pathlib.Path(__file__).parent / "test_smoke.py"
KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY")
FAKE_KEY = "not-a-real-key"


@pytest.fixture(autouse=True)
def no_live_environment(monkeypatch):
    """Take the developer's own keys and switch out first, so a real key never
    takes part in these tests."""
    for name in (*KEYS, "CRAWL_LIVE_TESTS"):
        monkeypatch.delenv(name, raising=False)


def _skip_mark():
    """(skipped, reason) from a fresh import of the smoke test, since the mark is
    worked out once, when the module is imported."""
    spec = importlib.util.spec_from_file_location("smoke_under_test", SMOKE_TEST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    mark = module.pytestmark
    assert mark.name == "skipif"
    return mark.args[0], mark.kwargs["reason"]


def _assert_off_reason(reason):
    """How to turn it on, and that doing so costs money."""
    assert "CRAWL_LIVE_TESTS=1" in reason
    assert "provider key" in reason
    assert "paid" in reason
    assert "CONTRIBUTING.md" in reason


@pytest.mark.parametrize("key", KEYS)
def test_a_provider_key_alone_does_not_turn_the_live_test_on(monkeypatch, key):
    monkeypatch.setenv(key, FAKE_KEY)

    skipped, reason = _skip_mark()

    assert skipped
    _assert_off_reason(reason)


@pytest.mark.parametrize("value", ["", "0", "true", "false", "no", "yes", "10", " 1"])
def test_only_exactly_1_turns_the_live_test_on(monkeypatch, value):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    monkeypatch.setenv("CRAWL_LIVE_TESTS", value)

    skipped, reason = _skip_mark()

    assert skipped
    _assert_off_reason(reason)


def test_with_neither_the_switch_nor_a_key_the_reason_is_the_off_one():
    skipped, reason = _skip_mark()

    assert skipped
    _assert_off_reason(reason)


@pytest.mark.parametrize("key", KEYS)
def test_the_switch_and_any_one_provider_key_turn_the_live_test_on(monkeypatch, key):
    monkeypatch.setenv(key, FAKE_KEY)
    monkeypatch.setenv("CRAWL_LIVE_TESTS", "1")

    skipped, _ = _skip_mark()

    assert not skipped


@pytest.mark.parametrize("keys", [(), KEYS], ids=["no key", "empty keys"])
def test_the_switch_without_a_key_skips_and_names_the_missing_key(monkeypatch, keys):
    """The person asked for a live run and did not get one, so the off reason
    would tell them to do what they just did. An empty key is no key: .env.example
    ships them blank."""
    for key in keys:
        monkeypatch.setenv(key, "")
    monkeypatch.setenv("CRAWL_LIVE_TESTS", "1")

    skipped, reason = _skip_mark()

    assert skipped
    assert "no provider key" in reason
    assert ".env" in reason
    assert "CONTRIBUTING.md" in reason
    assert "off by default" not in reason
