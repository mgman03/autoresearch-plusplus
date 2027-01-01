<p align="center">
  <img src="docs/img/logo.svg" width="112" alt="arpp logo: agents feeding one shared ledger">
</p>

<h1 align="center">arpp</h1>

<p align="center">
  <b>Run a team of AI coding agents on one project, from one terminal.</b><br>
  Claude Code, Codex and Gemini work side by side. One lead decides what ships. Nothing gets lost.
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#a-tour">Tour</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="docs/reference.md">Reference</a>
</p>

<p align="center">
  <img src="docs/img/screens/console.png" width="860" alt="The arpp console: what needs you, the work waiting for a decision, the team, progress and a live feed">
</p>

---

## Why

Put several agents on one codebase and the same things go wrong: two of them overwrite the
best version, a failed idea gets tried three times, a change that only *looked* good gets
merged, and the shared notes grow until nobody can read them.

arpp fixes each with a small rule the agents can't skip:

| | |
|---|---|
| 🔒 **One writer** | Agents change only their own copy. One lead decides what becomes the next version. |
| 🏷️ **Claims** | Starting work writes a plan and claims an area, so two agents never do the same thing. |
| ✅ **Checked first** | Every change is tested (or scored) before handoff, and reviewed by someone who didn't write it. |
| 📒 **Nothing forgotten** | Failures keep a one-line lesson; the next agent sees it before trying again. |

Everything lives in one append-only ledger next to git. arpp is a small Python package with
no dependencies beyond git.

## Quick start

You need Python 3.11+, git, tmux, and at least one agent CLI you're logged in to
(`claude`, `codex` or `gemini`).

```bash
git clone https://github.com/mgman03/autoresearch-plusplus.git
cd autoresearch-plusplus && pip install .
arpp
```

`arpp` opens your projects. Press **n** for a new one: a few questions (where the code is, the
goal, how a change is checked, the team), then its console. Add a few tasks with **t**. The box at
the top always tells you what comes next, and **n** does it: start the agents, or look at a
finished change. **/** lists everything else.

Want to look first? `examples/markdown` is a ready project (agents implement a Markdown
renderer from its spec); pick the `manual` runtime to try everything for free.

## A tour

<table>
<tr>
<td width="50%"><img src="docs/img/screens/decide.png" alt="A finished change with its diff"></td>
<td width="50%"><img src="docs/img/screens/agent.png" alt="One agent: its model, score, cost, sign-in and recent work"></td>
</tr>
<tr>
<td><b>Decide on finished work.</b> The plan, the reviews and the diff in one view; <b>a</b> accepts, <b>r</b> rejects. While a lead agent runs, it decides for you.</td>
<td><b>See each agent.</b> Its model, benchmark score and cost, how it signs in, its open work and its live terminal.</td>
</tr>
<tr>
<td><img src="docs/img/screens/model.png" alt="Choosing a model by score and cost"></td>
<td><img src="docs/img/screens/newtask.png" alt="Writing a new task"></td>
</tr>
<tr>
<td><b>Pick models by evidence.</b> Ranked by Terminal-Bench 4 with their cost per task. Strong models get the hard tasks; the best one takes over if the lead stops.</td>
<td><b>Write tasks.</b> A title and optional details, or point at spec files in the project. <b>Edit in vim</b> for longer ones.</td>
</tr>
<tr>
<td><img src="docs/img/screens/start.png" alt="Sign-in check before the agents start"></td>
<td><img src="docs/img/screens/projects.png" alt="All projects on this machine"></td>
</tr>
<tr>
<td><b>No surprises at start.</b> arpp checks every agent can sign in (your login, or an API key just for that agent) before it runs.</td>
<td><b>All your projects.</b> Running, stopped or waiting for you, with the most urgent first.</td>
</tr>
</table>

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/overview-dark.png">
  <img alt="Agents act only through arpp, which writes the shared .arpp/ state and generates the views agents read" src="docs/img/overview-light.png">
</picture>

1. **Tasks go on a backlog.** You add them, or a researcher agent finds missing work.
2. **An agent takes one**, writes its plan and works in its own copy of the code.
3. **It checks the change** (the project's tests, or a scorer) and hands it to the lead.
4. **A reviewer approves it** (if no reviewer can, the lead reviews it itself).
5. **The lead accepts it** as the next version, merged onto whatever was accepted meanwhile.

Each agent has its own tmux window and runs its CLI as you. Every session starts fresh, so context
stays small and nothing waits for input; what an agent needs to know is in the ledger.

## Subscriptions and cost

- **See what is left.** USAGE shows a meter per login (5-hour window and week), and the running cost in
  dollars for agents that use an API key.
- **Someone takes over.** When a login is used up, the agent goes on with the next one you allowed, and
  returns after the reset. `/takeover` shows and changes who stands in for whom.
- **You stay in charge.** `/usage` turns a login off: no agent uses it or switches to it, and an agent with
  nothing else left shows *requested model unavailable*. `/accounts` adds a second login.

## Watch and work together

- **Watch in a browser:** `/share` gives you a link to a read-only page with the score, team, ledger and
  feed, also on a phone. Nobody has to install anything; each person signs in with a one-time code.
- **Work together:** `/invite` gives you a short code like `4K7-QM2`; they run `arpp connect 4K7-QM2` and see the
  same console. Choose the same network or a link that works from anywhere (through Cloudflare), and a level:
  *watch*, *contribute* (tasks, messages and agents of their own, on their sign-in) or *manage* (also decides
  work). Starting and stopping your agents stays yours.

## Two kinds of projects

| | A piece of work is | Good means | Example |
|---|---|---|---|
| **tasks** | a task from a backlog | its tests pass and a reviewer approves | [`examples/markdown`](examples/markdown) |
| **research** | an experiment with a hypothesis | it beats the accepted version on test cases, and holds on held-out ones | [`examples/tsp`](examples/tsp) |

A research project can also go without experiments (`[workflow] experiments = false`): the agents then follow
your own instructions and share what they find as notes, and `/ledger` shows those.

## Keys

| Key | | Key | |
|---|---|---|---|
| **n** | do what the top box says | **t** | tasks: add, look at, delete |
| **Enter** | open finished work or an agent | **s** / **x** | start / stop the selected agent (**m**: multiple agents) |
| **f** | the whole feed | **l** | choose the lead (it decides while it runs, otherwise you do) |
| **/** | every command by name: `/ledger`, `/progress`, `/usage`, `/share`, … | **?** | help |

**Esc** always goes back one step.

## More

- **The ledger:** `/ledger` lists what was done and written down, `/ledger beam` only what mentions it.
  Agents use `arpp search`, by meaning or by exact name, before they start on something.
- **Sub-teams and sub-agents:** `add sub-team` in the command bar (a few agents, one focus, one of them leads
  it); **+** in an agent's view adds a sub-agent under it.
- **The command bar:** `/` or just start typing: every action by name, with completion (Tab) of agent names.
- **Many agents at once:** `add 3`, `add 2 reviewers`, `add 4 codex` or `add 3 like carl` in the bar: one
  confirmation, and they start. Sub-teams fold (Enter on their heading).
- **Everything else** (the ledger, roles, the server, what is enforced and why): the [reference](docs/reference.md).

---

<p align="center">
  Builds on <a href="https://github.com/karpathy/autoresearch">karpathy/autoresearch</a>, which got the core loop right. · MIT license
</p>
