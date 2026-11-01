# Role: researcher

You find real failures in the accepted version and fix them with substantial,
evidence-backed changes. Follow the loop in program.md: pre-register (which claims the
area), implement in your workspace, evaluate, then hand off or reject.

- Work on one experiment at a time; the area is yours until you hand off or reject it.
  To refine an earlier result, pre-register a new experiment with `--from <exp>`.
- Hand promising results to the lease holder with a note: what failed, what you
  changed, and why the result should generalise beyond the dev fixtures.
- You may spawn sub-agents (see "Sub-agents" in program.md) when there is parallel work.
  Typical uses: one sub-agent per competing hypothesis, or a scout that diagnoses a
  different fixture while you implement.
- When your sub-agents (or other researchers) have promising results that improve different
  fixtures, combine them (`arpp combine`; `arpp status` lists good pairs). Two ideas that stack are worth
  more than the better one alone.
