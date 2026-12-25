# Configuration

Settings are names you put in `.env` or in the shell. Flags are what you type after a command.

## Settings

Copy [`.env.example`](../.env.example) to `.env` and fill in the one key you need. The settings crawl takes from `.env` are the ones listed in that file. Any other name is ignored, and crawl says so on stderr, because the working directory can be a repository you do not trust. Set the two XDG variables below, a proxy or another API address in the shell instead.

Crawl loads `.env` from the working directory only, never from a parent, so running it inside someone else's checkout cannot pick up a key sitting above it.

A variable already set in the shell wins over the file, and a flag wins over both.

| Variable | What it sets | Default |
| --- | --- | --- |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY` | The provider. Set one and crawl uses it. A real run needs at least one | none |
| `LLM_PROVIDER` | Forces `anthropic`, `openai` or `gemini` when more than one key is set | picked from the keys, in the order Anthropic, OpenAI, Gemini |
| `ANTHROPIC_MODEL`, `OPENAI_MODEL`, `GEMINI_MODEL` | The model for that provider | `claude-sonnet-5-5`, `gpt-5.6-terra`, `gemini-3.8-flash` |
| `LLM_MAX_OUTPUT_TOKENS` | Output cap per LLM call | `32768` for `tour`, `backend`, `architecture`, `interfaces` and `rules`, `16384` for the others |
| `LLM_CACHE` | `0` turns the [response cache](output.md#outside-the-report-folder) off | `1` |
| `CRAWL_PROMPT_LOG` | `1` writes `prompt_log.jsonl` in the [report folder](output.md#the-files-in-the-report-folder), one line per LLM call | off |
| `CODEBASE_BUDGET` | Characters of repository text sent to the model. `--codebase-budget` overrides it for one run | [per analysis](#default-codebase-budgets) |
| `XDG_CACHE_HOME`, `XDG_CONFIG_HOME` | Where the response cache and `pricing.json` live. Shell only, never read from `.env` | `~/.cache`, `~/.config` |

Prices for a model outside those defaults go in `pricing.json`. [Pricing overrides](estimate-token-usage.md#pricing-overrides) gives its format.

## Flags

`crawl <analysis> --help` prints the flags of one analysis, and `crawl --version` prints the version.

| Flag | Taken by | What it does |
| --- | --- | --- |
| `--out <dir>` | all eight | Where to write the report. Default: `output/<repo-name>-<analysis>/` under the current directory, or `output/<repo-name>-<style>-tour/` for the tour. See [where the report goes](output.md#where-the-report-goes) |
| `--codebase-budget <chars>` | all but `git-history` | Characters of repository text sent to the model. Default: the `CODEBASE_BUDGET` variable, else the analysis's own, in the table below. See [Send the model more of the code](estimate-token-usage.md#send-the-model-more-of-the-code) |
| `--include <pattern>` | `tour`, `backend`, `product-intent`, `rules` | `.gitignore`-style pattern: keep only matching paths. Repeatable |
| `--exclude <pattern>` | `tour`, `backend`, `product-intent`, `rules` | `.gitignore`-style pattern: drop matching paths. Repeatable |
| `--propose-patterns` | `backend`, `interfaces`, `schema` | When the conventions find nothing, ask the model once for `.gitignore`-style patterns and read what they match. The model sees file paths, never contents, and the report names the patterns. Off by default, and without it the run stops before any paid call |
| `--instructions <style>` | `tour` | Which of the four [styles](analyses.md#styles) the chapters are written in. Default `beginner-tutorial` |
| `--schema <path>` | `schema` | Path to the schema file, relative to the repo, overriding autodetect |
| `--max-graves <n>` | `git-history` | How many killed features to dig up. Default 6 |
| `--grave-min-files <n>` | `git-history` | A deletion counts as a killed feature at this many files. Default 8 |
| `--profile-max-commits <n>` | `git-history` | Cap on commits sampled into one era's profile prompt. Default 400 |
| `--profile-diff-chars <n>` | `git-history` | Cap on characters per landmark diff in a profile prompt. Default 2,500 |

### Default codebase budgets

| Analysis | Characters |
| --- | --- |
| `tour` | 1,000,000 |
| `interfaces` | 900,000 |
| `backend` | 650,000 |
| `product-intent` | 650,000 |
| `rules` | 650,000 |
| `schema` | 600,000 |
| `architecture` | 500,000 |

## Flags of estimate-token-usage

`crawl estimate-token-usage <analysis>` takes the flags of the analysis it sizes, except `--out`, and its estimate moves with them. A `git-history` run with `--profile-diff-chars 50000` sends up to twenty times the diff text, and the estimate says so. It adds two flags of its own.

| Flag | What it does |
| --- | --- |
| `--verbose` | [Lists the files behind each count](estimate-token-usage.md#--verbose-names-the-files-behind-the-counts) |
| `--count-tokens` | [Measures characters per token](estimate-token-usage.md#measure-the-tokens-instead-of-assuming-them) with the provider's own tokenizer, in place of the provider's default ratio |
