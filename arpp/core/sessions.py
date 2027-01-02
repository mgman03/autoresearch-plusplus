"""`arpp sessions` (or just `arpp`): every arpp project on this machine, to resume or start.

Projects are remembered in ~/.arpp/projects.json (ARPP_HOME moves it) when they are created
(`init`), connected (`connect`) or used by a human command. The list shows, for each, whether
its agents run (its tmux session), whether its server answers, and where the work stands, read
from its ledger (or, for a connected copy, which server it belongs to and whether that answers).
Picking one opens its console; other keys start (or resume) its agents, stop them, attach to
their tmux session or follow its feed. Projects whose directory is gone are dropped.
"""
import datetime as dt
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

from .util import Fail
from .paths import CONFIG_NAMES, HOME, TOOL, server_sock_for, tmux_session_for

REGISTRY = HOME / "projects.json"


def load():
    try:
        return json.loads(REGISTRY.read_text())
    except (OSError, ValueError):
        return {}


def save(reg):
    try:
        HOME.mkdir(parents=True, exist_ok=True)
        tmp = REGISTRY.with_suffix(".tmp")
        tmp.write_text(json.dumps(reg, indent=1))
        tmp.replace(REGISTRY)
    except OSError:
        pass                              # remembering projects is a convenience; never fail a command for it


def remember(root, **info):
    root = str(Path(root).resolve())
    reg = load()
    entry = reg.get(root, {})
    entry.update(info, used=dt.datetime.now().isoformat(timespec="seconds"))
    reg[root] = entry
    save(reg)


def is_project(root):
    return any((Path(root) / n).is_file() for n in CONFIG_NAMES) and (Path(root) / ".arpp").is_dir()


# ---------------------------------------------------------------- what each project is doing

def tmux_running(session):
    return subprocess.run(["tmux", "has-session", "-t", session], capture_output=True).returncode == 0


def server_answers(root):
    sock = server_sock_for(root)
    if not sock.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(0.5)
            s.connect(str(sock))
            s.sendall(b'{"op": "ping"}\n')
            return b'"ok": true' in s.recv(4096)
    except OSError:
        return False


def tcp_answers(address):
    from .link import dial
    host, _, port = address.rpartition(":")
    try:
        with dial(host.strip("[]"), int(port), timeout=0.5):
            return True
    except (OSError, ValueError):
        return False


def remote_overview(r):
    """The owner's overview() for a followed project (remote.json `r`), or None if it doesn't answer."""
    from .link import dial
    host, _, port = r.get("server", "").rpartition(":")
    try:
        with dial(host.strip("[]"), int(port), timeout=1.5) as sock:
            sock.settimeout(3)
            f = sock.makefile("rwb")
            for req in ({"op": "hello", "token": r.get("token", "")}, {"op": "overview"}):
                f.write(json.dumps(req).encode() + b"\n")
                f.flush()
                reply = json.loads(f.readline() or b"{}")
                if not reply.get("ok"):
                    return None
            return reply["result"]
    except (OSError, ValueError):
        return None


def ago(ts):
    try:
        t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
        secs = (dt.datetime.now(dt.timezone.utc) - t.astimezone(dt.timezone.utc)).total_seconds()
    except (ValueError, AttributeError):
        return "?"
    for unit, n in (("d", 86400), ("h", 3600), ("min", 60)):
        if secs >= n:
            return f"{int(secs // n)} {unit} ago"
    return "just now"


