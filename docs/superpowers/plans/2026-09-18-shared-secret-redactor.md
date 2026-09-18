# Shared Secret Redactor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Blank out secrets that sit inside ordinary source files before any file body is sent to a third-party LLM.

**Architecture:** One new module, `crawl.core.redact`, holds two pure functions. `redact_secrets` scans any text for credential SHAPES (AWS keys, GitHub tokens, JWTs, a login inside a URL, a keyword-gated generic blob) and runs at every seam. `redact_config` keeps architecture's existing STRUCTURAL redaction (credential-named YAML keys, k8s Secret blocks) and runs on config files only. A per-run tally lives on `shared["redactions"]` and prints once.

**Tech Stack:** Python 3.11+, `re`, pytest. LLM calls are faked at the `call_llm`/`yaml_call` boundary in tests; no network needed.

**Spec:** `docs/superpowers/specs/2026-09-18-shared-secret-redactor-design.md`

## Global Constraints

- Design rule: PRECISION OVER RECALL. A false redaction of real source is worse than a miss. Every shape rule is tight and high-confidence; the generic blob rule fires only when a credential keyword is on the same line.
- Marker form: prefix + `[REDACTED:kind]`. Vendor shapes keep their fixed literal prefix (`AKIA`, `ghp_`, `sk-ant-`). The generic rule keeps prefix length 0.
- Redaction functions are PURE and DETERMINISTIC: same input bytes give same output bytes every call.
- Structural key-name redaction runs on config files ONLY. The shape pass runs everywhere.
- Comments: keep minimal. Do not restate in a comment a reason already in this plan, the spec, or the commit message.
- No British spellings in tracked text (`make spelling` runs in CI). Use "behavior", "defense", "analyze".
- Git policy is conservative: do NOT commit or push unless Mark asks. The commit steps below are written out, but propose them to Mark rather than running them unless he says go.
- Tests run via plain `pytest`, no API key. Full suite: `make test` (1768 passing at branch point).
- Only `tests/test_redact.py` is new (create it). `test_files.py`, `test_routes_find.py`, `test_schema_find.py`, `test_runner.py`, `test_arch_crawl.py`, `test_backend_crawl.py`, `test_product_intent.py` already exist: ADD the new tests to them, do not overwrite.

---

### Task 1: The shape redactor and the tally

**Files:**

- Create: `src/crawl/core/redact.py`
- Test: `tests/test_redact.py`

**Interfaces:**

- Consumes: nothing.
- Produces:
  - `class Counts` with `bump(kind: str)`, `merge(other: Counts)`, `total() -> int`, `describe() -> str` (renders `"2 aws-key, 1 github-token"`, kinds in a fixed order), and `__bool__` (True when total > 0).
  - `redact_secrets(text: str) -> tuple[str, Counts]`

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_redact.py
from crawl.core.redact import redact_secrets, Counts

def test_aws_key_redacted_keeps_prefix():
    text = 'aws_key = "AKIAIOSFODNN7EXAMPLE"'
    out, counts = redact_secrets(text)
    assert "AKIAIOSFODNN7EXAMPLE" not in out
    assert "AKIA[REDACTED:aws-key]" in out
    assert counts.total() == 1

def test_github_token_redacted():
    out, counts = redact_secrets("token=ghp_" + "a" * 30)
    assert "ghp_" + "a" * 30 not in out
    assert "[REDACTED:github-token]" in out

def test_jwt_redacted():
    jwt = "eyJhbGciOi.eyJzdWIiOi.SflKxwRJSM"
    out, counts = redact_secrets(f"Authorization: Bearer {jwt}")
    assert jwt not in out
    assert "[REDACTED:jwt]" in out

def test_url_credential_redacted_keeps_scheme_and_user():
    out, counts = redact_secrets('DB = "postgres://user:s3cr3tpw@host/db"')
    assert "s3cr3tpw" not in out
    assert "postgres://user:" in out
    assert "[REDACTED:url-cred]" in out

def test_generic_blob_redacted_only_with_keyword():
    line = 'api_key = "' + "A1b2C3d4" * 5 + '"'   # 40-char quoted value, keyword present
    out, counts = redact_secrets(line)
    assert "[REDACTED:secret]" in out

def test_git_sha_in_prose_survives():
    # 40-hex, no credential keyword on the line -> must NOT be touched
    text = "See commit " + "a1b2c3d4" * 5 + " for the fix."
    out, counts = redact_secrets(text)
    assert out == text
    assert counts.total() == 0

