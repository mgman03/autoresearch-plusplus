<div align="center">

# autoresearch++

**Many AI agents. One research goal. No chaos.**

A small, dependency-free coordination layer that lets several autonomous coding agents
(Claude Code, Codex, Gemini, …) work on the *same* research problem at the same time
without overwriting each other, repeating each other's failed ideas, or fooling themselves.

![python](https://img.shields.io/badge/python-3.11%2B-blue)
![deps](https://img.shields.io/badge/dependencies-none-brightgreen)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

</div>

---

[autoresearch](https://github.com/karpathy/autoresearch) showed the core loop: give an agent
one file to edit, one metric and a fixed budget, and let it experiment overnight.
**autoresearch++** is what you need once you go from one agent to a research *org*:

| | autoresearch | autoresearch++ |
|---|---|---|
| Agents | one | as many as you like, in parallel |
| Who may change the "best" version | the agent | one **lease holder** at a time |
| Planning | implicit | **pre-registered** hypothesis + success criteria before any result |
| Overfitting guard | — | **holdout fixtures** scored only at acceptance |
| Regression guard | single metric | mean **and** worst-fixture check |
| Noise | one run | every evaluation averages **multiple seeds** |
| Memory | `results.tsv` | append-only **ledger** of every experiment, failures included |
| Duplicate work | — | **claims** on research areas, messages, handoffs |
| Compute | — | shared hourly **budget** with a reserve for the lead |
| Domain | LLM training | anything you can score: plug in `evaluate.py` |

It grew out of a month of running several agents on one competitive game-AI project.
Every rule here exists because its absence broke something.

## How it works

```mermaid
flowchart LR
    subgraph agents[" "]
        A["alice<br/>work/alice/"]
        B["bob<br/>work/bob/"]
        C["lead 🔑<br/>work/lead/"]
    end
    A & B & C -- "claim · prereg · eval · post" --> L[("ledger.jsonl<br/>(append-only)")]
    A & B -- "handoff" --> C
    C -- "accept (runs holdout) · rollback" --> V["versions/v0, v1, v2 …<br/>(immutable)"]
    V -- "join · rebase" --> A & B & C
    L --> S["CHECKPOINT.md<br/>(generated)"]
```

1. Each agent gets a **private workspace** copied from the accepted version.
2. Before touching code it **claims an area** and **pre-registers** an experiment: evidence,
   hypothesis, change, success criteria.
3. `arpp eval` snapshots the workspace (read-only, content-hashed) and scores it against the
   accepted version on the dev fixtures, across all seeds. The verdict is computed, not judged:
   `promising` · `mixed` · `no-effect` · `worse` · `invalid`.
4. Promising work is **handed off** to the single **lease holder**, who reviews the diff and
   runs `arpp accept`. Acceptance re-scores on **holdout fixtures** nobody iterated on, and
   only then creates the next version. Rollback is always one command away.
5. Every event (claims, plans, results, rejections, messages) goes into one locked,
   append-only ledger. State is rebuilt by replaying it, and `CHECKPOINT.md` is generated from it,
   so no agent has to maintain a growing prose log.

## Quick start

**Requirements:** Python 3.11+ and nothing else. The example task (travelling-salesman
heuristics) runs on any laptop in seconds.

```bash
git clone https://github.com/<you>/autoresearch-plusplus.git
cd autoresearch-plusplus

python3 arpp.py --as lead init              # snapshot target/ as v0, score the baseline
python3 -m unittest discover tests          # optional: full multi-agent workflow test
```

`init` prints the baseline score per fixture. If it shows errors, fix the evaluator before
you start any agents.

## Running the agents

Open one terminal per agent and start your coding agent of choice with a name:

```bash
ARPP_AGENT=lead  claude     # the lead: holds the lease, reviews and accepts, also researches
ARPP_AGENT=alice claude
ARPP_AGENT=bob   codex
```

Then give each one the same prompt:

```
You are agent <name> in a multi-agent research org. Read program.md and research.toml,
then run the loop. Keep going until I stop you.
```

`program.md` is the agent's operating manual. Like in autoresearch, it is the file **you**
iterate on to improve your research org. Agents can run unattended, so use your agent's
permission settings deliberately.

Check on the swarm anytime:

```bash
python3 arpp.py status      # also rewrites CHECKPOINT.md
python3 arpp.py log         # every experiment and its verdict
```

## Commands

| Command | Who | What it does |
|---|---|---|
| `init` | lead | snapshot `target/` as `v0`, score baseline, take the lease |
| `join [--reset]` | anyone | create (or reset) your workspace `work/<you>/` from the accepted version |
| `rebase` | anyone | re-apply your workspace changes onto a newer accepted version |
| `status` · `log` · `show <exp>` · `diff <exp>` | anyone | read the shared state |
| `claim <area> [note]` · `unclaim <area>` | anyone | reserve or release a research area |
| `prereg <exp> --area --hypothesis --criteria [...]` | anyone | write the plan **before** results |
| `eval <exp>` | author | snapshot and score your workspace vs the accepted version |
| `handoff <exp> --to <lead> "<note>"` | author | ask the lead to review a promising result |
| `reject <exp> "<reason>"` | author / lead | close a failed experiment, keeping the lesson |
| `post "<text>" [--to agent]` · `inbox` | anyone | short messages; inbox also shows decisions |
| `lease [take\|renew\|give <agent>\|release]` | lead | the single-writer token |
| `accept <exp>` | lead | holdout check, then adopt as the next version |
| `rollback "<reason>" [--version vN]` | lead | return to an earlier version |

Identify yourself with `ARPP_AGENT=<name>` or `--as <name>`.

## Use it for your own problem

You change three things. `arpp.py` stays as it is.

**1. Put the code to be improved in `target/`.** A model, a solver, a game bot, a prompt, a
compiler pass: any directory works.

**2. Write `evaluate.py`** so that it follows one contract:

```bash
python3 evaluate.py --candidate DIR --fixtures a,b,c --seed N
# last line of stdout:
{"scores": {"a": 0.91, "b": 0.88, "c": 0.95}, "errors": []}
```

A *fixture* is any named test case: a dataset split, a map, a benchmark instance, an
opponent. Leave failed fixtures out of `scores` and explain them in `errors`. For example,
a wrapper around autoresearch's nanochat training could look like this:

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

**3. Edit `research.toml`.** It holds the goal statement, metric direction, dev/holdout
fixtures, seeds, budget and rotation rules, with comments explaining each field. Then adjust
`program.md` to describe your domain, for example what counts as a "real failure" there.

## Design choices

- **One writer for irreversible things.** Many agents can explore, but only the lease holder
  can change the accepted version. This single rule removes most multi-agent conflicts.
- **Plans before results.** Pre-registration is what stops a swarm from p-hacking itself.
  Each plan allows only a few revisions. After that you need a new hypothesis, because
  endless tweaking under one plan is just a parameter sweep.
- **The ledger is the memory.** Free-form shared notes grow until agents can't read them
  anymore. Structured events plus a *generated* checkpoint stay short and always correct.
- **Failures are results.** Rejected experiments and their reasons stay visible in `log`,
  so the next agent doesn't rediscover the same dead end.
- **Distrust single numbers.** Results are averaged over seeds, the worst fixture is checked
  alongside the mean, and the holdout set is only scored at acceptance.
- **Rotate when stuck.** `status` warns an agent after repeated failures in one area, or a long
  stretch without an accepted change there.
- **Small and hackable.** One ~700-line stdlib script, plain JSON on disk, `fcntl` file locks.
  Read it in one sitting and change whatever doesn't fit.

## Project structure

```
arpp.py          coordinator CLI: ledger, lease, claims, snapshots, evaluation, checkpoint
program.md       instructions every agent follows          ← you iterate on this
research.toml    goal, metric, fixtures, budget, rules      ← you configure this
evaluate.py      scores a candidate (example: TSP)          ← replace for your domain
target/          the code agents improve (example: solve.py)← replace for your domain
tests/           end-to-end workflow test

# created at runtime (git-ignored)
.arpp/           ledger.jsonl, immutable versions/ and candidates/, cached results/
work/<agent>/    each agent's private workspace
CHECKPOINT.md    generated summary of the current state
```

## Limitations

- Agents share one machine and filesystem. There is no network transport, though a shared
  network drive with working `flock` is enough.
- Coordination is enforced by the CLI. An agent with shell access *could* bypass it, and
  `program.md` tells agents not to. Run agents in sandboxes if you need hard guarantees.
- More agents is not automatically faster research. The rules keep parallel work honest and
  conflict-free; whether parallelism pays off depends on your evaluation cost and problem.
  Measure it on your task.

## Acknowledgements

Builds on the idea and spirit of [karpathy/autoresearch](https://github.com/karpathy/autoresearch).

## License

MIT
