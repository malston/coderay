import pytest

from crawl.core.pricing import cost_for, get_price


def test_get_price_returns_dollars_per_token_for_known_model():
    price = get_price("anthropic", "claude-sonnet-5")
    assert price["input"] == 2.00 / 1_000_000
    assert price["output"] == 10.00 / 1_000_000
    assert price["cache_read"] == 0.20 / 1_000_000
    assert price["cache_write"] == 2.50 / 1_000_000


def test_get_price_returns_none_for_unknown_model():
    assert get_price("openai", "gpt-6-nonexistent") is None


def test_cost_for_known_model_sums_all_four_fields():
    usage_record = {
        "input_tokens": 1_000_000, "output_tokens": 1_000_000,
        "cache_read_tokens": 1_000_000, "cache_write_tokens": 1_000_000,
    }
    cost = cost_for("anthropic", "claude-sonnet-5", usage_record)
    assert cost == 2.00 + 10.00 + 0.20 + 2.50


def test_cost_for_unknown_model_returns_none():
    usage_record = {
        "input_tokens": 100, "output_tokens": 50,
        "cache_read_tokens": 0, "cache_write_tokens": 0,
    }
    assert cost_for("openai", "gpt-6-nonexistent", usage_record) is None


def test_override_file_wins_over_builtin_table():
    from crawl.core.pricing import save_override, get_price

    save_override(
        "anthropic", "claude-sonnet-5",
        {"input": 99.0, "output": 99.0, "cache_read": 0.0, "cache_write": 0.0},
    )

    price = get_price("anthropic", "claude-sonnet-5")
    assert price["input"] == 99.0 / 1_000_000


def test_get_price_defaults_a_missing_override_field_to_zero():
    from crawl.core.pricing import save_override, get_price

    save_override("anthropic", "claude-sonnet-5", {"input": 2.0})

    price = get_price("anthropic", "claude-sonnet-5")
    assert price["input"] == 2.0 / 1_000_000
    assert price["output"] == 0.0
    assert price["cache_read"] == 0.0
    assert price["cache_write"] == 0.0


def test_get_price_falls_back_to_builtin_table_on_non_numeric_override_field():
    from crawl.core.pricing import save_override, get_price

    save_override("anthropic", "claude-sonnet-5", {"input": "two"})

    price = get_price("anthropic", "claude-sonnet-5")
    assert price["input"] == 2.00 / 1_000_000


def test_get_price_falls_back_to_none_on_non_numeric_override_field_for_an_unpriced_model():
    from crawl.core.pricing import save_override, get_price

    save_override("openai", "gpt-6-malformed", {"input": "two"})

    assert get_price("openai", "gpt-6-malformed") is None


def test_get_price_falls_back_to_builtin_table_on_non_dict_override_entry():
    from crawl.core.pricing import save_override, get_price

    save_override("anthropic", "claude-sonnet-5", [1, 2, 3])

    price = get_price("anthropic", "claude-sonnet-5")
    assert price["input"] == 2.00 / 1_000_000


def test_get_price_treats_non_dict_top_level_override_file_as_no_overrides(tmp_path):
    import crawl.core.pricing as pricing_module
    from crawl.core.pricing import get_price

    with open(pricing_module.OVERRIDE_FILE, "w", encoding="utf-8") as f:
        f.write("[1, 2, 3]")

    price = get_price("anthropic", "claude-sonnet-5")
    assert price["input"] == 2.00 / 1_000_000
    assert get_price("openai", "gpt-6-nonexistent") is None


def test_load_overrides_warns_on_corrupt_file_and_returns_empty(capsys):
    import crawl.core.pricing as pricing_module
    from crawl.core.pricing import load_overrides

    with open(pricing_module.OVERRIDE_FILE, "w", encoding="utf-8") as f:
        f.write("{not valid json")

    assert load_overrides() == {}
    captured = capsys.readouterr()
    assert "Warning" in captured.err
    assert pricing_module.OVERRIDE_FILE in captured.err


def test_load_overrides_does_not_warn_when_file_is_missing(capsys):
    from crawl.core.pricing import load_overrides

    assert load_overrides() == {}
    captured = capsys.readouterr()
    assert captured.err == ""


def test_get_price_warns_on_malformed_override_entry(capsys):
    from crawl.core.pricing import save_override, get_price

    save_override("anthropic", "claude-sonnet-5", {"input": "two"})

    get_price("anthropic", "claude-sonnet-5")
    captured = capsys.readouterr()
    assert "anthropic:claude-sonnet-5" in captured.err


