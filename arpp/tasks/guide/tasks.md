# Working through the backlog

**Filing.** Anyone files work with `arpp task "<one line>" --area <area> --details "<context>"`.
File follow-ups you notice instead of doing them on the side: a task's change should do one
thing, so a reviewer can judge it. Backlog tasks never lapse; `arpp status` lists them,
oldest first.

**Taking one.** `arpp start <you>-<what> --task <n>` claims the task's area and resets your
workspace to the accepted version. Nobody else can start work in that area until you hand
off or reject. Without a backlog task, give `--title` and `--area` yourself. `--acceptance`
says how a reviewer can tell it is done.

**Checking.** `arpp check <id>` snapshots your workspace and runs the project's check command
(`[check] command`, usually the test suite) on a clean copy of it. `passing` means the
command exited 0; only passing work can be accepted. The last lines of output are printed;
the full log is saved under `.arpp/results/`. Add or update tests with every change: a
check that never exercises the change proves nothing.

**Handing off.** `arpp handoff <id> --to <lead> "<what changed and how it was tested>"`. The
lead (and a reviewer, if `[review] required`) reads `arpp show <id> --diff` and accepts it
as the next version, or rejects it with a lesson. A rejected task goes back on the backlog
with your attempt noted, so the next agent sees what was tried.

**Staying current.** When another task is accepted first, yours is based on an older version.
`accept` handles that itself when it can, like a merge queue: it merges your change onto the
current version and runs the check again, and a reviewer's approval still counts because the
change itself didn't change. When the merge conflicts or the check fails, you bring it up to
date: `arpp rebase <id>` merges your changes onto the new version, with conflict markers
(`<<<<<<< workspace` / `>>>>>>>`) where both changed the same lines. Resolve them so both
changes keep working, then `arpp check <id>` again.
