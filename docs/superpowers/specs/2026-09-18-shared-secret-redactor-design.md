# Shared secret redactor

Design for `coderay-l1f.1`: a secret hardcoded in ordinary source reaches every
bundle unredacted. Written 2026-09-18.

## Problem

Coderay's credential defense is by file NAME, not by content shape.
`crawl.core.files` skips credential-named paths and suffixes, and
`crawl.core.readable` refuses a symlink whose resolved target is credential-named.
Content-shape redaction exists in exactly one place: `_redact` in
`src/crawl/analyses/architecture/arch_crawl.py`, and it is STRUCTURE-based (YAML
credential-ish keys, k8s `name:`/`value:` pairs, URL userinfo), not SHAPE-based.

So a secret hardcoded inside an ordinary source file is not covered. A
`settings.py`, `config.ts` or `client.go` holding a literal API key has an
ordinary name, passes the skip list, and its whole body goes into a bundle sent
to a third-party LLM. This reaches five seams that send file bodies:

- tour (`SmartCrawl.post` bundles picked files whole; `safe_read`)
- backend (`BuildBundle`, sampled per layer; `safe_read`)
- product-intent (`bundle()`, every kept file whole; `safe_read`)
- interfaces (`read_files`/`_read` in `routes_find.py`; own `open().read()`)
- schema (`_read` in `schema_find.py`; own `open().read()`)

architecture is partly covered by `_redact`; interfaces and schema are not.

This is a coverage gap, not a regression. The name-based skips do what they were
written to do. Nothing has yet looked at the SHAPE of a string inside otherwise
legitimate source.

## Design rule

Precision over recall (ripwire `redact.h:12-15`). A false redaction of real
source is worse than a miss: it silently corrupts the context the model reasons
over. Every shape rule is a tight, high-confidence credential shape. The generic
long-hex/base64 catch-all fires ONLY on a line that also names a credential
field, so a git SHA in prose or a base64 test vector without keyword context
survives.

## Decisions (settled with Mark, 2026-09-18)

1. **Scope**: the five named seams only. The tour preview MANIFEST and
   git-history diff hunks are filed as SIBLING beads, not done here — with one
   exception below (the manifest rides for free).
2. **Marker**: prefix + labeled marker, e.g. `AKIA…[REDACTED:aws-key]`. For
   vendor shapes the kept prefix is the fixed literal anchor (`AKIA`, `ghp_`,
   `sk-ant-`), which is public, not entropy. For the generic keyword-gated rule
   the kept prefix is 0, so no real value bytes leak.
3. **architecture `_redact`**: FOLD its structural logic into the shared core
   module. architecture then delegates to the shared redactor.
4. **Structural scope after folding**: the structural key-name pass runs only
   where architecture already calls it (its config-bucket files: compose, k8s,
   gateway, IaC), as it did before this change. The SHAPE pass runs on all bodies
   at every seam. This keeps precision high: no redacting `password =
get_password()` in a `.py`.

   KNOWN LIMITATION (decided with Mark, 2026-09-18): the structural pass is gated
   by ANALYSIS (architecture only), not by file TYPE. So a `docker-compose.yml`
   read by tour, backend or product-intent gets the SHAPE pass only; a short
   unquoted value like `POSTGRES_PASSWORD: hunter2` in such a file is not caught
   there. This is pre-existing (structural redaction was always architecture-only)
   and is NOT closed by this work. Widening was deferred rather than done here
   because the naive widening (run structural on any `.yml`/`.toml`) is a
   precision trap -- `SECRET_KEY_RE` matches `key` inside `keywords = [...]` in a
   `pyproject.toml`. A safe widening must gate on specific config FILENAMES
   (`docker-compose*`, k8s manifests), which is its own follow-up bead.

5. **Reporting**: one per-run console line with a per-kind breakdown, e.g.
   `Redacted 3 secrets (2 aws-key, 1 github-token) before sending to the LLM.`
6. **Count plumbing**: the tally lives on each analysis's `shared` dict and is
   summed by the runner. `safe_read` takes an optional keyword `tally` (a mutable
   `Counts` on `shared`) and merges into it, so its `-> str` contract and every
   existing `text = safe_read(path)` caller are unchanged.

