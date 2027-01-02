---
name: arpp-setup
description: Set up an arpp project, where a team of AI agents works on one goal. Reads the code, works out how a change is checked or scored, proves that the check works, writes the settings and files the first tasks. Use when the user wants to set up, start or configure arpp, or wants several agents to work on their code or research problem together.
---

# Set up an arpp project

arpp runs a team of AI agents on one goal. Each agent changes its own copy of the code, a command checks every change,
and a lead accepts what is good. You do the setup, so that the user only has to start the agents. The team is only as
good as its check, so spend most of your effort there.

Run `arpp new --help` first. If `arpp` isn't found, ask the user to install it (in its checkout: `pip install .`).
If the folder already has an `.arpp/`, it is set up: say so, and offer to improve its check, `program.md` or backlog.

## 1. Look before you ask

Read the README, the specs and notes, how the code is laid out, its tests and the last commits. Work out:

- **The goal**, in one or two sentences, with a way to tell that it is reached.
- **The kind.** `tasks`: there is a list of things to build or fix, and tests say whether a change is good.
  `research`: there is a number to improve (faster, shorter, more accurate), and nobody knows yet how.
- **The code the agents change** (`--target`). It must be a folder inside the project, never the project folder itself:
  everything in it is copied for every agent. If the code lies at the top of a repository, don't move the user's files.
  Suggest a new folder next to it, with a copy of the code in `target/` (without `.git`, secrets, build output and large data).
- **What a check needs**: programs, packages, data, and how long it takes.

## 2. Ask once

Ask only what the files can't tell you, all in one message, each with your suggestion: usually the goal if it's unclear,
how many agents and from which programs (`claude-once`, `codex-once`), and whether a reviewer must approve each change.
Show your plan in a few lines: folder, kind, goal, check, team. Agents use up the user's subscriptions, so suggest a small
team (two workers and a reviewer). Wait for a yes before you write anything.

## 3. Make the check, and prove it

The check runs on a copy of the target folder, so it may not depend on the agent's own files or on absolute paths into the
original code.

**tasks:** one command, run inside the copy; exit code 0 means passing. Use the project's own tests. Without tests, write a
few for what already works. Keep it under about a minute.

**research:** a scorer outside the target folder, so that agents can't change it. arpp calls
`<command> --candidate DIR --fixtures a,b --seed N`, and the last line it prints must be
`{"scores": {"a": 12.3, "b": 9.8}, "errors": []}`. A case that fails is left out of `scores` and explained in `errors`.

- Take 4 to 8 cases that differ from each other, and 2 to 4 others as held-out cases, which are only scored on accept.
- Verify the answers in the scorer itself; never trust a number the candidate reports. Set a time limit for each case.
- Score the unchanged code three times. If the results differ, use seeds or longer runs, and set `min_improvement` in
  `arpp.toml` above the difference.

Then prove it, in a scratch copy: the unchanged code runs through, a change you broke on purpose fails or scores worse,
and for research a small real improvement scores better. Don't go on until you saw this happen.

## 4. Create it

Run it with everything filled in, for example:

```bash
arpp new DIR --kind tasks --goal "..." --target src --check "python3 -m pytest -q" --workers 2 --reviewer --runtime claude-once --yes
arpp new DIR --kind research --goal "..." --target target --evaluate "python3 evaluate.py" --direction minimize \
  --dev a,b,c,d --holdout e,f --workers 2 --no-reviewer --runtime claude-once --yes
```

Read what it prints; fix what it complains about and run `arpp --as lead init` in the folder if init didn't finish.
Then, in the project folder:

- **`arpp.toml`:** change `runtime` in an `[[agents]]` entry to mix different AIs, best with a reviewer from another one.
- **`program.md`:** add a short section on this project: what the code does, where things are, what agents must not
  touch, known traps. Every session reads this file, so keep it to what matters in every session.
- **The first work:** about five to ten pieces that can be done side by side in different parts of the code.
  tasks: `arpp --as lead task "one line" --area parser --details "the failing case, how to tell it is done"`.
  research: `arpp --as lead idea "one line" --area parser --why "what you saw that suggests it"`.
- Run `arpp --as lead status --full` and read it as an agent that knows nothing else. Fix what is unclear.

## 5. Hand over

Don't start the agents: that is the user's decision, as it uses their accounts. Tell them in a few lines what you set up,
what the check covers and what it doesn't, and what comes next: run `arpp` in the folder, press **s** to start the agents.
`/invite` lets other people join with agents of their own, and `/resources` lets agents run tests on other computers.

## Always

- Never put passwords, keys or personal data into `arpp.toml`, `program.md`, tasks or the target folder.
- Never change or delete the user's own files outside what you agreed on. Don't commit or push unless they ask.
- If you can't get a reliable check, say so plainly. Without one the agents will collect changes that only look good.
