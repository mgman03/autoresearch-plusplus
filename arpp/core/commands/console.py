"""The human's console (`arpp console`, or `arpp lead`), who leads next, and manual mode.

`arpp console` is one place to run the team from, on the lead's machine or a connected one:
who is who (role, lead, where, stalled), what waits for the lead, the
latest events, and short commands: follow the live feed, decide handed-off work, take over as
the lead or hand it to an agent, restart an agent's tmux
window, post, file a task, or run any arpp command. Decisions run the ordinary commands as the
identity you act as, so every gate still applies. The console is not an agent: nothing that
goes wrong in a command (or the server going away) ends it; it says what happened and goes on.

Who leads next: when the lead stops (its runtime keeps failing, `arpp stalled`; or it has done
nothing for [workflow] lease_ttl_minutes), the agent with the best-scoring model that runs takes
over (state.default_order). Agents that run nothing never do. `arpp handover NAME` makes an agent
the lead by hand. Every change of lead and every stall is noted in the ledger.

Manual mode: when `launch --loop` sees an agent fail several sessions in a row (each under
20 s: not logged in, a usage limit, a crash), it runs `arpp stalled`: recorded in the ledger
and broadcast (watch shows it everywhere), the lead passes to its successor if there is one,
the window says how to fix and restart the agent, and opens the console (acting as the lead
if nobody took over). With nobody there, it tries the agent again after --idle seconds.
"""
import os
import select
import shlex
import subprocess
import sys
import time
import traceback

from ..ledger import append, events_since, locked, require_init, size, wait_change
from ..permissions import review_state
from ..state import last_eval, lease_holder, open_backlog, replay, result_text, successor
from ..util import Fail
from .watch import Paint, line

HELP = """commands:
  a N · o N · r N · d N   accept · accept with override · reject · diff of waiting item N
  w                       follow the live feed (Enter returns)
  take [NAME]             make NAME (default: you) the lead     as NAME   act as NAME
  restart NAME            restart an agent's tmux window         t · p     file a task · post to all
  start [NAME]            start/resume the agents (launch --loop) stop      stop them (their tmux session)
  attach                  the agents' tmux session               arpp sessions: every project here
  s · show X · help       status · show anything · this list     ! CMD     any arpp command
  q                       quit"""


def ask(prompt, idle):
    """input() that gives up after `idle` seconds without an answer (None). Ctrl-C gives ''."""
    print(prompt, end="", flush=True)
    try:
        if idle:
            ready, _, _ = select.select([sys.stdin], [], [], idle)
            if not ready:
                print()
                return None
        text = sys.stdin.readline()
    except KeyboardInterrupt:
        print()
        return ""
    return None if text == "" else text.strip()


def run(*argv):
    """An ordinary arpp command, in this process. Whatever it does, the console goes on."""
    from ...cli import main
    os.environ["ARPP_CONSOLE"] = "1"      # the console shows what's waiting; no notices after each command
    try:
        return main(list(argv))
    except SystemExit as e:               # argparse refusing an argument
        return e.code
    except KeyboardInterrupt:
        print("(interrupted)")
        return 1


def broadcast(by, text):
    """A note about the team for the ledger and the feed. Not sent to the agents: each would start a session for it."""
    append("msg", by, note=True, text=text)


def as_human(kind, **data):
    """Something only the human decides, recorded as 'human'."""
    with locked():
        append(kind, "human", **data)


# ---------------------------------------------------------------- the lead (also plain commands)

def cmd_handover(args, cfg):
    from .lead import transfer_lead
    require_init()
    with locked():
        transfer_lead(replay(), cfg, "human", args.name, "set by the human")
    print(f"{args.name} is the lead")


# ---------------------------------------------------------------- the console

def waiting(cfg, s, lead):
    """Handed-off work for the lead, oldest first: (exp, approvals, objections)."""
    out = []
    for e in sorted((e for e in s["experiments"].values() if e["status"] == "handed-off"
                     and e["handoffs"] and e["handoffs"][-1]["to"] == lead), key=lambda e: e["active"]):
        ok, no = review_state(cfg, s, e, last_eval(e)["rev"])
        out.append((e, ok, no))
    return out


