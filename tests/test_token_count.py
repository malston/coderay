"""Measuring a provider's tokens-per-char on a sample of the repository text.

The SDKs are faked at the sys.modules boundary, the way tests/test_call_llm.py
fakes them: no network, no key, and none of the optional extras installed.
"""
import sys
import types

import pytest

from crawl.core.token_count import CountError, SAMPLE_CHARS, measure


@pytest.fixture(autouse=True)
def no_keys(monkeypatch):
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(key, raising=False)


def _fake_tiktoken(monkeypatch, tokens_per_char=0.5, known=("gpt-5.6-terra",)):
    """encode() returns one token per 1/tokens_per_char chars, and records what
    it was handed so a test can see what reached the tokenizer."""
    calls = []

    class Encoding:
        name = "fake_base"

        def encode(self, text, **kwargs):
            calls.append((text, kwargs))
            return [0] * int(len(text) * tokens_per_char)

    mod = types.ModuleType("tiktoken")

    def encoding_for_model(model):
        if model not in known:
            raise KeyError(model)
        return Encoding()

    mod.encoding_for_model = encoding_for_model
    mod.get_encoding = lambda name: Encoding()
    monkeypatch.setitem(sys.modules, "tiktoken", mod)
    return calls


def test_openai_ratio_comes_from_tiktoken(monkeypatch):
    _fake_tiktoken(monkeypatch, tokens_per_char=0.5)
    m = measure("openai", "gpt-5.6-terra", "x" * 1000)
    assert m.chars_per_token == pytest.approx(2.0)
    assert m.source.startswith("tiktoken")


def test_only_a_sample_reaches_the_tokenizer(monkeypatch):
    calls = _fake_tiktoken(monkeypatch)
    m = measure("openai", "gpt-5.6-terra", "x" * (SAMPLE_CHARS * 3))
    assert len(calls[0][0]) == SAMPLE_CHARS
    assert m.sample_chars == SAMPLE_CHARS


def test_a_long_text_is_sampled_from_start_middle_and_end(monkeypatch):
    """A bundle grouped by layer or file type has a head that is not
    representative, so the sample is spread across the whole text."""
    calls = _fake_tiktoken(monkeypatch)
    third = SAMPLE_CHARS * 2
    measure("openai", "gpt-5.6-terra", "a" * third + "b" * third + "c" * third)
    sampled = calls[0][0]
    assert {"a", "b", "c"} <= set(sampled)


def test_a_text_within_the_sample_size_is_counted_whole(monkeypatch):
    calls = _fake_tiktoken(monkeypatch)
    text = "x" * (SAMPLE_CHARS - 5)
    m = measure("openai", "gpt-5.6-terra", text)
    assert calls[0][0] == text
    assert m.sample_chars == len(text)


def test_special_token_text_in_a_repository_does_not_raise(monkeypatch):
    """A repo can contain the literal text of a special token, which tiktoken
    refuses to encode unless told it is ordinary text."""
    class Encoding:
        name = "fake_base"

        def encode(self, text, disallowed_special="all"):
            if "<|endoftext|>" in text and disallowed_special == "all":
                raise ValueError("Encountered text corresponding to disallowed special token")
            return [0] * len(text)

    mod = types.ModuleType("tiktoken")
    mod.encoding_for_model = lambda model: Encoding()
    monkeypatch.setitem(sys.modules, "tiktoken", mod)
    assert measure("openai", "gpt-5.6-terra", "<|endoftext|>" * 10).chars_per_token == 1.0


def test_an_openai_model_tiktoken_does_not_know_uses_the_current_encoding(monkeypatch):
    _fake_tiktoken(monkeypatch, known=())
    m = measure("openai", "gpt-9-unreleased", "x" * 100)
    assert m.chars_per_token == pytest.approx(2.0)


def test_openai_without_tiktoken_names_the_extra(monkeypatch):
    monkeypatch.setitem(sys.modules, "tiktoken", None)
    with pytest.raises(CountError, match=r"tiktoken.*crawl\[openai\]"):
        measure("openai", "gpt-5.6-terra", "x" * 100)


def test_a_tiktoken_download_failure_is_a_count_error(monkeypatch):
    mod = types.ModuleType("tiktoken")

    def broken(model):
        raise ValueError("Connection error downloading vocabulary")

    mod.encoding_for_model = broken
    monkeypatch.setitem(sys.modules, "tiktoken", mod)
    with pytest.raises(CountError, match="Connection error"):
        measure("openai", "gpt-5.6-terra", "x" * 100)


