"""The shared token and cost estimate (crawl/core/estimate.py).

Every analysis contributes a list of Prompt records; the math, the input-ceiling
check, and the pricing happen once, here.
"""
import pytest


def _p(**kw):
    from crawl.core.estimate import Prompt
    base = dict(template="t.md", shell_chars=1000, body_chars=0, calls=(1, 1))
    return Prompt(**{**base, **kw})


def test_input_tokens_count_every_call_of_every_prompt():
    from crawl.core.estimate import estimate
    e = estimate([_p(shell_chars=400, body_chars=400, calls=(3, 3))],
                 provider="anthropic", model="claude-sonnet-5", max_output_tokens=100)
    # 800 chars a call at Anthropic's 2.5 chars per token, three calls.
    assert e["input_tokens"] == (960, 960)


def test_a_call_range_becomes_an_input_token_range():
    from crawl.core.estimate import estimate
    e = estimate([_p(shell_chars=400, body_chars=400, calls=(2, 5))],
                 provider="anthropic", model="claude-sonnet-5", max_output_tokens=100)
    assert e["input_tokens"] == (640, 1600)


def test_worst_case_output_is_the_cap_times_the_highest_call_count():
    from crawl.core.estimate import estimate
    e = estimate([_p(calls=(2, 5))], provider="anthropic", model="claude-sonnet-5",
                 max_output_tokens=32768)
    assert e["output_tokens_worst_case"] == 32768 * 5


def test_cost_is_a_low_high_pair_for_a_priced_model():
    from crawl.core.estimate import estimate
    e = estimate([_p(shell_chars=4000, calls=(1, 1))],
                 provider="anthropic", model="claude-sonnet-5", max_output_tokens=1000)
    assert e["cost"][0] is not None and e["cost"][1] is not None
    # The low end buys no output tokens; the high end buys the worst case.
    assert e["cost"][1] > e["cost"][0]


def test_cost_is_none_for_a_model_with_no_pricing():
    from crawl.core.estimate import estimate
    e = estimate([_p()], provider="anthropic", model="no-such-model",
                 max_output_tokens=1000)
    assert e["cost"] == (None, None)


def test_the_largest_prompt_is_measured_against_the_model_s_input_ceiling():
    from crawl.core.estimate import estimate
    from crawl.core.pricing import input_ceiling
    ceiling = input_ceiling("anthropic", "claude-sonnet-5")
    assert ceiling, "this test needs a model with a recorded ceiling"
    e = estimate([_p(shell_chars=10), _p(body_chars=ceiling * 100)],
                 provider="anthropic", model="claude-sonnet-5", max_output_tokens=100)
    assert e["over_ceiling"] is True
    assert e["input_ceiling"] == ceiling


def test_a_run_that_fits_is_not_reported_as_over_the_ceiling():
    from crawl.core.estimate import estimate
    e = estimate([_p(shell_chars=1000)], provider="anthropic",
                 model="claude-sonnet-5", max_output_tokens=100)
    assert e["over_ceiling"] is False


def test_an_unrecorded_ceiling_is_not_reported_as_fitting():
    """None means unchecked, not unlimited (the rule pricing.input_ceiling sets)."""
    from crawl.core.estimate import estimate
    e = estimate([_p()], provider="anthropic", model="no-such-model",
                 max_output_tokens=100)
    assert e["input_ceiling"] is None
    assert e["over_ceiling"] is None


def test_prompt_notes_are_carried_through_for_the_reader():
    from crawl.core.estimate import estimate
    e = estimate([_p(note="the bundle is LLM-picked and not counted here")],
                 provider="anthropic", model="claude-sonnet-5", max_output_tokens=100)
    assert "the bundle is LLM-picked and not counted here" in e["notes"]


def test_calls_low_may_be_zero_for_a_prompt_that_might_not_fire():
    """schema's migration-acts below MIGRATION_FLOOR, and the graveyard pass on a
    repo with no bulk deletions. Zero is a real answer, not a missing one."""
    from crawl.core.estimate import estimate
    e = estimate([_p(shell_chars=4000, calls=(0, 1))],
                 provider="anthropic", model="claude-sonnet-5", max_output_tokens=100)
    assert e["input_tokens"][0] == 0
    assert e["input_tokens"][1] == 1600