def team(cfg, s, evs, p, me):
    holder = lease_holder(s, cfg)
    where = {e["agent"]: e.get("host") for e in evs if e["kind"] == "connected"}
    rows = []
    for name, a in sorted(s["agents"].items()):
        if a["retired"]:
            continue
        doing = [e["id"] for e in s["experiments"].values() if e["agent"] == name and e["status"] not in
                 ("accepted", "rejected", "superseded")]
        tags = []
        if name == holder:
            tags.append(p("LEAD", 33, 1))
        if name in s["stalled"]:
            tags.append(p("STALLED", 31, 1))
        if where.get(name):
            tags.append(p(f"on {where[name]}", 36))
        you = p(" ← you", 2) if name == me else ""
        rows.append(f"  {p.agent(name)} {a['role']:<10} {', '.join(doing) or 'idle':<34} {' · '.join(tags)}{you}")
    return rows


def board(cfg, s, me, p):
    from ..changes import change_summary
    from ..workspace import candidate_dir, tree_diff, version_dir
    holder = lease_holder(s, cfg)
    evs = events_since(0)
    print(f"\n{p('arpp console', 1)}  ·  version {p(s['accepted'], 33, 1)}  ·  lead {holder or p('nobody', 31, 1)}  ·  "
          f"you act as {me or p('nobody yet (as NAME)', 31)}  ·  {len(open_backlog(s))} on the backlog")
    for row in team(cfg, s, evs, p, me):
        print(row)
    items = waiting(cfg, s, holder) if holder else []
    need = cfg["review"]["min_approvals"] if cfg["review"]["required"] else 0
    print(p(f"── {len(items)} waiting for the lead " + "─" * 50, 2))
    for n, (e, ok, no) in enumerate(items, 1):
        last = last_eval(e)
        gate = ("changes requested by " + ", ".join(no) if no else f"approved by {', '.join(ok)}" if ok
                else f"needs a review (0/{need})" if need else "no review needed")
        print(f"[{n}] {e['id']} by {e['agent']} · {last['verdict']} {result_text(last)} · {gate}")
        print(f"     handoff: {' '.join(e['handoffs'][-1].get('text', '').split())[:110]}")
        try:
            base, cand = version_dir(last["base"]), candidate_dir(last["candidate"])
            for row in change_summary(base, cand, tree_diff(base, cand))[:2]:
                print(f"     {row}")
        except Exception:                 # a summary is a convenience; never break the console for it
            pass
    recent = [x for x in (line(e, p) for e in evs[-12:]) if x][-4:]
    if recent:
        print(p("── latest " + "─" * 62, 2))
        for r in recent:
            print(r)
    print(p("a N accept · r N reject · d N diff · w live feed · take · start · stop · restart · "
            "! cmd · help · q", 2))
    return items


def follow(p):
    """The live feed until Enter (or Ctrl-C)."""
    print(p("following the team (Enter returns) ...", 2), flush=True)
    offset = size()
    try:
        while True:
            ready, _, _ = select.select([sys.stdin], [], [], 0)
            if ready:
                sys.stdin.readline()
                return
            here = size()
            if here == offset:
                wait_change(offset, 1)
                continue
            for e in events_since(offset):
                text = line(e, p)
                if text:
                    print(text, flush=True)
            offset = here
    except KeyboardInterrupt:
        print()


def restart_window(name):
    """End this project's window of the agent and start it anew, with its settings as they are now."""
    from ..config import load_config
    from ..onboarding import tmux_close, tmux_window, tmux_windows
    from ..paths import ROOT, tmux_session_for
    from ..remote import arpp_command, connected
    session, window = tmux_session_for(ROOT), name.replace("/", "--")
    if window not in tmux_windows(session):
        print(f"no tmux window '{name}' of this project on this machine; start it with `arpp launch --only {name} --loop` "
              f"(or `arpp connect` on its machine)")
    elif connected() or name not in [a["name"] for a in load_config()["agents"]]:   # its command isn't made here
        subprocess.run(["tmux", "respawn-window", "-k", "-t", tmux_window(session, window)], check=False)
        print(f"restarted {name}")
    else:
        tmux_close(session, window)
        p = subprocess.run([*arpp_command(), "launch", "--loop", "--only", name], capture_output=True, text=True)
        print(f"restarted {name}" if not p.returncode else p.stderr.strip() or f"couldn't start {name}")


def stop_agents():
    from ..paths import ROOT, tmux_session_for
    session = tmux_session_for(ROOT)
    here = subprocess.run(["tmux", "display-message", "-p", "#S"], capture_output=True, text=True).stdout.strip() \
        if os.environ.get("TMUX") else ""
    if here == session:
        print(f"this console runs inside {session}; stop it from another terminal (`arpp sessions`, x N)")
    elif subprocess.run(["tmux", "has-session", "-t", f"={session}"], capture_output=True).returncode:
        print("no agents running here")
    else:
        subprocess.run(["tmux", "kill-session", "-t", f"={session}"])
        print(f"stopped the agents (tmux session {session}); `start` resumes them, their work is in the ledger")


