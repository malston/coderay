# The eight analyses

Eight analyses, each implemented as a [PocketFlow](https://github.com/The-Pocket/PocketFlow) workflow:

## Which analysis do I want?

Two of these share a word and read different things.

`crawl tour --instructions architecture-review` and `crawl architecture` are different pipelines. The tour picks around twenty source files, extracts the abstractions from them, and writes one chapter per abstraction; the `architecture-review` style tells the model to write those chapters for a tech lead, naming the design decision behind each abstraction, the alternatives not taken, what breaks under load, and where the debt is. It is about one codebase's internal design, read from its source. `crawl architecture` reads compose files, Kubernetes manifests, `.env` variable names, dependency manifests and infrastructure-as-code, and draws the system map: what the repository runs, what it rents, and the wires between them, with one request traced hop by hop. It reads almost no application code.

So: to learn how a service is put together inside, run the tour with the style that fits the reader. To learn what a system talks to and how a request crosses it, run `architecture`. The same line separates the other tour styles from the dedicated analyses:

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

The tour styles all read the same selected source files; they differ in who the chapters are written for. The seven dedicated analyses each read a different part of the repository. Every analysis, the tour included, stops before spending an LLM call when it finds nothing to read. With `--propose-patterns`, `backend`, `interfaces` and `schema` make one call first, to ask the model where to look.

### Pointing an analysis at a subdirectory

You can point any analysis but `git-history` at a subdirectory of a larger repository. It then reads only that directory. Both the estimate and the run print a note naming the Python, JavaScript, TypeScript and Go imports there that reach sibling code the analysis will not see. A Go import that reaches a sibling module only through a `replace` directive is not named. `git-history` stops and asks for the repository root.

## Tour

A five-stage pipeline ([SmartCrawl](../src/crawl/analyses/tour/nodes.py), [ExtractGraph](../src/crawl/analyses/tour/nodes.py), [Analyze](../src/crawl/analyses/tour/nodes.py), [Relate](../src/crawl/analyses/tour/nodes.py), [WriteChapters](../src/crawl/analyses/tour/nodes.py)); each node's prompt is measured in [docs/prompt-anatomy.md](prompt-anatomy.md#tour):

- [`src/crawl/analyses/tour/`](../src/crawl/analyses/tour/) -- the multi-chapter analysis. SmartCrawl, Analyze, and Relate parse structured YAML output and retry on a bad response (`crawl.core.yaml_call`); WriteChapters calls the LLM directly and retries via PocketFlow's own `Node(max_retries=3)`.
- [`src/crawl/analyses/tour/prompts/`](../src/crawl/analyses/tour/prompts/) -- the prompt template each stage sends to the LLM, one file per stage.
- [`src/crawl/analyses/tour/instructions/`](../src/crawl/analyses/tour/instructions/) -- the four output [styles](#styles), one file each.
- [`skill/CODEBASE-TOUR.md`](../skill/CODEBASE-TOUR.md) -- the analysis packaged as an agent skill.

### How the tour runs

![How the tour runs](images/tour-flow.svg)

Purple boxes call the model once each, WriteChapters once per chapter; the dashed gray box does not call it at all. The labels on the arrows are what each node hands to the next through `shared`.

1. **SmartCrawl.** Two phases. First, filter files by extension and skip obvious noise (`tests/`, `docs/`, lock files, anything over 500 KB). Then build a preview manifest holding the first 800 characters of each remaining file, with recognized credentials blanked before the cut, and ask the LLM to select the 20 to 50 files that matter most (5% of the files in the manifest, held between those bounds), using the selection rules in [`src/crawl/analyses/tour/prompts/select-files.md`](../src/crawl/analyses/tour/prompts/select-files.md). `--include` and `--exclude` narrow that first filter with `.gitignore`-style patterns, so they move the pool the manifest is cut from and therefore what the model may pick. They do not reach the `--codebase-budget` cut that assembles the selected files afterwards, which acts on files the model has already picked; [docs/estimate-token-usage.md](estimate-token-usage.md) sizes both.
2. **ExtractGraph.** No LLM call: deterministically parses each selected file's imports (Python/JS/TS/Go) into `symbol_graph`, the edges Relate later checks against.
3. **Analyze.** One LLM call. Returns a YAML list of 5-10 abstractions, each with a short description, plus a suggested learning order.
4. **Relate.** One LLM call. Returns the relationships (edges) between those abstractions, each tagged `EXTRACTED` (backed by a real import edge between the abstractions' files, Python/JS/TS/Go only) or `INFERRED` (LLM judgment). The mermaid diagram in `index.html` draws `EXTRACTED` edges solid, `INFERRED` edges dashed.
5. **WriteChapters.** Not batched. Writes chapters one at a time, in learning order, passing the three most recent chapters forward as context (`CHAPTER_CONTEXT_WINDOW` in `nodes.py`). This keeps the chapters consistent with each other instead of reading like unrelated pages.

WriteChapters runs sequentially on purpose: running it in parallel would lose the cross-chapter context that keeps the tour coherent.

### Styles

`--instructions` picks who the chapters are written for:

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

Each style is one file in `src/crawl/analyses/tour/instructions/`. It names a reader, then gives rules for what to look for in the code on that reader's behalf and how to write it back to them. Its text fills the `{instructions}` slot at the end of every chapter prompt, after the abstraction, the recent chapters, the chapter list and the codebase. It never reaches SmartCrawl, Analyze or Relate, so the abstractions, order and relationships are identical across styles and only the chapter text changes.

### Terms

The tour has a vocabulary of its own, and the code and prompts use these words in these senses.

- **Abstraction**: one of the 5-10 core concepts Analyze identifies in the target codebase (a class, a pattern, a subsystem). Has a name, a description, and the files it lives in. Not "concept" or "topic".
- **Order**: the sequence the abstractions are taught in. Analyze returns it as `learning_order` beside the abstractions themselves; Relate does not change it. Chapters are written and numbered in this sequence.
- **Relationship**: a directed edge between two abstractions (`from`, `to`, `label`), found by Relate and tagged `EXTRACTED` or `INFERRED`. Rendered as the tour's architecture diagram.
- **Chapter**: the file written for one abstraction: `{name, filename, content}`. Exactly one per abstraction, placed in order. Not "section", "page" or "tutorial": only the `beginner-tutorial` style produces a tutorial, and the other three produce a review, an audit and an onboarding guide.
- **Style** (`--instructions`): the reader a tour's chapters are written for, one of the four under [Styles](#styles).
- **Manifest**: the preview SmartCrawl shows the model for file selection: every candidate file's path with its first 800 characters, each with an index. When candidates exceed `preview_budget`, the manifest is cut to the first N in directory-walk order, a plain prefix cut rather than a relevance ranking, so a file past the cutoff is never selected however important it is. `estimate-token-usage` reports how many fell past it.
- **Narrative continuity**: a property of how a chapter was written rather than of the chapter itself: whether its prompt carried the prose of the chapters before it, so it can refer back to them. WriteChapters gives every chapter the three most recent. A chapter written without it is still a chapter; it just cannot reference what came before.
- **Tour**: the full output for one repository and one style: an index page (summary, architecture diagram, chapter list) plus one chapter per abstraction. Two tours of the same repository under different styles are independent, with separate output directories and no shared state.

## Backend

A five-stage pipeline ([BuildBundle](../src/crawl/analyses/backend/nodes.py), [Pipeline](../src/crawl/analyses/backend/nodes.py), [LayerCode](../src/crawl/analyses/backend/nodes.py), [Trace](../src/crawl/analyses/backend/nodes.py), [OverviewNode](../src/crawl/core/nodes.py)) that maps a server-side backend into six layers (route, middleware, handler, service, database, response) and shows the request flow through them; each node's prompt is measured in [docs/prompt-anatomy.md](prompt-anatomy.md#backend):

- Builds a bundle describing the repository structure at each layer.
- Renders three views: the pipeline with a file count per layer, code snippets showing how each layer connects to the others, and a trace of a single request through all six layers.
- `--include` and `--exclude` take `.gitignore`-style patterns. They narrow the walk itself, so a file left out leaves the per-layer counts too: the pipeline view then reports the layers of the filtered repository, not of the whole one.
- Expects a server-side backend (Django, Express, Rails, FastAPI, Go `net/http` services, and similar frameworks). Works best on backends with clear separation of concerns. Pointed at a repository with none, the run stops before it spends an LLM call.
- Known limitation, worth reading before you spend a run:
  - Layers are found by file and directory names, not by reading code, so a backend that keeps handlers and data access in files named for neither reports zero for those layers. Go services are read by the names a `net/http` service usually gives its files (`server.go`, `*_api.go`, `db.go`).
- [`skill/BACKEND.md`](../skill/BACKEND.md) -- the analysis packaged as an agent skill.

## Architecture

A five-stage pipeline ([BuildBundle](../src/crawl/analyses/architecture/nodes.py#L36-L41), [Inventory](../src/crawl/analyses/architecture/nodes.py), [TechStack](../src/crawl/analyses/architecture/nodes.py), [TraceRequest](../src/crawl/analyses/architecture/nodes.py), [OverviewNode](../src/crawl/core/nodes.py)) that maps a multi-service system: the programs it runs, the services it rents, and the wires between them; each node's prompt is measured in [docs/prompt-anatomy.md](prompt-anatomy.md#architecture):

- Overlays four sources that no single file holds together: process declarations (compose, Kubernetes manifests, `Procfile`, platform config), environment variable names from `.env` files, the union of dependencies declared across `package.json`, `go.mod`, `pyproject.toml`, and `requirements.txt`, and infrastructure-as-code in six formats: Terraform, AWS CDK, Pulumi, AWS SAM, CloudFormation and the Serverless Framework. The report names which of them it found, and when it found none it names the ones it looked for, because a repository with no infrastructure-as-code reads as one that deploys to a managed platform outside its own control. `git grep` reports which files import which SDK, as proof a connection is live rather than merely configured. It records the file and the SDK name only, never the source line, since a matched constructor can hold a hardcoded token. A bundle that hit its size cap says so rather than stopping mid-file.
- Renders three views: every node sorted into four bands (run, rent, call, client), the real technology behind each box's label, and one request traced hop by hop with its variants.
- Expects a multi-service application. The run stops before it spends an LLM call only when the whole bundle is empty; a repo with no config files but some dependencies or SDK imports still proceeds.
- Known limitations, worth reading before you spend a run:
  - A CDK or Pulumi PROGRAM is found by convention from its marker file's directory, because no rule over paths can tell a stack from any other `.ts` module: `bin/`, `lib/`, `stacks/` and `src/` under a `cdk.json`, and the entry point beside a `Pulumi.yaml`. A project laid out some other way contributes its marker file alone. At the repository root the search narrows further, since `src/` there is the application. The report always names which formats it found, so a partial match is legible rather than silent.
  - Recognized credentials are blanked before the bundle is sent. Names, service topology, images and ports survive. Some credentials can still get through, so treat the bundle as sensitive. [What is blanked](#what-is-blanked) has the rules and their limits.
  - SDK import evidence comes from `git grep`, so it needs the target to be its own git checkout. Outside one (a tarball export, a directory inside some other repository) the bundle, the run's stats line, and the report footer say the evidence was unavailable and that every connection is configured, not proven live.
- [`skill/ARCHITECTURE.md`](../skill/ARCHITECTURE.md) -- the analysis packaged as an agent skill.

## Interfaces

A five-stage pipeline ([FindRoutes](../src/crawl/analyses/interfaces/nodes.py), [ApiMenu](../src/crawl/analyses/interfaces/nodes.py), [TraceActions](../src/crawl/analyses/interfaces/nodes.py), [EndpointSequence](../src/crawl/analyses/interfaces/nodes.py), [OverviewNode](../src/crawl/core/nodes.py)) that reads a product's API surface at three levels of zoom; each node's prompt is measured in [docs/prompt-anatomy.md](prompt-anatomy.md#interfaces):

- Collects the files that declare entry points by framework convention: Rails `config/routes.rb`, Django `urls.py`, Express and Fastify routers, Next.js `pages/api/` and `app/**/route.ts`, tRPC, GraphQL, and gRPC schemas, and any Go file whose text registers handlers, since Go has no route-file name. Manifests and aggregators are read first, so a size cap trims single handlers rather than the map.
- Renders four views: every endpoint grouped by feature and sized against the biggest group, a short tour of the groups that say the most about the product, one user gesture traced across service lanes, and a message-by-message sequence diagram of a single endpoint. The tour is omitted rather than rendered empty when the model writes none.
- Expects a web API. Pointed at a repository with no surface files, the run stops before it spends an LLM call.
- Known limitation, worth reading before you spend a run:
  - When the model's endpoint pick cannot be read, the sequence diagram falls back to the largest route file, preferring a Next.js `pages/api/` handler where there is one, and the card names the file it was drawn from and the named files that went unread. If nothing readable is left, the diagram is written from the route list alone and its `file:line` references are the model's inference; the card says so rather than reading like a grounded one.
  - When the diagram itself cannot be drawn, because the model's reply was cut off, its prompt was too large, or the reply to the last of three tries was empty or had no diagram in it, the run finishes without it. The card and the footer say so, the card gives the reason, and the other sections are not affected. A network or login error still stops the run.
- [`skill/INTERFACES.md`](../skill/INTERFACES.md) -- the analysis packaged as an agent skill.

## Schema

A six-stage pipeline ([FindSchema](../src/crawl/analyses/schema/nodes.py), [SchemaTour](../src/crawl/analyses/schema/nodes.py), [TraceFlows](../src/crawl/analyses/schema/nodes.py), [TableDeepDive](../src/crawl/analyses/schema/nodes.py), [MigrationActs](../src/crawl/analyses/schema/nodes.py), [OverviewNode](../src/crawl/core/nodes.py)) that reads a database schema as a map of the business; each node's prompt is measured in [docs/prompt-anatomy.md](prompt-anatomy.md#schema):

- Finds the schema by convention in priority order: Prisma `schema.prisma`, Rails `db/schema.rb`, a dumped `schema.sql`, the Django and SQLAlchemy `models.py` files concatenated, or, for a Go service that migrates in code, the DDL inside its `.go` string literals. `--schema path/to/file` overrides the search. The schema goes into every deep-dive batch, so a total size budget caps how many files are included and records when it truncated.
- Renders four views: the schema told as a story with an ER diagram, one user action traced across tables, the columns and indexes of the core tables, and the migration history clustered into product eras.
- The deep dive reviews four tables per LLM call rather than all at once, which is why this analysis does not raise the output-token ceiling the way the others do.
- The migration section is skipped, with a note saying so, when fewer than four migrations are found. That is a real finding about the repository rather than a gap in the report, so it stays on the page.
- Expects a schema. Pointed at a repository with none, the run stops before it spends an LLM call and tells you to try `--schema`.
- [`skill/SCHEMA.md`](../skill/SCHEMA.md) -- the analysis packaged as an agent skill.

## Git history

A five-stage pipeline ([FetchHistory](../src/crawl/analyses/git_history/nodes.py), [NameEras](../src/crawl/analyses/git_history/nodes.py), [ProfileEras](../src/crawl/analyses/git_history/nodes.py), [Graveyard](../src/crawl/analyses/git_history/nodes.py), [OverviewNode](../src/crawl/core/nodes.py)) that reads a product's story out of its commit log; each node's prompt is measured in [docs/prompt-anatomy.md](prompt-anatomy.md#git-history):

- Compresses the whole history into a directory-by-month survey, then asks the model to name three to five eras from it. Each era is then profiled one at a time, in order, so a later era can be contrasted with the ones before it.
- The graveyard reads the biggest deletions: the features the team built and later removed. It skips vendored and build churn so `node_modules/` does not bury the real ones. `--max-graves` and `--grave-min-files` tune it.
- Builds its page from structured data rather than markdown blobs, so it ships its own renderer instead of the shared card engine.
- Needs a git checkout. Pointed at a directory that is not one, `git log` fails and the run stops with git's own message.
- [`skill/GIT-HISTORY.md`](../skill/GIT-HISTORY.md) -- the analysis packaged as an agent skill.

## Product intent

A five-stage pipeline ([FetchRepo](../src/crawl/analyses/product_intent/nodes.py), [PainScene](../src/crawl/analyses/product_intent/nodes.py), [VariantSentence](../src/crawl/analyses/product_intent/nodes.py), [CompetitivePositioning](../src/crawl/analyses/product_intent/nodes.py), [SurprisesAndAbsences](../src/crawl/analyses/product_intent/nodes.py)) that reverse-engineers the product story from the source; each node's prompt is measured in [docs/prompt-anatomy.md](prompt-anatomy.md#product-intent):

- Writes the pain scene a user is in before the product exists, and the one-sentence "It's X, but Y" variant that passes the reproduce-it test.
- Positions the product against its real competitors in a side-by-side table, with what it gives up, what it gets, and why incumbents cannot copy the move.
- Lists what is surprisingly present in the code and what is missing on purpose, each read as a bet.
- `--include` and `--exclude` take `.gitignore`-style patterns to narrow the crawl. The crawl keeps whole files until a fixed budget is spent and says how many it dropped.
- Ships its own renderer, like git-history. Text-only: the port source's generated illustration is not included.
- [`skill/PRODUCT-INTENT.md`](../skill/PRODUCT-INTENT.md) -- the analysis packaged as an agent skill.

## Rules

A five-stage pipeline ([FetchCode](../src/crawl/analyses/rules/nodes.py), three [ExtractRules](../src/crawl/analyses/rules/nodes.py) lens passes, [VerifyRules](../src/crawl/analyses/rules/nodes.py), then the shared overview) that mines the business rules out of the code into Given/When/Then cards:

- Reads programming-language source only, tests left out, whole files under `--codebase-budget`. `--include` and `--exclude` aim it at the domain modules.
- Asks three times over the same cached bundle, once per lens: calculations; validations and eligibility; state and lifecycle.
- Every rule names its file and quotes the lines it rests on. Crawl searches the file for that quote and computes `file:line` itself, so a citation is never the model's own number. A rule whose file was not sent or whose quote is not in it is dropped, and the report counts how many and why. No extra model call verifies anything.
- Each card carries a priority (P0 for money, regulation, data integrity or the system's central decision), a confidence, any parameters and edge cases, and a suspected defect where the code looks wrong. Every rule below High confidence is listed again with the question a subject-matter expert would need to answer.
- Modeled on the code-modernization plugin's extract-rules workflow, which uses a referee agent per rule; crawl replaces those with the quote check.

## Checked citations

`backend`, `architecture` and `interfaces` ask the model to cite files. After the last LLM pass, crawl checks every file citation in the report (a code span such as `src/api/orders.py:42`) against the repository, with no model call. One whose file is missing, that points outside the repository, or whose line range runs past the end of the file is flagged right where it appears, and the footer says how many were. Citations that resolve are left as written.

## Interactive deep-dives

Three skills have no `crawl` subcommand. Each runs in conversation inside a coding agent and checks what reading the code alone cannot, by tracing, testing or building it. They came from the book's chapter 4 agent experiments.

- [`skill/FLOW-TRACE.md`](../skill/FLOW-TRACE.md) -- traces one user-visible action end to end, hop by hop, and names the gateway function where entry points converge.
- [`skill/UNDERSTANDING-TEST.md`](../skill/UNDERSTANDING-TEST.md) -- picks one belief about the code that might be wrong, writes a small test for it and runs it.
- [`skill/BUILD-AND-RUN.md`](../skill/BUILD-AND-RUN.md) -- builds the project from source and launches it, fixing each failure at its root cause.
- [`skill/CLAUDE.md.template`](../skill/CLAUDE.md.template) -- a skeleton `CLAUDE.md` for the repository you ran them on, where their findings go. It is not coderay's own `CLAUDE.md`.

## A note on what leaves your machine

Every analysis sends repository content to the LLM provider you chose. `manifest.json` in the [report folder](output.md#the-files-in-the-report-folder) records which files or commits the prompts carried.

### What is left out

- Files discovered by the crawl are read only if they resolve inside the target repository, so a checked-in symlink pointing at `~/.aws/credentials` is refused rather than read.
- In a git checkout, files that git ignores are left out. When git cannot list them, because it is not installed, another user owns the folder or the repository is damaged, crawl stops before the first model call and says what to do. Each repository's rules hold for its own files: a submodule, or another clone inside the target, goes by its own, also when the target has no `.git` or is itself ignored. A file you name with `crawl schema --schema <path>` is read whether or not git ignores it.
- Files named like credentials (`.env*`, `*.pem`, `secrets.yml`, and the rest of the crawler's skip list) are left out. The committed templates `.env.example` and `.env.sample` are the exception, and are read like any other file.
- `architecture` reads two kinds of those files on purpose, whether or not git ignores them: `.env` files, templates included, for the names of the variables and never the values, and `.tfvars` files, with the secrets it recognizes blanked.
- `crawl schema --schema <path>` is exempt from the containment rule, because that path is yours rather than the repository's.

`product-intent` sends whole source files up to a fixed budget, in a set order rather than by LLM selection as the tour does: top-level files first, then code, then other files, then any single file over a tenth of the budget.

### What is blanked

Crawl blanks the credentials it recognizes before the text is sent, and a finished run prints how many. Two rules decide what it recognizes:

- **By format, in every analysis.** Keys and tokens in a format crawl recognizes are blanked. A password inside a URL (`postgres://user:pw@host`) counts as one, and so does the body of a PEM private key pasted into another file. In `architecture` this covers the names and versions of dependencies and the names of variables in `.env` files too.
- **By the name of the setting, in config files only.** Ordinary passwords are blanked where the setting is called `password`, `token`, `secret` or similar, Kubernetes `name`/`value` env pairs included, and so are the values in a Kubernetes `Secret`. A plain reference such as `${DB_PASSWORD}` stays, and one with anything more in it, such as a default value, is blanked. `architecture` does this in the config files it reads. The other analyses do it in Compose, Terraform and platform config files, and in YAML in folders such as `k8s/` or `charts/`, except in a `templates/` folder.

This is a redactor, not a secret scanner. It will not catch every one, so treat what is sent as sensitive:

- In any other file, an ordinary password can still be sent. `password: ...` is blanked in `docker-compose.yml` and `k8s/a.yaml`, and sent as it is from `app.py`, `application.yml` and `.env.example`.
- A credential under a setting name crawl does not know, in a file that is not a `Secret`, can still get through.
- A PGP private key block is not recognized. Nor is a very short private key, or one in pieces of under 40 characters, with more other text than key between its `BEGIN` and `END` lines.
- A key in the name of a file or folder is not blanked, except in the paths that `git-history` sends.

`git-history` sends the commit log and commit diffs, and has rules of its own:

- Blanking by format covers commit messages, author names and emails, file paths and diffs. The diff of a config file is blanked by setting name too, and the values in a Kubernetes `Secret` are blanked where the diff shows its `kind:` and `data:` lines.
- The body of a file on that same skip list, such as `terraform.tfvars`, is dropped whole. Its path and the `--stat` line stay, since a secret being deleted is itself worth reporting.
- The text `git` copies after a hunk's `@@` is left out where `git` may have cut it short.
- A diff can hide what a value is. A change that starts in the middle of a multi-line value does not show the setting name the value belongs to, and one in the middle of a private key can show neither its `BEGIN` nor its `END` line. A key with one of those two lines out of view that is also laid out in an unusual way is not recognized either.

### Text that reads like instructions

One more check runs on what is sent, with no LLM call. Lines in those files that read like instructions aimed at an AI ("ignore previous instructions", a `SYSTEM:` turn at the start of a line, chat-template tokens) are named by file and line: in the estimate's preview, as a `NOTE:` when a run writes its report, and under `instruction_shaped` in `manifest.json`. The prompts already mark repository text as data; the note tells you where to look before trusting a report. For the tour, the files whose heads went into the selection prompt are scanned whole, so a hit there may sit past what the model saw. `git-history` sends commit text rather than files, so it is not scanned, and its manifest says so under `instruction_scan`.
