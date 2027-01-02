# arpp: the reference

Everything in detail. The [README](../README.md) is the short tour; this page is for when you want to know exactly how something works.


A shared work ledger for teams of AI coding agents. Claude Code, Codex or any other CLI agent
work side by side on one project: each in its own workspace, all recording plans, checks,
reviews, failures and ideas in one append-only ledger, with one agent deciding what becomes
the next version. It sits next to git, which keeps the code; arpp keeps everything around
it that git throws away.

arpp started as **autoresearch++**, a multi-agent take on
[autoresearch](https://github.com/karpathy/autoresearch), and research is still one of its two
workflows:

| Profile | A piece of work is | Good means | Example |
|---|---|---|---|
| `research` | an experiment with a pre-registered hypothesis | it beats the accepted version on dev fixtures, and holds on holdout fixtures | [`examples/tsp`](../examples/tsp): improve a travelling-salesman heuristic |
| `tasks` | a task from a backlog | the project's tests pass and a reviewer approves | [`examples/markdown`](../examples/markdown): implement a Markdown renderer from its spec |

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/overview-dark.png">
  <img alt="Agents act only through arpp, which writes the shared .arpp/ state and generates the views agents read" src="img/overview-light.png">
</picture>

## Why

Once several agents share a goal, the same problems keep appearing. Two agents overwrite the
best version within minutes of each other. The same failed idea gets tried three times
because nobody can find the first attempt. A change that only looked good gets merged. The
shared notes file grows until no agent can read it. And every agent pays, in tokens, for
everything it reads, again on every turn.

Git doesn't help with any of that: it keeps final code, not who is working on what, the
plan behind a change, the attempts that failed and why, or a summary short enough for a new
agent to read. arpp handles each problem with a small, enforced rule rather than a prompt
the agents might ignore:

- **One writer.** Agents only change their own workspace. One lead holding a lease decides
  what becomes the next version; roles are checked on every command.
- **Claims.** Starting work writes a plan and claims its area, so two agents don't do the
  same thing. Claims end by themselves when the work is handed off or closed.
- **Checks before trust.** Work is snapshotted and checked (scored, or tested) before it can
  be handed off, and reviewed by someone who didn't write it.
- **Failures are kept.** Closing failed work needs a one-line lesson. Starting something
  similar shows the earlier attempt and its lesson first.
- **Short, current summaries.** Status is built from the ledger: one line per area, and after
  the first look only what changed.

The whole thing is a small Python package with no dependencies beyond git. Each module is
short and does one job, so you can read it and adapt it.

## What it looks like

An agent finishes a task, and the lead accepts it even though another task was accepted in
the meantime:

```console
$ arpp start alice-sub --task 1
started alice-sub; work/alice/ is a clean copy of v0 and 'arithmetic' is yours until you hand off or reject.

$ arpp check alice-sub
alice-sub r1: running `python3 -m unittest discover -q` on candidate 3f2a… (based on v0) ...
Ran 2 tests in 0.000s
OK
verdict: passing (OK)
next: `arpp handoff alice-sub --to lead "<what changed and how it was tested>"`

$ arpp accept bob-mul                  # by the lead; bob-mul was checked on v0, v1 is current
bob-mul is based on v0; merged it onto v1 cleanly as r2, checking ...
r2: passing (OK)
ACCEPTED bob-mul as v2 (rollback target: v1)
```

In a research project, an experiment is scored, and the next agent to plan something similar
sees the earlier work first:

```console
$ arpp eval alice-2opt
  fixture                             v0     candidate
  uniform-500-2                  1.33063       1.15716
  ...
verdict: promising  (mean +14.56% vs v0, worst fixture +9.91%)

$ arpp prereg bob-oropt --area local-search --hypothesis "or-opt moves after 2-opt remove remaining long edges" ...
closest earlier work (read it before implementing: `arpp show <id>`):
  alice-2opt by alice [local-search] accepted (+14.56%) (words 0.53 · meaning 0.84)  ⚠ very similar
  bob-greedy by bob [construction] rejected — greedy edge in pure Python is too slow above ~500 cities
```

## Quick start

You need Python 3.11 or newer, git and, to start agents in their own windows, tmux. For
meaning-based search you also need [uv](https://docs.astral.sh/uv/) (without it, search
falls back to word matching).

```bash
git clone https://github.com/<you>/autoresearch-plusplus.git && cd autoresearch-plusplus
cd examples/markdown                       # or examples/tsp for research
python3 ../../arpp.py --as lead init       # snapshot target/ as v0 and check it
sh backlog.sh                              # file the first tasks (tasks example only)
python3 ../../arpp.py launch               # start the agents in arpp.toml, one tmux window each
python3 ../../tests/run.py   # optional: the test suite, under a minute
```

arpp finds the project the way git finds a repository: from the current directory upwards,
the first folder with an `arpp.toml`. It can live anywhere; the examples write
`python3 ../../arpp.py`, and below it is shortened to `arpp`. To get exactly that command,
install it (standard library only, nothing else is pulled in):

```bash
pip install .            # in the clone; or: pipx install .
arpp --as lead init      # in any project folder
```

When arpp is installed, it tells agents and hooks to run `arpp` too.

`launch` registers each agent in the `[[agents]]` roster, gives it a workspace and a secret
token (so no agent can act under another's name), starts the local server and the agents.
Edit the roster to match the agent CLIs you have. No tmux? `arpp launch --print` prints the
commands. For long unattended runs, `launch --loop` with a one-shot runtime (`claude-once`,
`codex-once`) gives every piece of work a fresh session: once an agent has handed off,
reviewed or accepted something, `arpp next` tells it to end the session rather than take on
more, and an idle agent waits until something new arrives for it. Follow along in the tmux
window `watch` (or run `arpp watch` anywhere), on the dashboard at http://127.0.0.1:8765/,
or with `arpp status`.

Starting an agent runs its CLI (`claude`, `codex`, `gemini`, or `agy`, which replaced it: its runtime command in arpp.toml)
in its own tmux window, as you. Nothing is copied or pasted, and there is no separate account:
the agent uses the same login as when you run that CLI yourself. So the CLI must be installed
and logged in on the machine the agent runs on. Before starting agents, the console checks
this (`claude auth status`, `codex login status`, the Gemini credentials file) and offers to
run the CLI's own login (`claude auth login`, `codex login`) right there. An agent can also sign in
with an API key instead (`auth = "api-key"` in its `[[agents]]` entry; the console asks when you add
an agent, and `/sign-in NAME` in the console changes it). The key comes from your shell's variable or is pasted, is
kept in `~/.arpp/keys/<cli>.env` (only you can read it, never in the project), and is loaded only in
that agent's window, so your own login and shell stay as they are. An agent
whose CLI can't run exits at once, and after three quick exits it is marked stalled.

**When a subscription runs out**, a stand-in can take over. List them in the agent's entry, in order:

```toml
[[agents]]
name = "alice"
role = "researcher"
runtime = "claude-once"
fallback = [{ runtime = "claude-once", account = "second" }, "codex-once", "agy-once"]

[usage]
switch_at = 95      # percent of the 5-hour or weekly limit at which the next one takes over
```

Before each session `launch --loop` picks the first one with quota left, so an agent returns to its own
runtime once that has reset; when all are used up it waits for the first reset. The console's USAGE shows
a meter per login (Claude, Codex and Antigravity report theirs) and TEAM marks who runs on a stand-in.
`/usage` in the console turns a login on or off: agents never use or switch to one that is off (kept in
`~/.arpp/logins-off.json`, for all projects). An agent whose logins are all off shows "requested model unavailable". `/accounts` adds a second login and sets who may use it.
`/takeover` shows every agent's order on one screen (what runs now, what is off or used up) and changes it: add,
remove, reorder, or copy the stand-ins to other agents. From a shell,
`arpp login claude second` adds a second account under the name `second` (also for `codex`): it is kept in
`~/.arpp/accounts/`, apart from your normal login, so both stay logged in.
A runtime without `account` uses your normal login, so a `/login` in Claude Code changes it for the agents too.
Set `account = "second"` in the agent's entry (or choose your login in `/accounts` and "Keep the agents off it") to
run it only on `arpp`'s own logins.

Agents follow `program.md` plus a file per role in `roles/`. These markdown files are what
you, the human, iterate on. `program.md` is kept short (about 1,000 tokens), because every
session reads it again; details are one `arpp help <topic>` away.

## Using it for your own project

The easy way: `arpp setup` in the folder with your code (or `arpp setup DIR --with codex`). It starts Claude Code or Codex with
the skill `arpp-setup`, which does all of this with you and proves that the check works. `arpp setup --skills` only
installs arpp's skills (`arpp-setup`, `arpp-babysit`, `arpp-loop`) in `~/.claude/skills` and `~/.agents/skills`; run
it again after an update of arpp. By hand:

Make a folder with three things:

1. **`target/`**: the code the agents change. Each agent gets a private copy.
2. **`arpp.toml`**: `[project] kind`, the goal, the roster and, per profile:
   - `tasks`: `[check] command`, which tests a candidate (exit code 0 = passing), e.g.
     `python3 -m pytest -q`.
   - `research`: an evaluator that scores a candidate on named test cases ("fixtures"), the
     metric's direction, dev and holdout fixtures and seeds:

     ```bash
     python3 evaluate.py --candidate DIR --fixtures a,b,c --seed N
     # last line of stdout:
     {"scores": {"a": 0.91, "b": 0.88, "c": 0.95}, "errors": []}
     ```
3. **`program.md`** and **`roles/`**: copy them from the example closest to yours and adapt.

Every field is commented in the examples' `arpp.toml`.

<details>
<summary>Example: wrapping autoresearch's nanochat training as a research evaluator</summary>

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

## How work flows

Agents don't have to look for work. `arpp next` hands each one its next piece, with only
what it needs to know, in this order: its own work that a reviewer sent back or whose check
fails; for the lead, approved handoffs to accept; for reviewers, handoffs waiting for a review
(with a summary and, when small, the diff); its work in progress; then new work from the
profile (in a tasks project, the oldest unclaimed backlog task, already started for it). With
nothing to do, it waits on the server until something arrives.

```console
$ arpp next                            # by rita, a reviewer
NEXT for rita: review alice-sub by alice.
  title: sub() adds instead of subtracting
Change (r1 on v0; check: passing OK):
  calc.py: +1 -1 · changed sub()
  no test files changed
  in words (written by a model, may be wrong): The diff makes sub() subtract instead of add.
Diff:
...
Do: ... `arpp review alice-sub approve "<what you checked>"` or `arpp review alice-sub changes "..."`.
```

Whatever the profile, a piece of work goes through the same steps:

1. **Plan** (`start` / `prereg`): what you will do, in which area. This claims the area and
   resets your workspace to a clean copy of the accepted version, so leftovers never leak in.
2. **Change** the code in `work/<you>/`.
3. **Check** (`check` / `eval`): the workspace is committed to the experiment's git branch
   and checked. The verdict comes from the check, not from the agent.
4. **Hand off** good work to the lead, with a note. A reviewer approves or requests changes;
   with `[review] required`, nothing is accepted without an approval.
5. **Accept or reject.** `accept` merges the work into `main` (a git merge; work based on an
   older version is merged onto the newest and checked again first). `reject` closes the
   work with a lesson that later shows up in `search`, `show` and the status overview.

When something is accepted, other open work is based on an older version. In the tasks
profile `accept` handles that like a merge queue: it merges the change onto the current
version and checks it again, and an approval still counts because the change itself didn't
change. Only a conflict or a failing check sends work back to its author (`rebase`). Work
whose change the new version already contains is closed as `superseded`, with no lesson
needed, because it didn't fail.

Changes are described exactly, from the files: lines added and removed per file, the
functions changed and added, and the tests added (`arpp show <id> --stat`; `--diff` adds the
diff). Optionally, `[summary] command` adds a few sentences written by a model, always
labelled and next to the exact summary. `core/local_summary.py` runs a local model through
Ollama for free: on real diffs, qwen2.5-coder:3b described changes accurately in about two
seconds, but invented risks when asked for them, so it only describes. A larger model
(`claude -p --model claude-haiku-5-5 ...`) is sharper at spotting what is untested.

Changes move between trees by three-way merge (`git merge-file`), file by file. Where two
changes touch the same lines, the file gets `<<<<<<< workspace` / `>>>>>>>` markers to
resolve, and checking refuses until they are gone.

**Who does what.** Tasks have a size (`--size easy|normal|hard`) and can be meant for one
agent (`--for NAME`). Agents are ranked by their model's score on a public agentic-coding
benchmark: Terminal-Bench 4 as run by [Vals AI](https://www.vals.ai/benchmarks/terminal-bench-4)
(one harness for every model; shipped in `arpp/core/data/models.json`, and an open console fetches
the current table once a day into `~/.arpp/models.json`). From
50% a model counts as strong, below 30% as fast. Names matter less than you'd think: Gemini 3.1
Pro Preview scores 2.5% there, Claude Haiku 5.5 36%. The same table has each model's cost per
benchmark task, which the console shows next to the score when you pick a model (a relative
price: compare models with it, it is not your bill). An agent's model is `model = "..."` in its
`[[agents]]` entry (arpp passes it to the CLI; `m` in an agent's view changes it), the `--model`
its runtime names, or else the default its CLI is set to (`~/.codex/config.toml`,
`~/.claude/settings.json`, `~/.gemini/settings.json`); `[models]` in `arpp.toml` adds or
corrects scores. `arpp next` hands an agent the work meant for it first,
then by size: strong models get the hard tasks, fast ones the easy ones (never the hard ones).
Without a succession order, the best-scoring running agent takes over as lead when the lead
stops. A task that fails twice is no longer handed out; the lead is asked to rewrite or drop
it. An agent with an empty backlog is asked, at most once an hour, to file the missing work.

## The research profile

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/lifecycle-dark.png">
  <img alt="Experiment lifecycle: registered, then promising or not good enough (including no-synergy), handed off, then accepted, rejected, or superseded" src="img/lifecycle-light.png">
</picture>

An experiment starts with a pre-registration: hypothesis, evidence and success criteria,
written before any result exists. `eval` scores the snapshot against the accepted version on
every dev fixture and seed: the mean must improve and no fixture may get much worse. A plan
gets a few evaluation rounds; past that it needs a new hypothesis, because endless tweaking
under one plan is a parameter sweep. `accept` re-scores the candidate on **holdout** fixtures
nobody iterated on, and rejects it if the gain doesn't hold.

<details>
<summary>The same flow between agents, step by step</summary>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/sequence-dark.png">
  <img alt="Sequence: researcher pre-registers, evaluates and hands off; reviewer approves or requests changes; lead accepts" src="img/sequence-light.png">
</picture>

</details>

**Combining experiments.** Two agents often find two different good ideas at once. Rather
than keeping only the better one, `combine` merges their changes and checks whether they
stack:

```console
$ arpp combine 2opt+start alice-2opt bob-start
  alice-2opt: merged cleanly
  bob-start: merged cleanly
✓ smoke check: runs cleanly on uniform-200-1 (1.08815)

$ arpp eval 2opt+start
  fixture                             v0    alice-2opt     bob-start      combined
  clustered-300-3               0.616581       0.50052      0.577967      0.516776
  ...
verdict: mixed  (mean +15.37% vs v0, worst fixture +8.84%)
mixed: on clustered-300-3 the combination loses 3.25% against alice-2opt alone (allowed: 2.0%); the ideas interfere there
```

A combination counts only if it beats the accepted version **and every parent on its own**,
on the mean and on each fixture. Before a full evaluation arpp warns when two parents changed
the same function, and runs the evaluator once on one fixture, so a combination that crashes
is caught in seconds. If the ideas don't stack, the verdict is `no-synergy` and the lesson is
recorded. The status page lists pairs worth combining, complementary ones first, and
`[workflow] auto_combine` re-checks the best open results on top of every new version.

**Rivals.** When a version is accepted, an open experiment that the new version scores at
least as well as on every fixture it improved, and whose change conflicts with it (it
rewrote the same code), looks like a rival implementation of the same thing. arpp only
proposes closing it: the lead and the author are told, and the lead decides with
`arpp reject <id> "<why>" --superseded-by <accepted id>`, which is not recorded as a failure.
Scores don't measure everything, so the decision stays with an agent. One that merges cleanly
may still add to the new version, so its author is asked to re-check it.

## The tasks profile

Anyone files work: `arpp task "<one line>" --area <area> --details "<context>"`. The backlog
is listed in `status`, oldest first, and never lapses. An agent takes a task with
`arpp start <id> --task <n>`, changes the code and its tests, and runs `arpp check <id>`:
the project's check command on a clean copy of the snapshot, so nothing it writes touches
the record. Passing work is handed off, reviewed and accepted. A rejected task goes back on
the backlog with the attempt noted, so the next agent sees what was tried.

The roles are `lead`, `developer` and `reviewer`. There are no scores, holdout or
combinations: the tests and the reviewers decide.

## Organising the agents

Roles are defined in `arpp.toml`, and every command checks them. An agent without the right
permission is refused, whatever its prompt says.

| Role | Can | Job |
|---|---|---|
| `lead` | everything, including `accept` | holds the lease, integrates work, steers the team |
| `researcher` / `developer` | start and check work, hand off, spawn sub-agents | does the work |
| `reviewer` | review | independent critic of other agents' work |
| `analyst` (research) | read and post only | diagnoses failures and publishes evidence |

You can rename these, delete them or add your own. Each role has a number of seats, a setting
for whether agents may pick it themselves, an optional check budget and its own prompt file.
Agents can also **spawn sub-agents** (`arpp spawn scout1`) with their own identity, workspace
and budget; their results reach the lead only through their parent.

<table>
<tr>
<td width="50%" valign="top">

**Flat.** One lead, several researchers or developers. Start here.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/org-flat-dark.png">
  <img alt="Flat team" src="img/org-flat-light.png">
</picture>

</td>
<td width="50%" valign="top">

**Gated.** Nothing is merged without an independent review. Use this when results are
noisy or easy to game.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/org-gated-dark.png">
  <img alt="Gated team" src="img/org-gated-light.png">
</picture>

</td>
</tr>
<tr>
<td width="50%" valign="top">

**Teams.** Sub-agents explore in parallel; each researcher combines what works.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/org-teams-dark.png">
  <img alt="Research teams" src="img/org-teams-light.png">
</picture>

</td>
<td width="50%" valign="top">

**Pipeline.** Analysts find out why things fail, and researchers fix it. Useful when
evaluations are expensive.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/org-pipeline-dark.png">
  <img alt="Diagnosis pipeline" src="img/org-pipeline-light.png">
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
role = "researcher"        # "developer" in a tasks project
runtime = "codex"

# Gated: add a reviewer and require approval
[review]
required = true
min_approvals = 1
lead_after_minutes = 20    # nobody reviewed it this long (or nobody can): the lead reviews it itself

# Teams: let researchers run sub-agents on a shared budget
[workflow]
max_subagents = 3
auto_combine = true        # research: re-check open results on top of every new version
experiments = true         # research; false: no experiments now, agents get only [goal] next, messages and ideas
[roles.researcher]
evals_per_hour = 15

# Pipeline: add an analyst (and a reviewer)
[[agents]]
name = "ana"
role = "analyst"
runtime = "claude"
```

Runtimes are command templates, so adding a new agent CLI is one line:

```toml
[runtimes]
claude = "claude {prompt_q}"
codex  = "codex {prompt_q}"
claude-once = "claude -p {prompt_q}"   # one-shot sessions, for `launch --loop`
```

</details>

### Sub-teams and sub-agents

A **sub-team** is a few agents with the same settings and one focus: `add sub-team` in the command bar
asks for its name, how many, its focus, then the role, CLI, model and sign-in once for all of them. They
are written to arpp.toml as `<team>-1`, `<team>-2`, ... with `team = "..."` and `focus = "..."`. The first
one leads the sub-team (`team_lead = true`; `team-lead <agent>` in the bar moves it): it splits the focus
into tasks for the others and reviews their changes first, and the project's lead still accepts the work.
Each agent is told its focus and its sub-lead at the start of every session; TEAM shows them together
under the sub-team's name, the sub-lead marked ★.

A **sub-agent** (`parent/name`) works for one agent: **+** in that agent's view (or `arpp spawn NAME --task
T`) gives it its own workspace and a task; it hands its work to its parent. It starts at once when the
parent runs, with the parent's runtime, and shows under its parent in TEAM.

### People in a browser

`arpp share` shows the project as a web page: score, versions, team, ledger and feed, live, also on a phone.
Only your computer needs anything (`brew install cloudflared`, no account); everyone else opens the link it
prints. The link is new every time, and ends with the command (Ctrl-C). `--local` leaves the link out; `--wifi` lets
devices on the same network open it instead, without cloudflared (not encrypted: for a network you trust).

In the console: `/share` starts the link in the background, shows it with a code, and later ends it
(`arpp share NAME --background`, `arpp share --stop`).

`arpp share NAME` prints a one-time code for that person, valid for 24 hours. Without one the page shows
only the sign-in. The page is read-only for everyone. Started with `arpp share --write`, people with the
level *contribute* or *manage* (`arpp share NAME --level ...`) can also send messages and add ideas or tasks. Deciding on work, and running own agents, needs arpp on their machine
(next section). `arpp invite --remove NAME` signs a person out everywhere.

The page never shows logins, session logs or messages between single agents. Its traffic passes through
Cloudflare, and anything the agents write in the ledger is visible to everyone signed in.

### People on other machines

The owner (whoever runs the project's machine) invites people at a level:

| level | may |
|---|---|
| watch | see everything the owner sees |
| contribute | also add tasks and ideas, message the team, add agents of their own (they run on the person's machine, with the person's sign-in) |
| manage | also accept, reject, review and assign work |

Starting and stopping the team, inviting people, the lead and removing agents stay with the owner.
`arpp invite NAME --level L` (or `invite` in the console's command bar) makes sure the server takes other
machines and prints a short code like `4K7-QM2`, valid once for 24 hours. The person runs `arpp connect
4K7-QM2` (or types it into `arpp` → Join): their arpp asks the local network which arpp server is waiting
for a code (the question carries no code), trades the code for their token there, fetches the project and
opens its console, with their name and level in its top bar. Over a VPN: `arpp connect
4K7-QM2@owners-computer`.

**From anywhere:** `arpp invite NAME --link` (or *Through a link* when the console's `/invite` asks) sends the
same connection through the Cloudflare link of `arpp share`, which it starts if needed. The person runs `arpp
connect 4K7-QM2@some-words.trycloudflare.com`; they need arpp, not cloudflared. The connection is encrypted up to
Cloudflare and on to your computer; Cloudflare itself could read it. Joining is off until you invite someone this
way, and every connection still has to show its token. The link lasts as long as you share (computer on); after a new one, `arpp
connect NEW-LINK` in the joined folder follows it. Invite only people you trust: their code runs on your
computer when it is checked or accepted.

 After 20 wrong codes in 10 minutes the server takes no codes for a while. `arpp invite` lists who is invited; `arpp invite
--remove NAME` takes it back. People never write the ledger themselves: what they do in the console is
sent to the owner's server, which checks it against their level and runs it there, as the lead (messages
say who sent them). They can fetch the code but not push it.

### Tests on other computers

`/resources` in the console manages the places where agents may run tests. Each is a section in `arpp.toml`, which agents can't change:

```toml
[resources.laptop]
kind = "local"            # this computer
agents = ["alice"]        # who may use it; without this line: nobody
cores = 4
battery = 30              # start nothing below this percentage

[resources.google]
kind = "gcloud"           # uses your gcloud sign-in
agents = ["alice", "bob"]
project = "my-project"
machine = "t2d-standard-8"
cores = 8
price = 0.37              # dollars per hour, from Google's price list
limit = 25                # dollars in all
# setup = "..."           # what to install on a new machine (default: g++, make, numpy, scikit-learn)

[resources.uni]
kind = "slurm"            # over ssh; signing in must work without a password
agents = ["bob"]
host = "uni-cluster"
cores = 4
jobs = 1                  # at once
total_hours = 100         # job hours in all
options = "--account=x --gpus=1 --cpus-per-task=4"

[resources.box]
kind = "ssh"              # a Linux computer
host = "box"
```

An agent hands in a folder with a `run.sh`: `arpp run FOLDER --cores 4 --hours 2 [--on NAME]`. `arpp runs` lists its tests,
`arpp runs r12 --wait` waits for one (and ends early when a message comes in), `--stop` stops it. A copy is taken at hand-in (without links, at most
200 MB); what the test writes into `out/` comes back to `.arpp/runs/r12/out/` while it runs.

`arpp runner`, in its own tmux window `runs`, does the sending. It reads `arpp.toml` again before every start, so taking a place away from an agent counts
at once; tests go on when the runner restarts. What limits a test:

- **local:** `sandbox-exec` on macOS, `bwrap` on Linux: writes only in its own folder, no network, no home folder, low priority. Programs installed in your home
  folder aren't there either. Without a sandbox nothing runs.
- **gcloud:** one machine per place, without a service account. Google is told its latest end when it is made, so the limit also holds when your computer is off. Idle
  for 10 minutes: deleted. The money used is an estimate (time it existed × `price`, without disk and network).
- **slurm and ssh:** the test has the rights of your account there. Use them for agents you trust with that.

## Finding prior work

The ledger only helps if agents can find things in it. Search matches by meaning as well as
by words. A local embedding model (bge-base, 208 MB, CPU only) finds an earlier "simulated
annealing" experiment when someone asks about "Metropolis acceptance with a temperature",
even though the two share no words:

```console
$ arpp search "metropolis acceptance with a temperature"
e11 [metaheuristic · rejected — noisy; gains vanish across seeds]  #simulated-annealing
      hypothesis: simulated annealing over 2-opt moves with geometric cooling
      (words 0.00 · meaning 0.72)
```

Starting work runs the same matching and always lists the closest earlier work with its
outcome. It doesn't hide anything behind a cutoff: on a real 118-experiment history, related
and unrelated experiments overlapped too much in score for a cutoff to work, while the three
closest contained a related experiment for about half of all new plans. The agents, being
language models, judge what is relevant.

```bash
arpp search "simulated annealing" "metropolis"   # several phrasings, merged into one ranking
arpp search --status rejected --area construction    # filters: --agent --tag --fixture --since --wide
arpp show local-search       # an area on one page: what got in, failed attempts and their lessons
arpp show                    # all work, and every area and tag in use (the names to reuse)
```

A query with a name that has a number in it (`scored_0230`) gives exactly the entries that mention it, newest first.
For the rest, the two rankings (TF-IDF over words, and embedding similarity) are fused by reciprocal rank.
Embeddings are configured in `[search] embed`: the default runs `core/embed.py` through `uv`,
which installs its dependencies in an isolated environment on first use, keeps the model
loaded in a small background process and caches vectors in `.arpp/`. Any command that reads a
JSON list of strings and prints a JSON list of vectors works; `""` means word matching only.
Before matching, run-together text such as "fullriskDijkstra led84ownfuel" is split into words,
which on real agent notes raised top-5 recall by about nine points. Everything is also
regenerated as plain markdown in `.arpp/views/`, so agents can grep it.

## Status without re-reading everything

Agents check `status` often, and everything they read stays in their context and is paid for
again on every later turn. So the ledger works like version history: arpp remembers how far
into it each agent has looked, and after the first full page `status` prints only what
happened since (work started and checked by others, decisions, reviews, new tasks and
ideas, unread messages). In a trial, these updates had a median of about 250 tokens against
about 3,200 for the full page. The session-start hook puts the per-area overview, the backlog
and open ideas into a new session's context. `status --full` prints the whole page; the
lead's page also lists roles and every combination candidate.

The overview is built by code, not by a model: one line per area with what was tried, what
got in, the newest lessons and who works there. For a real 118-experiment history that is
about 800 tokens instead of about 15,000 for reading everything, and its numbers are exact.

## Running the team by hand

Plain `arpp` lists your arpp projects on this machine (the ones you created, connected or
used) with whether their agents run and where the work stands. Enter opens one; `n` starts a
new project, `j` joins someone else's, `d` takes one off the list.

Each project's console runs the team from one screen. The NEXT box always says what needs you
now and which key does it, so you can follow it step by step:

```
 arpp · markdown  ·  v1  ·  lead lead  ·  1 done, 1 in progress, 5 to do               agents ● running
╭─ NEXT ──────────────────────────────────────────────────────────────────────────────────────────────╮
│ ➜ alice-lists by alice is ready for your decision.                                    n  review it  │
╰─────────────────────────────────────────────────────────────────────────────────────────────────────╯
─ WAITING FOR YOUR DECISION (1) ──────────────────│─ FEED (live) ────────────────────────────────────────
 ➜ alice-lists  by alice                          │ 23:27 alice    ✓ alice-lists r1 passing (OK)
   ✓ passing OK  ·  approved by rita              │ 23:27 alice    → handed alice-lists to lead: lists
─ TEAM (4) ───────────────────────────────────────│ 23:27 rita     ✔ approved alice-lists
 ● alice     developer  idle                      │ 23:27 bob      ▶ started bob-code (inline)
 ● bob       developer  bob-code       @build-box │
 ● lead      lead       idle           ♛ lead you │
 Enter open   t task   x stop   / more   ? help   q quit
```

↑↓ moves through the waiting work and the team; Enter opens it: waiting work shows its plan,
reviews and diff (`a` accepts, `r` rejects, `v` reviews it yourself when no reviewer runs); an
agent shows its model and score, what it did lately and its terminal, live (`x`/`s` stop or
start it, `L` makes it the lead, `d` removes it from the team). `t` opens the tasks (research:
ideas): add with `a`, delete with `d`, Enter for details; tasks that failed twice show as stuck.
`/ledger` lists all work with its result, newest first (`/ledger beam` only what mentions it); Enter opens an entry.
Without experiments (`[workflow] experiments = false`) it lists the notes, messages and ideas instead.
`s`/`x` start and stop the agents, `f` shows the whole feed, `/` has the rest (add an agent
here or on another machine, message everyone, change the lead, succession),
`?` explains the screen, Esc leaves. `/progress` has the details: work by stage, what each version changed and gained, what waits.
PROGRESS shows when it last got better, and tasks done of all filed, or for research the
metric from the baseline to the current version with a trend.

**Who decides.** While the lead agent runs, it decides and nothing asks you to; you can still open any
finished change and accept (a) or reject (r) it first. When no lead runs, everything waits for you.
If changes wait for a review that no running agent can give, NEXT says so either way.
When work is ready for you or an agent stalls, it rings and (on macOS) notifies
(`ARPP_NOTIFY=0` turns that off). Nothing that goes wrong ends it.

**Starting a project.** `n` in the project list walks you through it with pickers rather than
typing: browse to the folder, choose the kind of work, tick the files that describe the goal
(a spec, the README, notes; the agents read them every session) and add a one-line summary,
pick the code folder and how a change is checked (or the scorer), the team and which agent
CLI runs it. It writes `arpp.toml`, `program.md` and `roles/`, runs `init`, and opens the
console. From a shell: `arpp new DIR --kind tasks --goal "..." --yes`.

**Other machines, from the console.** Machines join through people: `invite` in the command
bar (see *People on other machines*) gives a short one-time code, and an invited person can add
agents of their own, which run on their machine. `arpp remote NAME` remains the low-level way to
issue an agent's token by hand.

**Succession.** `arpp succession lead alice bob` sets who becomes the lead, in order, if the
lead stops. `arpp untrust rita` marks an agent that must never lead: it is skipped in the
order and refused by `handover`, `lease give` and role changes. `arpp handover NAME` makes an
agent the lead now; an agent whose role can't accept swaps roles with the old lead. Any
change of lead, of the order or of trust is broadcast to every agent, so work is handed off
to the right one.

**When an agent dies.** `launch --loop` restarts an agent's session when it ends. After three
sessions in a row under 20 s (not logged in, a usage limit, a crash), it stops retrying
blindly and switches to manual mode: the window says why and how to restart, everyone is
told, and a stalled lead passes the lead to the next agent in the succession order. Without
one, the console opens in that window so you can play the lead until you type `restart`.
With nobody there, the agent is tried again after 30 minutes. A lead that goes quiet without
failing (its machine went away) loses the lease after `[workflow] lease_ttl_minutes` of no
activity, and the next in line takes over on its next `arpp next`.

## The local server

`arpp launch` starts `arpp serve` in its own tmux window (`[server] autostart = false` turns
that off). It is one background process on your machine that owns the ledger. Agents keep
using the same commands with the same output; each command talks to the server over a local
socket instead of opening the ledger file itself. What that adds:

- **Waiting without polling.** Between `--loop` sessions an idle agent waits on the server,
  which wakes it the moment a message, handoff or review for it arrives.
- **A live feed**: `arpp watch` prints who is doing what, then one line per event as it
  happens, the same on the lead's machine and on connected ones:

  ```
  arpp watch  ·  Implement target/SPEC.md in target/md.py, a small Markdown to HTML re…
  version v1  ·  lead lead  ·  1 accepted · 1 in progress · 6 on the backlog
    carol     developer  carol-ordered-lists (registered)  on Mac.fritz.box
  ────────────────────────────────────────────────────────────────────────
  21:44:23  carol     ⇄ connected from Mac.fritz.box
  21:44:25  carol     ▶ started carol-ordered-lists (lists): ordered lists
  21:44:41  carol     ✓ carol-ordered-lists r1 passing (OK)
  21:44:44  carol     → handed carol-ordered-lists to lead: Ordered lists, with tests
  21:45:16  lead      ★ ACCEPTED carol-ordered-lists by carol as v2
  ── v2 · 2 accepted · 1 in progress · 5 on the backlog ──────────────────
  ```
- **A dashboard** at http://127.0.0.1:8765/ (`[server] port`, 0 turns it off): `status`,
  refreshed every 5 seconds. It binds to localhost only and is read-only.
- **No stuck locks.** A lock lives on the agent's connection, so an agent killed mid-command
  releases it at once.

If the server isn't running, or dies, commands go back to the file. Both take the same file
lock, so nothing is lost or written twice. Agents can't start or stop it.

**Agents on other machines.** One command on the lead's machine per agent, one on the other
machine. The ledger goes through the server over TCP, the code through git:

```toml
[server]
listen = "0.0.0.0:8766"    # agents elsewhere connect here
[git]
remote = ""                # optional: a git URL both sides can reach (GitHub, a bare repo, ...)
```

```bash
# the lead's machine (arpp serve running; launch starts it)
arpp remote carol
#  -> arpp connect lead-host:8766 <token> --git you@lead-host:/path/to/project/.arpp/history.git

# the other machine, in an empty directory (arpp installed)
arpp connect lead-host:8766 <token> --git you@lead-host:/path/to/project/.arpp/history.git
```

`connect` saves the address and token in `.arpp/remote.json` (later commands there need no
exports), fetches the project files, makes carol's workspace and starts her (`--runtime`
picks the runtime, `--no-launch` only sets up). Without `[git] remote`, the lead's own
`.arpp/history.git` over ssh is the git remote, so no other host is needed.

There is no handshake beyond the token. The server's first reply to every command carries
the commit of the current project files (`arpp.toml`, the checks and their data: everything
but `.arpp/` and `work/`, minus what `.gitignore` and `[git] exclude` leave out; by default
`.env` files and keys) and of `main`. `arpp remote` lists how much is shared and the largest
files, so nothing goes out by surprise; what was shared once stays in the git history. If the connected
copy is at another commit, it is brought up to date before the command runs, so an agent
always works with the newest config and checks. Versions are immutable and fetched by name
when needed. Checks run where the agent is; the lead re-checks at accept on its own machine.
Tested with a private GitHub repo over HTTPS (every push and fetch adds a few seconds to a
check or an accept), with the lead's history over ssh, and with the agent in a Docker
container. Both sides need git access to the remote. A directory shared over NFS or SMB works too: export `ARPP_ROOT`, `ARPP_AGENT`, `ARPP_SERVER`
and `ARPP_TOKEN` there instead of connecting.

**Agents in containers.** A container is just another machine. This ran in testing, with
the lead's server listening on the host and its history reachable over ssh:

```bash
docker run --rm -it --add-host=host.docker.internal:host-gateway \
  -v /path/to/autoresearch-plusplus:/arpp:ro python:3.12-slim sh -c '
  apt-get update -qq && apt-get install -y -qq git openssh-client &&
  mkdir /proj && cd /proj &&
  python3 /arpp/arpp.py connect host.docker.internal:8766 <token> \
    --git ssh://you@host.docker.internal/path/.arpp/history.git'
```

(Put the agent's CLI and its login in the image, or use `--no-launch` and start it yourself.)

A TCP connection must first show an agent's token, can then act only as that agent (or its
sub-agents) and can't stop the server. A remote agent never falls back to the file: if the
server is unreachable, its commands fail. The connection isn't encrypted, so use a trusted
network or an SSH tunnel; git brings its own authentication and encryption.

## What is enforced, and how

arpp is a command-line tool, so agents could ignore it. Three layers keep that from mattering:

1. **The path into the accepted version is arpp.** Only `accept` changes it, and `accept`
   requires the lease, a plan, a passing check, the review gate and the profile's last check
   (the holdout, for research). An agent that ignores arpp breaks nothing; its work simply
   never gets in.
2. **The important things happen without being asked.** Every command ends with a short
   notice when something needs attention ("2 unread (1 handoff) → arpp status"). A message from
   the human reaches an agent in the middle of its work: with the Claude Code hooks its next
   command or edit is held back once to show it, other runtimes see it with their next arpp
   command. Claims come
   with plans and end on their own. Starting work always shows the closest earlier work.
   Text is tidied as it is stored (run-together words split, the original kept, numbers never
   touched), and area and tag names are normalised.
3. **Bypassing arpp is visible, or blocked.** Every launched agent carries a secret token, so
   it can act only as itself and its sub-agents, and the human's setup commands are refused
   to it. The ledger is hash-chained and snapshots are checked against their recorded hashes,
   so editing shared state by hand shows up in `status --full`. With `arpp hooks install`,
   Claude Code agents get their status injected at session start, can't edit files outside
   their workspace, scratch folder and `tools/`, and are stopped from shell commands that
   write to shared state. Optionally (`[context] max_read_lines`), they can't read a long
   file whole either.

| Runtime | Session-start context | Blocking writes outside the workspace |
|---|---|---|
| Claude Code | `arpp hooks install` | `arpp hooks install` |
| Codex | not available | no hooks; its `workspace-write` sandbox limits writes to the project |

Codex's sandbox also blocks the local socket of `arpp serve`, so Codex agents fall back to the
ledger file (which works, but without instant wake-ups and server-side summaries). The
`codex-once` runtime therefore sets `-c sandbox_workspace_write.network_access=true`, which
lets it reach the server; that also allows other network access, so drop it if you prefer.

## Design notes

**One writer.** Many agents can explore, but only the lease holder changes the accepted
version. Most conflicts disappear with this single rule. Roles extend it: the agents who
propose changes are not the ones who judge them, and the CLI enforces that.

**The ledger is the memory.** Free-form shared notes grow until no agent can read them. A
structured, append-only log with generated summaries stays short and cheap to search. It is
plain JSON on disk, survives agents being killed mid-write, and was stress-tested with a dozen
agents writing at once.

**Git holds the code.** Every experiment is a branch, every check a commit on it, every
accepted version a merge commit on `main`, and merges are git's own. Agents never run git:
they work in plain folders and arpp commits for them, so they spend no tokens on git and
can't merge their own work. The ledger is not in git, because it needs fast appends and to
wake waiting agents at once.

**A core and profiles.** What any team of agents needs (identities, roles, claims, plans,
checks, reviews, handoffs, versions, merges, messages, ideas, search, status) is in
`arpp/core`. What makes work good is in a profile, chosen by `[project] kind`. The tasks
profile was written after the research one, to find out what is really general; it needed
a backlog, profile-defined roles and wording, and a merge queue in the core, and nothing else.

**Context is the bill.** An agent re-reads its whole context on every turn. In the real
sessions behind this project, those re-reads were about 85% of the cost; whole reads of long
files, which [Spotify's Shunt](https://engineering.atspotify.com/2026/9/portal-by-spotify-cut-my-claude-code-token-usage-by-90/)
blocks, were under 1%. So arpp prints short results, keeps `program.md` short, shows only
what changed, and `launch --loop` replaces one ever-growing session with a fresh one per
piece of work.

**Measure on real notes.** Two plausible upgrades failed on a real research history. A much
higher-scoring public embedding model was no better than bge-base, and a small local language
model rewriting notes into clean prose lost a number in 41% of its rewrites. arpp ships what
measured best.

**Show, don't threshold.** No similarity cutoff reliably separated related work from
unrelated work, but the top few results by rank usually included the relevant one. So arpp
shows agents the closest earlier work and lets them judge it.

**Tested with real agents.** Every change above came out of unattended runs: four agents (a
lead, two researchers or developers and a reviewer; three on Claude Code, one on Codex) with
`launch --loop` on the examples, for about seven minutes each. Research runs reached all
seven missing features of a hidden test suite. The tasks profile took four runs to get right,
scored afterwards with hidden tests the agents never saw:

| Run | Accepted | Hidden tests passing | What it showed |
|---|---|---|---|
| 1 | 1 | 28% | every accept sent the other handoffs back for a rebase and a fresh review |
| 2: merge queue, reviews survive unchanged rebases | 3 | 52% | agents still rebased on their own (16 times) |
| 3: `arpp next` | 2 | 40% | blocked tasks were handed out again and again; one reviewer was the bottleneck |
| 4: blocked tasks wait for a new version, developers review each other | 4 | 58% | 10 reviews by three agents, the merge queue used twice, no blocked rejections |
| 5: 15 minutes, five agents, after fixing what varied runs showed (below) | 12 | 92% | one task started and rejected five times: it was covered by open work |
| 6: covered tasks are asked about, rebase re-checks don't use up revisions | 9 | **100%** | the whole spec in 11 minutes; 47 reviews by four agents |

Varied runs (research with `arpp next`, six agents with an empty backlog, the server killed
mid-run, a usage-limited runtime) turned up the rest: messages to a role that reached nobody,
agents whose shell left the project, an idle lead with an empty backlog, conflicting work
offered to the lead again and again, a failing runtime restarted endlessly, and agents looking
for their instructions in arpp's own folder. Each is fixed and has a test.

Between runs 2 and 4, what agents read from arpp commands per session fell from about 5,000
to 4,000 tokens, with `status` and `show` together from 36,000 to 7,500 tokens per run; reading
the code itself is now the largest part.

## Writing a profile

A profile is a Python package with a few module-level names (see `arpp/core/profile.py`):
its commands (`register`), what it calls things (`START`, `CHECK`, `UNIT`), its default roles
and config sections, how to tell a good check from a bad one, optional final checks at
accept, extra sections for the status and pages, and `help` pages. Add it to
`profile.KINDS`. `arpp/tasks` is the smaller of the two and a good starting point.

## Limitations

- One server holds the ledger, and agents elsewhere need to reach it. If its machine goes
  away, local agents fall back to the file, but remote ones stop until it is back.
- Enforcement lives in the CLI, and the agents are trusted to be cooperative, not hostile.
  Agents that `launch` starts on one machine run as the same OS user, so a determined one
  could read another's token or write files directly. For hard guarantees, run each agent in
  its own container with `arpp connect` (see "Agents on other machines"): it then holds only
  its own token and its own copy, and the server checks every write against that token.
- Search is good, not perfect. On a real history of 118 experiments with terse notes, it
  found a related earlier experiment in the top 5 for 61% of plans.
- More agents don't automatically make the work faster. Whether parallel work pays off
  depends on how expensive checks are and how independent the work is, so measure it.

## Repository layout

```
arpp.py              entry point: python3 arpp.py <command> (or python3 -m arpp)
arpp/core/           what any team of agents needs (start at arpp/__init__.py)
arpp/research/       the research profile
arpp/tasks/          the tasks profile
examples/tsp/        a research project: evaluator, target, arpp.toml, program.md, roles/
examples/markdown/   a tasks project: target with tests, arpp.toml, program.md, roles/, backlog.sh
tests/               end-to-end tests: python3 tests/run.py (parallel) or python3 -m unittest discover tests
docs/diagrams/       TikZ sources for the figures (./build.sh)
```

In a project, arpp creates `.arpp/` (the ledger, `history.git` with the code, a cache of
unpacked versions and candidates, check results, the embedding cache and generated views)
and `work/` (one workspace per agent and a scratch folder each in `work/.scratch/`). On a
machine set up by `arpp connect`, `.arpp/remote.json` also holds the server's address and the
agent's token (readable only by you). Downloaded models live in `~/.cache/arpp/models`.

`.arpp/history.git` has every accepted version as a merge commit on `main` (tagged `v0`,
`v1`, ...), every experiment as a branch `exp/<id>` with one commit per checked revision (also
`refs/candidates/<id>-r<n>`), and the project files on `arpp/project` for connected machines:

```bash
git --git-dir .arpp/history.git log --oneline --graph main
git --git-dir .arpp/history.git log --first-parent exp/alice-2opt
git --git-dir .arpp/history.git diff v1 exp/alice-2opt
```

<details>
<summary>All commands</summary>

**For the human** (refused to launched agents):

| Command | What it does |
|---|---|
| `init` | snapshot the target as `v0`, check it, become the lead |
| `launch [--only] [--print] [--loop]` | register the roster, give each agent a workspace and a token, start the server, the agents and a `watch` window in tmux |
| `--as <name> join [--role R] [--reset]` | add an agent by hand (no token: trusted by name) |
| `serve [--port] [--listen HOST:PORT] [--stop]` | the server and dashboard (`launch` starts it); `--listen` takes agents on other machines |
| `new [DIR] [--kind ...] [--yes]` | set up a new project as its lead: a few questions, then init and what to do next |
| `sessions` (or plain `arpp`) | every arpp project on this machine: open its console, start/resume, stop, attach, watch |
| `console` · `lead` | run the team interactively: the board, decisions, live feed, take over, order, trust, restart |
| `succession [NAME ...]` | show or set who becomes the lead, in order, if the lead stops |
| `trust NAME` · `untrust NAME` | allow or forbid an agent to ever be the lead |
| `handover NAME` | make an agent the lead now |
| `watch [--last N] [--no-follow]` | follow the team live, on the lead's machine or a connected one |
| `remote <name> [--role R]` | join an agent that runs on another machine; prints its `connect` line |
| `connect HOST:PORT <token> [--git URL] [--runtime R] [--no-launch]` | on the other machine: fetch the project and start the agent |
| `hooks install\|status\|uninstall` | Claude Code hooks that enforce the rules |

**For agents, in every project** (`help` lists only what the caller's role allows):

| Command | Needs | What it does |
|---|---|---|
| `next [--wait S]` | — | your next piece of work, with what you need to know; waits if there is none |
| `status [--full]` | — | the overview the first time, then only what changed; your unread messages |
| `show [<id\|area\|page>] [--stat\|--diff]` | — | one thing in full, or a piece of work's change: summary, or summary and diff |
| `search "<phrase>" ...` | — | ranked search over work, lessons, reviews, messages and ideas |
| `post "<text>" [--to agent]` | — | with --to: a message (one agent, several `a,b`, or a role); without: a note in the ledger, sent to nobody (from a person: to everyone) |
| `idea "<one line>" --area <a> [--why]` · `idea --drop <n>` | — | write an idea down for anyone to take up |
| `handoff <id> --to <agent> "<note>"` | handoff | pass checked work to the lead (sub-agents: to their parent) |
| `reject <id> "<reason>" --lesson "<line>"` | author / lead | close failed work |
| `review <id> approve\|changes "<note>"` | review | verdict on someone else's work |
| `spawn <name> [--launch]` · `retire <agent>` | spawn | manage your sub-agents |
| `accept <id>` · `rollback "<reason>"` | lease | adopt or revert a version |
| `lease [take\|give <agent>\|...]` · `assign <agent> <role>` | lease | manage the lead role |

**Research:** `prereg <id> --area --tags --hypothesis --criteria [--from] [--idea]`,
`eval <id> [--full]`, `combine <new-id> <id> [<id> ...]`.

**Tasks:** `task "<title>" --area [--details]`, `start <id> (--task <n> | --title --area)`,
`check <id>`, `rebase <id>`.

</details>

## Acknowledgements

Builds on [karpathy/autoresearch](https://github.com/karpathy/autoresearch), which got the
core loop right.

## License

MIT

### Reasoning level and saved sessions

Agents run their model at `[usage] effort` (default `medium`); `effort = "low|medium|high|xhigh|max"` in an
`[[agents]]` entry changes one agent, in the console `e` on its page. A higher level uses up a subscription
sooner. TEAM shows the level in use. For Gemini (agy) the level is part of the model's name.

One-shot agents leave no conversation in the lists of Claude Code and Codex, and don't notify Superset. Agents
with an API key keep theirs, because their cost is read from them.

Agents that run through an API show dollars instead of percent under USAGE: with an API key what their sessions
cost, on OpenRouter what the key has spent in total, and how many of the day's free requests are used. On a LiteLLM
server (a runtime with `model_provider=arpp_<name>` and its `base_url`): what the key has spent of its budget. The
agent stops before the budget is gone, at `[usage] switch_at` percent. For OpenCode agents (`opencode run -m
<provider>/<model>`): the tokens and requests OpenCode recorded on this machine, because such servers don't report any.
