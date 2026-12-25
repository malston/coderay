import os
import re

# What may stand right before a key. After a letter, a digit, `_` or a `-` inside
# a word its letters are part of a longer word ("xAKIA...", "task-..."), so they
# stay. The letter or digit that ends an escape in source text is no part of a
# word, and nor are one or two `-` with no word before them, right after an escape
# included. After a longer word's `--` the letters stay: a rule that tried again at
# each one would read a long line once for every key start in it.
# A lookbehind has one fixed width, so each case has its own.
# These are the escapes the rules know, not every one that a language has.
_ESCAPES = [
    r"\\[abefnrtv0]",
    r"\\[0-7]{3}",             # git writes a byte of a file name this way
    r"\\x[0-9A-Fa-f]{2}",
    r"\\u[0-9A-Fa-f]{4}",
    r"\\U[0-9A-Fa-f]{8}",
]
_LEFT_BOUNDARY = "(?:" + "|".join([
    r"(?<![A-Za-z0-9_-])",
    r"(?<=-)(?<![A-Za-z0-9_-]-)",
    r"(?<=--)(?<![A-Za-z0-9_-]--)",
    *(f"(?<={escape}{hyphens})" for escape in _ESCAPES for hyphens in ("", "-", "--")),
]) + ")"


def _key(prefix, rest):
    """The rule for a key that starts with `prefix`. Looking for the prefix first
    keeps the cases of the boundary from being tried at every character."""
    return re.compile(f"(?={prefix}){_LEFT_BOUNDARY}{prefix}{rest}")


# Match priority: specific vendor shapes before the generic blob. Order among
# vendor rules otherwise doesn't matter -- their prefixes don't overlap -- unless
# one key runs on into the next, with nothing or one or two `-` between them.
# The BEGIN line of a private key is not here: `redact_lines` blanks it after
# the pass for the key's body, which has to see it.
_RULES = [
    ("aws-key", _key("AKIA", r"[0-9A-Z]{16}"), 4),
    ("github-token", _key("gh[posur]_", r"[A-Za-z0-9_]{20,}"), 4),
    ("github-token", _key("github_pat_", r"[A-Za-z0-9_]{20,}"), 11),
    ("slack-token", _key("xox[baprs]-", r"[A-Za-z0-9-]{10,}"), 5),
    ("google-api-key", _key("AIza", r"[0-9A-Za-z_\-]{35}"), 4),
    ("anthropic-key", _key("sk-ant-", r"(?:api|admin|oat)\d{2}-[A-Za-z0-9_\-]{40,}"), 7),
    ("stripe-key", _key("[sr]k_", r"(?:test|live|prod)_[a-zA-Z0-9]{10,99}"), 3),
    ("openai-key", _key("sk-", r"(?:"
        r"[a-zA-Z0-9]{20}T3BlbkFJ[a-zA-Z0-9]{20}"
        r"|(?:proj|svcacct|admin)-(?:[A-Za-z0-9_\-]{74}|[A-Za-z0-9_\-]{58})"
        r"T3BlbkFJ(?:[A-Za-z0-9_\-]{74}|[A-Za-z0-9_\-]{58}))"), 3),
    ("jwt", _key("eyJ", r"[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}"), 3),
]

# scheme://user:PASSWORD@host -- password replaced, scheme and user kept.
# The user segment allows zero characters: redis://:password@host is the
# standard passwordless-username form. Every run is length-bounded --
# unbounded, this sub scans from each of a long line's positions looking for
# '://', which is quadratic and took a minute on a 200k-char file.
# A JSON writer may put a backslash before each slash, and a string inside a
# string doubles it. Both slashes have the same: `:/\/` starts a regex in code.
# The rules above run first, so where a key stands in place of the scheme, the
# scheme starts with the marker they left.
_URL_CRED_RE = re.compile(
    r"(?P<scheme>(?:[a-zA-Z]|\[REDACTED:[a-z-]{1,20}\])[\w+.\-]{0,31}:(?P<esc>\\{0,4})/(?P=esc)/[^\s:/@]{0,255}:)"
    r"(?P<pw>[^\s@/]{1,255})(?=@)")

# The generic blob: a QUOTED run of >=32 base64/hex chars, redacted only when
# its line also names a credential field. Requiring quotes keeps a long unquoted
# identifier (an env-var name, a function call) intact on a keyword line.
_BLOB_RE = re.compile(r"(?P<q>[\"'])(?P<blob>[A-Za-z0-9+/=_\-]{32,})(?P=q)")
_KEYWORD_RE = re.compile(
    r"(?i)(api[_-]?key|apikey|secret|token|password|passwd|pwd)\s*[:=]")