def test_identifier_not_redacted():
    text = "password = get_password()"
    out, counts = redact_secrets(text)
    assert out == text
    assert counts.total() == 0

def test_long_unquoted_identifier_on_keyword_line_survives():
    text = 'token = os.environ.get("SERVICE_AUTH_TOKEN_VARIABLE_NAME")'
    out, counts = redact_secrets(text)
    assert "[REDACTED:secret]" not in out
    # the quoted env var NAME is not a secret value; only a quoted blob >=32 is

def test_long_function_call_on_keyword_line_survives():
    text = "secret = compute_the_secret_from_derived_key_material()"
    out, counts = redact_secrets(text)
    assert out == text
    assert counts.total() == 0

def test_quoted_blob_on_keyword_line_redacted():
    text = 'secret = "' + "A1b2C3d4" * 5 + '"'
    out, counts = redact_secrets(text)
    assert "[REDACTED:secret]" in out

def test_short_sk_decoy_survives():
    text = "sk-foo = 1"
    out, counts = redact_secrets(text)
    assert out == text

def test_deterministic():
    text = 'k = "AKIAIOSFODNN7EXAMPLE"'
    assert redact_secrets(text)[0] == redact_secrets(text)[0]

def test_pem_header_marked_body_is_accepted_miss():
    # Decision (Mark, 2026-09-18): mark the header, leave the body. .pem files
    # are already skipped by name; a key pasted into source is a known miss.
    text = "-----BEGIN PRIVATE KEY-----\nMIIabc123deadbeef\n-----END PRIVATE KEY-----"
    out, counts = redact_secrets(text)
    assert "[REDACTED:private-key]" in out
    assert "MIIabc123deadbeef" in out

def test_counts_describe_and_merge():
    a = Counts(); a.bump("aws-key"); a.bump("aws-key")
    b = Counts(); b.bump("github-token")
    a.merge(b)
    assert a.total() == 3
    assert a.describe() == "2 aws-key, 1 github-token"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_redact.py -v`
Expected: FAIL, `ModuleNotFoundError: No module named 'crawl.core.redact'`

- [ ] **Step 3: Write the implementation**

```python
# src/crawl/core/redact.py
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
                counts.bump("secret")
                return m.group("q") + "[REDACTED:secret]" + m.group("q")
            line = _BLOB_RE.sub(blob_repl, line)
        out_lines.append(line)
    return "".join(out_lines), counts
