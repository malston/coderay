# Crawl

Crawl runs analyses on a codebase and generates written overviews: multi-chapter tours with diagrams and cross-references, request-flow summaries across server-side layers, a map of the services a system runs and rents, a guide to a product's API surface, a tour of the data model and the migrations that shaped it, or the product's story read out of its git log. Point it at a repo and get HTML/Markdown pages explaining how the code works.

## What this ships

Seven analyses, each implemented as a [PocketFlow](https://github.com/The-Pocket/PocketFlow) workflow:

### Tour

A five-stage pipeline ([SmartCrawl](src/crawl/analyses/tour/nodes.py), [ExtractGraph](src/crawl/analyses/tour/nodes.py), [Analyze](src/crawl/analyses/tour/nodes.py), [Relate](src/crawl/analyses/tour/nodes.py), [WriteChapters](src/crawl/analyses/tour/nodes.py)); each node's prompt is measured in [docs/prompt-anatomy.md](docs/prompt-anatomy.md#tour):

- [`src/crawl/analyses/tour/`](src/crawl/analyses/tour/) -- the multi-chapter analysis. SmartCrawl, Analyze, and Relate parse structured YAML output and retry on a bad response (`crawl.core.yaml_call`); WriteChapters calls the LLM directly and retries via PocketFlow's own `Node(max_retries=3)`.
- [`src/crawl/analyses/tour/prompts/`](src/crawl/analyses/tour/prompts/) -- the prompt template each stage sends to the LLM, one file per stage.
- [`src/crawl/analyses/tour/instructions/`](src/crawl/analyses/tour/instructions/) -- four swappable output styles (see "Swap the output style" below). Same pipeline, different framing for the same chapters.
- [`skill/CODEBASE-TOUR.md`](skill/CODEBASE-TOUR.md) -- the analysis packaged as an agent skill.

### Backend

A five-stage pipeline ([BuildBundle](src/crawl/analyses/backend/nodes.py), [Pipeline](src/crawl/analyses/backend/nodes.py), [LayerCode](src/crawl/analyses/backend/nodes.py), [Trace](src/crawl/analyses/backend/nodes.py), [OverviewNode](src/crawl/core/nodes.py)) that maps a server-side backend into six layers (route, middleware, handler, service, database, response) and shows the request flow through them; each node's prompt is measured in [docs/prompt-anatomy.md](docs/prompt-anatomy.md#backend):

- Builds a bundle describing the repository structure at each layer.
- Renders three views: the pipeline with a file count per layer, code snippets showing how each layer connects to the others, and a trace of a single request through all six layers.
- Expects a server-side backend (Django, Express, Rails, FastAPI, Go `net/http` services, and similar frameworks). Works best on backends with clear separation of concerns. Pointed at a repository with none, the run stops before it spends an LLM call.
- Known limitation, worth reading before you spend a run:
  - Layers are found by file and directory names, not by reading code, so a backend that keeps handlers and data access in files named for neither reports zero for those layers. Go services are read by the names a `net/http` service usually gives its files (`server.go`, `*_api.go`, `db.go`).

### Architecture

A five-stage pipeline ([BuildBundle](src/crawl/analyses/architecture/nodes.py), [Inventory](src/crawl/analyses/architecture/nodes.py), [TechStack](src/crawl/analyses/architecture/nodes.py), [TraceRequest](src/crawl/analyses/architecture/nodes.py), [OverviewNode](src/crawl/core/nodes.py)) that maps a multi-service system: the programs it runs, the services it rents, and the wires between them; each node's prompt is measured in [docs/prompt-anatomy.md](docs/prompt-anatomy.md#architecture):

- Overlays four sources that no single file holds together: process declarations (compose, Kubernetes manifests, `Procfile`, platform config), environment variable names from `.env` files, the union of dependencies declared across `package.json`, `go.mod`, `pyproject.toml`, and `requirements.txt`, and Terraform. `git grep` reports which files import which SDK, as proof a connection is live rather than merely configured. It records the file and the SDK name only, never the source line, since a matched constructor can hold a hardcoded token. Credential values are stripped before the bundle leaves the machine, including Kubernetes `name`/`value` env pairs, and a bundle that hit its size cap says so rather than stopping mid-file.
- Renders three views: every node sorted into four bands (run, rent, call, client), the real technology behind each box's label, and one request traced hop by hop with its variants.
- Expects a multi-service application. The run stops before it spends an LLM call only when the whole bundle is empty; a repo with no config files but some dependencies or SDK imports still proceeds, which is how the CDK case below reports `0 config files` and carries on.
- Known limitations, worth reading before you spend a run:
  - Infrastructure written in a general-purpose language is invisible. AWS CDK and Pulumi stacks are ordinary `.ts`/`.py` programs, and SAM `template.yaml` is an ordinary YAML file, so none of them are classified. A CDK repository reports `0 config files` while its stacks sit in `infra/lib/`. Tracked as `coderay-q2r.10`.
  - Credential values are stripped from the bundle before it is sent, by key name (`password`, `token`, `secret`, and similar), by connection-string position (`postgres://user:pw@host`), and for every value under a Kubernetes `Secret`. Names, service topology, images, and ports survive. This is a redactor, not a secret scanner: a credential under an unguessable key name in a file that is not a `Secret` can still get through, so treat the bundle as sensitive.
  - SDK import evidence comes from `git grep`, so it needs the target to be its own git checkout. Outside one (a tarball export, a directory inside some other repository, no git binary) the bundle, the run's stats line, and the report footer say the evidence was unavailable and that every connection is configured, not proven live.

### Interfaces

A five-stage pipeline ([FindRoutes](src/crawl/analyses/interfaces/nodes.py), [ApiMenu](src/crawl/analyses/interfaces/nodes.py), [TraceActions](src/crawl/analyses/interfaces/nodes.py), [EndpointSequence](src/crawl/analyses/interfaces/nodes.py), [OverviewNode](src/crawl/core/nodes.py)) that reads a product's API surface at three levels of zoom; each node's prompt is measured in [docs/prompt-anatomy.md](docs/prompt-anatomy.md#interfaces):

- Collects the files that declare entry points by framework convention: Rails `config/routes.rb`, Django `urls.py`, Express and Fastify routers, Next.js `pages/api/` and `app/**/route.ts`, tRPC, GraphQL, and gRPC schemas, and any Go file whose text registers handlers, since Go has no route-file name. Manifests and aggregators are read first, so a size cap trims single handlers rather than the map.
- Renders four views: every endpoint grouped by feature and sized against the biggest group, a short tour of the groups that say the most about the product, one user gesture traced across service lanes, and a message-by-message sequence diagram of a single endpoint. The tour is omitted rather than rendered empty when the model writes none.
- Expects a web API. Pointed at a repository with no surface files, the run stops before it spends an LLM call.
- Known limitation, worth reading before you spend a run:
  - When the model's endpoint pick cannot be read, the sequence diagram falls back to the largest route file, preferring a Next.js `pages/api/` handler where there is one, and the card names the file it was drawn from and the named files that went unread. If nothing readable is left, the diagram is written from the route list alone and its `file:line` references are the model's inference; the card says so rather than reading like a grounded one.

### Schema

A six-stage pipeline ([FindSchema](src/crawl/analyses/schema/nodes.py), [SchemaTour](src/crawl/analyses/schema/nodes.py), [TraceFlows](src/crawl/analyses/schema/nodes.py), [TableDeepDive](src/crawl/analyses/schema/nodes.py), [MigrationActs](src/crawl/analyses/schema/nodes.py), [OverviewNode](src/crawl/core/nodes.py)) that reads a database schema as a map of the business; each node's prompt is measured in [docs/prompt-anatomy.md](docs/prompt-anatomy.md#schema):

- Finds the schema by convention in priority order: Prisma `schema.prisma`, Rails `db/schema.rb`, a dumped `schema.sql`, the Django and SQLAlchemy `models.py` files concatenated, or, for a Go service that migrates in code, the DDL inside its `.go` string literals. `--schema path/to/file` overrides the search. The schema goes into every deep-dive batch, so a total size budget caps how many files are included and records when it truncated.
- Renders four views: the schema told as a story with an ER diagram, one user action traced across tables, the columns and indexes of the core tables, and the migration history clustered into product eras.
- The deep dive reviews four tables per LLM call rather than all at once, which is why this analysis does not raise the output-token ceiling the way the others do.
- The migration section is skipped, with a note saying so, when fewer than four migrations are found. That is a real finding about the repository rather than a gap in the report, so it stays on the page.
- Expects a schema. Pointed at a repository with none, the run stops before it spends an LLM call and tells you to try `--schema`.

### Git history

A five-stage pipeline ([FetchHistory](src/crawl/analyses/git_history/nodes.py), [NameEras](src/crawl/analyses/git_history/nodes.py), [ProfileEras](src/crawl/analyses/git_history/nodes.py), [Graveyard](src/crawl/analyses/git_history/nodes.py), [OverviewNode](src/crawl/core/nodes.py)) that reads a product's story out of its commit log; each node's prompt is measured in [docs/prompt-anatomy.md](docs/prompt-anatomy.md#git-history):

- Compresses the whole history into a directory-by-month survey, then asks the model to name three to five eras from it. Each era is then profiled one at a time, in order, so a later era can be contrasted with the ones before it.
- The graveyard reads the biggest deletions: the features the team built and later removed. It skips vendored and build churn so `node_modules/` does not bury the real ones. `--max-graves` and `--grave-min-files` tune it.
- Builds its page from structured data rather than markdown blobs, so it ships its own renderer instead of the shared card engine.
- Needs a git checkout. Pointed at a directory that is not one, `git log` fails and the run stops with git's own message.

### Product intent

A five-stage pipeline ([FetchRepo](src/crawl/analyses/product_intent/nodes.py), [PainScene](src/crawl/analyses/product_intent/nodes.py), [VariantSentence](src/crawl/analyses/product_intent/nodes.py), [CompetitivePositioning](src/crawl/analyses/product_intent/nodes.py), [SurprisesAndAbsences](src/crawl/analyses/product_intent/nodes.py)) that reverse-engineers the product story from the source; each node's prompt is measured in [docs/prompt-anatomy.md](docs/prompt-anatomy.md#product-intent):

- Writes the pain scene a user is in before the product exists, and the one-sentence "It's X, but Y" variant that passes the reproduce-it test.
- Positions the product against its real competitors in a side-by-side table, with what it gives up, what it gets, and why incumbents cannot copy the move.
- Lists what is surprisingly present in the code and what is missing on purpose, each read as a bet.
- `--include` and `--exclude` take `.gitignore`-style patterns to narrow the crawl. The crawl keeps whole files until a fixed budget is spent and says how many it dropped.
- Ships its own renderer, like git-history. Text-only: the port source's generated illustration is not included.

### A note on what leaves your machine

Every analysis sends repository content to an LLM provider. Three rules hold across all of them:

- Files discovered by the crawl are read only if they resolve inside the target repository, so a checked-in symlink pointing at `~/.aws/credentials` is refused rather than read.
- `product-intent` sends whole source files to the model, up to a fixed budget, in directory order rather than by LLM selection as the tour does. The crawler's skip list applies, so credential-named files (`.env*`, `*.pem`, `secrets.yml`, and the rest) are never read; a key pasted inline in `config.py` still goes.
- `git-history` sends commit diffs to the model. The body of a credential-bearing file (`.env*`, `*.pem`, `terraform.tfvars`, and the rest of the crawler's skip list) is stripped from those diffs first, while its path and the `--stat` line stay, since a secret being deleted is itself worth reporting.
- The `architecture` bundle strips credential values by key name, by position in a connection string, from Kubernetes `name`/`value` env pairs, and from every value in a Kubernetes `Secret`. This is a redactor, not a secret scanner: a credential under an unguessable key name in a file that is not a `Secret` can still get through.
- `crawl schema --schema <path>` is exempt from the containment rule, because that path is yours rather than the repository's.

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

crawl estimate-token-usage tour path/to/repo  # what a run would read, before paying for one
```

Every analysis takes `--out <dir>` to choose where the report goes. Without it, the report lands in `output/<repo-name>-<analysis>/` under the current directory; the tour names its directory `output/<repo-name>-<style>-tour/` so two styles of the same repo do not overwrite each other. The full flag list is under "Every flag" below.

### Which analysis do I want?

Two of these share a word and read different things.

`crawl tour --instructions architecture-review` and `crawl architecture` are different pipelines. The tour picks around twenty source files, extracts the abstractions from them, and writes one chapter per abstraction; the `architecture-review` style tells the model to write those chapters for a tech lead, naming the design decision behind each abstraction, the alternatives not taken, what breaks under load, and where the debt is. It is about one codebase's internal design, read from its source. `crawl architecture` reads compose files, Kubernetes manifests, `.env` variable names, dependency manifests and Terraform, and draws the system map: what the repository runs, what it rents, and the wires between them, with one request traced hop by hop. It reads almost no application code.

So: to learn how a service is put together inside, run the tour with the style that fits the reader. To learn what a system talks to and how a request crosses it, run `architecture`. The same line separates the other tour styles from the dedicated analyses:

| You want to know | Run |
| --- | --- |
| How the code is organised, explained to someone new to it | `crawl tour` |
| The design decisions inside one codebase and what they cost | `crawl tour --instructions architecture-review` |
| Where the trust boundaries and validation gaps are in the code | `crawl tour --instructions security-audit` |
| What to touch first, and what to leave alone, in the first week | `crawl tour --instructions onboarding-guide` |
| Which services, databases and third parties a system is wired to | `crawl architecture` |
| How one HTTP request moves through the server's layers | `crawl backend` |
| What the API exposes, grouped by feature, with one endpoint drawn message by message | `crawl interfaces` |
| What the database tables say about the business, and how they got that way | `crawl schema` |
| How the product changed over time, and which features were built and removed | `crawl git-history` |
| What problem the product solves, for whom, and against what | `crawl product-intent` |

The tour styles all read the same selected source files; they differ in who the chapters are written for. The six dedicated analyses each read a different part of the repository, and most stop before spending an LLM call when that part is not there.

If a run fails partway through (a bad LLM response after retries, a network error, a fault while writing the report) or you interrupt it with Ctrl-C, whatever the pipeline had produced is written to `run_state.json` in the output directory, so you can see how far it got without rerunning the whole pipeline. Every analysis writes each result it had finished, the tour's completed chapters included, leaving out the source it read and anything it can recompute without the model, and a later successful run removes the file.

A successful run writes `manifest.json` beside the report: which files from the repo the prompts carried (for `git-history`, which commits' subjects and diffs), the provider and model called live, how many prompts the local response cache answered without a call, and when. Repo content leaves the machine on a live run; this is the record of what did.

Example output:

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

| Analysis | Flag | What it does |
| --- | --- | --- |
| all | `--out <dir>` | Where to write the report. Default: `output/<repo-name>-<analysis>/` under the current directory (`output/<repo-name>-<style>-tour/` for the tour). |
| all but `git-history` | `--codebase-budget <chars>` | Characters of repository text sent to the model. Default: the `CODEBASE_BUDGET` environment variable, else the analysis's own: 1,000,000 for `tour`, 900,000 for `interfaces`, 650,000 for `backend` and `product-intent`, 600,000 for `schema`, 500,000 for `architecture`. See "Send the model more of the code". |
| `tour` | `--instructions <style>` | Which of the four output styles the chapters are written in. Default `beginner-tutorial`. |
| `schema` | `--schema <path>` | Path to the schema file, relative to the repo, overriding autodetect. |
| `product-intent` | `--include <pattern>` | `.gitignore`-style pattern: keep only matching paths. Repeatable. |
| `product-intent` | `--exclude <pattern>` | `.gitignore`-style pattern: drop matching paths. Repeatable. |
| `git-history` | `--max-graves <n>` | How many killed features to dig up. Default 6. |
| `git-history` | `--grave-min-files <n>` | A deletion counts as a killed feature at this many files. Default 8. |
| `git-history` | `--profile-max-commits <n>` | Cap on commits sampled into one era's profile prompt. Default 400. |
| `git-history` | `--profile-diff-chars <n>` | Cap on characters per landmark diff in a profile prompt. Default 2,500. |

`estimate-token-usage <analysis>` accepts the same flags as the analysis it sizes, except `--out`, and its estimate moves with them: a `git-history` run with `--profile-diff-chars 50000` sends twenty times the diff text, and the estimate says so.

## Estimate cost before you run it

```bash
crawl estimate-token-usage tour path/to/repo
```

Runs only an analysis's crawl step, the filesystem walk that decides what a real run would send, then sizes the prompts that crawl would fill. No network call, no API key, nothing written to disk. It works for every analysis:

```text
tour: /Users/you/code/beads

  Source files found                 3,289
  Read into the selection pass       1,250
  Dropped before the model saw them  2,039

  NOTE: 2,039 of 3,289 source files never reach the file-selection prompt:
        it holds 1,250 at 800 chars each. The model cannot pick a file it
        never saw.

  Model:           anthropic/claude-sonnet-5
  Codebase budget: 650,000 chars
  Input tokens:    1,483,080 to 2,357,727
  Output tokens:   up to 425,984 (worst case: every call hits the cap)
  Cost:            $2.9662 to $8.9753

  Prompt                          calls     tokens each
    select-files.md                     1       259,681
    identify-abstractions.md            1       174,473
    analyze-relationships.md            1       174,277
    write-chapter.md              5 to 10       174,929

  NOTE: the codebase bundle is built from files the model picks; this sizes
        it from every readable file up to the budget, which overstates it
        (coderay-3le)

  NOTE: one call per chapter; identify-abstractions.md asks for 5 to 10
        abstractions

  This estimate does not account for prompt caching: a run reuses the same
  text across calls, so the real cost is often under the low end.
```

The low end of the cost range assumes zero output tokens; the high end assumes every call hits the configured max-output limit. Treat the high end as a worst case rather than a typical cost. If the selected model has no pricing entry, the cost line reads `unknown` instead of a number. With no API key set at all, the command still answers, against an assumed model it names on the `Model` line.

A count the model decides prints as a range. The chapter count, the era count in `git-history`, and the batch count in `schema` are each bounded by the prompt that asks for them, so the range is read out of the repository rather than guessed. `docs/prompt-anatomy.md` shows where every one of these numbers comes from.

The tour's codebase figure is modelled rather than measured. A run bundles the files the model picks, and which those are is not knowable without asking it, so the mean previewed file stands in for one. Against five recorded runs the corrected figure landed between 0.7x and 2.3x the real bundle (coderay-3le). The input-ceiling check uses the most a run could send instead, since a guard that predicts a refusal must not read low.

The estimate cannot account for prompt caching, since it never makes a real LLM call. A real run reuses the same codebase text across the Analyze, Relate, and WriteChapters calls, so part of what the estimate treats as full-price input ends up billed as cheaper cache reads. On a repo where caching kicks in heavily, the cost reported after a real run can come in below this estimate's low end.

A real run prints a `Session` summary at the end with the actual token counts and cost, based on the usage each LLM call reported.

### What the crawl reads, in three steps

A tour analyses a small selection of a repository. It arrives at that selection in three steps. The report above shows the first two.

| Step                    | Files | What decides it                                                                                            |
| ----------------------- | ----- | ---------------------------------------------------------------------------------------------------------- |
| 1. The walk             | 3,289 | Source extension, not in a skipped directory, under 500 KB                                                 |
| 2. The preview manifest | 1,250 | The first 800 chars of each file, until a 1,000,000-char budget is spent                                   |
| 3. The selection        | ~50   | The LLM picks from the manifest; those files are read whole. Needs a model, so the preview stops before it |

Step 1 counts what the crawler kept. [`list_files`](src/crawl/core/files.py) drops unrecognised extensions, skipped directories (`node_modules`, `.git`, `dist`, vendored trees), and files over 500 KB before it returns. `Source files found` is the count that survives all three filters, so it runs well below the file count of the folder itself.

To ask the model which files matter, `SmartCrawl.prep` in [`src/crawl/analyses/tour/nodes.py`](src/crawl/analyses/tour/nodes.py) builds one block of text holding the first 800 characters of each file, enough to show the imports, the class names, and the opening docstring. That block fills the `{manifest}` slot in [`src/crawl/analyses/tour/prompts/select-files.md`](src/crawl/analyses/tour/prompts/select-files.md) and goes out as the selection prompt. It lives in memory for the length of that one call.

> Two different things share the word "manifest" here. The preview manifest above is the text the model chooses from. The `manifest.json` a successful run writes beside its report is a separate file, written afterwards, recording which repo files the prompts carried. The preview manifest never reaches disk.

Step 2 drops files by their position in the walk. `list_files` walks depth-first with directory names and filenames sorted, and the manifest takes the first 1,250 in that order and stops. The files that fall out are the ones whose paths sort last. A repo with a large `vendor/` tree can spend its whole manifest before the walk reaches `src/`.

A large drop can still be fine. If those 2,039 files are fixtures and generated clients, the tour loses nothing by skipping them. The count is there so you can check that before the chapters are written.

Step 3 asks for a number of files and does not enforce it. The prompt requests `min(50, max(20, manifest_files // 20))` files "or fewer", which is 5% of the manifest, floored at 20 and capped at 50. Nothing checks how many come back. `--codebase-budget` is what bounds this step: it reads the chosen files whole until its character budget is spent and drops the rest.

`--codebase-budget` leaves the first two numbers alone. It caps step 3. The manifest budget behind step 2 has no command-line flag, and neither does the selection target. `tour` takes no `--include`/`--exclude` either. On an oversized repo, point the command at a subdirectory.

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
| `git-history`    | commits, bulk additions, bulk deletions                              |

`product-intent` is the only crawler that tracks a clean included/dropped/unreadable triple. Printing those three everywhere would report numbers the other crawlers never computed.

A `NOTE:` line appears whenever the counts alone would mislead. There are four cases: a budget that capped text instead of dropping files, a file named but never read (`--schema` pointed at a missing path), a shallow clone whose commit count covers part of the history, and a crawl that found nothing. In that last case the preview reports zero and says the real run stops there, using the same words the run itself would print.

### Send the model more of the code

The tour sends the model the files it selected, whole, until 1,000,000 characters are spent, and drops the rest. `estimate-token-usage` shows that cap in its `Codebase budget` line. Raise it with a flag or an environment variable; the flag wins when both are set:

```bash
crawl tour path/to/repo --codebase-budget 2000000
CODEBASE_BUDGET=2000000 crawl tour path/to/repo
```

The budget caps how many whole files reach the model. It never trims a file part way, so a higher budget means more files in the prompt, and a larger prompt on every call that carries the codebase. Run `estimate-token-usage` with the new value first to see the cost.

This budget applies to step 3 above, the files the model already chose. It does not widen the manifest the model chooses _from_; if `estimate-token-usage` reports a large `Dropped before the model saw them`, raising this will not recover those files.

### Pricing overrides

Built-in pricing covers the default model for each provider. For any other model, crawl prompts you once, interactively, for $/1M token pricing, and saves it to `~/.config/crawl/pricing.json`. That file is yours to edit directly; an entry there always takes priority over the built-in pricing table. Format:

```json
{
  "openai:gpt-6-preview": {
    "input": 3.0,
    "output": 15.0,
    "cache_read": 0.3,
    "cache_write": 0.0
  }
}
```

## How it works

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 420}}}%%
flowchart TD
    repo[("target repository")]
    crawl["<b>SmartCrawl</b> &nbsp;·&nbsp; asks the model which ~0.1-2% of files matter"]
    extract["<b>ExtractGraph</b> &nbsp;·&nbsp; parses their imports into symbol_graph, no model call"]
    analyze["<b>Analyze</b> &nbsp;·&nbsp; names 5-10 abstractions and a learning order"]
    relate["<b>Relate</b> &nbsp;·&nbsp; draws the edges, each EXTRACTED from an import or INFERRED"]
    write["<b>WriteChapters</b> &nbsp;·&nbsp; one chapter at a time, prior chapters as context"]
    out[("index.html + one file per chapter")]

    repo -->|"every source file, 800 chars each"| crawl
    crawl -->|"the selected files, whole"| extract
    extract -->|"files + symbol_graph"| analyze
    analyze -->|"abstractions + order"| relate
    relate -->|"relationships"| write
    write --> out

    classDef llm fill:#ede9fe,stroke:#6d28d9,color:#111
    classDef local fill:#e5e7eb,stroke:#4b5563,color:#111,stroke-dasharray:4 3
    classDef io fill:#fff,stroke:#9ca3af,color:#111
    class crawl,analyze,relate,write llm
    class extract local
    class repo,out io
```

Purple boxes call the model once each, WriteChapters once per chapter; the dashed grey box does not call it at all. The labels on the arrows are what each node hands to the next through `shared`.

1. **SmartCrawl.** Two phases. First, filter files by extension and skip obvious noise (`tests/`, `docs/`, lock files, anything over 500 KB). Then build a preview manifest holding the first 800 characters of each remaining file, and ask the LLM to select the roughly 0.1-2% of files that matter most, using the selection rules in [`src/crawl/analyses/tour/prompts/select-files.md`](src/crawl/analyses/tour/prompts/select-files.md).
2. **ExtractGraph.** No LLM call: deterministically parses each selected file's imports (Python/JS/TS/Go) into `symbol_graph`, the edges Relate later checks against.
3. **Analyze.** One LLM call. Returns a YAML list of 5-10 abstractions, each with a short description, plus a suggested learning order.
4. **Relate.** One LLM call. Returns the relationships (edges) between those abstractions, each tagged `EXTRACTED` (backed by a real import edge between the abstractions' files, Python/JS/TS/Go only) or `INFERRED` (LLM judgment). The mermaid diagram in `index.html` draws `EXTRACTED` edges solid, `INFERRED` edges dashed.
5. **WriteChapters.** Not batched. Writes chapters one at a time, in learning order, passing every previously written chapter forward as context. This keeps the chapters consistent with each other instead of reading like unrelated pages.

WriteChapters runs sequentially on purpose: running it in parallel would lose the cross-chapter context that keeps the tour coherent.

## Example output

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

[CONTRIBUTING.md](CONTRIBUTING.md) covers the rest: what the test suite holds and how to regenerate its fixtures, the scripts for measuring prompts and checking a refactor moved nothing, the conventions a change has to follow, what CI checks and what it does not, and how work is tracked.
