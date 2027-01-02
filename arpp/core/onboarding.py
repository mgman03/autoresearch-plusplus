"""The onboarding prompt every agent starts from, and launching agents in any runtime."""
import json
import shlex
import shutil
import subprocess

from .config import roster_role
from . import profile
from .paths import ARPP, ROOT
from .permissions import caps_of
from .util import Fail
from .workspace import workspace


def onboarding(cfg, s, name, loop=False):
    a = s["agents"].get(name)
    if a and a["parent"]:
        return subagent_prompt(cfg, s, name, a)
    role = a["role"] if a else (roster_role(cfg, name) or cfg["workflow"]["default_role"])
    r = cfg["roles"][role]
    arpp = f"{ARPP} --as {name}"
    prof = profile.get(cfg)
    files = [ROOT / "program.md"] + ([ROOT / r["prompt"]] if (ROOT / r["prompt"]).exists() else [])
    entry = next((x for x in cfg["agents"] if x.get("name") == name), {})
    team = ""
    if entry.get("team"):
        from .config import team_lead
        lead = team_lead(cfg, entry["team"])
        members = [x["name"] for x in cfg["agents"] if x.get("team") == entry["team"] and x["name"] != lead]
        team = f" You are in the sub-team '{entry['team']}'" + (
            f", which focuses on: {entry['focus']}. Prefer work about that." if entry.get("focus") else ".")
        if lead == name:
            team += (f" You lead it: split its focus into tasks for {', '.join(members) or 'its members'} "
                     f"(`{arpp} task ... --for <agent>`), keep them on the focus, and review their changes first. "
                     f"The project's lead still accepts the work.")
        else:
            team += (f" {lead} leads it: it gives you tasks and reviews your changes first; ask it when unsure "
                     f"(`{arpp} post --to {lead} \"...\"`).")
    from .resources import line_for
    places = line_for(cfg, name)
    team += " " + places if places else ""
    return (f"You are agent {name} with role '{role}' in {prof.ORG} coordinated by arpp. The project is "
            f"{ROOT}; your workspace is {workspace(name)}. Run every coordination command as `{arpp} ...`. "
            f"Read {' and '.join(str(f) for f in files)} (short) and follow them; `{arpp} help <topic>` has more "
            f"when you need it. Your permissions: "
            f"{', '.join(r['can']) or 'read and post only'}.{team} "
            + ((prof.SESSION if cfg["workflow"]["experiments"] else getattr(prof, "SESSION_PLAIN", prof.SESSION)) if loop else "Run `arpp next` and do what it says; when that piece is done, run "
               "`arpp next` again (it waits when there is nothing). Keep going like that until the human stops you."))


def subagent_prompt(cfg, s, name, a):
    from .resources import line_for
    arpp = f"{ARPP} --as {name}"
    caps = ", ".join(sorted(caps_of(s, cfg, name))) or "none"
    prof = profile.get(cfg)
    task = a.get("task") or f"ask {a['parent']} (`arpp post --to {a['parent']}`)"
    return (f"You are sub-agent {name}, working for {a['parent']} in {profile.get(cfg).ORG} "
            f"coordinated by arpp (see {ROOT / 'program.md'}). Your task: {task}. ALWAYS identify yourself explicitly: run every "
            f"command as `{arpp} ...` (your environment may still carry your parent's ARPP_AGENT). Your "
            f"workspace is {workspace(name)}/ and you may only edit files there. Your permissions: "
            f"{caps}. Read {ROOT / 'program.md'} and `{arpp} help subagents`, then work: {prof.START}, {prof.CHECK}, "
            f"and hand promising results to {a['parent']} with `{arpp} handoff <exp> --to {a['parent']} "
            f"\"...\"`. Report findings to {a['parent']} with `{arpp} post --to {a['parent']} \"...\"`. "
            f"Stop when your task is done. {line_for(cfg, name)}".rstrip())


QUICK_EXIT = 20     # seconds: a session shorter than this did no work, the runtime probably failed
MANUAL_AFTER = 3    # quick failures in a row before the loop stops retrying blindly (`arpp stalled`)


