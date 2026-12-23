import pytest

import crawl.core.llm as llm
from crawl.core.call_llm import CACHE_BREAKPOINT, DETERMINISTIC_FAILURES, EmptyReply
from crawl.core.llm import extract_mermaid, parse_yaml


def test_parse_yaml_raises_value_error_on_missing_fence():
    # Must be a real exception, not assert -- assert is stripped under
    # `python -O`, which would silently break yaml_call's retry-on-bad-output
    # contract.
    with pytest.raises(ValueError, match="missing"):
        parse_yaml("no yaml fence here")


def test_extract_mermaid_returns_the_first_block_body():
    from crawl.core import extract_mermaid
    md = "intro\n\n```mermaid\nflowchart LR\n  a --> b\n```\n\ntail\n"
    assert extract_mermaid(md) == "flowchart LR\n  a --> b"

def test_extract_mermaid_returns_empty_when_absent():
    from crawl.core import extract_mermaid
    assert extract_mermaid("no diagram here") == ""
    assert extract_mermaid("") == ""
    assert extract_mermaid(None) == ""

def test_extract_mermaid_ignores_a_non_mermaid_fence():
    from crawl.core import extract_mermaid
    assert extract_mermaid("```python\nx = 1\n```") == ""


def test_extract_mermaid_returns_the_first_fence_when_no_kind_is_asked_for():
    md = "```mermaid\nflowchart LR\n  a --> b\n```\n\n```mermaid\nerDiagram\n  A ||--o{ B : has\n```"
    assert extract_mermaid(md).startswith("flowchart LR")


def test_extract_mermaid_picks_the_diagram_type_it_is_asked_for():
    """The distinguishing input is an ERD that is not the first fence.

    schema's hero renders an erDiagram; a reply opening with a flowchart would
    otherwise put the wrong diagram in the hero with nothing to signal it.
    """
    md = "```mermaid\nflowchart LR\n  a --> b\n```\n\n```mermaid\nerDiagram\n  A ||--o{ B : has\n```"
    assert extract_mermaid(md, "erDiagram").startswith("erDiagram")


def test_extract_mermaid_returns_nothing_when_the_asked_for_type_is_absent():
    """Better an empty hero than someone else's diagram in it."""
    assert extract_mermaid("```mermaid\nflowchart LR\n  a --> b\n```", "erDiagram") == ""


def test_render_and_llm_share_one_extract_mermaid():
    """Two copies drifted once already: only llm's learned the `kind` argument,
    so a caller reaching for render's got the first fence regardless."""
    from crawl.core import llm, render

    assert render.extract_mermaid is llm.extract_mermaid
    reply = "```mermaid\nflowchart LR\n  a-->b\n```\n```mermaid\nerDiagram\n  USER\n```"
    assert render.extract_mermaid(reply, "erDiagram").startswith("erDiagram")


@pytest.mark.parametrize("call,bad,good", [
    ("json_call", '```json\n[1, 2, 3]\n```', '```json\n[{"name": "era"}]\n```'),
    ("yaml_call", '```yaml\n- 1\n- 2\n```', '```yaml\n- name: era\n```'),
])
def test_a_reply_of_the_wrong_shape_retries_rather_than_escaping(monkeypatch, call, bad, good):
    """coderay-q2r.33. normalize() sees whatever the model returned.

    `"name" in 1` raises TypeError, which the original tuple did not catch, so
    all four retries were skipped and the caller's own except never matched.
    That is the exact shape NameEras hits: a list of scalars where it expects a
    list of era objects. The good reply on the third attempt is what proves the
    retries actually ran rather than the error being swallowed.
    """
    import crawl.core.llm as llm_module

    calls = []

    def fake(prompt):
        calls.append(prompt)
        return bad if len(calls) < 3 else good

    monkeypatch.setattr(llm_module, "call_llm", fake)

    def normalize(data):
        assert "name" in data[0]        # TypeError while data[0] is an int
        return data

    assert getattr(llm_module, call)(prompt="p", normalize=normalize) == [{"name": "era"}]
    assert len(calls) == 3, "the wrong-shaped replies must have been retried"


