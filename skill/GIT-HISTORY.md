---
name: git-history
description: Tell a product's story from its git log, split into named eras, profile who did what in each era, and write a graveyard entry for each feature the team built and then deleted.
---

# Skill: Git History

The agent equivalent of `crawl git-history`, run by hand inside a coding agent. Drop this file into `.claude/skills/git-history/SKILL.md` (Claude Code) or paste into a Cursor rule.

It needs a local git checkout, run from the repository root. A shallow clone holds only part of the history, so check `git rev-parse --is-shallow-repository` first and say so if it prints `true`.

Do one step at a time. Show output between steps so the user can correct course.

## Pipeline

### Step 1. Read the log

Run these, from the repository root:

```bash
git log --pretty=format:'%H|%at|%an|%s' --name-only
git log --no-renames --diff-filter=A --name-only --pretty=format:'%H|%at|%an|%s'
git log --no-renames --diff-filter=D --name-only --pretty=format:'%H|%at|%an|%s'
```

The first is every commit with the files it touched. The second and third find bulk additions and bulk deletions, the commits that added or removed many files at once. Leave out deletions that are only renames, and deletions whose files sit mostly under vendored, build or test directories.

On a long history, summarize rather than pasting the whole log. Count commits per top-level directory per month, and note the months where activity moved from one directory to another.

### Step 2. Name the eras

Follow [`../src/crawl/analyses/git_history/prompts/name-eras.md`](../src/crawl/analyses/git_history/prompts/name-eras.md) with four inputs from step 1, the monthly directory counts, the pivot months, and the largest bulk additions and deletions. Divide the history into a handful of named eras with start and end months.

### Step 3. Profile each era

For each era, follow [`../src/crawl/analyses/git_history/prompts/profile-era.md`](../src/crawl/analyses/git_history/prompts/profile-era.md). Read a sample of that era's commits and look at three landmark diffs with `git show <hash>`, one near the start, one in the middle and one near the end. Pass the profiles of earlier eras forward so the story connects.

### Step 4. Write the graveyard

Pick the largest bulk deletions from step 1, up to six. For each, read the diff with `git show <hash>` and follow [`../src/crawl/analyses/git_history/prompts/graveyard-entry.md`](../src/crawl/analyses/git_history/prompts/graveyard-entry.md). Never paste the body of a credential file (`.env`, keys, certificates) from a diff into the conversation; name the path only.

## When to fall back to the CLI

If the log is too long to summarize in context after step 1, stop. Tell the user to run:

```bash
pip install -e .
crawl git-history path/to/repo
```

The CLI uses the same prompts, strips credential file bodies from every diff before the model sees them, and writes the report to HTML and Markdown.