## Components

### `src/crawl/core/redact.py` (new)

Two pure, deterministic functions and a tally type. Pure functions of the input
bytes: the same bytes redact to the same bytes every run, warm or cold, so the
estimate's determinism guarantees hold with redaction active.

- `redact_secrets(text) -> (str, Counts)` — the SHAPE pass. A declarative rule
  table ported from ripwire `redact.h:95-155`:

  | kind             | shape                                                                   | prefix kept   |
  | ---------------- | ----------------------------------------------------------------------- | ------------- |
  | aws-key          | `AKIA[0-9A-Z]{16}`                                                      | `AKIA`        |
  | private-key      | `-----BEGIN … PRIVATE KEY-----`                                         | `-----BEGIN ` |
  | github-token     | `gh[posur]_[A-Za-z0-9_]{20,}`, `github_pat_[A-Za-z0-9_]{20,}`           | prefix        |
  | slack-token      | `xox[baprs]-[A-Za-z0-9-]{10,}`                                          | `xox?-`       |
  | google-api-key   | `AIza[0-9A-Za-z_\-]{35}`                                                | `AIza`        |
  | anthropic-key    | `sk-ant-[A-Za-z0-9_\-]{20,}`                                            | `sk-ant-`     |
  | openai-key       | `sk-[A-Za-z0-9_\-]{20,}`                                                | `sk-`         |
  | jwt              | `eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}`            | `eyJ`         |
  | secret (generic) | `[A-Za-z0-9+/=_\-]{32,}` gated by a credential keyword on the same line | 0             |

  Table order is match priority: specific vendor shapes before the generic rule,
  and `sk-ant-` before `sk-`. The generic rule's keyword gate
  (`api_key`/`secret`/`token`/`password`/… followed by `:` or `=`) is applied
  per line, matched structurally, not via `std::regex`. Python's `re` is
  deterministic, so a compiled-pattern table is fine here; the structural framing
  is what the port preserves in spirit.

- `redact_config(text) -> (str, Counts)` — the STRUCTURAL pass. architecture's
  current `_redact`/`_redact_document` and their helpers (`_ASSIGN_RE`,
  `SECRET_KEY_RE`, `_SECRET_KIND_RE`, `_ENV_NAME_RE`, `_URL_CRED_RE`, the
  Secret-block tracking) moved here unchanged in behavior. Runs on config files
  only.

- `Counts` — a per-kind tally (`dict[str, int]` or a small dataclass wrapping
  one). `merge(other)` sums in place; `total()`; `describe()` renders the
  `(2 aws-key, 1 github-token)` breakdown. Deterministic key order.

### Wiring

- **`safe_read` (`crawl/core/files.py`)** gains `tally=None` (keyword-only). It
  calls `redact_secrets` on the text it read; if `tally` is passed it merges the
  count in. Covers backend, product-intent, tour bodies, AND the tour manifest
  (nodes.py:196) and tour on-page display (render.py:377) — all for free.
- **interfaces `routes_find.py`** — `_read`/`read_files` call `redact_secrets`
  and the node merges the count onto `shared`.
- **schema `schema_find.py`** — `_read` same.
- **architecture `arch_crawl.py`** — architecture does NOT use `safe_read`. Its
  single redaction seam today is the `_redact(text)` call in `build_bundle`
  (`arch_crawl.py:855`), applied per config-bucket file. That call site stays;
  it becomes `redact_config` first, then `redact_secrets` on the result, so the
  same seam covers both. Structural runs first so it claims the value under a
  credential-named key as one `config` redaction; the shape pass then catches a
  literal secret sitting under an ordinary key (`command: run AKIA...`). Running
  shape first would let both passes hit the same secret and count it twice. The
  old `_redact`/`_redact_document`
  definitions and their helpers move to core. Keeping the call site is what makes
  the byte-identical structural-parity test hold.
- **Runner** — a shared `report_redactions(shared)` helper reads
  `shared["redactions"]` and prints the one console line when the total is
  non-zero. `run_analysis` (runner.py:143) already wraps backend, product-intent,
  interfaces and schema, so it calls the helper after the flow returns. tour runs
  its own path (`run_flow`/`keeping_results`, not `run_analysis`), so tour's
  `run()` calls the same helper directly. Two call sites, one helper.