def test_prompt_skips_on_non_tty_stdin(monkeypatch):
    from crawl.core.pricing import prompt_for_pricing

    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert prompt_for_pricing("openai", "gpt-6-new") is None


def test_prompt_writes_entered_values_to_override_file(monkeypatch):
    from crawl.core.pricing import get_price, prompt_for_pricing

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["1.5", "9.0", "0.1", "0.0"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

    prompt_for_pricing("openai", "gpt-6-new")

    price = get_price("openai", "gpt-6-new")
    assert price["input"] == 1.5 / 1_000_000
    assert price["output"] == 9.0 / 1_000_000
    assert price["cache_read"] == 0.1 / 1_000_000
    assert price["cache_write"] == 0.0


def test_prompt_with_every_field_blank_skips_without_saving(monkeypatch):
    # All four fields blank means the user has no pricing to give -- saving a
    # $0 override would make an unpriced model look like a free one instead of
    # leaving cost "unknown", which is what the spec promises for this case.
    from crawl.core.pricing import get_price, prompt_for_pricing

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["", "", "", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

    result = prompt_for_pricing("openai", "gpt-6-blank")

    assert result is None
    assert get_price("openai", "gpt-6-blank") is None


def test_prompt_saves_partial_blank_fields_as_zero(monkeypatch):
    # A blank field alongside real numbers is a legitimate "this field doesn't
    # apply" (e.g. no separate cache-write rate), not a skip -- it still saves.
    from crawl.core.pricing import get_price, prompt_for_pricing

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["1.5", "9.0", "", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

    prompt_for_pricing("openai", "gpt-6-partial")

    assert get_price("openai", "gpt-6-partial") == {
        "input": 1.5 / 1_000_000, "output": 9.0 / 1_000_000,
        "cache_read": 0.0, "cache_write": 0.0,
    }


def test_prompt_returns_none_on_non_numeric_input_without_writing_override(monkeypatch):
    from crawl.core.pricing import get_price, prompt_for_pricing

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["1.5", "not-a-number"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

    assert prompt_for_pricing("openai", "gpt-6-badinput") is None
    assert get_price("openai", "gpt-6-badinput") is None


def test_prompt_returns_none_on_eof(monkeypatch):
    from crawl.core.pricing import get_price, prompt_for_pricing

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)

    def raise_eof(prompt):
        raise EOFError

    monkeypatch.setattr("builtins.input", raise_eof)

    assert prompt_for_pricing("openai", "gpt-6-eof") is None
    assert get_price("openai", "gpt-6-eof") is None


def test_ensure_priced_does_not_prompt_for_a_known_model(monkeypatch):
    from crawl.core.pricing import ensure_priced

    def fail_if_called(prompt):
        raise AssertionError("should not prompt for a priced model")

    monkeypatch.setattr("builtins.input", fail_if_called)
    ensure_priced("anthropic", "claude-sonnet-5")  # no exception


def test_ensure_priced_prompts_for_an_unknown_model_on_a_tty(monkeypatch):
    from crawl.core.pricing import ensure_priced, get_price

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["1.0", "2.0", "0.0", "0.0"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

    ensure_priced("openai", "gpt-6-ensure")

    assert get_price("openai", "gpt-6-ensure") is not None


def test_input_ceiling_is_none_for_a_model_with_no_recorded_figure():
    from crawl.core.pricing import input_ceiling

    assert input_ceiling("openai", "gpt-6-nonexistent") is None


def test_the_recorded_ceilings_match_the_published_figures():
    """Each is the input figure from the vendor's own page, except Anthropic's,
    which comes from the API's refusal text. Whole token counts, not
    per-million fractions: a ceiling routed through the $/token conversion the
    price table applies would come back as 1.0.

    The OpenAI figure is the one most easily got wrong. Its page publishes an
    input limit, a context window and an output cap, and the window is the
    input limit plus the output cap, so the wrong row looks plausible and
    leaves the guard permissive by 128,000 tokens."""
    from crawl.core.pricing import input_ceiling

    assert input_ceiling("anthropic", "claude-sonnet-5") == 1_000_000
    assert input_ceiling("openai", "gpt-5.6-terra") == 922_000
    assert input_ceiling("gemini", "gemini-3.8-flash") == 1_048_576


@pytest.mark.parametrize("provider", ["anthropic", "openai", "gemini"])
def test_every_provider_default_is_priced_and_has_a_recorded_ceiling(monkeypatch, provider):
    """Both tables are keyed by model, and the defaults move. Bumping one to a
    model missing from either is the quiet failure: cost reports fall back to
    "unknown", and the pre-flight size guard stops checking that provider
    entirely, since an unrecorded ceiling means unchecked rather than
    unlimited. Reads the default from call_llm rather than restating it, so
    this fails at the bump instead of agreeing with it."""
    from crawl.core.call_llm import resolve_provider_and_model
    from crawl.core.pricing import input_ceiling

    monkeypatch.setenv("LLM_PROVIDER", provider)
    monkeypatch.delenv(f"{provider.upper()}_MODEL", raising=False)

    _, model = resolve_provider_and_model()

    assert get_price(provider, model) is not None, \
        f"the {provider} default is {model}, which the price table does not carry"
    assert input_ceiling(provider, model) is not None, \
        f"the {provider} default is {model}, which has no recorded input ceiling"


def test_the_openai_ceiling_is_the_input_row_not_the_window():
    """Pins the distinction directly, so transposing the rows fails with a
    message naming the mistake rather than an opaque value mismatch."""
    from crawl.core.pricing import input_ceiling

    recorded = input_ceiling("openai", "gpt-5.6-terra")
    assert recorded != 1_050_000, (
        "1,050,000 is gpt-5.6-terra's context window, not its input limit; "
        "its page publishes 'Maximum input tokens: 922,000'")
    assert recorded == 922_000


def test_get_price_ignores_provenance_keys_on_an_override_entry():
    """The override file carries a source URL and a verified date beside the
    four price fields, so a reader can recheck a number. get_price reads the
    four it knows and steps over the rest -- otherwise recording provenance
    would break the cost report it was meant to support."""
    from crawl.core.pricing import get_price, save_override

    save_override("openai", "gpt-6-sourced", {
        "input": 3.0, "output": 15.0, "cache_read": 0.3, "cache_write": 0.0,
        "source": "https://developers.openai.com/api/docs/pricing",
        "verified": "2026-09-13",
    })

    price = get_price("openai", "gpt-6-sourced")
    assert price["input"] == 3.0 / 1_000_000
    assert price["output"] == 15.0 / 1_000_000
    assert set(price) == {"input", "output", "cache_read", "cache_write"}


def test_save_override_leaves_the_other_entries_alone():
    from crawl.core.pricing import get_price, save_override

    save_override("openai", "gpt-6-first", {"input": 1.0})
    save_override("openai", "gpt-6-second", {"input": 2.0})

    assert get_price("openai", "gpt-6-first")["input"] == 1.0 / 1_000_000
    assert get_price("openai", "gpt-6-second")["input"] == 2.0 / 1_000_000


def test_remove_override_drops_the_entry_and_reports_that_it_did():
    from crawl.core.pricing import get_price, remove_override, save_override

    save_override("openai", "gpt-6-temporary", {"input": 1.0})

    assert remove_override("openai", "gpt-6-temporary") is True
    assert get_price("openai", "gpt-6-temporary") is None


def test_remove_override_clears_an_entry_written_as_json_null():
    """A hand-edited file can hold `"openai:gpt-6-null": null`. That key is
    present, so removing it has to work -- read as absent instead, it survives
    every remove, and get_price warns about a malformed entry forever with no
    way to clear it short of editing the file again."""
    import crawl.core.pricing as pricing_module
    from crawl.core.pricing import load_overrides, remove_override

    with open(pricing_module.OVERRIDE_FILE, "w", encoding="utf-8") as f:
        f.write('{"openai:gpt-6-null": null}')

    assert remove_override("openai", "gpt-6-null") is True
    assert "openai:gpt-6-null" not in load_overrides()


def test_remove_override_reports_an_entry_that_was_never_there():
    """A caller has to be able to tell 'removed it' from 'there was nothing to
    remove' -- the script turns the second into a non-zero exit."""
    from crawl.core.pricing import remove_override

    assert remove_override("openai", "gpt-6-absent") is False


def test_removing_the_last_override_uncovers_the_builtin_price():
    from crawl.core.pricing import get_price, remove_override, save_override

    save_override("anthropic", "claude-sonnet-5", {"input": 99.0})
    remove_override("anthropic", "claude-sonnet-5")

    assert get_price("anthropic", "claude-sonnet-5")["input"] == 2.00 / 1_000_000


@pytest.mark.parametrize("model, per_million", [
    # platform.claude.com/docs/en/about-claude/pricing, read 2026-11-16:
    # base input, output, cache hits, 5m cache writes.
    ("claude-sonnet-5-5", (2.00, 10.00, 0.10, 2.50)),
    ("claude-opus-5-5", (4.00, 20.00, 0.20, 5.00)),
    ("claude-fable-5-2", (8.00, 40.00, 0.20, 10.00)),
    # Same page and columns, read 2026-12-27.
    ("claude-opus-5-6", (4.00, 20.00, 0.20, 5.00)),
    ("claude-sonnet-5-6", (2.00, 10.00, 0.10, 2.50)),
])
def test_the_claude_5_5_and_5_6_generations_are_priced_at_the_published_rates(model, per_million):
    """Cache reads on these do not follow the 0.1x-of-input ratio: the Sonnet
    and Opus models read at 0.05x and Fable 5.2 at 0.025x, so each rate is the
    published one."""
    price = get_price("anthropic", model)
    assert price is not None
    assert [price[f] * 1_000_000 for f in ("input", "output", "cache_read", "cache_write")] \
        == pytest.approx(list(per_million))


def test_gemini_3_8_flash_is_priced_at_the_published_rates():
    """aistudio.google.com/docs/pricing, Standard, paid tier, read 2026-12-30:
    the rates starting 2027-01-01. cache_write is 0.0 because Google bills
    cache storage by the hour, which a per-token field cannot express."""
    price = get_price("gemini", "gemini-3.8-flash")
    assert price is not None
    assert [price[f] * 1_000_000 for f in ("input", "output", "cache_read", "cache_write")] \
        == pytest.approx([1.50, 7.50, 0.15, 0.0])


@pytest.mark.parametrize("model", ["claude-opus-5-6", "claude-sonnet-5-6"])
def test_the_claude_5_6_generation_is_priced_flat_at_every_prompt_length(model):
    """platform.claude.com/docs/en/about-claude/pricing, read 2026-12-27: "A
    900k-token request is billed at the same per-token rate as a 9k-token
    request." """
    short = cost_for("anthropic", model, _usage(input_tokens=9_000, output_tokens=1_000))
    long = cost_for("anthropic", model, _usage(input_tokens=900_000, output_tokens=100_000))
    assert long == pytest.approx(100 * short)


@pytest.mark.parametrize("model", [
    # Read 2026-11-16.
    "claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-2",
    # Read 2026-12-27.
    "claude-opus-5-6", "claude-sonnet-5-6",
])
def test_the_claude_5_5_and_5_6_generations_have_their_api_reported_ceilings(model):
    """max_input_tokens from GET /v1/models/{id}."""
    from crawl.core.pricing import input_ceiling

    assert input_ceiling("anthropic", model) == 1_000_000


def test_haiku_5_5_is_not_priced_flat_across_its_threshold():
    """Its rates rise 5x for prompts over 100,000 tokens, so either flat figure
    would misreport every call on the other side of the threshold. It was left
    unpriced until the table could hold both tiers (agent-projects-0w98)."""
    def per_token(prompt_tokens):
        return cost_for("anthropic", "claude-haiku-5-5", {
            "input_tokens": prompt_tokens, "output_tokens": 0,
            "cache_read_tokens": 0, "cache_write_tokens": 0}) / prompt_tokens
    assert per_token(100_001) == pytest.approx(5 * per_token(100_000))


# agent-projects-0w98: claude-haiku-5-5's rates rise 5x past a 100,000-token
# prompt. platform.claude.com/docs/en/about-claude/pricing, read 2026-12-19:
# "A request's prompt length counts all of its input tokens, including cache
# reads and cache writes. Each request is priced on its own."

HAIKU = ("anthropic", "claude-haiku-5-5")


def _usage(input_tokens=0, output_tokens=0, read=0, write=0):
    return {"input_tokens": input_tokens, "output_tokens": output_tokens,
            "cache_read_tokens": read, "cache_write_tokens": write}


def test_haiku_up_to_100k_prompt_tokens_pays_the_lower_rates():
    # 50k + 40k + 10k = 100,000 exactly: "up to 100,000 tokens" is the lower tier.
    cost = cost_for(*HAIKU, _usage(50_000, 1_000, read=40_000, write=10_000))
    assert cost == pytest.approx((50_000 * 0.10 + 1_000 * 0.50 + 40_000 * 0.01
                                  + 10_000 * 0.125) / 1_000_000)


def test_haiku_over_100k_prompt_tokens_pays_the_higher_rates_on_every_token():
    cost = cost_for(*HAIKU, _usage(50_001, 1_000, read=40_000, write=10_000))
    assert cost == pytest.approx((50_001 * 0.50 + 1_000 * 2.50 + 40_000 * 0.05
                                  + 10_000 * 0.625) / 1_000_000)


def test_haiku_counts_cache_reads_toward_the_threshold():
    """A mostly cached prompt is still a long prompt."""
    cost = cost_for(*HAIKU, _usage(10_000, read=95_000))
    assert cost == pytest.approx((10_000 * 0.50 + 95_000 * 0.05) / 1_000_000)


def test_a_total_over_several_requests_is_tiered_by_its_size_per_request():
    """The estimate prices a prompt's calls together; three 60k-token calls are
    three short prompts, not one long one."""
    three = _usage(180_000, 3_000)
    assert cost_for(*HAIKU, three, requests=3) == pytest.approx(
        (180_000 * 0.10 + 3_000 * 0.50) / 1_000_000)
    assert cost_for(*HAIKU, three) == pytest.approx(
        (180_000 * 0.50 + 3_000 * 2.50) / 1_000_000)


def test_an_override_for_haiku_replaces_both_tiers():
    """An override is one flat price the user chose; the built-in tier is not
    layered on top of it."""
    from crawl.core.pricing import save_override
    save_override(*HAIKU, {"input": 1.0, "output": 1.0, "cache_read": 0.0, "cache_write": 0.0})
    assert cost_for(*HAIKU, _usage(200_000)) == pytest.approx(200_000 * 1.0 / 1_000_000)


def test_haiku_is_priced_with_its_recorded_input_ceiling():
    """max_input_tokens from GET /v1/models/claude-haiku-5-5, read 2026-12-19."""
    from crawl.core.pricing import input_ceiling
    assert get_price(*HAIKU) is not None
    assert input_ceiling(*HAIKU) == 1_000_000


@pytest.mark.parametrize("entry", [None, "not an object", {"input": "abc"}])
def test_a_broken_haiku_override_keeps_both_built_in_tiers(entry, capsys):
    """get_price ignores a malformed override and falls back to the built-in
    price, so the tier has to apply too; skipping it on the key alone priced a
    long prompt 5x low (code review of agent-projects-0w98)."""
    import json
    import crawl.core.pricing as pricing
    with open(pricing.OVERRIDE_FILE, "w", encoding="utf-8") as f:
        json.dump({"anthropic:claude-haiku-5-5": entry}, f)
    assert cost_for(*HAIKU, _usage(200_000)) == pytest.approx(200_000 * 0.50 / 1_000_000)


# coderay-6ac: developers.openai.com/api/docs/models/gpt-5.6-terra.md, read
# 2026-12-19: "Prompts with >272K input tokens are priced at 2x input and 1.5x
# output for the full request."

TERRA = ("openai", "gpt-5.6-terra")


def test_gpt_5_6_terra_up_to_272k_input_tokens_pays_the_standard_rates():
    assert cost_for(*TERRA, _usage(272_000, 1_000)) == pytest.approx(
        (272_000 * 2.00 + 1_000 * 12.00) / 1_000_000)


def test_gpt_5_6_terra_over_272k_input_tokens_pays_2x_input_and_1_5x_output():
    assert cost_for(*TERRA, _usage(272_001, 1_000)) == pytest.approx(
        (272_001 * 4.00 + 1_000 * 18.00) / 1_000_000)


def test_the_estimate_agrees_with_the_vendor_rate_for_a_long_openai_prompt():
    """The bead's acceptance: the estimate quotes the vendor's rate for a
    prompt past the threshold, as the Session summary does."""
    from crawl.core.estimate import Prompt, estimate
    e = estimate([Prompt("t.md", 3_600_000, 0, (1, 1))], *TERRA, 1_000)  # 900k tokens at 4 a token
    assert e["cost"] == (pytest.approx(900_000 * 4.00 / 1_000_000),
                         pytest.approx((900_000 * 4.00 + 1_000 * 18.00) / 1_000_000))