# SCREAMING_SNAKE_CASE (an env-var NAME, not a secret value): at least two
# underscore-separated uppercase segments. A bare uppercase hex/base32 run
# with no underscore is a plausible secret shape and is not exempted.
_IDENTIFIER_RE = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+$")

_KIND_ORDER = ["aws-key", "private-key", "github-token", "slack-token",
               "google-api-key", "anthropic-key", "stripe-key", "openai-key", "jwt",
               "url-cred", "secret", "config"]

class Counts:
    def __init__(self):
        self._by_kind = {}

    def bump(self, kind):
        self._by_kind[kind] = self._by_kind.get(kind, 0) + 1

    def merge(self, other):
        for kind, n in other._by_kind.items():
            self._by_kind[kind] = self._by_kind.get(kind, 0) + n

    def total(self):
        return sum(self._by_kind.values())

    def describe(self):
        ordered = [k for k in _KIND_ORDER if k in self._by_kind]
        rest = sorted(k for k in self._by_kind if k not in _KIND_ORDER)
        return ", ".join(f"{self._by_kind[k]} {k}" for k in ordered + rest)

    def __bool__(self):
        return self.total() > 0

# The body of a private key, which is blanked in every analysis (Mark's ruling
# of 2026-12-23). Between a BEGIN and an END line that are both there it may be
# laid out in any way (`_blank_between_ends`). With one of them out of view, as
# in a diff, it is lines of base64 and nothing else (`blank_key_bodies`).
_KEY_BEGIN_RE = re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----")
_KEY_END_RE = re.compile(r"-----END (?:[A-Z]+ )*PRIVATE KEY-----")
_KEY_ENDS_RE = re.compile(f"(?P<begin>{_KEY_BEGIN_RE.pattern})|{_KEY_END_RE.pattern}")
# More than the longest key takes, and little enough that two lines of code
# far apart, one naming each end, are not taken for a key's.
_KEY_MAX_BODY = 16 * 1024
# Shorter than any key file's first line and longer than a line of code that
# happens to be all letters, such as `pass` after a test for the BEGIN line.
_KEY_FIRST_LINE = 40
# What an encrypted key has between its BEGIN line and its body.
_KEY_HEADER_RE = re.compile(r"\W*(?:Proc-Type|DEK-Info): ")
# A run of base64, with the escapes JSON may use for its `/` and `+`.
_KEY_ESCAPED = r"\\/|\\u00[0-9A-Fa-f]{2}"
_KEY_CHUNK_RE = re.compile(rf"(?:[A-Za-z0-9+/]|{_KEY_ESCAPED})++={{0,2}}")
# One long enough to be told from the words of the code around it. A line-break
# escape is matched by itself, since its letter would pass for base64.
_KEY_PIECE = 16
_KEY_PIECE_RE = re.compile(rf"\\[nrt]|(?P<piece>(?:[A-Za-z0-9+/]|{_KEY_ESCAPED}){{{_KEY_PIECE},}}+={{0,2}})")
# What source code puts around one: quotes and their prefix, commas, comment
# marks, line-break escapes. A `+` or `/` is base64 unless something else follows.
_KEY_EDGE_RE = re.compile(r"""(?:\\{1,4}[nrt]|\\(?=["'`\s\\]|$)|[^A-Za-z0-9+/\\]"""
                          r"""|[+/]++(?![A-Za-z0-9])|[bru]{1,2}(?=["']))*+""")


def _key_chunks(line, gap, start=0):
    """The spans of base64 in line[start:], and whether there is nothing else
    there but edges. Two spans need a match of `gap` between them."""
    spans = []
    while True:
        edge = _KEY_EDGE_RE.match(line, start)
        chunk = _KEY_CHUNK_RE.match(line, edge.end())
        if not chunk or spans and not re.search(gap, edge[0]):
            return spans, edge.end() == len(line)
        spans.append(chunk.span())
        start = chunk.end()


def is_key_line(line):
    """True for a full line of a private key's body: base64 and nothing else."""
    spans, only_key = _key_chunks(line, r"\\[nrt]")
    return only_key and any(b - a >= _KEY_FIRST_LINE for a, b in spans)


KEY_BLANK = "[REDACTED:private-key]"


