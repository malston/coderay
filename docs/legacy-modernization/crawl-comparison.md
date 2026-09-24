# code-modernization plugin vs crawl

How Anthropic's `code-modernization` plugin (see `webinar-summary.md`) lines up with crawl's seven analyses. The two tools have different jobs. The plugin drives a migration end to end, inside a Claude Code session, with a person answering questions and approving a plan. Crawl reads a repo and writes a fixed report, with no conversation and no edits to the target. Only the plugin's discovery stages overlap with crawl.

## Stage by stage

| Plugin stage                                          | Closest crawl analysis                                                      | How close                                                                                                                                                                                                            |
| ----------------------------------------------------- | --------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `preflight`                                           | `estimate-token-usage` (sort of)                                            | Weak. Both run before the expensive step. Preflight checks the toolchain, the source completeness and the scope boundary, and asks the operator five questions. Crawl's estimate sizes the crawl and the token cost. |
| `assess` (inventory, debt, security)                  | `architecture`, `tour`                                                      | Partial. Crawl has no LOC or complexity inventory, no tech-debt ranking and no security findings. `architecture` covers the tech fingerprint.                                                                        |
| `assess` domain map + `ARCHITECTURE.mmd`              | `architecture` (Inventory, TechStack)                                       | Close in intent. Both group the system and draw it in Mermaid.                                                                                                                                                       |
| `map` call graph and entry points                     | `interfaces`, `backend`                                                     | Partial. `interfaces` finds entry points by framework convention, and `backend` sorts files into six request-path layers. Neither builds a module-level call graph.                                                  |
| `map` data lineage                                    | `schema`, `backend` (database layer)                                        | Partial. `schema` gives the ER diagram and the tables in each flow. There is no map of which program reads or writes which store.                                                                                    |
| `map` persona flows                                   | `backend` Trace, `architecture` TraceRequest, `interfaces` EndpointSequence | Close. Each traces one path hop by hop. The plugin traces 2 to 4 flows and names each in business language for a persona.                                                                                            |
| `extract-rules`                                       | none                                                                        | Missing. Nothing in crawl extracts business rules.                                                                                                                                                                   |
| `brief`, `transform`, `reimagine`, `uplift`, `harden` | none                                                                        | Out of scope. These plan or write code.                                                                                                                                                                              |
| `status`                                              | none                                                                        | Crawl runs are stateless, so there is nothing to track.                                                                                                                                                              |
| none                                                  | `git-history`, `product-intent`, `tour` chapters                            | The plugin has no commit-history eras, no product positioning and no narrative code tour.                                                                                                                            |

## What the plugin does that crawl doesn't

1. **Business-rule extraction with verification.** This is the biggest gap. The plugin writes Given/When/Then Rule Cards with `file:line` citations, and one agent checks each citation against the code. A two-judge panel confirms every P0 (money, regulatory, data integrity) rule, and extraction repeats until two rounds find nothing new. Crawl's closest check is schema's filter that drops invented table names. Its evidence rules (`evidence-discipline.md`) ask for citations. Crawl does check that a file the model names exists and can be read (interfaces' `read_files` and `sequence_dropped`), but never that the cited code does what the claim says.
2. **Human input as data.** Preflight's five questions go into the report verbatim, and anything unanswered is marked as an open item rather than dropped. Crawl never asks the operator anything.
3. **Scope boundary.** Preflight Check 6 finds dependencies that cross the target directory, in both directions. Crawl reports what it dropped for budget, but not what lies outside the directory it was pointed at.
4. **A per-repo extractor written by the model.** `map` has the model write `extract_topology.py` for this one codebase, keep it for audit, and emit a fixed JSON schema into a fixed viewer. Crawl does the opposite: hand-written crawlers per analysis, tested against fixtures. The plugin's approach reaches any language on day one. Crawl's is reproducible and tested. This is the main design fork between the two tools.
5. **Interactive output.** The circle-pack topology viewer has search, edge toggles and a flow walkthrough. Crawl's pages are static HTML with Mermaid diagrams.
6. **Security and debt findings.** The plugin produces CWE-tagged findings, a ranked debt top 10, and COCOMO as a relative size index. Crawl redacts secrets but reports no vulnerabilities.
7. **Multi-agent fan-out.** The plugin uses the Workflow tool with a loop that runs until results stop changing, plus adversarial checking. Crawl uses fixed PocketFlow node chains, one LLM call per node or batch.

## What crawl does that the plugin doesn't

1. **Secrets are redacted before any prompt sees them.** `crawl.core.redact.redact_for_path` runs at every file-read seam, so a credential never reaches the model. The plugin relies on a masking instruction in each agent's prompt, plus a gitignored quarantine file. Crawl's control is structurally stronger: a prompt instruction depends on every agent obeying it every time.
2. **Tests.** Crawl has about 1,400 test functions across 55 test modules, with golden render fixtures. The plugin ships none. Its guarantees live in prose.
3. **Cost known before the run.** `estimate-token-usage` reports what a run will send before it spends anything. The plugin gives no estimate, and its fan-out counts are "roughly 10 to 40 agents."
4. **Budgets that report what they dropped.** Crawl caps by file count and prints `--exclude` advice when a lot gets dropped. The plugin says "cap at ~200 lines" and trusts the model.
5. **Analyses the plugin lacks:** git-history eras and the graveyard, product-intent, and tour chapters with swappable lenses.
6. **Deterministic, headless runs.** One CLI command gives the same report shape every time, which suits CI or a batch job over many repos. The plugin is built for a person in the loop.

## Shared lessons

- **Stored XSS from repo text.** The plugin escapes `<`, `>` and `&` before injecting `topology.json` into a `<script>` block. Crawl learned the same lesson (`.full-review/02a-security.md`) and escapes untrusted input at render time.
- **Untrusted code as data.** Both treat repo content as hostile. The plugin tells its agents to report instruction-shaped text, and lists it for the reader (`injectionFlags`). Crawl's tour prompts wrap repo text in an untrusted-data boundary and tell the model to ignore directives in it (coderay-qn7), but nothing looks for such text or reports it. Crawl's main defense is at the output: escaping, and markdown images turned off outside the tour, so a model that was steered still cannot leak data from the page.
- **Say when evidence is missing.** The plugin's preflight marks what it could not check (for example "Ready-with-gaps: no security scanner"). Crawl does the same where evidence is unavailable (architecture's "no git" note, interfaces' `sequence_grounded=False`).

## Candidates for crawl

Ranked by value for the effort:

1. **A business-rules analysis.** Rule Cards, each checked by one citation-verification call against the cited lines, which crawl can read itself with no agent. Checking the model's cited lines against the real file in code costs no LLM call at all.
2. **Citation checks in the existing analyses.** Apply that same line-range check to the files and symbols the backend, architecture and interfaces prompts cite, and warn on any that don't resolve.
3. **Report instruction-shaped text.** Crawl already reads every file, so it could list suspect lines in a report section, the way the plugin's `injectionFlags` does.
4. **A scope-boundary note.** Flag imports or includes that resolve outside the target directory, as a preview note.
5. **Persona framing for traces.** Ask the trace prompts for a business-language flow name alongside the technical one.

Skipped: the interactive viewer, multi-agent fan-out, and anything that writes code. Each is a large change and none is needed for crawl's job as a report generator.
