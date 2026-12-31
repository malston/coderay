# What a run writes

## Where the report goes

The report lands in `output/<repo-name>-<analysis>/` under the current directory. The tour names its folder `output/<repo-name>-<style>-tour/`, so two styles of the same repository do not overwrite each other. Every analysis takes `--out <dir>` to choose another folder.

Crawl changes none of the target repository's own files. The report follows the folder you run in, so `crawl tour .` writes an `output/` folder inside the target.

If `output/`, or the folder crawl names inside it, is a symlink, crawl stops and asks you to name the folder with `--out`. Crawl checks that it can write to the folder before the first model call, and stops if it cannot.

A tour removes the chapter files an earlier tour left in its folder. In a `--out` folder it removes only the chapters that the `index.md` there lists, so other numbered files stay.

## What a run prints

A tour prints its progress, then where it wrote:

```text
  <n> source files kept by the walk; <n> read into the selection manifest
  Selected <n> files (<n> chars)
  <n>/<n> selected files covered by a deterministic import graph
  Found <n> abstractions
  Found <n> relationships
  Chapter 1/<n>: <chapter name>
  Chapter 2/<n>: <chapter name>
  ...
  Redacted <n> secrets (<n> of each kind) before sending to the LLM.

Wrote tour to <folder>/
  Open <folder>/index.html in a browser

Session
...
```

The `Redacted` line appears only when something was blanked. The default folder prints as a full path. Every analysis that finishes ends with the `Session` summary, which holds the tokens, the time and the cost, with one line per kind of call. [Estimate cost before you run it](estimate-token-usage.md#estimate-cost-before-you-run-it) explains how to read it.

## The files in the report folder

| File | Written by | When |
| --- | --- | --- |
| `index.md`, `index.html` | all eight | at the end of a finished run |
| `01_<name>.md`, `01_<name>.html` and so on | `tour` | at the end of a finished run, one pair per chapter |
| `manifest.json` | all eight | at the end of a finished run |
| `manifest.stopped.json` | all but `tour` | when a run stops after a model reply |
| `run_state.json` | all eight | when a run fails or is interrupted |
| `run.log` | `tour` | from before the first step to the end of the run |
| `prompt_log.jsonl` | all eight, with `CRAWL_PROMPT_LOG=1` | during the run, one line per LLM call |

`manifest.json` records which files from the repository the prompts carried. For `git-history` it records which commits' subjects and diffs. It also names the provider and model called live, how many prompts the response cache answered without a call, and when the run finished. Repository content leaves the machine on a live run, and this file is where to look up what went. `manifest.stopped.json` is the same record, marked `stopped_early`.

`run.log` is plain text. It opens with the start time, the target repository's full path, the output folder, the style and the model. The chapter titles, the report path and the `Session` summary with its cost per kind of call follow. The other analyses print that summary and keep no copy of it.

A line of `prompt_log.jsonl` holds the timestamp, template, provider, model, character count and whether the cache answered.

Every file crawl writes, the cache and the pricing file included, goes whole into a temporary file beside the target and is then renamed, so a crash or Ctrl-C leaves the previous file or none, never half of one. The two logs, `run.log` and `prompt_log.jsonl`, are the exception. They are appended to as the run goes, so `tail -f` shows a run live.

## When a run stops early

A run can fail on a bad LLM response after retries, a request that the model's provider declines, a network error or a fault while writing the report, and you can interrupt it with Ctrl-C. Crawl then writes `run_state.json`, so you can see how far the run got without rerunning the whole pipeline. It holds each result the analysis had finished, a tour's completed chapters included. It leaves out the source text the run read and other large inputs that a rerun reads again without the model.

A run that stops before the first model call writes the file too, if the crawl had stored anything by then. It then holds only facts from the crawl, such as counts.

What else you get depends on the analysis:

- **A tour** ends `run.log` with a `failed:` line naming the error, so a log that stops short cannot be mistaken for a run still going. It prints no `Session` summary and writes no manifest.
- **Every other analysis** that stops after a model reply prints the `Session` summary and writes `manifest.stopped.json`. One that stops before the first reply does neither.

The next run into the same folder removes `run_state.json`, `manifest.json` and `manifest.stopped.json` at its start, whether that run then succeeds or not. It leaves the old report. After a failed run the folder can hold an older `index.html` with no manifest beside it.

## Outside the report folder

| Path | What | When |
| --- | --- | --- |
| `~/.cache/crawl/` (or `$XDG_CACHE_HOME/crawl`) | The LLM response cache, one `<sha256>.json` per reply | after every live LLM call, unless `LLM_CACHE=0` |
| `~/.config/crawl/pricing.json` (or `$XDG_CONFIG_HOME/crawl`) | Prices for models with no built-in entry, yours to edit | when you answer the price prompt on the first run against such a model, or run `make pricing` or `scripts/pricing_overrides.py` |

A cached reply is keyed on provider, model, output cap and prompt. The cache lasts across runs and repositories, which is what makes a rerun free. It holds repository content, so only you can open the folder. `LLM_CACHE=0` turns it off, and deleting the folder clears it. A reply that cannot be saved is used anyway, with one warning per run.

[Pricing overrides](estimate-token-usage.md#pricing-overrides) gives the format of `pricing.json` and the script's commands.

`estimate-token-usage` writes no report, no cache entry and no pricing file.

## How the pages look

The HTML pages render code blocks, tables and Mermaid diagrams, with syntax highlighting and a dark mode that follows your system setting. Every analysis shares that presentation, from [`src/crawl/core/theme.py`](../src/crawl/core/theme.py). A tour's `index.html` holds the architecture diagram and the chapter list.

A diagram the model got wrong is replaced by a short notice, so the heading and caption around it still have something to frame.
