import re

# Match priority: specific vendor shapes before the generic blob, sk-ant- before sk-.
_RULES = [
    ("aws-key", re.compile(r"AKIA[0-9A-Z]{16}"), 4),
    ("private-key", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----"), 11),
    ("github-token", re.compile(r"gh[posur]_[A-Za-z0-9_]{20,}"), 4),
    ("github-token", re.compile(r"github_pat_[A-Za-z0-9_]{20,}"), 11),
    ("slack-token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"), 5),
    ("google-api-key", re.compile(r"AIza[0-9A-Za-z_\-]{35}"), 4),
    ("anthropic-key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}"), 7),
    ("openai-key", re.compile(r"sk-[A-Za-z0-9_\-]{20,}"), 3),
    ("jwt", re.compile(r"eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}"), 3),
]

# scheme://user:PASSWORD@host -- password replaced, scheme and user kept.
_URL_CRED_RE = re.compile(
    r"(?P<scheme>[a-zA-Z][\w+.\-]{0,31}://[^\s:/@]{0,255}:)"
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
               "google-api-key", "anthropic-key", "openai-key", "jwt",
               "url-cred", "secret"]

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
        return ", ".join(f"{self._by_kind[k]} {k}"
                         for k in _KIND_ORDER if k in self._by_kind)

    def __bool__(self):
        return self.total() > 0

def _mark(kind, keep, match):
    return match[:keep] + f"[REDACTED:{kind}]"

def redact_secrets(text):
    """Blank credential shapes anywhere in `text`. Returns (redacted, Counts)."""
    counts = Counts()

    def sub_url(m):
        counts.bump("url-cred")
        return m.group("scheme") + "[REDACTED:url-cred]"

    out_lines = []
    for line in text.splitlines(keepends=True):
        for kind, rx, keep in _RULES:
            def repl(m, kind=kind, keep=keep):
                counts.bump(kind)
                return _mark(kind, keep, m.group(0))
            line = rx.sub(repl, line)
        line = _URL_CRED_RE.sub(sub_url, line)
        if _KEYWORD_RE.search(line):
            def blob_repl(m):
                if _IDENTIFIER_RE.fullmatch(m.group("blob")):
                    return m.group(0)
                counts.bump("secret")
                return m.group("q") + "[REDACTED:secret]" + m.group("q")
            line = _BLOB_RE.sub(blob_repl, line)
        out_lines.append(line)
    return "".join(out_lines), counts
