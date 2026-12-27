"""Size a run's tokens and cost before any of it is paid for.

Each analysis contributes a list of `Prompt` records through its own
`prompt_plan(args, crawled)`, reading the crawl result its `crawl(args)`
returned; the arithmetic, the input-ceiling check, and the pricing happen once,
here.
 See docs/prompt-anatomy.md for what a prompt is made
of, and docs/superpowers/specs/2026-09-12-token-estimate-design.md for why the
contract has this shape.
"""
import textwrap
from dataclasses import dataclass

from .call_llm import CHARS_PER_TOKEN, DEFAULT_ANTHROPIC_MODEL
from .pricing import cost_for, get_price, input_ceiling

# Chars per token for pricing, per provider, until --count-tokens measures the
# real one. Measured with each provider's own tokenizer on the bundles of six
# repositories in Python, Go, TypeScript and prose (agent-projects-2iwc):
# Claude read 2.0 to 2.9, OpenAI 2.9 to 4.7. A kestrel run had used 1.5x the
# tokens the old flat 4 predicted. Gemini was not measured and keeps 4. The
# ceiling check below uses call_llm's own CHARS_PER_TOKEN instead: the point
# there is to predict that guard's verdict rather than to price the run.
PRICING_CHARS_PER_TOKEN = {"anthropic": 2.5, "openai": 4, "gemini": 4}

# Anthropic caches no prefix shorter than this. The minimum is 512 tokens on
# claude-sonnet-5-5, claude-sonnet-5-6, claude-opus-5-5, claude-opus-5-6,
# claude-fable-5-2 and claude-haiku-5-5 and 1,024 on claude-sonnet-5
# (platform.claude.com/docs/en/build-with-claude/prompt-caching, "Cache
# limitations", read 2026-12-27); the larger stands for all of them, so a
# prefix between the two is priced at full input, the safe side for a cost
# floor.
MIN_CACHEABLE_TOKENS = 1024


@dataclass(frozen=True)
class Prompt:
    """One prompt an analysis sends, sized without calling an LLM.

    `calls` is a (low, high) pair. The two are equal when the count is fixed.
    They differ when the model decides it, and then each bound is read from the
    prompt or flag that sets it rather than guessed (tests/test_call_bounds.py).
    A low of zero is a real answer for a prompt that may not fire at all.

    `note` carries what the numbers alone would misstate: repository text this
    prompt carries that no pre-flight step can size, most of all.

    `cached_chars` is how much of each call sits before the cache breakpoint
    `bundle_first` places: the bundle and its boundary. Prompts in one plan
    with the same figure send the same prefix, so on Anthropic it is priced
    as one cache write and reads after that (agent-projects-2iwc).

    `body_max_chars` is the most this prompt could carry where that differs
    from what it likely will. The cost figure wants the expectation and the
    refusal prediction wants the ceiling, so a guard whose whole job is to
    speak before a run is refused is not the thing that stays quiet
    (coderay-8vk, coderay-3le). Leave it None where a crawler knows exactly
    what it sends, and the two coincide.
    """
    template: str
    shell_chars: int
    body_chars: int
    calls: tuple[int, int]
    note: str = ""
    body_max_chars: int | None = None
    cached_chars: int = 0

    @property
    def chars_per_call(self):
        return self.shell_chars + self.body_chars

    @property
    def ceiling_chars(self):
        """The most this prompt could be, for the input-ceiling check."""
        return self.shell_chars + (self.body_chars if self.body_max_chars is None
                                   else self.body_max_chars)


def shell_chars(prompts_dir, name, slots, bundled=False):
    """A template's own characters, with its slot placeholders subtracted.

    `read_prompt` has already filled {house_style} for the templates that carry
    it, so the figure this returns includes that block where it applies. `slots`
    is the analysis's own list of the slots its node fills at prep time.
    `bundled` adds the boundary `bundle_first` puts around the bundle when the
    node sends the template through it.
    """
    from .llm import read_prompt
    text = read_prompt(prompts_dir, name)
    shell = len(text) - sum(len("{%s}" % s) for s in slots)
    return shell + bundle_shell_chars() if bundled else shell


def cached_prefix_chars(bundle_chars):
    """What `bundle_first` puts before the cache breakpoint for a bundle of
    this size: the bundle and the boundary around it."""
    from .call_llm import CACHE_BREAKPOINT
    from .llm import bundle_first
    return len(bundle_first("", "").partition(CACHE_BREAKPOINT)[0]) + bundle_chars


def bundle_shell_chars():
    """What `bundle_first` adds to a prompt beside the bundle and the task. The
    cache breakpoint is left out: call_llm strips it before any provider sees
    the prompt."""
    from .call_llm import CACHE_BREAKPOINT
    from .llm import bundle_first
    return len(bundle_first("", "").replace(CACHE_BREAKPOINT, ""))


