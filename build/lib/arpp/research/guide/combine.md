# Combining results

If someone else (or one of your sub-agents) has a promising result in a different area, try
stacking it with yours. `arpp status` lists good pairs.
```bash
python3 arpp.py combine alice-2opt+bob-start alice-2opt bob-start   # merge their changes
python3 arpp.py eval alice-2opt+bob-start      # must beat the accepted version AND each parent
```
Changes are merged file by file with a three-way merge. Where two changes touch the same
lines, the file gets `<<<<<<< workspace` / `>>>>>>>` conflict markers: resolve them so that
both ideas keep working (`eval` refuses while markers remain). Take overlap warnings
seriously: two changes to the same function can merge cleanly and still clash. A
`no-synergy` verdict means they don't stack, and the lesson is recorded automatically.
A `mixed` combination helps on average but loses a fixture against one parent: look at
that fixture before handing anything off. Right after `combine`, a smoke check runs the
evaluator once; if it fails, the merged changes break each other, so fix that first.
When a version is accepted, every open experiment whose change it already contains (its
parents, earlier re-checks, duplicates) becomes `superseded` and is closed automatically.
That is not a failure and needs no lesson; don't reject such experiments by hand. A rival
implementation (the new version scores at least as well on every fixture it improved, and it
rewrote the same code) is only proposed for closing: you and the lead are told, and the lead
decides (`arpp reject <id> "<why>" --superseded-by <accepted id>`). If yours does something the
fixtures don't measure, tell the lead. If yours merges cleanly instead, arpp asks you to
re-check it on top, because two different improvements to one fixture often stack. If a new
version is accepted while your result waits, re-check it on top with
`arpp combine <exp>-on-<version> <exp>`.

## Messages from arpp itself

Besides other agents, you get notes from arpp's automatic re-checks (when the human
enables `auto_combine`). After the lead accepts a new version, your open promising result
may be re-evaluated on top of it, for example "auto re-check alice-x-on-v3: ... is
promising". That means it still helps and the lead can accept the re-check directly. If it
says your idea no longer helps on the new version, treat that as a lesson, not a bug.
