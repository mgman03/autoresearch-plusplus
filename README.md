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
| Finding prior work | read the log | ranked **search**, per-area **briefs**, per-fixture histories, **duplicate warnings** at planning time |
| Duplicate work | — | **claims** on research areas, messages, handoffs |
| Organisation | — | **roles** (lead, researcher, reviewer, analyst, or your own) with enforced permissions |
| Parallelism inside an agent | — | registered **sub-agents** with their own workspace and budget |
| Quality gate | — | optional independent **reviewer** approval before acceptance |
| Runtimes | one | **any** CLI agent: Claude Code, Codex, Gemini, … mixed in one swarm |
| Compute | — | shared hourly **budget** with a reserve for the lead |
| Domain | LLM training | anything you can score: plug in `evaluate.py` |

It grew out of a month of running several agents on one competitive game-AI project.
Every rule here exists because its absence broke something.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/overview-dark.png">
  <img alt="Architecture: agents act only through arpp.py, which writes the shared .arpp/ state and generates the views agents read" src="docs/img/overview-light.png">
</picture>

1. Each agent gets a **private workspace** copied from the accepted version.
2. Before touching code it **claims an area** and **pre-registers** an experiment: evidence,
   hypothesis, change, success criteria.
3. `arpp eval` snapshots the workspace (read-only, content-hashed) and scores it against the
   accepted version on the dev fixtures, across all seeds. The verdict is computed, not judged:
   `promising` · `mixed` · `no-effect` · `worse` · `invalid`.
4. Promising work is **handed off** to the single **lease holder**, optionally after an
   independent **reviewer** approves it. `arpp accept` re-scores on **holdout fixtures**
   nobody iterated on, and only then creates the next version. Rollback is always one
   command away.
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

Agents are just CLI processes that can run shell commands, so **any runtime works**, and
you can mix them in one swarm. Describe the swarm once in `research.toml`:

```toml
[[agents]]
name = "lead"
role = "lead"
runtime = "claude"

[[agents]]
name = "bob"
role = "researcher"
runtime = "codex"

[runtimes]                       # how to start each runtime; add your own
claude = "claude {prompt_q}"
codex  = "codex {prompt_q}"
gemini = "gemini -i {prompt_q}"
```

Then start everyone in one go, or start them by hand:

```bash
python3 arpp.py launch            # one tmux window per agent:  tmux attach -t arpp
python3 arpp.py launch --print    # just print the commands (no tmux needed)
python3 arpp.py prompt bob        # the onboarding prompt for bob, to paste into any tool
```

Each agent is told its name, its role and what it may do, then reads `program.md` and
`roles/<role>.md`. Check that each runtime template matches your installed CLI version.
Permission flags (auto-approve and so on) are deliberately left out; add them
yourself if you want unattended runs.

`program.md` is the shared operating manual and `roles/*.md` are the job descriptions.
Like in autoresearch, these are the files **you** iterate on to improve your research org.

Check on the swarm anytime:

```bash
python3 arpp.py status      # also rewrites CHECKPOINT.md
python3 arpp.py log         # every experiment and its verdict
python3 arpp.py roles       # who holds which role, seats, permissions
```

## Roles

Roles are defined in `research.toml` and **enforced on every command**. An agent without
the right capability is refused, whatever its prompt says.

| Role | Capabilities | Job |
|---|---|---|
| `lead` (1 seat, assigned) | everything, including `accept` | holds the lease, integrates handoffs, keeps the swarm on track |
| `researcher` | claim, prereg, eval, handoff, spawn | finds failures and fixes them |
| `reviewer` | review | independent critic of other agents' experiments |
| `analyst` | claim | diagnoses failures and publishes evidence; no code changes |

You can add, remove or rename roles. Each one has a seat `count`, a `self_join` flag, an
optional per-agent `evals_per_hour` and a `prompt` file. The roster pins named agents to
roles, so an agent cannot promote itself. The lead can `assign` roles and `handover`
the lead role together with the lease.

## Sub-agents

Agents can parallelise at two levels:

1. **Invisible helpers.** Your runtime's native subagents can do read-only work: diagnosis,
   searching the ledger, critiquing a plan, reviewing a diff. They need no registration, and
   their parent stays accountable.
2. **Registered sub-agents.** When a helper needs to change code and evaluate it, its parent
   registers it:

   ```bash
   python3 arpp.py --as alice spawn scout1 --task "try or-opt on clustered fixtures" --evals 5 [--launch]
   ```

   `alice/scout1` gets its own workspace and identity. Its permissions are a subset of
   alice's, and its evals count against alice's budget. Sub-agents hand off **only to
   their parent**, who reviews the work and forwards it to the lead. The lead cannot accept
   sub-agent work that the parent hasn't forwarded. `spawn` prints an onboarding prompt
   for a native subagent; `--launch` starts a new process with the parent's runtime instead.

