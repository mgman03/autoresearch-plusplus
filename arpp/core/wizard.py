"""`arpp new`: set a project up as its lead, with a few questions; `join_project`: as an agent.

Asks what kind of work (a backlog of software tasks, or research against a score), the goal,
where the code is, how a change is checked, and the team; writes arpp.toml, program.md and
roles/ (from the profile's templates), runs `init`, and ends with what to do next. Every
question has a default (Enter takes it), and every answer can be given as a flag instead, so
it also runs unattended (`arpp new DIR --kind tasks --goal "..." --yes`).
"""
import os
import shlex
import shutil
import sys
from pathlib import Path

from .util import Fail

NAMES = ["alice", "bob", "carol", "dave", "erin", "frank", "grace", "heidi"]
RUNTIMES = {"claude-once": "Claude Code (recommended)",
            "codex-once": "Codex",
            "manual": "nothing runs: prints each agent's prompt (try it out for free)"}

BOLD, DIM, ACC, OFF = ("\033[1m", "\033[2m", "\033[38;5;208m", "\033[0m") if sys.stdout.isatty() else ("",) * 4


def ask(question, default="", choices=None, yes=False):
    if yes:
        return default
    hint = f" [{default}]" if default else ""
    if choices:
        for key, text in choices.items():
            print(f"     {BOLD}{key}{OFF}  {DIM}{text}{OFF}")
    while True:
        try:
            answer = input(f"  {ACC}?{OFF} {question}{DIM}{hint}{OFF} ").strip()
        except EOFError:
            answer = ""
        answer = answer or default
        if not choices or answer in choices:
            return answer
        print(f"    one of: {', '.join(choices)}")


def ask_long(question, default="", yes=False):
    """A few lines; an empty line ends."""
    if yes:
        return default
    print(f"  {ACC}?{OFF} {question} {DIM}(an empty line ends){OFF}")
    lines = []
    while True:
        try:
            ln = input("    ")
        except EOFError:
            break
        if not ln.strip():
            break
        lines.append(ln)
    return "\n".join(lines) or default


def toml_str(text):
    text = text.strip()
    if "\n" in text:
        return '"""\n' + text.replace('"""', "'''") + '\n"""'
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def write_config(d, a):
    team = [("lead", "lead")] + [(n, a.worker_role) for n in NAMES[:a.workers]] + \
        [(n, "researcher") for n in ["rae", "rex", "ria", "rob"][:a.researchers or 0]] + \
        ([("rita", "reviewer")] if a.reviewer else [])
    L = ["# arpp.toml, written by `arpp new`. The human edits this (and program.md and roles/); agents never do.", "",
         "[project]", f'kind = "{a.kind}"', "", "[goal]", f"statement = {toml_str(a.goal)}",
         f'target = "{a.target}"      # the code; each agent gets a private copy under work/<agent>/']
    if a.kind == "tasks":
        L += ["", "[check]", "# Run on a clean copy of every change; exit code 0 means passing.",
              f"command = {toml_str(a.check)}", "timeout_s = 300"]
    else:
        L += ["# Scorer: arpp appends --candidate DIR --fixtures a,b --seed N; the LAST line of stdout must be",
              '# JSON: {"scores": {"<fixture>": <number>}, "errors": []}',
              f"evaluate = {toml_str(a.evaluate)}", "timeout_s = 900", "",
              "[metric]", f'direction = "{a.direction}"', "min_improvement = 0.005      # relative, on the dev mean",
              "max_fixture_regression = 0.02", "", "[fixtures]",
              f"dev = [{', '.join(toml_str(x) for x in a.dev)}]",
              f"holdout = [{', '.join(toml_str(x) for x in a.holdout)}]      # scored only at accept", "seeds = [0]"]
    L += ["", "[review]", f"required = {'true' if a.reviewer else 'false'}", "min_approvals = 1", "",
          "[search]", 'embed = ""      # word matching; see the README for meaning search', "",
          "[server]", 'listen = ""     # e.g. "0.0.0.0:8766" lets agents on other machines connect (arpp remote NAME)',
          ""]
    for name, role in team:
        L += ["[[agents]]", f'name = "{name}"', f'role = "{role}"', f'runtime = "{a.runtime}"', ""]
    (d / "arpp.toml").write_text("\n".join(L))
    return team


def copy_templates(d, kind):
    src = Path(__file__).resolve().parent.parent / kind / "template"
    if not (d / "program.md").exists():
        shutil.copy(src / "program.md", d / "program.md")
    (d / "roles").mkdir(exist_ok=True)
    for f in (src / "roles").glob("*.md"):
        if not (d / "roles" / f.name).exists():
            shutil.copy(f, d / "roles" / f.name)