def overview_prompt():
    """The shared OverviewNode's prompt (crawl/core/overview.py), for the five
    analyses that end with it.

    It is a string constant rather than a file under a prompts/ directory, and
    it takes the voice block without the evidence rules, since it is handed
    counts and gists rather than source. It carries no repository text, so it
    costs the same on any repo. Each analysis adds a few hundred characters of
    section titles, gists and facts on top, which are not counted here.
    """
    from .llm import house_style
    from .overview import _PROMPT
    slots = ("name", "what", "facts", "sections", "headers", "house_style")
    shell = len(_PROMPT) - sum(len("{%s}" % s) for s in slots)
    return Prompt("(shared OverviewNode)", shell + len(house_style(with_evidence=False)),
                  0, (1, 1))


# What to price against when no key is set. A user sizing a run before paying
# for it has not necessarily paid yet, so the command answers anyway and says
# which model it assumed rather than quietly picking one.
ASSUMED = ("anthropic", DEFAULT_ANTHROPIC_MODEL)


def resolve_for_estimate():
    """(provider, model, assumed). Falls back rather than refusing to answer."""
    from .call_llm import resolve_provider_and_model
    try:
        return (*resolve_provider_and_model(), False)
    except RuntimeError:
        return (*ASSUMED, True)


def estimate(prompts, provider, model, max_output_tokens, assumed=False, measurement=None,
             extra_notes=()):
    """What a run of these prompts would send, cost, and whether it would be
    refused before its first call.

    `max_output_tokens` is passed in rather than read here, because four of the
    seven analyses raise LLM_MAX_OUTPUT_TOKENS through their own ENV_DEFAULTS.
    Reading the ambient value would report the wrong worst case for those four.

    `measurement` is a token_count.Measurement. Given one, its ratio replaces
    the default ratio for every input figure. Whether the run would be
    refused stays call_llm's own verdict at its own divisor; a measured ratio
    that puts the largest prompt over the ceiling is reported apart from that,
    as a risk the provider may reject.
    """
    chars_per_token = _chars_per_token(measurement, provider)
    low = int(sum(p.chars_per_call * p.calls[0] for p in prompts) / chars_per_token)
    high = int(sum(p.chars_per_call * p.calls[1] for p in prompts) / chars_per_token)
    warm = [_allocate(prompts, end, provider, chars_per_token) for end in (0, 1)]
    cold = _allocate(prompts, 1, provider, chars_per_token, warm=False)
    cache = [_cache_split(rows, chars_per_token) for rows in warm]
    worst_case_output = max_output_tokens * sum(p.calls[1] for p in prompts)

    ceiling = input_ceiling(provider, model)
    largest = max((p.ceiling_chars for p in prompts), default=0)
    largest_tokens = int(largest / CHARS_PER_TOKEN)
    measured_tokens = int(largest / chars_per_token)

    return {
        "provider": provider,
        "model": model,
        "assumed": assumed,
        "measurement": measurement,
        "chars_per_token": chars_per_token,
        "input_tokens": (low, high),
        "cache_tokens": cache,
        "output_tokens_worst_case": worst_case_output,
        # The high end has every call run to the output cap, which can outlast
        # the cache, so it prices every call as a fresh cache write.
        "cost": (_cost(provider, model, warm[0], 0, chars_per_token),
                 _cost(provider, model, cold, max_output_tokens, chars_per_token)),
        "input_ceiling": ceiling,
        "largest_prompt_tokens": largest_tokens,
        # None, not False, when no ceiling is recorded: unchecked is not the
        # same answer as fits, and pricing.input_ceiling sets that rule.
        "over_ceiling": None if ceiling is None else largest_tokens > ceiling,
        "measured_prompt_tokens": measured_tokens,
        "measured_over_ceiling": (measurement is not None and ceiling is not None
                                  and measured_tokens > ceiling),
        "notes": [p.note for p in prompts if p.note] + list(extra_notes),
        "prompts": list(prompts),
    }


def _chars_per_token(measurement, provider):
    if measurement is not None:
        return measurement.chars_per_token
    return PRICING_CHARS_PER_TOKEN[provider]


def _allocate(prompts, end, provider, chars_per_token, warm=True):
    """Per prompt, (calls, uncached chars, cache-write chars, cache-read chars)
    at one end of the call range. Warm, each distinct prefix is written by the
    first call that sends it, in plan order, and read by every later one. Cold,
    every call misses and writes it again: what Anthropic bills when a call
    starts more than five minutes after the one before. crawl places a
    breakpoint for Anthropic alone, so any other provider is priced at full
    input, and so is a prefix Anthropic is too short to cache. Kept per prompt
    because a model like claude-haiku-5-5 prices each request by its own
    length (agent-projects-0w98)."""
    written = set()
    rows = []
    for p in prompts:
        n = p.calls[end]
        cached = p.cached_chars if (provider == "anthropic" and n and
                                    p.cached_chars / chars_per_token >= MIN_CACHEABLE_TOKENS) else 0
        if not cached:
            write, read = 0, 0
        elif not warm:
            write, read = cached * n, 0
        elif cached in written:
            write, read = 0, cached * n
        else:
            written.add(cached)
            write, read = cached, cached * (n - 1)
        rows.append((n, p.chars_per_call * n - write - read, write, read))
    return rows