@pytest.mark.parametrize("call", ["json_call", "yaml_call"])
def test_a_transport_error_is_not_swallowed_by_the_retry_loop(monkeypatch, call):
    """Transport errors belong to the node's own max_retries, not here."""
    import crawl.core.llm as llm_module

    def boom(prompt):
        raise RuntimeError("connection reset")

    monkeypatch.setattr(llm_module, "call_llm", boom)
    with pytest.raises(RuntimeError, match="connection reset"):
        getattr(llm_module, call)(prompt="p", normalize=lambda d: d)


def test_parse_json_survives_a_fenced_block_inside_a_string_value():
    """raw_decode, not a closing-fence regex: a nested ``` inside a string value
    would truncate a regex-based parse at the wrong place."""
    from crawl.core.llm import parse_json

    reply = '```json\n{"note": "see ```mermaid\\ngraph LR\\n``` above", "n": 2}\n```'
    assert parse_json(reply) == {"note": "see ```mermaid\ngraph LR\n``` above", "n": 2}


@pytest.mark.parametrize("call", [llm.json_call, llm.yaml_call])
def test_an_error_raised_inside_call_llm_is_not_retried_as_a_bad_reply(monkeypatch, call):
    """coderay-q2r.41. A ValueError from the transport side (a non-numeric
    LLM_MAX_OUTPUT_TOKENS, say) is not a malformed reply; retrying it with a
    "return complete JSON" tail blames the model for a config error."""
    calls = []

    def boom(prompt):
        calls.append(prompt)
        raise ValueError("invalid literal for int() with base 10: 'lots'")

    monkeypatch.setattr(llm, "call_llm", boom)
    with pytest.raises(ValueError, match="lots"):
        call("p", lambda x: x)
    assert len(calls) == 1


@pytest.mark.parametrize("call,good", [("json_call", '```json\n[{"n": 1}]\n```'),
                                       ("yaml_call", "```yaml\n- n: 1\n```")])
def test_a_retry_tells_the_model_why_its_reply_was_rejected(monkeypatch, call, good):
    """agent-projects-p45y. The retry tail only asked for valid syntax, so a
    reply rejected for its content (eleven abstractions where ten is the most)
    came back the same on every try until the call gave up."""
    import crawl.core.llm as llm_module
    calls = []
    monkeypatch.setattr(llm_module, "call_llm", lambda prompt: calls.append(prompt) or good)

    def normalize(data):
        assert len(calls) > 1, "expected at most 10 items, got 11"
        return data

    getattr(llm_module, call)(prompt="p", normalize=normalize)
    assert "expected at most 10 items, got 11" in calls[1]
    assert calls[0] == "p"


def test_the_rejection_reason_in_a_retry_is_cut_short():
    """A normalize error can quote the reply it rejected; the retry carries
    enough to say what was wrong, not the reply back again."""
    from crawl.core.llm import _retry_reason
    assert len(_retry_reason(AssertionError("x" * 5000))) <= llm.RETRY_REASON_CHARS + 3


# ---- agent-projects-tdo1.1: a card reply that is rejected gets a real retry

CARD = "### Booking\nbody"
CARD_PROMPT = f"BUNDLE\n\n{CACHE_BREAKPOINT}\n\nTASK"
CARD_LINE = "\n\nYour previous reply was rejected: it had no `###` card in it. (retry {})"


def _card_replies(monkeypatch, *outcomes):
    """Fake call_llm with `outcomes` in order, an exception raised and a string
    returned. Returns the list the prompts land in."""
    left, sent = list(outcomes), []

    def fake(prompt):
        sent.append(prompt)
        outcome = left.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(llm, "call_llm", fake)
    return sent


def test_card_call_sends_the_prompt_as_is_and_returns_the_stripped_reply(monkeypatch):
    sent, rejected = _card_replies(monkeypatch, f"\n{CARD}\n\n"), {}
    assert llm.card_call(CARD_PROMPT, rejected, "no cards") == CARD
    assert sent == [CARD_PROMPT]
    assert rejected == {}


