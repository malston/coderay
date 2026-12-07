---
name: git-history
description: Tell a product's story from its git log, split into named eras, profile who did what in each era, and write a graveyard entry for each feature the team built and then deleted.
---

# Skill: Git History

The agent equivalent of `crawl git-history`, run by hand inside a coding agent. Drop this file into `.claude/skills/git-history/SKILL.md` (Claude Code) or paste into a Cursor rule.

It needs a local git checkout, run from the repository root. A shallow clone holds only part of the history, so check `git rev-parse --is-shallow-repository` first. If it prints `true`, say so and suggest `git fetch --unshallow`.

Do one step at a time. Show output between steps so the user can correct course.

## Pipeline

### Step 1. Read the log

Run these, from the repository root:

```bash
git log --pretty=format:'%H|%at|%an|%s' --name-only
git log --no-renames --diff-filter=A --name-only --pretty=format:'%H|%at|%an|%s'
git log --no-renames --diff-filter=D --name-only --pretty=format:'%H|%at|%an|%s'
```

The first is every commit with the files it touched. The second and third find bulk additions and bulk deletions, the commits that added or removed many files at once. The subject is the last field and can itself contain `|`, so split each header line on the first three `|` only.

On a long history, summarize rather than pasting the whole log. Group files by their first two path components, such as `src/api`. Count commits per group per month for the 25 busiest groups, and note the months where activity moved from one group to another.

### Step 2. Name the eras

Follow [`../src/crawl/analyses/git_history/prompts/name-eras.md`](../src/crawl/analyses/git_history/prompts/name-eras.md) with four inputs from step 1. Pass the monthly counts as `{heatmap_summary}`, the pivot months as `{pivots_summary}`, and the largest bulk additions and deletions as `{additions_summary}` and `{deletions_summary}`. Divide the history into a handful of named eras with start and end months.

### Step 3. Profile each era

For each era, follow [`../src/crawl/analyses/git_history/prompts/profile-era.md`](../src/crawl/analyses/git_history/prompts/profile-era.md). Pass the era's name, description, start and end from step 2, and its place in the sequence as `{era_index}` of `{total_eras}`. List the era's commits as `{commit_stream}`, one line each, sampling evenly down to about 400 on a long era. Then read five landmark diffs with `git show -p --stat <hash>`, keeping about the first 2,500 characters of each. The landmarks are the era's first commit (opening), its last commit (closing), and one from each third of the era (early, mid, late). For each third, take the busiest month and the commit in it that touched the most files. Pass short summaries of earlier eras as `{prior_summaries}` so the story connects.

### Step 4. Write the graveyard

Pick candidates from the step 1 bulk deletions that removed at least eight files, largest first. Drop a deletion when most of its files sit under vendored, build or test directories. Keep at most one per area, meaning the first two path components the deleted files share. Then check each candidate with `git show -M --stat <hash>`. The step 1 log ran with `--no-renames`, so a move shows up there as a deletion; if `-M` shows only renames, drop it. Stop at six. For each one kept, read the diff with `git show -p --stat <hash>`, find the step 2 era it falls in, and follow [`../src/crawl/analyses/git_history/prompts/graveyard-entry.md`](../src/crawl/analyses/git_history/prompts/graveyard-entry.md) with the commit's details and that era's name, description, start and end. Never paste the body of a credential file (`.env`, keys, certificates) from a diff into the conversation; name the path only.

## When to fall back to the CLI

If the log is too long to summarize in context after step 1, stop. Tell the user to run:

```bash
pip install -e .
crawl git-history path/to/repo
```

The CLI uses the same prompts, strips credential file bodies from every diff before the model sees them, and writes the report to HTML and Markdown.
