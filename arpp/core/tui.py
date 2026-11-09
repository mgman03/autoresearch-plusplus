"""Full-screen terminal interface: `arpp console` and the project picker (`arpp` / `arpp sessions`).

Standard library only (curses). Layout of the console:

    ┌ top bar: project · version · lead · progress · server · agents ──────────────────────┐
    │ TEAM (↑↓ select, Enter: details)          │ FEED (live)                             │
    │ WAITING FOR THE LEAD (Enter: diff, a/r)   │                                         │
    ├ hints for the focused pane ────────────────────────────────────────────────────────┤
    │ › input  (/ lists commands, Tab completes)                                          │
    └ status: the result of the last command ────────────────────────────────────────────┘

Nothing that goes wrong ends it: errors land in the status line. Commands run in-process with
their output captured; long output opens in a scrollable view. Used only on a real terminal;
otherwise the plain console (commands/console.py) runs.
"""
import contextlib
import curses
import io
import locale
import os
import subprocess
import time
import traceback
from pathlib import Path

COMMANDS = [
    ("accept N", "accept waiting item N"), ("override N", "accept N without the gates (asks why)"),
    ("reject N", "reject waiting item N (asks why and the lesson)"), ("diff N", "the change of item N"),
    ("take [NAME]", "make NAME (default: you) the lead"), ("as NAME", "act as NAME"),
    ("handover NAME", "make NAME the lead"), ("order A B C", "succession order for the lead"),
    ("trust NAME", "allow NAME to lead"), ("untrust NAME", "never let NAME lead"),
    ("start [NAME]", "start/resume the agents (launch --loop)"), ("stop", "stop the agents"),
    ("restart NAME", "restart an agent's tmux window"), ("attach", "the agents' tmux session"),
    ("add NAME [ROLE] [RUNTIME]", "add an agent to the team and start it"),
    ("task TEXT --area A", "file a task (research: an idea)"), ("post TEXT", "message every agent"),
    ("status", "the full status"), ("show X", "show anything (an id, area, version)"),
    ("! CMD", "any arpp command"), ("help", "this list"), ("quit", "leave (agents keep running)"),
]

# ANSI codes used by watch.describe → curses colour pairs
ANSI = {31: 1, 32: 2, 33: 3, 34: 4, 35: 5, 36: 6, 91: 1, 92: 2, 93: 3, 95: 5, 96: 6}
ACCENT, DIM_PAIR, BAR, SEL = 7, 8, 9, 10


def setup_colors():
    curses.start_color()
    with contextlib.suppress(curses.error):
        curses.use_default_colors()
    bg = -1
    for pair, col in ((1, curses.COLOR_RED), (2, curses.COLOR_GREEN), (3, curses.COLOR_YELLOW),
                      (4, curses.COLOR_BLUE), (5, curses.COLOR_MAGENTA), (6, curses.COLOR_CYAN)):
        curses.init_pair(pair, col, bg)
    orange = 208 if curses.COLORS >= 256 else curses.COLOR_YELLOW
    grey = 244 if curses.COLORS >= 256 else curses.COLOR_WHITE
    curses.init_pair(ACCENT, orange, bg)
    curses.init_pair(DIM_PAIR, grey, bg)
    curses.init_pair(BAR, curses.COLOR_BLACK, orange)
    curses.init_pair(SEL, curses.COLOR_BLACK, 250 if curses.COLORS >= 256 else curses.COLOR_WHITE)


def agent_pair(name):
    import zlib
    return [3, 5, 6, 2, 4, 1][zlib.crc32(name.split("/")[0].encode()) % 6]


class Screen:
    """Small drawing helpers that never raise on the screen's edges."""

    def __init__(self, scr):
        self.scr = scr
        with contextlib.suppress(curses.error):
            scr.idlok(False)              # plain redraws: line insert/delete tricks leave ghosts on some terminals
            scr.idcok(False)

    @property
    def size(self):
        return self.scr.getmaxyx()

    def put(self, y, x, text, attr=0, width=None):
        h, w = self.size
        if y < 0 or y >= h or x >= w:
            return x
        width = min(width if width is not None else w - x, w - x)
        if width <= 0:
            return x
        text = str(text).replace("\n", " ")[:width]
        with contextlib.suppress(curses.error):
            self.scr.addstr(y, x, text, attr)
        return x + len(text)

    def fill(self, y, attr, x=0, width=None):
        h, w = self.size
        width = w - x if width is None else width
        self.put(y, x, " " * max(0, width - (1 if y == h - 1 and x + width >= w else 0)), attr)

    def hline(self, y, x, width, title="", attr=0):
        self.put(y, x, "─" * width, curses.color_pair(DIM_PAIR))
        if title:
            self.put(y, x + 2, f" {title} ", attr or curses.A_BOLD)


# ---------------------------------------------------------------- data

