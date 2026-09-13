# Working an epic unattended

This is a Claude Code workflow for this repository, not a step in contributing to it. It needs Claude Code, `bd` and `gh auth status` working; a contributor without those can ignore this file.

The `/epic-loop` skill in `.claude/skills/epic-loop/SKILL.md` lets Claude Code work every open child of an epic on its own. Each child gets a worktree under `.claude/worktrees/`, a failing test first, a pull request, a review from a fresh-context subagent, and either a merge or a hand-off to you. Design and keep-or-delete questions get a written recommendation and a `human` tag instead of a decision.

To start it, open Claude Code in the repo with `main` green and `gh auth status` working, then type two lines. The first loads the protocol, the second sets the completion condition.

```text
/epic-loop <epic-id>
/goal Every open child of beads epic <epic-id> is closed, blocked on a held PR, or tagged `human`, worked per /epic-loop; or stop when the epic's turn counter reaches 20
```

Add `--hold` to the first line (`/epic-loop <epic-id> --hold`) to stop each pull request at ready-for-review and leave the merge to you. Use this in any repo where a person is required to approve every change.

To watch it, `bd list --status=in_progress` shows the issue being worked, `gh pr list --label epic-loop` shows the pull requests the loop has opened (and, in hold mode, your review queue), and `bd show <epic-id>` shows what is left plus the turn counter in its notes. Review findings the loop did not fix are filed as issues under a sibling epic titled `<epic-id> review findings`.

To stop it, `/goal clear` ends the loop after the current turn. Worktrees and open pull requests stay where they are. If you close the terminal, `claude --resume` restores the goal and the turn counter picks up from the epic. If Claude answers the goal check a few turns in a row without doing anything, Claude Code hands control back to you. That usually means an issue needs a decision only you can make, or every remaining issue is waiting on a held pull request.

Epic-specific instructions such as the order to work children in go in the epic's design field (`bd update <epic-id> --design "..."`). The loop reads that first.
