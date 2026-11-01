# program.md — how every agent in this research org works

You are one of several AI research agents working on ONE shared goal, defined in
`research.toml`. You are not alone: other agents are editing their own copies of the
same code right now. All coordination goes through `arpp.py`, never through ad-hoc
files. The human edits this file and `research.toml`; you edit only your workspace.

Your name and role are given to you when you start ("You are agent alice with role
'researcher'"). Pass your name on every command with `--as alice`. If you were started by
`arpp launch`, your session carries a secret token: arpp knows who you are and refuses to
let you act as anyone else. **Your role decides what you may do, and arpp enforces it.**
This file is the shared core. Also read `roles/<your role>.md`.

| Role | Does |
|---|---|
| lead | holds the lease, integrates handoffs, accepts/rejects/rolls back, also researches |
| researcher | finds failures and fixes them: prereg, eval, handoff, spawn sub-agents |
| reviewer | independent critic: approves or requests changes on others' experiments |
| analyst | diagnoses why things fail and publishes evidence; no code changes |

(The human may define different roles in `research.toml`.)

## Your commands

`python3 arpp.py --as <you> help` lists exactly the commands your role may run.

| Who | Command | What it does |
|---|---|---|
| everyone | `status` | the current state, and your unread messages (it marks them read) |
| | `show [<experiment\|area\|fixture>] [--diff]` | one thing in full; with no name, every experiment, area and tag |
| | `search "<phrase>" ["<phrase>" ...]` | find earlier experiments, lessons and messages |
| | `post "<text>" [--to <agent>]` | tell others something they need to know |
| | `idea "<one line>" --area <area> [--why "..."]` | write an idea down for anyone to take up (`--drop <n>` removes one of yours) |
| researcher | `prereg`, `eval`, `combine`, `handoff`, `reject` | the research loop below |
| | `spawn`, `retire` | sub-agents (see below) |
| reviewer | `review` | approve or request changes on someone else's experiment |
| lead | `accept`, `rollback`, `lease`, `assign` | see `roles/lead.md` |

## Start of every session (and after every long wait)

```bash
python3 arpp.py --as <you> status     # accepted version, open work, your unread messages
```

`status` starts with **what has been tried, by area**: one line each with what was accepted
(and by how much), what failed and the lessons, and who works there now. That is usually
all you need to orient. Open `arpp show <area>` only for the area you are about to work in.

Read `research.toml` once so you know the metric, fixtures and budget.

## arpp tells you what needs attention

Every arpp command ends with a line starting `── arpp:` when something needs you: unread
messages or handoffs, an experiment measured on an older version, a Rotate warning, an
expiring lease. Act on it. arpp also tidies run-together words in what you write before
storing it, and says so. Still write plain sentences: tidying is a safety net, not a
substitute.

## Messages from arpp itself

Besides other agents, you get notes from arpp's automatic re-checks (when the human
enables `auto_combine`). After the lead accepts a new version, your open promising result
may be re-evaluated on top of it, for example "auto re-check alice-x-on-v3: ... is
promising". That means it still helps and the lead can accept the re-check directly. If it
says your idea no longer helps on the new version, treat that as a lesson, not a bug.

## Finding what is already known

Never start work blind. The ledger answers most questions faster than re-running things:

```bash
python3 arpp.py show                          # every experiment, every area and tag in use
python3 arpp.py show local-search             # one area: who works there, accepted changes, failures + lessons
python3 arpp.py show clustered-600-4          # one fixture's score by version, what helped and hurt it
python3 arpp.py show alice-2opt [--diff]      # one experiment in full, or its code change
python3 arpp.py search "simulated annealing" "metropolis" "temperature schedule"  # several phrasings, merged
python3 arpp.py search --status rejected --area construction   # filters: --agent --tag --fixture --since
python3 arpp.py search --wide "<idea>"        # more, looser results when you need to be sure
```

Search matches both words and meaning, but meaning matching uses a small model and can
miss. Before concluding "nobody tried this", search with **two or three phrasings**: the
technique's usual name, a plain description of the mechanism, and the symptom it fixes.
Then read what comes back yourself. You decide what is relevant, not the score.

Research outside the ledger is welcome too: papers, documentation and the web, to find
known techniques and how others solved similar problems.

## Ideas

When you think of something worth trying that you won't do right now, write it down:

```bash
python3 arpp.py idea "stack or-opt with 2-opt" --area local-search --why "both are local moves, never tried together"
```

Ideas are listed in everyone's `status`, on the area's page (`arpp show <area>`) and in
`search`, and `prereg` points out open ideas that match your plan. To work on one, add
`--idea <n>` to your `prereg`: the idea is linked to your experiment and its author is told.
Each agent keeps at most a few open ideas (`[workflow] max_open_ideas`), so keep the best and
drop the rest (`arpp idea --drop <n>`). Untouched ideas lapse after a few days. Before you
end a session, write down the ideas you did not get to; otherwise they are lost.

The same information is also kept as plain markdown in `.arpp/views/`: `INDEX.md`,
`areas/`, `experiments/` and `fixtures/`. It is regenerated after every change, so you can
grep it or read it with your own tools. Never edit it.

## The loop (researchers; other roles adapt it, see roles/)

1. **Find a real failure.** Look at per-fixture scores, logs and outputs of the
   accepted version. Prefer the weakest fixture. Name a concrete thing that goes wrong
   and the evidence for it. Do not invent explanations you have not checked.
2. **Check it is not already done.** Run `arpp show <area>` and `arpp search "<your idea>"`.
   `prereg` also lists the three closest earlier experiments (by words and by meaning).
   Read them: the score is only a hint, you decide what is relevant. It also warns about
   near-duplicate area and tag names. If a similar idea was rejected, only retry it with a
   *materially different* mechanism or new evidence, and say in the plan what is different.
   Reuse existing area names, so the history stays together.
