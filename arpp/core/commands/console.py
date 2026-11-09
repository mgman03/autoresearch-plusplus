"""Manual mode: a human plays the lead (`arpp lead`), and what happens when an agent keeps failing.

`arpp lead` is a small console for whoever holds the lease, human or not. It lists what is
waiting for the lead: handed-off work with its check and its reviews. It takes one-letter
commands (accept, reject, diff, file a task, message, wait) and runs the ordinary arpp
commands as the lead, so every gate still applies (an accept without the required review
needs `o`, an override, which is recorded).

When `launch --loop` sees an agent's runtime fail several sessions in a row (each under 20 s:
not logged in, a usage limit, a crash), it stops retrying blindly and runs `arpp stalled`.
That records it in the ledger (so `arpp watch` shows it on every machine), says how to fix
and restart the agent, and, for the lead, opens this console so the work doesn't stop. With
nobody there, it tries the agent again after --idle seconds.
"""
import select
import sys
import time

from ..ledger import append, locked, require_init, size, wait_change
from ..permissions import require_agent, review_state
from ..state import last_eval, lease_holder, open_backlog, replay, result_text
from ..util import Fail

HELP = ("a N accept · o N accept with override · r N reject · d N diff · t task · p message · "
        "w wait for news · s status · restart · q quit")


def ask(prompt, idle):
    """input() that gives up after `idle` seconds without an answer (None)."""
    print(prompt, end="", flush=True)
    if idle:
        ready, _, _ = select.select([sys.stdin], [], [], idle)
        if not ready:
            print()
            return None
    text = sys.stdin.readline()
    return None if text == "" else text.strip()


def run(*argv):
    """An ordinary arpp command, in this process, as the caller."""
    import os
    from ...cli import main
    os.environ["ARPP_CONSOLE"] = "1"      # the board shows what's waiting; no notices after each command
    try:
        return main(list(argv))
    except SystemExit as e:               # argparse refusing an argument: report it, keep the console
        return e.code


def waiting(cfg, s, lead):
    """Handed-off work for the lead, oldest first: (exp, approvals, objections)."""
    out = []
    for e in sorted((e for e in s["experiments"].values() if e["status"] == "handed-off"
                     and e["handoffs"] and e["handoffs"][-1]["to"] == lead), key=lambda e: e["active"]):
        ok, no = review_state(cfg, s, e, last_eval(e)["rev"])
        out.append((e, ok, no))
    return out


def board(cfg, s, lead):
    from ..changes import change_summary
    from ..workspace import candidate_dir, tree_diff, version_dir
    items = waiting(cfg, s, lead)
    need = cfg["review"]["min_approvals"] if cfg["review"]["required"] else 0
    print(f"\n── arpp lead · you are {lead} · version {s['accepted']} · {len(items)} waiting for you · "
          f"{len(open_backlog(s))} on the backlog " + "─" * 10)
    if not items:
        print("   nothing to decide right now (w waits for news)")
    for n, (e, ok, no) in enumerate(items, 1):
        last = last_eval(e)
        gate = ("changes requested by " + ", ".join(no) if no else
                f"approved by {', '.join(ok)}" if ok else
                f"needs a review ({len(ok)}/{need})" if need else "no review needed")
        print(f"[{n}] {e['id']} by {e['agent']} · {last['verdict']} {result_text(last)} · {gate}")
        print(f"     handoff: {' '.join(e['handoffs'][-1].get('text', '').split())[:110]}")
        try:
            base, cand = version_dir(last["base"]), candidate_dir(last["candidate"])
            for row in change_summary(base, cand, tree_diff(base, cand))[:3]:
                print(f"     {row}")
        except Exception:                 # a summary is a convenience; never break the console for it
            pass
    print(HELP)
    return items


def cmd_lead(args, cfg):
    """The lead's console, for a human (or anyone holding the lease)."""
    me = require_agent(args)
    require_init()
    s = replay()
    if lease_holder(s, cfg) != me:
        raise Fail(f"{me} doesn't hold the lease ({lease_holder(s, cfg)} does); `arpp lease take` first")
    while True:
        s = replay()
        items = board(cfg, s, me)
        line = ask("lead> ", args.idle)
        if line is None:
            print("no answer: leaving the console" + (" to try the agent again" if args.idle else ""))
            return
        cmd, _, rest = line.partition(" ")
        pick = None
        if rest.strip().isdigit() and 1 <= int(rest) <= len(items):
            pick = items[int(rest) - 1][0]["id"]
        if cmd in ("q", "quit", "exit"):
            return
        if cmd == "restart":
            print("restarting the agent")
            return
        if cmd in ("a", "o", "r", "d") and not pick:
            print(f"which one? e.g. `{cmd} 1`")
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
            run("--as", me, "show", pick, "--diff")
        elif cmd == "t":
            title = ask("task (one line): ", 0)
            area = ask("area: ", 0)
            if title and area:
                if cfg["project"]["kind"] == "tasks":
                    run("--as", me, "task", title, "--area", area)
                else:
                    run("--as", me, "idea", title, "--area", area)
        elif cmd == "p":
            text = ask("message to everyone: ", 0)
            if text:
                run("--as", me, "post", text)
        elif cmd == "s":
            run("--as", me, "status")
        elif cmd == "w":
            print("waiting for news (Ctrl-C to stop) ...", flush=True)
            here = size()
            try:
                while size() == here:
                    wait_change(here, 60)
            except KeyboardInterrupt:
                pass
        elif cmd:
            print(f"unknown command {cmd!r}")


def cmd_stalled(args, cfg):
    """Called by the launch --loop wrapper after repeated quick failures: manual mode."""
    me = require_agent(args)
    require_init()
    with locked():
        append("stalled", me, fails=args.fails)
    lead = lease_holder(replay(), cfg) == me
    bar = "═" * 72
    print(f"\n{bar}\n  {me}: the runtime failed {args.fails} sessions in a row (each under 20 s). Manual mode.\n{bar}")
    print("  Its last output is above (Ctrl-b [ scrolls). Usual causes: not logged in (run the agent's CLI once\n"
          "  by hand), a usage limit (wait for it to reset), a wrong [runtimes] command in arpp.toml.")
    print(f"  Fix it, then {'type `restart` in the console below' if lead else 'press Enter'} and the agent is "
          f"started again here.")
    if args.idle:
        print(f"  With no answer in {args.idle // 60} min, it is tried again automatically.")
    if lead:
        print("  Meanwhile you are the lead: decide what's waiting below.\n")
        cmd_lead(args, cfg)
    else:
        ask("  Enter restarts it now ", args.idle)
    with locked():
        append("resumed", me)
    time.sleep(0.5)


def register(add):
    p = add("lead", cmd_lead, "play the lead yourself: what waits for a decision, and one-letter commands to make it")
    p.add_argument("--idle", type=int, default=0, help=argparse_hidden())
    p = add("stalled", cmd_stalled, "used by launch --loop when an agent keeps failing: manual mode")
    p.add_argument("--fails", type=int, default=3)
    p.add_argument("--idle", type=int, default=1800, help="seconds without an answer before trying again")


def argparse_hidden():
    import argparse
    return argparse.SUPPRESS