### Manifest sibling (narrowed)

Because `safe_read` is the choke and the tour manifest uses it, the manifest is
protected here at no extra cost. The sibling bead narrows from "the manifest
leaks" to "confirm manifest redaction and tune if needed."

## Data flow

```bash
file body (str)
  ├─ safe_read(path, tally=shared["redactions"])          [backend, product-intent, tour]
  │     └─ redact_secrets(text) → merge count into tally
  └─ analysis _read(path)                                 [interfaces, schema]
        └─ redact_secrets(text) → node merges count onto shared["redactions"]

config body (str)                                         [architecture]
  └─ build_bundle @ arch_crawl.py:855
        └─ redact_config(text) then redact_secrets(result) → merge onto shared

end of run:
  report_redactions(shared) → print one per-kind line
    ├─ run_analysis (backend, product-intent, interfaces, schema)
    └─ tour.run() directly
```

## Error handling

- Redaction is a pure text transform; it cannot fail on well-formed input. It
  never raises on the target repo's bytes — a body that does not match any rule
  returns unchanged with a zero count.
- A missing `shared["redactions"]` key defaults to a fresh `Counts` (the runner
  tolerates a run that redacted nothing).

## Testing (TDD, precision-first)

The bead's acceptance test is written first and must fail before the redactor
exists.

**Must survive unredacted (precision):**

- `password = get_password()` in a `.py` (identifier, not a literal)
- a 40-char git SHA in prose
- a long hex hash in a comment
- a base64 blob in a comment with no credential keyword on the line
- a test fixture's obviously-fake key below the length threshold (`sk-foo`)

**Must be redacted (recall on high-confidence shapes):**

- `AKIA` + 16, `ghp_`/`github_pat_` tokens, `xox?-` tokens, `AIza` key,
  `sk-ant-`/`sk-` keys, a three-segment JWT, a PEM header
- a ≥32-char blob on a line naming `api_key`/`secret`/`token`/`password`

**Determinism:** same bytes redact to same bytes across two calls.

**Count:** the per-kind tally matches the fixtures; `describe()` renders the
expected breakdown; merge sums across seams.

**Structural parity:** `redact_config` produces byte-identical output to the old
`_redact` on architecture's existing config fixtures.

**Golden fixtures:** regenerate the six card/bespoke golden renders
(`scripts/regen_golden.py`) and the tour golden (`scripts/regen_tour_golden.py`);
review diffs so every change is a redaction, not a regression.

## URL credentials (settled with Mark, 2026-09-18)

`_URL_CRED_RE` catches a login packed into a URL, like
`postgres://user:pass@host`. It moves into `redact_secrets`, the shape pass, so
it runs on every file, not config files only. Reason: a database URL with a
password is often written straight into a source file such as `settings.py`.
That is the exact case this bead is about. The rule is precise (a login inside a
URL is not something that shows up by accident), so running it everywhere adds no
false redactions.

## Out of scope (sibling beads)

- tour preview manifest tuning (protected here for free; sibling confirms/tunes)
- git-history diff hunks (`show_diff`, redacted by path only today)

## Files touched

- `src/crawl/core/redact.py` (new)
- `src/crawl/core/files.py` (`safe_read` gains `tally`)
- `src/crawl/core/__init__.py` (export `redact_secrets`, `redact_config`, `Counts`)
- `src/crawl/analyses/architecture/arch_crawl.py` (delete `_redact`/`_redact_document`, delegate to `redact_config`/`redact_secrets` at the current `build_bundle` call site)
- `src/crawl/analyses/interfaces/routes_find.py`
- `src/crawl/analyses/schema/schema_find.py`
- `src/crawl/core/runner.py` (`report_redactions` helper, called from `run_analysis` and tour's `run()`)
- `tests/test_arch_crawl.py` (retarget `_redact`/`SECRET_KEY_RE`/`REDACTED` imports at the new `crawl.core.redact` home)
- `CLAUDE.md` (the Architecture paragraph names `_redact` in `arch_crawl`; the prose follows the move)
- `tests/test_redact.py` (new), plus golden fixtures regenerated
