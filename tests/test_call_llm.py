import ast
import errno
import importlib
import json
import os
import pathlib
import stat
import sys
import types

import pytest

import crawl

# crawl.core/__init__.py re-exports call_llm the function under the same name as the
# call_llm module, shadowing `crawl.core.call_llm` as an attribute -- fetch the
# actual module out of sys.modules instead of relying on attribute access.
call_llm_module = importlib.import_module("crawl.core.call_llm")
from crawl.core.call_llm import _cache_path, _cache_put, call_llm, open_prompt_log, prompt_label


class _FakeStream:
    """Mimics the context manager `Anthropic().messages.stream(...)` returns."""

    def __init__(self, resp):
        self._resp = resp

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def get_final_message(self):
        return self._resp


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(call_llm_module, "CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    # A developer's shell may export this for interactive `crawl` runs; a
    # test that hardcodes DEFAULT_MAX_OUTPUT_TOKENS in an expected cache path
    # must not inherit that value, or it computes a different key than what
    # call_llm() actually wrote (coderay-d8q). Tests that need a specific
    # value still set it themselves via monkeypatch.setenv.
    monkeypatch.delenv("LLM_MAX_OUTPUT_TOKENS", raising=False)
    # Same reason as the cap above: .env.example ships these blank, so a
    # developer's shell may export one, and a test asserting the default model
    # or building a cache key from it then works against a different value.
    for var in ("ANTHROPIC_MODEL", "OPENAI_MODEL", "GEMINI_MODEL"):
        monkeypatch.delenv(var, raising=False)
    # Which models have been reported as unguarded is module state that
    # outlives a test, so a test asserting the warning fires once depends on
    # whatever ran before it unless this is cleared here.
    call_llm_module._unguarded_reported.clear()
    # The prompt log is module state and off by default; a test that enables it
    # sets CRAWL_PROMPT_LOG and calls open_prompt_log itself.
    monkeypatch.delenv("CRAWL_PROMPT_LOG", raising=False)
    call_llm_module._prompt_log["path"] = None
    call_llm_module._active_label["v"] = None
    yield


def test_cache_key_changes_with_max_output_tokens():
    a = _cache_path("anthropic", "claude-x", 100, "hello")
    b = _cache_path("anthropic", "claude-x", 200, "hello")
    assert a != b


def test_cache_put_leaves_no_temp_files_behind(tmp_path):
    call_llm_module.CACHE_DIR = str(tmp_path)
    _cache_put("anthropic", "claude-x", 100, "hello", "world")
    entries = list(tmp_path.iterdir())
    assert len(entries) == 1
    assert json.loads(entries[0].read_text())["response"] == "world"


def test_cache_dir_is_not_world_or_group_readable(tmp_path):
    # Cached responses can contain target-repo file contents/secrets (coderay-3fk),
    # so the cache dir must not be readable by other users on the machine.
    cache_dir = tmp_path / "coderay-cache"
    call_llm_module.CACHE_DIR = str(cache_dir)
    _cache_put("anthropic", "claude-x", 100, "hello", "world")
    mode = os.stat(cache_dir).st_mode
    assert mode & (stat.S_IRWXG | stat.S_IRWXO) == 0


def _fake_anthropic_module(stop_reason, text="hi", block_type="text", tokens=(0, 0), **fields):
    """`text=None` is a message with no content blocks. `fields` are set on the
    message as they are, such as `stop_details`, which it has only when given."""
    fake = types.ModuleType("anthropic")

    class Block:
        def __init__(self):
            self.type = block_type
            self.text = text

    class Usage:
        input_tokens, output_tokens = tokens
        cache_read_input_tokens = 0
        cache_creation_input_tokens = 0

    class Resp:
        def __init__(self):
            self.stop_reason = stop_reason
            self.content = [] if text is None else [Block()]
            self.usage = Usage()
            vars(self).update(fields)

    class Messages:
        def stream(self, **kwargs):
            return _FakeStream(Resp())

    class Anthropic:
        def __init__(self, *a, **kw):
            self.messages = Messages()

    fake.Anthropic = Anthropic
    return fake


def _fake_anthropic_module_with_usage(input_tokens, output_tokens, cache_read, cache_write, text="ok"):
    fake = types.ModuleType("anthropic")

    class Usage:
        def __init__(self):
            self.input_tokens = input_tokens
            self.output_tokens = output_tokens
            self.cache_read_input_tokens = cache_read
            self.cache_creation_input_tokens = cache_write

    class Block:
        def __init__(self):
            self.type = "text"
            self.text = text

    class Resp:
        def __init__(self):
            self.stop_reason = "end_turn"
            self.content = [Block()]
            self.usage = Usage()

    class Messages:
        def stream(self, **kwargs):
            return _FakeStream(Resp())

    class Anthropic:
        def __init__(self, *a, **kw):
            self.messages = Messages()

    fake.Anthropic = Anthropic
    return fake


def test_anthropic_call_records_usage(monkeypatch):
    call_llm_module.reset_usage()
    monkeypatch.setitem(
        sys.modules, "anthropic",
        _fake_anthropic_module_with_usage(input_tokens=100, output_tokens=50, cache_read=10, cache_write=5),
    )

    call_llm("prompt")

    usage = call_llm_module.get_usage()
    assert len(usage) == 1
    record = usage[0]
    assert record["provider"] == "anthropic"
    assert record["model"] == "claude-sonnet-5-5"
    assert record["input_tokens"] == 100
    assert record["output_tokens"] == 50
    assert record["cache_read_tokens"] == 10
    assert record["cache_write_tokens"] == 5
    assert record["cached"] is False
    assert record["duration_s"] >= 0


def _fake_anthropic_module_missing_usage(text="ok"):
    fake = types.ModuleType("anthropic")
    reply_text = text

    class Block:
        type = "text"
        text = reply_text

    class Resp:
        stop_reason = "end_turn"
        content = [Block()]
        usage = None

    class Messages:
        def stream(self, **kwargs):
            return _FakeStream(Resp())

    class Anthropic:
        def __init__(self, *a, **kw):
            self.messages = Messages()

    fake.Anthropic = Anthropic
    return fake


def test_anthropic_call_raises_when_usage_object_is_missing(monkeypatch):
    call_llm_module.reset_usage()
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module_missing_usage())

    with pytest.raises(RuntimeError, match="missing usage data"):
        call_llm("prompt")

    assert call_llm_module.get_usage() == []


def _fake_openai_module_with_usage(prompt_tokens, completion_tokens, text="ok",
                                   finish_reason="stop", **fields):
    """`fields` are set on the message as they are, such as `refusal`, which it
    has only when given."""
    fake = types.ModuleType("openai")

    class Usage:
        def __init__(self):
            self.prompt_tokens = prompt_tokens
            self.completion_tokens = completion_tokens

    class Message:
        content = text

    class Choice:
        pass

    Choice.finish_reason = finish_reason
    Choice.message = Message()
    vars(Choice.message).update(fields)

    class Resp:
        choices = [Choice()]
        usage = Usage()

    class Completions:
        def create(self, **kwargs):
            return Resp()

    class Chat:
        completions = Completions()

    class OpenAI:
        def __init__(self, *a, **kw):
            self.chat = Chat()

    fake.OpenAI = OpenAI
    return fake


def test_openai_call_records_usage_with_zero_cache_fields(monkeypatch):
    call_llm_module.reset_usage()
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setitem(
        sys.modules, "openai",
        _fake_openai_module_with_usage(prompt_tokens=200, completion_tokens=80),
    )

    call_llm("prompt")

    record = call_llm_module.get_usage()[0]
    assert record["provider"] == "openai"
    assert record["input_tokens"] == 200
    assert record["output_tokens"] == 80
    assert record["cache_read_tokens"] == 0
    assert record["cache_write_tokens"] == 0


def _fake_openai_module_missing_usage(text="ok"):
    fake = types.ModuleType("openai")

    class Message:
        content = text

    class Choice:
        finish_reason = "stop"
        message = Message()

    class Resp:
        choices = [Choice()]
        usage = None

    class Completions:
        def create(self, **kwargs):
            return Resp()

    class Chat:
        completions = Completions()

    class OpenAI:
        def __init__(self, *a, **kw):
            self.chat = Chat()

    fake.OpenAI = OpenAI
    return fake


def test_openai_call_raises_when_usage_object_is_missing(monkeypatch):
    call_llm_module.reset_usage()
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setitem(sys.modules, "openai", _fake_openai_module_missing_usage())

    with pytest.raises(RuntimeError, match="missing usage data"):
        call_llm("prompt")

    assert call_llm_module.get_usage() == []