class Data:
    """The project as the console shows it, reloaded when the ledger grows."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.offset = -1
        self.checked = 0
        self.s, self.evs = None, []
        self.server_up = self.agents_up = False
        self.error = None

    def refresh(self, force=False):
        from .ledger import events_since, size
        from .state import replay
        try:
            n = size()
            if force or n != self.offset:
                self.evs = events_since(0)
                self.s = replay(list(self.evs))
                self.offset = n
                self.error = None
                return True
        except Exception as e:            # server gone, file busy: show it, try again next tick
            self.error = f"{type(e).__name__}: {e}"
        return False

    def slow_refresh(self):
        """Things that are not in the ledger (tmux, server), every few seconds."""
        if time.time() - self.checked < 3:
            return
        self.checked = time.time()
        from . import server
        from .paths import ROOT, tmux_session_for
        try:
            self.server_up = server.running()
        except Exception:
            self.server_up = False
        self.agents_up = subprocess.run(["tmux", "has-session", "-t", tmux_session_for(ROOT)],
                                        capture_output=True).returncode == 0


def capture(fn, *args):
    """Run fn with stdout/stderr captured; returns (result, text)."""
    buf = io.StringIO()
    result = None
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            result = fn(*args)
        except SystemExit as e:
            result = e.code
        except Exception:
            traceback.print_exc(limit=3)
    return result, buf.getvalue()


def run_arpp(*argv):
    from ..cli import main
    os.environ["ARPP_CONSOLE"] = "1"
    return capture(main, list(argv))


ESCAPES = {"A": curses.KEY_UP, "B": curses.KEY_DOWN, "C": curses.KEY_RIGHT, "D": curses.KEY_LEFT,
           "Z": curses.KEY_BTAB, "H": curses.KEY_HOME, "F": curses.KEY_END}


def read_key(scr, after=400):
    """get_wch, also understanding arrow keys that arrive as raw escape sequences (ESC [ A, ESC O A),
    which some terminals and tmux send when curses doesn't recognise them."""
    k = scr.get_wch()
    if k != "\x1b":
        return k
    scr.timeout(0)
    try:
        nxt = scr.get_wch()
    except curses.error:
        return "\x1b"                    # a lone Esc
    finally:
        scr.timeout(after)
    if nxt not in ("[", "O"):
        return "\x1b"
    seq = ""
    scr.timeout(0)
    try:
        while True:
            c = scr.get_wch()
            seq += c if isinstance(c, str) else ""
            if not isinstance(c, str) or c.isalpha() or c == "~" or len(seq) > 6:
                break
    except curses.error:
        pass
    finally:
        scr.timeout(after)
    if seq in ("5~", "6~"):
        return curses.KEY_PPAGE if seq == "5~" else curses.KEY_NPAGE
    return ESCAPES.get(seq[-1:], "") if seq else "\x1b"


def ask_line(sc, scr, question):
    """A one-line answer in the input row (Esc cancels → None)."""
    text = ""
    scr.timeout(-1)
    try:
        while True:
            h, w = sc.size
            sc.fill(h - 2, 0)
            x = sc.put(h - 2, 0, "? ", curses.color_pair(ACCENT) | curses.A_BOLD)
            x = sc.put(h - 2, x, question + " ", curses.A_BOLD)
            x = sc.put(h - 2, x, text[-max(1, w - x - 1):])
            with contextlib.suppress(curses.error):
                curses.curs_set(1)
                scr.move(h - 2, min(x, w - 1))
            scr.refresh()
            k = read_key(scr, -1)
            if k == "\x1b":
                return None
            if k in ("\n", "\r", curses.KEY_ENTER):
                return text.strip()
            if k in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                text = text[:-1]
            elif isinstance(k, str) and k.isprintable():
                text += k
    finally:
        scr.timeout(400)


# ---------------------------------------------------------------- the console

class Console:
    def __init__(self, scr, cfg, me):
        self.sc = Screen(scr)
        self.scr = scr
        self.cfg = cfg
        self.me = me
        self.data = Data(cfg)
        self.focus = "team"                # team | waiting | feed
        self.sel = {"team": 0, "waiting": 0, "feed": 0}
        self.text = ""
        self.history, self.hpos = [], 0
        self.status = ("Type a command (/ lists them) · ↑↓ select · Tab switches pane · Enter opens · Ctrl-C quits", 0)

    # -- data views
    def team(self):
        s = self.data.s
        return [n for n, a in sorted(s["agents"].items()) if not a["retired"]] if s else []

    def waiting(self):
        from .commands.console import waiting
        from .state import lease_holder
        s = self.data.s
        holder = lease_holder(s, self.cfg) if s else None
        return waiting(self.cfg, s, holder) if holder else []

    # -- drawing
    def draw(self):
        from .commands.watch import describe, Paint
        from .paths import ROOT
        from .state import CLOSED, lease_holder, open_backlog
        sc, s = self.sc, self.data.s
        h, w = sc.size
        self.scr.erase()
        if h < 12 or w < 50:
            sc.put(0, 0, "make the terminal bigger (at least 50×12)")
            self.scr.refresh()
            return
        # top bar
        sc.fill(0, curses.color_pair(BAR))
        holder = lease_holder(s, self.cfg) if s else None
        done = sum(1 for e in s["experiments"].values() if e["status"] == "accepted") if s else 0
        doing = sum(1 for e in s["experiments"].values() if e["status"] not in CLOSED) if s else 0
        bar = (f" arpp · {ROOT.name} · {s['accepted'] if s else '?'} · lead {holder or 'NOBODY'} · {done} accepted · "
               f"{doing} in progress · {len(open_backlog(s)) if s else 0} backlog")
        x = sc.put(0, 0, bar, curses.color_pair(BAR) | curses.A_BOLD)
        right = f"server {'●' if self.data.server_up else '○'}  agents {'● running' if self.data.agents_up else '○ stopped'} "
        sc.put(0, max(x + 1, w - len(right)), right, curses.color_pair(BAR))
        if self.data.error:
            sc.put(1, 1, f"can't read the ledger: {self.data.error} (retrying)", curses.color_pair(1))
        top, bottom = 2, h - 4
        left_w = max(40, int(w * 0.46)) if w >= 100 else w
        # team
        team = self.team()
        y = top
        sc.hline(y - 1, 0, left_w, "TEAM", self.title_attr("team"))
        where = {e["agent"]: e.get("host") for e in self.data.evs if e["kind"] == "connected"}
        order = s["succession"] if s else []
        for i, name in enumerate(team):
            if y >= bottom - 3:
                break
            a = s["agents"][name]
            work = [e["id"] for e in s["experiments"].values() if e["agent"] == name and e["status"] not in CLOSED]
            selected = self.focus == "team" and i == self.sel["team"]
            base = curses.color_pair(SEL) if selected else 0
            if selected:
                sc.fill(y, base, 0, left_w)
            xx = sc.put(y, 1, f"{name:<10}", base | (0 if selected else curses.color_pair(agent_pair(name))) | curses.A_BOLD)
            xx = sc.put(y, xx, f"{a['role']:<10}", base | (0 if selected else curses.color_pair(DIM_PAIR)))
            tags = []
            if name == holder:
                tags.append(("♛ LEAD", 3))
            if name in s["stalled"]:
                tags.append(("⚠ stalled", 1))
            if name in s["untrusted"]:
                tags.append(("untrusted", 1))
            if name in order:
                tags.append((f"#{order.index(name) + 1} in line", 8))
            if where.get(name):
                tags.append((f"@{where[name]}", 6))
            xx = sc.put(y, xx, (", ".join(work) or "idle")[:max(8, left_w - xx - 22)] + "  ", base)
            for t, col in tags:
                xx = sc.put(y, xx, t + " ", base | (0 if selected else curses.color_pair(col)), left_w - xx)
            if name == self.me:
                sc.put(y, left_w - 6, "← you", base | curses.A_DIM)
            y += 1
        # waiting
        y += 1
        items = self.waiting()
        need = self.cfg["review"]["min_approvals"] if self.cfg["review"]["required"] else 0
        sc.hline(y, 0, left_w, f"WAITING FOR THE LEAD ({len(items)})", self.title_attr("waiting"))
        y += 1
        if not items:
            sc.put(y, 2, "nothing to decide", curses.color_pair(DIM_PAIR))
        from .state import last_eval, result_text
        for i, (e, ok, no) in enumerate(items):
            if y >= bottom - 1:
                break
            last = last_eval(e)
            gate, col = ((f"changes asked by {', '.join(no)}", 1) if no else (f"approved by {', '.join(ok)}", 2) if ok
                         else ("needs a review", 3) if need else ("no review needed", 8))
            selected = self.focus == "waiting" and i == self.sel["waiting"]
            base = curses.color_pair(SEL) if selected else 0
            if selected:
                sc.fill(y, base, 0, left_w)
                sc.fill(y + 1, base, 0, left_w)
            good = last.get("class") == "good"
            xx = sc.put(y, 1, f"[{i + 1}] ", base | curses.A_BOLD)
            xx = sc.put(y, xx, e["id"], base | curses.A_BOLD)
            sc.put(y, xx, f"  by {e['agent']}", base)
            xx = sc.put(y + 1, 5, f"{'✓' if good else '✗'} {last['verdict']} {result_text(last)}  ",
                        base | (0 if selected else curses.color_pair(2 if good else 1)))
            sc.put(y + 1, xx, gate, base | (0 if selected else curses.color_pair(col)), left_w - xx)
            y += 2
        # feed
        fx, fw = (left_w + 1, w - left_w - 1) if w >= 100 else (0, w)
        fy = top if w >= 100 else y + 1
        if w >= 100:
            for yy in range(top - 1, bottom):
                sc.put(yy, left_w, "│", curses.color_pair(DIM_PAIR))
        sc.hline(fy - 1, fx, fw, "FEED (live)", self.title_attr("feed"))
        p = Paint(False)
        rows = []
        for ev in self.data.evs:
            d = describe(ev, p)
            if d:
                rows.append((ev, d))
        space = bottom - fy
        start = max(0, len(rows) - space - self.sel["feed"])
        for i, (ev, (sym, color, text)) in enumerate(rows[start:start + space]):
            yy = fy + i
            from .util import parse_iso
            try:
                when = parse_iso(ev["ts"]).astimezone().strftime("%H:%M")
            except (KeyError, ValueError):
                when = "--:--"
            xx = sc.put(yy, fx + 1, when + " ", curses.color_pair(DIM_PAIR))
            xx = sc.put(yy, xx, f"{ev['agent'][:9]:<9} ", curses.color_pair(agent_pair(ev["agent"])) | curses.A_BOLD)
            pair = ANSI.get(color, 0)
            xx = sc.put(yy, xx, sym + " ", curses.color_pair(pair) | curses.A_BOLD if pair else curses.A_BOLD)
            attr = curses.color_pair(3) | curses.A_BOLD if ev["kind"] in ("accept",) else (
                curses.color_pair(DIM_PAIR) if color == 2 else 0)
            sc.put(yy, xx, text, attr, fx + fw - xx)
        # hints, input, status
        hints = {"team": "↑↓ agent · Enter details (take lead, trust, restart) · Tab next pane",
                 "waiting": "↑↓ item · Enter: details, diff, accept / reject · Tab next pane",
                 "feed": "↑↓ scroll · Tab next pane"}[self.focus]
        sc.hline(h - 3, 0, w)
        sc.put(h - 3, 2, f" {hints} ", curses.color_pair(DIM_PAIR))
        self.draw_input()
        msg, kind = self.status
        sc.put(h - 1, 1, msg, curses.color_pair({0: DIM_PAIR, 1: 1, 2: 2}.get(kind, DIM_PAIR)))
        self.draw_suggestions()
        self.scr.refresh()

    def title_attr(self, pane):
        return (curses.color_pair(ACCENT) | curses.A_BOLD) if self.focus == pane else curses.A_BOLD

    def draw_input(self):
        sc = self.sc
        h, w = sc.size
        sc.put(h - 2, 0, "›", curses.color_pair(ACCENT) | curses.A_BOLD)
        who = f"[{self.me or 'nobody'}] "
        x = sc.put(h - 2, 2, who, curses.color_pair(DIM_PAIR))
        shown = self.text[-(w - x - 2):]
        x = sc.put(h - 2, x, shown)
        if not self.text:
            sc.put(h - 2, x, "type a command, / for the list", curses.color_pair(DIM_PAIR))
        with contextlib.suppress(curses.error):
            self.scr.move(h - 2, min(x, w - 1))

    def suggestions(self):
        t = self.text.lstrip("/").lower()
        if not self.text or " " in self.text.strip() and not self.text.startswith("/"):
            return []
        word = t.split(" ")[0]
        return [(c, d) for c, d in COMMANDS if c.split(" ")[0].startswith(word)][:8] if self.text.startswith("/") or word else []

    def draw_suggestions(self):
        sug = self.suggestions() if self.text.startswith("/") or (self.text and " " not in self.text) else []
        if not sug:
            return
        sc = self.sc
        h, w = sc.size
        width = min(w - 4, 70)
        for i, (c, d) in enumerate(reversed(sug)):
            y = h - 4 - i
            sc.fill(y, curses.color_pair(SEL), 2, width)
            x = sc.put(y, 3, f"/{c:<26}", curses.color_pair(SEL) | curses.A_BOLD)
            sc.put(y, x, d, curses.color_pair(SEL), 2 + width - x)
        self.draw_input()

    # -- interaction
    def ask(self, question):
        return ask_line(self.sc, self.scr, question)

    def page(self, title, lines):
        """A scrollable full-screen view of text (colours diffs). q / Esc closes; returns the key that closed it."""
        self.scr.timeout(-1)              # wait for a key here; the live screen polls
        try:
            return self._page(title, lines)
        finally:
            self.scr.timeout(400)

    def _page(self, title, lines):
        sc = self.sc
        top = 0
        lines = [x for item in lines for x in str(item).split("\n")]
        while True:
            h, w = sc.size
            self.scr.erase()
            sc.fill(0, curses.color_pair(BAR))
            sc.put(0, 1, title, curses.color_pair(BAR) | curses.A_BOLD)
            body = h - 2
            for i, ln in enumerate(lines[top:top + body]):
                attr = 0
                if ln.startswith("+") and not ln.startswith("+++"):
                    attr = curses.color_pair(2)
                elif ln.startswith("-") and not ln.startswith("---"):
                    attr = curses.color_pair(1)
                elif ln.startswith("@@"):
                    attr = curses.color_pair(6)
                elif ln.startswith(("diff ", "+++", "---")):
                    attr = curses.A_BOLD
                elif ln.startswith("##") or ln.endswith(":") and len(ln) < 40:
                    attr = curses.color_pair(ACCENT) | curses.A_BOLD
                sc.put(1 + i, 1, ln, attr)
            keys = getattr(self, "_page_keys", "")
            sc.fill(h - 1, curses.color_pair(SEL))
            pos = f" {min(top + body, len(lines))}/{len(lines)} "
            sc.put(h - 1, 1, f"↑↓ PgUp PgDn scroll · {keys}q back", curses.color_pair(SEL))
            sc.put(h - 1, w - len(pos) - 1, pos, curses.color_pair(SEL))
            self.scr.refresh()
            k = read_key(self.scr, -1)
            if k in ("q", "\x1b", curses.KEY_LEFT):
                return "q"
            if k in (curses.KEY_DOWN, "j"):
                top = min(max(0, len(lines) - body), top + 1)
            elif k in (curses.KEY_UP, "k"):
                top = max(0, top - 1)
            elif k in (curses.KEY_NPAGE, " "):
                top = min(max(0, len(lines) - body), top + body)
            elif k == curses.KEY_PPAGE:
                top = max(0, top - body)
            elif isinstance(k, str) and k in keys:
                return k

    def show_output(self, title, text, ok=True):
        text = text.rstrip()
        lines = text.splitlines()
        if len(lines) <= 1:
            self.status = (text or "done", 2 if ok else 1)
        else:
            self._page_keys = ""
            self.page(title, lines)
            self.status = (lines[0][:200], 2 if ok else 1)

    def arpp(self, title, *argv, page=False):
        code, out = run_arpp(*argv)
        out = out.replace("\x1b", "")
        if page and out.count("\n") > 1:
            self._page_keys = ""
            self.page(title, out.splitlines())
            self.status = (title, 0)
        else:
            self.show_output(title, out, ok=not code)
        self.data.refresh(force=True)

    def item_detail(self, e):
        from .commands.next import change_block, plan_lines
        from .state import last_eval
        lines = [f"{e['id']} by {e['agent']}  ·  {e['status']}", ""]
        lines += [x.strip() for x in plan_lines(self.cfg, e)]
        if e["handoffs"]:
            lines += ["", "Handoff:", "  " + e["handoffs"][-1].get("text", "")]
        if e["reviews"]:
            lines += ["", "Reviews:"] + [f"  r{r['rev']} {r['agent']}: {r['verdict']}: {r['text']}" for r in e["reviews"]]
        try:
            lines += [""] + change_block(self.cfg, e, with_diff=True)
        except Exception as err:
            lines += ["", f"(no change to show: {err})"]
        self._page_keys = "a accept · o override · r reject · "
        k = self.page(f"{e['id']} · {last_eval(e)['verdict']}", lines)
        if k == "a":
            self.cmd(f"accept {e['id']}")
        elif k == "o":
            self.cmd(f"override {e['id']}")
        elif k == "r":
            self.cmd(f"reject {e['id']}")

    def agent_detail(self, name):
        from .commands.watch import Paint, line
        s = self.data.s
        a = s["agents"][name]
        p = Paint(False)
        mine = [x for x in (line(ev, p) for ev in self.data.evs if ev["agent"] == name) if x][-40:]
        lines = [f"{name}  ·  role {a['role']}  ·  workspace on {a['base']}"
                 + ("  ·  untrusted" if name in s["untrusted"] else "") + ("  ·  STALLED" if name in s["stalled"] else ""),
                 "", "Recent activity:"] + ["  " + x for x in reversed(mine)]
        self._page_keys = "L make lead · t trust/untrust · R restart window · "
        k = self.page(f"agent {name}", lines)
        if k == "L":
            self.cmd(f"take {name}")
        elif k == "t":
            self.cmd(f"{'trust' if name in s['untrusted'] else 'untrust'} {name}")
        elif k == "R":
            self.cmd(f"restart {name}")

    def pick(self, rest):
        items = self.waiting()
        rest = rest.strip()
        if rest.isdigit() and 1 <= int(rest) <= len(items):
            return items[int(rest) - 1][0]["id"]
        if any(e["id"] == rest for e, _, _ in items):
            return rest
        if not rest and items and self.focus == "waiting":
            return items[min(self.sel["waiting"], len(items) - 1)][0]["id"]
        self.status = ("which one? a number from the list, or select it and press Enter", 1)
        return None

    def cmd(self, text):
        from .state import lease_holder
        text = text.strip().lstrip("/")
        if not text:
            return
        self.history.append(text)
        self.hpos = len(self.history)
        c, _, rest = text.partition(" ")
        s = self.data.s
        holder = lease_holder(s, self.cfg) if s else None
        lead_only = {"accept", "a", "override", "o", "reject", "r"}
        if c in lead_only and self.me != holder:
            self.status = (f"only the lead decides; you act as {self.me or 'nobody'}: `take` makes you the lead, "
                           f"`as {holder}` acts as the lead", 1)
            return
        if c in ("quit", "q", "exit"):
            raise KeyboardInterrupt
        if c in ("help", "?"):
            self._page_keys = ""
            self.page("commands", [f"/{a:<28} {b}" for a, b in COMMANDS] + [
                "", "Keys: ↑↓ select · Tab next pane · Enter opens the selected item or agent · Esc clears the input",
                "      In a waiting item: a accept · o override · r reject.  In an agent: L lead · t trust · R restart"])
        elif c in ("accept", "a"):
            x = self.pick(rest)
            if x:
                self.arpp(f"accept {x}", "--as", self.me, "accept", x)
        elif c in ("override", "o"):
            x = self.pick(rest)
            why = x and self.ask(f"why accept {x} without the gates?")
            if why:
                self.arpp(f"accept {x}", "--as", self.me, "accept", x, "--override", why)
        elif c in ("reject", "r"):
            x = self.pick(rest)
            why = x and self.ask(f"why reject {x}?")
            lesson = why and self.ask("lesson for others (one line, Enter to skip):")
            if why:
                self.arpp(f"reject {x}", "--as", self.me, "reject", x, why, *(["--lesson", lesson] if lesson else []))
        elif c in ("diff", "d"):
            x = self.pick(rest)
            e = x and s["experiments"].get(x)
            if e:
                self.item_detail(e)
        elif c == "as":
            if rest in s["agents"]:
                self.me = rest
                self.status = (f"you act as {rest}", 2)
            else:
                self.status = (f"unknown agent {rest!r}", 1)
        elif c in ("take", "handover"):
            target = rest.strip() or self.me
            if not target:
                self.status = ("take NAME: who should be the lead?", 1)
                return
            self.arpp(f"handover {target}", "handover", target)
            if self.data.s and lease_holder(self.data.s, self.cfg) == target:
                self.me = target
        elif c == "order":
            self.arpp("succession", "succession", *rest.split())
        elif c in ("trust", "untrust"):
            self.arpp(c, c, rest.strip())
        elif c == "start":
            self.arpp("start", "launch", "--loop", *(["--only", *rest.split()] if rest.strip() else []))
            self.data.checked = 0
        elif c == "stop":
            from .commands.console import stop_agents
            _, out = capture(stop_agents)
            self.show_output("stop", out)
            self.data.checked = 0
        elif c == "restart":
            from .commands.console import restart_window
            _, out = capture(restart_window, rest.strip())
            self.show_output("restart", out)
        elif c == "attach":
            self.suspend(lambda: attach_tmux())
        elif c == "add":
            self.add_agent(rest.split())
        elif c in ("task", "t"):
            parts = rest.split(" --area ")
            title = parts[0].strip() or self.ask("task (one line):")
            area = (parts[1].strip() if len(parts) > 1 else None) or (title and self.ask("area:"))
            if title and area:
                kind = "task" if self.cfg["project"]["kind"] == "tasks" else "idea"
                self.arpp(kind, "--as", self.me or holder, kind, title, "--area", area)
        elif c in ("post", "p"):
            msg = rest.strip() or self.ask("message to every agent:")
            if msg:
                self.arpp("post", "--as", self.me or holder, "post", msg)
        elif c in ("status", "s"):
            self.arpp("status", "--as", self.me or holder, "status", "--full", page=True)
        elif c == "show":
            self.arpp(f"show {rest}", "--as", self.me or holder, "show", *rest.split(), page=True)
        elif c.startswith("!"):
            import shlex
            argv = shlex.split(text[1:])
            self.arpp(" ".join(argv), *(["--as", self.me] if self.me and "--as" not in argv else []), *argv, page=True)
        else:
            self.status = (f"unknown command {c!r}; / lists them", 1)

    def add_agent(self, words):
        from .paths import CONFIG
        if not words:
            self.status = ("add NAME [ROLE] [RUNTIME]", 1)
            return
        name = words[0]
        roles = list(self.cfg["roles"])
        role = words[1] if len(words) > 1 else next((r for r in ("developer", "researcher") if r in roles), roles[0])
        runtime = words[2] if len(words) > 2 else next((a.get("runtime") for a in self.cfg["agents"]), "claude-once")
        if role not in roles:
            self.status = (f"unknown role {role!r}; roles: {', '.join(roles)}", 1)
            return
        if runtime not in self.cfg["runtimes"]:
            self.status = (f"unknown runtime {runtime!r}; runtimes: {', '.join(self.cfg['runtimes'])}", 1)
            return
        if any(a["name"] == name for a in self.cfg["agents"]):
            self.status = (f"{name} is already in the roster", 1)
            return
        with open(CONFIG, "a") as f:
            f.write(f'\n[[agents]]\nname = "{name}"\nrole = "{role}"\nruntime = "{runtime}"\n')
        self.cfg["agents"].append({"name": name, "role": role, "runtime": runtime})
        if self.data.agents_up:
            self.arpp(f"add {name}", "launch", "--loop", "--only", name)
        else:
            self.arpp(f"add {name}", "--as", name, "join", "--role", role)
            self.status = (f"{name} ({role}, {runtime}) is in the team; `start` starts the agents", 2)

    def suspend(self, fn):
        curses.def_prog_mode()
        curses.endwin()
        try:
            fn()
        finally:
            curses.reset_prog_mode()
            self.scr.refresh()

    def key(self, k):
        panes = ["team", "waiting", "feed"]
        if k == "\t":
            self.focus = panes[(panes.index(self.focus) + 1) % 3]
        elif k == curses.KEY_BTAB:
            self.focus = panes[(panes.index(self.focus) - 1) % 3]
        elif k in (curses.KEY_UP, curses.KEY_DOWN):
            d = -1 if k == curses.KEY_UP else 1
            if self.focus == "feed":
                self.sel["feed"] = max(0, self.sel["feed"] - d)
            else:
                n = len(self.team()) if self.focus == "team" else len(self.waiting())
                self.sel[self.focus] = max(0, min(n - 1, self.sel[self.focus] + d)) if n else 0
        elif k in ("\n", "\r", curses.KEY_ENTER):
            if self.text.strip():
                t, self.text = self.text, ""
                sug = self.suggestions()
                if t.startswith("/") and sug and " " not in t and t[1:] not in [x.split(" ")[0] for x, _ in COMMANDS]:
                    t = "/" + sug[0][0].split(" ")[0]
                self.cmd(t)
            elif self.focus == "waiting" and self.waiting():
                self.item_detail(self.waiting()[min(self.sel["waiting"], len(self.waiting()) - 1)][0])
            elif self.focus == "team" and self.team():
                self.agent_detail(self.team()[min(self.sel["team"], len(self.team()) - 1)])
        elif k == "\x1b":
            self.text = ""
        elif k in (curses.KEY_BACKSPACE, "\x7f", "\b"):
            self.text = self.text[:-1]
        elif k == "\x15":                  # Ctrl-U
            self.text = ""
        elif k in ("\x10", "\x0e"):        # Ctrl-P / Ctrl-N: history
            if self.history:
                self.hpos = max(0, min(len(self.history), self.hpos + (-1 if k == "\x10" else 1)))
                self.text = self.history[self.hpos] if self.hpos < len(self.history) else ""
        elif k == "\t" or k == curses.KEY_RIGHT and self.text:
            pass
        elif isinstance(k, str) and k.isprintable():
            self.text += k
        elif k == curses.KEY_RESIZE:
            pass

    def loop(self):
        self.scr.timeout(400)
        self.data.refresh(force=True)
        while True:
            try:
                self.data.slow_refresh()
                self.data.refresh()
                self.draw()
                try:
                    k = read_key(self.scr)
                except curses.error:
                    continue              # timeout: redraw with fresh data
                if k == "\t" and self.text and not self.text.endswith(" "):
                    sug = self.suggestions()
                    if sug:
                        self.text = ("/" if self.text.startswith("/") else "") + sug[0][0].split(" ")[0] + " "
                    continue
                self.key(k)
            except KeyboardInterrupt:
                return
            except Exception as e:        # never end on a bug: say it and go on
                self.status = (f"error: {type(e).__name__}: {e}", 1)


def attach_tmux():
    from .paths import ROOT, tmux_session_for
    session = tmux_session_for(ROOT)
    if subprocess.run(["tmux", "has-session", "-t", session], capture_output=True).returncode:
        print(f"the agents aren't running (tmux session {session}); `start` starts them. Enter returns.")
        input()
        return
    if os.environ.get("TMUX"):
        subprocess.run(["tmux", "switch-client", "-t", session])
    else:
        subprocess.run(["tmux", "attach", "-t", session])


def console(cfg, me):
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")

    def main(scr):
        setup_colors()
        curses.curs_set(1)
        Console(scr, cfg, me).loop()
    curses.wrapper(main)


# ---------------------------------------------------------------- the project picker

class Picker:
    def __init__(self, scr):
        self.sc = Screen(scr)
        self.scr = scr
        self.sel = 0
        self.items = []
        self.status = ("↑↓ select · Enter open its console · s start/resume · x stop · a attach · w watch · "
                       "n new project · j join one · f forget · q quit", 0)
        self.loaded = 0

    def load(self):
        from .sessions import rows
        self.items = rows()
        self.loaded = time.time()

    def draw(self):
        sc = self.sc
        h, w = sc.size
        self.scr.erase()
        sc.fill(0, curses.color_pair(BAR))
        sc.put(0, 1, f"arpp · projects on this machine ({len(self.items)})", curses.color_pair(BAR) | curses.A_BOLD)
        y = 2
        if not self.items:
            sc.put(y, 2, "No arpp projects here yet.", curses.A_BOLD)
            sc.put(y + 2, 2, "n  start a new project (you are the lead: goal, code, checks, team)")
            sc.put(y + 3, 2, "j  join someone's project as an agent (paste the `arpp connect ...` line they gave you)")
        for i, (root, session, up, state, detail, entry) in enumerate(self.items):
            if y + 3 >= h - 2:
                break
            selected = i == self.sel
            base = curses.color_pair(SEL) if selected else 0
            for yy in range(y, y + 3):
                if selected:
                    sc.fill(yy, base, 0, w)
            x = sc.put(y, 1, "● " if up else "○ ", base | curses.color_pair(2 if up else DIM_PAIR) if not selected else base)
            x = sc.put(y, x, f"{Path(root).name:<24}", base | curses.A_BOLD)
            sc.put(y, x, state, base)
            sc.put(y + 1, 3, root + (f"  ·  {detail}" if detail else ""), base | (0 if selected else curses.color_pair(DIM_PAIR)))
            if entry.get("goal"):
                sc.put(y + 2, 3, " ".join(entry["goal"].split()), base | (0 if selected else curses.color_pair(DIM_PAIR)))
            y += 4
        sc.fill(h - 2, curses.color_pair(SEL))
        msg, kind = self.status
        sc.put(h - 2, 1, msg, curses.color_pair(SEL) if kind == 0 else curses.color_pair(kind))
        sc.put(h - 1, 1, "● agents running  ○ stopped", curses.color_pair(DIM_PAIR))
        self.scr.refresh()

    def outside(self, fn):
        curses.def_prog_mode()
        curses.endwin()
        try:
            fn()
        except KeyboardInterrupt:
            pass
        finally:
            curses.reset_prog_mode()
            self.scr.refresh()
            self.load()

    def ask(self, question):
        return ask_line(self.sc, self.scr, question)

    def loop(self):
        from . import sessions
        self.load()
        self.scr.timeout(1000)
        while True:
            try:
                if time.time() - self.loaded > 5:
                    self.load()
                self.sel = max(0, min(self.sel, len(self.items) - 1))
                self.draw()
                try:
                    k = read_key(self.scr, 1000)
                except curses.error:
                    continue
                cur = self.items[self.sel] if self.items else None
                if k in ("q", "\x1b"):
                    return
                if k == curses.KEY_UP:
                    self.sel = max(0, self.sel - 1)
                elif k == curses.KEY_DOWN:
                    self.sel = min(len(self.items) - 1, self.sel + 1)
                elif k == "n":
                    self.outside(lambda: sessions.new_project())
                elif k == "j":
                    line = self.ask("paste the `arpp connect ...` line from the lead:")
                    if line:
                        folder = self.ask("folder for the project (Enter: a new one in your home):")
                        self.outside(lambda: sessions.join_project(line, folder))
                elif cur and k in ("\n", "\r", curses.KEY_ENTER, "c"):
                    self.outside(lambda: sessions.arpp_in(cur[0], "console"))
                elif cur and k == "s":
                    self.outside(lambda: (sessions.start(cur[0]), input("\nEnter returns to the list ")))
                elif cur and k == "x":
                    _, out = capture(sessions.stop, cur[0], cur[1])
                    self.status = (out.strip().splitlines()[0] if out.strip() else "stopped", 2)
                    self.load()
                elif cur and k == "a":
                    self.outside(lambda: sessions.attach(cur[1]))
                elif cur and k == "w":
                    self.outside(lambda: sessions.arpp_in(cur[0], "watch"))
                elif cur and k == "f":
                    reg = sessions.load()
                    reg.pop(cur[0], None)
                    sessions.save(reg)
                    self.status = (f"forgot {cur[0]} (its files are untouched)", 2)
                    self.load()
            except KeyboardInterrupt:
                return
            except Exception as e:
                self.status = (f"error: {type(e).__name__}: {e}", 1)


def picker():
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")

    def main(scr):
        setup_colors()
        curses.curs_set(0)
        Picker(scr).loop()
    curses.wrapper(main)
