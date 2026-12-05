"""Per-model facts for the models crawl talks to: $/token pricing, and the
most input each one accepts.

Prices are $/token (not $/1M) since usage records store raw token counts.
Anthropic publishes a cache read and cache write rate per model; claude-sonnet-5
happens to equal 0.1x and 1.25x of its input rate, and not every model does
(claude-sonnet-5-5 reads cache at 0.05x of input). Take
the rate the page publishes rather than computing one.
See docs/superpowers/specs/2026-08-28-token-cost-reporting-design.md
for sourcing and promotional-pricing expiry dates.
"""

import json
import os
import sys

from .files import write_text_atomic

_PER_MILLION = {
    # All four are the rates claude.com/pricing publishes for this model. Its
    # cache read and write happen to equal 0.1x and 1.25x of its input; reread
    # the page rather than rescaling them, since a model whose rates do not
    # follow that ratio is priced wrong by anyone who assumes it does.
    ("anthropic", "claude-sonnet-5"): {
        "input": 2.00, "output": 10.00, "cache_read": 0.20, "cache_write": 2.50,
    },
    # platform.claude.com/docs/en/about-claude/pricing, read 2026-11-16. These
    # break the 0.1x cache-read ratio: 0.05x on Sonnet 5.5, 0.025x on Fable
    # 5.2. Haiku 5.5 is left out on purpose: its rates rise 5x past a
    # 100,000-token prompt, and one flat price would misreport one side.
    ("anthropic", "claude-sonnet-5-5"): {
        "input": 2.00, "output": 10.00, "cache_read": 0.10, "cache_write": 2.50,
    },
    ("anthropic", "claude-opus-5-5"): {
        "input": 4.00, "output": 20.00, "cache_read": 0.20, "cache_write": 5.00,
    },
    ("anthropic", "claude-fable-5-2"): {
        "input": 8.00, "output": 40.00, "cache_read": 0.20, "cache_write": 10.00,
    },
    ("openai", "gpt-5.6-terra"): {
        "input": 2.00, "output": 12.00, "cache_read": 0.20, "cache_write": 0.0,
    },
    # TODO(2026-12-31): promotional pricing expiry -- reverify against Google's
    # published rates after this date.
    ("gemini", "gemini-3.8-flash"): {
        "input": 0.75, "output": 3.75, "cache_read": 0.075,
        "cache_write": 0.0,  # not modeled: Gemini bills cache storage hourly, not per-token
    },
}

BUILTIN_PRICES = {
    key: {field: dollars / 1_000_000 for field, dollars in prices.items()}
    for key, prices in _PER_MILLION.items()
}

# The most input a model accepts, per model. Kept out of _PER_MILLION because
# every field in there is divided by a million to reach $/token, with no
# allowlist, so a token count placed there comes back scaled by 1e-6.
#
# A model absent from this table has no ceiling recorded and is not checked
# against one; a guessed ceiling would refuse runs that would have worked.
#
# Each figure is a limit on the input alone, not a context window spanning the
# output too. Every vendor here publishes both, and the two are easy to
# confuse: on the OpenAI page below they differ by exactly that model's output
# cap. Take the input figure, or the guard passes prompts the provider will
# refuse (coderay-8vk).
INPUT_CEILINGS = {
    # The API reported this limit itself when it refused an oversized prompt:
    # "prompt is too long: 1385407 tokens > 1000000 maximum" (coderay-cvi).
    # Anthropic's window spans the response as well, but a prompt over this on
    # its own is refused outright, so it is the input ceiling too.
    ("anthropic", "claude-sonnet-5"): 1_000_000,
    # max_input_tokens from GET /v1/models/{id}, read 2026-11-16.
    ("anthropic", "claude-sonnet-5-5"): 1_000_000,
    ("anthropic", "claude-opus-5-5"): 1_000_000,
    ("anthropic", "claude-fable-5-2"): 1_000_000,
    # "Maximum input tokens: 922,000", beside "1,050,000 context window" and
    # "128,000 max output tokens" --
    # developers.openai.com/api/docs/models/gpt-5.6-terra.md. Only the .md
    # form of the page carries the input row; the rendered HTML builds it
    # client-side and a fetch of that shows the window alone.
    ("openai", "gpt-5.6-terra"): 922_000,
    # "Input token limit 1,048,576", beside "Output token limit 65,536" --
    # ai.google.dev/gemini-api/docs/models/gemini-3.8-flash. Readable at run
    # time as types.Model.input_token_limit, whose own docstring reads "The
    # maximum number of input tokens that the model can handle", if this ever
    # needs checking against the live API rather than the docs.
    ("gemini", "gemini-3.8-flash"): 1_048_576,
}

CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "crawl")
OVERRIDE_FILE = os.path.join(CONFIG_DIR, "pricing.json")


def load_overrides():
    if not os.path.exists(OVERRIDE_FILE):
        return {}
    try:
        with open(OVERRIDE_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        print(f"Warning: couldn't read {OVERRIDE_FILE} ({e}); ignoring overrides", file=sys.stderr)
        return {}
    return data if isinstance(data, dict) else {}


def save_override(provider, model, per_million):
    """Write one $/1M entry to the override file, leaving the others in place.
    Keys beyond the four price fields are kept as written -- scripts/pricing_overrides.py
    records a source URL and a verified date beside each price, and get_price
    reads past them."""
    overrides = load_overrides()
    overrides[f"{provider}:{model}"] = per_million
    os.makedirs(CONFIG_DIR, exist_ok=True)
    write_text_atomic(OVERRIDE_FILE, json.dumps(overrides, indent=2))


def remove_override(provider, model):
    """Drop (provider, model) from the override file, uncovering whatever the
    built-in table holds. True if an entry was there, False if there was
    nothing to remove -- a caller has to be able to tell those apart."""
    overrides = load_overrides()
    # Popped against a sentinel, not None: a hand-edited file can store an
    # entry as JSON null, and that key is present. Read as absent it survives
    # every remove, leaving a malformed entry nothing but an editor can clear.
    missing = object()
    if overrides.pop(f"{provider}:{model}", missing) is missing:
        return False
    os.makedirs(CONFIG_DIR, exist_ok=True)
    write_text_atomic(OVERRIDE_FILE, json.dumps(overrides, indent=2))
    return True


def get_price(provider, model):
    """$/token dict for (provider, model): the override file wins, then the
    built-in table, else None if unpriced."""
    overrides = load_overrides()
    entry = overrides.get(f"{provider}:{model}")
    if entry is not None:
        try:
            if not isinstance(entry, dict):
                raise TypeError(f"override entry for {provider}:{model} is not an object")
            return {
                field: float(entry.get(field, 0.0) or 0.0) / 1_000_000
                for field in ("input", "output", "cache_read", "cache_write")
            }
        except (TypeError, ValueError, AttributeError) as e:
            print(f"Warning: ignoring malformed pricing override for {provider}:{model} ({e})", file=sys.stderr)
    return BUILTIN_PRICES.get((provider, model))


def input_ceiling(provider, model):
    """The most input (provider, model) accepts, or None when no figure is
    recorded for it -- an unknown ceiling means "unchecked", not "unlimited"."""
    return INPUT_CEILINGS.get((provider, model))


def cost_for(provider, model, usage_record):
    """Dollar cost of one usage record, or None if the model isn't priced."""
    price = get_price(provider, model)
    if price is None:
        return None
    return (
        usage_record["input_tokens"] * price["input"]
        + usage_record["output_tokens"] * price["output"]
        + usage_record["cache_read_tokens"] * price["cache_read"]
        + usage_record["cache_write_tokens"] * price["cache_write"]
    )


def prompt_for_pricing(provider, model):
    """Ask for $/1M pricing on an unpriced model and persist it to the
    override file. Returns the $/1M dict written, or None if skipped
    (stdin isn't a tty)."""
    if not sys.stdin.isatty():
        return None
    print(f"No pricing for {provider}/{model}. Enter $/1M tokens (blank to skip):")
    per_million = {}
    try:
        for field in ("input", "output", "cache_read", "cache_write"):
            raw = input(f"  {field.replace('_', ' ')}: ").strip()
            per_million[field] = float(raw) if raw else 0.0
    except (ValueError, EOFError):
        print("Skipping pricing entry.")
        return None
    if not any(per_million.values()):
        print("No pricing entered, skipping.")
        return None
    save_override(provider, model, per_million)
    return per_million


def ensure_priced(provider, model):
    """Prompt for pricing if (provider, model) is unpriced and stdin is a
    tty. Call before any LLM call so a run doesn't prompt mid-flight."""
    if get_price(provider, model) is None:
        prompt_for_pricing(provider, model)
