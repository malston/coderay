"""Shared plumbing for the pipeline's LLM-calling nodes: fill a prompt's
`{slots}`, pull a fenced ```yaml block, retry a structured call when a
flaky model drops a field or returns malformed YAML, and make one try at a
reply that must hold a `###` card, for a node that retries by itself.
"""
import json
import re
from importlib import resources

import yaml

from .call_llm import CACHE_BREAKPOINT, call_llm
from .text import printable

HOUSE_STYLE_SLOT = "{house_style}"
UNTRUSTED_NOTE_SLOT = "{untrusted_note}"


def _core_prompt(name):
    return (resources.files("crawl.core") / "prompts" / name).read_text(encoding="utf-8").strip()


def house_style(with_evidence=True):
    """The voice every report is written in: one shipped block, the single
    source for the rules, read by the model at generation time and by anyone
    writing or editing a prompt (coderay-aph). A prompt whose reader is
    deliberately not an engineer (product-intent's pain scene and variant
    sentence) keeps its own voice and has no slot.

    The evidence rules (cite file and symbol, trace one real path) ride along
    by default. A prompt that is handed no source, only counts and section
    gists like the overview, passes with_evidence=False so the model is not
    told to cite what it cannot see."""
    text = _core_prompt("house-style.md")
    if with_evidence:
        text += "\n\n" + _core_prompt("evidence-discipline.md")
    return text


def read_prompt(prompts_dir, name):
    """Read a prompt file from a directory (an importlib.resources Traversable
    or a pathlib.Path). `crawl/analyses/tour/prompts/` stays the source of truth
    for every prompt.

    A prompt that writes prose carries `{house_style}` in its static prefix and
    gets the shared block filled here, so no prompt restates the voice rules; a
    prompt whose reply is parsed (JSON, YAML) has no slot and is returned as is.
    A prompt that fills repository text through `untrusted()` carries
    `{untrusted_note}`, filled here with the one sentence saying what those
    tags mean."""
    template = (prompts_dir / name).read_text(encoding="utf-8")
    if HOUSE_STYLE_SLOT in template:
        template = template.replace(HOUSE_STYLE_SLOT, house_style())
    if UNTRUSTED_NOTE_SLOT in template:
        template = template.replace(UNTRUSTED_NOTE_SLOT, _core_prompt("untrusted-note.md"))
    return template


# A closing tag whose name starts with untrusted_, in any letter case and with
# stray spaces around the slash, which a model could still read as a close.
_BOUNDARY_CLOSE = re.compile(r"<\s*/\s*(untrusted_)", re.IGNORECASE)


def escape_boundary(text):
    """Repository text with every closing `untrusted_` tag escaped, so the
    boundary it is joined into keeps its one real close (agent-projects-p17a).
    `</untrusted_codebase>` in a repo file had ended the boundary early, and
    the text after it read as instructions. Deterministic, so a cached prefix
    stays the same on every call. Lookalikes are not handled: an HTML entity
    (`&lt;/untrusted_codebase&gt;`), fullwidth brackets, or a hyphen for the
    underscore."""
    return _BOUNDARY_CLOSE.sub(r"<\\/\1", text)


def untrusted(text, kind):
    """Repository text marked as data where it sits in a prompt: wrapped in an
    `untrusted_<kind>` tag, with closing tags inside escaped. A value of one
    line stays inline; a longer one gets the tags on lines of their own. For
    text filled into the task rather than joined in by `bundle_first`; the
    template carries `{untrusted_note}` to say what the tags mean
    (agent-projects-5iv6)."""
    text = escape_boundary(str(text))
    if "\n" in text:
        return f"<untrusted_{kind}>\n{text}\n</untrusted_{kind}>"
    return f"<untrusted_{kind}>{text}</untrusted_{kind}>"