def summary(root):
    """A few facts from the project's ledger, read directly (no replay, no server needed)."""
    led = Path(root) / ".arpp" / "ledger.jsonl"
    goal, version, agents, open_, last = "", "v0", set(), set(), None
    handed, stalled = set(), set()
    try:
        for raw in led.open():
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            k = e.get("kind")
            if k == "init":
                goal = e.get("goal", "")
                agents.add(e["agent"])
            elif k == "join":
                agents.add(e["agent"])
            elif k == "retire":
                agents.discard(e.get("target"))
                stalled.discard(e.get("target"))
            elif k == "stalled":
                stalled.add(e["agent"])
            elif k == "resumed":
                stalled.discard(e["agent"])
            elif k == "prereg":
                open_.add(e.get("exp"))
            elif k == "handoff":
                handed.add(e.get("exp"))
            elif k in ("eval_done",) and e.get("exp") in handed and not e.get("refreshed_from"):
                handed.discard(e.get("exp"))          # changed again after the handoff: back in progress
            elif k in ("accept", "reject"):
                open_.discard(e.get("exp"))
                handed.discard(e.get("exp"))
                if k == "accept":
                    version = e.get("version", version)
            elif k == "rollback":
                version = e.get("version", version)
            if k not in ("read", "eval_start", "lease") and not (k == "msg" and e.get("to")):
                last = e
    except OSError:
        pass
    summary.handed = len(handed)
    summary.stalled = len(stalled & agents)
    return goal, version, len(agents), len(open_), last


def rows():
    """[(root, entry, description lines)] of the remembered projects that still exist, newest first."""
    reg = load()
    gone = [r for r in reg if not is_project(r)]
    for r in gone:
        del reg[r]
    if gone:
        save(reg)
    out = []
    for root, entry in sorted(reg.items(), key=lambda kv: kv[1].get("used", ""), reverse=True):
        remote_file = Path(root) / ".arpp" / "remote.json"
        session = entry.get("session") or tmux_session_for(root)
        agents_up = tmux_running(session)
        if remote_file.exists():
            r = json.loads(remote_file.read_text())
            up = tcp_answers(r.get("server", ""))
            state = f"connected as {r.get('agent', '?')} to {r.get('server')} ({'answers' if up else 'not answering'})"
            detail = ""
            entry["_info"] = {"connected": f"you are {r.get('agent', '?')} in a project led from {r.get('server')}",
                              "up": up}
            if str(r.get("agent", "")).startswith("@") and up:    # a person: show the owner's state, not ours
                ov = remote_overview(r) or {}
                agents_up = bool(ov.get("running"))
                entry["_info"].update(follow=True, stalled=ov.get("stalled", 0), waiting=ov.get("waiting", 0),
                                      running=len(ov.get("running", [])))
        else:
            goal, version, n_agents, n_open, last = summary(root)
            state = f"{version} · {n_agents} agents · {n_open} open · server {'up' if server_answers(root) else 'down'}"
            detail = (f"last: {last.get('agent')} {last.get('kind')} {last.get('exp') or ''}".rstrip()
                      + f", {ago(last.get('ts', ''))}") if last else ""
            entry.setdefault("goal", goal)
            said = ""
            if last:
                from .commands.watch import Paint, describe
                d = describe(last, Paint(False))
                said = f"{last.get('agent')} {d[2]}" if d else ""
            entry["_info"] = {"version": version, "agents": n_agents, "open": n_open, "waiting": summary.handed,
                              "stalled": summary.stalled,
                              "last": said, "ago": ago(last.get("ts", "")) if last else ""}
        out.append((root, session, agents_up, state, detail, entry))
    return out


# ---------------------------------------------------------------- acting on one

def arpp_cmd():
    exe = TOOL / "arpp.py"
    return [sys.executable, str(exe)] if exe.exists() else ["arpp"]


def arpp_in(root, *args):
    """Run arpp in another project (its paths are fixed at import, so in a new process)."""
    cmd = arpp_cmd()
    env = {k: v for k, v in os.environ.items() if k not in ("ARPP_AGENT", "ARPP_TOKEN", "ARPP_SERVER")}
    return subprocess.run([*cmd, *args], cwd=root, env={**env, "ARPP_ROOT": root}).returncode


def start(root):
    """Start (or resume: the ledger keeps everything) the project's agents with launch --loop."""
    return arpp_in(root, "launch", "--loop")


