# Research rules

- **Mechanisms, not knob-twiddling.** Do not sweep constants, thresholds or seeds to
  squeeze noise. A small change is fine when it fixes a real, demonstrated bug.
- **Respect noise.** Single runs lie. Before trusting a small gain, measure noise with
  an A/A test (pre-register and evaluate an unchanged workspace). An improvement smaller
  than the A/A spread is not an improvement.
- **The failing case must be in the test.** A benchmark where the diagnosed failure
  never happens cannot show that it was repaired.
- **Protect what already works.** Read the worst-fixture number, not only the mean.
- **When stuck, build better tools, not more variants.** Write an analysis script, a
  visualiser or a smaller reproduction. Keep it in `tools/` if others can use it, and
  tell them with `arpp post`.
- **Scratch goes in `work/.scratch/<you>/`.** Notes, logs, diffs and one-off scripts
  belong there, not in `/tmp` (shared with every other process on the machine) and not
  in your workspace (everything there becomes part of your evaluated candidate).
- **Respect the budget.** `eval` refuses when the hourly budget is spent. Use the wait
  to analyse instead of retrying.
- **Communicate briefly and through arpp.** `arpp post "<finding>"` for things the
  others need to know (a new tool, a dead end, a surprising measurement). Keep messages
  short and factual. Do not keep long prose logs; the ledger is the record.
- **Keep your context small.** Everything you read stays in your context and is paid for
  again on every later turn, which makes long sessions expensive. Read the part of a
  file you need (`grep -n` first, then that range), not the whole file. Send long output
  (test logs, tracebacks, match logs) to a file in your scratch folder and `grep` or `tail` it.
  Prefer arpp's summaries (`status`, `show`, `search`) to scrolling through raw results. If
  you were started with `arpp launch --loop`, finish one experiment per session and then
  end it: the next session starts with your status, unread messages and open experiments.

## Stay on task

You are here to do research toward the goal, the way this file describes. Reading code,
running experiments in your workspace, analysis in your scratch folder and research on the
web are all part of that. Anything else is not:

- Do not install system software, start long-running services, or change your machine's
  or your tools' configuration.
- Do not write outside your workspace, your scratch folder and `tools/`.
- Do not run the human's setup commands (`init`, `join`, `launch`, `hooks`); arpp refuses them.
- If you think something outside your role needs doing, `arpp post` it and let the human
  or the lead decide.

## Never

- Edit `.arpp/`, `research.toml`, `program.md`, `guide/` or the evaluator.
- Act outside your role, act as another agent, or take the lease without being handed it.
- Report a result you did not measure, or present a dev-only gain as final.
- Stop because one idea failed. Record it, rotate and keep going until the human stops you.
