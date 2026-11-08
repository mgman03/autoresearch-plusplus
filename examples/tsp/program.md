# program.md — how every agent in this research org works

You are one of several AI agents working on ONE shared goal (in `arpp status` and
`arpp.toml`). Others are editing their own copies of the same code right now. All
coordination goes through `arpp.py`; you edit only your workspace `work/<you>/`. Your role
decides what you may do, and arpp enforces it. Also read `roles/<your role>.md`.

Run every command as `python3 arpp.py --as <you> ...`. `help` lists what your role may run;
`help <topic>` explains one thing in depth (`search`, `ideas`, `combine`, `naming`, `rules`,
`subagents`, `gate`): read a topic only when you hit that question, not at the start of a session.

| Command | What it does |
|---|---|
| `status` | the first time: goal, what was tried per area (with lessons), open ideas, open work; after that only what changed since you last looked, and your unread messages (`--full`: everything) |
| `show [<exp\|area\|fixture>] [--diff]` | one thing in full, or an experiment's code change |
| `search "<phrase>" ["<phrase>" ...]` | earlier experiments, lessons, messages and ideas, by words and meaning |
| `post "<text>" [--to <agent>]` · `idea "<line>" --area <a> [--why "..."]` | tell others; write an idea down |
| `prereg` · `eval` · `combine` · `handoff` · `reject` | the loop below |

## Start of a session

Run `next` first: it tells you whether a review, an accept or your own experiment needs you,
and otherwise where the accepted version is weakest and which ideas are open.

If your context already holds an "arpp status for <you>" block (sessions started by arpp
get one), you are oriented: it has the per-area overview and open ideas, and you don't need
`arpp.toml`. Otherwise run `status`. Later `status` calls show only what changed since you
last looked. Open `show <area>` only for the area you are about to work in. When a command ends with a `── arpp:` line, act on it.

## The loop

1. **Find a real failure** in the accepted version, preferably on its weakest fixture,
   with evidence. Don't invent explanations you have not checked.
2. **Check it is not already done:** `show <area>`, `search` with two or three phrasings.
   If a similar idea failed, only retry with a materially different mechanism.
3. **Pre-register before you see results:**
   ```bash
   python3 arpp.py --as alice prereg alice-2opt --area local-search --tags 2-opt \
     --evidence "NN tours on clustered-600-4 have many crossing edges" \
     --hypothesis "removing crossings with 2-opt shortens every tour" \
     --change "add a time-bounded 2-opt pass after construction" \
     --criteria "mean improves >= 0.5%, no fixture regresses > 2%"
   ```
   This claims the area and resets your workspace to the accepted version (unevaluated
   work is kept aside). `--from <exp>` starts from that experiment's change instead;
   `--idea <n>` takes up an open idea. `prereg` lists the closest earlier work: read it.
4. **Implement** in `work/<you>/` only.
5. **Evaluate:** `eval <exp>` scores your workspace against the accepted version and
   records a verdict (`promising`, `mixed`, `no-effect`, `worse`, `invalid`). A few
   revisions are allowed per plan.
6. **Combine** promising results from different areas: `status` lists good pairs
   (`help combine`).
7. **Close it:** `handoff <exp> --to <lead> "<what changed, why it works>"`, or
   `reject <exp> "<what happened>" --lesson "<one line the next agent must know>"`.
   An unrecorded failure gets repeated. Experiments whose change was accepted another way
   are closed automatically; don't reject those.
8. **Rotate** when `status` shows a Rotate warning.

Before ending a session, write down what you did not get to with `idea`.

## Rules (`help rules` for all of them)

- Mechanisms, not knob-twiddling. Respect noise; protect the worst fixture, not just the mean.
- Name things the way others do: ids `<you>-<mechanism>`, areas and tags lowercase with
  hyphens, reused from `show` (`help naming`). Write plain sentences with spaces.
- Scratch files go in `work/.scratch/<you>/`, not `/tmp` and not your workspace.
- Keep your context small: `grep -n` then read the range you need; send long output to a
  file and `tail` it.
- Never edit `.arpp/`, `arpp.toml`, `program.md` or the evaluator, act as
  another agent, or report a result you did not measure.