def stop(root, session):
    if tmux_running(session):
        subprocess.run(["tmux", "kill-session", "-t", session])
        print(f"stopped the agents (tmux session {session})")
    else:
        print("no agents running")
    if not (Path(root) / ".arpp" / "remote.json").exists() and server_answers(root):
        arpp_in(root, "serve", "--stop")


def attach(session):
    if not tmux_running(session):
        print(f"tmux session {session} isn't running; `s N` starts it")
        return
    subprocess.run(["tmux", "attach", "-t", session])


HELP = ("Enter N / c N: console · s N: start or resume agents · x N: stop them · a N: attach (tmux) · "
        "w N: watch · f N: forget · q: quit")


def cmd_sessions(args=None, cfg=None):
    interactive = sys.stdin.isatty() if args is None or not getattr(args, "list", False) else False
    if interactive and sys.stdout.isatty() and not os.environ.get("ARPP_PLAIN") and os.environ.get("TERM", "dumb") != "dumb":
        from . import tui
        return tui.picker()
    while True:
        items = rows()
        if not items:
            print("no arpp projects yet on this machine: `arpp new` starts one, `arpp connect CODE` joins one")
            return
        print(f"\narpp projects on this machine ({len(items)})")
        for n, (root, session, up, state, detail, entry) in enumerate(items, 1):
            mark = "●" if up else "○"
            print(f" [{n}] {mark} {Path(root).name:<22} {state}")
            print(f"       {root}" + (f"  ·  {detail}" if detail else ""))
            if entry.get("goal"):
                print(f"       {' '.join(entry['goal'].split())[:90]}")
        print("● agents running  ○ not running")
        if not interactive:
            return
        print(HELP)
        try:
            answer = input("sessions> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        cmd, _, rest = answer.partition(" ")
        if cmd.isdigit():
            cmd, rest = "c", cmd
        if cmd in ("q", "quit", "exit"):
            return
        if not rest.strip().isdigit() or not 1 <= int(rest) <= len(items):
            print(f"which one? e.g. `{cmd or 'c'} 1`" if cmd else HELP)
            continue
        root, session, up, *_ = items[int(rest) - 1]
        try:
            if cmd == "c":
                arpp_in(root, "console")
            elif cmd == "s":
                start(root)
            elif cmd == "x":
                stop(root, session)
            elif cmd == "a":
                attach(session)
            elif cmd == "w":
                try:
                    arpp_in(root, "watch")
                except KeyboardInterrupt:
                    pass
            elif cmd == "f":
                reg = load()
                reg.pop(root, None)
                save(reg)
                print(f"forgot {root} (its files are untouched)")
            else:
                print(HELP)
        except KeyboardInterrupt:
            print()
        except Exception as e:            # like the console: report, never end the picker
            print(f"arpp sessions: {type(e).__name__}: {e}")


def new_project():
    """From the picker: the guided setup, then back."""
    from .wizard import new_project as wizard
    try:
        wizard([])
    except Fail as e:
        print(f"arpp: {e}")
    except (KeyboardInterrupt, EOFError):
        print("\ncancelled")
    input("Enter returns to the list ")


def join_project(line, folder=None):
    from .wizard import join_project as join
    join(line, folder)


def register(add):
    p = add("setup", None, "let an agent set up a new project with you (the skill arpp-setup)")
    p.add_argument("args", nargs="*", help="DIR, --with claude|codex, --skills (see `arpp setup -h`)")
    p = add("new", None, "set up a new project as its lead: a few questions, then init and what to do next")
    p.add_argument("args", nargs="*", help="DIR and --kind/--goal/--target/--check/... (see `arpp new -h`)")
    p = add("sessions", lambda a, c: cmd_sessions(a, c),
            "every arpp project on this machine: open its console, start/resume, stop, attach, watch")
    p.add_argument("--list", action="store_true", help="just print the list")

