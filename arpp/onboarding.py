"""The onboarding prompt every agent starts from, and launching agents in any runtime."""
import shlex
import shutil
import subprocess

from .config import roster_role
from .paths import ROOT
from .permissions import caps_of
from .util import Fail
from .workspace import rel_path, workspace


ONE_EXPERIMENT = ("Each session takes one experiment to a handoff, acceptance or rejection: continue your open "
                  "experiment if it still needs work, otherwise start the next one. Then end the session: a "
                  "fresh one starts automatically with your status, so nothing is lost and your context stays "
                  "small.")


def onboarding(cfg, s, name, loop=False):
    a = s["agents"].get(name)
    if a and a["parent"]:
        return subagent_prompt(cfg, s, name, a)
    role = a["role"] if a else (roster_role(cfg, name) or cfg["workflow"]["default_role"])
    r = cfg["roles"][role]
    arpp = f"python3 arpp.py --as {name}"
    join = "" if a else f"First run `{arpp} join`. "
    if loop:  # the prompt is reused for every session, so the first one joins and later ones must not reset
        join = (f"If `{arpp} status` does not list you yet, run `{arpp} join` first. Don't use join --reset just "
                "to start a session: your workspace carries over from the last one. ")
    prompt = f" and {r['prompt']}" if (ROOT / r["prompt"]).exists() else ""
    return (f"You are agent {name} with role '{role}' in a multi-agent research org coordinated by arpp. "
            f"Run every coordination command as `{arpp} ...`. {join}Then read program.md{prompt} and "
            f"research.toml and follow them, including the naming rules in program.md. Your permissions: "
            f"{', '.join(r['can']) or 'read and post only'}. "
            + (ONE_EXPERIMENT if loop else "Keep going until the human stops you."))


def subagent_prompt(cfg, s, name, a):
    arpp = f"python3 arpp.py --as {name}"
    caps = ", ".join(sorted(caps_of(s, cfg, name))) or "none"
    task = a.get("task") or f"ask {a['parent']} via arpp inbox"
    return (f"You are sub-agent {name}, working for {a['parent']} in a multi-agent research org coordinated "
            f"by arpp (see program.md). Your task: {task}. ALWAYS identify yourself explicitly: run every "
            f"command as `{arpp} ...` (your environment may still carry your parent's ARPP_AGENT). Your "
            f"workspace is {rel_path(workspace(name))}/ and you may only edit files there. Your permissions: "
            f"{caps}. Read program.md (especially 'Sub-agents') and research.toml, then work: claim, prereg, "
            f"eval, and hand promising results to {a['parent']} with `{arpp} handoff <exp> --to {a['parent']} "
            f"\"...\"`. Report findings to {a['parent']} with `{arpp} post --to {a['parent']} \"...\"`. "
            f"Stop when your task is done.")


def launch_command(cfg, s, name, runtime, loop=False):
    """The shell command that starts `name`. With `loop`, each session does one experiment and
    a new one starts when it ends: a long session re-reads its whole history on every turn."""
    tpl = cfg["runtimes"].get(runtime)
    if not tpl:
        raise Fail(f"unknown runtime {runtime!r}; define it under [runtimes] in research.toml")
    prompt = onboarding(cfg, s, name, loop)
    inner = tpl.format(prompt=prompt, prompt_q=shlex.quote(prompt), name=name, root=str(ROOT))
    if loop:
        inner = (f"while :; do {inner}; echo 'arpp: session ended (Ctrl-C stops the loop)'; "
                 f"python3 arpp.py --as {shlex.quote(name)} wait; sleep 2; done")
    return f"cd {shlex.quote(str(ROOT))} && export ARPP_AGENT={shlex.quote(name)} && {inner}"


def tmux_open(session, window, command):
    if not shutil.which("tmux"):
        raise Fail("tmux not found; use --print and run the commands yourself")
    if subprocess.run(["tmux", "has-session", "-t", session], capture_output=True).returncode != 0:
        subprocess.run(["tmux", "new-session", "-d", "-s", session, "-n", window, command], check=True)
    else:
        subprocess.run(["tmux", "new-window", "-t", session, "-n", window, command], check=True)
