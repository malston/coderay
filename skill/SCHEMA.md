---
name: schema
description: Tour a database schema as the story of what the product remembers, trace one user action through the tables it touches, review the core tables one by one, and retell the migration history.
---

# Skill: Schema

The agent equivalent of `crawl schema`, run by hand inside a coding agent. Drop this file into `.claude/skills/schema/SKILL.md` (Claude Code) or paste into a Cursor rule.

Do one step at a time. Show output between steps so the user can correct course.

## Pipeline

### Step 1. Find the schema

Look by convention for a Prisma schema, Rails `db/schema.rb`, a raw SQL `schema.sql` or Django `models.py`. If none exists, look for `CREATE TABLE` statements inside string literals in the source. Also find the migrations directory, the one with the most timestamped entries.

### Step 2. Tour the schema

Follow [`../src/crawl/analyses/schema/prompts/schema-tour.md`](../src/crawl/analyses/schema/prompts/schema-tour.md), with the schema as `{schema}`. Name the core tables. Keep only names the schema actually declares, since steps 3 and 4 build on this list. Note the `**Product:**` and `**Schema one-liner:**` lines too, since step 4 needs them.

### Step 3. Trace one user action

Follow [`../src/crawl/analyses/schema/prompts/trace-flows.md`](../src/crawl/analyses/schema/prompts/trace-flows.md), with the same `{schema}` and the step 2 core tables as `{table_list}`. Pick one gesture and list the tables it touches, in order.

### Step 4. Review the core tables

Follow [`../src/crawl/analyses/schema/prompts/table-deep-dive.md`](../src/crawl/analyses/schema/prompts/table-deep-dive.md) for the core tables from step 2, a few at a time. Pass the `{schema}`, the tables in this batch as `{table_list}`, and the product name and one-liner from step 2 as `{product_name}` and `{one_liner}`. Say what is clever and what is worrying.

### Step 5. Retell the migrations

Follow [`../src/crawl/analyses/schema/prompts/migration-acts.md`](../src/crawl/analyses/schema/prompts/migration-acts.md), with the migration file names in date order as `{migration_names}`. Group them into acts that show what the team built and when. Skip this step if the repo has fewer than four migrations, and say so.

## When to fall back to the CLI

If the schema is too big to hold in context after step 1, stop. Tell the user to run:

```bash
pip install -e .
crawl schema path/to/repo
```

The CLI uses the same prompts, `--schema` points it at a schema file it cannot find by convention, and it writes the report to HTML and Markdown.
