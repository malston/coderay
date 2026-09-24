# Model-written extractors vs hand-written crawlers

Two ways to get structure out of a repo before an LLM reasons about it:

- **Model-written.** The code-modernization plugin's `map` command gives the model three principles and a fixed output schema (`topology.json`), and has it write a one-off `extract_topology.py` for this repo. The script is saved so it can be re-run and audited. Its output fills a fixed viewer template.
- **Hand-written.** Crawl ships one crawler per analysis (`backend_crawl.py`, `routes_find.py`, `schema_find.py`, `arch_crawl.py`, on top of `core/files.py` and `core/gosrc.py`, about 2,100 lines in all). Each has its own test module, and golden fixtures pin the rendered output.

## The jobs differ

The two are not doing the same job, and most of the trade-offs follow from that.

The plugin's script **extracts the structure itself**: modules, call edges, dispatch edges, read/write edges to data stores, and entry points. The graph it produces is the finding.

Crawl's crawlers mostly **choose and bundle files**. They find the route files, the schema, the manifests and the layer members, cap them to a budget, redact them, and hand them to the LLM. The model then does the understanding. The graph, where there is one, comes out of the model's answer.

So "hand-written crawler" means hand-written _selection_. The model does the reasoning in both tools.

## Trade-offs

|                   | Model-written script (plugin)                                                                                                                                                                                                                                                                        | Hand-written crawler (crawl)                                                                                                                                                     |
| ----------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Reach**         | Any stack on the first run. The demo parsed fixed-column COBOL, JCL `DD` names and CICS `XCTL` targets with no COBOL code in the plugin.                                                                                                                                                             | Only the conventions someone has coded. Go support took five separate beads (coderay-5wu.11 to .14 and .18). An unknown stack finds nothing, and the analysis says so and stops. |
| **Depth**         | Can be tailored to this repo: resolve a dispatch variable against a config table, join program to data store through JCL.                                                                                                                                                                            | Generic rules by filename, directory and text pattern. Cannot follow a repo-specific indirection it was never written for.                                                       |
| **Correctness**   | Unknown. Nothing checks the script against ground truth. A missed edge type looks like dead code. The prompt says so and tells the model to hold back dead-code claims, which moves the risk rather than removing it.                                                                                | Pinned by tests. `test_arch_crawl.py` (66 KB), `test_backend_crawl.py`, `test_routes_find.py` and `test_files.py` cover the edge cases found so far, and a regression fails CI.  |
| **Failure mode**  | Quiet. A wrong regex gives a plausible, incomplete graph.                                                                                                                                                                                                                                            | Loud where crawl chose to be: aborts with a reason, counts of dropped files, `--exclude` advice, notes about unmatched patterns.                                                 |
| **Repeatability** | Each fresh run writes a different script. Re-running the saved script repeats that run, but two systems (or two runs on one system) are not measured the same way.                                                                                                                                   | The same input gives the same bundle every time, so reports are comparable across repos and over time.                                                                           |
| **Cost**          | Paid in agent time on every repo. The demo's map stage took 11m 12s, and the screenshot shows the model editing its own script mid-run.                                                                                                                                                              | Paid once, in engineering time and tests. The crawl step makes no LLM call, which is why `estimate-token-usage` can price a run before it starts.                                |
| **Security**      | Runs code the model just wrote, on the operator's machine, after reading untrusted repo text. A prompt-injected repo can steer that code. The only control is the Bash permission prompt, and the demo ran in auto mode. Keeping credentials out of `topology.json` is an instruction in the prompt. | Runs reviewed code that only reads. Repo containment, credential-name refusal and `redact_for_path` all apply before any text reaches a prompt, and tests hold each one.         |
| **Where it runs** | Needs an agent session with tool permissions.                                                                                                                                                                                                                                                        | A headless CLI, suited to CI and to batch runs over many repos.                                                                                                                  |
| **Maintenance**   | The prompt and the schema. It improves as models do, with no code change.                                                                                                                                                                                                                            | Every new framework or convention is code plus tests. The work compounds, and so does the coverage.                                                                              |
| **Auditability**  | The script is saved, so a reviewer _can_ read it, but it is new code for every repo and few will.                                                                                                                                                                                                    | Reviewed once, in a PR.                                                                                                                                                          |

## What each side concedes

The plugin's case matches Morgan's point in the webinar: fixed scaffolding limits the model, and a model that writes its own extractor adapts to whatever repo it meets. That is a real advantage on the stacks legacy work actually involves (COBOL, JCL, CICS, RPG), where writing a crawler per convention would never end.

Crawl's case is that its output is a report someone relies on without watching the run. For that, repeatable output, known failure modes, secrets held back before any prompt, and a price known before the run matter more than reach. Crawl's crawlers also limit the model less than they seem to. They decide which files the model sees, not how it reads them.

Both keep a fixed output contract. The plugin fixes the `topology.json` schema and the viewer ("do not hand-write the viewer") and lets the model vary only the extraction. That part of the plugin is the same idea as crawl's.

## A middle ground crawl already has

Tour's `SmartCrawl` is a hybrid. Tested code walks the repo, enforces the budgets and builds a manifest. The model then chooses which files matter, inside limits it cannot break. The model's judgment works within a frame that is tested.

The same pattern could stretch further without adopting the plugin's risks:

1. **Model-written patterns, not code.** When a crawler's conventions find nothing, ask the model for glob patterns or regexes that would find the routes or schema, then run them through the existing tested walker (`list_files`, `matching`). The model supplies data, not code, and every containment and redaction check still applies.
2. **Validate the model's output against the repo.** The plugin requires every edge endpoint to exist as a node. Crawl could apply the same kind of check to any structure the model returns, for example that every cited file exists. This is coderay-ful.5.
3. **A sandboxed script only as a last resort.** If a stack truly needs a custom parser, run the model's script in a sandbox with no network and read-only access, and treat its output as untrusted input to the tested pipeline. This is the most expensive option. It only makes sense if crawl takes on a legacy stack it has no conventions for.

## Recommendation

Keep hand-written crawlers for crawl. Its value is a repeatable, headless report that keeps secrets out of prompts, and a script written fresh each run gives that up.

The idea worth taking is option 1: model-proposed patterns as a fallback when the conventions come up empty. It gains some of the plugin's reach while keeping crawl's tested read path. It is filed as coderay-ful.6.
