---
name: backend
description: Map a backend's request pipeline across six layers (route, middleware, handler, service, database, response), show the code at each layer boundary, and trace one real request through all six.
---

# Skill: Backend

The agent equivalent of `crawl backend`, run by hand inside a coding agent. Drop this file into `.claude/skills/backend/SKILL.md` (Claude Code) or paste into a Cursor rule.

Do one step at a time. Show output between steps so the user can correct course.

## Pipeline

### Step 1. Sort the server-side files into layers

Walk the repo, skipping vendored, generated, test, migration and static directories. Skip `.env*`, key and certificate files, and never paste a credential value into the conversation. Sort server-side source files (`.py .ts .tsx .js .rb .go .java .php`) into six layers by path and name. The layers are route, middleware, handler, service, database and response. Leave out files that match no layer. Count the files per layer. Then read every route, middleware and response file, and up to about 18 of the most central handler, service and database files each, so no single large file crowds the others out.

### Step 2. Map the pipeline

Follow [`../src/crawl/analyses/backend/prompts/pipeline.md`](../src/crawl/analyses/backend/prompts/pipeline.md), with the step 1 per-layer file counts, followed by the files you read grouped by layer, as `{codebase}`. Output the six layers in request order, each with its file count and what it does in this codebase.

### Step 3. Show the code at each layer

Follow [`../src/crawl/analyses/backend/prompts/layer-code.md`](../src/crawl/analyses/backend/prompts/layer-code.md), with the same sampled files as `{codebase}`. Quote real snippets at the layer boundaries and say which layers the team built in an unusual way and which follow the framework.

### Step 4. Trace one request

Follow [`../src/crawl/analyses/backend/prompts/trace.md`](../src/crawl/analyses/backend/prompts/trace.md), again with the same `{codebase}`. Pick the most central endpoint and trace it through all six layers, with a file for each hop.

The CLI also writes a short page overview from these results. The by-hand version leaves it out.

## When to fall back to the CLI

If the server-side code is too big to hold in context after step 1, stop. Tell the user to run:

```bash
pip install -e .
crawl backend path/to/repo
```

The CLI uses the same prompts, caps the handler, service and database layers, splits a character budget across all six, and writes the report to HTML and Markdown.