def bundle_first(bundle, task):
    """A prompt that leads with the repository text, then a cache breakpoint,
    then the task (agent-projects-p24x).

    Every call an analysis makes over the same bundle then shares one prefix,
    so the provider caches the bundle on the first call and reads it back on
    the rest. Anthropic's long-context guidance puts long documents above the
    query anyway. The bundle is joined in, never filled: it is repository
    text, and a `{slot}` inside it is a literal."""
    head, _, tail = _core_prompt("untrusted-bundle.md").partition("{bundle}")
    return f"{head}{escape_boundary(bundle)}{tail}\n\n{CACHE_BREAKPOINT}\n\n{task}"


_SLOT = re.compile(r"\{(\w+)\}")


def fill(template, **kwargs):
    """Fill {key} slots by literal replacement, in one pass over the template.

    Unlike str.format, this leaves the prompts' literal JSON/Mermaid examples
    (which contain `{ }`) untouched, so the prompt files stay clean copies. A
    slot is looked for in the template alone, never in a value already put in:
    one at a time, a diff holding `{closing_diff}` had another diff's text
    written into it (agent-projects-5iv6)."""
    return _SLOT.sub(lambda m: str(kwargs[m[1]]) if m[1] in kwargs else m[0], template)


def extract_mermaid(md, kind=None):
    """Pull the body of the first matching ```mermaid fence, or "" if none match.

    `kind` narrows it to a diagram type ("erDiagram", "sequenceDiagram"): a
    reply that opens with a flowchart and puts the ERD second would otherwise
    hand the caller the wrong diagram. Without it the first fence wins, which
    is what every caller but schema wants."""
    for m in re.finditer(r"```mermaid\s*\n(.*?)```", md or "", re.DOTALL):
        body = m.group(1).strip()
        if kind is None or body.startswith(kind):
            return body
    return ""


def parse_json(text):
    """Decode the first JSON value in a reply. Starts after a ```json fence if
    present, but uses raw_decode (not a closing-fence regex) so a nested code or
    ```mermaid block inside a string value can't truncate the parse. Raises so a
    bad reply retries."""
    m = re.search(r"```json[ \t]*\n", text)
    search = text[m.end():] if m else text
    decoder = json.JSONDecoder()
    for i, ch in enumerate(search):
        if ch in "[{":
            try:
                obj, _ = decoder.raw_decode(search[i:])
                return obj
            except ValueError:
                continue
    raise AssertionError(f"No JSON found in LLM response. Got:\n{printable(text, 500)}")


def parse_yaml(text):
    """Extract and parse a ```yaml fenced block. Raises so a bad reply retries."""
    m = re.search(r"```yaml\s*\n(.*?)```", text, re.DOTALL)
    if not m:
        raise ValueError(f"LLM response missing ```yaml fence. Got:\n{printable(text, 500)}")
    return yaml.safe_load(m.group(1))


# What a bad REPLY can raise, as opposed to a broken transport. TypeError and
# AttributeError are here because normalize() sees whatever the model returned:
# `"name" in 42` raises TypeError and `[].get(...)` raises AttributeError, and
# without them a wrong-shaped reply skips all four retries AND the caller's
# fallback, killing the run. That was coderay-q2r.18, fixed then at the call
# site; this is the root (coderay-q2r.33). Transport errors are deliberately
# NOT here -- they belong to the node's own max_retries.
_REPLY_ERRORS = (AssertionError, ValueError, KeyError, TypeError, AttributeError,
                 yaml.YAMLError)


# How much of a rejection a retry repeats back to the model. A normalize error
# can quote the reply it rejected, and the retry needs the reason, not the reply.
RETRY_REASON_CHARS = 300


def _retry_reason(error):
    """What normalize said was wrong with the last reply, on one line, short."""
    text = " ".join(str(error).split())
    return text if len(text) <= RETRY_REASON_CHARS else text[:RETRY_REASON_CHARS] + "..."


