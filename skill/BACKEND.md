---
name: backend
description: Map a backend's request pipeline across six layers (route, middleware, handler, service, database, response), show the code at each layer boundary, and trace one real request through all six.
---

# Skill: Backend

The agent equivalent of `crawl backend`, run by hand inside a coding agent. Drop this file into `.claude/skills/backend/SKILL.md` (Claude Code) or paste into a Cursor rule.

Do one step at a time. Show output between steps so the user can correct course.

## Pipeline

### Step 1. Sort the server-side files into layers

Walk the repo, skipping vendored, generated and test directories. Put each source file in one of six layers by its path and name. The layers are route, middleware, handler, service, database and response. Count the files per layer, then read a sample from each layer so no single large file crowds the others out.

### Step 2. Map the pipeline

Follow [`../src/crawl/analyses/backend/prompts/pipeline.md`](../src/crawl/analyses/backend/prompts/pipeline.md), with the sampled files as `{codebase}`. Output the six layers in request order, each with its file count and what it does in this codebase.

### Step 3. Show the code at each layer

Follow [`../src/crawl/analyses/backend/prompts/layer-code.md`](../src/crawl/analyses/backend/prompts/layer-code.md), with the same sampled files as `{codebase}`. Quote real snippets at the layer boundaries and say which layers the team built in an unusual way and which follow the framework.

### Step 4. Trace one request

Follow [`../src/crawl/analyses/backend/prompts/trace.md`](../src/crawl/analyses/backend/prompts/trace.md), again with the same `{codebase}`. Pick the most central endpoint and trace it through all six layers, with a file for each hop.

## When to fall back to the CLI

If the server-side code is too big to hold in context after step 1, stop. Tell the user to run:

```bash
pip install -e .
crawl backend path/to/repo
```

The CLI uses the same prompts, samples each layer under a character budget, and writes the report to HTML and Markdown.