def _fake_anthropic(monkeypatch, input_tokens=250, raises=None):
    seen = {}

    class Messages:
        def count_tokens(self, **kwargs):
            seen.update(kwargs)
            if raises:
                raise raises
            return types.SimpleNamespace(input_tokens=input_tokens)

    class Anthropic:
        def __init__(self, *a, **kw):
            self.messages = Messages()

    mod = types.ModuleType("anthropic")
    mod.Anthropic = Anthropic
    monkeypatch.setitem(sys.modules, "anthropic", mod)
    return seen


def test_anthropic_ratio_comes_from_count_tokens(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    seen = _fake_anthropic(monkeypatch, input_tokens=250)
    m = measure("anthropic", "claude-sonnet-5", "x" * 1000)
    assert m.chars_per_token == pytest.approx(4.0)
    assert seen["model"] == "claude-sonnet-5"
    assert seen["messages"] == [{"role": "user", "content": "x" * 1000}]
    assert "count_tokens" in m.source


def test_anthropic_without_its_sdk_is_a_count_error_not_a_traceback(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setitem(sys.modules, "anthropic", None)
    with pytest.raises(CountError, match="Anthropic count_tokens failed"):
        measure("anthropic", "claude-sonnet-5", "x" * 100)


def test_anthropic_without_a_key_names_the_key(monkeypatch):
    _fake_anthropic(monkeypatch)
    with pytest.raises(CountError, match="ANTHROPIC_API_KEY"):
        measure("anthropic", "claude-sonnet-5", "x" * 100)


def test_an_anthropic_failure_is_a_count_error_not_a_traceback(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    _fake_anthropic(monkeypatch, raises=RuntimeError("rate limited"))
    with pytest.raises(CountError, match="rate limited"):
        measure("anthropic", "claude-sonnet-5", "x" * 100)


def _fake_gemini(monkeypatch, total_tokens=400, raises=None):
    seen = {}

    class Models:
        def count_tokens(self, **kwargs):
            seen.update(kwargs)
            if raises:
                raise raises
            return types.SimpleNamespace(total_tokens=total_tokens)

    class Client:
        def __init__(self, *a, **kw):
            self.models = Models()

    google = types.ModuleType("google")
    genai = types.ModuleType("google.genai")
    genai.Client = Client
    google.genai = genai
    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setitem(sys.modules, "google.genai", genai)
    return seen


def test_gemini_ratio_comes_from_count_tokens(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    seen = _fake_gemini(monkeypatch, total_tokens=400)
    m = measure("gemini", "gemini-3.8-flash", "x" * 1000)
    assert m.chars_per_token == pytest.approx(2.5)
    assert seen == {"model": "gemini-3.8-flash", "contents": "x" * 1000}


def test_gemini_without_a_key_names_the_key(monkeypatch):
    _fake_gemini(monkeypatch)
    with pytest.raises(CountError, match="GEMINI_API_KEY"):
        measure("gemini", "gemini-3.8-flash", "x" * 100)


def test_gemini_without_its_sdk_names_the_extra(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setitem(sys.modules, "google", None)
    monkeypatch.setitem(sys.modules, "google.genai", None)
    with pytest.raises(CountError, match=r"crawl\[gemini\]"):
        measure("gemini", "gemini-3.8-flash", "x" * 100)


def test_a_gemini_failure_is_a_count_error_not_a_traceback(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    _fake_gemini(monkeypatch, raises=RuntimeError("quota exceeded"))
    with pytest.raises(CountError, match="quota exceeded"):
        measure("gemini", "gemini-3.8-flash", "x" * 100)


def test_an_unknown_provider_is_a_count_error():
    with pytest.raises(CountError, match="mistral"):
        measure("mistral", "m", "x" * 100)


def test_an_empty_sample_is_refused_rather_than_dividing_by_zero():
    with pytest.raises(CountError, match="no text"):
        measure("openai", "gpt-5.6-terra", "")


def test_a_count_of_zero_is_refused(monkeypatch):
    """A ratio of zero would price the whole run at nothing."""
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    _fake_gemini(monkeypatch, total_tokens=0)
    with pytest.raises(CountError, match="zero"):
        measure("gemini", "gemini-3.8-flash", "x" * 100)