def _blank_spans(line, spans):
    out, done = [], 0
    for a, b in spans:
        out += [line[done:a], KEY_BLANK]
        done = b
    return "".join(out) + line[done:]


def _is_key_body(text):
    """True if the text between a BEGIN and an END line is a key's body rather
    than code that names both: at least half of it is long runs of base64, or
    two or more pieces of it are _KEY_FIRST_LINE characters or longer."""
    plain = re.sub(_KEY_ESCAPED, "/", re.sub(r"\\[nrt]", " ", text))
    sizes = [len(run) for run in re.findall(rf"[A-Za-z0-9+/]{{{_KEY_PIECE},}}", plain)]
    return (sum(size >= _KEY_FIRST_LINE for size in sizes) >= 2
            or sum(sizes) >= _KEY_FIRST_LINE and 2 * sum(sizes) >= len("".join(plain.split())))


def _blank_between_ends(text):
    """Blank the body of every key whose BEGIN and END lines are both in
    `text`, each BEGIN line going with the END line right after it. A line of
    base64 goes whatever its length; of a line that holds anything else, as in
    `add("...")`, the long pieces go."""
    out, done, begin = [], 0, None
    for end in _KEY_ENDS_RE.finditer(text):
        if end["begin"]:
            begin = end
            continue
        if begin and end.start() - begin.end() <= _KEY_MAX_BODY:
            body = text[begin.end():end.start()]
            if _is_key_body(body):
                out.append(text[done:begin.end()])
                for line in body.splitlines(keepends=True):
                    spans, only_key = _key_chunks(line, r"\\[nrt]|\s")
                    out.append(_blank_spans(line, spans) if only_key else
                               _KEY_PIECE_RE.sub(lambda m: KEY_BLANK if m["piece"] else m[0], line))
                done = end.start()
        begin = None
    return "".join(out) + text[done:]


def names_a_key(text):
    """True if the BEGIN line of a private key is in `text`."""
    return bool(_KEY_BEGIN_RE.search(text))


def ends_a_key(text):
    """True if the END line of a private key is in `text`."""
    return bool(_KEY_END_RE.search(text))


def blank_key_bodies(text):
    """Blank the body of every private key in `text`, which keeps its line
    breaks. The BEGIN line stays, for `redact_lines` to blank and count.

    With no END line there, a body starts with a line of _KEY_FIRST_LINE
    characters or more and ends with the first one shorter than that line, or
    before anything that is not base64. An END line whose BEGIN line is not in
    `text`, as in a diff that starts inside a key, has its body above it."""
    if "PRIVATE KEY-----" not in text:
        return text
    text = _blank_between_ends(text)
    # A BEGIN line starts a line of its own here: code may stand before it.
    lines = [part for line in text.splitlines(keepends=True)
             for part in re.split(f"(?={_KEY_BEGIN_RE.pattern})", line)]
    size = None     # None outside a key, 0 before its body, then its first line's length
    for i, line in enumerate(lines):
        begin = _KEY_BEGIN_RE.match(line)
        end = _KEY_END_RE.search(line)
        if begin:
            size = 0
        elif size is None:
            if end:
                _blank_key_above(lines, i)
            continue
        spans, only_key = _key_chunks(line, r"\\[nrt]|\s" if begin else r"\\[nrt]",
                                      begin.end() if begin else 0)
        body, over = [], bool(end)
        if begin or only_key:
            for a, b in spans:
                full = b - a >= (size or _KEY_FIRST_LINE)
                if full or size:
                    body.append((a, b))
                if not full:    # the key's last line, or no key: the rest of a BEGIN line may be code
                    over = over or size > 0 or not begin
                    break
                size = size or b - a
            over = over or size > 0 and not (only_key and spans)
        else:
            over = over or size > 0 or not _KEY_HEADER_RE.match(line)
        lines[i] = _blank_spans(line, body)
        if over:
            size = None
    return "".join(lines)


def _blank_key_above(lines, i):
    """Blank the lines of base64 right above lines[i], an END line: the key's
    last line, which may be short, and full ones above it."""
    above = {}
    longest = 0
    for j in range(i - 1, -1, -1):
        spans, only_key = _key_chunks(lines[j], r"\\[nrt]")
        size = max((b - a for a, b in spans), default=0)
        if not (spans and only_key) or above and size < _KEY_FIRST_LINE:
            break
        above[j] = spans
        longest = max(longest, size)
    if longest >= _KEY_FIRST_LINE:
        for j, spans in above.items():
            lines[j] = _blank_spans(lines[j], spans)


