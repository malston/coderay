"""The names of the settings in a `.env` file, and nothing of their values.

A value can run over several lines, so the file is read setting by setting: where
a value ends decides where the next setting can start."""
import re
from bisect import bisect_left

_NAME = re.compile(r"[A-Z][A-Z0-9_]+")
# Space, but no line feed: a line ends at a line feed alone.
_GAP = r"[^\S\n]*+"
_ONLY_EQUALS = re.compile(r"=++\s*+")
# What stands before a value. A name in quotes or before a colon is not taken,
# but its value can run over lines too.
_SETTING = re.compile(rf"{_GAP}(?:export[^\S\n]++)?(?P<quote>['\"]?)(?P<name>[\w.-]++)(?P=quote)"
                      rf"{_GAP}(?P<sign>=|:(?=\s)){_GAP}")
_OPENING = re.compile(r"\$?(\"\"\"|'''|[\"'`])")
# From behind an opening quote to behind the closing one. A backslash goes with
# the character after it, and more than three quotes in a row close as three do.
_CLOSING = {
    **{q: re.compile(rf"(?:[^\\{q}]++|\\.)*+({q})", re.S) for q in "\"'`"},
    **{q * 3: re.compile(rf"(?:[^\\{q}]++|\\.|{q}(?!{q}{q}))*+({q}{{3,}}+)", re.S) for q in "\"'"},
}
# Nothing more of the value: the rest of the line is empty or a comment.
_NOTHING_MORE = re.compile(rf"{_GAP}(?:#[^\n]*+)?(?:\n|\Z)")
# Text behind a closing quote, up to a quote, a comment or the end of the line.
_TEXT = re.compile(r"(?:[^\\\n#\"'`]++|\\[^\n])*+")
# A plain value, up to a comment, the end of the line, or what leaves it open: a
# quote with no partner on the line, or a backslash at its end. The apostrophe of
# "Bob's" is no quote.
_PLAIN = re.compile(r"""(?:[^\s#\\"'`]++|[^\S\n]|(?<=\S)\#|\\.|"(?:[^"\\\n]++|\\.)*+"|'[^'\n]*+'"""
                    r"""|`(?:[^`\\\n]++|\\.)*+`|(?<=\w)'(?=\w))*+""")
_KEY = re.compile(r"[A-Za-z0-9+/]{16,}+\s*+")
# A line inside a long key, or the last one, which can be padded with `=`.
_KEY_LINE = re.compile(rf"{_GAP}[A-Za-z0-9+/]++=*+(?P<behind>[\\\"'`]?){_GAP}(?=\n|\Z)")
# A here-document, `$(cat <<EOF`, and a line that holds one word, which can end it.
_HERE_DOCUMENT = re.compile(r"(?<!<)<<(?!<)-?[^\S\n]*+(['\"]?)(?P<word>\w++)\1")
_ONE_WORD = re.compile(rf"^{_GAP}(\w++)[^\w\n]*+$", re.M)


def env_names(text, limit=None):
    """The names that `NAME=` sets in `text`, in order. With a `limit`, those
    whose line starts before that many characters, and none longer than it."""
    stop = len(text) if limit is None else min(limit, len(text))
    names, at = [], int(text.startswith("\ufeff"))      # a byte order mark
    word_lines = _word_lines(text)
    # None below a finished value. Below one that can go on, the quote that would
    # end it, or "": a line like the end of a key is then no setting.
    left_open = None
    while at < stop:
        key_line = _KEY_LINE.match(text, at)
        if key_line and left_open is not None and key_line["behind"] in ("", "\\", left_open):
            if key_line["behind"] not in ("", "\\"):
                left_open = None
            at = key_line.end() + 1
            continue
        setting = _SETTING.match(text, at)
        if not setting:
            left_open = "" if key_line else None
            at = _line_end(text, at) + 1
            continue
        start = setting.end()
        value = text[start:_line_end(text, start)]
        if (setting["sign"] == "=" and not setting["quote"] and _NAME.fullmatch(setting["name"])
                and not _ONLY_EQUALS.fullmatch(value) and len(setting["name"]) <= stop):
            names.append(setting["name"])
        end = _here_document_end(value, start, word_lines)
        end, left_open = (end, None) if end else _value_end(text, start)
        at = end + 1
    return names


