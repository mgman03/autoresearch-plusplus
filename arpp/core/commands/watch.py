"""`arpp watch`: follow the team live, one line per thing that happens.

For the human, on the lead's machine or on a connected one alike (it reads the ledger through
the server, which wakes it the moment something is appended). It starts with who is doing
what, then prints every start, check, handoff, review, acceptance and message as it happens:

    20:41:02  carol     ▶ started carol-lists (lists): unordered lists
    20:43:17  carol     ✓ carol-lists r1 passing (14/14 tests pass)
    20:43:20  carol     → handed carol-lists to lead: lists with tests
    20:44:05  lead      ★ ACCEPTED carol-lists by carol as v2
"""
import os
import sys
import time
import zlib

from ..ledger import BOOKKEEPING, events_since, require_init, size, wait_change
from ..progress import STAGES, stage
from ..state import CLOSED, lease_holder, open_backlog, replay, result_text
from ..util import parse_iso

PALETTE = [33, 35, 36, 32, 34, 91, 93, 95, 96, 92]


class Paint:
    def __init__(self, on):
        self.on = on

    def __call__(self, text, *codes):
        return f"\033[{';'.join(map(str, codes))}m{text}\033[0m" if self.on and codes else text

    def agent(self, name):
        return self(f"{name:<9}", PALETTE[zlib.crc32(name.split("/")[0].encode()) % len(PALETTE)], 1)


def whole(text, n=0):
    return " ".join(str(text or "").split())


def short(text, n=90):
    text = whole(text)
    return text if len(text) <= n else text[:n - 1] + "…"


def clip(text, n=90):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


def describe(ev, p, full=False):
    """(symbol, color, text) for one event, or None to leave it out. full: no shortening."""
    clip = whole if full else short
    k, x = ev["kind"], ev.get("exp", "")
    if k == "init":
        return "◆", 1, f"project started; {ev['version']} is the baseline"
    if k == "join":
        return "+", 2, f"joined as {ev['role']}"
    if k == "connected":
        return "⇄", 36, f"connected from {ev.get('host', 'another machine')}"
    if k == "stalled":
        return "⚠", 31, p(f"stopped: its runtime failed {ev.get('fails', '?')} sessions in a row; manual mode", 31, 1)
    if k == "resumed":
        return "↻", 32, "restarted after manual mode"
    if k == "succession":
        return "≡", 35, "succession order: " + " → ".join(ev.get("order") or []) if ev.get("order") else "succession order cleared"
        return None
    if k == "lease":
        return "♛", 33, p(f"{ev['holder']} is the lead", 33, 1) if ev.get("holder") else "the lead stepped down"
    if k == "prereg":
        plan = ev.get("plan") or {}
        what = plan.get("title") or plan.get("hypothesis") or ""
        return "▶", 1, f"started {p(x, 1)} ({plan.get('area', '?')}): {clip(what, 70)}"
    if k == "eval_start":
        return "…", 2, f"checking {x} " + ("on the held-out cases" if ev.get("holdout") else f"r{ev.get('rev', '?')}")
    if k == "eval_done":
        good = ev.get("class") == "good"
        res = result_text(ev)
        queue = f" (merged onto {ev['base']} by the merge queue)" if ev.get("refreshed_from") else ""
        hold = " holdout" if ev.get("holdout") else ""
        return ("✓" if good else "✗"), (32 if good else 31), \
            f"{x} r{ev.get('rev', '?')}{hold} {p(ev.get('verdict', ''), 32 if good else 31, 1)}" + (f" ({res})" if res else "") + queue
    if k == "handoff":
        return "→", 34, f"handed {p(x, 1)} to {ev['to']}: {clip(ev.get('text'), 70)}"
    if k == "review":
        ok = ev.get("verdict") == "approve"
        return ("✔" if ok else "✎"), (32 if ok else 33), \
            f"{'approved' if ok else 'asked for changes to'} {p(x, 1)}: {clip(ev.get('text'), 70)}"
    if k == "accept":
        extra = (f" (reviewed by the lead: {clip(ev['lead_review'], 50)})" if ev.get("lead_review") else
                 f" (override: {clip(ev['override'], 40)})" if ev.get("override") else "")
        return "★", 33, p(f"ACCEPTED {x} by {ev.get('author', '?')} as {ev['version']}", 33, 1) + extra
    if k == "reject":
        sup = f" (superseded by {ev['superseded_by']})" if ev.get("superseded_by") else ""
        return "✗", 31, f"closed {x}: {clip(ev.get('reason'), 70)}{sup}"
    if k == "rollback":
        return "↺", 31, p(f"ROLLED BACK to {ev['version']}: {clip(ev.get('reason'), 60)}", 31, 1)
    if k == "msg":
        to = "note" if ev.get("note") else f"to {ev.get('to') or 'all'}"
        return "✉", 2, f"{to}: {clip(ev.get('text'), 80)}"
    if k == "idea":
        if ev.get("backlog"):
            extra = "".join(f", {x}" for x in (ev.get("size") if ev.get("size") not in (None, "normal") else None,
                                                 f"for {ev['for']}" if ev.get("for") else None) if x)
            return "☐", 2, f"task #{ev['n']} ({ev.get('area', '?')}{extra}): {clip(ev.get('text'), 70)}"
        return "•", 2, f"idea #{ev['n']} ({ev.get('area', '?')}): {clip(ev.get('text'), 70)}"
    if k == "idea_drop":
        return "☑", 2, f"task/idea #{ev.get('n')} closed" + (f": {clip(ev.get('reason'), 60)}" if ev.get("reason") else "")
    if k == "rebase":
        if ev.get("reset"):
            return "⟳", 2, f"fresh workspace from {ev['version']}"
        return "⟳", 2, f"brought {x or 'workspace'} from {ev.get('from_version')} to {ev['version']}"
    if k in ("spawn", "retire", "assign"):
        return "·", 2, f"{k} {ev.get('target') or ev.get('name') or ''}".strip()
    if k in BOOKKEEPING:
        return None
    return "·", 2, k