def _mark(kind, keep, match):
    return match[:keep] + f"[REDACTED:{kind}]"

def _redact_shapes(line, counts, keyword=False):
    """One line after the rules for the shape of a credential. `keyword` says that
    a line above names a credential field, with every line end up to here gone."""
    def sub_url(m):
        counts.bump("url-cred")
        return m.group("scheme") + "[REDACTED:url-cred]"

    # Read first: a key can take a word such as `_token` at its end with it.
    keyword = keyword or bool(_KEYWORD_RE.search(line))
    for kind, rx, keep in _RULES:
        def repl(m, kind=kind, keep=keep):
            counts.bump(kind)
            return _mark(kind, keep, m.group(0))
        line = rx.sub(repl, line)
    line = _URL_CRED_RE.sub(sub_url, line)
    if keyword:
        def blob_repl(m):
            if _IDENTIFIER_RE.fullmatch(m.group("blob")):
                return m.group(0)
            counts.bump("secret")
            return m.group("q") + "[REDACTED:secret]" + m.group("q")
        line = _BLOB_RE.sub(blob_repl, line)
    return line


# A marker, with the letters of a token left before it, a line-break escape, or
# a run of base64 of any length.
_MARK_OR_CHUNK_RE = re.compile(r"(?:AKIA|AIza|eyJ)?\[REDACTED(?::[a-z-]+)?\]|\\[nrt]"
                               rf"|(?P<chunk>{_KEY_CHUNK_RE.pattern})")
# Every line break `splitlines` knows, at the end of a line.
_LINE_END_RE = re.compile(r"(?:\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029])?\Z")
# The ones that are no line end for git or an editor: what follows is still the
# same line there.
_INNER_END_RE = re.compile(r"[\v\f\x1c-\x1e\x85\u2028\u2029]")


def blank_key_lines(lines):
    """`blank_key_bodies` over a list of lines that keep their line ends,
    returning one item per line. A line that is "" is gone and is not read."""
    if not any("PRIVATE KEY-----" in line for line in lines):
        return lines
    left = [i for i, line in enumerate(lines) if line]
    ends = [_LINE_END_RE.search(lines[i][-2:])[0] for i in left]
    # Joined with one kind of line end, since a lone `\r` and a `\n` that meet
    # where a line is gone would be read as one.
    bare = "\n".join(lines[i].removesuffix(end) for i, end in zip(left, ends))
    out = list(lines)
    for i, end, new in zip(left, ends, blank_key_bodies(bare).split("\n")):
        out[i] = new + end
    return out


def _blank_begin(line):
    return _KEY_BEGIN_RE.subn("-----BEGIN " + KEY_BLANK, line)


def redact_lines(lines, named, counts, blank_keys=blank_key_lines):
    """The text of `lines` with every recognized credential blanked. `named` is
    the same lines after the pass for key names, "" for one that is gone, or
    `lines` where that pass does not apply. `blank_keys` is the pass for private
    keys, which takes a list of lines and returns one item for each.

    The other passes read each line before the one for private keys changes it,
    and a line loses what any of them blanked, so no pass hides a credential from
    another. The shape rules can read `named`, because the pass for key names
    takes a value to the end of its line. The one for private keys reads `lines`
    and `named`, since a BEGIN or END line that goes as part of a value leaves
    others to pair up."""
    passes = [(lines, blank_keys(lines))]
    if named != lines:
        passes.append((named, blank_keys(named)))
    out, begun, keyword = [], 0, False
    for i, (line, name) in enumerate(zip(lines, named)):
        # What went with a value can hold the word for the rest of its line.
        taken = bool(_INNER_END_RE.search(line) and _KEYWORD_RE.search(line))
        if not name:
            keyword = keyword or taken and line[-1] != "\n"
            continue
        keyword = keyword or taken
        found = Counts()
        if name != line:
            found.bump("config")
        name, n = _blank_begin(name)
        begun += n
        new, all_key = _redact_shapes(name, found, keyword), False
        # Where a line end went with a value, or is none for git or an editor, the
        # next line is read as part of this one.
        keyword = name[-1] not in "\r\n" and (keyword or bool(_KEYWORD_RE.search(name)))
        for before, after in ((_blank_begin(was[i])[0], _blank_begin(now[i])[0]) for was, now in passes):
            if after in (before, new):
                continue
            only_key = not re.search("[A-Za-z0-9]", after.replace(KEY_BLANK, ""))
            all_key = all_key or only_key
            if new == before:
                new = after
            elif only_key:
                new = line[:_indent(line)] + KEY_BLANK + _LINE_END_RE.search(line[-2:])[0]
            else:   # both changed it: what the pass for private keys took goes too
                kept = {m["chunk"] for m in _MARK_OR_CHUNK_RE.finditer(after)} | {None}
                new = _MARK_OR_CHUNK_RE.sub(lambda m: m[0] if m["chunk"] in kept else KEY_BLANK, new)
        if not all_key:
            counts.merge(found)
        out.append(new)
    text = "".join(out)
    # A body is counted with its BEGIN line, or by itself where there is none.
    came = "".join(lines)
    if not names_a_key(came) and text.count(KEY_BLANK) > came.count(KEY_BLANK):
        begun = 1
    for _ in range(begun):
        counts.bump("private-key")
    return text