```

Note: the generic blob runs after the vendor rules, so a vendor token already
replaced on a keyword line is not re-matched (its shape now contains `[REDACTED`).
Confirm this holds in Step 4; if a keyword line double-marks, gate the blob on
the ORIGINAL line and splice — but verify first, do not add complexity blind.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_redact.py -v`
Expected: PASS (all 10). If `test_generic_blob` or a vendor test double-marks on a keyword line, fix per the Step 3 note, then re-run.

- [ ] **Step 5: Commit**

```bash
git add src/crawl/core/redact.py tests/test_redact.py
git commit -F .git/COMMIT_MSG   # message: "Add shared shape-based secret redactor (coderay-l1f.1)"
```

---

### Task 2: Move architecture's structural redaction into core

**Files:**

- Modify: `src/crawl/core/redact.py` (add `redact_config`)
- Modify: `src/crawl/analyses/architecture/arch_crawl.py:151-339` (remove the moved block)
- Test: `tests/test_redact.py`

**Interfaces:**

- Consumes: `Counts` from Task 1.
- Produces: `redact_config(text: str) -> tuple[str, Counts]` — the structural pass (credential-named keys, k8s Secret blocks). It no longer handles URL creds; those belong to `redact_secrets` now.

- [ ] **Step 1: Write the failing parity test**

```python
def test_redact_config_matches_old_key_name_behavior():
    text = 'DB_PASSWORD: hunter2\nimage: nginx:1.25\n'
    out, counts = redact_config(text)
    assert "hunter2" not in out
    assert "[REDACTED]" in out
    assert "image: nginx:1.25" in out   # non-credential key untouched
    assert counts.total() == 1

def test_redact_config_k8s_secret_block():
    text = (
        "kind: Secret\n"
        "data:\n"
        "  token: c2VjcmV0dmFsdWU=\n"
    )
    out, counts = redact_config(text)
    assert "c2VjcmV0dmFsdWU=" not in out

def test_redact_config_leaves_url_creds_to_shape_pass():
    # redact_config no longer touches URL creds; redact_secrets does.
    text = 'DB: postgres://user:pw@host\n'
    out, _ = redact_config(text)
    assert out == text
```

Add the import at the top of the test file:

```python
from crawl.core.redact import redact_secrets, redact_config, Counts
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_redact.py -k redact_config -v`
Expected: FAIL, `ImportError: cannot import name 'redact_config'`

- [ ] **Step 3: Move the code**

Move these definitions from `arch_crawl.py` (lines 151-339) into `redact.py`, unchanged EXCEPT as noted:
`REDACTED`, `SECRET_KEY_RE`, `_ASSIGN_RE`, `_BARE_KEY_RE`, `_placeholder`, `_nested_is_mapping`, `_BLOCK_SCALAR_RE`, `_SECRET_KIND_RE`, `_SECRET_DATA_RE`, `_ENV_NAME_RE`, `_ENV_VALUE_RE`, `_DOC_BREAK_RE`, `_indent`, `_documents`, `_redact_document`.

Two changes during the move:

1. Delete the local `_URL_CRED_RE` (line 205-206) from the moved block — `redact_secrets` owns it now. In `_redact_document`, replace the final line
   `out.append(_URL_CRED_RE.sub(lambda x: x.group('scheme') + REDACTED, line))`
   with `out.append(line)`.
2. Rename the public entry from `_redact(text) -> str` to `redact_config(text) -> tuple[str, Counts]`. Have `_redact_document` count each redaction into a `Counts` (bump kind `"config"`), and return `("".join(out), counts)`:

```python
def redact_config(text):
    counts = Counts()
    out = []
    for doc in _documents(text.splitlines(keepends=True)):
        out.extend(_redact_document(doc, counts))
    return "".join(out), counts
```

Thread `counts` into `_redact_document` and `counts.bump("config")` at each place it currently appends a redacted line. Add `"config"` to `_KIND_ORDER`.

In `arch_crawl.py`, delete the moved definitions. Leave the `build_bundle` call site (line 855) for Task 5. Add at the top of `arch_crawl.py`:

```python
from crawl.core.redact import redact_config, redact_secrets
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_redact.py -v && uv run pytest tests/test_arch_crawl.py -v`
Expected: `test_redact.py` PASS. `test_arch_crawl.py` will FAIL on imports of `_redact`/`SECRET_KEY_RE` — that retarget is Task 7. Note the failures; do not fix here.

- [ ] **Step 5: Commit**

```bash
git add src/crawl/core/redact.py src/crawl/analyses/architecture/arch_crawl.py
git commit -F .git/COMMIT_MSG   # "Move structural config redaction into crawl.core.redact (coderay-l1f.1)"
```

---

### Task 3: Wire the shape pass into safe_read

**Files:**

- Modify: `src/crawl/core/files.py:274-287` (`safe_read`)
- Modify: `src/crawl/core/__init__.py` (export `redact_secrets`, `redact_config`, `Counts`)
- Test: `tests/test_files.py`

**Interfaces:**

- Consumes: `redact_secrets`, `Counts` from Task 1.
- Produces: `safe_read(path, max_chars=None, *, tally=None) -> str | None` — text is shape-redacted; if `tally` (a `Counts`) is given, redaction counts merge into it. Return contract (`str | None`) is unchanged.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_files.py
from crawl.core import safe_read, Counts

def test_safe_read_redacts_and_counts(tmp_path):
    p = tmp_path / "settings.py"
    p.write_text('KEY = "AKIAIOSFODNN7EXAMPLE"\n')
    tally = Counts()
    text = safe_read(str(p), tally=tally)
    assert "AKIAIOSFODNN7EXAMPLE" not in text
    assert tally.total() == 1

def test_safe_read_clean_file_unchanged(tmp_path):
    p = tmp_path / "app.py"
    p.write_text("def f():\n    return 1\n")
    assert safe_read(str(p)) == "def f():\n    return 1\n"
```

- [ ] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/test_files.py -k safe_read_redacts -v`
Expected: FAIL (`AKIA...` still present, or `tally` TypeError).

- [ ] **Step 3: Implement**

```python
def safe_read(path, max_chars=None, *, tally=None):
    try:
        with open(path, encoding='utf-8') as f:
            text = f.read(max_chars) if max_chars is not None else f.read()
    except (UnicodeDecodeError, OSError):
        return None
    redacted, counts = redact_secrets(text)
    if tally is not None:
        tally.merge(counts)
    return redacted
```

Add `from crawl.core.redact import redact_secrets` inside `files.py` (module top, after existing imports). In `crawl/core/__init__.py` add `redact_secrets`, `redact_config`, `Counts` to the imports and `__all__`.

- [ ] **Step 4: Run to verify it passes**

Run: `uv run pytest tests/test_files.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/crawl/core/files.py src/crawl/core/__init__.py tests/test_files.py
git commit -F .git/COMMIT_MSG   # "Redact secrets in safe_read; export redactor from core (coderay-l1f.1)"
```

---

### Task 3b: Carry the tally from safe_read callers to shared

Task 3 makes `safe_read` redact, but every current caller calls it bare
(`safe_read(path)`), so the count is discarded. These three seams must pass a
`Counts` and surface it, or the run reports zero for them.

**Files:**

- Modify: `src/crawl/analyses/backend/backend_crawl.py:173,193` (`build_bundle` callers of `safe_read`)
- Modify: `src/crawl/analyses/product_intent/nodes.py:48` (`bundle`)
- Modify: `src/crawl/analyses/tour/nodes.py:196,234,285` (`SmartCrawl`)
- Modify: the backend and product-intent nodes' `post` to merge onto `shared`
- Test: `tests/test_backend_crawl.py`, `tests/test_product_intent.py` (add to existing)

**Interfaces:**

- Consumes: `safe_read(..., tally=)`, `Counts`.
- Produces: `bundle()` and backend's `build_bundle()` create a local `Counts`, pass it as `tally=` to every `safe_read`, and return it in their stats dict under `"redactions"`. The node's `post` does `shared["redactions"].merge(stats["redactions"])`. `SmartCrawl` owns `shared` in `post`, so it passes `shared["redactions"]` as `tally=` directly.

- [ ] **Step 1: Write the failing test (product-intent shown; mirror for backend)**

```python
# tests/test_product_intent.py
from crawl.analyses.product_intent.nodes import bundle

def test_bundle_redacts_and_counts(tmp_path):
    (tmp_path / "settings.py").write_text('KEY = "AKIAIOSFODNN7EXAMPLE"\n')
    text, stats = bundle(str(tmp_path))
    assert "AKIAIOSFODNN7EXAMPLE" not in text
    assert stats["redactions"].total() == 1
```

- [ ] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/test_product_intent.py -k redacts -v`
Expected: FAIL (`stats["redactions"]` KeyError, or key present in text).

- [ ] **Step 3: Implement**

In `bundle()`: create `redactions = Counts()` near the top, change
`text = safe_read(path)` to `text = safe_read(path, tally=redactions)`, and add
`"redactions": redactions` to the returned stats dict. Do the same in backend's
`build_bundle` for both `safe_read` calls. In each node's `post`, after the crawl
returns, `shared["redactions"].merge(stats["redactions"])`.

Seed `shared["redactions"] = Counts()` in the `init_shared` of backend and
product-intent, and in tour's shared setup, in THIS task. The seed must exist
before any node's `post` merges onto it, and before `run_state_writer` captures
keys (runner.py:156), so it is never dumped to `run_state.json` (`Counts` is not
JSON-serializable). Import `Counts` from `crawl.core`.

For tour's `SmartCrawl.post`, `shared` is in hand: pass `shared["redactions"]`
as `tally=` to the `safe_read` calls at nodes.py:234 and 285 (the whole-file
body reads). The manifest preview at 196 also passes it, so a secret at the top
of a file is blanked before selection too.

- [ ] **Step 4: Run to verify it passes**

Run: `uv run pytest tests/test_product_intent.py tests/test_backend_crawl.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/crawl/analyses/backend/ src/crawl/analyses/product_intent/ src/crawl/analyses/tour/ tests/
git commit -F .git/COMMIT_MSG   # "Carry redaction tally from safe_read callers to shared (coderay-l1f.1)"
```

---

### Task 4: Wire interfaces and schema read paths

**Files:**

- Modify: `src/crawl/analyses/interfaces/routes_find.py:144-153` (`_read`), and `read_files` at 217
- Modify: `src/crawl/analyses/schema/schema_find.py:95-103` (`_read`)
- Test: `tests/test_routes_find.py`, `tests/test_schema_find.py`

**Interfaces:**

- Consumes: `redact_secrets` from core.
- Produces: interfaces `_read`/`read_files` and schema `_read` return shape-redacted text and take an optional `tally=None` keyword `Counts`, matching `safe_read`. The node passes `shared["redactions"]` as `tally=`, so the count reaches `shared` with no return-shape change.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_routes_find.py
from crawl.analyses.interfaces import routes_find as rf

def test_read_redacts(tmp_path):
    p = tmp_path / "urls.py"
    p.write_text('KEY = "AKIAIOSFODNN7EXAMPLE"\n')
    text = rf._read(str(p), repo=str(tmp_path))
    assert "AKIAIOSFODNN7EXAMPLE" not in text
```

```python
# tests/test_schema_find.py
from crawl.analyses.schema import schema_find as sf

def test_read_redacts(tmp_path):
    p = tmp_path / "models.py"
    p.write_text('SECRET = "ghp_' + "a" * 30 + '"\n')
    text = sf._read(str(p), repo=str(tmp_path))
    assert "ghp_" + "a" * 30 not in text
```

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest tests/test_routes_find.py::test_read_redacts tests/test_schema_find.py::test_read_redacts -v`
Expected: FAIL (token still present).

- [ ] **Step 3: Implement**

Give `routes_find._read`, `read_files`, and `schema_find._read` an optional
`tally=None` keyword. Each redacts and merges into `tally` if given. Import
`from crawl.core import redact_secrets` in each module.

Concrete for `routes_find._read`:

```python
def _read(path, repo=None, tally=None):
    ...
    text = open(path, encoding='utf-8', errors='replace').read()
    redacted, counts = redact_secrets(text)
    if tally is not None:
        tally.merge(counts)
    return redacted
```

`read_files` gains the same `tally=None` keyword and forwards it to `_read`. The
two call sites in `interfaces/nodes.py:224,245` and the schema node's `_read`
call pass `shared["redactions"]` as `tally=`.

Seed `shared["redactions"] = Counts()` in the `init_shared` of interfaces and
schema, in THIS task, for the same reason as Task 3b (the seed must precede the
merges and be present when `run_state_writer` captures keys). Import `Counts`
from `crawl.core`.

- [ ] **Step 4: Run to verify they pass**

Run: `uv run pytest tests/test_routes_find.py tests/test_schema_find.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/crawl/analyses/interfaces/ src/crawl/analyses/schema/ tests/test_routes_find.py tests/test_schema_find.py
git commit -F .git/COMMIT_MSG   # "Redact secrets in interfaces and schema read paths (coderay-l1f.1)"
```

---

### Task 5: Wire architecture's bundle seam

> NOTE (ruling 2026-09-18): the `build_bundle` call-site edit below (structural
> then shape into a local `Counts` returned in stats) was FOLDED INTO Task 2, so
> architecture's shipped code would not sit NameError-broken between tasks. If
> Task 2 already did it, this task's remaining work is only the `init_shared`
> seeding and the node `post` merge; verify the call site rather than redoing it.

> NOTE (ruling 2026-09-18, second): Task 7's `test_arch_crawl.py` repair is
> FOLDED INTO this task — the 29 import retargets (`_redact`/`SECRET_KEY_RE` now
> live in `crawl.core.redact`) and the one stats-shape test that must now expect
> the `"redactions"` key. Task 5 owns architecture and needs that file importable
> to add its own build_bundle redaction tests. After Task 5 the full suite is green.

**Files:**

- Modify: `src/crawl/analyses/architecture/arch_crawl.py` (`build_bundle` call site — verify; done in Task 2), architecture `__init__.py`/nodes (`init_shared` seed + `post` merge)
- Test: `tests/test_arch_crawl.py` (retarget moved-symbol imports to `crawl.core.redact`; fix the stats-shape test; add the two build_bundle redaction tests below)

**Interfaces:**

- Consumes: `redact_secrets`, `redact_config` from core.
- Produces: `build_bundle` applies structural redaction then the shape pass to each config bucket file, and records a `Counts` in stats so Task 6 can report it. Structural runs first so one secret under a credential-named key is counted once, not twice. The node `post` merges `stats["redactions"]` onto the seeded `shared["redactions"]`.

- [ ] **Step 1: Write the failing test**

```python
def test_build_bundle_redacts_shape_secret_in_config(tmp_path):
    # AKIA under an ordinary key: structural misses it, shape must catch it.
    (tmp_path / "docker-compose.yml").write_text(
        "services:\n  api:\n    image: nginx\n    command: run AKIAIOSFODNN7EXAMPLE\n")
    bundle, stats = build_bundle(str(tmp_path))   # match the real signature
    assert "AKIAIOSFODNN7EXAMPLE" not in bundle
    assert stats["redactions"].total() == 1

def test_build_bundle_counts_credential_key_once(tmp_path):
    # A secret under a credential-named key: structural claims it (config),
    # shape must not re-count the already-blanked line.
    (tmp_path / "docker-compose.yml").write_text(
        "services:\n  api:\n    environment:\n      DB_PASSWORD: AKIAIOSFODNN7EXAMPLE\n")
    bundle, stats = build_bundle(str(tmp_path))
    assert "AKIAIOSFODNN7EXAMPLE" not in bundle
    assert stats["redactions"].total() == 1
```

Adjust the call to `build_bundle`'s real signature (read it first).

- [ ] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/test_arch_crawl.py::test_build_bundle_redacts_shape_secret_in_config -v`
Expected: FAIL (`AKIA...` present — old `_redact` was structural only).

- [ ] **Step 3: Implement**

At line 855, replace:

```python
buckets[kind].append((rel, _redact(text)))
```

with:

```python
cleaned, c1 = redact_config(text)
cleaned, c2 = redact_secrets(cleaned)
redactions.merge(c1); redactions.merge(c2)
buckets[kind].append((rel, cleaned))
```

where `redactions` is a `Counts()` created near the top of `build_bundle` and returned in `stats` (add `stats["redactions"] = redactions`). The node's `post` merges `stats["redactions"]` onto `shared["redactions"]`. Structural first, shape second: a secret under a credential-named key is claimed once by structural and the blanked line has no shape left for the second pass to re-count.

Seed `shared["redactions"] = Counts()` in architecture's `init_shared`, in THIS
task, for the same reason as Task 3b. Import `Counts` from `crawl.core`.

- [ ] **Step 4: Run to verify it passes**

Run: `uv run pytest tests/test_arch_crawl.py::test_build_bundle_redacts_shape_secret_in_config -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/crawl/analyses/architecture/arch_crawl.py tests/test_arch_crawl.py
git commit -F .git/COMMIT_MSG   # "Apply shape+structural redaction at architecture bundle seam (coderay-l1f.1)"
```

---

### Task 6: Report the count once per run

**Files:**

- Modify: `src/crawl/core/runner.py` (add `report_redactions`, call in `run_analysis`)
- Modify: `src/crawl/analyses/tour/__init__.py` (call `report_redactions` in `run()`)
- Test: `tests/test_runner.py`

Note: `shared["redactions"]` is already seeded in each analysis's `init_shared`
by Tasks 3b, 4, and 5. This task only adds the reporting helper and its calls.

**Interfaces:**

- Consumes: `shared["redactions"]` (a `Counts`) populated by Tasks 3-5.
- Produces: `report_redactions(shared) -> None` — prints one line when the tally is non-empty.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_runner.py
from crawl.core.runner import report_redactions
from crawl.core.redact import Counts

def test_report_redactions_prints_breakdown(capsys):
    c = Counts(); c.bump("aws-key"); c.bump("aws-key"); c.bump("github-token")
    report_redactions({"redactions": c})
    out = capsys.readouterr().out
    assert "Redacted 3 secrets" in out
    assert "2 aws-key, 1 github-token" in out

def test_report_redactions_silent_when_none(capsys):
    report_redactions({"redactions": Counts()})
    assert capsys.readouterr().out == ""

def test_report_redactions_missing_key_is_safe(capsys):
    report_redactions({})
    assert capsys.readouterr().out == ""
```

- [ ] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/test_runner.py -k report_redactions -v`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement**

```python
# src/crawl/core/runner.py
from crawl.core.redact import Counts   # from .redact, not .core, to avoid an import cycle

def report_redactions(shared):
    counts = shared.get("redactions")
    if not counts:
        return
    print(f"  Redacted {counts.total()} secrets ({counts.describe()}) "
          "before sending to the LLM.")
```

Call `report_redactions(shared)` in `run_analysis` after the flow returns (covers backend, product-intent, interfaces, schema). Call it in tour's `run()` after the crawl/pipeline finishes (tour does not use `run_analysis`).

The `shared["redactions"]` seeding lives in each analysis's `init_shared` (Tasks 3b, 4, 5), so by this task every seam already merges into one seeded object. Nodes MUTATE the seeded object (`.merge(...)`); they do not reassign it.

- [ ] **Step 4: Run to verify it passes**

Run: `uv run pytest tests/test_runner.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/crawl/core/runner.py src/crawl/analyses/ tests/test_runner.py
git commit -F .git/COMMIT_MSG   # "Report redaction count once per run (coderay-l1f.1)"
```

---

### Task 7: Docs, golden fixtures, tour test, final gates

> NOTE (ruling 2026-09-18): `tests/test_arch_crawl.py` retarget was FOLDED INTO
> Task 5 (architecture owns that file). This task no longer touches it beyond
> confirming it is green.

**Files:**

- Modify: `CLAUDE.md` (Architecture paragraph naming `_redact` in `arch_crawl`)
- Modify: golden fixtures under `tests/fixtures/golden/` and `tests/fixtures/golden_tour/`
- Add: one tour end-to-end redaction test (deferred minor from Task 3b review) — a secret in a picked file does not reach `shared["codebase"]`.

**Interfaces:**

- Consumes: the final public names in `crawl.core.redact`.
- Produces: green `make test` and `make spelling`.

- [ ] **Step 1: Confirm test_arch_crawl is green (retarget done in Task 5)**

Run `uv run pytest tests/test_arch_crawl.py -v`. It should already pass (Task 5 retargeted the imports and fixed the stats-shape test). If anything there still fails, fix it here.

- [ ] **Step 2: Run the arch tests**

Run: `uv run pytest tests/test_arch_crawl.py -v`
Expected: PASS after retarget.

- [ ] **Step 3: Update CLAUDE.md prose**

In the Architecture paragraph, the sentence naming `_redact` in `arch_crawl.py` now points at `crawl.core.redact` (`redact_config` for structure, `redact_secrets` for shape, applied at every body seam). State that the shared redactor is applied at all body seams and that structural runs on config files only. Keep the q2r.14 rationale reference.

- [ ] **Step 4: Regenerate golden fixtures**

Run: `uv run python scripts/regen_golden.py && uv run python scripts/regen_tour_golden.py`
Then `git diff tests/fixtures/` and read every change. Each change must be a redaction of a secret-shaped string in a fixture, or nothing. If a fixture shows a NON-secret newly redacted, that is a precision bug — fix the rule, do not accept the fixture.

- [ ] **Step 5: Run the whole suite and spelling**

Run: `make test && make spelling`
Expected: all pass (1768+ tests, no British spellings).

- [ ] **Step 6: Commit**

```bash
git add tests/ CLAUDE.md docs/
git commit -F .git/COMMIT_MSG   # "Retarget tests and docs; regenerate golden fixtures (coderay-l1f.1)"
```

---

## Self-Review

**Spec coverage:**

- Shared redactor in core, applied at every body seam → Tasks 1,3,4,5.
- Precision tuned against false positives (fake key, base64 comment, hex hash, `password = fn()`) → Task 1 tests.
- Redaction visible + per-run count → Tasks 1 (Counts), 6 (report).
- Applies to tour, backend, product-intent (via safe_read, Task 3), interfaces, schema (Task 4), architecture (Task 5).
- architecture's `_redact` folded into shared → Task 2.
- URL creds moved to shape pass → Tasks 1, 2.
- Manifest rides via safe_read → Task 3 (tour uses safe_read).

**Placeholder scan:** no TBDs; every code step has real code. Task 4's return-shape choice ("4-tuple or tally arg") is a bounded implementation choice with both options named, not a placeholder.

**Type consistency:** `Counts` methods (`bump`, `merge`, `total`, `describe`, `__bool__`) used consistently across Tasks 1,6. `redact_secrets`/`redact_config` return `(str, Counts)` everywhere. `safe_read` keeps `str | None`.

**Open risk to watch during execution:** Task 1 Step 3 note about the generic blob re-matching an already-redacted vendor token on a keyword line. Verify empirically in Step 4 before adding any splice logic.

**PEM keys (settled with Mark, 2026-09-18):** accept the gap. The shape pass
marks the `-----BEGIN PRIVATE KEY-----` header; the body below is left in place.
`.pem` files are skipped by name, so this only concerns a key pasted into a
source string, which is rare. Pinned by `test_pem_header_marked_body_is_accepted_miss`.