def take(cfg, target):
    from .lead import transfer_lead
    with locked():
        transfer_lead(replay(), cfg, "human", target, "taken over by the human")
    print(f"{target} is the lead")


def step(cfg, s, me, items, answer, p, back_to_agent):
    """One console command. Returns ('quit'|None, who you act as now)."""
    cmd, _, rest = answer.partition(" ")
    rest = rest.strip()
    pick = items[int(rest) - 1][0]["id"] if rest.isdigit() and 1 <= int(rest) <= len(items) else None
    holder = lease_holder(s, cfg)
    if cmd in ("q", "quit", "exit"):
        return "quit", me
    if cmd == "restart" and not rest:
        if back_to_agent:
            print("restarting the agent")
            return "quit", me
        print("which agent? `restart NAME`")
    elif cmd == "help":
        print(HELP)
    elif cmd in ("a", "o", "r", "d") and not pick:
        print(f"which one? e.g. `{cmd} 1`")
    elif cmd in ("a", "o", "r") and me != holder:
        print(f"only the lead decides; you act as {me or 'nobody'}. `take` makes you the lead "
              f"(or `as {holder}` to act as the lead)")
    elif cmd == "a":
        run("--as", me, "accept", pick)
    elif cmd == "o":
        why = ask("why accept without the gates? ", 0)
        if why:
            run("--as", me, "accept", pick, "--override", why)
    elif cmd == "r":
        why = ask("why reject? ", 0)
        lesson = ask("lesson for others (one line): ", 0)
        if why:
            run("--as", me, "reject", pick, why, *(["--lesson", lesson] if lesson else []))
    elif cmd == "d":
        run("--as", me or holder, "show", pick, "--diff")
    elif cmd == "w":
        follow(p)
    elif cmd == "as":
        if rest in s["agents"]:
            me = rest
        else:
            print(f"unknown agent {rest!r}")
    elif cmd == "take":
        target = rest or me
        if not target:
            print("take NAME: who should be the lead?")
        else:
            take(cfg, target)
            me = target
    elif cmd == "restart":
        restart_window(rest)
    elif cmd == "start":
        run("launch", "--loop", *(["--only", *rest.split()] if rest else []))
    elif cmd == "stop":
        stop_agents()
    elif cmd == "attach":
        from ..paths import ROOT, tmux_session_for
        session = tmux_session_for(ROOT)
        if os.environ.get("TMUX"):
            subprocess.run(["tmux", "switch-client", "-t", session])
        else:
            subprocess.run(["tmux", "attach", "-t", session])
    elif cmd == "t":
        title = ask("task (one line): ", 0)
        area = ask("area: ", 0)
        if title and area:
            run("--as", me or holder, "task" if cfg["project"]["kind"] == "tasks" else "idea", title, "--area", area)
    elif cmd == "p":
        text = ask("message to everyone: ", 0)
        if text:
            run("--as", me or holder, "post", text)
    elif cmd == "s":
        run("--as", me or holder, "status")
    elif cmd == "show":
        run("--as", me or holder, "show", *rest.split())
    elif cmd.startswith("!"):
        argv = shlex.split(answer[1:])
        run(*(["--as", me] if me and "--as" not in argv else []), *argv)
    elif cmd:
        print(f"unknown command {cmd!r} (help lists them)")
    return None, me


def console(cfg, me, idle=0, back_to_agent=False):
    """The loop. Nothing in it may end it but `q` (or no answer when --idle is set)."""
    p = Paint(sys.stdout.isatty() and os.environ.get("NO_COLOR") is None)
    trouble = 0
    while True:
        try:
            s = replay()
            items = board(cfg, s, me, p)
            trouble = 0
        except KeyboardInterrupt:
            print()
            continue
        except Exception as e:            # e.g. the server went away: say so, wait, try again
            trouble += 1
            print(f"arpp console: can't read the ledger right now ({type(e).__name__}: {e}); "
                  f"retrying in {min(30, 2 * trouble)} s (Ctrl-C twice quits)", flush=True)
            try:
                time.sleep(min(30, 2 * trouble))
            except KeyboardInterrupt:
                return
            from .. import ledger
            ledger._client[:] = []        # reconnect next time
            continue
        answer = ask(f"{me or 'console'}> ", idle)
        if answer is None:
            print("no answer: leaving the console" + (" to try the agent again" if back_to_agent else ""))
            return
        try:
            done, me = step(cfg, s, me, items, answer, p, back_to_agent)
            if done:
                return
        except KeyboardInterrupt:
            print("(interrupted)")
        except Fail as e:
            print(f"arpp: {e}")
        except Exception:                 # a bug in a command must not end the console: show it, go on
            print("arpp console: that command failed unexpectedly:")
            traceback.print_exc(limit=3, file=sys.stdout)


