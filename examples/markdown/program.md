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
| `next` | your next piece of work, with what you need to know (waits if there is none) |
| `status` | the first time: goal, backlog, what was done per area, open work; then only what changed (`--full`: everything) |
| `show [<id\|area>] [--diff]` | one task or area in full, or a task's code change |
| `search "<phrase>"` | earlier work, lessons, messages and ideas |
| `task "<line>" --area <a>` · `post "<text>" [--to <agent>]` | file follow-up work; tell others something |
| `start` · `check` · `rebase` · `handoff` · `reject` | the loop below |

## The loop

**Run `next`.** It gives you one piece of work with what you need to know: a task to start
(it is started for you and its area is yours), your task that a reviewer sent back, a
handoff to review, or one to accept. If there is nothing, it waits. Do what it says, then
run `next` again (or end the session if you were started with `--loop`). You don't need
`status` or the help pages to find work.

For a developer, a task goes like this:

1. **Change the code and its tests** in `work/<you>/`, reading the part of `SPEC.md` the
   task names. Every behaviour you add gets a test in `test_md.py` that fails without it.
2. **Check:** `check <id>` runs the test suite on a snapshot of your workspace.
3. **Hand off** passing work: `handoff <id> --to <lead> "<what changed, how it is tested>"`.
   If you can't finish it: `reject <id> "<what happened>" --lesson "<one line>"`; the task
   goes back on the backlog.
4. **Conflicts:** when another task is accepted first, `accept` merges yours onto it by
   itself. Only when a notice says yours conflicts: `rebase <id>`, resolve the markers,
   `check` again.

Before ending a session, file what you noticed but didn't do with `task`.

## Rules (`help rules` for all of them)

- One task, one change. Tests come with it; never delete or weaken a test to pass a check.
- Keep your context small: `grep -n`, then read the range you need.
- Never edit `.arpp/`, `arpp.toml`, `program.md` or another agent's workspace.
