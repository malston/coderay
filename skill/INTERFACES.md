---
name: interfaces
description: Turn a product's API surface into a menu of features, trace one user action through the endpoints it fires, and draw the message sequence behind one endpoint.
---

# Skill: Interfaces

The agent equivalent of `crawl interfaces`, run by hand inside a coding agent. Drop this file into `.claude/skills/interfaces/SKILL.md` (Claude Code) or paste into a Cursor rule.

Do one step at a time. Show output between steps so the user can correct course.

## Pipeline

### Step 1. Find the routes

Find the files that register entry points, by the framework's convention, such as route files, controllers and router modules. Read aggregators first, the files that mount other routers. In Go, look for files that register handlers, since Go has no route-file name. Skip `.env*`, key and certificate files, and never paste a credential value into the conversation.

### Step 2. Build the API menu

Follow [`../src/crawl/analyses/interfaces/prompts/api-menu.md`](../src/crawl/analyses/interfaces/prompts/api-menu.md), with the route files as `{routes}`. Group every endpoint into features.

### Step 3. Trace one user action

Follow [`../src/crawl/analyses/interfaces/prompts/trace-action.md`](../src/crawl/analyses/interfaces/prompts/trace-action.md). Pass the step 1 route files as `{routes}` and the names of the step 2 feature groups, one per line, as `{groups}`. Pick one gesture and list the endpoints it fires, in order.

### Step 4. Draw one endpoint's sequence

Using the step 2 menu and the route files, pick the endpoint that fans out to the most services, such as a database write plus external calls, rather than a simple read. Open its handler and the main functions it calls, up to six files. Then follow [`../src/crawl/analyses/interfaces/prompts/endpoint-sequence.md`](../src/crawl/analyses/interfaces/prompts/endpoint-sequence.md) with the route files as `{routes}`, the first flow from step 3 as `{flow}`, and the files you opened as `{handler_source}`. Draw the messages between services as a sequence diagram. Draw only from source you actually read. If you could not open the files behind the endpoint, draw from the largest route file instead and name that file in the result.

The CLI also writes a short page overview from these results. The by-hand version leaves it out.

## When to fall back to the CLI

If the route files are too big to hold in context after step 1, stop. Tell the user to run:

```bash
pip install -e .
crawl interfaces path/to/repo
```

The CLI uses the same prompts and writes the report to HTML and Markdown.