def redact_secrets(text):
    """Blank credential shapes anywhere in `text`. Returns (redacted, Counts)."""
    counts = Counts()
    lines = text.splitlines(keepends=True)
    return redact_lines(lines, lines, counts), counts


REDACTED = '[REDACTED]'

# Key names whose value is a credential often enough that guessing wrong costs
# nothing: the analysis needs to know STRIPE_KEY exists, never what it equals.
SECRET_KEY_RE = re.compile(
    r'(pass|pwd|secret|token|key|cred|auth|private|salt|signature|dsn|'
    r'session|cookie|licen[cs]e|webhook)', re.I)

# key: value / key = value / key=value, keeping the indent and the separator so
# the redacted line still reads as the format it came from. The key length is
# bounded to keep the pattern's cost linear on a long line, and the dash of a
# list item is grouped with the spaces after it for the same reason: in
# `\s*-?\s*` two runs share out a line of spaces in every way there is.
_ASSIGN_RE = re.compile(r'^(?P<head>\s*(?:-\s*)?"?(?P<key>[A-Za-z_][\w.\-]{0,127})"?\s*[:=]\s*)'
                        r'(?P<value>\S.*)$')

# `key:` with nothing after it, which introduces a nested block or sequence.
_BARE_KEY_RE = re.compile(r'^(?P<head>\s*(?:-\s*)?"?(?P<key>[A-Za-z_][\w.\-]{0,127})"?\s*:)\s*$')


def _placeholder(head, value):
    """REDACTED, carrying the closing quote when head swallowed the opening one.

    The head pattern's `"?` eats the quote in `- "DB_PASSWORD=x"`, so the
    value holds the unmatched partner. An odd quote count in head means the
    value's trailing quote is closing it, and dropping it would leave a line
    that no longer parses."""
    for q in ('"', "'"):
        if head.count(q) % 2 and value.endswith(q):
            return REDACTED + q
    return REDACTED


# An entry of a YAML mapping. YAML asks for white space after the colon, and a
# `=` makes no entry, so `c2VjcmV0==` and `alice:c2VjcmV0` are values.
_ENTRY_RE = re.compile(r'^\s*(?:-\s*)?"?[A-Za-z_][\w.\-]{0,127}"?\s*:(?:\s|$)')


# An item of a YAML list, which `-----END` is not: no space after its first `-`.
_ITEM_RE = re.compile(r'^\s*-(?:\s|$)')


def _place(key):
    """Where the line of a key stands: its indent, and whether it is a list item."""
    return _indent(key), bool(_ITEM_RE.match(key))


def _is_below(line, place):
    """True if YAML reads `line` as part of the value of a key above it, which
    stands at `place`: it is deeper, or it is a list item at the same indent."""
    indent, in_item = place
    deeper = _indent(line) - indent
    return deeper > 0 or deeper == 0 and not in_item and bool(_ITEM_RE.match(line))


def _nested_is_mapping(lines, i):
    """True if the block under lines[i] is a mapping rather than the key's value.

    `tokens:` followed by `- ghp_...` holds the secret in its items, whatever
    signs they have in them, but a compose `secrets:` block holds named entries
    (`_ENTRY_RE`) whose own values are read line by line. Only the first line
    below the key decides which."""
    for j in range(i + 1, len(lines)):
        stripped = lines[j].rstrip('\n\r')
        if not stripped.strip():
            continue
        return _is_below(stripped, _place(lines[i])) and bool(_ENTRY_RE.match(stripped))
    return False

