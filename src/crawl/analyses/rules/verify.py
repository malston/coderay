"""Check each rule's citation, number the rules, and write their cards.

A rule names its file and quotes the line or lines it rests on. The quote is
searched for in the text the model was sent for that file, and file:line is
computed from where it is found, so a citation is never the model's own
number. A rule whose file was not in the bundle, or whose quote is not in the
file, is dropped and counted by reason (coderay-ful.1). No model call.
"""
import re

from crawl.core.render import md_line

# The three lenses, in the order the page shows them.
CATEGORIES = ("calculation", "validation", "lifecycle")
CATEGORY_LABELS = {"calculation": "Calculation", "validation": "Validation and eligibility",
                   "lifecycle": "State and lifecycle"}
REQUIRED = ("name", "category", "file", "quote", "given", "when", "then")

NO_FILE = "file not in the bundle"
NO_QUOTE = "quote not found in the file"
MISSING = "missing a required field"
AMBIGUOUS_REASON = "quote matches more than one place"
DUPLICATE = "same lines as another rule"

# locate()'s answer for a quote found in more than one place: citing the first
# could name an unrelated function's line as verified (PR review).
AMBIGUOUS = object()


def locate(quote, text):
    """(first, last) line numbers, counted from 1, of the consecutive lines of
    `text` the non-blank lines of `quote` sit on, indentation ignored; None
    when they do not, AMBIGUOUS when they match in more than one place. Each
    quote line must equal its file line or be part of it; a unique match
    where every line is equal is taken before part-line matches are tried."""
    # Lines are counted on "\n" alone, as editors and git count them: a form
    # feed is not a line (PR review). Blank lines are left out of both sides,
    # so a quote spanning one still matches, and the match is mapped back to
    # the file's own line numbers.
    wanted = [line.strip() for line in str(quote or "").split("\n") if line.strip()]
    if not wanted:
        return None
    numbered = [(n, line.strip()) for n, line in enumerate(text.split("\n"), 1) if line.strip()]
    lines = [line for _n, line in numbered]
    for exact in (True, False):
        starts = [start for start in range(len(lines) - len(wanted) + 1)
                  if all(_matches(w, l, exact) for w, l in zip(wanted, lines[start:start + len(wanted)]))]
        if len(starts) > 1:
            return AMBIGUOUS
        if starts:
            return numbered[starts[0]][0], numbered[starts[0] + len(wanted) - 1][0]
    return None


def _matches(wanted, line, exact):
    """A quote line against a file line. A part-line match must cover at least
    half the file line: a quoted token ("0", "total") verifies nothing (PR review)."""
    if exact:
        return wanted == line
    return wanted in line and len(wanted) * 2 >= len(line)


def verify(rules, file_texts):
    """(kept, dropped). kept: the rules whose citation resolved, each with a
    `citation` ("path:line" or "path:first-last") and an `id` (RULE-001...),
    de-duplicated by the lines they cite and numbered in CATEGORIES order.
    dropped: {reason: count}."""
    dropped, kept, seen = {}, [], set()

    def drop(reason):
        dropped[reason] = dropped.get(reason, 0) + 1

    for rule in rules:
        if not isinstance(rule, dict) or any(not str(rule.get(f) or "").strip() for f in REQUIRED):
            drop(MISSING)
            continue
        path = str(rule["file"]).strip()
        if path not in file_texts:
            drop(NO_FILE)
            continue
        lines = locate(rule["quote"], file_texts[path])
        if lines is None:
            drop(NO_QUOTE)
            continue
        if lines is AMBIGUOUS:
            drop(AMBIGUOUS_REASON)
            continue
        key = (path, *lines)
        if key in seen:          # counted, not lost: two lenses, or two rules, on one span
            drop(DUPLICATE)
            continue
        seen.add(key)
        first, last = lines
        kept.append({**rule, "file": path, "lines": lines,
                     "citation": f"{path}:{first}" if first == last else f"{path}:{first}-{last}"})
    order = {c: i for i, c in enumerate(CATEGORIES)}
    kept.sort(key=lambda r: order.get(str(r["category"]).strip().lower(), len(CATEGORIES)))
    for n, rule in enumerate(kept, 1):
        rule["id"] = f"RULE-{n:03d}"
    return kept, dropped


def _code(text):
    """`text` as an inline code span no backtick inside it can end."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    ticks = "`" * (longest + 1)
    return f"{ticks} {text} {ticks}" if longest else f"`{text}`"


def _fence(text):
    """A code fence longer than any run of backticks in `text`."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def _card(rule):
    fence = _fence(rule["quote"])
    lines = [f"### {rule['id']} · {md_line(rule['name'])}",
             f"**Source:** {_code(md_line(rule['citation']))} · **Priority:** {md_line(rule.get('priority', ''))}"
             f" · **Confidence:** {md_line(rule.get('confidence', ''))}",
             "",
             md_line(rule.get("plain_english", "")),
             "",
             f"Given {md_line(rule['given'])}  ",
             f"When {md_line(rule['when'])}  ",
             f"Then {md_line(rule['then'])}"]
    for field, label in (("parameters", "Parameters"), ("edge_cases", "Edge cases"),
                         ("suspected_defect", "Suspected defect")):
        if str(rule.get(field) or "").strip():
            lines += ["", f"**{label}:** {md_line(rule[field])}"]
    lines += ["", fence, str(rule["quote"]).strip("\n"), fence]
    return "\n".join(lines)


def cards(kept, category):
    """The markdown cards of one category, or "" when it has none."""
    return "\n\n".join(_card(r) for r in kept if str(r["category"]).strip().lower() == category)


def sme_cards(kept):
    """One card per rule below High confidence, with its question for a
    subject-matter expert."""
    out = []
    for rule in kept:
        if str(rule.get("confidence", "")).strip().lower() == "high":
            continue
        question = md_line(rule.get("sme_question") or "No question given; confirm the rule as written.")
        out.append(f"### {rule['id']} · {md_line(rule['name'])}\n"
                   f"{_code(md_line(rule['citation']))} · {md_line(rule.get('confidence', ''))} confidence\n\n{question}")
    return "\n\n".join(out)