def new_project(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="arpp new", description="set a project up as its lead")
    ap.add_argument("dir", nargs="?")
    ap.add_argument("--kind", choices=["tasks", "research"])
    ap.add_argument("--goal")
    ap.add_argument("--target")
    ap.add_argument("--check", help="tasks: the command that checks a change (exit 0 = passing)")
    ap.add_argument("--evaluate", help="research: the scorer command")
    ap.add_argument("--direction", choices=["minimize", "maximize"])
    ap.add_argument("--dev", help="research: dev fixtures, comma-separated")
    ap.add_argument("--holdout", help="research: holdout fixtures, comma-separated")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--researchers", type=int, help="tasks: agents that look for missing work first")
    ap.add_argument("--reviewer", action=argparse.BooleanOptionalAction, default=None)
    ap.add_argument("--runtime")
    ap.add_argument("--yes", action="store_true", help="take the default for everything not given")
    a = ap.parse_args(argv if argv is not None else [])
    y = a.yes
    print(f"\n{BOLD}New arpp project{OFF}  {DIM}— you are its lead: you set the goal and decide what is accepted.{OFF}\n")
    d = Path(a.dir or ask("Project directory (the code lives in it, or will):", os.getcwd(), yes=y))
    d = d.expanduser().resolve()
    if (d / ".arpp").exists():
        raise Fail(f"{d} is already an arpp project; `arpp sessions` opens it")
    d.mkdir(parents=True, exist_ok=True)
    a.kind = a.kind or ask("What kind of work?", "tasks", {
        "tasks": "a backlog of software tasks; a change is good when its check (e.g. the tests) passes",
        "research": "make a score better (faster, shorter, more accurate) on test cases, measured by a scorer"}, yes=y)
    a.goal = a.goal or ask_long("The goal, in a sentence or two (agents read it every session):",
                                "Make the code in target/ do what its tests say.", yes=y)
    guess = next((n for n in ("target", "src", "code") if (d / n).is_dir()), "target")
    a.target = a.target or ask("Folder with the code the agents change (inside the project):", guess, yes=y)
    if not (d / a.target).is_dir():
        (d / a.target).mkdir(parents=True)
        print(f"    {DIM}created {a.target}/ (empty): put the code there before starting the agents{OFF}")
    if a.kind == "tasks":
        a.check = a.check or ask("Command that checks a change, run inside a copy of the code (exit 0 = passing):",
                                 "python3 -m unittest discover -q", yes=y)
        a.worker_role = "developer"
    else:
        a.evaluate = a.evaluate or ask("Scorer command (see the note at the end):", "python3 evaluate.py", yes=y)
        a.direction = a.direction or ask("Is a lower or a higher score better?", "minimize",
                                         {"minimize": "lower is better", "maximize": "higher is better"}, yes=y)
        a.dev = [x.strip() for x in (a.dev or ask("Test cases the agents score on (comma-separated):",
                                                  "case1,case2,case3", yes=y)).split(",") if x.strip()]
        a.holdout = [x.strip() for x in (a.holdout or ask("Held-out cases, scored only at accept (comma-separated, "
                                                          "Enter for none):", "", yes=y) or "").split(",") if x.strip()]
        a.worker_role = "researcher"
    if a.workers is None:
        a.workers = int(ask(f"How many {a.worker_role}s?", "2", yes=y) or 2)
    if a.researchers is None:
        a.researchers = 0 if a.kind != "tasks" else int(
            ask("How many researchers (they look for missing work first, then do tasks)?", "0", yes=y) or 0)
    if a.reviewer is None:
        a.reviewer = ask("A reviewer that must approve every change?", "yes",
                         {"yes": "safer, slower", "no": "faster"}, yes=y) == "yes"
    a.runtime = a.runtime or ask("Which agent CLI runs them?", "claude-once", RUNTIMES, yes=y)
    team = write_config(d, a)
    copy_templates(d, a.kind)
    from .sessions import remember
    from .paths import tmux_session_for
    remember(d, session=tmux_session_for(d))
    print(f"\n  wrote {d / 'arpp.toml'}, program.md and roles/  ·  team: "
          + ", ".join(f"{n} ({r})" for n, r in team))
    ready = a.kind == "tasks" or (d / shlex.split(a.evaluate)[-1]).exists()
    if ready:
        print(f"  {DIM}initialising: snapshotting {a.target}/ as v0 and checking it ...{OFF}", flush=True)
        import subprocess
        from .sessions import arpp_cmd
        p = subprocess.run([*arpp_cmd(), "--as", "lead", "init"], cwd=d, capture_output=True, text=True,
                           env={k: v for k, v in os.environ.items() if not k.startswith("ARPP_") or k == "ARPP_HOME"}
                           | {"ARPP_ROOT": str(d)})
        print("  " + (p.stdout + p.stderr).strip().replace("\n", "\n  "))
        if p.returncode:
            print(f"  {ACC}init didn't finish; fix what it says, then run `arpp --as lead init` in {d}{OFF}")
        else:                             # the whole team shows up at once (launch gives them tokens later)
            env = {k: v for k, v in os.environ.items() if not k.startswith("ARPP_") or k == "ARPP_HOME"} | \
                {"ARPP_ROOT": str(d)}
            for name, _ in team[1:]:
                subprocess.run([*arpp_cmd(), "--as", name, "join"], cwd=d, capture_output=True, env=env)
    tutorial(d, a, ready)
    return d