# A YAML block or folded scalar: the value is on the following, deeper lines.
# The sign and the digit may come in either order.
_BLOCK_SCALAR_RE = re.compile(r'^[|>][+-]?\d*[+-]?\s*(#.*)?$')


def _runs_on(lines, i, value):
    """True if what stands below lines[i], a key with this value, is more of the
    value and not entries with names of their own."""
    return bool(_BLOCK_SCALAR_RE.match(value)) or not _nested_is_mapping(lines, i)


# A reference with no value of its own, optionally quoted. `password: ${DB_PASSWORD}`
# names where the value comes from; blanking it loses the wiring and hides no
# secret. These are the only forms that stay. Any other text in or beside a
# reference can be a secret, as in `${DB_PASSWORD:-value}` or
# `{{ .Values.p | default "value" }}`, so it is blanked like a plain value. So is
# a bare word (`key: password`, a k8s secretKeyRef key NAME): nothing tells it
# from a literal.
_REFERENCE_VALUE_RE = re.compile(r"""
    ^\s*["']? (?:
        \$[A-Z_][A-Z0-9_]*                                  # $VAR, in capitals: `$ecret` can be a password
      | \$\(\w+\)                                           # $(VAR)
      | \$\{ (?:env:)?[\w.]+                                # ${VAR}, ${var.name}, ${env:VAR}
            (?: :?-(?:\$[A-Z_][A-Z0-9_]*)?                  # ... ${VAR:-}, ${VAR:-$OTHER}
              | :?\?[^}]* )? \}                             # ... ${VAR:?message}
      | \{\{ (?: \b[A-Za-z_]\w* | [\s.$|(),-] )* \}\}       # {{ .Values.name | quote }}
    ) ["']?\s*$""", re.X)

# A Secret's keys are arbitrary, so nothing about the key name marks the value.
# The document is scanned for `kind: Secret` before any line is redacted,
# because YAML does not order mapping keys and a serializer that sorts them
# emits data: before kind:.
_SECRET_KIND_RE = re.compile(r'^\s*kind:\s*["\']?Secret\b', re.I)
_SECRET_DATA_RE = re.compile(r'^\s*(data|stringData):(?:\s+#.*)?\s*$')

# Kubernetes writes a container env var as two sibling lines:
#     - name: API_TOKEN
#       value: sk-live-...
# The sensitive word is on the `name` line, so matching key names line by line
# never sees it and `value` matches nothing (coderay-q2r.30).
_ENV_NAME_RE = re.compile(r'^\s*(?:-\s*)?name:\s*["\']?(?P<name>[A-Za-z_][\w.\-]*)["\']?\s*$')
_ENV_VALUE_RE = re.compile(r'^(?P<head>\s*(?:-\s*)?value:\s*)(?P<value>\S.*)$')
_DOC_BREAK_RE = re.compile(r'^(---|\.\.\.)\s*$')


def _indent(line):
    return len(line) - len(line.lstrip())


def _documents(lines):
    """Split on YAML document breaks, yielding each break as its own chunk."""
    current = []
    for line in lines:
        if _DOC_BREAK_RE.match(line.rstrip('\n\r')):
            if current:
                yield current
            yield [line]
            current = []
        else:
            current.append(line)
    if current:
        yield current


