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

Check three things first. `git rev-parse --show-toplevel` must print the folder you were asked to read, since git walks up to an enclosing repository otherwise. `git rev-parse --verify --quiet HEAD` exits 1 when the repository has no commits, so stop and say so; any other failure is an error to report. Then run these, from the repository root:

```bash
git log --pretty=format:'%x00%H|%at|%an|%s' --name-only
git log --no-renames --diff-filter=A --name-only --pretty=format:'%x00%H|%at|%an|%s'
git log --no-renames --diff-filter=D --name-only --pretty=format:'%x00%H|%at|%an|%s'
```

Each commit starts with a NUL byte. Terminals and tool output often drop NUL bytes, so write each command's output to a file and split it on NUL with a short script to get one record per commit. A record's first line is the header and the rest are its files. The subject is the last header field and can itself contain `|`, so split the header on the first three `|` only. Read the timestamp as UTC. A commit's area is the deepest folder all its files share, cut to two path components, and empty for a commit that spans the repository.

The first command gives every commit with the files it touched. The second and third give bulk additions and bulk deletions, the commits that added or removed many files at once.

A pure rename shows up in the second and third logs as an addition or a deletion, because they run with `--no-renames`. To test one commit, run `git show -M --diff-filter=D --name-only --pretty=format: <hash>` (use `A` for an addition). Empty output means every file in it was only moved.

### Step 2. Name the eras

Build four inputs from step 1. A file's directory is its parent folder cut to two components, such as `src/api`. Skip files at the repository root.

1. `{heatmap_summary}`. For the 25 directories with the most commits, one line each with the first and last active month, the peak month with its commit count, and the total.
2. `{pivots_summary}`. For the same directories, the month each was born and the month it was last active, flagged when that is before the repository's last month.
3. `{additions_summary}`. Commits that added 10 or more files, without pure renames, the 20 largest, one per line as `<full hash>  <YYYY-MM-DD>  <count> files  <area>/  <subject>`. Pass `(none)` if there are none.
4. `{deletions_summary}`. The same for commits that deleted 10 or more files.

Follow [`../src/crawl/analyses/git_history/prompts/name-eras.md`](../src/crawl/analyses/git_history/prompts/name-eras.md) with those four. Divide the history into a handful of named eras with start and end months.

### Step 3. Profile each era

For each era, follow [`../src/crawl/analyses/git_history/prompts/profile-era.md`](../src/crawl/analyses/git_history/prompts/profile-era.md). Skip an era whose window holds no commits, and say so.

1. Pass the era's name, description, start and end from step 2, and its place in the sequence as `{era_index}` of `{total_eras}`.
2. Pass the era's commits as `{commit_stream}`, one line each as `month | author | area/ | subject`. On a long era, sample evenly down to about 400 and say how many of how many you kept.
3. Pick five landmark commits. Opening is the era's first commit and closing is its last. For early, mid and late, split the era into thirds, take each third's busiest month, and pick the commit in it that touched the most files.
4. For each landmark, pass the short hash, the month, the subject and the diff as `{opening_hash}`, `{opening_date}`, `{opening_subject}` and `{opening_diff}`, and the same for `early`, `mid`, `late` and `closing`. Read each diff with `git show -p --stat <hash>` and keep about the first 2,500 characters. Never paste the body of a credential file (`.env`, keys, certificates) from a diff into the conversation; name the path only.
5. Pass one-line summaries of earlier eras as `{prior_summaries}` so the story connects, or `(this is the first era)` for the first.

### Step 4. Write the graveyard

Take the step 1 bulk deletions that removed at least eight files, largest first. Drop a deletion when most of its files sit under vendored, build or test directories. Then walk the list. Skip a candidate when an entry already holds its area, meaning the area of its deleted files from step 1, an empty area included. Run the step 1 rename test on the rest and drop pure renames. A candidate claims its area only once it is kept. Stop at six.

For each one kept, read the diff with `git show -p --stat <hash>`, keeping about the first 12,000 characters. Follow [`../src/crawl/analyses/git_history/prompts/graveyard-entry.md`](../src/crawl/analyses/git_history/prompts/graveyard-entry.md) with the short hash, subject, author, date and diff as `{hash}`, `{subject}`, `{author}`, `{date}` and `{diff}`. Add the step 2 era it falls in as `{era_name}`, `{era_description}`, `{era_start}` and `{era_end}`, or `unknown` for the name if no era holds it. Never paste the body of a credential file (`.env`, keys, certificates) from a diff into the conversation; name the path only.

The CLI also writes a short page overview from these results. The by-hand version leaves it out.

## When to fall back to the CLI

If the log is too long to summarize in context after step 1, stop. Tell the user to run:

```bash
pip install -e .
crawl git-history path/to/repo
```

The CLI uses the same prompts, strips credential file bodies from every diff before the model sees them, and writes the report to HTML and Markdown.