def _install_fake_gemini_module_with_usage(monkeypatch, prompt_tokens, candidates_tokens, cached_tokens, text="ok"):
    google = types.ModuleType("google")
    genai = types.ModuleType("google.genai")
    genai_types = types.ModuleType("google.genai.types")

    class GenerateContentConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class Usage:
        def __init__(self):
            self.prompt_token_count = prompt_tokens
            self.candidates_token_count = candidates_tokens
            self.cached_content_token_count = cached_tokens

    class Candidate:
        finish_reason = "STOP"

    class Resp:
        def __init__(self):
            self.candidates = [Candidate()]
            self.text = text
            self.usage_metadata = Usage()

    class Models:
        def generate_content(self, **kwargs):
            return Resp()

    class Client:
        def __init__(self, *a, **kw):
            self.models = Models()

    genai_types.GenerateContentConfig = GenerateContentConfig
    genai.types = genai_types
    genai.Client = Client
    google.genai = genai

    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setitem(sys.modules, "google.genai", genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", genai_types)


def test_gemini_call_records_cached_content_as_cache_read(monkeypatch):
    call_llm_module.reset_usage()
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    _install_fake_gemini_module_with_usage(monkeypatch, prompt_tokens=300, candidates_tokens=120, cached_tokens=40)

    call_llm("prompt")

    record = call_llm_module.get_usage()[0]
    assert record["provider"] == "gemini"
    # prompt_token_count (300) includes the cached tokens (40); input_tokens
    # must exclude them so cached tokens aren't billed at both the input and
    # cache-read rate.
    assert record["input_tokens"] == 260
    assert record["output_tokens"] == 120
    assert record["cache_read_tokens"] == 40
    assert record["cache_write_tokens"] == 0


def _install_fake_gemini_module_missing_usage(monkeypatch, text="ok"):
    google = types.ModuleType("google")
    genai = types.ModuleType("google.genai")
    genai_types = types.ModuleType("google.genai.types")

    class GenerateContentConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class Candidate:
        finish_reason = "STOP"

    class Resp:
        def __init__(self):
            self.candidates = [Candidate()]
            self.text = text
            self.usage_metadata = None

    class Models:
        def generate_content(self, **kwargs):
            return Resp()

    class Client:
        def __init__(self, *a, **kw):
            self.models = Models()

    genai_types.GenerateContentConfig = GenerateContentConfig
    genai.types = genai_types
    genai.Client = Client
    google.genai = genai

    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setitem(sys.modules, "google.genai", genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", genai_types)


def test_gemini_call_raises_when_usage_object_is_missing(monkeypatch):
    call_llm_module.reset_usage()
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    _install_fake_gemini_module_missing_usage(monkeypatch)

    with pytest.raises(RuntimeError, match="missing usage data"):
        call_llm("prompt")

    assert call_llm_module.get_usage() == []


def test_cache_hit_records_a_zero_usage_entry(monkeypatch, tmp_path):
    call_llm_module.CACHE_DIR = str(tmp_path)
    call_llm_module.reset_usage()
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("end_turn", text="ok"))

    call_llm("prompt")  # first call: real, populates the disk cache
    call_llm("prompt")  # second call: cache hit

    usage = call_llm_module.get_usage()
    assert len(usage) == 2
    hit_record = usage[1]
    assert hit_record["cached"] is True
    assert hit_record["input_tokens"] == 0
    assert hit_record["output_tokens"] == 0
    assert hit_record["duration_s"] == 0.0


def test_usage_record_carries_the_active_prompt_label(monkeypatch, tmp_path):
    # The label the prompt log already names each call by is what the Session
    # summary groups cost on, so it has to reach the usage record too, on the
    # cached path as well as the live one (coderay-bz3).
    call_llm_module.CACHE_DIR = str(tmp_path)
    call_llm_module.reset_usage()
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("end_turn", text="ok"))

    with prompt_label("identify-abstractions"):
        call_llm("prompt")  # live
        call_llm("prompt")  # served from cache
    call_llm("unlabeled prompt")

    assert [r["label"] for r in call_llm_module.get_usage()] == [
        "identify-abstractions", "identify-abstractions", None]


def test_resolve_provider_and_model_matches_call_llm_defaults():
    from crawl.core.call_llm import resolve_provider_and_model
    assert resolve_provider_and_model() == ("anthropic", "claude-sonnet-5-5")


# --- prompt log (coderay-cwi.1) ---------------------------------------------

def _read_log(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_prompt_log_writes_nothing_when_disabled(monkeypatch, tmp_path):
    # No CRAWL_PROMPT_LOG in the environment: a plain run gains no new file.
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("end_turn", text="ok"))
    out = tmp_path / "out"
    out.mkdir()
    open_prompt_log(str(out))

    with prompt_label("pipeline"):
        call_llm("prompt")

    assert not (out / "prompt_log.jsonl").exists()


def test_prompt_log_writes_one_line_per_call_when_enabled(monkeypatch, tmp_path):
    monkeypatch.setenv("CRAWL_PROMPT_LOG", "1")
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("end_turn", text="ok"))
    out = tmp_path / "out"
    out.mkdir()
    open_prompt_log(str(out))

    with prompt_label("pipeline"):
        call_llm("first prompt")
    with prompt_label("trace"):
        call_llm("a second, longer prompt")

    rows = _read_log(out / "prompt_log.jsonl")
    assert [r["label"] for r in rows] == ["pipeline", "trace"]
    assert rows[0]["provider"] == "anthropic"
    assert rows[0]["model"] == "claude-sonnet-5-5"
    assert rows[0]["chars"] == len("first prompt")
    assert rows[0]["cached"] is False
    assert rows[0]["ts"]  # a timestamp is present


def test_prompt_log_records_no_label_when_none_is_set(monkeypatch, tmp_path):
    # A call outside any prompt_label block logs a null label rather than raising.
    monkeypatch.setenv("CRAWL_PROMPT_LOG", "1")
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("end_turn", text="ok"))
    out = tmp_path / "out"
    out.mkdir()
    open_prompt_log(str(out))

    call_llm("unlabeled prompt")

    assert _read_log(out / "prompt_log.jsonl")[0]["label"] is None


def test_prompt_label_restores_the_prior_label_on_exit(monkeypatch, tmp_path):
    monkeypatch.setenv("CRAWL_PROMPT_LOG", "1")
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("end_turn", text="ok"))
    out = tmp_path / "out"
    out.mkdir()
    open_prompt_log(str(out))

    with prompt_label("outer"):
        with prompt_label("inner"):
            call_llm("inner call")
        call_llm("outer call")

    assert [r["label"] for r in _read_log(out / "prompt_log.jsonl")] == ["inner", "outer"]


def test_prompt_log_marks_a_cache_hit(monkeypatch, tmp_path):
    monkeypatch.setenv("CRAWL_PROMPT_LOG", "1")
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("end_turn", text="ok"))
    out = tmp_path / "out"
    out.mkdir()
    open_prompt_log(str(out))

    with prompt_label("pipeline"):
        call_llm("same prompt")  # real call
        call_llm("same prompt")  # served from cache

    assert [r["cached"] for r in _read_log(out / "prompt_log.jsonl")] == [False, True]


def test_prompt_log_is_appended_as_each_call_happens(monkeypatch, tmp_path):
    # The line lands on disk per call, not buffered to the end, so `tail -f`
    # shows a run in progress.
    monkeypatch.setenv("CRAWL_PROMPT_LOG", "1")
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("end_turn", text="ok"))
    out = tmp_path / "out"
    out.mkdir()
    open_prompt_log(str(out))
    log = out / "prompt_log.jsonl"

    with prompt_label("a"):
        call_llm("one")
    assert len(_read_log(log)) == 1

    with prompt_label("b"):
        call_llm("two")
    assert len(_read_log(log)) == 2


def test_open_prompt_log_starts_a_fresh_file_each_run(monkeypatch, tmp_path):
    # The default out_dir is reused run to run; a new run must not append to the
    # previous run's log.
    monkeypatch.setenv("CRAWL_PROMPT_LOG", "1")
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("end_turn", text="ok"))
    out = tmp_path / "out"
    out.mkdir()
    log = out / "prompt_log.jsonl"

    open_prompt_log(str(out))
    with prompt_label("a"):
        call_llm("first run")

    open_prompt_log(str(out))  # a second run into the same directory
    with prompt_label("b"):
        call_llm("second run")

    assert [r["label"] for r in _read_log(log)] == ["b"]


def _fake_anthropic_module_truncated_with_usage(input_tokens, output_tokens):
    fake = types.ModuleType("anthropic")

    class Usage:
        def __init__(self):
            self.input_tokens = input_tokens
            self.output_tokens = output_tokens
            self.cache_read_input_tokens = 0
            self.cache_creation_input_tokens = 0

    class Block:
        def __init__(self):
            self.type = "text"
            self.text = "partial"

    class Resp:
        def __init__(self):
            self.stop_reason = "max_tokens"
            self.content = [Block()]
            self.usage = Usage()

    class Messages:
        def stream(self, **kwargs):
            return _FakeStream(Resp())

    class Anthropic:
        def __init__(self, *a, **kw):
            self.messages = Messages()

    fake.Anthropic = Anthropic
    return fake


def test_truncated_response_still_records_its_usage(monkeypatch):
    call_llm_module.reset_usage()
    monkeypatch.setitem(
        sys.modules, "anthropic",
        _fake_anthropic_module_truncated_with_usage(input_tokens=500, output_tokens=16384),
    )

    with pytest.raises(call_llm_module.ResponseTruncated, match="truncated"):
        call_llm("prompt")

    usage = call_llm_module.get_usage()
    assert len(usage) == 1
    assert usage[0]["input_tokens"] == 500
    assert usage[0]["output_tokens"] == 16384


def test_truncated_anthropic_response_raises(monkeypatch):
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("max_tokens"))
    with pytest.raises(call_llm_module.ResponseTruncated, match="truncated"):
        call_llm("prompt")


def test_thinking_only_anthropic_response_raises(monkeypatch):
    monkeypatch.setitem(
        sys.modules, "anthropic", _fake_anthropic_module("end_turn", block_type="thinking")
    )
    with pytest.raises(RuntimeError, match="empty response"):
        call_llm("prompt")


def test_an_empty_reply_has_its_own_class_that_retries_like_any_runtime_error(monkeypatch):
    """agent-projects-iaq1.1. A caller that can go on without the reply has to
    tell an empty one from the other general errors call_llm raises. It stays a
    RuntimeError outside DETERMINISTIC_FAILURES, so every other caller's retry
    loop treats it as before: another try can come back with text."""
    from crawl.core import EmptyReply
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("end_turn", text=""))
    with pytest.raises(EmptyReply, match="^anthropic returned an empty response$"):
        call_llm("prompt")
    assert issubclass(EmptyReply, RuntimeError)
    assert not issubclass(EmptyReply, call_llm_module.DETERMINISTIC_FAILURES)


def test_healthy_anthropic_response_is_cached_and_returned(monkeypatch, tmp_path):
    call_llm_module.CACHE_DIR = str(tmp_path)
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("end_turn", text="ok"))
    assert call_llm("prompt") == "ok"
    assert list(tmp_path.iterdir())


def _stop_details(category=None, explanation=None):
    return types.SimpleNamespace(type="refusal", category=category, explanation=explanation)


def _declined(monkeypatch, text=None, **fields):
    """The failure `call_llm` raises for a reply Anthropic declined."""
    monkeypatch.setitem(sys.modules, "anthropic",
                        _fake_anthropic_module("refusal", text=text, **fields))
    with pytest.raises(SystemExit) as excinfo:
        call_llm("prompt")
    assert type(excinfo.value).__name__ == "RequestDeclined"
    return excinfo.value


def test_a_reply_declined_partway_is_not_returned_or_saved(monkeypatch, tmp_path):
    """agent-projects-dmf2. The blocks before the refusal are incomplete, so
    they must not pass for a whole reply, now or from the cache."""
    failure = _declined(monkeypatch, text="half", stop_details=_stop_details())
    assert "half" not in str(failure)
    assert list(tmp_path.iterdir()) == []