def _redact_document(lines, counts, partial=False):
    # Whole-document scan first: `kind: Secret` may appear after `data:`.
    in_secret_doc = any(_SECRET_KIND_RE.match(l.rstrip('\n\r')) for l in lines)
    if partial and not in_secret_doc and not any(l.startswith('kind:') for l in lines):
        in_secret_doc = any(_SECRET_DATA_RE.match(l) and not _indent(l) for l in lines)
    out = []
    data_indent = None      # indent of a Secret's `data:` key while inside it
    redacted_key = None     # place of a redacted key whose value may run on below
    # A k8s `name: SECRET_ISH` awaiting its `value:`. In a window, the first
    # `value:` may have its name just above, so it counts as one with such a name.
    env_secret = -1 if partial else None

    for i, line in enumerate(lines):
        stripped = line.rstrip('\n\r')
        eol = line[len(stripped):]
        if not stripped.strip():
            out.append(line)
            continue
        indent = _indent(stripped)

        # A k8s env entry names the variable on one line and gives its value on
        # the next, so the decision has to carry across the pair.
        env_name = _ENV_NAME_RE.match(stripped)
        names_secret = bool(env_name and SECRET_KEY_RE.search(env_name.group('name')))

        # Lines below a key we already redacted ARE that key's value. A comment
        # does not end it. A name among them still marks a `value:` after them, and
        # takes nothing from a name above them.
        if redacted_key is not None:
            if _is_below(stripped, redacted_key):
                if names_secret:
                    env_secret = indent if env_secret is None else min(env_secret, indent)
                out.append("")
                continue
            if not stripped.lstrip().startswith('#'):
                redacted_key = None

        # Leaving the Secret's data: block, so stop redacting everything.
        if data_indent is not None and indent <= data_indent:
            data_indent = None

        if in_secret_doc and data_indent is None and _SECRET_DATA_RE.match(stripped):
            data_indent = indent
            out.append(line)
            continue

        under_secret_data = data_indent is not None

        if env_name:
            env_secret = indent if names_secret else None
            out.append(line)
            continue
        env_value = _ENV_VALUE_RE.match(stripped)
        if env_value and env_secret is not None and indent >= env_secret:
            env_secret = None
            if not under_secret_data and _REFERENCE_VALUE_RE.match(env_value.group('value')):
                out.append(line)          # `value: ${FOO}` -- a reference, not a secret
                continue
            if _runs_on(lines, i, env_value.group('value')):
                redacted_key = _place(stripped)
            counts.bump("config")
            out.append(env_value.group('head')
                       + _placeholder(env_value.group('head'), env_value.group('value')) + eol)
            continue
        if env_value or (env_secret is not None and indent <= env_secret):
            env_secret = None

        m = _ASSIGN_RE.match(stripped)
        if m and (under_secret_data or SECRET_KEY_RE.search(m.group('key'))):
            # A reference value under an ordinary credential key is wiring, not a
            # secret. Inside a Secret's data: block every value is the secret, so
            # the exemption does not apply there.
            if not under_secret_data and _REFERENCE_VALUE_RE.match(m.group('value')):
                out.append(line)
                continue
            if _runs_on(lines, i, m.group('value')):
                redacted_key = _place(stripped)
            counts.bump("config")
            out.append(m.group('head') + _placeholder(m.group('head'), m.group('value')) + eol)
            continue

        bare = _BARE_KEY_RE.match(stripped)
        if bare and (under_secret_data or SECRET_KEY_RE.search(bare.group('key'))):
            if not under_secret_data and _nested_is_mapping(lines, i):
                out.append(line)          # compose `secrets:` -- the names are topology
            else:
                redacted_key = _place(stripped)   # `tokens:` with the secrets nested below
                counts.bump("config")
                out.append(bare.group('head') + ' ' + REDACTED + eol)
            continue

        out.append(line)
    return out


def redact_config_lines(lines, partial=False):
    """`redact_config` over a list of lines that keep their line ends, returning
    one item per line: "" for a line that goes because it is part of the value
    of a key above it. For a caller that has to line the result up with
    something, as git-history does with a diff's markers.

    `partial` says the lines are a window onto a file, as a diff hunk is. A
    top-level `data:` or `stringData:` with no top-level `kind:` in view is then
    taken for a Secret's, and a `value:` with no `name:` above it in view for a
    credential's. That blanks a ConfigMap's values and an ordinary variable's
    too when the line that would tell is out of view."""
    counts = Counts()
    out = []
    for doc in _documents(lines):
        out.extend(_redact_document(doc, counts, partial))
    return out, counts


def redact_config(text):
    """Strip credential values out of a config file, keeping its shape.

    The bundle is sent to a third-party LLM API, so a password in a compose
    `environment:` block or a committed `.tfvars` would leave the machine. What
    the analysis needs from these files is the topology -- services, images,
    ports, resources, and the NAMES of the things they are wired to -- never a
    value. Names, structure and indentation survive; values under a key that
    reads like a credential, and every value in a Kubernetes Secret, do not.

    URL credentials (`scheme://user:PASSWORD@host`) are not this pass's job;
    `redact_secrets` handles those.

    The redaction seam is coderay's, not the port source's (coderay-q2r.14):
    a Counts to tally what was stripped, an unbounded read of the config file,
    the vendor-shape and URL-credential checks beside this pass (config values
    that aren't behind a credential-looking key still need them:
    `redact_config_and_secrets`), one Counts for them all, truncating to the
    manifest's char budget only after redaction, and a "redactions" stats key
    reporting the total.

    ponytail: key-name patterns plus Secret-block tracking, not a secret
    scanner. The shape rules run on what this leaves of each line, so a
    vendor-shaped credential (AKIA, ghp_, a URL password, a Stripe key) under
    any key name still gets caught; a credential with none of those shapes,
    under a key name this module's patterns don't recognize, still gets
    through. Reach for detect-secrets or gitleaks if that matters. A redacted
    line keeps its quoting but not its structure: the value match runs to end
    of line, so an inline map or a trailing comment goes with it.
    """
    out, counts = redact_config_lines(text.splitlines(keepends=True))
    return "".join(out), counts


