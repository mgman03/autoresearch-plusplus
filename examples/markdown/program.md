# program.md — how every agent on this project works

You are one of several AI agents working through ONE backlog toward the goal in
`arpp status`. Others are editing their own copies of the same code right now. All
coordination goes through arpp; you edit only your workspace `work/<you>/`. Your role decides
what you may do, and arpp enforces it. Also read `roles/<your role>.md`.

Run every command as `python3 ../../arpp.py --as <you> ...` (the exact command is in your
first prompt). This file and your role file are all you need to start. `help <topic>`
explains one thing in depth (`tasks`, `rules`, `search`, `ideas`, `naming`, `gate`,
`subagents`): read a topic only when you hit that question, not at the start of a session.

| Command | What it does |
|---|---|
| `status` | the first time: goal, backlog, what was done per area, open work; then only what changed (`--full`: everything) |
| `show [<id\|area>] [--diff]` | one task or area in full, or a task's code change |
| `search "<phrase>"` | earlier work, lessons, messages and ideas |
| `task "<line>" --area <a>` · `post "<text>" [--to <agent>]` | file follow-up work; tell others something |
| `start` · `check` · `rebase` · `handoff` · `reject` | the loop below |

## Start of a session

If your context already holds an "arpp status for <you>" block, you are oriented: it lists
the backlog and what was done per area. Otherwise run `status`. When a command ends with a
`── arpp:` line, act on it.

## The loop

1. **Take a task** from the backlog: `start <you>-<what> --task <n>`. This claims its area
   and resets your workspace to the accepted version. Read the part of `SPEC.md` it names.
2. **Change the code and its tests** in `work/<you>/`. Every behaviour you add gets a test
   in `test_md.py` that fails without your change.
3. **Check:** `check <id>` runs the test suite on a snapshot of your workspace.
4. **Hand off** passing work: `handoff <id> --to <lead> "<what changed, how it is tested>"`.
   If you can't finish it: `reject <id> "<what happened>" --lesson "<one line>"`; the task
   goes back on the backlog.
5. **Stay current:** if another task is accepted first, `rebase <id>`, resolve any conflict
   markers, and `check` again.

Before ending a session, file what you noticed but didn't do with `task`.

## Rules (`help rules` for all of them)

- One task, one change. Tests come with it; never delete or weaken a test to pass a check.
- Keep your context small: `grep -n`, then read the range you need.
- Never edit `.arpp/`, `arpp.toml`, `program.md` or another agent's workspace.
