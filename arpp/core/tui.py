"""Full-screen terminal interface: `arpp console` and the project list (`arpp` / `arpp sessions`).

Standard library only (curses). It is built to guide: a NEXT box under the top bar always says
what needs you now and which key does it; the common actions are single keys that open small
dialogs (no commands to remember); the footer shows the keys that work where you are; `/`
opens a palette of every command and `?` explains the screen.

    arpp · project · v3 · lead lead                        server ●  agents ● running
    ╭ NEXT ─────────────────────────────────────────────────────────────────────────╮
    │ ➜ alice-lists is ready for your decision                       [n] review it   │
    ╰───────────────────────────────────────────────────────────────────────────────╯
    TEAM ............................│ FEED (live) .............................
    WAITING FOR YOUR DECISION .......│
     status of the last action
     Enter open  n next  t task  s start  a add agent  / commands  ? help  q quit

Nothing that goes wrong ends it: errors land in the status line. Commands run in-process with
their output captured. Used only on a real terminal; otherwise the line console runs.
"""
import contextlib
import curses
import io
import locale
import os
import subprocess
import time
import traceback
import zlib
from pathlib import Path

ANSI = {31: 1, 32: 2, 33: 3, 34: 4, 35: 5, 36: 6, 91: 1, 92: 2, 93: 3, 95: 5, 96: 6}
ACCENT, DIM_PAIR, BAR, SEL, KEY, BOX = 7, 8, 9, 10, 11, 12


def setup_colors():
    curses.start_color()
    with contextlib.suppress(curses.error):
        curses.use_default_colors()
    bg = -1
    for pair, col in ((1, curses.COLOR_RED), (2, curses.COLOR_GREEN), (3, curses.COLOR_YELLOW),
                      (4, curses.COLOR_BLUE), (5, curses.COLOR_MAGENTA), (6, curses.COLOR_CYAN)):
        curses.init_pair(pair, col, bg)
    rich = curses.COLORS >= 256
    orange = 208 if rich else curses.COLOR_YELLOW
    curses.init_pair(ACCENT, orange, bg)
    curses.init_pair(DIM_PAIR, 244 if rich else curses.COLOR_WHITE, bg)
    curses.init_pair(BAR, curses.COLOR_BLACK, orange)
    curses.init_pair(SEL, curses.COLOR_BLACK, 252 if rich else curses.COLOR_WHITE)
    curses.init_pair(KEY, curses.COLOR_BLACK, 250 if rich else curses.COLOR_WHITE)
    curses.init_pair(BOX, 252 if rich else curses.COLOR_WHITE, 236 if rich else curses.COLOR_BLACK)


def agent_pair(name):
    return [3, 5, 6, 2, 4, 1][zlib.crc32(name.split("/")[0].encode()) % 6]


