# Estimate cost before you run it

```bash
crawl estimate-token-usage tour path/to/repo
```

Runs only an analysis's crawl step, the filesystem walk that decides what a real run would send, then sizes the prompts that crawl would fill. By default there is no network call, no API key, and nothing written to disk. (`--count-tokens`, described below, is the opt-in exception.) It works for every analysis:

```text
tour: /Users/you/code/beads

  Source files found                 3,289
  Read into the selection pass       1,250
  Dropped before the model saw them  2,039

  NOTE: 2,039 of 3,289 source files never reach the file-selection prompt:
        it holds 1,250 at 800 chars each. The model cannot pick a file it
        never saw.

  NOTE: 2,039 files were dropped by the file-selection cap, but the
        directories and extensions among the files the model may pick from
        large enough to name also hold the dropped files, so excluding one
        would take them out of the pool too.

  Model:           anthropic/claude-sonnet-5-5
  Codebase budget: 1,000,000 chars
  Input tokens:    3,226,879 to 5,237,365
    of which:      400,105 cache write, 2,400,631 to 4,401,157 cache read
  Output tokens:   up to 1,664,000 (worst case: every call hits the cap)
  Cost:            $2.0926 to $29.5154

  Prompt                          calls     tokens each
    select-files.md                     1       415,490
    identify-abstractions.md            1       400,607
    analyze-relationships.md            1       400,296
    write-chapter.md              5 to 10       402,097

  NOTE: the codebase figure models the files a run sends rather than the
        whole repository, but which files the model picks is not knowable in
        advance. Against five recorded runs it landed between 0.7x and 2.3x
        the real bundle. The input-ceiling check below uses the most a run
        could send instead, since a guard that predicts a refusal must not
        read low

  NOTE: one call per chapter; identify-abstractions.md asks for 5 to 10
        abstractions

  The low end prices the repository text this analysis repeats across calls
  as one cache write and cache reads after it, which needs each call to
  start within five minutes of the one before. The high end prices every
  call as a fresh cache write, since a call that runs to the output cap can
  outlast the cache.
```

The low end of the cost range assumes zero output tokens; the high end assumes every call hits the configured max-output limit. Treat the high end as a worst case rather than a typical cost. If the selected model has no pricing entry, the cost line reads `unknown` instead of a number. With no API key set at all, the command still answers, against an assumed model it names on the `Model` line.

A count the model decides prints as a range. The chapter count, the era count in `git-history`, and the batch count in `schema` are each bounded by the prompt that asks for them, so the range is read out of the repository rather than guessed. `docs/prompt-anatomy.md` shows where every one of these numbers comes from.

The tour's codebase figure is modeled rather than measured. A run bundles the files the model picks, and which those are is not knowable without asking it, so the mean previewed file stands in for one. Against five recorded runs the corrected figure landed between 0.7x and 2.3x the real bundle (coderay-3le). The input-ceiling check uses the most a run could send instead, since a guard that predicts a refusal must not read low.

