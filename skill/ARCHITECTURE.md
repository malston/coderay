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
2. Environment variable NAMES from `.env` files. Never copy a value into the conversation, from these or from any other source, including compose `environment:` blocks, Kubernetes `Secret` manifests and `.tfvars` files.
3. Declared dependencies: `package.json`, `go.mod`, `requirements.txt`, and `pyproject.toml` (its `[project.dependencies]` and `[project.optional-dependencies]` only).
4. Infrastructure-as-code, in six formats. Terraform by its `.tf`/`.tfvars` extension. A framework's marker file by name: `cdk.json`, `Pulumi.yaml`, `serverless.yml`, `samconfig.toml`. A SAM or CloudFormation template by what it SAYS, since nothing about its path separates it from a CI config -- read the head of each otherwise-unmatched `.yaml`, `.yml` and `.json` and keep the ones carrying a `Transform:` naming `AWS::Serverless` or an `AWSTemplateFormatVersion:` key. A CDK or Pulumi program is an ordinary `.ts`/`.py` module that no rule over paths can find, so take it from the marker file's directory instead: under a `cdk.json`, the source files in `bin/`, `lib/`, `stacks/` and `src/`; beside a `Pulumi.yaml`, the source files in that same directory, never its subdirectories, because a Pulumi project often shares its directory with the application. Narrow it further when the marker sits at the repository ROOT: there `src/` is the application rather than the stacks, and the only Pulumi file worth taking is the entry point (`index.ts`, `__main__.py`, `main.go` and the like). A compiled `.js` beside its `.ts`, a `.d.ts` stub and a test module are all skipped. Name the framework beside every file you quote. Say which formats you found, and if you found none, say which you looked for -- a repository with no infrastructure-as-code almost certainly deploys to a managed platform outside its own control, and a repository whose topology you simply could not see must not read as that repository.

Then find SDK import lines with `git grep -nE`, as proof a connection is live rather than only declared. Copy the two searches in `_sdk_grep` in [`../src/crawl/analyses/architecture/arch_crawl.py`](../src/crawl/analyses/architecture/arch_crawl.py). One wraps `SDK_RE` in an `import ... from`, `require(` or `new Stripe|Twilio|Redis|S3Client` pattern over `*.ts *.tsx *.js *.py`. The other matches `_GO_IMPORT_LINE` over `*.go`, leaving out `vendor/`. `_GO_IMPORT_LINE` holds a literal tab, so get the exact patterns by printing them with Python rather than retyping the source text. A bare `SDK_RE` matches ordinary words and is not evidence. If `git grep` cannot run here, because the folder is not a git checkout, sits inside another repository, or has no git binary, say the import evidence is unavailable rather than treating it as "no SDKs."

### Step 2. Inventory the nodes

Follow [`../src/crawl/analyses/architecture/prompts/inventory.md`](../src/crawl/analyses/architecture/prompts/inventory.md), with the evidence as `{codebase}`. Output a numbered list of every program and the connections between them. Steps 3 and 4 reuse these numbers, so all three name the same graph.

### Step 3. Name the tech stack

Follow [`../src/crawl/analyses/architecture/prompts/tech-stack.md`](../src/crawl/analyses/architecture/prompts/tech-stack.md), passing the step 1 evidence as `{codebase}` and the step 2 list as `{inventory}`. Turn each generic label into the technology behind it.

### Step 4. Trace one request

Follow [`../src/crawl/analyses/architecture/prompts/trace-request.md`](../src/crawl/analyses/architecture/prompts/trace-request.md), with the same `{codebase}` and `{inventory}` as step 3. Trace the product's core action hop by hop across the nodes, with a file name for each hop.

The CLI also writes a short page overview from these results. The by-hand version leaves it out.

## When to fall back to the CLI

If the evidence is too big to hold in context after step 1, stop. Tell the user to run:

```bash
pip install -e .
crawl architecture path/to/repo
```

The CLI uses the same prompts, redacts credential values from every source before the model sees them, and writes the report to HTML and Markdown.
