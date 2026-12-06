---
name: interfaces
description: Turn a product's API surface into a menu of features, trace one user action through the endpoints it fires, and draw the message sequence behind one endpoint.
---

# Skill: Interfaces

The agent equivalent of `crawl interfaces`, run by hand inside a coding agent. Drop this file into `.claude/skills/interfaces/SKILL.md` (Claude Code) or paste into a Cursor rule.

Do one step at a time. Show output between steps so the user can correct course.

## Pipeline

### Step 1. Find the routes

Find the files that register entry points, by the framework's convention, such as route files, controllers and router modules. Read aggregators first, the files that mount other routers. In Go, look for files that register handlers, since Go has no route-file name.

### Step 2. Build the API menu

Follow [`../src/crawl/analyses/interfaces/prompts/api-menu.md`](../src/crawl/analyses/interfaces/prompts/api-menu.md), with the route files as `{routes}`. Group every endpoint into features.

### Step 3. Trace one user action

Follow [`../src/crawl/analyses/interfaces/prompts/trace-action.md`](../src/crawl/analyses/interfaces/prompts/trace-action.md). Pass the step 2 feature groups as `{groups}`. Pick one gesture and list the endpoints it fires, in order.

### Step 4. Draw one endpoint's sequence

Pick one endpoint and open the source files that implement it. Then follow [`../src/crawl/analyses/interfaces/prompts/endpoint-sequence.md`](../src/crawl/analyses/interfaces/prompts/endpoint-sequence.md) to draw the messages between services as a sequence diagram. Draw only from source you actually read. If you could not open the files behind the endpoint, say the diagram is inferred.

## When to fall back to the CLI

If the route files are too big to hold in context after step 1, stop. Tell the user to run:

```bash
pip install -e .
crawl interfaces path/to/repo
```

The CLI uses the same prompts and writes the report to HTML and Markdown.
