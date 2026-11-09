# Rules for software tasks

- **One task, one change.** Keep a change to what its task asks. File other things you
  notice with `arpp task`.
- **Tests come with the change.** Every behaviour you add or fix gets a test that fails
  without your change. Never delete or weaken a test to make a check pass; if a test is
  wrong, say so in the handoff and let the reviewer decide.
- **Follow the spec and the existing code.** Match the style, names and structure around
  you; read the relevant part of the spec before changing behaviour.
- **Read before you write.** `arpp show <area>` and `arpp search` show earlier attempts and
  why they failed.
- **Scratch goes in `work/.scratch/<you>/`**, not `/tmp` and not your workspace.
- **Keep your context small.** `grep -n` first, then read the range you need; send long
  output to a file and `tail` it.
- **Never** edit `.arpp/`, the config, `program.md` or another agent's workspace, act as
  another agent, or claim a check passed without running it.