def tutorial(d, a, ready):
    t = "task" if a.kind == "tasks" else "idea"
    print(f"\n{BOLD}What now{OFF}")
    steps = []
    if not ready:
        steps.append(f"Write the scorer: `{a.evaluate} --candidate DIR --fixtures a,b --seed N` must print, as its "
                     f'last line, {{"scores": {{"case1": 12.3, ...}}, "errors": []}}. Then `arpp --as lead init` in {d}.')
    steps += [f"Open it: `arpp` (pick it) or `arpp console` in {d}. Its NEXT box always says what to do.",
              f"Give the agents work: t adds a {t}; add a few to start."
              + (" Research agents also find their own ideas." if a.kind == "research" else ""),
              "Start the agents: s. Each runs in tmux; Enter on an agent shows its terminal, live.",
              "Decide: finished work shows under WAITING FOR YOUR DECISION; Enter opens it with its diff, a accepts.",
              "Tune how they work: program.md and roles/*.md (keep them short), settings in arpp.toml.",
              "Other people: / invite in the console gives a short code; they run `arpp connect CODE` and "
              "can add agents of their own."]
    for i, s in enumerate(steps, 1):
        print(f"  {ACC}{i}.{OFF} {s}")
    print()


SKILLS = Path(__file__).resolve().parent.parent / "skills"     # arpp-setup, arpp-babysit, arpp-loop
SETUP = {"claude": ("Claude Code", ".claude", "/"), "codex": ("Codex", ".agents", "$")}   # name, skills folder, how a skill is called


def install_skills(tools):
    """Put arpp's skills where these programs look for skills, or renew them there. → their names."""
    names = sorted(p.parent.name for p in SKILLS.glob("*/SKILL.md"))
    for tool in tools:
        for n in names:
            f = Path.home() / SETUP[tool][1] / "skills" / n / "SKILL.md"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text((SKILLS / n / "SKILL.md").read_text())
    return names


def setup(argv=None):
    """`arpp setup`: an agent sets the project up with you, following the skill."""
    import argparse
    import subprocess
    ap = argparse.ArgumentParser(prog="arpp setup", description="let an agent set a project up with you")
    ap.add_argument("dir", nargs="?", default=".", help="the folder with the code, or a new one (default: here)")
    ap.add_argument("--with", dest="tool", choices=list(SETUP), help="which agent does it (default: the first installed)")
    ap.add_argument("--skills", action="store_true", help="only install arpp's skills, to call them from a session of your own")
    a = ap.parse_args(argv or [])
    have = [t for t in SETUP if shutil.which(t)]
    if not have or a.tool and a.tool not in have:
        raise Fail((f"{SETUP[a.tool][0]} isn't installed here" if a.tool else "neither Claude Code nor Codex is installed here")
                   + "; `arpp new` asks you the questions itself")
    if a.skills:
        for t in [a.tool] if a.tool else have:
            names = install_skills([t])
            print(f"{SETUP[t][0]}: type {', '.join(SETUP[t][2] + n for n in names)} in a new session  {DIM}(~/{SETUP[t][1]}/skills){OFF}")
        return 0
    tool, d = a.tool or have[0], Path(a.dir).expanduser().resolve()
    install_skills([tool])
    d.mkdir(parents=True, exist_ok=True)
    return subprocess.run([tool, SETUP[tool][2] + "arpp-setup"], cwd=d, env={k: v for k, v in os.environ.items() if not k.startswith("ARPP_") or k == "ARPP_HOME"}).returncode


def join_project(line, folder=None):
    """From the picker: run the `arpp connect ...` line the lead gave, in a new folder."""
    from .sessions import arpp_in
    words = shlex.split(line.strip())
    if words[:1] == ["arpp"]:
        words = words[1:]
    if len(words) == 1:                         # just the invitation code (CODE or CODE@HOST)
        words = ["connect", words[0]]
    if words[:1] != ["connect"] or len(words) < 2:
        print("that isn't an invitation code (like 4K7-QM2); ask the project's owner for one (/ invite)")
        input("Enter returns ")
        return
    if folder:
        d = Path(folder).expanduser()
        d.mkdir(parents=True, exist_ok=True)
        arpp_in(str(d), *words, "--dir", str(d))
    else:                                       # connect makes ~/arpp-<project>
        arpp_in(str(Path.home()), *words)
    input("\nEnter returns to the list ")