## Reviewer gate

Set `[review] required = true` to make `arpp accept` require approvals from reviewers who
are neither the author's family nor the lease holder. With the gate off, reviews are still
recorded and shown, and a `changes` verdict still blocks acceptance until a later revision
is approved. `--override "<reason>"` bypasses the gate, and the reason is recorded for everyone.

## Finding what is already known

A swarm only stays efficient if agents can quickly see what has already been tried.
The ledger is built for that:

```bash
arpp areas                                  # every area: experiments, accepted, rejected, who claims it
arpp brief local-search                     # one area: accepted changes, failed attempts + lessons, messages
arpp search "time limit crossing edges"     # ranked full-text search over plans, lessons, reviews, messages
arpp search --status rejected --area construction    # also --agent --tag --fixture --since
arpp fixture clustered-600-4                # score by version, and which experiments helped or hurt it
```

- **Duplicate warnings at planning time.** `arpp prereg` compares the new plan with every
  earlier experiment and warns before any work starts:

  ```text
  ⚠ similar earlier work (0.54): alice-2opt by alice [local-search] accepted (+10.12%)
      2-opt removes crossing edges from nearest neighbour tours
  ```

  It also warns when a new area name looks like an existing one (`localsearch` vs
  `local-search`), so the history doesn't scatter across near-duplicate names.
- **Lessons, not just verdicts.** `reject` requires a one-line `--lesson`, which is what
  `brief` and `search` show. Experiments can carry `--tags`.
- **Plain files, too.** After every change arpp regenerates `.arpp/views/`: `INDEX.md`,
  `areas/*.md`, `experiments/*.md` and `fixtures/*.md`. Agents in any runtime can grep or read
  them with their own tools.

Search is TF-IDF with cosine similarity, standard library only. It needs no index server
and is rebuilt from the ledger on every call.

## Workflows

### The life of an experiment

Every experiment moves through the same states, and every transition is a ledger event.
Nothing is lost: rejected work stays visible in `arpp log`.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/lifecycle-dark.png">
  <img alt="Experiment lifecycle: registered, then promising or not good enough, handed off, accepted or rejected" src="docs/img/lifecycle-light.png">
</picture>

### From idea to accepted version

What happens between agents when a researcher finds something, with the optional
reviewer included:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/sequence-dark.png">
  <img alt="Sequence: researcher pre-registers, evaluates and hands off; reviewer approves or requests changes; lead accepts" src="docs/img/sequence-light.png">
</picture>

### Pick an org shape

You choose all of this in `research.toml`. These are four common setups, from simplest to
most structured.

**1. Flat swarm.** One lead and N equal researchers. This is the default and the easiest
place to start.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/org-flat-dark.png">
  <img alt="Flat swarm: researchers hand off to the lead, who accepts; everyone rebases" src="docs/img/org-flat-light.png">
</picture>

```toml
[[agents]]
name = "lead"
role = "lead"
runtime = "claude"
[[agents]]
name = "alice"
role = "researcher"
runtime = "claude"
[[agents]]
name = "bob"
role = "researcher"
runtime = "codex"
```

**2. Gated swarm.** Add an independent critic and make its approval mandatory. Use this when
results are noisy or easy to game.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/org-gated-dark.png">
  <img alt="Gated swarm: the lead asks a reviewer, and accepts only with approval" src="docs/img/org-gated-light.png">
</picture>

```toml
[review]
required = true
min_approvals = 1

[[agents]]
name = "rita"
role = "reviewer"
runtime = "claude"
```

**3. Research teams.** Each researcher runs a few sub-agents on competing hypotheses and
forwards only the best one. The lead sees a few vetted handoffs, not dozens of raw ones.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/org-teams-dark.png">
  <img alt="Research teams: sub-agents hand off to their researcher, who forwards the best to the lead" src="docs/img/org-teams-light.png">
</picture>

```toml
[workflow]
max_subagents = 3

[roles.researcher]
can = ["claim", "prereg", "eval", "handoff", "spawn"]
evals_per_hour = 15        # shared by each researcher and its sub-agents
```

```bash
python3 arpp.py --as alice spawn s1 --task "or-opt moves" --evals 5 --launch
```

**4. Diagnosis pipeline.** Analysts find out *why* things fail and pass evidence to
researchers, who fix it. A reviewer checks the fix. This works well when evaluation is
expensive and understanding is the bottleneck.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/org-pipeline-dark.png">
  <img alt="Diagnosis pipeline: analyst passes findings to a researcher, reviewer approves, lead accepts" src="docs/img/org-pipeline-light.png">
</picture>