def full_screen():
    return sys.stdin.isatty() and sys.stdout.isatty() and not os.environ.get("ARPP_PLAIN") \
        and os.environ.get("TERM", "dumb") != "dumb"


def open_console(cfg, me):
    if full_screen():
        from .. import tui
        tui.console(cfg, me)
    else:
        console(cfg, me)


def cmd_console(args, cfg):
    require_init()
    s = replay()
    me = getattr(args, "agent", None) or os.environ.get("ARPP_AGENT") or lease_holder(s, cfg)
    open_console(cfg, me)


def cmd_lead(args, cfg):
    """The console, acting as the lead (who must hold the lease)."""
    require_init()
    s = replay()
    me = getattr(args, "agent", None) or lease_holder(s, cfg)
    if lease_holder(s, cfg) != me:
        raise Fail(f"{me} doesn't hold the lease ({lease_holder(s, cfg) or 'nobody'} does); "
                   f"`arpp handover {me}` or `take` in `arpp console`")
    open_console(cfg, me)


def cmd_worked(args, cfg):
    """After a very short session: did the agent ask for work or use the ledger in it (exit 0), or did its runtime just fail (exit 1)?
    A lead with nothing to hand out is done in seconds; that is no crash."""
    from ..paths import STATE
    from ..permissions import require_agent
    from ..util import parse_iso, slug
    me = require_agent(args)
    require_init()
    asked = STATE / f"asked-{slug(me)}"
    if asked.exists() and asked.stat().st_mtime >= args.since:
        sys.exit(0)
    sys.exit(0 if any(e.get("agent") == me and e["kind"] not in ("lease", "stalled") and parse_iso(e["ts"]).timestamp() >= args.since
                      for e in events_since(0)) else 1)


def cmd_stalled(args, cfg):
    """Called by the launch --loop wrapper after repeated quick failures: manual mode."""
    from ..permissions import require_agent
    from .lead import transfer_lead
    me = require_agent(args)
    require_init()
    passed = None
    with locked():
        append("stalled", me, fails=args.fails)
        s = replay()
        was_lead = lease_holder(s, cfg) == me
        if was_lead:
            passed = successor(s, cfg, {me})
            if passed:
                transfer_lead(s, cfg, me, passed, f"{me}'s runtime keeps failing")
            else:
                broadcast(me, f"{me} (the lead) stopped: its runtime keeps failing. A human is deciding meanwhile; "
                              f"hand off to {me} as before")
        else:
            broadcast(me, f"{me} stopped: its runtime keeps failing; its work waits until it is restarted")
    bar = "═" * 72
    print(f"\n{bar}\n  {me}: the runtime failed {args.fails} sessions in a row (each under 20 s). Manual mode.\n{bar}")
    print("  Its last output is above (Ctrl-b [ scrolls). Usual causes: not logged in (run the agent's CLI once\n"
          "  by hand), a usage limit (wait for it to reset), a wrong [runtimes] command in arpp.toml.")
    if passed:
        print(f"  {passed} (the best model still running) is the lead now (everyone was told).")
    print(f"  Fix it, then {'type `restart` in the console below' if was_lead and not passed else 'press Enter'} "
          f"and the agent starts again here.")
    if args.idle:
        print(f"  With no answer in {args.idle // 60} min, it is tried again automatically.")
    if was_lead and not passed:
        print("  Meanwhile you are the lead (no other agent can take over): decide what's waiting below.\n")
        console(cfg, me, args.idle, back_to_agent=True)
    else:
        ask("  Enter restarts it now ", args.idle)
    with locked():
        append("resumed", me)
        broadcast(me, f"{me} is running again")
    time.sleep(0.5)


def register(add):
    add("console", cmd_console, "run the team: who is who, what waits, the live feed, take over, order, trust")
    add("lead", cmd_lead, "play the lead yourself: the console, acting as the lead")
    p = add("handover", cmd_handover, "make an agent the lead now (swaps roles if its role can't accept)")
    p.add_argument("name")
    p = add("worked", cmd_worked, "used by launch --loop: did a very short session use the ledger?")
    p.add_argument("--since", type=int, required=True)
    p = add("stalled", cmd_stalled, "used by launch --loop when an agent keeps failing: manual mode")
    p.add_argument("--fails", type=int, default=3)
    p.add_argument("--idle", type=int, default=1800, help="seconds without an answer before trying again")
