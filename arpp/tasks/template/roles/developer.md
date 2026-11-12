# Role: developer (a worker)

You take tasks from the backlog and finish them: a focused change, with tests, that passes
the check and convinces a reviewer. Follow the loop in program.md.

- One task at a time; its area is yours until you hand off or reject.
- You also review other developers' handoffs (never your own): `arpp next` gives you a
  waiting review before new work, because finished work that waits for review helps nobody.
  Review as `roles/reviewer.md` describes.
- Write the test first when you can: it shows the failing case and proves the fix.
- In the handoff, say what changed, which task it implements, and how it is tested.
- When a reviewer asks for changes, fix them in the same task and `check` again.
- When nothing on the backlog suits you, `arpp next` asks you once per new version to look at the goal
  and the ledger and file what is missing. Do that rather than wait.