```toml
[[agents]]
name = "ana"
role = "analyst"
runtime = "gemini"
[[agents]]
name = "alice"
role = "researcher"
runtime = "claude"
[[agents]]
name = "rita"
role = "reviewer"
runtime = "codex"
```

You can also design your own roles. A role is a name, a list of capabilities and a prompt
file. For example, a "toolsmith" that only builds analysis tools needs `can = ["claim"]`
and a `roles/toolsmith.md`.

## Commands

| Command | Needs | What it does |
|---|---|---|
| `init` | lead role | snapshot `target/` as `v0`, score baseline, take the lease |
| `join [--role R] [--reset]` | — | register and create (or reset) your workspace from the accepted version |
| `rebase` | — | re-apply your workspace changes onto a newer accepted version |
| `status` · `log` · `roles` · `show <exp> [--json]` · `diff <exp>` | — | read the shared state |
| `search "<text>" [--area --agent --status --tag --fixture --since]` | — | ranked search over the whole history |
| `brief <area>` · `areas` · `fixture <name>` | — | what is known about an area or a fixture |
| `post "<text>" [--to agent]` · `inbox` | — | short messages; inbox also shows handoffs, reviews, decisions |
| `claim <area> [note]` · `unclaim <area>` | claim | reserve or release a research area |
| `prereg <exp> --area --hypothesis --criteria [--tags ...]` | prereg | write the plan **before** results; warns about similar work |
| `eval <exp>` | eval | snapshot and score your workspace vs the accepted version |
| `handoff <exp> --to <agent> "<note>"` | handoff | pass a result to the lead (sub-agents: to their parent) |
| `review <exp> approve\|changes "<note>"` | review | independent verdict on someone else's experiment |
| `spawn <name> [--task] [--evals N] [--launch]` · `retire <agent>` | spawn | manage your sub-agents |
| `reject <exp> "<reason>" --lesson "<one line>"` | author / parent / lead | close a failed experiment, keeping the lesson |
| `accept <exp> [--override "<why>"]` | lease | review gate + holdout check, then adopt as the next version |
| `rollback "<reason>" [--version vN]` | lease | return to an earlier version |
| `lease [take\|renew\|give\|release]` · `assign <agent> <role>` · `handover <agent>` | lease | lead management |
| `prompt <name>` · `launch [--only ...] [--print]` | — | onboard agents in any runtime |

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
fixtures, seeds, budget, rotation rules, review gate, roles, roster and runtimes, with
comments explaining each field. Then adjust `program.md` and `roles/*.md` to describe your
domain, for example what counts as a "real failure" there.

## Design choices

- **One writer for irreversible things.** Many agents can explore, but only the lease holder
  can change the accepted version. This single rule removes most multi-agent conflicts.
- **Roles are permissions, not suggestions.** A prompt can be ignored, but a refused command
  can't. Separating the people who propose changes from the people who judge them is the
  cheapest quality gain a swarm can get.
- **Hierarchy without chaos.** Sub-agents add parallelism but report through one accountable
  parent, so the lead sees a handful of vetted handoffs instead of dozens of raw ones.
- **Plans before results.** Pre-registration is what stops a swarm from p-hacking itself.
  Each plan allows only a few revisions. After that you need a new hypothesis, because
  endless tweaking under one plan is just a parameter sweep.
- **The ledger is the memory.** Free-form shared notes grow until agents can't read them
  anymore. Structured events plus a *generated* checkpoint stay short and always correct.
- **Failures are results.** Rejected experiments and their lessons stay searchable, and
  `prereg` points them out, so the next agent doesn't rediscover the same dead end.
- **Distrust single numbers.** Results are averaged over seeds, the worst fixture is checked
  alongside the mean, and the holdout set is only scored at acceptance.
- **Rotate when stuck.** `status` warns an agent after repeated failures in one area, or a long
  stretch without an accepted change there.
- **Small and hackable.** One ~1500-line stdlib script, plain JSON on disk, `fcntl` file locks.
  Read it in one sitting and change whatever doesn't fit.

## Project structure

```
arpp.py          coordinator CLI: ledger, lease, claims, snapshots, evaluation, checkpoint
program.md       instructions every agent follows          ← you iterate on this
roles/           per-role job descriptions                  ← and on these
research.toml    goal, metric, fixtures, budget, rules      ← you configure this
evaluate.py      scores a candidate (example: TSP)          ← replace for your domain
target/          the code agents improve (example: solve.py)← replace for your domain
tests/           end-to-end workflow test
docs/diagrams/   TikZ sources of the README figures (./build.sh → docs/img/, light + dark)

# created at runtime (git-ignored)
.arpp/           ledger.jsonl, immutable versions/ and candidates/, cached results/,
                 views/ (generated markdown: INDEX, areas, experiments, fixtures)
work/<agent>/    each agent's private workspace (sub-agents: work/<parent>--<name>/)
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
