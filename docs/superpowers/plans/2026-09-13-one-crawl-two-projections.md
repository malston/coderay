# One crawl, two projections (coderay-5fp)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to work this task by task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** `crawl estimate-token-usage <analysis> <repo>` crawls the repository
once, and each analysis hands its own crawl result to its own two readers.
`git-history` reads the history twice today and stops. `tour` reads its files
twice and keeps doing so, for the reason step 4 sets out: the two reads want
different things from the same files.

**Decision:** `coderay-lfd` records why this shape was chosen over memoizing the fetch or widening `Preview` again. Read it before changing the approach.

**Bead:** `coderay-5fp`

**Status:** done. Every step below is ticked. Two things went differently from
the first draft and are recorded where they happened: step 1 covers
`git-history` alone, because step 4 keeps `tour`'s second read on purpose; and
step 7's tests were moved to read the crawl result rather than deleted, since
the properties they pin (a smaller budget assembles less text, an assembled
length is a character count and not a file count) are still worth holding.

Verified by capturing `estimate-token-usage` for all seven analyses against a
clean clone, before and after, with `PYTHONHASHSEED` pinned: identical. The
pin is needed because `git-history`'s summaries vary with the hash seed, which
is a separate pre-existing bug with its own bead.

## The shape

Each analysis grows one function and keeps its two existing ones, now as
projections of it:

```python
def crawl(args)                      # whatever this analysis's crawl produces
def preview(args, crawled=None)      # -> Preview, for the reader
def prompt_plan(args, crawled)       # -> list[Prompt], for the estimate
```

The crawl result is private to its analysis. Nothing outside it reads the
shape, so there is no shared type to negotiate across seven different ones.

`crawled` is optional on `preview` and required on `prompt_plan`. That is
deliberate and it is the whole reason this plan is small: 77 call sites pass
`preview(args)` today and none of them care where the crawl came from, so
churning them buys nothing. `prompt_plan` has 22 call sites and its second
argument changes meaning, from the `Preview` to the crawl result, so those do
have to move.

The CLI is the one caller that benefits, and it says so plainly:

```python
crawled = analysis.crawl(args)
print(format_preview(analysis.NAME, args.repo_path, analysis.preview(args, crawled)))
if not aborted(result):
    plan = analysis.prompt_plan(args, crawled)
```

## What each analysis's crawl returns

Already one or two statements at the top of each `preview`, which is why this
is mechanical rather than a restructuring.

| analysis | the crawl today | returns |
|---|---|---|
| `tour` | `SmartCrawl().prep(shared)` after `init_shared` | the `shared` dict |
| `backend` | `build_bundle(repo, max_chars=budget)` | `(bundle, stats)` |
| `architecture` | `build_bundle(repo, max_chars=budget)` | `(bundle, stats)` |
| `interfaces` | `crawl_routes(repo, max_chars=budget)` | `(routes, found, read)` |
| `schema` | `find_schema(...)` and `find_migrations(...)` | `(schema, mig_names)` |
| `git-history` | `repo_root(...)` then `FetchHistory().exec(...)` | the log record |
| `product-intent` | `bundle(repo, include, exclude, max_chars)` | `(codebase, stats)` |

Two carry a guard that must move with the crawl, not stay behind in `preview`:
`git-history`'s `repo_root` and `tour`'s `SystemExit` on no source files.

## Global constraints

- Every step is test-first. Watch the test fail, and know it failed for the
  reason you expected, before writing the code.
- `uv run pytest`, never a bare `pytest`. A bare interpreter can resolve the
  editable `crawl` package to a different checkout.
- After a step that restores a same-length token, `find src -name __pycache__
  -type d -exec rm -rf {} +`. Python invalidates bytecode by mtime and size.
- Run the suite under a clean environment, `CODEBASE_BUDGET=1`, and
  `LLM_MAX_OUTPUT_TOKENS=128000` before calling any step done.
- No behaviour change is intended anywhere. Every number the command prints
  before this work must be identical after it, and step 10 checks that against
  captured output rather than against memory.

## Tasks

### 1. Prove the duplicate read, so the fix has a witness

`git-history` only. `tour` was in this step in the first draft and does not
belong: step 4 keeps its second read on purpose, so its count cannot drop, and
a test asserting otherwise would fail forever. Measured on this repository
before any change, one `preview` + `prompt_plan` pair:

| analysis | preview | prompt_plan |
|---|---|---|
| `git-history` | 1 `git log`, 2 bulk-change passes | the same three again |
| `tour` | 445 file opens, 800 chars each | 445 file opens, whole files |

- [x] Write a test that counts `gitlog.git_log_commits` and
      `gitlog.bulk_changes` calls across one `crawl` + `preview` +
      `prompt_plan` sequence for `git-history`. Count calls rather than
      wall-clock time, which is not stable in CI.
- [x] Patch the `gitlog` module's attributes, not `crawl.core.files.safe_read`:
      both nodes reach gitlog as `gl.git_log_commits`, while a module doing
      `from ... import safe_read` binds the name at import and never looks at
      the module again, so patching it there catches nothing.
- [x] Watch it fail: today the counts are double.
- [x] Leave it failing. Steps 2 through 8 turn it green, and it is the one
      test that says whether this work achieved anything.

