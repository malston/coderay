---
name: product-intent
description: Read a codebase for what the product is for, as a pain scene, a one-sentence "it's X, but Y" variant, a competitive positioning table, and the surprises and absences the code reveals.
---

# Skill: Product Intent

The agent equivalent of `crawl product-intent`, run by hand inside a coding agent. Drop this file into `.claude/skills/product-intent/SKILL.md` (Claude Code) or paste into a Cursor rule.

Do one step at a time. Show output between steps so the user can correct course.

## Pipeline

### Step 1. Read the repo

Read the repository's source files, skipping vendored and generated files. Skip `.env*`, key and certificate files, and never paste a credential value into the conversation. Each of the next four steps reads this same code as `{codebase}` and stands on its own.

### Step 2. The pain scene

Follow [`../src/crawl/analyses/product_intent/prompts/pain-scene.md`](../src/crawl/analyses/product_intent/prompts/pain-scene.md). Write one specific person in one moment of frustration, before this product exists.

### Step 3. The variant sentence

Follow [`../src/crawl/analyses/product_intent/prompts/variant-sentence.md`](../src/crawl/analyses/product_intent/prompts/variant-sentence.md). Describe the product as "It's [well-known product], but [one concrete difference]."

### Step 4. Competitive positioning

Follow [`../src/crawl/analyses/product_intent/prompts/competitive-positioning.md`](../src/crawl/analyses/product_intent/prompts/competitive-positioning.md). Compare the product to three or four competitors and name the trade it makes.

### Step 5. Surprises and absences

Follow [`../src/crawl/analyses/product_intent/prompts/surprises-and-absences.md`](../src/crawl/analyses/product_intent/prompts/surprises-and-absences.md). List what the code holds that nobody markets, and what you would expect to find but do not.

## When to fall back to the CLI

If the repo is too big to hold in context after step 1, stop. Tell the user to run:

```bash
pip install -e .
crawl product-intent path/to/repo
```

The CLI uses the same prompts, keeps whole files under a character budget and reports how many it left out, and writes the report to HTML and Markdown.