# ---- ported from tour's --dry-run tests, which covered the same behavior ----

def test_an_unpriced_model_is_reported_as_unknown_rather_than_free():
    """Ported from test_format_dry_run_summary_shows_unknown_for_an_unpriced_model.
    A blank cost line would read as free."""
    from crawl.core.estimate import estimate, format_estimate
    out = format_estimate(estimate([_p()], "openai", "gpt-6-mystery", 1000))
    assert "unknown" in out
    assert "$" not in out


def test_the_codebase_budget_is_reported_when_one_sized_the_run():
    """Ported from test_format_dry_run_summary_reports_the_codebase_budget
    (coderay-5wu.15)."""
    from crawl.core.estimate import estimate, format_estimate
    out = format_estimate(estimate([_p()], "anthropic", "claude-sonnet-5", 1000),
                          codebase_budget=2_000_000)
    assert "2,000,000" in out


def test_a_refused_run_says_so_with_both_figures_and_the_way_out():
    """Ported from test_dry_run_says_when_a_run_would_be_refused_before_it_starts
    (coderay-8vk). The command whose job is to say what a run will do should not
    stay quiet about the run not happening at all."""
    from crawl.core.estimate import estimate, format_estimate
    from crawl.core.pricing import input_ceiling
    ceiling = input_ceiling("anthropic", "claude-sonnet-5")
    out = format_estimate(estimate([_p(body_chars=ceiling * 100)], "anthropic",
                                   "claude-sonnet-5", 1000))
    assert "would be refused before its first call" in out
    assert f"{ceiling:,}" in out
    assert "--codebase-budget" in out


def test_a_run_that_fits_says_nothing_about_refusal():
    """Ported from test_dry_run_stays_quiet_when_the_prompts_fit."""
    from crawl.core.estimate import estimate, format_estimate
    out = format_estimate(estimate([_p()], "anthropic", "claude-sonnet-5", 1000))
    assert "would be refused" not in out


def test_an_unrecorded_ceiling_is_said_out_loud():
    """Ported from test_dry_run_says_when_no_ceiling_is_recorded_for_the_model.
    Unknown is not the same answer as fits."""
    from crawl.core.estimate import estimate, format_estimate
    out = format_estimate(estimate([_p()], "anthropic", "no-such-model", 1000))
    assert "No input ceiling is recorded" in out


def test_the_ceiling_check_uses_the_guards_own_divisor_not_the_pricing_one():
    """Ported from test_dry_run_sizes_prompts_with_the_guard_s_own_divisor
    (coderay-8vk). The refusal prediction answers "will call_llm's guard refuse
    this", so it has to use that guard's divisor. The cost figure beside it uses
    a ratio of its own. Anthropic's pricing ratio now equals the guard's
    (agent-projects-2iwc), so OpenAI's tells the two apart."""
    from crawl.core import estimate as est
    from crawl.core.call_llm import CHARS_PER_TOKEN
    assert est.PRICING_CHARS_PER_TOKEN["openai"] != CHARS_PER_TOKEN
    e = est.estimate([_p(shell_chars=10_000, body_chars=0)], "openai",
                     "gpt-5.6-terra", 1000)
    assert e["largest_prompt_tokens"] == int(10_000 / CHARS_PER_TOKEN)
    assert e["input_tokens"][1] == 10_000 // est.PRICING_CHARS_PER_TOKEN["openai"]


def test_a_bigger_codebase_budget_makes_a_bigger_estimate(tmp_path):
    """Ported from test_estimate_dry_run_cost_honours_the_codebase_budget. The
    budget has to reach the numbers, not just the line that reports it."""
    from crawl.analyses import ANALYSES
    from crawl.core.estimate import estimate
    for i in range(5):
        (tmp_path / f"f{i}.py").write_text("x = 1\n" * 100, encoding="utf-8")

    def sized(budget):
        class A:
            repo_path = str(tmp_path)
            codebase_budget = budget
            instructions = "beginner-tutorial"
        tour = ANALYSES["tour"]
        plan = tour.prompt_plan(A(), tour.crawl(A()))
        return estimate(plan, "anthropic", "claude-sonnet-5", 1000)["input_tokens"][1]

    assert sized(100) < sized(100_000)