# Config files whose credential-named values the structural pass should strip.
# The seam readers apply the structural pass to these before the shape pass, so
# a plain `POSTGRES_PASSWORD: hunter2` in a compose or k8s file is caught in any
# analysis. Gated on FILENAME/PATH, never extension: `redact_config`'s
# SECRET_KEY_RE matches `key` inside `keywords = [...]` in a pyproject.toml, so
# dependency manifests must NOT be treated as config here. A next.config.* file
# is gateway config here (architecture's bucket set), so a JS gateway file does
# get the YAML-key structural pass; its credential-named string values are the
# target. architecture uses its own broader `_classify` for its bundle buckets;
# this predicate is the seams' narrower, precision-first view.
_GATEWAY_NAMES = frozenset({
    'kong.yml', 'kong.yaml', 'nginx.conf', 'vercel.json', 'netlify.toml',
    'next.config.js', 'next.config.mjs', 'next.config.ts', 'fly.toml',
    'render.yaml', 'railway.json', 'Procfile',
})
_K8S_DIRS = ('/k8s/', '/kubernetes/', '/manifests/', '/deploy/', '/charts/', '/helm/')


def is_structural_config(path):
    """True if `path` names a config file whose credential-named values the
    structural pass should strip.

    `path` must be repo-relative for the k8s check to be safe: `redact_for_path`
    makes it so. Compose, k8s / helm manifests, Terraform, and gateway/platform
    config. A helm `/templates/` file is excluded: it holds `{{ .Values.x }}`
    references, not literal secrets, and structural redaction would blank the
    reference. A chart's own `values.yaml` is included -- it can hold real values.
    """
    raw = str(path)
    p = '/' + raw.replace(os.sep, '/').lstrip('/')
    base = os.path.basename(p)
    low = base.lower()
    if low.startswith('docker-compose') or low in ('compose.yaml', 'compose.yml'):
        return True
    # .tfvars is credential-skipped by name before any read, so only .tf reaches
    # here. HCL nests the credential name in the block header, not the
    # assignment, so structural redaction catches little in a .tf -- kept for
    # parity with architecture's own IaC bucket, not as a strong guard.
    if low.endswith('.tf'):
        return True
    if base in _GATEWAY_NAMES:
        return True
    # The k8s check reads path SEGMENTS, so it must run on a repo-relative path.
    # An absolute path can carry the checkout prefix (~/deploy/repo/...), which
    # would turn every .yaml in the repo into a false k8s match -- including
    # .github/workflows/*.yml. Skip it unless the path is relative.
    if (not os.path.isabs(raw) and low.endswith(('.yaml', '.yml'))
            and '/templates/' not in p and any(seg in p for seg in _K8S_DIRS)):
        return True
    return False


def redact_config_and_secrets(text):
    """Run the structural pass, the shape pass and the one for private keys over
    `text` (`redact_lines`). The one pipeline for a config file's body. A value
    under a credential-named key is claimed once, by the structural pass, and
    the shape pass catches a vendor-shaped literal under an ordinary key."""
    counts = Counts()
    lines = text.splitlines(keepends=True)
    return redact_lines(lines, redact_config_lines(lines)[0], counts), counts


def redact_for_path(path, text, repo=None):
    """Redact `text` for a file read from `path`. A config file gets the
    structural pass then the shape pass; any other file gets the shape pass
    alone. The seam readers call this so redaction is bound to the read.

    `repo`, when given, resolves `path` to a repo-relative path first, so the
    k8s path check sees the file's place in the repo rather than the absolute
    checkout prefix. Without it a config file under a k8s-named directory is
    still caught only when `path` is already relative."""
    rel = os.path.relpath(path, repo) if repo is not None else path
    if is_structural_config(rel):
        return redact_config_and_secrets(text)
    return redact_secrets(text)