def json_call(prompt, normalize, retries=4):
    """Call the model, parse its JSON reply, and validate/normalize it.

    The JSON twin of yaml_call: on a bad or incomplete reply -- a flaky model
    drops a required field on a very large prompt -- retry with a changed tail,
    which nudges the model to return the whole schema and dodges the response
    cache so the retry is genuinely fresh. Network errors are NOT caught; they
    bubble up to the node's own max_retries."""
    last = None
    for k in range(retries):
        # The reason as well as the format hint: a reply rejected for its
        # content otherwise comes back the same on every try (agent-projects-p45y).
        tail = "" if k == 0 else (
            f"\n\nYour previous reply was rejected: {_retry_reason(last)}\n"
            f"Return COMPLETE JSON with every required top-level field. (retry {k})")
        reply = call_llm(prompt + tail)  # outside the try: its errors are not bad replies (coderay-q2r.41)
        try:
            return normalize(parse_json(reply))
        except _REPLY_ERRORS as e:
            print(f"  json_call attempt {k + 1}/{retries} failed: {e}")
            last = e
    raise AssertionError(f"json_call gave up after {retries} tries. Last error: {last}")


def yaml_call(prompt, normalize, retries=4):
    """Call the model, parse its ```yaml reply, and validate/normalize it.

    On a bad or incomplete reply, retry with a changed prompt tail -- an
    unescaped quote inside a quoted string is the common failure, and varying
    the tail both nudges the model to fix its quoting and dodges the response
    cache (so the retry is genuinely fresh, not a replay of the cached miss).
    Network errors are NOT caught here; they bubble up to the node's own
    max_retries."""
    last = None
    for k in range(retries):
        tail = "" if k == 0 else (
            f"\n\nYour previous reply was rejected: {_retry_reason(last)}\n"
            f"Return VALID YAML: put every string value in double quotes and "
            f"escape any double quote inside it as \\\". (retry {k})")
        reply = call_llm(prompt + tail)  # outside the try: its errors are not bad replies (coderay-q2r.41)
        try:
            return normalize(parse_yaml(reply))
        except _REPLY_ERRORS as e:
            print(f"  yaml_call attempt {k + 1}/{retries} failed: {e}")
            last = e
    raise AssertionError(f"yaml_call gave up after {retries} tries. Last error: {last}")


# Where a `###` card starts. card_call checks a reply for it, and a node that
# drops the text before the first card cuts here, so the two cannot disagree.
CARD_START = re.compile(r"^###\s", re.MULTILINE)


# Joined to the end of a prompt by card_call. The end, so the text before
# CACHE_BREAKPOINT is the same on every try; numbered, so the third try does
# not replay the second's cached reply.
CARD_RETRY_LINE = ("\n\nYour previous reply was rejected: it had no `###` card in it. "
                   "(retry {k})")


def card_call(prompt, rejected, missing):
    """Call the model once for a reply that must hold a `###` card, and return
    it stripped. A reply without one raises AssertionError(missing). A card is a
    line that starts with `###` and whitespace, which is where core/render.py
    cuts one; `###` inside a sentence or `####` is not.

    There is no loop here: the node's own max_retries is the only one, so a
    rejected reply costs at most that many paid calls. What this adds is that
    each of those tries is a real one. call_llm caches a reply before anyone
    looks at it, so the same prompt again replays the rejected reply; after a
    rejection the prompt goes out with CARD_RETRY_LINE at its end
    (agent-projects-tdo1).

    `rejected` maps a prompt to how many of its replies were rejected. The
    node's prep creates it empty and hands it over in the prep result, which
    PocketFlow passes to every try and prep makes anew for each run. It counts
    per prompt because one exec can send several, as schema's deep dive does.

    Errors from call_llm are NOT caught and not counted, since no reply was
    rejected. That includes EmptyReply, which call_llm raises before the cache
    write: the same prompt again is already a real try."""
    k = rejected.get(prompt, 0)
    md = call_llm(prompt + CARD_RETRY_LINE.format(k=k) if k else prompt).strip()
    if not CARD_START.search(md):
        rejected[prompt] = k + 1
        raise AssertionError(missing)
    return md