def test_a_request_declined_before_any_text_is_not_an_empty_reply(monkeypatch, tmp_path):
    failure = _declined(monkeypatch, text=None, stop_details=_stop_details())
    assert "empty response" not in str(failure)
    assert list(tmp_path.iterdir()) == []


def test_a_declined_reply_still_records_its_usage(monkeypatch):
    """A refusal partway is billed for the input and the output up to it."""
    call_llm_module.reset_usage()
    _declined(monkeypatch, text="half", tokens=(500, 40), stop_details=_stop_details())
    [record] = call_llm_module.get_usage()
    assert (record["input_tokens"], record["output_tokens"]) == (500, 40)


NEXT_STEP = "another model, set with ANTHROPIC_MODEL, may answer"


@pytest.mark.parametrize("fields,message", [
    ({"stop_details": _stop_details("cyber", "This request could enable cyber harm.")},
     f"Anthropic declined the request (stop_reason=refusal, category=cyber); {NEXT_STEP}. "
     "Anthropic's explanation: This request could enable cyber harm."),
    ({"stop_details": _stop_details("a_category_from_next_year")},
     "Anthropic declined the request (stop_reason=refusal, "
     f"category=a_category_from_next_year); {NEXT_STEP}"),
    ({"stop_details": _stop_details(explanation="No category fits.")},
     f"Anthropic declined the request (stop_reason=refusal); {NEXT_STEP}. "
     "Anthropic's explanation: No category fits."),
    ({"stop_details": _stop_details()},
     f"Anthropic declined the request (stop_reason=refusal); {NEXT_STEP}"),
    ({"stop_details": None},
     f"Anthropic declined the request (stop_reason=refusal); {NEXT_STEP}"),
    ({}, f"Anthropic declined the request (stop_reason=refusal); {NEXT_STEP}"),
], ids=["both", "unknown-category", "explanation-only", "both-null", "null-details", "no-details"])
def test_a_declined_request_says_why_and_what_to_do(monkeypatch, fields, message):
    assert str(_declined(monkeypatch, **fields)) == message


def test_the_reason_for_a_declined_request_is_made_safe_for_the_terminal(monkeypatch):
    message = str(_declined(monkeypatch, stop_details=_stop_details(
        "cy\x1bber\nNOTE: a", "Not\x1b allowed.\nNOTE: b")))
    assert "category=cyber NOTE: a)" in message
    assert message.endswith("explanation: Not allowed. NOTE: b")
    assert message.isprintable()


def test_a_crafted_reason_for_a_declined_request_cannot_fill_the_terminal(monkeypatch):
    message = str(_declined(monkeypatch, stop_details=_stop_details("c" * 9000, "e" * 9000)))
    assert message.count("c" * 80) == 1 and "c" * 81 not in message
    assert "e" * 4096 in message and "e" * 4097 not in message
    assert NEXT_STEP in message


def test_a_declined_request_is_not_retried_by_a_node(monkeypatch):
    """The same request is usually declined again, and each try can be billed."""
    from pocketflow import Node

    class Asking(Node):
        def exec(self, prep_res):
            return call_llm("prompt")

    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("refusal", text=None))
    call_llm_module.reset_usage()
    with pytest.raises(SystemExit, match="Anthropic declined"):
        Asking(max_retries=3, wait=0).run({})
    assert len(call_llm_module.get_usage()) == 1


def test_request_declined_is_importable_from_core():
    from crawl.core import RequestDeclined

    assert RequestDeclined is call_llm_module.RequestDeclined


def _openai_replies(monkeypatch, finish_reason="stop", text=None, tokens=(1, 1), **fields):
    """Have OpenAI answer every call with this one reply."""
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setitem(sys.modules, "openai", _fake_openai_module_with_usage(
        *tokens, text=text, finish_reason=finish_reason, **fields))


def _declined_by_openai(monkeypatch, *reply, **fields):
    """The failure `call_llm` raises for a reply OpenAI declined or filtered."""
    _openai_replies(monkeypatch, *reply, **fields)
    with pytest.raises(call_llm_module.RequestDeclined) as excinfo:
        call_llm("prompt")
    return excinfo.value


@pytest.mark.parametrize("finish_reason,text,refusal", [
    ("content_filter", "half", None),
    ("content_filter", None, None),
    ("stop", None, "I can't help with that."),
    ("stop", "half", "I can't help with that."),
], ids=["filtered-partway", "filtered-with-no-text", "refused", "refused-beside-text"])
def test_a_reply_openai_declined_or_filtered_is_not_returned_or_saved(
        monkeypatch, tmp_path, finish_reason, text, refusal):
    """agent-projects-bhvi. Each arrives as a normal success. Text beside a
    filter stop or a refusal must not pass for a whole reply, now or from the
    cache, and a reply with no text has a reason to give."""
    failure = _declined_by_openai(monkeypatch, finish_reason, text, refusal=refusal)
    assert "half" not in str(failure)
    assert "empty response" not in str(failure)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("finish_reason,refusal", [
    ("content_filter", None), ("stop", "No."), ("length", "No.")])
def test_a_reply_openai_declined_or_filtered_still_records_its_usage(
        monkeypatch, finish_reason, refusal):
    call_llm_module.reset_usage()
    _declined_by_openai(monkeypatch, finish_reason, "half", (500, 40), refusal=refusal)
    [record] = call_llm_module.get_usage()
    assert (record["input_tokens"], record["output_tokens"]) == (500, 40)


OPENAI_NEXT_STEP = "another model, set with OPENAI_MODEL, may answer"


@pytest.mark.parametrize("finish_reason,refusal,message", [
    ("content_filter", None,
     f"OpenAI stopped the reply (finish_reason=content_filter); {OPENAI_NEXT_STEP}"),
    ("stop", "I can't help with that.",
     f"OpenAI declined the request; {OPENAI_NEXT_STEP}. "
     "OpenAI's refusal message: I can't help with that."),
    ("content_filter", "I can't help with that.",
     f"OpenAI stopped the reply (finish_reason=content_filter); {OPENAI_NEXT_STEP}. "
     "OpenAI's refusal message: I can't help with that."),
    ("stop", "\x1b\n", f"OpenAI declined the request; {OPENAI_NEXT_STEP}"),
], ids=["filter-only", "refusal-only", "both", "nothing-printable"])
def test_a_reply_openai_declined_or_filtered_says_why_and_what_to_do(
        monkeypatch, finish_reason, refusal, message):
    assert str(_declined_by_openai(monkeypatch, finish_reason, refusal=refusal)) == message


def test_openais_refusal_message_is_made_safe_for_the_terminal(monkeypatch):
    message = str(_declined_by_openai(monkeypatch, refusal="Not\x1b allowed.\nNOTE: b"))
    assert message.endswith("refusal message: Not allowed. NOTE: b")
    assert message.isprintable()


def test_a_crafted_openai_refusal_message_cannot_fill_the_terminal(monkeypatch):
    message = str(_declined_by_openai(monkeypatch, refusal="z" * 9000))
    assert "z" * 4096 in message and "z" * 4097 not in message
    assert OPENAI_NEXT_STEP in message


def test_an_openai_refusal_at_the_output_cap_is_a_declined_request(monkeypatch):
    """The refusal message decides whatever the finish reason is: a change of
    the output cap cannot help a declined request."""
    message = str(_declined_by_openai(monkeypatch, "length", "half", refusal="No."))
    assert "LLM_MAX_OUTPUT_TOKENS" not in message
    assert "--codebase-budget" not in message


NO_REFUSAL = pytest.mark.parametrize(
    "fields", [{}, {"refusal": None}, {"refusal": ""}], ids=["missing", "null", "empty"])


@NO_REFUSAL
def test_an_openai_length_stop_with_no_refusal_is_still_a_truncation(monkeypatch, fields):
    _openai_replies(monkeypatch, "length", "half", **fields)
    with pytest.raises(call_llm_module.ResponseTruncated, match="finish_reason=length"):
        call_llm("prompt")


@NO_REFUSAL
def test_an_openai_reply_with_no_refusal_is_returned_and_saved(monkeypatch, tmp_path, fields):
    _openai_replies(monkeypatch, "stop", "whole", **fields)
    assert call_llm("prompt") == "whole"
    [saved] = tmp_path.iterdir()
    assert json.loads(saved.read_text(encoding="utf-8"))["response"] == "whole"


@pytest.mark.parametrize("finish_reason,refusal", [("content_filter", None), ("stop", "No.")])
def test_a_reply_openai_declined_or_filtered_is_not_retried_by_a_node(
        monkeypatch, finish_reason, refusal):
    from pocketflow import Node

    class Asking(Node):
        def exec(self, prep_res):
            return call_llm("prompt")

    _openai_replies(monkeypatch, finish_reason, refusal=refusal)
    call_llm_module.reset_usage()
    with pytest.raises(call_llm_module.RequestDeclined):
        Asking(max_retries=3, wait=0).run({})
    assert len(call_llm_module.get_usage()) == 1


def test_unknown_provider_raises_a_helpful_error(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "carrier-pigeon")
    with pytest.raises(RuntimeError, match="Unknown LLM_PROVIDER='carrier-pigeon'"):
        call_llm("prompt")


def test_provider_env_var_is_stripped_and_lowercased(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "  ANTHROPIC  ")
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("end_turn", text="ok"))
    assert call_llm("prompt") == "ok"


def _fake_anthropic_module_capturing_kwargs(captured, text="ok"):
    fake = types.ModuleType("anthropic")
    reply_text = text

    class Block:
        type = "text"
        text = reply_text

    class Usage:
        input_tokens = 0
        output_tokens = 0
        cache_read_input_tokens = 0
        cache_creation_input_tokens = 0

    class Resp:
        stop_reason = "end_turn"
        content = [Block()]
        usage = Usage()

    class Messages:
        def stream(self, **kwargs):
            captured.update(kwargs)
            return _FakeStream(Resp())

    class Anthropic:
        def __init__(self, *a, **kw):
            self.messages = Messages()

    fake.Anthropic = Anthropic
    return fake


def test_prompt_with_cache_breakpoint_sends_a_cached_prefix_block(monkeypatch):
    from crawl.core.call_llm import CACHE_BREAKPOINT

    captured = {}
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module_capturing_kwargs(captured))

    call_llm(f"stable stuff{CACHE_BREAKPOINT}volatile stuff")

    content = captured["messages"][0]["content"]
    assert content == [
        {"type": "text", "text": "stable stuff", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "volatile stuff"},
    ]