# agent-projects-2iwc: the default ratio and the prompt cache.

def test_the_default_ratio_follows_the_provider():
    """Measured with each provider's own tokenizer on six repositories: Claude
    read 2.0 to 2.9 chars per token, OpenAI 2.9 to 4.7. Gemini is unmeasured
    and keeps the old 4. A kestrel run had used 1.5x the tokens chars/4 said."""
    from crawl.core.estimate import estimate
    sized = {p: estimate([_p(shell_chars=10_000)], p, "m", 100)["input_tokens"]
             for p in ("anthropic", "openai", "gemini")}
    assert sized == {"anthropic": (4000, 4000), "openai": (2500, 2500),
                     "gemini": (2500, 2500)}


def _cost(**usage):
    from crawl.core.pricing import cost_for
    return cost_for("anthropic", "claude-sonnet-5-5", {
        "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0,
        "cache_write_tokens": 0, **usage})


def test_anthropic_prices_a_repeated_bundle_as_one_cache_write_then_reads():
    """crawl sends every call over one bundle with the same cached prefix, so
    Anthropic bills it once at the write rate and after that at the read rate
    (agent-projects-p24x)."""
    from crawl.core.estimate import estimate
    prompts = [_p(shell_chars=500, body_chars=5000, cached_chars=5250, calls=(1, 1))
               for _ in range(4)]
    e = estimate(prompts, "anthropic", "claude-sonnet-5-5", 0)
    # 5,500 chars a call: 5,250 cached, 250 not, at 2.5 chars per token.
    want = _cost(input_tokens=4 * 100, cache_write_tokens=2100, cache_read_tokens=3 * 2100)
    assert e["cost"][0] == pytest.approx(want)
    assert e["input_tokens"] == (8800, 8800)  # still every token sent


def test_prompts_with_different_cached_prefixes_write_one_entry_each():
    """interfaces caps the routes its diagram prompt carries, so past the cap
    that prompt's prefix is not the others' and it writes its own entry."""
    from crawl.core.estimate import estimate
    e = estimate([_p(shell_chars=0, body_chars=5000, cached_chars=5000, calls=(2, 2)),
                  _p(shell_chars=0, body_chars=3000, cached_chars=3000, calls=(1, 1))],
                 "anthropic", "claude-sonnet-5-5", 0)
    assert e["cost"][0] == pytest.approx(
        _cost(cache_write_tokens=2000 + 1200, cache_read_tokens=2000))


def test_the_high_end_prices_every_call_as_a_fresh_cache_write():
    """The high end has every call run to the output cap, and a call that long
    can outlast the cache's five minutes, so the next one misses and writes
    the prefix again (code review of agent-projects-2iwc)."""
    from crawl.core.estimate import estimate
    e = estimate([_p(shell_chars=0, body_chars=5000, cached_chars=5000, calls=(0, 3))],
                 "anthropic", "claude-sonnet-5-5", 0)
    assert e["cost"][0] == 0
    assert e["cost"][1] == pytest.approx(_cost(cache_write_tokens=3 * 2000))


def test_a_prefix_too_short_to_cache_is_priced_at_full_input():
    """Anthropic caches nothing below a minimum prefix length (512 tokens on
    the current models, 1,024 on claude-sonnet-5), so a small bundle pays full
    input on every call."""
    from crawl.core.estimate import MIN_CACHEABLE_TOKENS, estimate
    chars = int(MIN_CACHEABLE_TOKENS * 2.5) - 5  # two tokens short, at 2.5 a token
    e = estimate([_p(shell_chars=0, body_chars=chars, cached_chars=chars, calls=(3, 3))],
                 "anthropic", "claude-sonnet-5-5", 0)
    assert e["cost"][0] == pytest.approx(_cost(input_tokens=3 * (MIN_CACHEABLE_TOKENS - 2)))


@pytest.mark.parametrize("provider,model", [("openai", "gpt-5.6-terra"),
                                            ("gemini", "gemini-3.8-flash")])
