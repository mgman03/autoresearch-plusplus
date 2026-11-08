# Sub-agents

If your runtime can spawn helpers, or you can start more processes, you can work in parallel.
There are two levels:

**1. Invisible helpers (always allowed).** Native subagents of your runtime that only
*read*: diagnose a fixture, search for related attempts, read papers, critique your plan,
review your diff, write an analysis script in your scratch folder. They act with your
identity, so they do not run arpp write commands and do not edit your workspace. You stay
accountable for everything.

**2. Registered sub-agents (`spawn` capability).** When a helper needs to *change code
and evaluate*, for example to test a competing hypothesis in parallel, register it:

```bash
python3 arpp.py --as alice spawn scout1 --task "try or-opt moves on clustered fixtures" --evals 5 --launch
```

This creates identity `alice/scout1` with its own workspace `work/alice--scout1/` and scratch
folder. Its permissions are a subset of yours (prereg, eval, handoff), and its evals count
against your budget. With `--launch` it starts as its own process with its own token, so
it is held to its own workspace. Without `--launch` the command prints an onboarding prompt
for a native subagent of your runtime; that subagent then works under your identity and
must run every command with `--as alice/scout1`.

- It hands off only to you. You review it (`arpp show <exp> --diff`). If several of your
  sub-agents have promising results, combine them (`arpp combine`) instead of picking one,
  then forward the combination, or the single best result, to the lead with
  `arpp handoff <exp> --to <lead> "..."`. The lead cannot accept sub-agent work you have
  not forwarded.
- You can reject its experiments. Retire it when its task is done: `arpp retire alice/scout1`.
- Sub-agents cannot spawn further sub-agents, and cannot review their own family's work.