def test_prompt_without_cache_breakpoint_sends_a_plain_string(monkeypatch):
    captured = {}
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module_capturing_kwargs(captured))

    call_llm("no breakpoint here")

    assert captured["messages"][0]["content"] == "no breakpoint here"


def test_breakpoint_lookalike_in_untrusted_content_does_not_fool_the_split(monkeypatch):
    # The codebase block is untrusted repo content and sits before the real
    # breakpoint in write-chapter.md. A target repo containing the literal
    # marker string must not be treated as the real split point -- the real
    # breakpoint is always the last occurrence in a correctly-filled prompt.
    from crawl.core.call_llm import CACHE_BREAKPOINT

    captured = {}
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module_capturing_kwargs(captured))

    prompt = f"stable stuff{CACHE_BREAKPOINT}fake in untrusted content{CACHE_BREAKPOINT}real volatile stuff"
    call_llm(prompt)

    content = captured["messages"][0]["content"]
    assert content == [
        {
            "type": "text",
            "text": f"stable stuff{CACHE_BREAKPOINT}fake in untrusted content",
            "cache_control": {"type": "ephemeral"},
        },
        {"type": "text", "text": "real volatile stuff"},
    ]


def test_marker_with_empty_prefix_or_suffix_is_ignored_as_a_split_point(monkeypatch):
    # A marker echoed into LLM-generated prev_chapters text (untrusted-repo-
    # derived) could land right at the start or end of the prompt, producing
    # an empty prefix or suffix. Splitting there would either send an empty
    # content block to Anthropic or cache nothing useful -- both are worse
    # than treating the prompt as unsplit.
    from crawl.core.call_llm import CACHE_BREAKPOINT

    captured = {}
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module_capturing_kwargs(captured))
    call_llm(f"{CACHE_BREAKPOINT}everything after")
    assert captured["messages"][0]["content"] == f"{CACHE_BREAKPOINT}everything after"

    captured.clear()
    call_llm(f"everything before{CACHE_BREAKPOINT}")
    assert captured["messages"][0]["content"] == f"everything before{CACHE_BREAKPOINT}"


def _fake_openai_module_capturing_kwargs(captured, text="ok"):
    fake = types.ModuleType("openai")

    class Message:
        content = text

    class Choice:
        finish_reason = "stop"
        message = Message()

    class Usage:
        prompt_tokens = 0
        completion_tokens = 0

    class Resp:
        choices = [Choice()]
        usage = Usage()

    class Completions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return Resp()

    class Chat:
        completions = Completions()

    class OpenAI:
        def __init__(self, *a, **kw):
            self.chat = Chat()

    fake.OpenAI = OpenAI
    return fake


def test_cache_breakpoint_marker_is_stripped_for_non_anthropic_providers(monkeypatch):
    from crawl.core.call_llm import CACHE_BREAKPOINT

    monkeypatch.setenv("LLM_PROVIDER", "openai")
    captured = {}
    monkeypatch.setitem(sys.modules, "openai", _fake_openai_module_capturing_kwargs(captured))

    call_llm(f"stable stuff{CACHE_BREAKPOINT}volatile stuff")

    sent_prompt = captured["messages"][0]["content"]
    assert CACHE_BREAKPOINT not in sent_prompt
    assert sent_prompt == "stable stuffvolatile stuff"


def _install_fake_gemini_module(monkeypatch, captured, text="ok"):
    google = types.ModuleType("google")
    genai = types.ModuleType("google.genai")
    genai_types = types.ModuleType("google.genai.types")

    class GenerateContentConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    reply_text = text

    class Candidate:
        finish_reason = "STOP"

    class Usage:
        prompt_token_count = 0
        candidates_token_count = 0
        cached_content_token_count = 0

    class Resp:
        candidates = [Candidate()]
        text = reply_text
        usage_metadata = Usage()

    class Models:
        def generate_content(self, **kwargs):
            captured.update(kwargs)
            return Resp()

    class Client:
        def __init__(self, *a, **kw):
            self.models = Models()

    genai_types.GenerateContentConfig = GenerateContentConfig
    genai.types = genai_types
    genai.Client = Client
    google.genai = genai

    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setitem(sys.modules, "google.genai", genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", genai_types)


def test_cache_breakpoint_marker_is_stripped_for_gemini(monkeypatch):
    from crawl.core.call_llm import CACHE_BREAKPOINT

    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    captured = {}
    _install_fake_gemini_module(monkeypatch, captured)

    call_llm(f"stable stuff{CACHE_BREAKPOINT}volatile stuff")

    assert CACHE_BREAKPOINT not in captured["contents"]
    assert captured["contents"] == "stable stuffvolatile stuff"


def test_disk_cache_key_matches_the_marker_stripped_text_actually_sent(monkeypatch, tmp_path):
    # Every provider actually receives the marker stripped out (Anthropic as
    # a split content list, others as one string), so the on-disk cache key
    # must be derived from that same marker-stripped text -- keying on the
    # raw template text (marker included) would miss cache hits for
    # semantically identical requests.
    from crawl.core.call_llm import CACHE_BREAKPOINT, _cache_path

    call_llm_module.CACHE_DIR = str(tmp_path)
    prompt = f"stable stuff{CACHE_BREAKPOINT}volatile stuff"
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("end_turn", text="ok"))

    call_llm(prompt)

    expected_path = _cache_path("anthropic", "claude-sonnet-5-5", 16384, "stable stuffvolatile stuff")
    assert os.path.exists(expected_path)
    assert not os.path.exists(_cache_path("anthropic", "claude-sonnet-5-5", 16384, prompt))


def _fake_anthropic_module_stream_only(input_tokens, output_tokens, cache_read, cache_write, text="ok"):
    # `create` is present but poisoned. A regression to the non-streaming call
    # then fails with a message naming the cause, rather than with an incidental
    # AttributeError from a method that merely happened to be absent. The real
    # SDK exposes both methods, so the fake should too.
    fake = types.ModuleType("anthropic")

    class Usage:
        def __init__(self):
            self.input_tokens = input_tokens
            self.output_tokens = output_tokens
            self.cache_read_input_tokens = cache_read
            self.cache_creation_input_tokens = cache_write

    class Block:
        def __init__(self):
            self.type = "text"
            self.text = text

    class Resp:
        def __init__(self):
            self.stop_reason = "end_turn"
            self.content = [Block()]
            self.usage = Usage()

    class Messages:
        def stream(self, **kwargs):
            return _FakeStream(Resp())

        def create(self, **kwargs):
            raise AssertionError(
                "call_llm used the non-streaming messages.create(). The anthropic "
                "path must stream: a max_tokens above 21333 makes the SDK raise "
                "before the request is sent. See bead coderay-q2r.9.")

    class Anthropic:
        def __init__(self, *a, **kw):
            self.messages = Messages()

    fake.Anthropic = Anthropic
    return fake


def test_anthropic_call_uses_streaming_not_create(monkeypatch):
    # coderay backend analysis sets LLM_MAX_OUTPUT_TOKENS=32768, which the
    # SDK's non-streaming path rejects outright (ValueError: "Streaming is
    # required for operations that may take longer than 10 minutes."). A
    # The fake's `create` is poisoned, so a call_llm() that regresses to
    # `messages.create(...)` fails with a message naming the cause.
    call_llm_module.reset_usage()
    monkeypatch.setenv("LLM_MAX_OUTPUT_TOKENS", "32768")
    monkeypatch.setitem(
        sys.modules, "anthropic",
        _fake_anthropic_module_stream_only(input_tokens=100, output_tokens=50, cache_read=10, cache_write=5),
    )

    result = call_llm("prompt")

    assert result == "ok"
    record = call_llm_module.get_usage()[0]
    assert record["input_tokens"] == 100
    assert record["output_tokens"] == 50
    assert record["cache_read_tokens"] == 10
    assert record["cache_write_tokens"] == 5


def test_truncated_response_is_its_own_error_and_says_how_to_raise_the_cap(monkeypatch):
    """coderay-q2r.46. A truncation is deterministic (same prompt, same cap,
    same cut), so callers need to tell it from a transient failure, and the
    user needs to know which knob to turn."""
    from crawl.core.call_llm import ResponseTruncated
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("max_tokens"))
    monkeypatch.setenv("LLM_MAX_OUTPUT_TOKENS", "16384")
    with pytest.raises(ResponseTruncated, match=r"LLM_MAX_OUTPUT_TOKENS.*16384"):
        call_llm("prompt")


# coderay-5wu.21: .env.example ships LLM_MAX_OUTPUT_TOKENS blank, and sourcing
# the template exports the empty string.
def test_a_blank_max_output_tokens_means_unset(monkeypatch):
    from crawl.core.call_llm import DEFAULT_MAX_OUTPUT_TOKENS, max_output_tokens
    monkeypatch.setenv("LLM_MAX_OUTPUT_TOKENS", "")
    assert max_output_tokens() == DEFAULT_MAX_OUTPUT_TOKENS


@pytest.mark.parametrize("bad", ["lots", "1.5", "0", "-3"])
def test_a_bad_max_output_tokens_names_the_variable_and_stops_before_any_call(monkeypatch, bad):
    from crawl.core.call_llm import max_output_tokens
    monkeypatch.setenv("LLM_MAX_OUTPUT_TOKENS", bad)
    with pytest.raises(SystemExit, match=f"LLM_MAX_OUTPUT_TOKENS.*{bad!r}"):
        max_output_tokens()


def test_positive_int_is_the_one_rule_for_count_knobs():
    from crawl.core.text import positive_int
    assert positive_int("42") == 42 and positive_int(" 7 ") == 7
    for bad in ("", "lots", "1.5", "0", "-3"):
        with pytest.raises(ValueError, match="positive whole number"):
            positive_int(bad)


# The prompt size that actually crashed a run: 2,999,828 chars counted
# 1,385,407 tokens against claude-sonnet-5's 1,000,000 ceiling (coderay-cvi).
OVERSIZED_PROMPT = "x" * 2_999_828


