# Contributing

## Setup

```bash
make install       # uv sync --locked
cp .env.example .env
```

Add one API key to `.env`. See `.env.example` for the full list of keys. You need a key only to run the pipeline against a real repo (`crawl tour path/to/repo`). By default the test suite needs no key and no network access. One opt-in test is the exception: see [The live test](#the-live-test).

`make install` builds a virtual environment at `.venv/` inside the checkout and puts the `crawl` command at `.venv/bin/crawl`, which is not on your `PATH`. You can run it in any of these ways:

- `uv run crawl tour path/to/repo` works from anywhere in the checkout, since uv finds `.venv`.
- `.venv/bin/crawl tour path/to/repo` runs the binary directly.
- `source .venv/bin/activate` lets you type plain `crawl ...` for the rest of the shell.
- `make install-global` puts `crawl` on your `PATH` in every shell. It runs `uv tool install --editable .`, which puts a launcher in `uv tool dir --bin` (`~/.local/bin` by default). Editable means it runs the code in this checkout, so edits take effect without reinstalling. `make uninstall` removes it.
- `pip install -e .` installs `crawl` into whatever Python environment is active when you run it, with no need for `make install`.

## Running tests

```bash
make test          # uv run pytest tests/ -q
```

The tests in this default run fake LLM (large language model) calls at the `call_llm`/`yaml_call` boundary. See `tests/conftest.py`. They do not mock code deeper in the call stack, and none of them needs an API key or the network. The live test fakes nothing, so the default run skips it.

Run the suite three times before you call a change done, because two environment variables reach the code paths the estimate and the budgets depend on and a default-only run does not exercise them:

```bash
uv run pytest tests/ -q
CODEBASE_BUDGET=1 uv run pytest tests/ -q
LLM_MAX_OUTPUT_TOKENS=128000 uv run pytest tests/ -q
```

Use `uv run pytest`, not a bare `pytest`. A bare interpreter can resolve the editable `crawl` package to a different checkout. After a change that restores a token of the same length, clear `src/**/__pycache__`: Python invalidates bytecode by mtime and size, and a same-size edit can leave stale bytecode running.

### The live test

`tests/test_smoke.py` runs one real `crawl tour` over `tests/fixtures/toy_repo`. With the commands below, every run contacts the provider and costs money. It is skipped unless `CRAWL_LIVE_TESTS` is exactly `1` and a provider key (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY` or `GEMINI_API_KEY`) is in the environment. CI does not run it.

```bash
CRAWL_LIVE_TESTS=1 LLM_CACHE=0 uv run pytest tests/test_smoke.py -q -rs                   # key already in the shell
CRAWL_LIVE_TESTS=1 LLM_CACHE=0 uv run --env-file .env pytest tests/test_smoke.py -q -rs   # key in .env
```

Set `CRAWL_LIVE_TESTS` on that one command and do not export it. While it is exported beside a key, any run of the suite can make the paid calls. `-rs` prints the reason if the test skips. `crawl` loads `.env` itself but pytest does not, which is why the second command passes the file in.

`LLM_CACHE=0` is there because crawl reuses saved replies, so a run without it can pass without contacting the provider.

### What the suite holds

Some tests pin things a contributor would not expect, and their failures look like regressions:

- Golden render fixtures: `tests/fixtures/golden/<analysis>/` pins the exact HTML and markdown each card-family and bespoke-renderer analysis produces for a fixed input; `tests/fixtures/golden_tour/` does the same for the tour. A deliberate change to a renderer, a theme token or a section definition fails these. Diff the output, confirm the change is the one you meant, then regenerate with `uv run scripts/regen_golden.py <analysis>` or `uv run scripts/regen_tour_golden.py`. Never regenerate to silence a failure you cannot explain.
- Documentation parity: `tests/test_estimate_token_usage.py` asserts that the analysis conventions in `CLAUDE.md` and `AGENTS.md` are word-for-word identical, and that `docs/estimate-token-usage.md` names every analysis and matches the command's real output. Edit one copy and the test tells you about the other.
- Network and integrity: `tests/test_theme.py` fails on any external reference a rendered page would fetch beyond the pinned CDN script tags, and `tests/test_cdn_integrity.py` checks those tags' SRI hashes. A `url()` in CSS or an `<img>` from repo text is caught here.
- Prompt templates: `tests/test_prompts.py` pins which templates carry the `{house_style}` slot and which do not, and `tests/test_call_bounds.py` pins every call count the model decides to the prompt or flag that sets it.

## Development scripts

- `uv run scripts/prompt_anatomy.py <repo>` measures what every prompt in every analysis sends: the fixed template cost, the repository text it carries, and how often it fires. Run it after editing a prompt template and refresh the tables in `docs/prompt-anatomy.md` from it. `--dump <template>` prints one prompt with its slots filled.
- `scripts/capture_estimates.sh <out-dir> <repo>...` records `crawl estimate-token-usage` output for every analysis against every repo you name. Capture before a change, capture after, `diff -r` the two directories. Use it whenever you expect a change to leave the estimate output untouched. It pins `PYTHONHASHSEED` itself, so hash order can never be the reason two captures disagree.
- `make spelling` (or `uv run python scripts/find_british_spellings.py`) reports British spellings in every file git tracks, with the American form for each, and exits non-zero when it finds any. It cuts each line into words before looking them up, splitting on underscores and at camelCase humps, so a constant or a test name is read the same way prose is; two hand sweeps missed everything spelled inside an identifier. A spelling that has to stay goes in the script's `KEEP` table with the reason, keyed by the file it is allowed in, so the same word elsewhere is still reported.

## Making a change

This codebase follows a few conventions. See `CLAUDE.md` for the full list.

- Parse LLM YAML output through `crawl.core.yaml_call`. This function retries with a varied prompt when it gets a bad response. Do not add a new parse-and-retry loop in `src/crawl/analyses/tour/nodes.py`.
- Escape untrusted input before it reaches HTML or Mermaid output. Untrusted input includes the target repo's own files. It also includes anything the LLM echoes back from those files. `src/crawl/analyses/tour/render.py` once had a confirmed stored-XSS (cross-site scripting) bug here. Read `.full-review/02a-security.md` before you change that file's rendering code.
- Enforce a file-content budget (`preview_budget`, `codebase_budget`) by capping how many files the pipeline includes. Do not enforce the budget by raising a per-file floor instead. The per-file-floor approach caused two scalability bugs in the past.
- Add a new output lens by adding one file to `src/crawl/analyses/tour/instructions/`. This step needs no code change and no registration step.

This project has no linter and no formatter configured. Match the style of the surrounding code.

## Pull requests

Keep test output clean. When a test triggers an error on purpose, assert on that error's output. Do not let the error print unchecked. Open your pull request against the `main` branch. CI must pass before a merge.

### What CI checks, and what it does not

`.github/workflows/tests.yml` runs `uv sync --locked` and `uv run pytest tests/ -q` on every push and pull request, once on Python 3.11 and once on 3.13. The two versions are the declared floor in `pyproject.toml` and a recent release, so a 3.12-only feature landing in `src/` is caught before it ships in a wheel whose `Requires-Python` still says 3.11.

Beside it, a `spelling` job runs `scripts/find_british_spellings.py` once, on one interpreter, with no dependencies installed. The suite already fails on a British spelling through `tests/test_find_british_spellings.py`; the job exists so that failure arrives as its own named check rather than one assertion inside a pytest run.

That is all it runs. There is no formatter, no type checker and no coverage gate, the only linting is that spelling check, and it runs the suite under default environment variables only, so the two variants above are yours to run locally. `.github/workflows/release.yml` runs the suite once more on a single interpreter, builds the sdist and wheel, and creates a draft GitHub Release with both attached and no notes when a `v*.*.*` tag is pushed. The owner adds the notes and publishes the draft by hand. A manual run of the workflow for an existing tag makes the draft, or replaces the files in a draft that is already there and keeps its notes. If that release is already published, a manual run replaces the published files. A green check means the suite passed. It does not mean anyone read the diff.

## Tracking work

Issues are managed with the `bd` command (Beads) in a beads workspace outside this repo, so a clone carries none of them. Where that workspace is set up, `bd list --status=open` shows what is open, `bd show <id>` shows one issue with its notes and design field, and `bd human list` shows the issues waiting on a decision from a person. Larger pieces of work are epics with child issues. Claude Code sessions in this repo load the `beads` skill from `.claude/skills/beads/` and use `bd` the same way.

## Working an epic unattended

Claude Code can work every open child of a `bd` epic on its own, one worktree and one pull request per child. That is a tooling workflow rather than a contributing step, so it lives in [docs/epic-loop.md](docs/epic-loop.md).

## What a prompt receives

`docs/prompt-anatomy.md` explains what crawl sends to the LLM: the vocabulary you need (analysis, node, bundle, slot, house style, preview, budget), how a prompt gets built out of a template file and the crawled text, and a measured table per analysis showing the fixed cost of each template, how much repository text it carries, and how many times it is sent in one run. Read it before you edit a prompt template, add an analysis, or change anything that budgets prompt text.

## Full architecture writeup

`README.md` is a short front page for users, and `docs/` holds the detail: [the analyses](docs/analyses.md), [every setting and flag](docs/configuration.md), [what a run writes](docs/output.md) and [what it costs](docs/estimate-token-usage.md). `.full-review/*.md` holds a full code review of the whole codebase. The fixes from that review are already on `main`. Read the review before you make a non-trivial change.