A real run sends the same bundle to every call an analysis makes over it, first in the prompt so the provider can cache it (tour's Analyze, Relate and WriteChapters calls; every call over the bundle in backend, architecture, interfaces, schema, product-intent and rules). On Anthropic the low end prices that bundle as one cache write and cache reads after it, and the `of which` line under the input figure says how many tokens each is. That needs each call to start within five minutes of the one before, which is the cache's lifetime. The high end prices every call as a fresh cache write instead, since a call that runs to the output cap can outlast the cache. A bundle under 1,024 tokens is priced at full input on every call, because Anthropic caches nothing that short. On OpenAI and Gemini the bundle is priced at full input, since crawl places a cache breakpoint for Anthropic alone, so the real cost there can come in below the low end.

Without `--count-tokens`, tokens are sized at a fixed chars-per-token ratio for the provider: 2.5 for Anthropic and 4 for OpenAI and Gemini. Those come from measuring the bundles of six repositories in Python, Go, TypeScript and prose with each provider's own tokenizer: Claude read 2.0 to 2.9 characters per token, OpenAI 2.9 to 4.7. Gemini was not measured. Architecture's bundle, mostly config files and import lines, runs denser than that on both (1.4 to 1.9 on Claude), so its figure reads low; `--count-tokens` measures the real ratio.

A real run prints a `Session` summary at the end with the actual token counts and cost, based on the usage each LLM call reported. Every analysis prints one. Under the totals it lists one line per kind of call (a tour's are `select-files`, `identify-abstractions`, `analyze-relationships` and `write-chapter`) with that kind's share of the cost, so a run that came in over this estimate says which call spent the money. A line whose calls the local response cache answered says how many, as in `6 calls (5 cached)`, since a cached call costs nothing and takes no time. The names are the ones `prompt_log.jsonl` uses.

## Measure the tokens instead of assuming them

The default estimate assumes 2.5 characters to the token for Anthropic and 4 for OpenAI and Gemini. Real text runs above or below that. To replace the assumption with a measurement, add `--count-tokens`:

```bash
crawl estimate-token-usage backend path/to/repo --count-tokens
```

The command counts 100,000 characters of the repository text the analysis would send, taken as ten evenly spaced pieces so that no one layer or file type dominates, using the tokenizer of the provider your key selects. It applies the resulting chars-per-token ratio to every input figure: the input range, the tokens in each prompt row, and the cost. The report says what it did on a `Token counts` line:

```text
  Token counts:    measured with tiktoken o200k_base on a 100,000-char sample (4.45 chars per token)
```

How each provider counts:

| Provider  | Counted by                  | Needs                                                                           |
| --------- | --------------------------- | ------------------------------------------------------------------------------- |
| OpenAI    | `tiktoken`, on your machine | `pip install 'crawl[openai]'`; network on first use, to download the vocabulary |
| Anthropic | the `count_tokens` endpoint | `ANTHROPIC_API_KEY` and network                                                 |
| Gemini    | the `count_tokens` endpoint | `GEMINI_API_KEY`, `pip install 'crawl[gemini]'`, and network                    |

Three things behave differently from the default:

- **No assumed model.** With no key set, the default estimate prices against an assumed model. A count has to ask a real provider, so `--count-tokens` exits with an error unless a key is set or `LLM_PROVIDER` names the provider. OpenAI counts locally and needs no key once it is named. Anthropic and Gemini exit naming the key to set.
- **A failed count stops the command.** A missing SDK, a missing key, a network error, or a provider rejection exits with a message. It never prints a default-ratio figure that looks measured.
- **Two analyses are not measured.** `tour` builds its bundle from files the model picks, and `git-history` reads commits rather than files, so neither has repository text to sample before a run. They print their usual default-ratio figures and a note saying so. They still need the key, because the command has to know which provider you run against, and without one they exit with the same error.

The templates around the repository text and the prompts that carry none, such as the overview, are priced at the measured ratio without being counted. It is a closer figure than the default ratio and still an estimate. Whether a run would be refused before its first call stays the pre-flight guard's own verdict, at its conservative 2.5 chars per token. When the measured ratio is denser than that and puts the largest prompt over the model's input ceiling, the report says the provider may reject it, because the guard itself would let the run start.

## What the crawl reads, in three steps

A tour analyses a small selection of a repository. It arrives at that selection in three steps. The report above shows the first two.

| Step                    | Files | What decides it                                                                                            |
| ----------------------- | ----- | ---------------------------------------------------------------------------------------------------------- |
| 1. The walk             | 3,289 | Source extension, not in a skipped directory, under 500 KB                                                 |
| 2. The preview manifest | 1,250 | The first 800 chars of each file, until a 1,000,000-char budget is spent                                   |
| 3. The selection        | ~50   | The LLM picks from the manifest; those files are read whole. Needs a model, so the preview stops before it |

Step 1 counts what the crawler kept. [`list_files`](../src/crawl/core/files.py) drops unrecognized extensions, skipped directories (`node_modules`, `.git`, `dist`, vendored trees), files over 500 KB, what git ignores, and anything an `--include`/`--exclude` pattern rules out, before it returns. `Source files found` is the count that survives all of those, so it runs well below the file count of the folder itself.

To ask the model which files matter, `SmartCrawl.prep` in [`src/crawl/analyses/tour/nodes.py`](../src/crawl/analyses/tour/nodes.py) builds one block of text holding the first 800 characters of each file, enough to show the imports, the class names, and the opening docstring. That block fills the `{manifest}` slot in [`src/crawl/analyses/tour/prompts/select-files.md`](../src/crawl/analyses/tour/prompts/select-files.md) and goes out as the selection prompt. It lives in memory for the length of that one call.

> Two different things share the word "manifest" here. The preview manifest above is the text the model chooses from. The `manifest.json` a successful run writes beside its report is a separate file, written afterwards, recording which repo files the prompts carried. The preview manifest never reaches disk.

Step 2 drops files by their position in the walk. `list_files` walks depth-first with directory names and filenames sorted, and the manifest takes the first 1,250 in that order and stops. The files that fall out are the ones whose paths sort last. A repo with a large `vendor/` tree can spend its whole manifest before the walk reaches `src/`.

A large drop can still be fine. If those 2,039 files are fixtures and generated clients, the tour loses nothing by skipping them. The count is there so you can check that before the chapters are written.

Step 3 asks for a number of files and does not enforce it. The prompt requests `min(50, max(20, manifest_files // 20))` files "or fewer", which is 5% of the manifest, floored at 20 and capped at 50. Nothing checks how many come back. `--codebase-budget` is what bounds this step: it reads the chosen files whole until its character budget is spent and drops the rest. Truncating the reply to the requested count would put a second guard over that same spend, so the count stays a request.

`--codebase-budget` leaves the first two numbers alone. It caps step 3. The manifest budget behind step 2 has no command-line flag, and neither does the selection target. Neither is an oversight: the whole manifest goes out as one prompt and nothing downstream splits it, so a flag would let you push that single call past the provider's input ceiling, where the pre-flight guard refuses it and the run ends having read nothing. At the 2.5 chars-per-token divisor `call_llm` measures with, the 1,000,000-character default already estimates around 400,000 input tokens, against a 1,000,000-token ceiling on `claude-sonnet-5-5` and less on a smaller model. `--include` and `--exclude` act on step 1: they filter what `list_files` returns, so the manifest in step 2 is cut from what is left. They do not reach step 3, which reads files the model already picked. On an oversized repo, exclude what the tour does not need, or point the command at a subdirectory.

#### Each analysis reports what its own crawler counted

The rows change per analysis, because each one crawls differently:

| Analysis         | Counts                                                               |
| ---------------- | -------------------------------------------------------------------- |
| `tour`           | source files found, read into the selection pass, dropped            |
| `backend`        | files in the bundle, and how many matched each of the six layers     |
| `architecture`   | config files, env var names, declared dependencies, SDK import lines |
| `interfaces`     | surface files found, surface files read                              |
| `schema`         | schema files read, migrations found                                  |
| `product-intent` | files in the bundle, dropped by the budget, unreadable               |
| `rules`          | source files in the bundle, dropped by the budget, unreadable        |
| `git-history`    | commits, bulk additions, bulk deletions                              |

`product-intent` and `rules` are the only crawlers that track a clean included/dropped/unreadable triple. Printing those three everywhere would report numbers the other crawlers never computed.

A `NOTE:` line appears whenever the counts alone would mislead. There are four cases: a budget that capped text instead of dropping files, a file named but never read (`--schema` pointed at a missing path), a shallow clone whose commit count covers part of the history, and a crawl that found nothing. In that last case the preview reports zero and says the real run stops there, using the same words the run itself would print.

#### `--verbose` names the files behind the counts

A count says how many files crossed the budget line. Only the paths say which. Add `--verbose` to list them:

```bash
crawl estimate-token-usage interfaces path/to/repo --verbose
```

```text
interfaces: /Users/you/code/beads

  Surface files found  1
  Surface files read   1

  Found (1)
    internal/httpapi/server.go

  Read (1)
    internal/httpapi/server.go

  Did not reach the bundle (none)

  Model:           anthropic/claude-sonnet-5-5 (assumed: no LLM key is set)
  Codebase budget: 900,000 chars
  Input tokens:    139,214
    of which:      59,674 cache write, 71,138 cache read
  Output tokens:   up to 163,840 (worst case: every call hits the cap)
  Cost:            $0.1731 to $1.9822
```

Each group carries the same label the crawler gave it, and the lists sit between the counts they expand and the `NOTE:` lines, so a note stays next to the token figures printed under it rather than several hundred paths above them. A group with nothing in it prints `(none)` rather than disappearing, because an empty dropped list is an answer and a missing heading reads as a missing section.

The groups are not always two. `interfaces` separates the surface files it found from the ones it read and the ones that did not reach the bundle, as above. `backend` lists the bundle beside the files it matched to a layer but did not bundle. `schema` lists the migration files beside the schema files, one per migration (the `.up` file of an up/down pair). `git-history` reads commits rather than files and carries no file lists at all, so `--verbose` adds nothing to its report.

What the list is for depends on the analysis. `backend`, `product-intent`, `rules` and `tour` take `--include`/`--exclude`. On those four, the dropped list shows what freed room would go to, but an `--exclude` pattern has to match files in the bundle list to free any: a dropped file cost the budget nothing, so excluding one changes nothing. Everywhere else the list tells you whether `--codebase-budget` is set high enough, and whether the crawler found the files you expected it to find. On an oversized repo with no pattern flags, it tells you which subdirectory to point the command at.

On `product-intent`, `rules`, `backend` and `tour`, once the crawl drops a large share of the repo (25% or more, and at least 25 files), a `NOTE:` line names a concrete `--exclude` candidate -- printed automatically, with or without `--verbose`. The candidate is grounded in the INCLUDED side of the bundle, not the dropped side: a dropped file already cost the budget nothing, so excluding one frees no room. It names whichever directory or extension covering more than one file is consuming the most characters, and states that as a percentage rather than as a command -- ranking is by size alone, so on a repo with no junk directories left, the largest such group can be the repo's actual source; the note says "if it is not essential" and leaves that judgment to you. A single dominant file never becomes a candidate (a directory or extension has to cover at least two files), and if the largest group left is too small a share of the bundle to matter, or every group that is large enough also holds the dropped files, or no group covers more than one file at all, the note says which of those it is instead of naming a pattern. The second of those is the ordinary answer on a repository with a single source tree, where the files the budget cut sit inside the same directory any candidate would name.

The pattern is always safe to paste. A file name may hold `.gitignore` syntax -- a directory literally named `a[bc]` or `a*` is a valid path -- so the name is escaped before it becomes a pattern, and the result is then compiled and checked against the bundle: unless it matches exactly the files its percentage was measured from, it is not offered at all. That is why a suggestion may read `--exclude 'a\[bc\]/**'`: the backslashes are what make it match the directory it names rather than a character class, and the quotes are what get it past your shell intact. Run it as printed. A smaller drop gets no such note; the file lists under `--verbose` are what you read instead. A real `crawl product-intent`, `crawl rules`, `crawl backend` or `crawl tour` run that crosses the same threshold prints a pointer to run `estimate-token-usage` first next time, rather than repeating the pattern search after the money for that run is already spent (coderay-9d0.3). The pointer carries that run's own budget and patterns, so the command it names reports on the bundle that just dropped files rather than on a default one. On `tour` the budget is carried to reproduce the run rather than because it caused the drop: the file-selection cap (step 2's manifest budget) is what dropped those files, which is the cause the note itself names, and `--include`/`--exclude` are the lever that moves it.

Two of the four differ in what the percentage measures, because their caps spend different things (coderay-0u7.3).

`backend` counts only the files its **budget** cut. A file can miss a backend bundle four ways: the budget, its layer's sample cap (`PER_LAYER_SAMPLE`), an empty body, or text that will not decode. Excluding a bundled directory frees characters, so it can bring back a budget cut and nothing else -- a sample-capped file stays out at any budget. The count is capped by the room each layer's sample still has: on a tight budget a layer never fills, so the first pass sets aside its whole queue, and only as many of those as the sample could still admit are budget cuts. So the `--verbose` dropped list can be long while the note stays silent, and that is the honest report: no pattern would have helped.

`tour` counts manifest slots, not characters. Every entry in the file-selection manifest is capped at the same `PREVIEW_CHARS_PER_FILE`, so the manifest budget is a file-count cap, and the note ranks candidates by how many files they cover and says so: it reads "accounts for N% of the files the model may pick from", not "of the bundle". `--include`/`--exclude` narrow the pool the manifest is cut from, so they are the lever that moves this number; `--codebase-budget` is not -- it sizes a later stage, over files the model has already picked.

`architecture`, `interfaces` and `schema` take no pattern flags at all: they find their files by convention, not by walking the repository, so there is no pool for a pattern to narrow. Past the same threshold they print a note saying so and naming what does work -- raise `--codebase-budget`, or point the command at a subdirectory. Silence would leave you with a large drop and nothing to act on; an `--exclude` suggestion would be a command that fails.

## Send the model more of the code

The tour sends the model the files it selected, whole, until 1,000,000 characters are spent, and drops the rest. `estimate-token-usage` shows that cap in its `Codebase budget` line. Raise it with a flag or an environment variable; the flag wins when both are set:

```bash
crawl tour path/to/repo --codebase-budget 2000000
CODEBASE_BUDGET=2000000 crawl tour path/to/repo
```

The budget caps how many whole files reach the model. It never trims a file part way, so a higher budget means more files in the prompt, and a larger prompt on every call that carries the codebase. Run `estimate-token-usage` with the new value first to see the cost.

This budget applies to step 3 above, the files the model already chose. It does not widen the manifest the model chooses _from_; if `estimate-token-usage` reports a large `Dropped before the model saw them`, raising this will not recover those files.

## Pricing overrides

Built-in pricing covers the default model for each provider and the other models in the price table in [`src/crawl/core/pricing.py`](../src/crawl/core/pricing.py). For a model with no built-in price, crawl prompts you once, interactively, for $/1M token pricing, and saves it to `~/.config/crawl/pricing.json`. That file is yours to edit directly; an entry there always takes priority over the built-in pricing table. `claude-haiku-5-5` is built in with both of its tiers: a request whose prompt, counting cache reads and writes, is over 100,000 tokens pays the higher rates on every token, its output included, and each request is tiered on its own, so the estimate prices each prompt at the rate its own length sets. An override for it is one flat price that replaces both tiers. `gpt-5.6-terra` is built in with its tier too: a request with over 272,000 input tokens pays 2x input and 1.5x output on the whole request. An override for it replaces both tiers the same way, which is why `make pricing` does not seed it. Format:

```json
{
  "openai:gpt-6-preview": {
    "input": 3.0,
    "output": 15.0,
    "cache_read": 0.3,
    "cache_write": 0.0,
    "source": "https://developers.openai.com/api/docs/pricing",
    "verified": "2026-09-13"
  }
}
```

`source` and `verified` are optional and record where a price came from, so a later reader can recheck it. crawl reads the four price fields and ignores every other key.

### Managing the file with a script

`scripts/pricing_overrides.py` edits that file for you, rather than waiting for the interactive prompt:

```bash
make pricing                                 # seed it with models that have no built-in price
uv run scripts/pricing_overrides.py list     # show what is in it
uv run scripts/pricing_overrides.py remove openai gpt-5.6-luna
uv run scripts/pricing_overrides.py add gemini gemini-2.5-pro \
    --input 1.25 --output 10.00 --cache-read 0.125 --cache-write 0 \
    --source https://ai.google.dev/gemini-api/docs/pricing
```

`make pricing` runs the `init` subcommand, which writes a table of models whose prices were read from the vendors' pricing pages by hand, each entry carrying the page it came from and the date it was read. The table holds only models with no built-in price. `list` marks an entry in your file that hides a built-in price, and `remove` clears it. `make pricing` leaves alone any entry already in the file, so a price you corrected survives; pass `--force` to overwrite. It never removes a model you added yourself.

The script does not fetch prices. OpenAI and Gemini both build their pricing tables in the browser, so a parser would misread them without saying so, and a misread price becomes a wrong cost report. Refreshing the table means reading those pages and editing the literal at the top of the script.

`add` requires `--source` for the same reason the shipped table carries one. Two things it will not do for you: prices that vary by prompt size (every Gemini Pro model charges one rate at or under 200k tokens and another above it) and prices that vary by input type (Gemini charges more for audio) cannot be expressed in one flat number, so pick the rate you actually run under and record which one in the source URL.

Pricing is all this file covers. A model you add here gets a dollar figure but no context-window ceiling, so crawl's pre-flight size check stays off for it. An unrecorded ceiling means unchecked, not unlimited.