def test_other_providers_price_the_bundle_at_full_input(provider, model):
    """crawl places a cache breakpoint for Anthropic alone."""
    from crawl.core.estimate import estimate
    from crawl.core.pricing import cost_for
    e = estimate([_p(shell_chars=0, body_chars=4000, cached_chars=4000, calls=(2, 2))],
                 provider, model, 0)
    assert e["cost"][0] == pytest.approx(cost_for(provider, model, {
        "input_tokens": 2000, "output_tokens": 0, "cache_read_tokens": 0,
        "cache_write_tokens": 0}))


def test_the_report_says_how_it_priced_the_cache():
    from crawl.core.estimate import estimate, format_estimate
    cached = [_p(body_chars=5000, cached_chars=5000, calls=(2, 2))]
    out = format_estimate(estimate(cached, "anthropic", "claude-sonnet-5-5", 100))
    assert "cache write" in out and "does not account for prompt caching" not in out
    out = format_estimate(estimate(cached, "openai", "gpt-5.6-terra", 100))
    assert "does not account for prompt caching" in out
    plain = format_estimate(estimate([_p()], "anthropic", "claude-sonnet-5-5", 100))
    assert "caching" not in plain and "cache write" not in plain


def test_no_caching_is_claimed_when_every_prefix_is_too_short():
    from crawl.core.estimate import estimate, format_estimate
    out = format_estimate(estimate([_p(body_chars=100, cached_chars=100, calls=(2, 2))],
                                   "anthropic", "claude-sonnet-5-5", 100))
    assert "cache" not in out


def test_an_800_token_prefix_is_not_priced_as_cached_on_claude_sonnet_5():
    """claude-sonnet-5 caches nothing under 1,024 tokens, so a floor set for
    the newer models alone would price this bundle at read rates it never gets."""
    from crawl.core.estimate import estimate
    from crawl.core.pricing import cost_for
    e = estimate([_p(shell_chars=0, body_chars=2000, cached_chars=2000, calls=(3, 3))],
                 "anthropic", "claude-sonnet-5", 0)
    assert e["cost"][0] == pytest.approx(cost_for("anthropic", "claude-sonnet-5", {
        "input_tokens": 2400, "output_tokens": 0, "cache_read_tokens": 0,
        "cache_write_tokens": 0}))


# agent-projects-0w98: Haiku 5.5 prices each request by its own prompt length,
# so the estimate prices each prompt's calls by their per-call size.

HAIKU = ("anthropic", "claude-haiku-5-5")


def test_many_short_haiku_calls_stay_at_the_lower_rate():
    """Three 60k-token calls add up past 100k, but each is a short prompt."""
    from crawl.core.estimate import estimate
    e = estimate([_p(shell_chars=150_000, calls=(3, 3))], *HAIKU, 0)
    assert e["cost"][0] == pytest.approx(180_000 * 0.10 / 1_000_000)


def test_each_haiku_prompt_pays_the_rate_its_own_size_sets():
    from crawl.core.estimate import estimate
    e = estimate([_p(shell_chars=125_000, calls=(1, 1)),    # 50k tokens: lower
                  _p(shell_chars=300_000, calls=(1, 1))],   # 120k tokens: higher
                 *HAIKU, 0)
    assert e["cost"][0] == pytest.approx((50_000 * 0.10 + 120_000 * 0.50) / 1_000_000)


def test_the_haiku_high_end_prices_output_at_each_prompts_own_rate():
    from crawl.core.estimate import estimate
    e = estimate([_p(shell_chars=125_000, calls=(1, 1)),
                  _p(shell_chars=300_000, calls=(1, 1))], *HAIKU, 1000)
    assert e["cost"][1] == pytest.approx(
        (50_000 * 0.10 + 1000 * 0.50 + 120_000 * 0.50 + 1000 * 2.50) / 1_000_000)


def test_a_cached_haiku_bundle_is_written_once_and_read_at_the_lower_rate():
    from crawl.core.estimate import estimate
    prompts = [_p(shell_chars=250, body_chars=200_000, cached_chars=200_000, calls=(1, 1))
               for _ in range(4)]
    e = estimate(prompts, *HAIKU, 0)
    # 80,100 tokens a call: 80,000 cached and 100 not, under the threshold.
    assert e["cost"][0] == pytest.approx(
        (4 * 100 * 0.10 + 80_000 * 0.125 + 3 * 80_000 * 0.01) / 1_000_000)