@pytest.mark.parametrize("reply", ["prose, no cards", "## Two hashes only", "  \n "])
def test_card_call_rejects_a_reply_with_no_card_after_one_call(monkeypatch, reply):
    """One call, because the node's own tries are the only retry loop. A reply
    of only spaces is cached like any other, so it counts as rejected."""
    sent, rejected = _card_replies(monkeypatch, reply), {}
    with pytest.raises(AssertionError) as e:
        llm.card_call(CARD_PROMPT, rejected, "menu produced no cards")
    assert str(e.value) == "menu produced no cards"
    assert len(sent) == 1
    assert rejected == {CARD_PROMPT: 1}


@pytest.mark.parametrize("reply", [
    "Sorry, my previous reply had no `###` card in it. The API has 3 groups.",
    "Intro.\n\n#### Booking\nbody",
    "Intro.\n\n###Booking\nbody",
], ids=["inside a sentence", "four hashes", "no space"])
def test_card_call_rejects_hashes_that_do_not_start_a_card(monkeypatch, reply):
    """The page cuts a card where a line starts with `### `, so a reply that
    only mentions one renders no cards. The rejection line itself says `###`,
    which a model may repeat back."""
    sent, rejected = _card_replies(monkeypatch, reply), {}
    with pytest.raises(AssertionError, match="no cards"):
        llm.card_call(CARD_PROMPT, rejected, "no cards")
    assert len(sent) == 1
    assert rejected == {CARD_PROMPT: 1}


def test_card_call_accepts_a_card_after_an_opener(monkeypatch):
    reply = f"This API is about booking.\n\n{CARD}"
    _card_replies(monkeypatch, reply)
    assert llm.card_call(CARD_PROMPT, {}, "no cards") == reply


def test_card_call_numbers_the_line_after_each_rejected_reply(monkeypatch):
    """The number keeps the third prompt off the second's cached reply. The
    text before the breakpoint is the provider's cached prefix and must hold."""
    sent, rejected = _card_replies(monkeypatch, "prose", "prose", CARD), {}
    for _ in range(2):
        with pytest.raises(AssertionError, match="no cards"):
            llm.card_call(CARD_PROMPT, rejected, "no cards")
    assert llm.card_call(CARD_PROMPT, rejected, "no cards") == CARD
    assert sent == [CARD_PROMPT, CARD_PROMPT + CARD_LINE.format(1),
                    CARD_PROMPT + CARD_LINE.format(2)]
    assert len({p.partition(CACHE_BREAKPOINT)[0] for p in sent}) == 1


def test_card_call_counts_each_prompt_apart(monkeypatch):
    """schema's deep dive makes one call per batch of tables inside one exec:
    a rejection in one batch says nothing about the next."""
    sent, rejected = _card_replies(monkeypatch, "prose", CARD, CARD), {}
    with pytest.raises(AssertionError, match="no cards"):
        llm.card_call("batch 1", rejected, "no cards")
    llm.card_call("batch 1", rejected, "no cards")
    llm.card_call("batch 2", rejected, "no cards")
    assert sent == ["batch 1", "batch 1" + CARD_LINE.format(1), "batch 2"]


@pytest.mark.parametrize("before", [{}, {CARD_PROMPT: 1}])
@pytest.mark.parametrize("error", [ConnectionError("reset"), RuntimeError("no usage data"),
                                   EmptyReply("empty response"),
                                   *(f("too long") for f in DETERMINISTIC_FAILURES)],
                         ids=lambda e: type(e).__name__)
def test_card_call_passes_an_error_through_and_leaves_the_count_alone(monkeypatch, error, before):
    """No reply was rejected. An EmptyReply is raised before the cache write,
    so the same prompt again is already a real try."""
    sent, rejected = _card_replies(monkeypatch, error), dict(before)
    with pytest.raises(type(error)) as e:
        llm.card_call(CARD_PROMPT, rejected, "no cards")
    assert e.value is error
    assert len(sent) == 1
    assert rejected == before
