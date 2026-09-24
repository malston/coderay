# Modernizing Legacy Code with Claude Code -- webinar summary

Anthropic webinar, 2026-09-24. Speakers: Belinda Neal (Financial Services), Harsh Patel (Applied AI), Morgan Lunt (Claude Code team, plugin author). Sources: the raw transcript in `modernization.md`, the screenshots in `images/`, and the plugin source at `github.com/anthropics/claude-plugins-official` (`plugins/code-modernization/`), read in full except where noted.

## What was said

- **The problem.** Legacy systems run critical business, the people who built them have left, and the old fixes (manual documentation, consultancies, big-bang rewrites) are slow. Line-by-line translators produce "JOBOL": procedural COBOL written in Java syntax, with none of the debt paid down.
- **The pitch.** Agents do the volume work of reading, mapping and documenting, and a person approves the plan before any code changes.
- **Model claims (the speakers' words, not verified).** Harsh said Opus 5.5 performs at about the level of Fable 5.1 on most work, at about 40% lower cost. He also cited one early tester who migrated about 700,000 lines in under a day, and cache reads 60% lower.
- **Harnesses.** Morgan said the scaffolding he built six months ago now gives worse results, because it boxes the model in. He no longer builds one harness per migration type (mainframe, Java upgrade, Angular to React).
- **Cost.** Morgan's rough figure for the 500k-line Java 8 to 17 upgrade was "a few hundred dollars in tokens." To track spend, he suggested one API key per migration project.
- **Where the bottleneck is now.** Writing code is "largely solved." The slow parts are validation, code review and integration testing. His end goal is code that stays current through small automatic updates, so a large modernization project never becomes necessary.

## What was shown

**Demo 1: AWS CardDemo, COBOL to Java Spring.** CardDemo has 44 COBOL programs and 62 copybooks. The screenshots show Claude Code v2.1.280 running Opus 5.5 (1M context) on API billing, in auto mode.

1. `/code-modernization:modernize-preflight carddemo java-spring` asked five questions in a multi-choice dialog (scope, build/test, bespoke infrastructure, prior attempts, off limits) while its automated checks ran. It found two programs that fail to compile in the source itself (`CBEXPORT.cbl:68`), four mainframe routines missing locally that need stubs, and a program that prints every record twice (that behavior must be kept). It wrote `PREFLIGHT.md` with a verdict for each later command. The run took 3m 52s.
2. `modernize-assess` ran `scc`, then three analysis agents in parallel. Its `ASSESSMENT.md` flagged unauthenticated screens, plaintext passwords, PCI problems (stored CVV, unmasked card numbers and SSNs) and a ledger consistency bug. The run took 11m 54s.
3. `modernize-map` wrote and ran an `extract_topology.py` script, then filled an interactive circle-pack viewer: 119 modules, 72 data stores, 393 edges and 70 entry points. The run took 11m 12s. At the 10m 48s mark, the sidebar showed 148 tool calls and 5 errors.
4. extract-rules, brief and transform were shown only in summary. The transformed module had 148 passing tests.

The running example was monthly interest. COBOL truncates where Java would round, so a naive port silently changes the numbers. The rule extraction surfaces this for a person to decide.

**Sidebar.** A progress panel showed the stage list, the next command, the live tool calls and a treemap of lines touched. It is built on "Claude Mods," a prerelease extension layer for the Claude Code UI. Morgan said the sidebar would land in the public plugin "mid next week."

**Demo 2: Jetty, Java 8 to 17.** About 500k lines. It ran fewer stages, since a version bump needs no business-rule extraction. The result view showed every existing test as a green box, and 23 behavioral differences flagged for a person to review.

## How the plugin is built

Install: `/plugin install code-modernization@claude-plugins-official`. License is Apache 2.0. The plugin is plain prompt files plus a few scripts.

| Part                          | Count | What it is                                                    |
| ----------------------------- | ----- | ------------------------------------------------------------- |
| `commands/`                   | 10    | Markdown prompts, one per stage                               |
| `agents/`                     | 8     | Specialist subagents                                          |
| `workflows/`                  | 6     | Workflow tool scripts (JS) for the fan-out stages             |
| `assets/topology-viewer.html` | 1     | Self-contained d3 viewer that the map stage injects JSON into |

**The real sequence.** The talk grouped the work into three phases. The README gives the full order:

```text
preflight -> assess -> map -> extract-rules -> brief -> (reimagine | transform | uplift) -> harden
```

`status` can run at any time. Discovery writes to `analysis/<system>/`, and new code goes to `modernized/<system>/`. The code under `legacy/<system>/` is never edited, and the README suggests a `.claude/settings.json` deny rule to enforce that.

**Design points worth knowing:**

- **Ask the human first, but don't wait.** Preflight asks its five questions, runs its checks without waiting for the answers, and records any unanswered question as an open item. `brief` reads the answers verbatim.
- **Scope boundary check.** Preflight's Check 6 asks whether the target is a slice of a larger repo. If so, it lists outbound dependencies (which the map will miss) and inbound consumers (which an in-place change will break).
- **The brief is a binding gate.** `brief` stops if any discovery artifact is missing, then waits for explicit approval ("no objection is not approval"). The build commands read the brief's entry criteria as gates, so editing the brief is how a person steers execution.
- **The model writes the extractor.** `map` does not ship a parser. It tells the model to write a one-off `extract_topology.py` for this codebase, save it so it can be audited and re-run, and emit `topology.json` in a fixed schema. Before injecting that JSON into the viewer, it escapes `<`, `>` and `&` to prevent a `</script>` breakout.
- **Rules are verified before they are written.** `extract-rules.js` runs three extractors per round (calculations, validations, lifecycle) and loops until two rounds find nothing new, up to a set limit. One referee agent then checks each rule's `file:line` citation, and two judges (compliance and fidelity) confirm each P0 rule, downgrading it if they disagree. Output is Given/When/Then "Rule Cards" with a confidence rating, plus an SME question for anything below High.
- **Agents read, the session writes.** Five of the eight agents are read-only. They return structured data, and only the main session writes artifacts, which the plugin calls a security boundary. Only `test-engineer`, `scaffolder` and `uplift-migrator` can write, each limited to one directory.
- **Untrusted code.** Every agent prompt says source is data, never instructions. Text shaped like an instruction becomes a finding, and a rule backed only by a comment is refuted.
- **Secrets.** Agents are told to mask credentials (`AKIA****`). Raw values go only to a gitignored `SECRETS.local.md`, and only with `--show-secrets`. `harden` splits its credential fixes into a separate gitignored patch.
- **Uplift is pilot-first.** One representative unit is migrated in-session and its lessons go into `PLAYBOOK.md`. After that, per-unit agents run in dependency order, in escalating batches, behind a circuit breaker that stops the run when fewer than two-thirds of a batch build.
- **No time estimates.** COCOMO is used only as a relative size index, and the prompts ban person-months, dates and gantt charts.
- **No tests in the tree.** The plugin ships no automated tests of its own.

Read in full: all 10 commands except `uplift` (steps 5 to 7 only), all 8 agents, and `workflows/extract-rules.js`. For the other five workflows, only the metadata was read.

## Links

- Plugin: `github.com/anthropics/claude-plugins-official`, path `plugins/code-modernization/`
- Field guide: `claude.com/blog/how-to-prepare-for-ai-driven-code-modernization-projects`
- Zig to Rust case study (1M lines, under two weeks): `claude.com/blog/ai-code-migration`

## Corrections to the auto-generated notes in `modernization.md`

- The install command is `code-modernization@claude-plugins-official`, not `code-modernization-plugin` (see the slide and the README).
- "Opus 5.1 level" is a transcription error. The raw transcript says Fable 5.1.