def _fake_anthropic_module_that_records_calls(text="ok"):
    """A fake whose stream() records that it was reached, so a test can assert
    the guard fired before any SDK call was made."""
    fake = _fake_anthropic_module_with_usage(
        input_tokens=1, output_tokens=1, cache_read=0, cache_write=0, text=text,
    )
    fake.stream_calls = []
    inner = fake.Anthropic

    class Recording(inner):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            real_stream = self.messages.stream

            def stream(**kwargs):
                fake.stream_calls.append(kwargs)
                return real_stream(**kwargs)

            self.messages.stream = stream

    fake.Anthropic = Recording
    return fake


def _fake_anthropic_module_raising(api_message, status=400):
    """A fake whose stream() raises the SDK's size-refusal class for `status`,
    carrying `api_message` the way a real one does: in a parsed body, with
    str() rendering as `Error code: N - {body}` (anthropic/_base_client.py),
    not as the bare sentence."""
    fake = types.ModuleType("anthropic")

    class APIStatusError(Exception):
        def __init__(self, body):
            self.body = body
            super().__init__(f"Error code: {status} - {body}")

    class BadRequestError(APIStatusError):
        pass

    # The SDK's 413 class. Its old name, RequestTooLargeError, survives in SDK
    # 2.18 only as a deprecated alias, so the fake leaves it out: a handler
    # still matching the old name fails here (agent-projects-iaq1.3).
    class ContentTooLargeError(APIStatusError):
        pass

    raised = ContentTooLargeError if status == 413 else BadRequestError
    body = {"type": "error",
            "error": {"type": "invalid_request_error", "message": api_message}}

    class Messages:
        def stream(self, **kwargs):
            raise raised(body)

    class Anthropic:
        def __init__(self, *a, **kw):
            self.messages = Messages()

    fake.APIStatusError = APIStatusError
    fake.BadRequestError = BadRequestError
    fake.ContentTooLargeError = ContentTooLargeError
    fake.Anthropic = Anthropic
    return fake


def test_oversized_prompt_is_refused_before_any_sdk_call(monkeypatch):
    fake = _fake_anthropic_module_that_records_calls()
    monkeypatch.setitem(sys.modules, "anthropic", fake)

    with pytest.raises(call_llm_module.PromptTooLarge) as excinfo:
        call_llm(OVERSIZED_PROMPT)

    assert fake.stream_calls == []
    message = str(excinfo.value)
    assert "claude-sonnet-5-5" in message
    assert "1,000,000" in message
    assert "--codebase-budget" in message


def test_normal_prompt_is_not_refused(monkeypatch):
    fake = _fake_anthropic_module_that_records_calls(text="fine")
    monkeypatch.setitem(sys.modules, "anthropic", fake)

    assert call_llm("a modest prompt") == "fine"
    assert len(fake.stream_calls) == 1


def test_model_with_no_published_ceiling_skips_the_guard(monkeypatch):
    # An unknown ceiling must mean "don't check", never a guessed number.
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-unpublished-9")
    fake = _fake_anthropic_module_that_records_calls(text="through")
    monkeypatch.setitem(sys.modules, "anthropic", fake)

    assert call_llm(OVERSIZED_PROMPT) == "through"
    assert len(fake.stream_calls) == 1


def test_cached_oversized_prompt_is_served_rather_than_refused(monkeypatch):
    # A prompt already in the cache succeeded once, costs nothing to serve,
    # and reaches no provider -- the guard must not stand in front of it.
    fake = _fake_anthropic_module_that_records_calls()
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    _cache_put("anthropic", "claude-sonnet-5-5",
               call_llm_module.DEFAULT_MAX_OUTPUT_TOKENS,
               OVERSIZED_PROMPT, "from cache")

    assert call_llm(OVERSIZED_PROMPT) == "from cache"
    assert fake.stream_calls == []


def test_too_long_rejection_from_the_api_is_reported_clearly(monkeypatch):
    # The guard's estimate can be beaten by a denser-than-measured prompt, so
    # the provider's own refusal must still read as a budget problem.
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module_raising(
        "prompt is too long: 1385407 tokens > 1000000 maximum"))

    with pytest.raises(call_llm_module.PromptTooLarge) as excinfo:
        call_llm("short enough to pass the estimate")

    message = str(excinfo.value)
    assert "prompt is too long: 1385407 tokens > 1000000 maximum" in message
    assert "--codebase-budget" in message
    assert "LLM_MAX_OUTPUT_TOKENS" in message


def test_the_reported_refusal_carries_no_dict_repr(monkeypatch):
    # The SDK renders str() on a status error as `Error code: N - {body}` with
    # the parsed body inlined, so stringifying the exception drops a dict repr
    # into the middle of the remediation line and buries the two numbers the
    # user needs. The message comes out of the body instead.
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module_raising(
        "prompt is too long: 1385407 tokens > 1000000 maximum"))

    with pytest.raises(call_llm_module.PromptTooLarge) as excinfo:
        call_llm("short enough to pass the estimate")

    message = str(excinfo.value)
    assert "Error code:" not in message
    assert "{" not in message and "'" not in message


def test_a_request_over_the_byte_limit_is_reported_as_a_size_problem(monkeypatch):
    # 413 arrives as ContentTooLargeError, a sibling of BadRequestError rather
    # than a subclass, so catching the 400 alone misses it. Its status is the
    # whole diagnosis, so it needs no wording match.
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module_raising(
        "request body too large", status=413))

    with pytest.raises(call_llm_module.PromptTooLarge) as excinfo:
        call_llm("small by token count, past the transport limit by bytes")

    assert "--codebase-budget" in str(excinfo.value)


def test_other_bad_requests_are_left_alone(monkeypatch):
    # Only a size refusal is a budget problem; anything else must keep its own
    # type and message rather than being mislabelled.
    fake = _fake_anthropic_module_raising("temperature: unsupported")
    monkeypatch.setitem(sys.modules, "anthropic", fake)

    with pytest.raises(fake.BadRequestError):
        call_llm("a prompt with a bad parameter")


def test_a_differently_worded_size_refusal_is_not_mistaken_for_one(monkeypatch):
    # The 400 match is a case-sensitive substring of provider copy. Pinning the
    # exact recorded wording documents the assumption: reword it and the
    # handler stops firing, which this test is what reports.
    fake = _fake_anthropic_module_raising("Prompt Is Too Long: 1385407 tokens")
    monkeypatch.setitem(sys.modules, "anthropic", fake)

    with pytest.raises(fake.BadRequestError):
        call_llm("a refusal whose wording drifted")


def test_sdk_size_refusal_classes_are_named(monkeypatch):
    """The handler resolves its catch targets by name off the installed SDK, so
    a rename would leave it matching nothing while every faked test stayed
    green. anthropic is a core dependency, so this needs no network or key."""
    monkeypatch.delitem(sys.modules, "anthropic", raising=False)
    import anthropic

    for name in call_llm_module._SIZE_REFUSAL_NAMES:
        cls = getattr(anthropic, name, None)
        assert isinstance(cls, type), f"anthropic.{name} is gone"
        assert issubclass(cls, Exception), f"anthropic.{name} is not an exception"
        # A name the SDK keeps only as an alias is on its way out; RequestTooLargeError
        # became one for ContentTooLargeError in SDK 2.18 (agent-projects-iaq1.3).
        assert cls.__name__ == name, f"anthropic.{name} is an alias for {cls.__name__}"

    assert len(call_llm_module._size_refusal_errors()) == len(
        call_llm_module._SIZE_REFUSAL_NAMES)


# 1,000,000 tokens at the measured 2.1653 density: the largest prompt that
# genuinely fits under claude-sonnet-5's ceiling. The guard must let it by, or
# it is refusing work that would have succeeded.
LARGEST_FITTING_PROMPT = "x" * 2_165_300


def test_a_large_prompt_that_genuinely_fits_is_not_refused(monkeypatch):
    fake = _fake_anthropic_module_that_records_calls(text="fits")
    monkeypatch.setitem(sys.modules, "anthropic", fake)

    assert call_llm(LARGEST_FITTING_PROMPT) == "fits"
    assert len(fake.stream_calls) == 1


def test_the_guard_admits_a_prompt_estimating_exactly_the_ceiling(monkeypatch):
    # The comparison is `>`, so an estimate landing on the ceiling is allowed.
    fake = _fake_anthropic_module_that_records_calls(text="exact")
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    at_ceiling = "x" * int(1_000_000 * call_llm_module.CHARS_PER_TOKEN)

    assert call_llm(at_ceiling) == "exact"
    assert len(fake.stream_calls) == 1


def test_the_guard_refuses_one_token_over_the_ceiling(monkeypatch):
    fake = _fake_anthropic_module_that_records_calls()
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    over = "x" * (int(1_000_000 * call_llm_module.CHARS_PER_TOKEN) + 3)

    with pytest.raises(call_llm_module.PromptTooLarge):
        call_llm(over)
    assert fake.stream_calls == []