def launch_command(cfg, s, name, runtime, loop=False, token=None):
    """The shell command that starts `name`. With `loop`, each session does one experiment and
    a new one starts when it ends: a long session re-reads its whole history on every turn."""
    tpl = cfg["runtimes"].get(runtime)
    if not tpl:
        raise Fail(f"unknown runtime {runtime!r}; define it under [runtimes] in arpp.toml")
    from .models import effort_flag, model_flag, unsaved
    from . import runners
    entry = next((a for a in cfg["agents"] if a.get("name") == name.split("/")[0]), {})
    tpl = model_flag(tpl, entry.get("model", ""))         # [[agents]] model = "..." reaches the CLI
    # One-shot runtimes (claude -p, codex exec) end after each piece of work and the loop starts a fresh
    # session; interactive ones (claude, codex) stay open, so their agent keeps asking `arpp next` itself.
    from .models import runs_nothing, session_kind, tool_of
    oneshot = session_kind(runtime, tpl) == "fresh"
    prompt = onboarding(cfg, s, name, loop and oneshot)

    keyed = entry.get("auth") == "api-key"                # its cost is read from its saved sessions
    level = entry.get("effort") or cfg["usage"]["effort"]

    def session(tpl, account):
        """The command of one session, with its login and (Claude) the status line that notes usage and cost."""
        tpl = effort_flag(tpl if keyed else unsaved(tpl), level)
        if tool_of(tpl) != "claude" or "--settings" in tpl:
            return runners.with_account(tpl.format(**fill), tool_of(tpl), account)
        from .remote import arpp_command
        line = json.dumps({"statusLine": {"type": "command", "command": " ".join(map(shlex.quote,
                                                                                    [*arpp_command(), "usage-tap"]))}})
        settings = shlex.quote(line).replace("{", "{{").replace("}", "}}")   # tpl is formatted below
        return runners.with_account(tpl.replace("claude", f"claude --settings {settings}", 1).format(**fill),
                                    "claude", account)
    fill = {"prompt": prompt, "prompt_q": shlex.quote(prompt), "name": name, "root": str(ROOT)}
    account = entry.get("account", "")
    inner = session(tpl, account)
    if loop and runs_nothing(tpl):
        # A runtime that runs nothing (manual): show the prompt, then again whenever something new
        # arrives for this agent. It never "fails", so it never stalls.
        inner = (f"while :; do {inner}; echo 'arpp: manual runtime: nothing runs here (Ctrl-C stops)'; "
                 f"{ARPP} --as {shlex.quote(name)} wait --max 3600; done")
    elif loop:
        pick = ""
        if oneshot:                      # before each session: whichever of its runtimes has quota left
            every = [c for c in runners.choices(cfg, name)[1:]
                     if session_kind(c["runtime"], cfg["runtimes"][c["runtime"]]) == "fresh"]
            if len(every) != len(entry.get("fallback", [])):
                raise Fail(f"agent {name}: a fallback has to be a one-shot runtime (claude-once, codex-once, agy-once)")
            inner = runners.loop_case([inner] + [session(model_flag(cfg["runtimes"][c["runtime"]], c["model"]), c["account"])
                                                 for c in every])
            pick = f"run=$({ARPP} --as {shlex.quote(name)} pick-runtime); "
        inner = (f"fails=0; while :; do {pick}idle=; start=$(date +%s); {inner}; echo 'arpp: session ended (Ctrl-C stops the "
                 f"loop)'; if [ $(( $(date +%s) - start )) -lt {QUICK_EXIT} ] && idle=--idle && "
                 f"! {ARPP} --as {shlex.quote(name)} worked --since $start; then fails=$((fails + 1)); "
                 f"if [ $fails -ge {MANUAL_AFTER} ]; then {ARPP} --as {shlex.quote(name)} stalled --fails $fails; "
                 f"fails=0; continue; fi; "
                 f"pause=$((fails * fails * 10)); echo \"arpp: that session lasted under {QUICK_EXIT} s ($fails in a "
                 f"row): the runtime may be failing (crash, usage limit); waiting $pause s\"; sleep $pause; "
                 f"else fails=0; fi; {ARPP} --as {shlex.quote(name)} wait $idle; sleep 2; done")
    secret = f" ARPP_TOKEN={shlex.quote(token)}" if token else ""
    if loop and oneshot:
        secret += f" ARPP_LOOP=1 ARPP_RUNS={shlex.quote(json.dumps(runners.choices(cfg, name)))}"
        # claude -p ends 10 minutes after its last reply, also in the middle of its sub-agents' work: 6 hours instead
        secret += " CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=${CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS:-21600000}"
    from .clis import key_loader, tool_of
    keys = key_loader(tool_of(tpl)) if entry.get("auth") == "api-key" else ""   # only this agent's window
    # Superset's hooks would announce every session of every agent: they look for these variables
    return (f"unset ARPP_NONE $(env | sed -n 's/^\\(SUPERSET_[A-Z_]*\\)=.*/\\1/p'); "
            f"{keys}cd {shlex.quote(str(ROOT))} && export ARPP_ROOT={shlex.quote(str(ROOT))} "
            f"ARPP_AGENT={shlex.quote(name)}{secret} && {inner}")


def tmux_window(session, window):
    """The exact window: a bare name would also match another one that starts with it."""
    return f"={session}:={window}"


def tmux_windows(session):
    """The windows open in this session."""
    try:
        p = subprocess.run(["tmux", "list-windows", "-t", f"={session}", "-F", "#W"], capture_output=True, text=True)
    except OSError:
        return set()
    return set(p.stdout.split()) if p.returncode == 0 else set()


def tmux_close(session, window):
    """End one window. True if it was open."""
    return subprocess.run(["tmux", "kill-window", "-t", tmux_window(session, window)],
                          capture_output=True).returncode == 0


def tmux_open(session, window, command):
    if not shutil.which("tmux"):
        raise Fail("tmux not found; use --print and run the commands yourself")
    if subprocess.run(["tmux", "has-session", "-t", f"={session}"], capture_output=True).returncode != 0:
        subprocess.run(["tmux", "new-session", "-d", "-s", session, "-n", window, command], check=True)
    else:
        subprocess.run(["tmux", "new-window", "-t", f"={session}:", "-n", window, command], check=True)
