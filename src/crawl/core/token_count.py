"""Measure a provider's tokens-per-char on a sample of the repository text.

`crawl estimate-token-usage --count-tokens` replaces the default chars-per-token ratio with
the ratio this reports. Anthropic and Gemini count through their own endpoints,
so those two need a key and the network; OpenAI counts locally with tiktoken.
Every failure is a CountError carrying a message fit to print, never a traceback.
"""
import os
from dataclasses import dataclass

SAMPLE_CHARS = 100_000
SAMPLE_CHUNKS = 10

# What tiktoken is asked for when it does not know the model's name.
FALLBACK_OPENAI_ENCODING = "o200k_base"


class CountError(Exception):
    """A count could not be had, with the reason in words."""


@dataclass(frozen=True)
class Measurement:
    source: str
    sample_chars: int
    chars_per_token: float


def measure(provider, model, text):
    """The ratio the provider's tokenizer gives on SAMPLE_CHARS of `text`, taken
    in SAMPLE_CHUNKS evenly spaced pieces when the text is longer."""
    counter = COUNTERS.get(provider)
    if counter is None:
        raise CountError(f"No token counter for provider {provider!r}.")
    sample = _sample(text)
    if not sample:
        raise CountError("There is no text to sample.")
    source, tokens = counter(model, sample)
    if tokens <= 0:
        raise CountError(f"{source} counted zero tokens in a {len(sample):,}-char sample.")
    return Measurement(source, len(sample), len(sample) / tokens)


def _sample(text):
    if len(text) <= SAMPLE_CHARS:
        return text
    size = SAMPLE_CHARS // SAMPLE_CHUNKS
    step = (len(text) - size) // (SAMPLE_CHUNKS - 1)
    return "".join(text[i * step:i * step + size] for i in range(SAMPLE_CHUNKS))


def _require_key(name, provider):
    key = os.environ.get(name)
    if not key:
        raise CountError(f"{name} is not set, and counting tokens with {provider} needs it.")
    return key


def _openai(model, sample):
    try:
        import tiktoken
    except ImportError as err:
        raise CountError("tiktoken is not installed. Install it with "
                         "pip install 'crawl[openai]'.") from err
    try:
        try:
            encoding = tiktoken.encoding_for_model(model)
        except KeyError:
            encoding = tiktoken.get_encoding(FALLBACK_OPENAI_ENCODING)
        # A repository can hold the literal text of a special token, which
        # tiktoken refuses to encode unless told it is ordinary text.
        tokens = len(encoding.encode(sample, disallowed_special=()))
    except Exception as err:
        raise CountError(f"tiktoken could not count: {err}") from err
    return f"tiktoken {encoding.name}", tokens


def _anthropic(model, sample):
    _require_key("ANTHROPIC_API_KEY", "Anthropic")
    try:
        import anthropic
        response = anthropic.Anthropic().messages.count_tokens(
            model=model, messages=[{"role": "user", "content": sample}])
    except Exception as err:
        raise CountError(f"Anthropic count_tokens failed: {err}") from err
    return "Anthropic count_tokens", response.input_tokens


def _gemini(model, sample):
    key = _require_key("GEMINI_API_KEY", "Gemini")
    try:
        from google import genai
    except ImportError as err:
        raise CountError("google-genai is not installed. Install it with "
                         "pip install 'crawl[gemini]'.") from err
    try:
        response = genai.Client(api_key=key).models.count_tokens(
            model=model, contents=sample)
    except Exception as err:
        raise CountError(f"Gemini count_tokens failed: {err}") from err
    return "Gemini count_tokens", response.total_tokens


COUNTERS = {"anthropic": _anthropic, "openai": _openai, "gemini": _gemini}
