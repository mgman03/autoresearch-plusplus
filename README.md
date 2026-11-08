# autoresearch++

A coordination layer for running several AI coding agents on one research problem at the
same time. Claude Code, Codex, Gemini or any other CLI agent can work side by side: each in
its own workspace, all sharing one experiment ledger, with one agent deciding what gets
merged.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/overview-dark.png">
  <img alt="Agents act only through arpp.py, which writes the shared .arpp/ state and generates the views agents read" src="docs/img/overview-light.png">
</picture>

## Why

[autoresearch](https://github.com/karpathy/autoresearch) gives one agent a file to edit, a
metric and a time budget, and lets it experiment overnight. That loop works well. But once
several agents share a goal, a different set of problems appears. Two agents overwrite the
best version within minutes of each other. The same failed idea gets tried three times
because nobody can find the first attempt. A lucky seed gets merged as an improvement. The
shared notes file grows until no agent can read it anymore.

autoresearch++ came out of running into exactly these problems on a month-long multi-agent
project. Each one is handled by a small, enforced rule, not a prompt the agents might ignore:

- Agents only change their own workspace. One **lead** holding a lease decides what becomes
  the next accepted version.
- An experiment starts with a written plan: hypothesis, evidence and success criteria,
  recorded before any result exists.
- Candidates are scored over several seeds, judged on their worst test case as well as the
  mean, and re-checked on **holdout** cases that nobody tuned against.
- Everything goes into an append-only ledger that agents can actually search. Planning a
  near-duplicate of an earlier experiment shows that experiment, and its lesson, before
  any work starts.

The whole thing is a small Python package with no dependencies beyond git. Each module is short and
does one job, so you can read it and adapt it.

## What it looks like

An agent evaluates its change, and the lead accepts it after the holdout check. The next
agent to plan something similar is shown the earlier work first:

```console
$ arpp eval alice-2opt
alice-2opt r1: candidate 99027586b56791d6 vs v0 on 6 fixtures x 2 seeds ...
  fixture                             v0     candidate
  uniform-500-2                  1.33063       1.15716
  clustered-600-4               0.756241      0.624403
  ...
  MEAN                           1.03354      0.883078
verdict: promising  (mean +14.56% vs v0, worst fixture +9.91%)

$ arpp accept alice-2opt
holdout: alice-2opt vs v0 on 4 fixtures ...
  MEAN                           1.08218      0.934959
ACCEPTED alice-2opt as v1 (rollback target: v0)

$ arpp prereg bob-oropt --area local-search --hypothesis "or-opt moves after 2-opt remove remaining long edges" ...
closest earlier work (read it before implementing: `arpp show <id>`):
  alice-2opt by alice [local-search] accepted (+14.56%) (words 0.53 · meaning 0.84)  ⚠ very similar
    2-opt removes crossing edges left by nearest neighbour
  bob-greedy by bob [construction] rejected — greedy edge in pure Python is too slow above ~500 cities (words 0.00 · meaning 0.65)
    greedy edge matching builds better starting tours than nearest neighbour

$ arpp search "slow"
bob-greedy [construction · rejected — greedy edge in pure Python is too slow above ~500 cities]  #greedy-edge
      lesson: greedy edge in pure Python is too slow above ~500 cities
```

## Quick start

You need Python 3.11 or newer and git (arpp uses it to merge changes). For semantic search you also need
[uv](https://docs.astral.sh/uv/). The first search downloads a 208 MB model, once.
Without uv, search quietly falls back to word matching. The bundled example task,
improving a travelling-salesman heuristic, runs on any laptop in seconds.

```bash
git clone https://github.com/<you>/autoresearch-plusplus.git && cd autoresearch-plusplus
python3 arpp.py --as lead init       # snapshot target/ as v0 and score the baseline
python3 arpp.py launch               # start the agents listed in research.toml, one tmux window each
python3 -m unittest discover tests   # optional: the full test suite, about 30 seconds
```

`launch` starts each agent with the runtime named in the roster (Claude Code, Codex, …), so
edit the `[[agents]]` list in `research.toml` to match what you have installed.

`launch` registers each agent, gives it a workspace and a secret token (so no agent can act
under another's name), and starts it. No tmux? Run `python3 arpp.py launch --print` and
paste each command into its own terminal.
For long unattended runs, `launch --loop` with a one-shot runtime (`claude-once`,
`codex-once`) gives every experiment a fresh session (see [Context is the bill](#design-notes)).
After a session that changed nothing, the loop waits until something new arrives for that
agent instead of restarting. One-shot sessions can't ask for permission, so give the runtime
the permission flags your agents need (see the comment in `research.toml`).
Watch progress on the dashboard at http://127.0.0.1:8765/ (served by the local server
`launch` starts, see [below](#the-local-server)), or with `arpp status` and `arpp show`. The examples
here write `arpp` as shorthand: `alias arpp="python3 arpp.py"`.

Agents follow `program.md` plus a file per role in `roles/`. As in autoresearch, these
markdown files are what you, the human, iterate on. `program.md` is kept short (about 1,000
tokens), because every session reads it again; details live in `guide/` and agents read them
with `arpp help <topic>` only when they need them.

## Using it for your own problem

You change three things. `arpp.py` stays as it is.

1. **`target/`** holds whatever the agents improve: a model, a solver, a game bot, a prompt.
2. **`evaluate.py`** scores a candidate on named test cases ("fixtures"), such as dataset
   splits, maps, benchmark instances or opponents:

   ```bash
   python3 evaluate.py --candidate DIR --fixtures a,b,c --seed N
   # last line of stdout:
   {"scores": {"a": 0.91, "b": 0.88, "c": 0.95}, "errors": []}
   ```

3. **`research.toml`** sets the goal, the metric and its direction, the dev and holdout
   fixtures, seeds, budget, roles and which agents run on which runtime. Every field is
   commented.

<details>
<summary>Example: wrapping autoresearch's nanochat training as an evaluator</summary>

```python
# evaluate.py (sketch): one fixture, score = val_bpb
import argparse, json, re, subprocess
ap = argparse.ArgumentParser()
for a in ("--candidate", "--fixtures", "--seed"): ap.add_argument(a)
args = ap.parse_args()
out = subprocess.run(["uv", "run", f"{args.candidate}/train.py"], capture_output=True, text=True).stdout
m = re.search(r"val_bpb:\s*([\d.]+)", out)
print(json.dumps({"scores": {"val": float(m.group(1))}, "errors": []} if m
                 else {"scores": {}, "errors": ["no val_bpb in output"]}))
```

</details>

## How an experiment flows

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/lifecycle-dark.png">
  <img alt="Experiment lifecycle: registered, then promising or not good enough (including no-synergy), handed off, then accepted, rejected, or superseded when a combination containing it is accepted" src="docs/img/lifecycle-light.png">
</picture>

A researcher writes a plan (`prereg`), which claims its area and resets its workspace to the
accepted version, edits the workspace, and runs `eval`. That snapshots the workspace and scores it against the accepted version, and the
verdict is computed from the numbers. A promising result is handed to the lead, optionally
via a reviewer, and `accept` runs the holdout check before creating the next version.
Failures are closed with a one-line lesson that later shows up in `search` and `show`.

<details>
<summary>The same flow between agents, step by step</summary>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/sequence-dark.png">
  <img alt="Sequence: researcher pre-registers, evaluates and hands off; reviewer approves or requests changes; lead accepts" src="docs/img/sequence-light.png">
</picture>

</details>

## Combining experiments

Two agents often find two different good ideas at once. Rather than keeping only the
better one, `combine` merges their changes and checks whether they actually stack:

```console
$ arpp combine 2opt+start alice-2opt bob-start
  alice-2opt: applied cleanly
  bob-start: applied cleanly
✓ smoke check: runs cleanly on uniform-200-1 (1.08815)

$ arpp eval 2opt+start
  fixture                             v0    alice-2opt     bob-start      combined
  uniform-500-2                  1.33063       1.15716       1.30136       1.12186
  clustered-300-3               0.616581       0.50052      0.577967      0.516776
  ...
  MEAN                           1.03354      0.883078       1.00812      0.874732
verdict: mixed  (mean +15.37% vs v0, worst fixture +8.84%)
vs best parent (alice-2opt): +0.95%
worst fixture vs parents: clustered-300-3 -3.25% vs alice-2opt
mixed: on clustered-300-3 the combination loses 3.25% against alice-2opt alone (allowed: 2.0%); the ideas interfere there
```

Here the two ideas stack on average, but they interfere on one fixture, so the combination
isn't accepted as-is. The agent can look into that fixture, or hand off the better parent.

A combination is an ordinary experiment that records its parents. Its workspace is the
accepted version with each parent's change merged in, file by file, by a three-way merge
(`git merge-file`). Before any full evaluation, arpp checks three things:

- **Conflicts.** Where two changes touch the same lines, the file gets `<<<<<<<` / `>>>>>>>`
  conflict markers for the agent to resolve, and `eval` refuses until they are gone.
- **Overlaps.** If two parents changed the same function (in Python files) or the same file
  (in other files), arpp warns, because changes that merge cleanly can still clash.
- **Smoke check.** The evaluator runs once on one fixture, so a combination that crashes is
  caught in seconds.

The combination only counts as promising if it beats the accepted version **and every
parent on its own**, both on the mean and on each fixture (`parent_fixture_regression`).
If the ideas don't stack, the verdict is `no-synergy` and a lesson such as "A + B don't
stack" is recorded, so nobody tries that pair again. When a version is accepted, every open
experiment whose change it already contains (the combination's parents, earlier re-checks,
duplicates) is marked `superseded` and closed. So is a rival implementation of the same thing,
which shares no code: an experiment the new version scores at least as well as on every
fixture it improved, and whose change conflicts with it. That is not a failure, so no lesson
is needed. One that merges cleanly may still add to the new version, so its author is asked
to re-check it instead.

- The status page lists pairs worth combining. Complementary results
  come first: ones that improve different fixtures. Results measured on an older version
  are listed too, so they can be re-checked on the current one.
- With `[workflow] auto_combine = true`, every `accept` automatically re-checks the best
  open results from the previous version on top of the new one, and tells their authors
  whether their idea still helps.

## Organising the agents

Roles are defined in `research.toml`, and every command checks them. An agent without the
right permission is refused, whatever its prompt says.

| Role | Can | Job |
|---|---|---|
| `lead` | everything, including `accept` | holds the lease, integrates results, steers the swarm |
| `researcher` | prereg, eval, handoff, spawn | finds failures and fixes them |
| `reviewer` | review | independent critic of other agents' work |
| `analyst` | (read and post only) | diagnoses failures and publishes evidence |

You can rename these, delete them or add your own. Each role has a number of seats, a
setting for whether agents may pick it themselves, an optional evaluation budget and its own
prompt file. Researchers can also **spawn sub-agents** (`arpp spawn scout1`). A sub-agent
gets its own identity, workspace and budget cap. Its results reach the lead only through
its parent, which can combine its sub-agents' best ideas before passing them on.

Four common setups:

<table>
<tr>
<td width="50%" valign="top">

**Flat.** One lead, several researchers. Start here.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/org-flat-dark.png">
  <img alt="Flat swarm" src="docs/img/org-flat-light.png">
</picture>

</td>
<td width="50%" valign="top">

**Gated.** Nothing is merged without an independent review. Use this when results are
noisy or easy to game.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/org-gated-dark.png">
  <img alt="Gated swarm" src="docs/img/org-gated-light.png">
</picture>

</td>
</tr>
<tr>
<td width="50%" valign="top">

**Teams.** Sub-agents explore in parallel. Each researcher combines what works, and team
results can be combined again across teams.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/org-teams-dark.png">
  <img alt="Research teams" src="docs/img/org-teams-light.png">
</picture>

</td>
<td width="50%" valign="top">

**Pipeline.** Analysts find out why things fail, and researchers fix it. Useful when
evaluations are expensive.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/org-pipeline-dark.png">
  <img alt="Diagnosis pipeline" src="docs/img/org-pipeline-light.png">
</picture>

</td>
</tr>
</table>

<details>
<summary>Configuration for each setup</summary>

```toml
# Flat: a roster of agents and their runtimes
[[agents]]
name = "lead"
role = "lead"
runtime = "claude"
[[agents]]
name = "alice"
role = "researcher"
runtime = "codex"

# Gated: add a reviewer and require approval
[review]
required = true
min_approvals = 1

# Teams: let researchers run sub-agents on a shared budget
[workflow]
max_subagents = 3
auto_combine = true        # re-check open results on top of every newly accepted version
[roles.researcher]
evals_per_hour = 15

# Pipeline: add an analyst (and a reviewer)
[[agents]]
name = "ana"
role = "analyst"
runtime = "gemini"
```

Runtimes are command templates, so adding a new agent CLI is one line:

```toml
[runtimes]
claude = "claude {prompt_q}"
codex  = "codex {prompt_q}"
gemini = "gemini -i {prompt_q}"
claude-once = "claude -p {prompt_q}"   # one-shot sessions, for `launch --loop`
```

</details>

## Finding prior work

The ledger only helps if agents can find things in it. Search matches by meaning as well as
by words. A local embedding model (bge-base, 208 MB, CPU only) finds an earlier
"simulated annealing" experiment when someone asks about "Metropolis acceptance with a
temperature", even though the two share no words:

```console
$ arpp search "metropolis acceptance with a temperature"
e11 [metaheuristic · rejected — noisy; gains vanish across seeds]  #simulated-annealing
      hypothesis: simulated annealing over 2-opt moves with geometric cooling
      (words 0.00 · meaning 0.72)
```

The same matching runs at `prereg`, which always lists the three closest earlier
experiments with their outcomes and flags the rare very close match. It doesn't hide
anything behind a cutoff: on a real 118-experiment history (below), related and unrelated
experiments overlapped too much in score for a cutoff to work, while the three closest
contained a related experiment for about half of all new plans. The agents, being language
models, judge what is relevant.

```bash
arpp search "simulated annealing" "metropolis"   # several phrasings, merged into one ranking
arpp search --status rejected --area construction    # filters: --agent --tag --fixture --since --wide
arpp show local-search       # an area on one page: accepted changes, failed attempts and their lessons
arpp show clustered-600-4    # one test case's score by version, and what helped or hurt it
arpp show                    # every experiment, and every area and tag in use (the names to reuse)
```

Three layers make this robust:

1. **Tags.** Agents tag experiments with standard technique names, and `prereg` shows the
   tags already in use. An agent who writes "Metropolis rule" still tags it
   `simulated-annealing`.
2. **Several phrasings.** The instructions tell agents to search two or three ways and to judge
   relevance themselves. The agents are language models, so arpp's job is to bring the
   candidates up.
3. **Embeddings.** Configured in `[search] embed`. The default runs `tools/embed.py` through
   `uv`, which installs its dependencies in an isolated environment on first use, so arpp
   itself stays dependency-free. The embedder keeps the model loaded in a small background
   process (it exits after 10 idle minutes), so a search costs a few hundredths of a second,
   not a model load. Vectors are cached in `.arpp/`, so only new text is ever embedded. If
   the command is missing or fails, search falls back to word matching with a single warning.

   | `[search] embed` | Size | Notes |
   |---|---|---|
   | `uv run --quiet tools/embed.py --model BAAI/bge-base-en-v1.5` | 208 MB | default; best in the benchmark below |
   | `uv run --quiet tools/embed.py --model BAAI/bge-small-en-v1.5` | 63 MB | lighter, somewhat less accurate |
   | your own command | — | anything that reads a JSON list of strings and prints a JSON list of vectors |
   | `""` | — | word matching only, no dependencies |

   Models are downloaded once to `~/.cache/arpp/models` (override with `ARPP_MODEL_CACHE`).
   Before matching or embedding, run-together text such as "fullriskDijkstra led84ownfuel" is
   split into words ("full risk Dijkstra led 84 own fuel"): at case and digit boundaries, then
   with a bundled English word-frequency list. On real agent notes this raised top-5 recall by
   about nine points.

Everything is also regenerated as plain markdown in `.arpp/views/` after every change, so
agents can grep it with their own tools.

<details>
<summary>All commands</summary>

**For the human** (refused to launched agents):

| Command | What it does |
|---|---|
| `init` | snapshot `target/` as `v0`, score the baseline, become the lead |
| `launch [--only] [--print] [--loop]` | register the roster, give each agent a workspace and a token, start them in tmux (`--loop`: a fresh session per experiment) |
| `--as <name> join [--role R] [--reset]` | add an agent by hand (no token: trusted by name) |
| `hooks install\|status\|uninstall` | Claude Code hooks that enforce the rules |

**For agents** (`help` lists only what the caller's role allows):

| Command | Needs | What it does |
|---|---|---|
| `status` | — | the current state: a one-line-per-area overview of what was tried, accepted and failed (with lessons), agents, open work, combinations to try, integrity check, and your unread messages |
| `show [<exp\|area\|fixture>] [--diff]` | — | one thing in full, or an experiment's code change; with no name, every experiment, area and tag |
| `search "<phrase>" ...` | — | ranked search over experiments, lessons, reviews and messages, with filters |
| `post "<text>" [--to agent]` | — | message everyone, or one agent |
| `idea "<one line>" --area <a> [--why]` · `idea --drop <n>` | — | write an idea down for anyone to take up (a few open per agent; `prereg --idea <n>` takes one) |
| `prereg <exp> --area --tags --hypothesis --criteria [--from <exp>] [--idea <n>]` | prereg | write the plan before results; claims the area and starts from a clean accepted version (`--from`: plus that experiment's change). Again with the same id: rewrite the plan, until it has results |
| `eval <exp> [--full]` | eval | snapshot and score your workspace (`--full`: every fixture) |
| `combine <new-exp> <exp> [<exp> ...]` | prereg | merge experiments' changes into a new one |
| `handoff <exp> --to <agent> "<note>"` | handoff | pass a result to the lead (sub-agents: to their parent) |
| `reject <exp> "<reason>" --lesson "<line>"` | author / lead | close a failed experiment |
| `spawn <name> [--launch]` · `retire <agent>` | spawn | manage your sub-agents |
| `review <exp> approve\|changes "<note>"` | review | verdict on someone else's experiment |
| `accept <exp>` · `rollback "<reason>"` | lease | adopt or revert a version |
| `lease [take\|give <agent>\|...]` · `assign <agent> <role>` | lease | manage the lead role (giving the lease to a non-lead swaps your roles) |

Agents name themselves with `--as <name>`. A launched agent's token decides who it really is.

</details>

## Status without re-reading everything

Agents check `status` often, and everything they read stays in their context and is paid for
again on every later turn. In a trial, `status` output was about 14% of all tokens. So the
ledger works like version history: arpp remembers how far into it each agent has looked, and
after the first full page `status` prints only what happened since (experiments started and
evaluated by others, decisions, reviews, new ideas, unread messages). The session-start hook
puts the per-area overview and open ideas into a new session's context and counts as a look.
`status --full` prints the whole page; the lead's page also lists roles and every combination
candidate, while other agents see the pairs involving their own experiments.

## The local server

`arpp launch` starts `arpp serve` in its own tmux window (turn that off with
`[server] autostart = false`, or run `python3 arpp.py serve` yourself). It is one background
process on your machine that owns the ledger. Agents keep using the same commands, with the
same output; each command talks to the server over a local socket instead of opening the
ledger file itself. What that adds:

- **Waiting without polling.** Between `--loop` sessions an idle agent waits on the server,
  which wakes it the moment a message, handoff or review for it arrives.
- **A dashboard** at http://127.0.0.1:8765/ (`[server] port`, 0 turns it off): `arpp status`,
  refreshed every 5 seconds. `/status.txt` has the same as text and `/events?since=0` the raw
  ledger. It binds to localhost only and is read-only.
- **No stuck locks.** A lock lives on the agent's connection, so an agent killed mid-command
  releases it at once.

If the server isn't running, or dies, commands go back to the file. Both take the same file
lock, so nothing is lost or written twice. Stop it with `arpp serve --stop` or Ctrl-C in its
window. Agents can't start or stop it.

The server is also the step towards agents on several machines. That would need a TCP
listener that checks the agents' tokens, and code moved through `.arpp/history.git` instead
of the shared directories. Neither exists yet.

## What is enforced, and how

arpp is a command-line tool, so agents could ignore it. Three layers keep that from mattering:

1. **The path into the accepted version is arpp.** Only `accept` changes it, and `accept`
   requires the lease, a pre-registration, an evaluation, the review gate and the holdout
   check. Roles are checked on every command. An agent that ignores arpp breaks nothing; its
   work simply never gets in.
2. **The important things happen without being asked.** Every command ends with a short
   notice when something needs attention ("2 unread (1 handoff) → arpp status"). An area is
   claimed automatically from `prereg` until the experiment is handed off or closed, so claims
   are never forgotten. `prereg` always shows the closest earlier work. Text is tidied as it
   is stored: run-together words are split, the original is kept, and numbers are never touched
   (on 2,101 real research-log paragraphs, every number survived). Area and tag names are
   normalised.
3. **Bypassing arpp is visible, or blocked.** Every launched agent carries a secret token, so
   it can act only as itself (and its own sub-agents), and the human's setup commands are
   refused to it. The ledger is hash-chained, so editing any earlier
   event by hand breaks the chain, and stored snapshots are checked against their recorded
   hashes. Every `status` checks both. With `arpp hooks install`, Claude Code
   agents get their status and unread messages injected at session start. They also can't edit
   files outside their own workspace, scratch folder and `tools/`, and are stopped from running shell
   commands that write to shared state. Optionally (`[context] max_read_lines`), they can't
   read a long file whole either, only the range they need. Hooks only apply to agents
   started with `ARPP_AGENT` set, so a human working in the folder is never blocked.

| Runtime | Session-start context | Blocking writes outside the workspace |
|---|---|---|
| Claude Code | `arpp hooks install` | `arpp hooks install` |
| Codex | not available | no hooks; its sandbox can limit writes, but must leave `.arpp/` writable for arpp itself (untested) |

The shell check is best effort; full isolation needs containers. For most swarms, layers 1
and 3 make bypassing arpp pointless and visible, which is what matters.

## Design notes

**One writer.** Many agents can explore, but only the lease holder changes the accepted
version. Most conflicts disappear with this single rule. Roles extend it: the agents who
propose changes are not the ones who judge them, and the CLI enforces that rather than
asking nicely.

**Plans before results.** A plan gets a few evaluation rounds. Past that, you need a new
hypothesis, because endless tweaking under one plan turns into a parameter sweep. Small
gains are treated with suspicion: averaged over seeds, checked on the worst case, confirmed
on holdout.

**The ledger is the memory.** Free-form shared notes grow until no agent can read them. A
structured, append-only log with generated summaries stays short, and searching it is cheap.
Everything is plain JSON and markdown on disk, guarded by `fcntl` file locks. The ledger
survives agents being killed mid-write, and was stress-tested with a dozen agents writing at
once.

**Combine, don't pick.** When two agents both find something good, the useful question is
whether the ideas stack, not which one wins. Combinations are judged against every parent,
so a merge that only looks good on average doesn't get through.

**Measure on real notes.** Two plausible upgrades failed on a real research history. A much
higher-scoring public embedding model (Qwen3-Embedding-0.6B) was no better than bge-base.
A small local language model (Qwen3.5 2B) rewriting notes into clean prose lost a number
in 41% of its rewrites and searched worse than plain dictionary splitting. arpp ships what
measured best: dictionary splitting and bge-base.

**Tested with real agents.** Four agents (lead, two researchers and a reviewer, one of them on
Codex) ran unattended with `launch --loop` on the example. In under ten minutes they produced
17 experiments, 10 reviews and 3 accepted versions through the review gate. arpp
refused stale accepts, unreviewed accepts and work on others' experiments along the way.
The runs also exposed two problems, since fixed: false alarms in the shell check, and idle
agents restarting every few seconds.

**Context is the bill.** An agent re-reads its whole context on every turn. In the real
sessions behind this project, those re-reads were about 85% of the cost. Whole reads of long
files, which [Spotify's Shunt](https://engineering.atspotify.com/2026/9/portal-by-spotify-cut-my-claude-code-token-usage-by-90/)
blocks, were under 1% of them. Command output was 18%, and the conversation itself was most
of the rest. So arpp prints short results (`eval` lists only the fixtures that changed most,
and the rest is one `arpp show` away), and `launch --loop` replaces one ever-growing session
with a fresh one per experiment. The read limit is there, off by default, for projects with
huge source files.

**Write ideas down.** Agents think of more than they can try, and with one session per
experiment, whatever they didn't get to used to vanish when the session ended. `arpp idea`
records an idea in the ledger, where everyone's `status` lists it and `prereg` points it out
when a plan matches. Each agent keeps only a few open ideas, so the list stays a shortlist,
and an idea taken up with `prereg --idea` is linked to the experiment and its outcome.

**Code does the summarising.** A new agent should not have to read the whole history. On a
real 118-experiment history, reading everything (`status`, `show` and every area page) cost
about 15,000 tokens. `status` now opens with one line per area, built from the ledger, so
the numbers are exact and never stale: about 800 tokens for the same history. A small model
writing a prose summary was considered and rejected: in an earlier test a small local model
lost or changed a number in 41% of its rewrites, and one wrong summary misleads every agent.

**Show, don't threshold.** On real research notes, no similarity cutoff reliably separated
related work from unrelated work, but the top few results by rank usually included the
relevant one. So arpp shows agents the closest earlier work and lets them judge it.

## Limitations

- All agents run on one machine, or on a shared filesystem with working `flock`. The server
  only listens locally for now.
- Enforcement lives in the CLI, and the agents are trusted to be cooperative, not hostile.
  Tokens stop an agent from acting as another by mistake or by convenience, but all agents run
  as the same OS user, so a determined one could read another's token from its process
  environment, or write files directly. For hard guarantees, run each agent in its own
  container with only its workspace writable.
- Search is good, not perfect. On a real history of 118 experiments from a month-long
  multi-agent project, with terse notes full of run-together words, it found the
  experiment a later finding referred to in the top 5 for 41% of findings. It found a
  related earlier experiment in the top 5 for 61% of plans. Combining words and meaning
  beat either alone, and bge-base beat bge-small. Tags and searching with several
  phrasings help further. A different model is a one-line change in `[search] embed`.
- More agents don't automatically make research faster. Whether parallel work pays off
  depends on your evaluation cost and the problem, so measure it.

## Repository layout

```
arpp.py          entry point: python3 arpp.py <command>
arpp/            the coordinator, a stdlib-only package (start at arpp/__init__.py)
program.md       short shared instructions for every agent  ← you edit this
guide/           details agents read with `arpp help <topic>` ← and these
roles/           one instruction file per role              ← and these
research.toml    goal, metric, fixtures, budget, roles      ← and this
evaluate.py      example evaluator (TSP)                    ← replace for your task
target/          example code the agents improve            ← replace for your task
tools/embed.py   local embedding model for semantic search (run via uv)
tests/           end-to-end workflow tests
docs/diagrams/   TikZ sources for the figures (./build.sh)
```

At runtime arpp creates `.arpp/` (ledger, immutable versions and candidates, cached scores
and embeddings, generated views), `work/` (one private workspace per agent, a scratch folder
each in `work/.scratch/`, `work/.auto/` for automatic re-checks). Both are git-ignored.
Downloaded models live in `~/.cache/arpp/models`.

The code history is also kept as a git repository, `.arpp/history.git`: every accepted
version is a commit on `main` (tagged `v0`, `v1`, ...), and every evaluated candidate is a
commit on `refs/candidates/<exp>-r<n>` whose parent is the version it was built on. Browse it
with ordinary git, or push it somewhere to share it:

```bash
git --git-dir .arpp/history.git log --oneline main
git --git-dir .arpp/history.git diff v1 refs/candidates/alice-2opt-r1
git --git-dir .arpp/history.git push <remote> main --tags
```

<details>
<summary>Code tour: the arpp package</summary>

arpp is a standard-library-only package of short modules, each doing one job. `python3 arpp.py`
and `python3 -m arpp` are the same entry point.

| Module | Responsibility |
|---|---|
| `paths`, `util`, `config` | where files live, small helpers, loading `research.toml` |
| `ledger` | the append-only event log: locking, reading, appending, through the file or the server |
| `state` | replays the log into the current state; experiment statuses and lineage |
| `permissions` | identities, role capabilities, the lease, sub-agent rules |
| `workspace` | snapshots, private workspaces, diffs and three-way merges |
| `history` | versions and candidates as git commits in `.arpp/history.git` |
| `server` | `arpp serve`: the local server that owns the ledger, and the dashboard |
| `evaluation` | running the evaluator, verdicts, the evaluation budget |
| `search` | word + meaning search, embeddings, tags |
| `combine` | merging experiments, overlap and synergy checks, suggestions |
| `experiments` | workflows shared by commands: register, combine, evaluate, automatic re-check |
| `reports` | status, experiment pages, area and fixture pages, views, unread messages |
| `onboarding` | agent prompts and launching runtimes |
| `text` | splitting run-together words, for search and when text is stored |
| `commands/` | the CLI commands, grouped by user (setup, research, lead, reading, hooks); each module declares its own arguments |
| `cli` | argument parsing and dispatch |

Every state change is an event appended to the ledger, and `state.replay()` is the only
place events are interpreted. A new feature is usually a new event kind in `state.py` plus
one command.

</details>

## Acknowledgements

Builds on [karpathy/autoresearch](https://github.com/karpathy/autoresearch), which got the
core loop right.

## License

MIT
