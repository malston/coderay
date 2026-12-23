---
name: verify
description: Use after changing code in coderay and before committing, opening a pull request or saying a change works. Runs `make verify`, which runs the full test suite and prints a pass or fail verdict read from pytest's own results, the differing lines of any failing golden render test, and any golden fixture edits or deleted test files that need a stated reason.
---

# Verify

A change is verified when `make verify` says so. The script decides; you report
what it printed.

## Run it

```bash
make verify
```

It runs the same suite as `make test` and CI. `uv run python scripts/verify.py --help`
lists its options: `--tests` for a narrower path while iterating, `--base` for
the branch's base (default `origin/main`).

Run the full suite, not a narrowed one, before calling a change verified.

## The live test stays off

`make verify` leaves `tests/test_smoke.py` skipped, which counts as one skipped
test in the counts line. A few others can skip by platform, such as on a
case-sensitive disk or when run as root. The smoke test runs a real `crawl tour`
and makes paid LLM calls. Treat every run as paid: run it only when the owner
says yes to that run, and never export the variable that turns it on:

```bash
CRAWL_LIVE_TESTS=1 uv run pytest tests/test_smoke.py -q -rs
```

It also needs a provider key in the environment. "The live test" in
`CONTRIBUTING.md` has the details, including the command for a key kept in `.env`.

A live run makes paid calls unless crawl's response cache already holds the
replies. A repeat run can then pass without contacting the provider, so don't
report that pass as proof the provider works. Adding `LLM_CACHE=0` to the command
forces real, paid calls.

## Read the verdict

- The first line is the verdict: `verify: PASS` or `verify: FAIL`, with the reason.
- Quote the verdict line and the counts line as printed. Never retype or estimate
  counts. They come from the JUnit XML pytest writes.
- A run that executed no tests fails. Treat that as a broken run, not a pass.
- Exit status 2 means the suite could not be run at all. Read the log it names.
- `full output:` names the log with everything pytest printed.

## When a golden test fails

`tests/test_golden.py` and `tests/test_tour_golden.py` compare every analysis's
rendered HTML and markdown byte for byte against `tests/fixtures/golden/` and
`tests/fixtures/golden_tour/`. The script prints the lines that differ: `-` is
the committed fixture, `+` is what the renderer produces now.

1. Read the differing lines and name the change that caused them: the file and
   the edit.
2. If that change was meant to alter the page, regenerate the fixture with
   `uv run scripts/regen_golden.py <analysis>` or `uv run scripts/regen_tour_golden.py`,
   and write the reason in the commit message and the PR body.
3. If you cannot name the cause, or the change was not meant to alter the page,
   fix the code. Never regenerate a fixture to make an unexplained failure go away.

## Edits to the checks themselves

Under `needs a stated reason`, the script lists golden fixtures this branch
changed, added or renamed, and test files it deleted or renamed so pytest no
longer collects them. It counts from where the branch left the base, so changes
that landed on main since are not listed. These don't fail the run, because only
the task can say whether they're allowed.

- If the task asked for it, say so beside each one in the PR body.
- If it didn't, undo the edit. A change must not make its own checks easier to
  pass: no regenerated fixture, deleted test, weakened assertion or skip added
  to get to green.

The list covers whole files only. A test function removed from a file that
still exists, a weakened assertion or an added skip marker does not appear in
it, so check your own diff for those before reporting.

## Report

End with the verdict line, the counts line, and either "nothing needs a stated
reason" or the listed edits with the reason for each.