def line(ev, p):
    d = describe(ev, p)
    if not d:
        return None
    sym, color, text = d
    try:
        when = parse_iso(ev["ts"]).astimezone().strftime("%H:%M:%S")
    except (KeyError, ValueError):
        when = "--:--:--"
    return f"{p(when, 2)}  {p.agent(ev['agent'])} {p(sym, color, 1)} {text}"


def progress(cfg, s):
    n = dict.fromkeys(STAGES, 0)
    for e in s["experiments"].values():
        n[stage(cfg, s, e)] += 1
    backlog = len(open_backlog(s))
    return " · ".join(f"{n[k]} {k}" for k in ("accepted", "approved", "passed", "in progress")
                      if n[k] or k in ("accepted", "in progress")) + (f" · {backlog} on the backlog" if backlog else "")


def header(cfg, s, evs, p):
    lead = lease_holder(s, cfg) or "?"
    where = {e["agent"]: e.get("host") for e in evs if e["kind"] == "connected"}
    out = [p("arpp watch", 1) + p(f"  ·  {clip(cfg['goal']['statement'].strip(), 70)}", 2),
           f"version {p(s['accepted'] or '-', 33, 1)}  ·  lead {lead}  ·  {progress(cfg, s)}"]
    for name, a in sorted(s["agents"].items()):
        if a["retired"]:
            continue
        doing = [e for e in s["experiments"].values() if e["agent"] == name and e["status"] not in CLOSED]
        now = ", ".join(f"{e['id']} ({e['status']})" for e in doing) or "idle"
        at = p(f"  on {where[name]}", 36) if where.get(name) else ""
        out.append(f"  {p.agent(name)} {p(a['role'], 2):<10} {now}{at}")
    return out


def cmd_watch(args, cfg):
    require_init()
    p = Paint(not args.no_color and sys.stdout.isatty() and os.environ.get("NO_COLOR") is None)
    offset = size()                       # before reading: anything appended meanwhile is printed once below
    s = replay()
    evs = events_since(0)
    for row in header(cfg, s, evs, p):
        print(row)
    print(p("─" * 72, 2))
    late = {e.get("prev") for e in events_since(offset)}      # printed by the loop, in order
    before = [e for e in evs if e.get("prev") not in late]
    shown = [e for e in before if describe(e, p)][-args.last:] if args.last else []
    for e in shown:
        print(line(e, p))
    seen = {e.get("prev") for e in before}
    deadline = time.time() + args.minutes * 60 if args.minutes else None
    first = True
    while args.follow and (deadline is None or time.time() < deadline):
        if not first:
            wait_change(offset, 60 if deadline is None else max(1, min(60, deadline - time.time())))
        first = False
        new_offset = size()
        for e in events_since(offset):
            if e.get("prev") in seen:
                continue
            seen.add(e.get("prev"))
            text = line(e, p)
            if text:
                print(text, flush=True)
            if e["kind"] in ("accept", "rollback"):
                rule = f"── {e['version']} · {progress(cfg, replay())} "
                print(p(rule + "─" * max(0, 72 - len(rule)), 33), flush=True)
        offset = new_offset
    sys.stdout.flush()


def register(add):
    p = add("watch", cmd_watch, "follow the team live: one line per start, check, handoff, review and accept")
    p.add_argument("--last", type=int, default=15, help="earlier events to show first (default 15)")
    p.add_argument("--no-follow", dest="follow", action="store_false", help="print and exit")
    p.add_argument("--minutes", type=float, default=0, help="stop after this long (default: until Ctrl-C)")
    p.add_argument("--no-color", action="store_true")
