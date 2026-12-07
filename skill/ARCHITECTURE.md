---
name: architecture
description: Map every long-running program a system runs, rents or calls, name the technology behind each one, and trace one real user request hop by hop across them.
---

# Skill: Architecture

The agent equivalent of `crawl architecture`, run by hand inside a coding agent. Drop this file into `.claude/skills/architecture/SKILL.md` (Claude Code) or paste into a Cursor rule.

Do one step at a time. Show output between steps so the user can correct course.

## Pipeline

### Step 1. Gather the evidence

Read four sources, by convention:

1. Process declarations, meaning compose files, Kubernetes manifests, `Procfile`, platform config.
2. Environment variable NAMES from `.env` files. Never copy a value into the conversation.
3. Declared dependencies: `package.json`, `go.mod`, `requirements.txt`, and `pyproject.toml` (its `[project.dependencies]` and `[project.optional-dependencies]` only).
4. Terraform files.

Then find SDK import lines with `git grep`, as proof a connection is live rather than only declared. If the repo is not a git checkout, say the import evidence is unavailable rather than treating it as "no SDKs."

### Step 2. Inventory the nodes

Follow [`../src/crawl/analyses/architecture/prompts/inventory.md`](../src/crawl/analyses/architecture/prompts/inventory.md), with the evidence as `{codebase}`. Output a numbered list of every program and the connections between them. Steps 3 and 4 reuse these numbers, so all three name the same graph.

### Step 3. Name the tech stack

Follow [`../src/crawl/analyses/architecture/prompts/tech-stack.md`](../src/crawl/analyses/architecture/prompts/tech-stack.md), passing the step 1 evidence as `{codebase}` and the step 2 list as `{inventory}`. Turn each generic label into the technology behind it.

### Step 4. Trace one request

Follow [`../src/crawl/analyses/architecture/prompts/trace-request.md`](../src/crawl/analyses/architecture/prompts/trace-request.md), with the same `{codebase}` and `{inventory}` as step 3. Trace the product's core action hop by hop across the nodes, with a file name for each hop.

## When to fall back to the CLI

If the evidence is too big to hold in context after step 1, stop. Tell the user to run:

```bash
pip install -e .
crawl architecture path/to/repo
```

The CLI uses the same prompts, redacts credential values from every source before the model sees them, and writes the report to HTML and Markdown.
