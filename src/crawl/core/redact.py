import os
import re

# Match priority: specific vendor shapes before the generic blob. Order among
# vendor rules otherwise doesn't matter -- their prefixes don't overlap.
# A left boundary lookbehind on every prefix-anchored rule: a real secret is
# preceded by a quote, `=`, `:`, whitespace or start-of-string, all of which
# pass the lookbehind, while an identifier char right before the prefix
# blocks it -- otherwise "xAKIA..." or "fooghp_..." would match mid-identifier.
_LEFT_BOUNDARY = r"(?<![A-Za-z0-9_-])"

_RULES = [
    ("aws-key", re.compile(_LEFT_BOUNDARY + r"AKIA[0-9A-Z]{16}"), 4),
    ("private-key", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----"), 11),
    ("github-token", re.compile(_LEFT_BOUNDARY + r"gh[posur]_[A-Za-z0-9_]{20,}"), 4),
    ("github-token", re.compile(_LEFT_BOUNDARY + r"github_pat_[A-Za-z0-9_]{20,}"), 11),
    ("slack-token", re.compile(_LEFT_BOUNDARY + r"xox[baprs]-[A-Za-z0-9-]{10,}"), 5),
    ("google-api-key", re.compile(_LEFT_BOUNDARY + r"AIza[0-9A-Za-z_\-]{35}"), 4),
    ("anthropic-key", re.compile(_LEFT_BOUNDARY
        + r"sk-ant-(?:api|admin|oat)\d{2}-[A-Za-z0-9_\-]{40,}"), 7),
    ("stripe-key", re.compile(_LEFT_BOUNDARY
        + r"(?:sk|rk)_(?:test|live|prod)_[a-zA-Z0-9]{10,99}"), 3),
    ("openai-key", re.compile(_LEFT_BOUNDARY + r"sk-(?:"
        r"[a-zA-Z0-9]{20}T3BlbkFJ[a-zA-Z0-9]{20}"
        r"|(?:proj|svcacct|admin)-(?:[A-Za-z0-9_\-]{74}|[A-Za-z0-9_\-]{58})"
        r"T3BlbkFJ(?:[A-Za-z0-9_\-]{74}|[A-Za-z0-9_\-]{58}))"), 3),
    ("jwt", re.compile(_LEFT_BOUNDARY + r"eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}"), 3),
]

# scheme://user:PASSWORD@host -- password replaced, scheme and user kept.
# The user segment allows zero characters: redis://:password@host is the
# standard passwordless-username form. Every run is length-bounded --
# unbounded, this sub scans from each of a long line's positions looking for
# '://', which is quadratic and took a minute on a 200k-char file.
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


REDACTED = '[REDACTED]'

# Key names whose value is a credential often enough that guessing wrong costs
# nothing: the analysis needs to know STRIPE_KEY exists, never what it equals.
SECRET_KEY_RE = re.compile(
    r'(pass|pwd|secret|token|key|cred|auth|private|salt|signature|dsn|'
    r'session|cookie|licen[cs]e|webhook)', re.I)

# key: value / key = value / key=value, keeping the indent and the separator so
# the redacted line still reads as the format it came from. The key length is
# bounded to keep the pattern's cost linear on a long line.
_ASSIGN_RE = re.compile(r'^(?P<head>\s*-?\s*"?(?P<key>[A-Za-z_][\w.\-]{0,127})"?\s*[:=]\s*)'
                        r'(?P<value>\S.*)$')

# `key:` with nothing after it, which introduces a nested block or sequence.
_BARE_KEY_RE = re.compile(r'^(?P<head>\s*-?\s*"?(?P<key>[A-Za-z_][\w.\-]{0,127})"?\s*:)\s*$')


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


def _nested_is_mapping(lines, i, indent):
    """True if the block under lines[i] is a mapping rather than the key's value.

    `tokens:` followed by `- ghp_...` holds the secret in its items, but a
    compose `secrets:` block holds named entries whose own values are read
    line by line. Only the first deeper line decides which."""
    for line in lines[i + 1:]:
        stripped = line.rstrip('\n\r')
        if not stripped.strip():
            continue
        if _indent(stripped) <= indent:
            return False
        return bool(_ASSIGN_RE.match(stripped) or _BARE_KEY_RE.match(stripped))
    return False

# A YAML block or folded scalar: the value is on the following, deeper lines.
_BLOCK_SCALAR_RE = re.compile(r'^[|>][+-]?\d*\s*(#.*)?$')

# An interpolation/reference value, not a literal secret: `${VAR}`, `$VAR`,
# `$(VAR)` or `{{ ... }}`, optionally quoted, optionally trailed by a comment.
# `password: ${DB_PASSWORD}` names where the value comes from; blanking it loses
# the wiring and hides no secret (a real secret is never written as `${...}`).
# A bare word (`key: password`, a k8s secretKeyRef key NAME) is NOT matched
# here: it is ambiguous with a literal value, so it stays redacted.
_REFERENCE_VALUE_RE = re.compile(
    r'^\s*["\']?(?:\$\{[^}]*\}|\$\([^)]*\)|\$[A-Za-z_]\w*|\{\{.*?\}\})["\']?\s*(?:#.*)?$')

# A Secret's keys are arbitrary, so nothing about the key name marks the value.
# The document is scanned for `kind: Secret` before any line is redacted,
# because YAML does not order mapping keys and a serializer that sorts them
# emits data: before kind:.
_SECRET_KIND_RE = re.compile(r'^\s*kind:\s*["\']?Secret\b', re.I)
_SECRET_DATA_RE = re.compile(r'^\s*(data|stringData):\s*$')

# Kubernetes writes a container env var as two sibling lines:
#     - name: API_TOKEN
#       value: sk-live-...
# The sensitive word is on the `name` line, so matching key names line by line
# never sees it and `value` matches nothing (coderay-q2r.30).
_ENV_NAME_RE = re.compile(r'^\s*-?\s*name:\s*["\']?(?P<name>[A-Za-z_][\w.\-]*)["\']?\s*$')
_ENV_VALUE_RE = re.compile(r'^(?P<head>\s*-?\s*value:\s*)(?P<value>\S.*)$')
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


def _redact_document(lines, counts):
    # Whole-document scan first: `kind: Secret` may appear after `data:`.
    in_secret_doc = any(_SECRET_KIND_RE.match(l.rstrip('\n\r')) for l in lines)
    out = []
    data_indent = None      # indent of a Secret's `data:` key while inside it
    swallow_indent = None   # indent of a redacted key whose value runs on below
    env_secret = None       # a k8s `name: SECRET_ISH` awaiting its `value:`

    for i, line in enumerate(lines):
        stripped = line.rstrip('\n\r')
        eol = line[len(stripped):]
        if not stripped.strip():
            out.append(line)
            continue
        indent = _indent(stripped)

        # Lines deeper than a key we already redacted ARE that key's value.
        if swallow_indent is not None:
            if indent > swallow_indent:
                continue
            swallow_indent = None

        # Leaving the Secret's data: block, so stop redacting everything.
        if data_indent is not None and indent <= data_indent:
            data_indent = None

        if in_secret_doc and data_indent is None and _SECRET_DATA_RE.match(stripped):
            data_indent = indent
            out.append(line)
            continue

        under_secret_data = data_indent is not None

        # A k8s env entry names the variable on one line and gives its value on
        # the next, so the decision has to carry across the pair.
        env_name = _ENV_NAME_RE.match(stripped)
        if env_name:
            env_secret = indent if SECRET_KEY_RE.search(env_name.group('name')) else None
            out.append(line)
            continue
        env_value = _ENV_VALUE_RE.match(stripped)
        if env_value and env_secret is not None and indent >= env_secret:
            env_secret = None
            if not under_secret_data and _REFERENCE_VALUE_RE.match(env_value.group('value')):
                out.append(line)          # `value: ${FOO}` -- a reference, not a secret
                continue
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
            if _BLOCK_SCALAR_RE.match(m.group('value')):
                swallow_indent = indent   # `key: |` -- the secret is below
            counts.bump("config")
            out.append(m.group('head') + _placeholder(m.group('head'), m.group('value')) + eol)
            continue

        bare = _BARE_KEY_RE.match(stripped)
        if bare and (under_secret_data or SECRET_KEY_RE.search(bare.group('key'))):
            if not under_secret_data and _nested_is_mapping(lines, i, indent):
                out.append(line)          # compose `secrets:` -- the names are topology
            else:
                swallow_indent = indent   # `tokens:` with the secrets nested below
                counts.bump("config")
                out.append(bare.group('head') + ' ' + REDACTED + eol)
            continue

        out.append(line)
    return out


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
    a redact_config call followed by a redact_secrets call (config values that
    aren't behind a credential-looking key still need the vendor-shape and
    URL-credential checks), merging both calls' Counts, truncating to the
    manifest's char budget only after redaction, and a "redactions" stats key
    reporting the total.

    ponytail: key-name patterns plus Secret-block tracking, not a secret
    scanner. redact_secrets runs right after this on the same text, so a
    vendor-shaped credential (AKIA, ghp_, a URL password, a Stripe key) under
    any key name still gets caught; a credential with none of those shapes,
    under a key name this module's patterns don't recognize, still gets
    through. Reach for detect-secrets or gitleaks if that matters. A redacted
    line keeps its quoting but not its structure: the value match runs to end
    of line, so an inline map or a trailing comment goes with it.
    """
    counts = Counts()
    out = []
    for doc in _documents(text.splitlines(keepends=True)):
        out.extend(_redact_document(doc, counts))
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
    """Run the structural pass then the shape pass over `text`, merging both
    counts. The one pipeline for a config file's body: structural first so a
    value under a credential-named key is claimed once, and the shape pass then
    catches a vendor-shaped literal sitting under an ordinary key."""
    cleaned, counts = redact_config(text)
    cleaned, shape_counts = redact_secrets(cleaned)
    counts.merge(shape_counts)
    return cleaned, counts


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