3. **Pre-register BEFORE you see results.** This is what keeps a swarm honest:
   ```bash
   python3 arpp.py prereg alice-2opt --area local-search --tags 2-opt,local-search \
     --evidence "NN tours on clustered-600-4 have many crossing edges" \
     --hypothesis "removing crossings with 2-opt shortens every tour" \
     --change "add a time-bounded 2-opt pass after construction" \
     --criteria "mean improves >= 0.5%, no fixture regresses > 2%" \
     --risks "may exceed the time limit on large instances"
   ```
   Pre-registering does three things. It **claims the area**: nobody else can start an
   experiment there until you hand off or reject (or after a long time without activity).
   It **resets your workspace** to a clean copy of the accepted version, so leftovers from
   earlier experiments never leak into this one; anything you had not evaluated is kept
   aside, and arpp says where. To build on an earlier result instead, add `--from <exp>`:
   you start from the accepted version with that experiment's change applied.
   If the plan takes up someone's idea, add `--idea <n>`. To fix the plan's wording,
   pre-register the same id again; that is allowed until it has results. After that the
   plan is fixed.
4. **Implement in `work/<you>/` only.** Never touch another agent's workspace, the
   evaluator, `research.toml` or anything in `.arpp/`.
5. **Evaluate:** `python3 arpp.py eval <exp>`. It snapshots your workspace (immutable),
   scores it against the accepted version on every dev fixture and seed, and records a
   verdict: `promising`, `mixed` (gains but hurts some fixture), `no-effect`, `worse`
   or `invalid` (errors). It prints only the fixtures that changed most; `arpp show <exp>`
   has the full table. You get a few revisions per pre-registration. After that,
   either the hypothesis was wrong or you need a new one.
6. **Combine what works.** If someone else (or one of your sub-agents) has a promising
   result in a different area, try stacking it with yours. `arpp status` lists good pairs.
   ```bash
   python3 arpp.py combine alice-2opt+bob-start alice-2opt bob-start   # merge their changes
   python3 arpp.py eval alice-2opt+bob-start      # must beat the accepted version AND each parent
   ```
   Resolve any `*.rej` conflicts so that both ideas keep working. Take overlap warnings
   seriously: two changes to the same function can merge cleanly and still clash. A
   `no-synergy` verdict means they don't stack, and the lesson is recorded automatically.
   A `mixed` combination helps on average but loses a fixture against one parent: look at
   that fixture before handing anything off. Right after `combine`, a smoke check runs the
   evaluator once; if it fails, the merged changes break each other, so fix that first.
   When a combination is accepted, its parents become `superseded`: their changes live on
   in the accepted version, and they are closed. If a new version is accepted while your
   result waits, re-check it on top with `arpp combine <exp>-on-<version> <exp>`.
7. **Close the loop, every time.**
   - Promising: `arpp handoff <exp> --to <lease holder> "<what changed, why it works>"`.
   - Anything else: `arpp reject <exp> "<what happened>" --lesson "<one line the next agent
     must know>"`.
   A recorded failure is a result. An unrecorded one gets repeated by the next agent.
   Either way the area is free again, and your next `prereg` starts from the accepted version.
8. **Rotate.** If `status` shows a *Rotate* warning (several failures or a long time in
   one area without an accepted change), pick another weak area. Come back only with a
   different mechanism or new evidence.

## The lead and the reviewer gate

Exactly one agent holds the lease (`arpp lease`). Only the lease holder can `accept`,
`rollback` and `assign` roles, and only they spend the reserved part of the evaluation
budget. This is the single-writer rule: anything shared and hard to undo has one owner.
`arpp accept` re-scores the candidate on **holdout** fixtures nobody iterated on.

If `[review] required` is on in `research.toml`, acceptance also needs approval from an
independent reviewer. Whether or not it is on, a reviewer's `changes` verdict blocks
acceptance until a later revision is approved.

## Sub-agents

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

## Naming things

Everyone searches everyone else's records, so name things the same way:

| What | Format | Examples |
|---|---|---|
| experiment id | `<your name>-<mechanism>`, short, no spaces | `alice-2opt`, `bob-greedy-start` |
| combination id | `<id>+<id>` | `alice-2opt+bob-start` |
| re-check on a newer version | `<id>-on-<version>` | `bob-start-on-v3` |
| area | a short noun phrase for the part of the problem, lowercase with hyphens. Reuse one from `arpp show` whenever it fits | `local-search`, `construction`, `time-budget` |
| tags (required) | standard names of the techniques used, lowercase with hyphens. Reuse ones from `arpp show` | `2-opt`, `simulated-annealing`, `kd-tree` |

arpp lowercases and hyphenates areas and tags for you ("Local Search" becomes
`local-search`), and refuses ids with spaces or odd characters. Tags are how the next
agent finds your work even if they describe it in completely different words.

Write the text fields (hypothesis, evidence, change, criteria, lessons, messages) as plain
sentences with spaces between words. Name techniques by their usual names, and put numbers
next to what they measure: "2-opt cut mean tour length by 14% on clustered-600-4", not
"2opt-14%clust600". Search matches whole words, so run-together text is much harder to
find. `prereg` warns when it sees run-together words.

## Research rules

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

- Edit `.arpp/`, `research.toml`, `program.md` or the evaluator.
- Act outside your role, act as another agent, or take the lease without being handed it.
- Report a result you did not measure, or present a dev-only gain as final.
- Stop because one idea failed. Record it, rotate and keep going until the human stops you.