def _line_end(text, at):
    end = text.find("\n", at)
    return len(text) if end < 0 else end


def _word_lines(text):
    """Where each line that holds one word ends, by its word."""
    ends = {}
    if "<<" in text:
        for line in _ONE_WORD.finditer(text):
            ends.setdefault(line[1], []).append(line.end())
    return ends


def _here_document_end(value, at, word_lines):
    """The end of the here-document that `value`, the line from `at` on, opens."""
    opening = _HERE_DOCUMENT.search(value)
    if not opening or value.startswith("'") or "$(" not in value[:opening.start()]:
        return None
    ends = word_lines.get(opening["word"], [])
    below = bisect_left(ends, at + len(value) + 1)
    return ends[below] if below < len(ends) else None


def _value_end(text, start):
    """The end of the line that the value at `start` ends on, and what it leaves
    open there, as `env_names` keeps it."""
    at = start
    while opening := _OPENING.match(text, at):
        closed = _behind_closing_quote(text, opening)
        if closed is None:
            return _line_end(text, at), ""
        at = _TEXT.match(text, closed).end()
    end = _line_end(text, at)
    if at > start:
        return end, "" if text.startswith("\\", at) else None
    line = text[start:end]
    at = _PLAIN.match(text, start).end()
    stop = text[at:at + 1]
    if stop in ("\\", '"', "'", "`"):
        return end, stop
    if _KEY.fullmatch(line) or ("-----BEGIN" in line and "-----END" not in line):
        return end, ""
    return end, None


def _behind_closing_quote(text, opening):
    """Where the quoted text ends, or None when its quote is never closed."""
    quote, start = opening[1], opening.end()
    closing = _closing_quote(text, start, quote)
    if closing and _opens_the_next_value(text, start, closing, quote):
        closing = None
    if closing and _NOTHING_MORE.match(text, closing[1]):
        return closing[1]
    # In a Windows folder, "C:\dir\", the last backslash escapes nothing.
    first = text.find(quote, start)
    if first >= 0:
        behind = first + len(quote)
        if (_NOTHING_MORE.match(text, behind)
                and not _opens_the_next_value(text, start, (first, behind), quote)):
            return behind
    return closing and closing[1]


def _closing_quote(text, start, quote):
    """(start, end) of the quote that closes the text at `start`, or None."""
    closing = _CLOSING[quote].match(text, start)
    return closing and closing.span(1)


def _opens_the_next_value(text, start, closing, quote):
    """Whether the quote that seems to close the text at `start` belongs to a
    setting further down, or stands in a comment there. If so, the quote before
    `start` was never closed."""
    before = _line_before(text, start, closing)
    if before.startswith("#"):
        return True
    # With text glued to it, the quote is inside the line it stands on. Behind a
    # closing quote, `;` or a bracket ends the value, and a backslash or a quote
    # goes on with it. `ABC==` is the padded end of a key, and no setting.
    if not _NOTHING_MORE.match(text, closing[1]) and text[closing[1]] not in "\\\"' \t;,)}]&|":
        setting = _SETTING.match(before)
        return bool(setting and setting["sign"] == "=" and not before.startswith("=", setting.end()))
    if not _is_name_and_equals(before):
        return False
    # `NAME="` alone is the first line of a value, or it is the last line of the
    # text at `start` with its quote right behind it. A value that starts here
    # has a closing quote of its own below.
    own = _closing_quote(text, closing[1], quote)
    return bool(own and _NOTHING_MORE.match(text, own[1])
                and not _is_name_and_equals(_line_before(text, closing[1], own)))


def _line_before(text, start, quote):
    """What stands before `quote` on its line, or "" on the line of `start`."""
    line = text.rfind("\n", start, quote[0]) + 1
    return text[line:quote[0]].strip() if line else ""


def _is_name_and_equals(before):
    # A colon needs space behind it to match, and `before` ends in none.
    return bool(_SETTING.fullmatch(before.removesuffix("$")))