def test_the_guard_measures_the_text_actually_sent(monkeypatch):
    # The cache-breakpoint marker is stripped before the prompt goes out, so
    # the marker's own characters must not count toward the estimate.
    fake = _fake_anthropic_module_that_records_calls(text="marker ok")
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    body = int(1_000_000 * call_llm_module.CHARS_PER_TOKEN)
    # Over the ceiling with the marker counted, exactly on it without.
    prompt = "x" * (body // 2) + call_llm_module.CACHE_BREAKPOINT + "x" * (body - body // 2)

    assert call_llm(prompt) == "marker ok"
    assert len(fake.stream_calls) == 1


def test_the_refusal_names_the_estimate_it_computed(monkeypatch):
    fake = _fake_anthropic_module_that_records_calls()
    monkeypatch.setitem(sys.modules, "anthropic", fake)

    with pytest.raises(call_llm_module.PromptTooLarge) as excinfo:
        call_llm(OVERSIZED_PROMPT)

    # Pins the formula, not just the fact of a refusal.
    assert "1,199,931" in str(excinfo.value)
    assert "2,999,828" in str(excinfo.value)


def test_an_unguarded_model_is_reported_once_per_run(monkeypatch, capsys):
    # Not guessing a ceiling is right; saying nothing about it is not, or a
    # later provider refusal looks like it came from nowhere.
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-unpublished-9")
    monkeypatch.setitem(sys.modules, "anthropic",
                        _fake_anthropic_module_that_records_calls(text="ok"))
    call_llm_module.reset_usage()

    call_llm("first")
    call_llm("second")

    err = capsys.readouterr().err
    assert err.count("no input-token ceiling recorded") == 1
    assert "claude-unpublished-9" in err


def test_a_deterministic_refusal_is_not_retried_by_a_node():
    """PocketFlow's Node retries on `except Exception`, and a size refusal is
    deterministic, so a retry re-uploads the same prompt to earn the same
    verdict. PromptTooLarge derives from SystemExit to stay out of that."""
    from pocketflow import Node

    attempts = []

    class Refusing(Node):
        def __init__(self):
            super().__init__(max_retries=3, wait=0)

        def exec(self, prep_res):
            attempts.append(1)
            raise call_llm_module._too_large("prompt is about 9 tokens")

    with pytest.raises(call_llm_module.PromptTooLarge):
        Refusing()._exec(None)

    assert len(attempts) == 1


def test_a_deterministic_refusal_still_lets_a_run_keep_its_results(tmp_path):
    """Bypassing the retry loop must not also bypass keeping_results, or a
    refusal throws away every paid result the run already had."""
    from crawl.core.runner import keeping_results

    dumped = []

    def step():
        raise call_llm_module._too_large("prompt is about 9 tokens")

    with pytest.raises(call_llm_module.PromptTooLarge):
        keeping_results(step, {"chapters": ["one"]}, str(tmp_path),
                        lambda shared, out: dumped.append(shared) or "state.json")

    assert dumped == [{"chapters": ["one"]}]


def test_prompt_too_large_is_importable_from_core():
    # ResponseTruncated is re-exported for the node that catches it; a node
    # cannot handle this one by the same convention unless it is too.
    from crawl.core import PromptTooLarge

    assert PromptTooLarge is call_llm_module.PromptTooLarge


def test_a_truncated_response_is_not_retried_by_a_node():
    """A truncation is deterministic for a given prompt and cap, and unlike an
    oversized prompt the retry is billed: it re-runs a whole generation to hit
    the same cap (coderay-n9j)."""
    from pocketflow import Node

    attempts = []

    class Truncating(Node):
        def __init__(self):
            super().__init__(max_retries=3, wait=0)

        def exec(self, prep_res):
            attempts.append(1)
            raise call_llm_module._truncated("response truncated")

    with pytest.raises(call_llm_module.ResponseTruncated):
        Truncating()._exec(None)

    assert len(attempts) == 1


def test_a_truncated_response_still_lets_a_run_keep_its_results(tmp_path):
    from crawl.core.runner import keeping_results

    dumped = []

    def step():
        raise call_llm_module._truncated("response truncated")

    with pytest.raises(call_llm_module.ResponseTruncated):
        keeping_results(step, {"chapters": ["one"]}, str(tmp_path),
                        lambda shared, out: dumped.append(shared) or "state.json")

    assert dumped == [{"chapters": ["one"]}]


def test_every_deterministic_failure_stays_out_of_a_retry_loop():
    """The tuple is what a node names to survive one of these, so a class added
    to it that a retry loop would still catch defeats the point."""
    for cls in call_llm_module.DETERMINISTIC_FAILURES:
        assert issubclass(cls, SystemExit), f"{cls.__name__} is not a SystemExit"
        assert not issubclass(cls, Exception), f"{cls.__name__} is still an Exception"

    assert set(call_llm_module.DETERMINISTIC_FAILURES) == {
        call_llm_module.ResponseTruncated, call_llm_module.PromptTooLarge,
        call_llm_module.RequestDeclined}


def _caught_names(handler):
    """Every name an `except` clause catches, bare or dotted.

    `ast.Attribute` is read as well as `ast.Name` so that
    `core.DETERMINISTIC_FAILURES` counts as naming the tuple. Without it a
    correct handler written through a module alias reads as a hole, and a
    warning that fires on correct code is worse than none (PR #187 review).
    """
    names = set()
    for n in ast.walk(handler.type):
        if isinstance(n, ast.Name):
            names.add(n.id)
        elif isinstance(n, ast.Attribute):
            names.add(n.attr)
    return names


def _handlers(tree):
    """Every `except` clause in `tree` that names something, with what it catches."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and node.type is not None:
            yield node, _caught_names(node)


def test_the_handler_sweep_reads_both_bare_and_dotted_names():
    """The sweep below is only worth its assert if this reads real clauses.

    A silent regression here (a walk that stops matching, an attribute form it
    drops) turns the sweep into a test that passes because it inspected
    nothing. These four snippets are the shapes the rule has to tell apart.
    """
    tree = ast.parse(
        "try: pass\n"
        "except AssertionError: pass\n"
        "try: pass\n"
        "except (AssertionError,) + DETERMINISTIC_FAILURES: pass\n"
        "try: pass\n"
        "except (AssertionError,) + core.DETERMINISTIC_FAILURES: pass\n"
        "try: pass\n"
        "except ValueError: pass\n")
    caught = [names for _h, names in _handlers(tree)]
    assert caught == [
        {"AssertionError"},
        {"AssertionError", "DETERMINISTIC_FAILURES"},
        {"AssertionError", "core", "DETERMINISTIC_FAILURES"},
        {"ValueError"},
    ]


def test_a_node_that_degrades_on_a_bad_reply_also_survives_a_deterministic_one():
    """The sweep coderay-mvy asked for, as a rule rather than a snapshot.

    Two ways a node promises to degrade, and both are checked:

    - It catches AssertionError around its own call. That is what yaml_call
      and json_call raise once their retries are spent, so it is how a node
      says "a reply I cannot use costs the section, not the run".
    - It overrides exec_fallback, which is PocketFlow's own hook for the same
      promise and the one OverviewNode keeps (coderay-n9j).

    A prompt that overruns the output cap, or is refused for its size, arrives
    instead as a DETERMINISTIC_FAILURE. Those derive from SystemExit, so they
    slip past an `except AssertionError`, past the node's retry loop (which
    catches Exception), and past exec_fallback, which the loop is what calls.
    Either promise therefore needs the tuple named in exec, or it has a hole in
    exactly the case that costs the most. EndpointSequence had that hole
    (coderay-mvy).

    What this does NOT cover, so the next reader does not over-trust it: a
    handler outside a file named nodes.py, and a node that degrades by catching
    `Exception` or `_REPLY_ERRORS` instead, which miss SystemExit the same way.
    Neither shape exists today (PR #187 review).
    """
    modules = sorted(pathlib.Path(crawl.__file__).parent.rglob("nodes.py"))
    assert modules, "no node modules found to sweep"

    holes = []
    for path in modules:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        where = f"{path.parent.name}/{path.name}"
        for handler, names in _handlers(tree):
            if "AssertionError" in names and "DETERMINISTIC_FAILURES" not in names:
                holes.append(f"{where}:{handler.lineno} catches {sorted(names)}")
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            methods = {m.name for m in node.body if isinstance(m, ast.FunctionDef)}
            if "exec_fallback" not in methods:
                continue
            exec_body = next((m for m in node.body
                              if isinstance(m, ast.FunctionDef) and m.name == "exec"), None)
            names = set()
            if exec_body is not None:
                names = {n for _h, caught in _handlers(exec_body) for n in caught}
            if "DETERMINISTIC_FAILURES" not in names:
                holes.append(f"{where}:{node.lineno} {node.name} overrides "
                             f"exec_fallback but exec does not reach it for a "
                             f"deterministic failure")
    assert not holes, (
        "these promise to degrade on a bad reply but not on a deterministic one: "
        + "; ".join(holes))


def _install_fake_gemini_finishing(monkeypatch, finish_reason, text="partial"):
    """A Gemini fake whose single candidate stops for `finish_reason`."""
    google = types.ModuleType("google")
    genai = types.ModuleType("google.genai")
    genai_types = types.ModuleType("google.genai.types")

    class GenerateContentConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class Usage:
        prompt_token_count = 10
        candidates_token_count = 5
        cached_content_token_count = 0

    class Candidate:
        pass

    Candidate.finish_reason = finish_reason

    class Resp:
        def __init__(self):
            self.candidates = [Candidate()]
            self.text = text
            self.usage_metadata = Usage()

    class Models:
        def generate_content(self, **kwargs):
            return Resp()

    class Client:
        def __init__(self, *a, **kw):
            self.models = Models()

    genai_types.GenerateContentConfig = GenerateContentConfig
    genai.types = genai_types
    genai.Client = Client
    google.genai = genai
    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setitem(sys.modules, "google.genai", genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", genai_types)


def test_gemini_reports_the_output_cap_as_a_truncation(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    _install_fake_gemini_finishing(monkeypatch, "MAX_TOKENS")

    with pytest.raises(call_llm_module.ResponseTruncated, match="LLM_MAX_OUTPUT_TOKENS"):
        call_llm("prompt")


@pytest.mark.parametrize("finish_reason", [
    "SAFETY", "RECITATION", "LANGUAGE", "OTHER", "BLOCKLIST",
    "PROHIBITED_CONTENT", "SPII", "MALFORMED_FUNCTION_CALL",
])
def test_gemini_content_blocks_stay_retryable(monkeypatch, finish_reason):
    """MAX_TOKENS is the only FinishReason that means the output cap; the rest
    are content and function-call blocks, several of them sampling-dependent.
    Reporting one as a truncation both advises a knob that cannot fix it and,
    since a truncation now bypasses the retry loop, kills a run that another
    attempt could have completed (coderay-n9j)."""
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    _install_fake_gemini_finishing(monkeypatch, finish_reason)

    with pytest.raises(RuntimeError) as excinfo:
        call_llm("prompt")

    assert not isinstance(excinfo.value, call_llm_module.ResponseTruncated)
    assert not isinstance(excinfo.value, call_llm_module.EmptyReply)
    assert finish_reason in str(excinfo.value)
    assert "LLM_MAX_OUTPUT_TOKENS" not in str(excinfo.value)


def test_a_gemini_content_block_is_retried_by_a_node(monkeypatch):
    """It is not deterministic: the same prompt sampled again often completes."""
    from pocketflow import Node

    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    _install_fake_gemini_finishing(monkeypatch, "RECITATION")
    attempts = []

    class Calling(Node):
        def __init__(self):
            super().__init__(max_retries=3, wait=0)

        def exec(self, prep_res):
            attempts.append(1)
            return call_llm(f"prompt {len(attempts)}")

    with pytest.raises(RuntimeError):
        Calling()._exec(None)

    assert len(attempts) == 3


def _install_fake_sdk(monkeypatch, provider, text="ok"):
    """Stand the named provider's SDK up as a fake. openai and google-genai are
    optional extras, absent in CI, so a test that reaches a provider branch
    without one raises ImportError rather than exercising the branch; with the
    extras installed it would open a real socket instead."""
    if provider == "anthropic":
        monkeypatch.setitem(sys.modules, "anthropic",
                            _fake_anthropic_module_that_records_calls(text=text))
    elif provider == "openai":
        monkeypatch.setitem(sys.modules, "openai",
                            _fake_openai_module_with_usage(1, 1, text=text))
    else:
        _install_fake_gemini_module_with_usage(monkeypatch, 1, 1, 0, text=text)


@pytest.mark.parametrize("provider,model,ceiling", [
    ("openai", "gpt-5.6-terra", 922_000),
    ("gemini", "gemini-3.8-flash", 1_048_576),
])
def test_the_guard_applies_to_every_provider_with_a_recorded_ceiling(
        monkeypatch, provider, model, ceiling):
    """The guard is provider-agnostic: it applies to any model whose ceiling is
    recorded (coderay-8vk). The fake SDK is what makes a missing ceiling fail
    as an absent refusal rather than as an ImportError."""
    monkeypatch.setenv("LLM_PROVIDER", provider)
    monkeypatch.setenv(f"{provider.upper()}_API_KEY", "test-key")
    _install_fake_sdk(monkeypatch, provider)
    over = "x" * (int(ceiling * call_llm_module.CHARS_PER_TOKEN) + 3)

    with pytest.raises(call_llm_module.PromptTooLarge) as excinfo:
        call_llm(over)

    message = str(excinfo.value)
    assert model in message
    # Pins the figure, which is what catches a ceiling transposed off the
    # wrong row of the vendor's page.
    assert f"{ceiling:,}" in message


@pytest.mark.parametrize("provider", ["anthropic", "openai", "gemini"])
def test_a_default_model_run_reports_no_unguarded_warning(monkeypatch, provider, capsys):
    """The skip warning is the signal that a model is unchecked, so a run on a
    default model must not emit it. Driving a real call through the branch
    catches a resolved model name that fails the table lookup, which a lookup
    by literal cannot."""
    monkeypatch.setenv("LLM_PROVIDER", provider)
    monkeypatch.setenv(f"{provider.upper()}_API_KEY", "test-key")
    _install_fake_sdk(monkeypatch, provider, text="fine")

    assert call_llm("a modest prompt") == "fine"

    err = capsys.readouterr().err
    _, model = call_llm_module.resolve_provider_and_model()
    assert "no input-token ceiling recorded" not in err, (
        f"{provider}/{model} resolved to a model with no recorded ceiling")


def test_stopping_at_the_context_window_is_not_passed_off_as_a_whole_answer(monkeypatch):
    """Anthropic's window spans the response, so input plus max_tokens can pass
    the input check and still run out mid-generation. Only stop_reason
    max_tokens was recognized, so this one fell through and the partial text
    returned as if complete (coderay-8vk)."""
    monkeypatch.setitem(sys.modules, "anthropic",
                        _fake_anthropic_module("model_context_window_exceeded",
                                               text="half an answer"))

    with pytest.raises(call_llm_module.ResponseTruncated) as excinfo:
        call_llm("prompt")

    message = str(excinfo.value)
    assert "model_context_window_exceeded" in message
    # Raising the output cap cannot help when the window is what ran out.
    assert "--codebase-budget" in message


def test_an_openai_length_stop_names_both_knobs(monkeypatch):
    """finish_reason=length covers the requested output cap and the context
    window alike, and the reply cannot say which. Advising a raise alone would
    make the window case worse."""
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setitem(sys.modules, "openai", _fake_openai_module_with_usage(
        1, 1, text="half an answer", finish_reason="length"))

    with pytest.raises(call_llm_module.ResponseTruncated) as excinfo:
        call_llm("prompt")

    message = str(excinfo.value)
    assert "--codebase-budget" in message
    assert "LLM_MAX_OUTPUT_TOKENS" in message


# --- the prompt log and links (agent-projects-fqos) --------------------------

@pytest.fixture
def prompt_log_on(monkeypatch, tmp_path):
    """The prompt log turned on, a fake provider, an output folder, and a file
    outside that folder that has to stay as it is."""
    monkeypatch.setenv("CRAWL_PROMPT_LOG", "1")
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("end_turn", text="ok"))
    out = tmp_path / "out"
    out.mkdir()
    keep = tmp_path / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    return out, keep


@pytest.mark.parametrize("hard", [False, True])
def test_the_prompt_log_replaces_a_link_and_leaves_its_target_alone(prompt_log_on, hard):
    out, keep = prompt_log_on
    log = out / "prompt_log.jsonl"
    log.hardlink_to(keep) if hard else log.symlink_to(keep)

    open_prompt_log(str(out))
    call_llm("prompt")

    assert not log.is_symlink() and len(_read_log(log)) == 1
    assert keep.read_text(encoding="utf-8") == "keep"


def test_the_prompt_log_does_not_follow_a_link_put_there_after_the_start(prompt_log_on, tmp_path):
    out, keep = prompt_log_on
    log = out / "prompt_log.jsonl"
    open_prompt_log(str(out))

    log.symlink_to(keep)
    assert call_llm("first") == "ok"
    log.unlink()
    log.symlink_to(tmp_path / "nowhere.txt")
    assert call_llm("second") == "ok"

    assert keep.read_text(encoding="utf-8") == "keep"
    assert not (tmp_path / "nowhere.txt").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes to a read-only folder")
@pytest.mark.parametrize("hard", [False, True])
def test_a_prompt_log_that_cannot_be_removed_is_off_for_the_run(prompt_log_on, hard):
    out, keep = prompt_log_on
    log = out / "prompt_log.jsonl"
    log.hardlink_to(keep) if hard else log.symlink_to(keep)
    out.chmod(0o500)
    try:
        open_prompt_log(str(out))
        assert call_llm("prompt") == "ok"
    finally:
        out.chmod(0o700)
    assert keep.read_text(encoding="utf-8") == "keep"


def test_a_run_without_the_prompt_log_does_not_add_to_an_earlier_runs(prompt_log_on, monkeypatch):
    out, _ = prompt_log_on
    open_prompt_log(str(out))
    call_llm("first run")
    monkeypatch.delenv("CRAWL_PROMPT_LOG")
    open_prompt_log(str(out))
    call_llm("second run")
    assert len(_read_log(out / "prompt_log.jsonl")) == 1


def test_the_prompt_log_appears_with_the_first_call_and_not_before(prompt_log_on):
    out, _ = prompt_log_on
    open_prompt_log(str(out))
    assert list(out.iterdir()) == []


def test_the_prompt_log_gets_the_mode_the_umask_asks_for(prompt_log_on):
    out, _ = prompt_log_on
    before = os.umask(0o027)
    try:
        open_prompt_log(str(out))
        call_llm("prompt")
    finally:
        os.umask(before)
    assert stat.S_IMODE((out / "prompt_log.jsonl").stat().st_mode) == 0o640


# --- a model name that cannot be printed (agent-projects-fqos) ---------------

MODEL_VARIABLES = {"anthropic": "ANTHROPIC_MODEL", "openai": "OPENAI_MODEL", "gemini": "GEMINI_MODEL"}


@pytest.mark.parametrize("provider", list(MODEL_VARIABLES))
@pytest.mark.parametrize("character", ["\n", "\x1b", "\t", "\u202e", "\u2028"])
def test_a_model_name_with_an_unprintable_character_is_refused(monkeypatch, provider, character):
    variable = MODEL_VARIABLES[provider]
    monkeypatch.setenv("LLM_PROVIDER", provider)
    monkeypatch.setenv(variable, f"some-model{character}more")

    with pytest.raises(SystemExit) as stop:
        call_llm_module.resolve_provider_and_model()

    assert str(stop.value) == (
        f"{variable} holds a line break or another character that cannot be printed; "
        "set it to a model name")


@pytest.mark.parametrize("name", ["claude-sonnet-5-5", "ft:gpt-5.6-terra:team:name:id"])
@pytest.mark.parametrize("provider", list(MODEL_VARIABLES))
def test_a_printable_model_name_is_taken_as_given(monkeypatch, provider, name):
    monkeypatch.setenv("LLM_PROVIDER", provider)
    monkeypatch.setenv(MODEL_VARIABLES[provider], name)
    assert call_llm_module.resolve_provider_and_model() == (provider, name)


@pytest.mark.parametrize("provider", list(MODEL_VARIABLES))
def test_a_blank_model_variable_gives_the_same_model_as_an_unset_one(monkeypatch, provider):
    """.env.example ships all three blank (agent-projects-pju5)."""
    monkeypatch.setenv("LLM_PROVIDER", provider)
    unset = call_llm_module.resolve_provider_and_model()

    monkeypatch.setenv(MODEL_VARIABLES[provider], "")

    assert call_llm_module.resolve_provider_and_model() == unset
    assert unset[1]


def test_the_model_name_of_a_provider_not_in_use_is_not_checked(monkeypatch):
    monkeypatch.setenv("OPENAI_MODEL", "some-model\nmore")
    monkeypatch.setenv("GEMINI_MODEL", "some-model\nmore")
    assert call_llm_module.resolve_provider_and_model() == ("anthropic", "claude-sonnet-5-5")


@pytest.mark.parametrize("command", [["estimate-token-usage", "rules"], ["rules"], ["tour"]])
def test_the_cli_stops_on_an_unprintable_model_name_before_it_writes_or_calls(
        monkeypatch, tmp_path, capsys, command):
    from crawl import cli
    repo = tmp_path / "toy_repo"
    repo.mkdir()
    (repo / "server.py").write_text("def handler():\n    return 1\n", encoding="utf-8")
    monkeypatch.chdir(repo)
    monkeypatch.setitem(sys.modules, "anthropic", None)  # an import of it would raise
    monkeypatch.setenv("ANTHROPIC_MODEL", "some-model\nmore")
    # A tiny budget in the shell would leave the estimate nothing to price, and
    # so no reason to look at the model.
    monkeypatch.delenv("CODEBASE_BUDGET", raising=False)
    monkeypatch.setattr(sys, "argv", ["crawl", *command, "."])

    with pytest.raises(SystemExit, match="^ANTHROPIC_MODEL holds a line break"):
        cli.main()

    printed = capsys.readouterr()
    assert printed.out == "" and "some-model" not in printed.err
    assert [p.name for p in repo.iterdir()] == ["server.py"]


# ---- agent-projects-8c3n: one function says whether the response cache is on

def test_llm_cache_0_neither_reads_nor_writes_a_saved_reply(monkeypatch, tmp_path):
    monkeypatch.delenv("LLM_CACHE", raising=False)
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module("end_turn", text="a new reply"))
    model, cap = call_llm_module.DEFAULT_ANTHROPIC_MODEL, call_llm_module.max_output_tokens()
    _cache_put("anthropic", model, cap, "asked before", "a saved reply")
    assert call_llm("asked before") == "a saved reply"
    saved = sorted(os.listdir(tmp_path))

    monkeypatch.setenv("LLM_CACHE", "0")

    assert call_llm("asked before") == "a new reply"
    assert call_llm("never asked") == "a new reply"
    assert sorted(os.listdir(tmp_path)) == saved
    assert json.loads((tmp_path / saved[0]).read_text(encoding="utf-8"))["response"] == "a saved reply"


# ---- agent-projects-undd: a reply that cannot be saved is used anyway

def _not_saved(folder, reason):
    return (f"Warning: could not save a reply in the response cache {folder}: {reason}. "
            "The run goes on with the reply, but a rerun pays again for any reply that is not saved.\n")


@pytest.fixture
def paid_calls(monkeypatch):
    """The calls a fake provider was paid for, at the start of a run with the
    response cache on. Every reply is "a paid reply"."""
    monkeypatch.delenv("LLM_CACHE", raising=False)
    fake = _fake_anthropic_module_that_records_calls(text="a paid reply")
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    call_llm_module.reset_usage()
    return fake.stream_calls


@pytest.fixture
def blocked_cache(monkeypatch, tmp_path):
    """A cache folder that cannot be created, since a file is in its place.
    Fails for root too, which a read-only folder does not."""
    folder = tmp_path / "blocked"
    folder.write_text("a file", encoding="utf-8")
    monkeypatch.setattr(call_llm_module, "CACHE_DIR", str(folder))
    return folder


@pytest.fixture
def cache_folder(monkeypatch, tmp_path):
    """An empty cache folder that works."""
    folder = tmp_path / "cache"
    folder.mkdir(mode=0o700)
    monkeypatch.setattr(call_llm_module, "CACHE_DIR", str(folder))
    return folder


def _entry(folder, prompt):
    """Where the reply to `prompt` is saved in `folder`."""
    return folder / os.path.basename(_cache_path(
        "anthropic", call_llm_module.DEFAULT_ANTHROPIC_MODEL, call_llm_module.max_output_tokens(), prompt))


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes to a read-only folder")
def test_a_cache_folder_that_cannot_be_created_does_not_lose_the_reply(
        monkeypatch, tmp_path, capsys, paid_calls):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(call_llm_module, "CACHE_DIR", str(home / "crawl"))
    home.chmod(0o500)
    try:
        assert call_llm("prompt") == "a paid reply"
    finally:
        home.chmod(0o700)

    assert len(paid_calls) == 1
    assert capsys.readouterr() == ("", _not_saved(home / "crawl", "Permission denied"))


def test_a_file_in_the_cache_folders_place_does_not_lose_the_reply(capsys, paid_calls, blocked_cache):
    assert call_llm("prompt") == "a paid reply"
    assert len(paid_calls) == 1
    assert capsys.readouterr() == ("", _not_saved(blocked_cache, "File exists"))
    assert blocked_cache.read_text(encoding="utf-8") == "a file"


def test_a_folder_in_an_entrys_place_does_not_lose_the_reply(capsys, paid_calls, cache_folder):
    _entry(cache_folder, "prompt").mkdir()
    assert call_llm("prompt") == "a paid reply"
    assert len(paid_calls) == 1
    assert capsys.readouterr() == ("", _not_saved(cache_folder, "Is a directory"))
    assert os.listdir(cache_folder) == [_entry(cache_folder, "prompt").name]


def _disk_full(*args, **kwargs):
    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), "a-random-temporary-name")


def _fill_the_disk(monkeypatch, when):
    """Make the disk full either when a temporary file is created or when text
    is written to one that was."""
    from crawl.core import files
    if when == "creating":
        monkeypatch.setattr(files.tempfile, "mkstemp", _disk_full)
        return
    real_fdopen = os.fdopen

    def fdopen(*args, **kwargs):
        fh = real_fdopen(*args, **kwargs)
        fh.write = _disk_full
        return fh

    monkeypatch.setattr(files.os, "fdopen", fdopen)


@pytest.mark.parametrize("when", ["creating", "writing"])
def test_a_full_disk_does_not_lose_the_reply(monkeypatch, capsys, paid_calls, cache_folder, when):
    with monkeypatch.context() as patched:
        _fill_the_disk(patched, when)
        assert call_llm("prompt") == "a paid reply"

    assert len(paid_calls) == 1
    assert capsys.readouterr() == ("", _not_saved(cache_folder, "No space left on device"))
    assert os.listdir(cache_folder) == [], "no temporary file stays behind"


def test_nothing_is_saved_in_a_cache_folder_whose_mode_cannot_be_set(
        monkeypatch, capsys, paid_calls, cache_folder):
    """The folder holds repository text, so one that might be open to others
    gets no reply."""
    real_chmod = os.chmod

    def chmod(path, mode, **kwargs):
        if path == str(cache_folder):
            raise PermissionError(errno.EPERM, os.strerror(errno.EPERM), path)
        real_chmod(path, mode, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(call_llm_module.os, "chmod", chmod)
        assert call_llm("prompt") == "a paid reply"

    assert len(paid_calls) == 1
    assert capsys.readouterr() == ("", _not_saved(cache_folder, "Operation not permitted"))
    assert os.listdir(cache_folder) == []


def test_the_warning_names_the_type_of_an_error_that_gives_no_reason(
        monkeypatch, capsys, paid_calls, cache_folder):
    def makedirs(*args, **kwargs):
        raise TimeoutError

    with monkeypatch.context() as patched:
        patched.setattr(call_llm_module.os, "makedirs", makedirs)
        assert call_llm("prompt") == "a paid reply"

    assert capsys.readouterr().err == _not_saved(cache_folder, "TimeoutError")


def test_the_warning_is_one_printable_line_whatever_the_cache_path_holds(
        monkeypatch, tmp_path, capsys, paid_calls):
    folder = tmp_path / "one\nWarning: two\x1b[2K"
    folder.write_text("a file", encoding="utf-8")
    monkeypatch.setattr(call_llm_module, "CACHE_DIR", str(folder))

    assert call_llm("prompt") == "a paid reply"

    err = capsys.readouterr().err
    assert err == _not_saved(tmp_path / "one Warning: two[2K", "File exists")
    assert err.count("\n") == 1 and err[:-1].isprintable()


def test_a_run_warns_once_however_many_replies_it_cannot_save(capsys, paid_calls, blocked_cache):
    warning = _not_saved(blocked_cache, "File exists")
    assert [call_llm("one"), call_llm("two")] == ["a paid reply"] * 2
    assert len(paid_calls) == 2
    assert capsys.readouterr().err == warning

    call_llm_module.reset_usage()  # the next run
    call_llm("three")
    assert capsys.readouterr().err == warning


def test_a_later_reply_is_saved_once_the_disk_has_room(monkeypatch, capsys, paid_calls, cache_folder):
    with monkeypatch.context() as patched:
        _fill_the_disk(patched, "writing")
        call_llm("one")
    call_llm("two")
    assert os.listdir(cache_folder) == [_entry(cache_folder, "two").name]

    assert call_llm("two") == "a paid reply"
    assert len(paid_calls) == 2, "the saved reply is not paid for again"
    assert capsys.readouterr().err == _not_saved(cache_folder, "No space left on device")


def test_a_node_does_not_pay_again_for_a_reply_that_was_not_saved(capsys, paid_calls, blocked_cache):
    from pocketflow import Node

    class Asking(Node):
        def exec(self, prep_res):
            return call_llm("prompt")

    assert Asking(max_retries=3, wait=0)._exec(None) == "a paid reply"
    assert len(paid_calls) == 1
    assert capsys.readouterr().err == _not_saved(blocked_cache, "File exists")


def test_a_run_with_the_cache_off_says_nothing_about_a_cache_it_cannot_write(
        monkeypatch, capsys, paid_calls, blocked_cache):
    monkeypatch.setenv("LLM_CACHE", "0")
    assert call_llm("prompt") == "a paid reply"
    assert capsys.readouterr() == ("", "")


def test_only_a_failed_save_is_carried_on_from(monkeypatch, capsys, cache_folder):
    """A Ctrl-C and a programming error still stop the run."""
    call_llm_module.reset_usage()
    with pytest.raises(TypeError):
        _cache_put("anthropic", "claude-x", 100, "prompt", object())

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(call_llm_module.os, "makedirs", interrupted)
        with pytest.raises(KeyboardInterrupt):
            _cache_put("anthropic", "claude-x", 100, "prompt", "reply")

    assert capsys.readouterr() == ("", "")


# Reading runs before the paid call, so a reply that cannot be read is asked
# for, and saved over what was there.

@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a folder and a file of any mode")
@pytest.mark.parametrize("unreadable", ["folder", "entry"])
def test_a_saved_reply_that_cannot_be_read_is_asked_for_again(capsys, paid_calls, cache_folder, unreadable):
    call_llm("prompt")
    locked = cache_folder if unreadable == "folder" else _entry(cache_folder, "prompt")
    locked.chmod(0)
    try:
        assert call_llm("prompt") == "a paid reply"
    finally:
        locked.chmod(0o700)
    assert len(paid_calls) == 2

    assert call_llm("prompt") == "a paid reply"
    assert len(paid_calls) == 2, "the new reply is saved"
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("content", [b'{"response": "caf\xe9"}', b'{"response": "a paid re', b""],
                         ids=["not UTF-8", "cut short", "empty"])
def test_a_damaged_saved_reply_is_asked_for_again(capsys, paid_calls, cache_folder, content):
    _entry(cache_folder, "prompt").write_bytes(content)

    assert [call_llm("prompt"), call_llm("prompt")] == ["a paid reply"] * 2

    assert len(paid_calls) == 1, "the new reply is saved"
    assert capsys.readouterr() == ("", "")