class Screen:
    """Drawing helpers that never raise on the screen's edges."""

    def __init__(self, scr):
        self.scr = scr
        with contextlib.suppress(curses.error):
            scr.idlok(False)
            scr.idcok(False)

    @property
    def size(self):
        return self.scr.getmaxyx()

    def put(self, y, x, text, attr=0, width=None):
        h, w = self.size
        if y < 0 or y >= h or x >= w or x < 0:
            return x
        width = min(width if width is not None else w - x, w - x)
        if width <= 0:
            return x
        text = str(text).replace("\n", " ")[:width]
        if y == h - 1 and x + len(text) >= w:
            text = text[:max(0, w - x - 1)]
        with contextlib.suppress(curses.error):
            self.scr.addstr(y, x, text, attr)
        return x + len(text)

    def fill(self, y, attr, x=0, width=None):
        h, w = self.size
        width = w - x if width is None else width
        self.put(y, x, " " * max(0, width), attr)

    def rule(self, y, x, width, title="", attr=0):
        self.put(y, x, "─" * width, curses.color_pair(DIM_PAIR))
        if title:
            self.put(y, x + 1, f" {title} ", attr or curses.A_BOLD)

    def keys(self, y, x, pairs, width=None):
        """Key hints: [key] label  [key] label ..."""
        h, w = self.size
        limit = x + (width or w - x)
        for key, label in pairs:
            need = len(key) + len(label) + 4
            if x + need > limit:
                break
            x = self.put(y, x, f" {key} ", curses.color_pair(KEY) | curses.A_BOLD)
            x = self.put(y, x, f" {label}  ", curses.color_pair(DIM_PAIR))
        return x

    def box(self, height, width, title=""):
        """A centred box; returns (top, left, height, width) of its inside."""
        h, w = self.size
        width, height = min(width, w - 4), min(height, h - 2)
        top, left = max(1, (h - height) // 2), max(2, (w - width) // 2)
        attr = curses.color_pair(BOX)
        self.put(top - 1, left - 2, "╭" + "─" * (width + 2) + "╮", attr)
        for y in range(top, top + height):
            self.put(y, left - 2, "│ " + " " * width + " │", attr)
        self.put(top + height, left - 2, "╰" + "─" * (width + 2) + "╯", attr)
        if title:
            self.put(top - 1, left, f" {title} ", attr | curses.A_BOLD)
        return top, left, height, width


ESCAPES = {"A": curses.KEY_UP, "B": curses.KEY_DOWN, "C": curses.KEY_RIGHT, "D": curses.KEY_LEFT,
           "Z": curses.KEY_BTAB, "H": curses.KEY_HOME, "F": curses.KEY_END}


def read_key(scr, after=500):
    """get_wch, also understanding arrow keys that arrive as raw escape sequences (ESC [ A, ESC O A)."""
    k = scr.get_wch()
    if k != "\x1b":
        return k
    scr.timeout(0)
    try:
        nxt = scr.get_wch()
    except curses.error:
        return "\x1b"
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


ENTER = ("\n", "\r", curses.KEY_ENTER)
BACKSPACE = (curses.KEY_BACKSPACE, "\x7f", "\b")


# ---------------------------------------------------------------- dialogs

class Dialogs:
    """Small centred dialogs; each waits for its answer (Esc cancels → None)."""

    def __init__(self, sc, scr, backdrop):
        self.sc, self.scr, self.backdrop = sc, scr, backdrop

    def _wait(self, draw):
        self.scr.timeout(-1)
        try:
            while True:
                self.backdrop()
                cursor = draw()
                if cursor:
                    with contextlib.suppress(curses.error):
                        curses.curs_set(1)
                        self.scr.move(*cursor)
                else:
                    with contextlib.suppress(curses.error):
                        curses.curs_set(0)
                self.scr.refresh()
                yield read_key(self.scr, -1)
        finally:
            with contextlib.suppress(curses.error):
                curses.curs_set(0)
            self.scr.timeout(500)

    def text(self, title, label, default="", help_=""):
        value = default
        width = 64
        lines = [x for x in help_.split("\n") if x] if help_ else []

        def draw():
            top, left, _, w = self.sc.box(4 + len(lines), width, title)
            attr = curses.color_pair(BOX)
            for i, ln in enumerate(lines):
                self.sc.put(top + i, left, ln, attr | curses.A_DIM)
            y = top + len(lines)
            self.sc.put(y, left, label, attr | curses.A_BOLD)
            self.sc.put(y + 1, left, " " * w, curses.color_pair(SEL))
            shown = value[-(w - 1):]
            self.sc.put(y + 1, left, shown, curses.color_pair(SEL))
            self.sc.put(y + 2, left, "Enter ok · Esc cancel", attr | curses.A_DIM)
            return (y + 1, left + len(shown))
        for k in self._wait(draw):
            if k == "\x1b":
                return None
            if k in ENTER:
                return value.strip()
            if k in BACKSPACE:
                value = value[:-1]
            elif k == "\x15":
                value = ""
            elif isinstance(k, str) and k.isprintable():
                value += k

    def choose(self, title, options, help_="", filter_=True, start=None, new=None):
        """options: [(value, label, description)]. Typing filters (when filter_), best matches first.
        start: the value to select first. new: a label like "new area": Enter on a query that matches
        nothing returns the query itself."""
        sel, query = next((i for i, o in enumerate(options) if o[0] == start), 0), ""
        width = min(90, max([len(lbl) + len(desc or "") + 6 for _, lbl, desc in options]
                            + [40, len(title) + 6, len(help_) + 2]))

        def shown():
            q = query.lower()
            if not q:
                return options
            scored = []
            for i, o in enumerate(options):
                label, text = o[1].lower(), (o[1] + " " + (o[2] or "")).lower()
                if label.startswith(q):
                    scored.append((0, i, o))
                elif any(w.startswith(q) for w in label.split()):
                    scored.append((1, i, o))
                elif q in text:
                    scored.append((2, i, o))
            return [o for _, _, o in sorted(scored)]

        def draw():
            items = shown()
            rows = min(len(items), max(3, self.sc.size[0] - 12)) or 1
            top, left, _, w = self.sc.box(rows + 3 + (1 if help_ else 0), width, title)
            attr = curses.color_pair(BOX)
            y = top
            if help_:
                self.sc.put(y, left, help_, attr | curses.A_DIM)
                y += 1
            if filter_:
                self.sc.put(y, left, "› " + (query or ""), attr | curses.A_BOLD)
                if not query:
                    self.sc.put(y, left + 2, "type to filter", attr | curses.A_DIM)
            y += 1
            start = max(0, min(sel, len(items) - 1) - rows + 1)
            for i, (_, lbl, desc) in enumerate(items[start:start + rows]):
                on = start + i == sel
                a = curses.color_pair(SEL) if on else attr
                self.sc.put(y + i, left, " " * w, a)
                x = self.sc.put(y + i, left, ("➜ " if on else "  ") + lbl, a | curses.A_BOLD)
                if desc:
                    self.sc.put(y + i, x + 2, desc, a | (0 if on else curses.A_DIM), left + w - x - 2)
            if not items:
                self.sc.put(y, left, f"  Enter: {new} \"{query}\"" if new and query else "  nothing matches",
                            attr | (curses.A_BOLD if new and query else curses.A_DIM))
            self.sc.put(y + rows + 1, left, "↑↓ choose · Enter ok · Esc cancel", attr | curses.A_DIM)
            return (top + (1 if help_ else 0), left + 2 + len(query)) if filter_ else None
        for k in self._wait(draw):
            items = shown()
            if k == "\x1b":
                return None
            if k in ENTER:
                if items:
                    return items[sel][0]
                if new and query.strip():
                    return query.strip()
                continue
            if k == curses.KEY_UP:
                sel = max(0, sel - 1)
            elif k == curses.KEY_DOWN:
                sel = min(len(items) - 1, sel + 1)
            elif filter_ and k in BACKSPACE:
                query, sel = query[:-1], 0
            elif filter_ and isinstance(k, str) and k.isprintable():
                query, sel = query + k, 0

    def confirm(self, title, message, yes="yes"):
        lines = message.split("\n")

        def draw():
            top, left, _, w = self.sc.box(len(lines) + 2, max(50, max(len(x) for x in lines) + 2), title)
            attr = curses.color_pair(BOX)
            for i, ln in enumerate(lines):
                self.sc.put(top + i, left, ln, attr)
            x = self.sc.put(top + len(lines) + 1, left, f" Enter {yes} ", curses.color_pair(BAR) | curses.A_BOLD)
            self.sc.put(top + len(lines) + 1, x + 2, " Esc cancel ", curses.color_pair(KEY))
            return None
        for k in self._wait(draw):
            if k in ENTER or k in ("y", "Y"):
                return True
            if k in ("\x1b", "n", "N", "q"):
                return False


# ---------------------------------------------------------------- data

class Data:
    """The project as the console shows it, reloaded when the ledger grows."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.offset = -1
        self.checked = 0
        self.s, self.evs = None, []
        self.server_up = self.agents_up = False
        self.windows = set()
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

    def slow_refresh(self, force=False):
        """What isn't in the ledger (tmux, server), every few seconds."""
        if not force and time.time() - self.checked < 3:
            return
        self.checked = time.time()
        from . import server
        from .paths import ROOT, tmux_session_for
        try:
            self.server_up = server.running()
        except Exception:
            self.server_up = False
        out = subprocess.run(["tmux", "list-windows", "-t", tmux_session_for(ROOT), "-F", "#W"],
                             capture_output=True, text=True)
        self.agents_up = out.returncode == 0
        self.windows = set(out.stdout.split()) if out.returncode == 0 else set()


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


def agent_window(name):
    return name.replace("/", "--")


# ---------------------------------------------------------------- the console

class Console:
    PANES = ["waiting", "team", "feed"]

    def __init__(self, scr, cfg, me):
        self.sc = Screen(scr)
        self.scr = scr
        self.cfg = cfg
        self.me = me
        self.data = Data(cfg)
        self.focus = "waiting"
        self.sel = {"team": 0, "waiting": 0, "feed": 0}
        self.status, self.status_kind, self.status_at = "", 0, 0
        self.dlg = Dialogs(self.sc, scr, self.draw)
        self.seen_ready, self.seen_stalled = None, None

    def notify(self):
        """Ring and (on macOS) notify when something new needs the human: work ready to decide, a stall.
        The first look only remembers what is there."""
        s = self.data.s
        if not s:
            return
        ready = {it[0]["id"] for it in self.waiting() if self.ready(it)} if self.me == self.holder() else set()
        stalled = set(s["stalled"])
        if self.seen_ready is not None:
            news = [f"{x} is ready for your decision" for x in sorted(ready - self.seen_ready)]
            news += [f"{x} stopped: its runtime keeps failing" for x in sorted(stalled - self.seen_stalled)]
            if news:
                from .paths import ROOT
                with contextlib.suppress(curses.error):
                    curses.beep()
                if os.environ.get("ARPP_NOTIFY", "1") != "0" and Path("/usr/bin/osascript").exists():
                    text = "; ".join(news).replace('"', "'")
                    subprocess.Popen(["/usr/bin/osascript", "-e",
                                      f'display notification "{text}" with title "arpp · {ROOT.name}"'],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.say(news[0], 2)
        self.seen_ready, self.seen_stalled = ready, stalled

    # ---- what the screen is about
    def holder(self):
        from .state import lease_holder
        return lease_holder(self.data.s, self.cfg) if self.data.s else None

    def team(self):
        s = self.data.s
        return [n for n, a in sorted(s["agents"].items()) if not a["retired"]] if s else []

    def waiting(self):
        from .commands.console import waiting
        holder = self.holder()
        return waiting(self.cfg, self.data.s, holder) if holder else []

    def ready(self, item):
        e, ok, no = item
        need = self.cfg["review"]["min_approvals"] if self.cfg["review"]["required"] else 0
        return not no and len(ok) >= need

    def say(self, text, kind=0):
        self.status, self.status_kind, self.status_at = " ".join(str(text).split())[:300], kind, time.time()

    def unit(self):
        return "task" if self.cfg["project"]["kind"] == "tasks" else "idea"

    def next_step(self):
        """(lines, key, label, action) for the NEXT box: what needs the human now."""
        from .state import CLOSED, open_backlog
        s, d = self.data.s, self.data
        if not s:
            return ["Reading the project ..."], None, None, None
        holder = self.holder()
        items = self.waiting()
        stalled = [n for n in self.team() if n in s["stalled"]]
        if stalled:
            return [f"{stalled[0]} stopped: its runtime keeps failing (not logged in, a usage limit, a crash)."], \
                "n", f"see {stalled[0]}", lambda: self.open_agent(stalled[0])
        if holder is None:
            return ["Nobody is the lead, so nothing can be accepted."], "L", "choose a lead", self.choose_lead
        if self.me != holder:
            return [f"You are watching as {self.me or 'nobody'}; {holder} is the lead and decides."], \
                "L", "take over as the lead", lambda: self.take_lead(self.me or holder)
        ready = [it for it in items if self.ready(it)]
        if ready:
            e = ready[0][0]
            more = f" (and {len(ready) - 1} more)" if len(ready) > 1 else ""
            return [f"{e['id']} by {e['agent']} is ready for your decision{more}."], "n", "review it", \
                lambda: self.open_item(e)
        open_work = [e for e in s["experiments"].values() if e["status"] not in CLOSED]
        backlog = open_backlog(s)
        fresh = not s["experiments"] and not backlog
        if fresh:
            return [f"Welcome. This project has no work yet. 1. Add a few {self.unit()}s for the agents (t).",
                    "2. Start the agents (s). 3. Watch the feed; finished work shows up here for your decision."], \
                "t", f"add a {self.unit()}", self.add_task
        if not d.agents_up:
            return [f"The agents are stopped. {len(backlog)} {self.unit()}(s) waiting, {len(open_work)} in progress."], \
                "s", "start the agents", self.start_agents
        if items:
            e = items[0][0]
            return [f"{e['id']} waits for a review before you can accept it; the reviewers were asked."], \
                "n", "look at it", lambda: self.open_item(e)
        if not backlog and not open_work:
            return ["The agents are out of work: the backlog is empty."], "t", f"add a {self.unit()}", self.add_task
        return [f"The agents are working ({len(open_work)} in progress, {len(backlog)} on the backlog). "
                "Nothing needs you; the feed shows what happens."], "t", f"add a {self.unit()}", self.add_task

    # ---- drawing
    def draw(self):
        from .commands.watch import Paint, describe
        from .paths import ROOT
        from .state import CLOSED, last_eval, open_backlog, result_text
        sc, s = self.sc, self.data.s
        h, w = sc.size
        self.scr.erase()
        if h < 16 or w < 60:
            sc.put(0, 0, "Make the terminal a bit bigger (at least 60×16).")
            return
        holder = self.holder()
        # top bar
        sc.fill(0, curses.color_pair(BAR))
        x = sc.put(0, 1, f"arpp · {ROOT.name}", curses.color_pair(BAR) | curses.A_BOLD)
        if s:
            done = sum(1 for e in s["experiments"].values() if e["status"] == "accepted")
            x = sc.put(0, x, f"  ·  version {s['accepted']}  ·  lead {holder or 'nobody'}  ·  {done} accepted, "
                             f"{sum(1 for e in s['experiments'].values() if e['status'] not in CLOSED)} in progress, "
                             f"{len(open_backlog(s))} on the backlog", curses.color_pair(BAR))
        right = f"server {'●' if self.data.server_up else '○'}   agents {'● running' if self.data.agents_up else '○ stopped'} "
        sc.put(0, max(x + 2, w - len(right) - 1), right, curses.color_pair(BAR) | curses.A_BOLD)
        # NEXT box
        lines, key, label, _ = self.next_step()
        if self.data.error:
            lines, key, label = [f"Can't read the ledger right now: {self.data.error}. Retrying ..."], None, None
        bw = w - 2
        sc.put(1, 0, "╭─", curses.color_pair(ACCENT))
        sc.put(1, 2, " NEXT ", curses.color_pair(ACCENT) | curses.A_BOLD)
        sc.put(1, 8, "─" * (bw - 7) + "╮", curses.color_pair(ACCENT))
        for i, ln in enumerate(lines[:2]):
            sc.put(2 + i, 0, "│", curses.color_pair(ACCENT))
            sc.put(2 + i, 2, ("➜ " if i == 0 else "  ") + ln, curses.A_BOLD if i == 0 else 0, bw - 22)
            sc.put(2 + i, w - 1, "│", curses.color_pair(ACCENT))
        if key:
            hint = f" {key} "
            kx = w - 3 - len(hint) - len(label) - 1
            sc.put(2, kx, hint, curses.color_pair(BAR) | curses.A_BOLD)
            sc.put(2, kx + len(hint) + 1, label, curses.color_pair(ACCENT) | curses.A_BOLD)
        by = 2 + max(1, len(lines[:2]))
        sc.put(by, 0, "╰" + "─" * bw + "╯", curses.color_pair(ACCENT))
        top = by + 2
        bottom = h - 3
        wide = w >= 110
        left_w = int(w * 0.5) if wide else w
        # WAITING
        y = top
        items = self.waiting()
        sc.rule(y - 1, 0, left_w, f"WAITING FOR YOUR DECISION ({len(items)})" if self.me == holder
                else f"WAITING FOR THE LEAD ({len(items)})", self.title_attr("waiting"))
        if not items:
            sc.put(y, 2, "nothing yet: finished work appears here", curses.color_pair(DIM_PAIR))
            y += 1
        for i, it in enumerate(items):
            if y >= bottom - 4:
                break
            e, ok, no = it
            last = last_eval(e)
            need = self.cfg["review"]["min_approvals"] if self.cfg["review"]["required"] else 0
            gate, col = ((f"changes asked by {', '.join(no)}", 1) if no else (f"approved by {', '.join(ok)}", 2) if ok
                         else ("waiting for a review", 3) if need else ("ready", 2))
            on = self.focus == "waiting" and i == self.sel["waiting"]
            base = curses.color_pair(SEL) if on else 0
            if on:
                sc.fill(y, base, 0, left_w)
                sc.fill(y + 1, base, 0, left_w)
            good = last.get("class") == "good"
            xx = sc.put(y, 1, "➜ " if on else "  ", base | curses.A_BOLD)
            xx = sc.put(y, xx, e["id"], base | curses.A_BOLD, left_w - xx - 14)
            sc.put(y, xx, f"  by {e['agent']}", base | (0 if on else curses.color_pair(DIM_PAIR)))
            xx = sc.put(y + 1, 3, f"{'✓' if good else '✗'} {last['verdict']} {result_text(last)}  ·  ",
                        base | (0 if on else curses.color_pair(2 if good else 1)))
            sc.put(y + 1, xx, gate, base | (0 if on else curses.color_pair(col)), left_w - xx)
            y += 2
        # TEAM
        y += 1
        team = self.team()
        sc.rule(y, 0, left_w, f"TEAM ({len(team)})", self.title_attr("team"))
        y += 1
        where = {e["agent"]: e.get("host") for e in self.data.evs if e["kind"] == "connected"}
        order = s["succession"] if s else []
        for i, name in enumerate(team):
            if y >= bottom:
                break
            a = s["agents"][name]
            work = [e["id"] for e in s["experiments"].values() if e["agent"] == name and e["status"] not in CLOSED]
            on = self.focus == "team" and i == self.sel["team"]
            base = curses.color_pair(SEL) if on else 0
            if on:
                sc.fill(y, base, 0, left_w)
            running = agent_window(name) in self.data.windows
            remote = where.get(name)
            dot, dcol = ("●", 2) if running or remote else ("○", DIM_PAIR)
            if name in s["stalled"]:
                dot, dcol = ("⚠", 1)
            xx = sc.put(y, 1, dot + " ", base | (0 if on else curses.color_pair(dcol)) | curses.A_BOLD)
            xx = sc.put(y, xx, f"{name:<9}", base | curses.A_BOLD | (0 if on else curses.color_pair(agent_pair(name))))
            xx = sc.put(y, xx, f" {a['role']:<10}", base | (0 if on else curses.color_pair(DIM_PAIR)))
            tags = []
            if name == holder:
                tags.append(("♛ lead", 3))
            if name in order:
                tags.append((f"#{order.index(name) + 1} in line", DIM_PAIR))
            if name in s["untrusted"]:
                tags.append(("untrusted", 1))
            if remote:
                tags.append((f"@{remote}", 6))
            if name == self.me:
                tags.append(("you", DIM_PAIR))
            tag_text = "  ".join(t for t, _ in tags)
            room = left_w - xx - len(tag_text) - 3
            xx = sc.put(y, xx, " " + ((", ".join(work) or "idle")[:max(4, room)]), base)
            tx = max(xx + 2, left_w - len(tag_text) - 1)
            for t, col in tags:
                tx = sc.put(y, tx, t, base | (0 if on else curses.color_pair(col)), left_w - tx) + 2
            y += 1
        # FEED
        fx, fw = (left_w + 1, w - left_w - 1) if wide else (0, w)
        fy = top if wide else y + 1
        if wide:
            for yy in range(top - 1, bottom):
                sc.put(yy, left_w, "│", curses.color_pair(DIM_PAIR))
        sc.rule(fy - 1, fx, fw, "FEED (live)", self.title_attr("feed"))
        p = Paint(False)
        rows = [(ev, d) for ev in self.data.evs for d in [describe(ev, p)] if d]
        space = bottom - fy
        start = max(0, len(rows) - space - self.sel["feed"])
        from .util import parse_iso
        for i, (ev, (sym, color, text)) in enumerate(rows[start:start + space]):
            yy = fy + i
            try:
                when = parse_iso(ev["ts"]).astimezone().strftime("%H:%M")
            except (KeyError, ValueError):
                when = "--:--"
            xx = sc.put(yy, fx + 1, when + " ", curses.color_pair(DIM_PAIR))
            xx = sc.put(yy, xx, f"{ev['agent'][:8]:<8} ", curses.color_pair(agent_pair(ev["agent"])) | curses.A_BOLD)
            pair = ANSI.get(color, 0)
            xx = sc.put(yy, xx, sym + " ", (curses.color_pair(pair) if pair else 0) | curses.A_BOLD)
            attr = curses.color_pair(3) | curses.A_BOLD if ev["kind"] == "accept" else (
                curses.color_pair(DIM_PAIR) if color == 2 else 0)
            sc.put(yy, xx, text, attr, fx + fw - xx)
        if self.sel["feed"]:
            sc.put(bottom - 1, fx + fw - 22, f" ↓ {self.sel['feed']} newer below ", curses.color_pair(KEY))
        # status and footer
        if self.status and time.time() - self.status_at < 12:
            sc.put(h - 2, 1, self.status, curses.color_pair({1: 1, 2: 2}.get(self.status_kind, DIM_PAIR)) | curses.A_BOLD)
        sc.fill(h - 1, curses.color_pair(DIM_PAIR))
        pane = {"waiting": [("Enter", "open"), ("↑↓", "select")],
                "team": [("Enter", "open agent"), ("↑↓", "select"), ("r", "restart"), ("L", "make lead")],
                "feed": [("↑↓", "scroll")]}[self.focus]
        common = [("?", "help"), ("q", "quit"), ("/", "commands"), ("n", "next step"), ("t", self.unit()),
                  ("s" if not self.data.agents_up else "x", "start" if not self.data.agents_up else "stop"),
                  ("a", "add agent"), ("p", "message"), ("Tab", "pane")]
        sc.keys(h - 1, 0, pane + common)
        with contextlib.suppress(curses.error):
            curses.curs_set(0)

    def title_attr(self, pane):
        return (curses.color_pair(ACCENT) | curses.A_BOLD) if self.focus == pane else curses.A_BOLD

    # ---- full-screen views
    def page(self, title, lines, keys=(), live=None):
        """A scrollable view. keys: [(key, label)] that close it and are returned. live: () -> lines, refreshed."""
        sc = self.sc
        top, follow = 0, live is not None
        self.scr.timeout(1000 if live else -1)
        try:
            while True:
                if live:
                    with contextlib.suppress(Exception):
                        lines = live()
                lines = [x for item in lines for x in str(item).split("\n")]
                h, w = sc.size
                body = h - 3
                if follow:
                    top = max(0, len(lines) - body)
                self.scr.erase()
                sc.fill(0, curses.color_pair(BAR))
                sc.put(0, 1, title, curses.color_pair(BAR) | curses.A_BOLD)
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
                    elif ln.startswith("▌"):
                        attr = curses.color_pair(ACCENT) | curses.A_BOLD
                    sc.put(1 + i, 1, ln, attr)
                pos = f" {min(top + body, len(lines))}/{len(lines)} "
                sc.fill(h - 1, curses.color_pair(DIM_PAIR))
                sc.keys(h - 1, 0, list(keys) + [("↑↓", "scroll"), ("Esc", "back")])
                sc.put(h - 1, w - len(pos) - 1, pos, curses.color_pair(DIM_PAIR))
                with contextlib.suppress(curses.error):
                    curses.curs_set(0)
                self.scr.refresh()
                try:
                    k = read_key(self.scr, 1000 if live else -1)
                except curses.error:
                    continue
                if k in ("q", "\x1b", curses.KEY_LEFT):
                    return None
                body = sc.size[0] - 3
                if k in (curses.KEY_DOWN, "j"):
                    top = min(max(0, len(lines) - body), top + 1)
                    follow = live is not None and top >= len(lines) - body
                elif k in (curses.KEY_UP, "k"):
                    top, follow = max(0, top - 1), False
                elif k in (curses.KEY_NPAGE, " "):
                    top = min(max(0, len(lines) - body), top + body)
                elif k == curses.KEY_PPAGE:
                    top, follow = max(0, top - body), False
                elif any(k == key for key, _ in keys):
                    return k
        finally:
            self.scr.timeout(500)

    def open_item(self, e):
        from .commands.next import change_block, plan_lines
        from .state import last_eval
        e = self.data.s["experiments"].get(e["id"], e)
        is_lead = self.me == self.holder()
        lines = [f"▌ {e['id']}  by {e['agent']}  ·  {e['status']}", ""]
        lines += [x.strip() for x in plan_lines(self.cfg, e)]
        if e["handoffs"]:
            lines += ["", "▌ Handoff", "  " + e["handoffs"][-1].get("text", "")]
        if e["reviews"]:
            lines += ["", "▌ Reviews"] + [f"  r{r['rev']} {r['agent']}: {r['verdict']}: {r['text']}" for r in e["reviews"]]
        if e["evals"]:
            try:
                block = change_block(self.cfg, e, with_diff=True)
                lines += ["", "▌ " + block[0]] + block[1:]
            except Exception as err:
                lines += ["", f"(no change to show: {err})"]
        keys = [("a", "accept"), ("r", "reject"), ("o", "accept anyway")] if is_lead and e["status"] == "handed-off" else []
        k = self.page(f"{e['id']} · {last_eval(e)['verdict'] if e['evals'] else e['status']}", lines, keys)
        if k == "a":
            self.accept(e)
        elif k == "r":
            self.reject(e)
        elif k == "o":
            self.accept(e, override=True)

    def open_agent(self, name):
        from .commands.watch import Paint, line
        from .paths import ROOT, tmux_session_for
        s = self.data.s
        a = s["agents"][name]
        target = f"{tmux_session_for(ROOT)}:{agent_window(name)}"
        p = Paint(False)

        def lines():
            self.data.refresh()
            mine = [x for x in (line(ev, p) for ev in self.data.evs if ev["agent"] == name) if x][-12:]
            head = [f"▌ {name}  ·  {a['role']}" + ("  ·  ♛ the lead" if name == self.holder() else "")
                    + ("  ·  untrusted (never leads)" if name in s["untrusted"] else "")
                    + ("  ·  ⚠ stalled" if name in s["stalled"] else ""), "", "▌ What it did lately"]
            head += ["  " + x for x in mine] or ["  nothing yet"]
            out = subprocess.run(["tmux", "capture-pane", "-p", "-J", "-t", target, "-S", "-60"],
                                 capture_output=True, text=True)
            if out.returncode == 0:
                term = [x.rstrip() for x in out.stdout.splitlines()]
                while term and not term[-1]:
                    term.pop()
                head += ["", f"▌ Its terminal right now (tmux {target}; live)"] + ["  " + x for x in term[-40:]]
            else:
                head += ["", "▌ Its terminal", "  not running on this machine (s starts the agents here)"]
            return head
        k = self.page(f"agent {name}", lines(), [("L", "make lead"), ("r", "restart"),
                                                 ("u", "trust" if name in s["untrusted"] else "untrust")], live=lines)
        if k == "L":
            self.take_lead(name)
        elif k == "r":
            self.restart(name)
        elif k == "u":
            self.trust(name)

    # ---- actions
    def act(self, title, *argv):
        code, out = run_arpp(*argv)
        out = out.replace("\x1b", "").strip()
        rows = [x for x in out.splitlines() if x.strip() and not x.startswith("── arpp:")]
        if len(rows) > 3:
            self.page(title, rows)
        self.say(rows[0] if rows else ("done" if not code else "failed"), 1 if code else 2)
        self.data.refresh(force=True)
        self.data.slow_refresh(force=True)
        return not code

    def accept(self, e, override=False):
        from .state import last_eval
        if override:
            why = self.dlg.text(f"Accept {e['id']} anyway", "Why accept without the usual gates? (recorded)",
                                help_="The review gate or a failing check stops this one; your reason is kept.")
            if why:
                self.act(f"accept {e['id']}", "--as", self.me, "accept", e["id"], "--override", why)
            return
        last = last_eval(e)
        if self.dlg.confirm("Accept", f"Accept {e['id']} by {e['agent']} as the next version?\n"
                                      f"Check: {last['verdict']}. Work based on an older version is merged and "
                                      f"re-checked first.", "accept"):
            self.act(f"accept {e['id']}", "--as", self.me, "accept", e["id"])

    def reject(self, e):
        why = self.dlg.text(f"Reject {e['id']}", "Why? (the author and the lead see it)")
        if not why:
            return
        lesson = self.dlg.text(f"Reject {e['id']}", "The lesson for others, in one line (Enter to skip)")
        self.act(f"reject {e['id']}", "--as", self.me, "reject", e["id"], why, *(["--lesson", lesson] if lesson else []))

    def add_task(self):
        from .state import known_areas
        unit = self.unit()
        title = self.dlg.text(f"New {unit}", "What should be done? One line, like a ticket title.",
                              help_=f"The agents take {unit}s from the backlog, oldest first.")
        if not title:
            return
        areas = sorted(known_areas(self.data.s)) if self.data.s else []
        opts = [(a, a, "") for a in areas] + [("", "+ a new area ...", "a part of the code, e.g. parser, ui, api")]
        area = self.dlg.choose("Which part of the code?", opts, new="new area",
                               help_="Pick one, or type a new name. Agents don't work in the same area at once.") \
            if areas else ""
        if area is None:
            return
        if not area:
            area = self.dlg.text(f"New {unit}", "Name the area (one or two words):")
        if area:
            self.act(unit, "--as", self.me or self.holder(), unit, title, "--area", area)

    def post(self):
        msg = self.dlg.text("Message to every agent", "What should they know?",
                            help_="It appears in their next session's notices.")
        if msg:
            self.act("post", "--as", self.me or self.holder(), "post", msg)

    def start_agents(self):
        if self.data.agents_up:
            self.say("the agents are already running (x stops them)")
            return
        self.say("starting the agents ...")
        self.draw()
        self.scr.refresh()
        self.act("start", "launch", "--loop")

    def stop_agents(self):
        from .commands.console import stop_agents
        if not self.dlg.confirm("Stop the agents", "Stop every agent of this project on this machine?\n"
                                                   "Their work stays in the ledger; s starts them again.", "stop"):
            return
        _, out = capture(stop_agents)
        self.say(out.strip().splitlines()[0] if out.strip() else "stopped", 2)
        self.data.slow_refresh(force=True)

    def add_agent(self):
        from .paths import CONFIG
        name = self.dlg.text("Add an agent", "Its name (one word):", help_="A new member of the team.")
        if not name:
            return
        if name in (self.data.s or {}).get("agents", {}) or any(a["name"] == name for a in self.cfg["agents"]):
            self.say(f"{name} is already in the team", 1)
            return
        roles = self.cfg["roles"]
        role = self.dlg.choose(f"{name}'s role", [(r, r, ", ".join(spec["can"])) for r, spec in roles.items()
                                                  if "accept" not in spec["can"]], filter_=False)
        if not role:
            return
        from .wizard import RUNTIMES
        runtime = self.dlg.choose(f"How {name} runs", [(r, r, RUNTIMES.get(r, "")) for r in self.cfg["runtimes"]],
                                  filter_=False)
        if not runtime:
            return
        with open(CONFIG, "a") as f:
            f.write(f'\n[[agents]]\nname = "{name}"\nrole = "{role}"\nruntime = "{runtime}"\n')
        self.cfg["agents"].append({"name": name, "role": role, "runtime": runtime})
        if self.data.agents_up:
            self.act(f"add {name}", "launch", "--loop", "--only", name)
        else:
            self.act(f"add {name}", "--as", name, "join", "--role", role)
            self.say(f"{name} ({role}, {runtime}) joined the team; s starts the agents", 2)

    def choose_lead(self):
        s = self.data.s
        opts = [(n, n, s["agents"][n]["role"]) for n in self.team() if n not in s["untrusted"]]
        last = (s["lease"] or {}).get("holder")
        who = self.dlg.choose("Who should lead?", opts, help_="The lead accepts or rejects finished work.",
                              filter_=False, start=last)
        if who:
            self.take_lead(who)

    def take_lead(self, name):
        if not name:
            return self.choose_lead()
        if self.dlg.confirm("Change the lead", f"Make {name} the lead? Everyone is told.", "yes"):
            if self.act(f"handover {name}", "handover", name):
                self.me = name

    def trust(self, name):
        untrusted = name in self.data.s["untrusted"]
        self.act("trust", "trust" if untrusted else "untrust", name)

    def restart(self, name):
        from .commands.console import restart_window
        _, out = capture(restart_window, name)
        self.say(out.strip() or "restarted", 2)

    def succession(self):
        s = self.data.s
        order = []
        while True:
            opts = [(n, n, s["agents"][n]["role"]) for n in self.team() if n not in s["untrusted"] and n not in order]
            if not opts:
                break
            pick = self.dlg.choose(f"Succession: who leads if the lead stops? ({len(order) + 1}.)",
                                   ([("", "done", " → ".join(order))] if order else []) + opts, filter_=False)
            if pick is None:
                return
            if not pick:
                break
            order.append(pick)
        if order:
            self.act("succession", "succession", *order)

    def palette(self):
        unit = self.unit()
        cmds = [
            ("next", "Next step", "do what the NEXT box suggests"),
            ("task", f"New {unit}", "file work for the agents"),
            ("start", "Start the agents", "launch them (resumes where they were)"),
            ("stop", "Stop the agents", "their work stays in the ledger"),
            ("attach", "Show the agents' terminals", "their tmux session (Ctrl-b d comes back)"),
            ("add", "Add an agent", "a new member of the team"),
            ("post", "Message every agent", "appears in their next session"),
            ("lead", "Change the lead", "who accepts or rejects work"),
            ("order", "Set the succession order", "who leads if the lead stops"),
            ("status", "Full status", "everything, as text"),
            ("history", "Accepted versions", "what each version added"),
            ("plain", "Any arpp command ...", "type it, e.g. show v2"),
            ("help", "Help", "how this screen works"),
            ("quit", "Quit", "the agents keep running"),
        ]
        what = self.dlg.choose("Commands", [(c, lbl, d) for c, lbl, d in cmds])
        if not what:
            return
        if what == "next":
            self.run_next()
        elif what == "task":
            self.add_task()
        elif what == "start":
            self.start_agents()
        elif what == "stop":
            self.stop_agents()
        elif what == "attach":
            self.suspend(attach_tmux)
        elif what == "add":
            self.add_agent()
        elif what == "post":
            self.post()
        elif what == "lead":
            self.choose_lead()
        elif what == "order":
            self.succession()
        elif what == "status":
            _, out = run_arpp("--as", self.me or self.holder(), "status", "--full")
            self.page("status", out.splitlines())
        elif what == "history":
            self.history()
        elif what == "plain":
            import shlex
            text = self.dlg.text("arpp command", "arpp ...", help_="Runs as you; output opens here.")
            if text:
                argv = shlex.split(text)
                _, out = run_arpp(*(["--as", self.me] if self.me and "--as" not in argv else []), *argv)
                self.page(f"arpp {text}", out.splitlines() or ["(no output)"])
        elif what == "help":
            self.help()
        elif what == "quit":
            raise KeyboardInterrupt

    def history(self):
        s = self.data.s
        rows = []
        for d in reversed(s["decisions"]):
            if d["kind"] == "accept":
                e = s["experiments"].get(d["exp"], {})
                rows.append(f"{d['version']:<5} {d['exp']} by {e.get('agent', '?')}: "
                            + next((e[k] for k in ("title", "hypothesis") if e.get(k)), ""))
            elif d["kind"] == "rollback":
                rows.append(f"↺     rolled back to {d['version']}: {d.get('reason', '')}")
        self.page("accepted versions, newest first", rows or ["nothing accepted yet"])

    def help(self):
        unit = self.unit()
        self.page("how this works", [
            "▌ The idea",
            f"  Agents take {unit}s from the backlog, change the code in their own copy, check it, and hand the",
            "  result to the lead. The lead (you, or an agent) accepts it as the next version or rejects it.",
            "",
            "▌ The screen",
            "  NEXT      what needs you now; press the key shown on its right.",
            "  WAITING   finished work for the lead. Enter opens it: the plan, the reviews and the diff,",
            "            then a accepts, r rejects, o accepts despite a missing review (the reason is kept).",
            "  TEAM      every agent: ● running here, ○ not running, ⚠ stalled; its current work.",
            "            Enter shows what it did lately and its terminal, live.",
            "  FEED      everything that happens, newest at the bottom.",
            "",
            "▌ Keys",
            f"  n  next step        t  new {unit}         s / x  start / stop the agents",
            "  a  add an agent     p  message everyone   L  change the lead      r  restart an agent",
            "  Tab  switch pane    ↑↓  select           Enter  open             /  every command",
            "  q  quit (the agents keep running; `arpp` brings you back here)",
            "",
            "▌ Tips",
            "  Agents read program.md and roles/<role>.md in the project: that is where you shape how they",
            "  work. Keep them short. Settings are in arpp.toml.",
        ])

    def run_next(self):
        _, _, _, action = self.next_step()
        if action:
            action()

    def suspend(self, fn):
        curses.def_prog_mode()
        curses.endwin()
        try:
            fn()
        except KeyboardInterrupt:
            pass
        finally:
            curses.reset_prog_mode()
            self.scr.refresh()
            self.data.slow_refresh(force=True)

    def open_selected(self):
        if self.focus == "waiting":
            items = self.waiting()
            if items:
                self.open_item(items[min(self.sel["waiting"], len(items) - 1)][0])
            else:
                self.say("nothing is waiting yet")
        elif self.focus == "team":
            team = self.team()
            if team:
                self.open_agent(team[min(self.sel["team"], len(team) - 1)])

    def key(self, k):
        n = {"waiting": len(self.waiting()), "team": len(self.team())}
        if k == "\t":
            self.focus = self.PANES[(self.PANES.index(self.focus) + 1) % 3]
        elif k == curses.KEY_BTAB:
            self.focus = self.PANES[(self.PANES.index(self.focus) - 1) % 3]
        elif k in (curses.KEY_UP, curses.KEY_DOWN):
            d = -1 if k == curses.KEY_UP else 1
            if self.focus == "feed":
                self.sel["feed"] = max(0, self.sel["feed"] - d)
            elif n[self.focus]:
                self.sel[self.focus] = max(0, min(n[self.focus] - 1, self.sel[self.focus] + d))
        elif k in ENTER:
            self.open_selected()
        elif k == "n":
            self.run_next()
        elif k == "t":
            self.add_task()
        elif k == "s":
            self.start_agents()
        elif k == "x":
            self.stop_agents()
        elif k == "a":
            self.add_agent()
        elif k == "p":
            self.post()
        elif k == "L":
            if self.focus == "team" and self.team():
                self.take_lead(self.team()[min(self.sel["team"], n["team"] - 1)])
            else:
                self.choose_lead()
        elif k == "r" and self.focus == "team" and self.team():
            self.restart(self.team()[min(self.sel["team"], n["team"] - 1)])
        elif k in ("/", ":"):
            self.palette()
        elif k == "?":
            self.help()
        elif k in ("q", "Q"):
            raise KeyboardInterrupt
        elif k == curses.KEY_RESIZE:
            pass
        elif isinstance(k, str) and k.isprintable():
            self.say(f"'{k}' does nothing here; the bottom line shows the keys, ? explains them")

    def loop(self):
        self.scr.timeout(500)
        self.data.refresh(force=True)
        self.data.slow_refresh(force=True)
        while True:
            try:
                self.data.slow_refresh()
                if self.data.refresh() or self.seen_ready is None:
                    self.notify()
                self.draw()
                self.scr.refresh()
                try:
                    k = read_key(self.scr, 500)
                except curses.error:
                    continue
                self.key(k)
            except KeyboardInterrupt:
                return
            except Exception as e:        # never end on a bug: say it and go on
                self.say(f"error: {type(e).__name__}: {e}", 1)


def attach_tmux():
    from .paths import ROOT, tmux_session_for
    session = tmux_session_for(ROOT)
    if subprocess.run(["tmux", "has-session", "-t", session], capture_output=True).returncode:
        input(f"The agents aren't running (tmux session {session}); s starts them. Enter returns. ")
        return
    print("Showing the agents' terminals. Ctrl-b d comes back here; Ctrl-b n / p switch windows.")
    time.sleep(1.2)
    if os.environ.get("TMUX"):
        subprocess.run(["tmux", "switch-client", "-t", session])
    else:
        subprocess.run(["tmux", "attach", "-t", session])


def console(cfg, me):
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")

    def main(scr):
        setup_colors()
        Console(scr, cfg, me).loop()
    curses.wrapper(main)


# ---------------------------------------------------------------- the project list

class Picker:
    def __init__(self, scr):
        self.sc = Screen(scr)
        self.scr = scr
        self.sel = 0
        self.items = []
        self.status, self.status_kind, self.status_at = "", 0, 0
        self.loaded = 0
        self.dlg = Dialogs(self.sc, scr, self.draw)

    def say(self, text, kind=0):
        self.status, self.status_kind, self.status_at = " ".join(str(text).split())[:300], kind, time.time()

    def load(self):
        from .sessions import rows
        self.items = rows()
        self.loaded = time.time()

    def draw(self):
        sc = self.sc
        h, w = sc.size
        self.scr.erase()
        sc.fill(0, curses.color_pair(BAR))
        sc.put(0, 1, "arpp", curses.color_pair(BAR) | curses.A_BOLD)
        sc.put(0, 6, f"·  your projects on this machine ({len(self.items)})", curses.color_pair(BAR))
        # NEXT
        if not self.items:
            lines, key, label = ["No projects yet: start one as its lead, or join someone's as an agent."], \
                "n", "new project"
        else:
            cur = self.items[self.sel]
            lines = [f"{Path(cur[0]).name}: " + ("its agents are running. Enter opens its console." if cur[2]
                     else "its agents are stopped. Enter opens its console, s starts them.")]
            key, label = "Enter", "open it"
        sc.put(1, 0, "╭─ NEXT " + "─" * (w - 9) + "╮", curses.color_pair(ACCENT))
        sc.put(1, 3, "NEXT", curses.color_pair(ACCENT) | curses.A_BOLD)
        sc.put(2, 0, "│", curses.color_pair(ACCENT))
        sc.put(2, 2, "➜ " + lines[0], curses.A_BOLD, w - len(label) - 14)
        kx = w - len(label) - len(key) - 6
        sc.put(2, kx, f" {key} ", curses.color_pair(BAR) | curses.A_BOLD)
        sc.put(2, kx + len(key) + 3, label, curses.color_pair(ACCENT) | curses.A_BOLD)
        sc.put(2, w - 1, "│", curses.color_pair(ACCENT))
        sc.put(3, 0, "╰" + "─" * (w - 2) + "╯", curses.color_pair(ACCENT))
        y = 5
        if not self.items:
            sc.put(y, 3, "n  start a new project", curses.A_BOLD)
            sc.put(y + 1, 6, "a few questions: the kind of work, the goal, the code, how a change is checked, the team",
                   curses.color_pair(DIM_PAIR))
            sc.put(y + 3, 3, "j  join someone's project as an agent", curses.A_BOLD)
            sc.put(y + 4, 6, "paste the `arpp connect ...` line its lead gave you (they get it with `arpp remote NAME`)",
                   curses.color_pair(DIM_PAIR))
        for i, (root, session, up, state, detail, entry) in enumerate(self.items):
            if y + 3 >= h - 2:
                break
            on = i == self.sel
            base = curses.color_pair(SEL) if on else 0
            for yy in range(y, y + 3):
                if on:
                    sc.fill(yy, base, 0, w)
            x = sc.put(y, 1, "➜ " if on else "  ", base | curses.A_BOLD)
            x = sc.put(y, x, "● " if up else "○ ", base | (0 if on else curses.color_pair(2 if up else DIM_PAIR)))
            x = sc.put(y, x, f"{Path(root).name:<24}", base | curses.A_BOLD)
            sc.put(y, x, state, base)
            sc.put(y + 1, 5, (detail + "  ·  " if detail else "") + root, base | (0 if on else curses.color_pair(DIM_PAIR)))
            if entry.get("goal"):
                sc.put(y + 2, 5, " ".join(entry["goal"].split()), base | (0 if on else curses.color_pair(DIM_PAIR)))
            y += 4
        if self.status and time.time() - self.status_at < 12:
            sc.put(h - 2, 1, self.status, curses.color_pair({1: 1, 2: 2}.get(self.status_kind, DIM_PAIR)) | curses.A_BOLD)
        sc.fill(h - 1, curses.color_pair(DIM_PAIR))
        keys = ([("Enter", "open"), ("s", "start"), ("x", "stop"), ("a", "show agents"), ("w", "watch")]
                if self.items else []) + [("n", "new project"), ("j", "join one")] + \
            ([("f", "forget")] if self.items else []) + [("q", "quit")]
        sc.keys(h - 1, 0, keys)
        with contextlib.suppress(curses.error):
            curses.curs_set(0)

    page = Console.page                   # the same scrollable view (it only needs sc and scr)

    def new_project(self):
        """The guided setup, as dialogs: the same questions as `arpp new`, then the project's console."""
        from .wizard import RUNTIMES
        d = self.dlg
        folder = d.text("New project  1/7", "Project folder (it holds the code, or will):",
                        str(Path.cwd() if (Path.cwd() / ".git").exists() else Path.home() / "new-project"),
                        help_="You are its lead: you set the goal and decide what is accepted.")
        if not folder:
            return
        root = Path(folder).expanduser()
        if (root / ".arpp").exists():
            self.say(f"{root} is already an arpp project", 1)
            return
        kind = d.choose("New project  2/7: what kind of work?", [
            ("tasks", "tasks", "a backlog of software tasks; a change is good when its check passes"),
            ("research", "research", "make a score better on test cases, measured by a scorer")], filter_=False)
        if not kind:
            return
        goal = d.text("New project  3/7", "The goal, in a sentence or two (agents read it every session):",
                      "Make the code in target/ do what its tests say.")
        if not goal:
            return
        subs = sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")) \
            if root.is_dir() else []
        target = d.choose("New project  4/7: where is the code the agents change?",
                          [(s, s + "/", "") for s in subs] + [("target", "target/", "a new, empty folder")],
                          new="new folder", help_="A folder inside the project; type a name for a new one.",
                          start=next((s for s in ("src", "target", "code") if s in subs), None))
        if not target:
            return
        flags = [str(root), "--kind", kind, "--goal", goal, "--target", target, "--yes"]
        if kind == "tasks":
            check = d.text("New project  5/7", "Command that checks a change (exit 0 = passing):",
                           "python3 -m unittest discover -q", help_="It runs inside a copy of the code folder.")
            if not check:
                return
            flags += ["--check", check]
        else:
            ev = d.text("New project  5/7", "Scorer command:", "python3 evaluate.py",
                        help_="arpp adds --candidate DIR --fixtures a,b --seed N; its last line must be JSON\n"
                              '{"scores": {"case1": 12.3}, "errors": []}')
            direction = ev and d.choose("Is a lower or a higher score better?", [
                ("minimize", "lower is better", "time, length, error"), ("maximize", "higher is better", "accuracy")],
                filter_=False)
            dev = direction and d.text("New project  5/7", "Test cases the agents score on (comma-separated):",
                                       "case1,case2,case3")
            if not dev:
                return
            hold = d.text("New project  5/7", "Held-out cases, scored only at accept (Enter for none):", "")
            flags += ["--evaluate", ev, "--direction", direction, "--dev", dev] + (["--holdout", hold] if hold else [])
        workers = d.choose("New project  6/7: how many " + ("developers?" if kind == "tasks" else "researchers?"),
                           [(str(n), str(n), "") for n in (1, 2, 3, 4, 6)], filter_=False, start="2")
        reviewer = workers and d.choose("A reviewer that must approve every change?", [
            ("yes", "yes", "safer, slower"), ("no", "no", "faster")], filter_=False)
        runtime = reviewer and d.choose("New project  7/7: which agent CLI runs them?",
                                        [(r, r, desc) for r, desc in RUNTIMES.items()], filter_=False)
        if not runtime:
            return
        flags += ["--workers", workers, "--reviewer" if reviewer == "yes" else "--no-reviewer", "--runtime", runtime]
        if not d.confirm("Create it", f"{root}\n{kind}: {goal[:70]}\ncode in {target}/ · {workers} "
                                      f"{'developers' if kind == 'tasks' else 'researchers'}"
                                      f"{' + a reviewer' if reviewer == 'yes' else ''} · {runtime}", "create"):
            return
        from .wizard import new_project
        _, out = capture(new_project, flags)
        import re
        rows = [re.sub(r"\x1b\[[0-9;]*m", "", x) for x in out.splitlines()]
        self.page(f"new project · {root.name}", rows, keys=[("c", "open its console")])
        self.load()
        if (root / ".arpp").exists() and d.confirm("Open it", f"Open {root.name}'s console now?", "open"):
            from . import sessions
            self.outside(lambda: sessions.arpp_in(str(root), "console"))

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

    def loop(self):
        from . import sessions
        self.load()
        while True:
            try:
                if time.time() - self.loaded > 5:
                    self.load()
                self.sel = max(0, min(self.sel, len(self.items) - 1))
                self.draw()
                self.scr.refresh()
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
                    self.new_project()
                elif k == "j":
                    line = self.dlg.text("Join a project", "Paste the `arpp connect ...` line from its lead:",
                                         help_="The lead gets it with `arpp remote <your name>`.")
                    if line:
                        folder = self.dlg.text("Join a project", "Folder for your copy (Enter: a new one in your home):")
                        if folder is not None:
                            self.outside(lambda: sessions.join_project(line, folder or None))
                elif cur and k in ENTER:
                    self.outside(lambda: sessions.arpp_in(cur[0], "console"))
                elif cur and k == "s":
                    _, out = capture(sessions.start, cur[0])
                    self.say(out.strip().splitlines()[-1] if out.strip() else "started", 2)
                    self.load()
                elif cur and k == "x":
                    if self.dlg.confirm("Stop", f"Stop the agents of {Path(cur[0]).name}? Their work is kept.", "stop"):
                        _, out = capture(sessions.stop, cur[0], cur[1])
                        self.say(out.strip().splitlines()[0] if out.strip() else "stopped", 2)
                        self.load()
                elif cur and k == "a":
                    self.outside(lambda: sessions.attach(cur[1]))
                elif cur and k == "w":
                    self.outside(lambda: sessions.arpp_in(cur[0], "watch"))
                elif cur and k == "f":
                    if self.dlg.confirm("Forget", f"Take {Path(cur[0]).name} off this list? Its files stay.", "forget"):
                        reg = sessions.load()
                        reg.pop(cur[0], None)
                        sessions.save(reg)
                        self.say(f"forgot {cur[0]}", 2)
                        self.load()
                elif isinstance(k, str) and k.isprintable():
                    self.say(f"'{k}' does nothing here; the bottom line shows the keys")
            except KeyboardInterrupt:
                return
            except Exception as e:
                self.say(f"error: {type(e).__name__}: {e}", 1)


def picker():
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")

    def main(scr):
        setup_colors()
        Picker(scr).loop()
    curses.wrapper(main)