### 2. `crawl(args)` on the five analyses whose preview already has it inline

`backend`, `architecture`, `interfaces`, `schema`, `product-intent`.

For each:

- [x] Add `def crawl(args)` returning exactly what the preview's first
      statements compute.
- [x] `preview(args, crawled=None)` starts `crawled = crawl(args) if crawled
      is None else crawled` and reads from it.
- [x] `prompt_plan(args, crawled)` reads the crawl result instead of the
      `Preview`. `assembled_chars` becomes `len(bundle)` at the source.
- [x] The existing tests for that analysis stay green with no edit. If one
      needs editing, the change was not behaviour-preserving; stop and find
      out why.

### 3. `crawl(args)` on `git-history`

- [x] `crawl(args)` runs `repo_root(args.repo_path)` then
      `FetchHistory().exec(args.repo_path)` and returns the log. The guard
      moves with the crawl, because it is what makes the crawl legitimate.
- [x] `prompt_plan` reads that log rather than re-running the fetch, and
      calls `NameEras().prep` once against it.
- [x] Step 1's read counts for `git-history` drop to one `git log` and one
      bulk-change pass per status.

### 4. `crawl(args)` on `tour`

- [x] `crawl(args)` builds `shared` via `init_shared` and runs
      `SmartCrawl().prep(shared)`, returning `shared`. The `SystemExit` on no
      source files is caught by `preview` as it is today, so the abort note is
      unchanged.
- [x] `prompt_plan` reads `shared["previewed_files"]` rather than
      `preview["included"]`, which is the same list under a different name.
- [x] `estimated_codebase_chars` still reads every previewed file, and that
      read stays. It is not a repeat of the preview's. What it keeps is each
      file's character count and whether the file decodes at all; reading is
      how it learns both, and it discards the text. The preview's
      `safe_read(path, max_chars=800)` calls `f.read(800)`, which stops early,
      so the preview never had a length to hand over.
- [x] Do not swap it for `os.path.getsize`. Measured on 1,250 files from a
      real repository: the byte size differs from the character count for 761
      of them, worst gap 1,054 characters, and a `stat` cannot tell you a file
      fails to decode. PR #115 reports that unreadable count on purpose, so a
      figure resting on two readable files out of forty says so. The read it
      would replace costs 2.4 ms more than the preview's own read over the
      same files.
- [x] Say both of those in a comment where the next reader meets the call.
      The first draft of this plan said the estimator "needs whole files",
      which reads like duplicated work and is the wrong thing to leave behind.

### 5. The CLI crawls once

- [x] `cli.py` calls `analysis.crawl(args)` and passes the result to both
      projections.
- [x] Keep the `redirect_stdout` wrapper around the crawl, since it is the
      crawl that prints progress.
- [x] Step 1's test now passes. If it does not, stop: the remaining read is
      the thing this plan exists to remove.
- [x] `tour`'s `SystemExit` on no source files cannot escape `crawl`, because
      the CLI calls `crawl` before `preview` and the abort note would never be
      printed. `crawl` catches it and records the reason on `shared`;
      `preview` reads the mark.

### 6. `scripts/prompt_anatomy.py` stops reaching behind the contract

- [x] It sets `preview["_log"]` and `preview["_repo_path"]` to smuggle the
      git-history record. Both go: it calls `crawl(args)` like the CLI.
- [x] `_git_history_chars` takes the log as an argument.
- [x] The tables it prints are unchanged. Diff the output against a capture
      taken before the change.

### 7. Retire `assembled_chars`

- [x] Confirm again that nothing but `prompt_plan` read it. `format_preview`
      does not, and `coderay-05w.3` will print `included` and `dropped`, not
      this. If a consumer has appeared since, stop and re-decide.
- [x] Remove the key from `Preview`, from every `preview` that returns it, and
      from the tests in `tests/test_estimate_token_usage.py` that pin it.
- [x] `included` and `dropped` stay. They are display data with a use coming.
- [x] Update the `Preview` docstring, and the convention paragraphs in
      `CLAUDE.md` and `AGENTS.md` that describe the three keys, to describe
      two.

### 8. Move the 22 `prompt_plan` call sites

- [x] Mechanical: the second argument becomes the crawl result.
- [x] `tests/test_prompt_plan.py` holds 18 of them and has a `_args` helper
      already, so most become one line each.

### 9. Documentation

- [x] `docs/prompt-anatomy.md` describes the `Preview` contract and the three
      canonical keys. Update it to two, and to the new three-function shape.
- [x] Its "What consumes these numbers" section names
      `prompt_plan(args, preview)`. Correct the signature.

### 10. Verify nothing moved

- [x] Before starting, capture `estimate-token-usage` output for all seven
      analyses against two real repositories, to a file.
- [x] At the end, capture again and diff. Any difference is a bug in this
      work, not an improvement, unless step 7 removed a line deliberately.
- [x] Full suite under the three environments named in the constraints.
- [x] Step 1's read-count test green.

## What this plan does not do

It does not touch `run()`. A real run crawls inside its flow, through the same
node, and unifying that with these two projections is a larger change with no
user benefit: a run crawls once already.

It does not change any number the command prints. If a figure moves, something
is wrong.
