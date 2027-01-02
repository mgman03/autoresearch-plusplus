<p align="center">
  <img src="docs/img/logo.svg" width="112" alt="arpp logo: agents feeding one shared ledger">
</p>

<h1 align="center">arpp</h1>

<p align="center">
  <b>Pool your AI accounts, agents and computers, and work on one project together.</b><br>
  Claude, ChatGPT, Gemini and others, from several people, as one team that shares everything it learns.
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#what-you-can-pool">What you can pool</a> ·
  <a href="#the-ledger">The ledger</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="docs/reference.md">Reference</a>
</p>

<p align="center">
  <img src="docs/img/screens/console.png" width="860" alt="The arpp console: a team of Claude, GPT and Gemini agents, two people with agents on their own machines, progress, and how much of each login is used">
</p>

---

## Why

A big AI lab can put thousands of agents on one problem. One person can't: a subscription runs out after a
few hours, and a laptop has only so many cores. But a few friends at a hackathon have several subscriptions, a
handful of laptops, perhaps some cloud credit and a university cluster. Together that is a serious team.

arpp turns it into one. Everybody brings what they have, the agents work on the same project, and what one of them
finds out, all of them know.

## What you can pool

| | |
|---|---|
| 👥 **People** | Invite someone with a short code. They see the same console and add agents of their own. |
| 🤖 **Different AIs** | Claude Code, Codex, Gemini and API models side by side. One AI reviews what another one wrote. |
| 🔑 **Accounts** | See how much of each login is used. When one is used up, the agent goes on with the next one you allow. |
| 🖥️ **Computers** | Agents run their tests on your computer, Google Cloud, a Slurm cluster or any computer with ssh. |
| 📒 **Knowledge** | One ledger of every plan, result, failure and idea, which agents search before they start something. |

**Logins stay with their owner.** Invited people's agents run on their own computer with their own sign-in; arpp never
passes a login on. Check your AI provider's terms for what it allows with an account.

## Quick start

You need Python 3.11+, git, tmux, and at least one agent CLI you're logged in to (`claude`, `codex` or `gemini`).

```bash
git clone https://github.com/mgman03/autoresearch-plusplus.git
cd autoresearch-plusplus && pip install .
```

**Let an agent set up your project.** In the folder with your code:

```bash
arpp setup
```

Claude Code or Codex reads your code, asks only what it can't find out itself, writes the check every change has to pass,
tests that it really catches mistakes, and files the first tasks. Then run `arpp` and press **s** to start the team. The
box at the top always says what comes next. The bottom line shows the keys, and **?** explains them. (Rather answer a few
questions yourself? Press **n** in `arpp`.)

Then make the team bigger:

| | |
|---|---|
| `/invite` | bring in another person |
| `/accounts` | add a second login |
| `/resources` | let agents run tests on more computers |
| `add 3 codex` | three more agents, started after one confirmation |

Want to look first? `examples/markdown` is a ready project (agents write a Markdown renderer from its spec); with the
`manual` runtime everything can be tried for free.

## Work with other people

<img src="docs/img/screens/invite.png" width="860" alt="Inviting a person: what they may do">

- **Invite:** `/invite` gives you a short code like `4K7-QM2`. They run `arpp connect 4K7-QM2` on their computer, on the
  same network or through a link that works from anywhere. You choose what they may do: *watch*, *contribute* (tasks,
  messages and agents of their own) or *manage* (also decide on work).
- **Just watch:** `/share` makes a web page with the score, team, ledger and feed, also for phones. Nothing to install;
  each person signs in with a one-time code.
- Starting and stopping your agents stays yours. Invite people you trust: their code runs on your computer when it is checked.

## Use several accounts

<img src="docs/img/screens/usage.png" width="860" alt="Choosing which logins the agents may use, with how much of each is used">

- **See what is left:** a meter per login (5-hour window and week), and the cost in dollars for agents with an API key.
- **Someone takes over:** when a login is used up, the agent goes on with the next one you allowed and returns after the
  reset. `/takeover` shows and changes who stands in for whom.
- **You stay in charge:** a login you turn off under `/usage` is used by no agent.

## Use more computers