def _cache_split(rows, chars_per_token):
    """(write, read) tokens across every prompt."""
    return (int(sum(write for _, _, write, _ in rows) / chars_per_token),
            int(sum(read for _, _, _, read in rows) / chars_per_token))


def _cost(provider, model, rows, output_per_call, chars_per_token):
    """Each prompt's calls priced together, at the rate one call's length sets."""
    if get_price(provider, model) is None:
        return None
    return sum(cost_for(provider, model, {
        "input_tokens": uncached / chars_per_token, "output_tokens": output_per_call * n,
        "cache_read_tokens": read / chars_per_token, "cache_write_tokens": write / chars_per_token,
    }, requests=n) for n, uncached, write, read in rows if n)


def format_estimate(e, codebase_budget=None):
    """The estimate a reader sees, under the crawl counts.

    Ranges print as a range. A figure the estimate cannot know is named in a
    note rather than folded into a number, the rule the Preview contract set:
    absent and said, never silently zero.
    """
    low, high = e["input_tokens"]
    assumed = " (assumed: no LLM key is set)" if e.get("assumed") else ""
    lines = ["", f"  Model:           {e['provider']}/{e['model']}{assumed}"]
    m = e.get("measurement")
    if m is not None:
        lines.append(f"  Token counts:    measured with {m.source} on a "
                     f"{m.sample_chars:,}-char sample ({m.chars_per_token:.2f} chars per token)")
    if codebase_budget is not None:
        # coderay-5wu.15: a user comparing budgets needs to see which one
        # produced the number in front of them.
        lines.append(f"  Codebase budget: {codebase_budget:,} chars")
    lines.append(f"  Input tokens:    {_range(low, high)}")
    (write_low, read_low), (write_high, read_high) = e["cache_tokens"]
    if write_high:
        lines.append(f"    of which:      {_range(write_low, write_high)} cache write, "
                     f"{_range(read_low, read_high)} cache read")
    lines += [f"  Output tokens:   up to {e['output_tokens_worst_case']:,} (worst case: "
              "every call hits the cap)"]

    cost_low, cost_high = e["cost"]
    if cost_low is None or cost_high is None:
        lines.append(f"  Cost:            unknown (no pricing recorded for {e['model']})")
    else:
        lines.append(f"  Cost:            ${cost_low:,.4f} to ${cost_high:,.4f}")

    lines.append("")
    lines.append("  Prompt                          calls     tokens each")
    for p in e["prompts"]:
        tokens = int(p.chars_per_call / e["chars_per_token"])
        lines.append(f"    {p.template:<28}{_range(*p.calls):>9}{tokens:>14,}")

    for note in (*e["notes"], *_verdict(e)):
        lines += ["", *textwrap.wrap(note, width=76, initial_indent="  NOTE: ",
                                     subsequent_indent="        ")]
    caching = _caching_note(e)
    if caching:
        lines += ["", *textwrap.wrap(caching, width=76, initial_indent="  ",
                                     subsequent_indent="  ")]
    return "\n".join(lines)


def _caching_note(e):
    if not any(p.cached_chars for p in e["prompts"]):
        return ""
    if e["provider"] == "anthropic":
        if not e["cache_tokens"][1][0]:
            return ""  # every prefix too short to cache: priced at full input
        return ("The low end prices the repository text this analysis repeats "
                "across calls as one cache write and cache reads after it, which "
                "needs each call to start within five minutes of the one before. "
                "The high end prices every call as a fresh cache write, since a "
                "call that runs to the output cap can outlast the cache.")
    return (f"This estimate does not account for prompt caching on {e['provider']}: "
            "a run reuses the same text across calls, so the real cost can be "
            "under the low end.")


def _range(low, high):
    return f"{low:,}" if low == high else f"{low:,} to {high:,}"


def _verdict(e):
    """Whether a real run would be refused before it spent anything (coderay-8vk)."""
    ceiling, largest = e["input_ceiling"], e["largest_prompt_tokens"]
    if ceiling is None:
        return ["No input ceiling is recorded for this model, so a prompt too large "
                "for it would be refused by the provider rather than caught before "
                "the call."]
    if e["over_ceiling"]:
        return [f"This run would be refused before its first call: its largest prompt "
                f"is about {largest:,} tokens, over {e['model']}'s {ceiling:,}-token "
                f"input ceiling. Lower --codebase-budget."]
    if e["measured_over_ceiling"]:
        m = e["measurement"]
        return [f"The pre-flight guard would let this run start, but measured at "
                f"{m.chars_per_token:.2f} chars per token its largest prompt is about "
                f"{e['measured_prompt_tokens']:,} tokens, over {e['model']}'s "
                f"{ceiling:,}-token input ceiling, so the provider may reject it. "
                f"Lower --codebase-budget."]
    return []
