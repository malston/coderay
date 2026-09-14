# Working an epic unattended

This describes a Claude Code workflow for this repository. It needs Claude Code, `bd` and `gh auth status` working, and a contributor without them can skip it.

The `/epic-loop` skill lets Claude Code work every open child of an epic on its own. Each child gets a worktree under `.claude/worktrees/`, a failing test first, a pull request, a review from a fresh-context subagent, and either a merge or a hand-off to you. Design and keep-or-delete questions get a written recommendation and a `human` tag instead of a decision.

The skill ships in the `marks-dev-practice` plugin rather than this repository, so it is installed once and every repo gets the same copy. Its own docs live beside it, in the plugin's `skills/epic-loop/`.

To start it, open Claude Code in the repo with `main` green and `gh auth status` working, then type:

```text
/epic-loop <epic-id>
```

That starts a background run with its own completion condition and turn budget, and prints where the run logs. Add `--hold` (`/epic-loop <epic-id> --hold`) to stop each pull request at ready-for-review and leave the merge to you. Use this in any repo where a person is required to approve every change.

To watch it, `bd list --status=in_progress` shows the issue being worked, `gh pr list --label epic-loop` shows the pull requests the loop has opened (and, in hold mode, your review queue), and `bd show <epic-id>` shows what is left plus the turn counter in its notes. Review findings the loop did not fix are filed as issues under a sibling epic titled `<epic-id> review findings`.

To stop it, end the background run. Worktrees and open pull requests stay where they are. The run prints a `claude --resume <session-id>` line when it starts, which restores the goal and picks the turn counter up from the epic. If Claude answers the goal check a few turns in a row without doing anything, Claude Code hands control back to you. That usually means an issue needs a decision only you can make, or every remaining issue is waiting on a held pull request.

Epic-specific instructions such as the order to work children in go in the epic's design field (`bd update <epic-id> --design "..."`). The loop reads that first.