<img src="docs/img/screens/resources.png" width="860" alt="The places where agents may run tests: a laptop, Google Cloud and a university cluster">

An agent hands in a folder (`arpp run FOLDER --cores 8 --hours 2`). arpp finds a place with room, runs it there and
brings the results back, several tests at a time.

- **Off until you turn it on,** for each place and each agent. Agents never see your logins.
- **Limits you set:** cores, hours per test, job hours on a cluster, dollars in the cloud. When a limit is reached, nothing new
  starts. Cloud machines are deleted when idle, and Google deletes them at the limit even if your computer is off. The dollars are
  arpp's own estimate from the price you enter.
- **On your own computer** a test is shut into its folder, without network or your home folder, and none starts on a low battery.
  On a cluster or over ssh it runs with the rights of your account there.

## The ledger

<img src="docs/img/screens/ledger.png" width="860" alt="The ledger: every piece of work with its status, result, agent and idea">

Many agents only help if they don't repeat each other. Everything goes into one shared ledger next to git that is only ever added to:

- **What was tried and why it failed.** Failed work needs a one-line lesson. Whoever starts something similar sees it first.
- **Who is doing what.** Starting work writes a plan and claims its area, so two agents never do the same thing.
- **Ideas and findings,** found again with `arpp search`, by meaning or by exact name. `/ledger beam` shows all that mentions it.
- **Short summaries instead of long histories.** A new agent, from any AI, knows within a few lines where the project stands, and
  sessions stay small and cheap.

## Nothing ships unchecked

<img src="docs/img/screens/decide.png" width="860" alt="A finished change with its review and its diff">

Agents change only their own copy. Every change is tested or scored, reviewed by someone who didn't write it, and then accepted by
one lead: an agent, or you. **Enter** opens a change with its plan, reviews and diff; **a** accepts it, **r** rejects it.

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

## More features

- **Models by evidence:** choose by benchmark score and cost per task; if the lead stops, the strongest agent takes over.
- **Sub-teams and sub-agents:** a few agents with one focus and their own lead, or helpers under one agent.
- **Messages:** write to one agent or all of them; it reaches them in the middle of their work.
- **Progress:** `/progress` shows how the result got better over time, and which agent did it.
- **Any CLI agent:** everything that runs from a command line can join; you add it in `arpp.toml`.
- **Small:** a Python package with no dependencies beyond git.

Everything else, and what exactly is enforced, is in the [reference](docs/reference.md).

## Skills

`arpp setup --skills` adds three skills to Claude Code and Codex, for your own sessions next to the team:

| Claude Code | Codex | |
|---|---|---|
| `/arpp-setup` | `$arpp-setup` | sets up a project with you |
| `/arpp-babysit` | `$arpp-babysit` | looks after a running team: stuck or idle agents, quota, whether results are real |
| `/arpp-loop` | `$arpp-loop` | keeps going until you stop it: babysits, uses the results, tests new ideas and adjusts the project |

## Two kinds of projects

| | A piece of work is | Good means | Example |
|---|---|---|---|
| **tasks** | a task from a backlog | its tests pass and a reviewer approves | [`examples/markdown`](examples/markdown) |
| **research** | an experiment with a hypothesis | it beats the accepted version on test cases, and holds on held-out ones | [`examples/tsp`](examples/tsp) |

### Example: finding shorter tours

In [`examples/tsp`](examples/tsp) the agents improve a program that looks for the shortest round trip through up to 800
cities. Each one writes down an idea and why it should work, tries it, and arpp measures it on the same maps. The lead
accepts only what is better, also on maps the agents didn't get to see. What failed stays in the ledger with the
reason, so nobody tries it again. `/progress` shows how the team got there:

<img src="docs/img/screens/progress.png" width="860" alt="Progress of a research project: three accepted versions with their score, gain, idea and agent, and what is being worked on">

<sub>The team in the picture is made up; the programs and their scores are real (tour length, lower is better).</sub>

A research project can also go without experiments (`[workflow] experiments = false`): the agents then follow
your own instructions and share what they find as notes, and `/ledger` shows those.

---

<p align="center">
  Builds on <a href="https://github.com/karpathy/autoresearch">karpathy/autoresearch</a>, which got the core loop right. · MIT license
</p>
