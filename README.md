# Crawl

Crawl runs analyses on a codebase and generates written overviews: multi-chapter tours with diagrams and cross-references, request-flow summaries across server-side layers, a map of the services a system runs and rents, a guide to a product's API surface, a tour of the data model and the migrations that shaped it, or the product's story read out of its git log. Point it at a repo and get HTML/Markdown pages explaining how the code works.

## What this ships

Seven analyses, each a [PocketFlow](https://github.com/The-Pocket/PocketFlow) pipeline that reads one part of a repository and writes a report about it:

| Command                | What you get                                                                         |
| ---------------------- | ------------------------------------------------------------------------------------ |
| `crawl tour`           | A multi-chapter tour of one codebase's abstractions, in one of four styles           |
| `crawl backend`        | One request followed through the six layers of a server-side backend                 |
| `crawl architecture`   | The system map: what a repository runs, what it rents, and the wires between them    |
| `crawl interfaces`     | The API surface grouped by feature, with one endpoint drawn message by message       |
| `crawl schema`         | The database schema read as a map of the business, and the migrations that shaped it |
| `crawl git-history`    | The product's story read out of the commit log, eras and killed features included    |
| `crawl product-intent` | The problem the product solves, for whom, and against what, read from the source     |
| `crawl rules`          | The business rules in the code as Given/When/Then cards, each cited to its lines     |

[docs/analyses.md](docs/analyses.md) describes each one: what it reads, what it renders, what it expects to find, and its known limitations. It also says what leaves your machine on a live run.

## Quickstart

Requires Python 3.11 or newer.

```bash
pip install -e .            # or: pip install -e ".[openai,gemini]" for those providers
cp .env.example .env        # fill in the one key you need, see .env.example for all options

crawl tour path/to/repo     # multi-chapter codebase tour
# OR
crawl backend path/to/repo  # server-side backend flow analysis
# OR
crawl architecture path/to/repo  # multi-service architecture map
# OR
crawl interfaces path/to/repo  # API surface and endpoint sequence
# OR
crawl schema path/to/repo     # data model and migration history
# OR
crawl git-history path/to/repo  # the product story in the commit log
# OR
crawl product-intent path/to/repo  # the product story in the source
# OR
crawl rules path/to/repo  # the business rules, each cited to the lines it rests on

crawl estimate-token-usage tour path/to/repo  # what a run would read, before paying for one
```

You can point an analysis at a subdirectory of a larger repository. It then reads only that directory, and both the estimate and the run print a note naming the Python, JavaScript, TypeScript and Go imports there that reach sibling code it will not see. A Go import that reaches a sibling module only through a `replace` directive is not named.

Every analysis takes `--out <dir>` to choose where the report goes. Without it, the report lands in `output/<repo-name>-<analysis>/` under the current directory; the tour names its directory `output/<repo-name>-<style>-tour/` so two styles of the same repo do not overwrite each other. If `output/`, or the folder crawl names inside it, is a symlink, crawl stops and asks you to name the folder with `--out`. Crawl checks that it can write to the folder before the first model call, and stops if it cannot. A tour run removes the chapter files an earlier tour left in its directory; in a `--out` directory it removes only the chapters that run's `index.md` listed, so other numbered files there are left alone. The full flag list is under "Every flag" below.

### Which analysis do I want?

The tour styles all read the same selected source files and differ in who the chapters are written for. The six dedicated analyses each read a different part of the repository. In particular, `crawl tour --instructions architecture-review` and `crawl architecture` share a word and read different things; [docs/analyses.md](docs/analyses.md#which-analysis-do-i-want) draws that line.

| You want to know                                                                     | Run                                             |
| ------------------------------------------------------------------------------------ | ----------------------------------------------- |
| How the code is organized, explained to someone new to it                            | `crawl tour`                                    |
| The design decisions inside one codebase and what they cost                          | `crawl tour --instructions architecture-review` |
| Where the trust boundaries and validation gaps are in the code                       | `crawl tour --instructions security-audit`      |
| What to touch first, and what to leave alone, in the first week                      | `crawl tour --instructions onboarding-guide`    |
| Which services, databases and third parties a system is wired to                     | `crawl architecture`                            |
| How one HTTP request moves through the server's layers                               | `crawl backend`                                 |
| What the API exposes, grouped by feature, with one endpoint drawn message by message | `crawl interfaces`                              |
| What the database tables say about the business, and how they got that way           | `crawl schema`                                  |
| How the product changed over time, and which features were built and removed         | `crawl git-history`                             |
| What problem the product solves, for whom, and against what                          | `crawl product-intent`                          |
| Which business rules the code enforces, cited to the lines that implement them       | `crawl rules`                                   |

Most of the dedicated analyses stop before spending an LLM call when the part of the repository they read is not there.

If a run fails partway through (a bad LLM response after retries, a network error, a fault while writing the report) or you interrupt it with Ctrl-C, whatever the pipeline had produced is written to `run_state.json` in the output directory, so you can see how far it got without rerunning the whole pipeline. Every analysis writes each result it had finished, the tour's completed chapters included, leaving out the source it read and anything it can recompute without the model, and a later successful run removes the file.

A `crawl tour` run writes `run.log` beside the report, in plain text, starting before the first node runs: when it started, the target repository's full path, where the output is going, the lens and the model, then the chapter titles, the report it wrote and the `Session` summary with its per-call cost breakdown. A run that fails ends with a `failed:` line naming the error, so a log that stops short cannot be mistaken for a run still going. That summary is otherwise printed and gone, and a run that dies in its first node leaves nothing else behind at all. The other analyses print the same `Session` summary when they finish, but write no `run.log`.

A successful run writes `manifest.json` beside the report: which files from the repo the prompts carried (for `git-history`, which commits' subjects and diffs), the provider and model called live, how many prompts the local response cache answered without a call, and when. Repo content leaves the machine on a live run; this is the record of what did.

### What crawl writes, and where

Three places, and nothing in the target repository:

| Path                                                         | What                                                                                                                                                                                                                                                                                                                                       | When                           |
| ------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- ----------------------| ------------------------------ |
| `output/<repo-name>-<analysis>/` (or `--out`)                | The report: `index.md`, `index.html`, the tour's chapter files, `manifest.json`, the tour's `run.log`, and `run_state.json` after a failed or interrupted run                                                                                                                                                                              | Every run                      |
| `~/.cache/crawl/` (or `$XDG_CACHE_HOME/crawl`)               | The LLM response cache, one `<sha256>.json` per reply, keyed on provider, model, output cap and prompt. It holds repository content, so the directory is created owner-only. It persists across runs and repositories, which is what makes a rerun free. `LLM_CACHE=0` disables it; deleting the directory clears it                       | Every live LLM call            |
| `~/.config/crawl/pricing.json` (or `$XDG_CONFIG_HOME/crawl`) | Pricing overrides for models with no built-in entry, written once when you answer the interactive prompt and yours to edit afterwards                                                                                                                                                                                                      | First run against such a model |

`estimate-token-usage` writes none of these. Every file goes through an atomic write: a temporary file beside the target, then a rename, so a crash or Ctrl-C leaves the previous file or none, never a half-written one. The two logs are the exception, and have to be: `run.log` and `prompt_log.jsonl` are appended to as the run goes, because a rename would swap the file out from under anyone reading it. A reply that cannot be saved in the response cache is used anyway, with one warning per run.

### What is configurable

The settings crawl takes from `.env` are the ones listed in [`.env.example`](.env.example). Any other name in the file is ignored, and crawl names it on stderr, because the working directory can be a repository you do not trust. Set the two XDG variables below, a proxy or another API address in the shell instead. Crawl loads `.env` from the working directory only, never from a parent, so running it inside someone else's checkout cannot pick up a key sitting above it. A variable already set in the shell wins over the file, and a flag wins over both.

| Variable                                                | What it sets                                                                                                                                                                                                  | Default                                                |
| ------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------ |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY` | The provider. Set one and crawl uses it; at least one is required for a real run                                                                                                                              | none                                                   |
| `LLM_PROVIDER`                                          | Force `anthropic`, `openai` or `gemini` when more than one key is set                                                                                                                                         | picked from the key                                    |
| `ANTHROPIC_MODEL`, `OPENAI_MODEL`, `GEMINI_MODEL`       | The model for that provider                                                                                                                                                                                   | `claude-sonnet-5-5`, `gpt-5.6-terra`, `gemini-3.8-flash` |
| `LLM_MAX_OUTPUT_TOKENS`                                 | Output cap per LLM call. Several analyses raise it for their own run when you have not set it                                                                                                                 | `16384`                                                |
| `LLM_CACHE`                                             | `0` turns the response cache off                                                                                                                                                                              | `1`                                                    |
| `CRAWL_PROMPT_LOG`                                      | `1` writes `prompt_log.jsonl` in the run's output directory, one line per LLM call (timestamp, template, provider, model, char count, cache hit), appended as each call happens so `tail -f` shows a run live | off                                                    |
| `CODEBASE_BUDGET`                                       | Characters of source sent to the model; `--codebase-budget` overrides it for one run                                                                                                                          | per analysis, see "Every flag"                         |
| `XDG_CACHE_HOME`, `XDG_CONFIG_HOME`                     | Where the cache and `pricing.json` live; shell only, never read from `.env`                                                                                                                                   | `~/.cache`, `~/.config`                                |

The pricing table for any model outside those defaults lives in `pricing.json` above, and the flags each analysis takes are under "Every flag" below.

## Swap the output style

Same pipeline and code, driven by a different file under `src/crawl/analyses/tour/instructions/`. Set `--instructions` to change what the chapters focus on:

```bash
crawl tour path/to/repo --instructions architecture-review
crawl tour path/to/repo --instructions security-audit
crawl tour path/to/repo --instructions onboarding-guide
```

| Style                         | What you get                                                                     |
| ----------------------------- | -------------------------------------------------------------------------------- |
| `beginner-tutorial` (default) | Analogies, code blocks under 10 lines, plain explanations of what each part does |
| `architecture-review`         | Design decisions, alternatives considered, failure modes, technical debt         |
| `security-audit`              | Trust boundaries, input validation gaps, blast radius of a compromise            |
| `onboarding-guide`            | A first-week checklist: what to touch, what to avoid, real shell commands        |

## Every flag

Each analysis accepts `--out` and, apart from `git-history`, `--codebase-budget`. `crawl <analysis> --help` prints the same list.

| Analysis              | Flag                        | What it does                                                                                                                                                                                                                                                                                                                                                                   |
| --------------------- | --------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| all                   | `--out <dir>`               | Where to write the report. Default: `output/<repo-name>-<analysis>/` under the current directory (`output/<repo-name>-<style>-tour/` for the tour).                                                                                                                                                                                                                            |
| all but `git-history` | `--codebase-budget <chars>` | Characters of repository text sent to the model. Default: the `CODEBASE_BUDGET` environment variable, else the analysis's own: 1,000,000 for `tour`, 900,000 for `interfaces`, 650,000 for `backend`, `product-intent` and `rules`, 600,000 for `schema`, 500,000 for `architecture`. See [docs/estimate-token-usage.md](docs/estimate-token-usage.md#send-the-model-more-of-the-code). |
| `tour`                | `--instructions <style>`    | Which of the four output styles the chapters are written in. Default `beginner-tutorial`.                                                                                                                                                                                                                                                                                      |
| `schema`              | `--schema <path>`           | Path to the schema file, relative to the repo, overriding autodetect.                                                                                                                                                                                                                                                                                                          |
| `backend`             | `--propose-patterns`        | When the conventions find nothing, ask the model once for `.gitignore`-style patterns (it sees file paths, never contents) and read what they match. The report names the patterns. Off by default; without it the run stops before any paid call.                                                                                                                             |
| `interfaces`          | `--propose-patterns`        | When the conventions find nothing, ask the model once for `.gitignore`-style patterns (it sees file paths, never contents) and read what they match. The report names the patterns. Off by default; without it the run stops before any paid call.                                                                                                                             |
| `schema`              | `--propose-patterns`        | When the conventions find nothing, ask the model once for `.gitignore`-style patterns (it sees file paths, never contents) and read what they match. The report names the patterns. Off by default; without it the run stops before any paid call.                                                                                                                             |
| `backend`             | `--include <pattern>`       | `.gitignore`-style pattern: keep only matching paths. Repeatable.                                                                                                                                                                                                                                                                                                              |
| `product-intent`      | `--include <pattern>`       | `.gitignore`-style pattern: keep only matching paths. Repeatable.                                                                                                                                                                                                                                                                                                              |
| `rules`               | `--include <pattern>`       | `.gitignore`-style pattern: keep only matching paths. Repeatable.                                                                                                                                                                                                                                                                                                              |
| `tour`                | `--include <pattern>`       | `.gitignore`-style pattern: keep only matching paths. Repeatable.                                                                                                                                                                                                                                                                                                              |
| `backend`             | `--exclude <pattern>`       | `.gitignore`-style pattern: drop matching paths. Repeatable.                                                                                                                                                                                                                                                                                                                   |
| `product-intent`      | `--exclude <pattern>`       | `.gitignore`-style pattern: drop matching paths. Repeatable.                                                                                                                                                                                                                                                                                                                   |
| `rules`               | `--exclude <pattern>`       | `.gitignore`-style pattern: drop matching paths. Repeatable.                                                                                                                                                                                                                                                                                                                   |
| `tour`                | `--exclude <pattern>`       | `.gitignore`-style pattern: drop matching paths. Repeatable.                                                                                                                                                                                                                                                                                                                   |
| `git-history`         | `--max-graves <n>`          | How many killed features to dig up. Default 6.                                                                                                                                                                                                                                                                                                                                 |
| `git-history`         | `--grave-min-files <n>`     | A deletion counts as a killed feature at this many files. Default 8.                                                                                                                                                                                                                                                                                                           |
| `git-history`         | `--profile-max-commits <n>` | Cap on commits sampled into one era's profile prompt. Default 400.                                                                                                                                                                                                                                                                                                             |
| `git-history`         | `--profile-diff-chars <n>`  | Cap on characters per landmark diff in a profile prompt. Default 2,500.                                                                                                                                                                                                                                                                                                        |

`estimate-token-usage <analysis>` accepts the same flags as the analysis it sizes, except `--out`, and its estimate moves with them: a `git-history` run with `--profile-diff-chars 50000` sends twenty times the diff text, and the estimate says so. It adds two flags of its own: `--verbose`, which lists the files behind each count, and `--count-tokens`, which measures tokens-per-char with the provider's own tokenizer instead of assuming four characters to the token.

## Estimate cost before you run it

```bash
crawl estimate-token-usage tour path/to/repo
```

Runs only an analysis's crawl step, then sizes the prompts that crawl would fill: by default no network call, no API key, nothing written to disk. It prints what the crawl found, the input and output token range, and the cost range for the model you have configured, with one line per prompt. Add `--verbose` and it also names every file behind each count, so you can see which files crossed the budget line rather than only how many. [docs/estimate-token-usage.md](docs/estimate-token-usage.md) shows the full report, explains the three steps that decide what a tour reads, and covers `--codebase-budget` and pricing overrides.

On a `tour`, the file-selection manifest and the number of files it asks for are both fixed and have no flag of their own. When the estimate reports files dropped before the model saw them, `--include` and `--exclude` are the lever: they narrow the pool the manifest is cut from. `--codebase-budget` does not reach that step, and raising it will not bring those files back.

## Example output

A tour run prints its progress, then where it wrote:

```bash
  Selected 20 files (280,023 chars)
  Found 8 abstractions
  Found 13 relationships
  Chapter 1/8: Tokenizer
  Chapter 2/8: GPT
  Chapter 3/8: COMPUTE_DTYPE
  ...

Wrote tour to ../output/nanochat-beginner-tutorial-tour/
  Open ../output/nanochat-beginner-tutorial-tour/index.html in a browser
```

The output directory name includes the repo name and the output style, so running the same repo with a different `--instructions` value writes to a separate directory instead of overwriting the previous run:

```text
output/nanochat-beginner-tutorial-tour/
├── index.md            # mermaid diagram + chapter links
├── index.html          # same, browser ready, links to chapter HTML
├── 01_tokenizer.md     # plus 01_tokenizer.html
├── 02_gpt.md           # plus 02_gpt.html
├── 03_compute_dtype.md
└── ...
```

One real tour, generated end to end against [karpathy/micrograd](https://github.com/karpathy/micrograd) (`output/` is gitignored, so this isn't checked in; run the quickstart above to generate your own):

| Tour             | Files selected | Chars selected | Abstractions | Relationships | Chapters |
| ---------------- | -------------- | -------------- | ------------ | ------------- | -------- |
| `micrograd-tour` | 3              | 7,784          | 10           | 12            | 10       |

Each tour contains one Markdown and one HTML file per abstraction, plus an `index.html` with the architecture diagram and chapter list. The chapter HTML pages render code blocks, tables, and Mermaid diagrams, with syntax highlighting and a dark mode that follows the reader's system setting. Every analysis shares that presentation, from [`src/crawl/core/theme.py`](src/crawl/core/theme.py). A diagram the model got wrong is replaced by a short notice rather than dropped, so the heading and caption around it still have something to bracket.

## Development

```bash
make install   # uv sync --locked
make test      # uv run pytest tests/ -q
```

`make install` builds a virtual environment at `.venv/` inside the checkout and puts the `crawl` command at `.venv/bin/crawl`. It is not on your `PATH`. Three ways to run it:

```bash
uv run crawl tour path/to/repo      # from anywhere in the checkout; uv finds .venv
.venv/bin/crawl tour path/to/repo   # the binary directly
source .venv/bin/activate           # then plain `crawl ...` for the rest of the shell
```

To have `crawl` on your `PATH` in every shell, `make install-global` runs `uv tool install --editable .`, which puts a launcher in `uv tool dir --bin` (`~/.local/bin` by default). Editable means it runs the code in this checkout, so edits take effect without reinstalling. `make uninstall` removes it.

The Quickstart's `pip install -e .` is the third route: it installs `crawl` into whatever Python environment is active when you run it.

[CONTRIBUTING.md](CONTRIBUTING.md) covers the rest: what the test suite holds and how to regenerate its fixtures, the scripts for measuring prompts and checking a refactor moved nothing, the conventions a change has to follow, what CI checks and what it does not, and how work is tracked.
