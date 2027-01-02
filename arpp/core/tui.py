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
     Enter open  s start  m start/stop multiple agents  / more  ? help  Esc quit

Nothing that goes wrong ends it: errors land in the status line. Commands run in-process with
their output captured. Used only on a real terminal; otherwise the line console runs.
"""
import contextlib
import curses

from . import clis, runners
from .idle import idle_since
from .models import NOTHING, effort_of, runs_nothing
from .onboarding import tmux_close
import io
import json
import locale
import os
import re
import subprocess
import time
import traceback
import zlib
from pathlib import Path

ANSI = {31: 1, 32: 2, 33: 3, 34: 4, 35: 5, 36: 6, 91: 1, 92: 2, 93: 3, 95: 5, 96: 6}
ACCENT, DIM_PAIR, BAR, SEL, KEY, BOX, ADDED, REMOVED, FILEBAR = 7, 8, 9, 10, 11, 12, 13, 14, 15
BOX_ACC, BOX_DIM, BOX_OK, BOX_BAD = 16, 17, 18, 19      # colours on a dialog's background
# how urgent something is: (colour pair, banner title). stuck = nothing moves until you act.
MOOD = {"stuck": (1, "STALLED · needs you"), "you": (7, "YOUR TURN"), "ok": (2, "ALL GOOD"), "idle": (1, "STOPPED")}
TWIN = 20                                 # pair n + TWIN looks exactly like pair n (see setup_colors)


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
    # Twins: the same colours under another pair number. Runs of one character alternate between a pair
    # and its twin, so curses never sends them as "repeat this character" (REP), which old ncurses
    # (macOS ships 6.0 from 2015) gets wrong for multi-byte characters (lines vanish and everything after
    # them shifts) and some terminals don't support at all.
    curses.init_pair(ADDED, 255 if rich else curses.COLOR_BLACK, 22 if rich else curses.COLOR_GREEN)
    curses.init_pair(REMOVED, 255 if rich else curses.COLOR_BLACK, 52 if rich else curses.COLOR_RED)
    curses.init_pair(FILEBAR, 255 if rich else curses.COLOR_BLACK, 238 if rich else curses.COLOR_WHITE)
    box_bg = 236 if rich else curses.COLOR_BLACK
    curses.init_pair(BOX_ACC, orange, box_bg)
    curses.init_pair(BOX_DIM, 245 if rich else curses.COLOR_WHITE, box_bg)
    curses.init_pair(BOX_OK, 114 if rich else curses.COLOR_GREEN, box_bg)
    curses.init_pair(BOX_BAD, 203 if rich else curses.COLOR_RED, box_bg)
    curses.init_pair(TWIN, -1, -1)
    for pair in range(1, BOX_BAD + 1):
        fg, bg = curses.pair_content(pair)
        curses.init_pair(pair + TWIN, fg, bg)


def agent_pair(name):
    return [5, 6, 4, 3][zlib.crc32(name.split("/")[0].encode()) % 4]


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
        twin = (attr & ~curses.A_COLOR) | curses.color_pair(curses.pair_number(attr) + TWIN) if curses.has_colors() else attr
        with contextlib.suppress(curses.error):
            if True:                      # repeated characters alternate with the twin pair: never REP
                start = i = 0
                while i < len(text):
                    j = i
                    while j < len(text) and text[j] == text[i]:
                        j += 1
                    if j - i > 1:
                        if start < i:
                            self.scr.addstr(y, x + start, text[start:i], attr)
                        for n in range(i, j):
                            self.scr.addstr(y, x + n, text[n], twin if (n - i) % 2 else attr)
                        start = j
                    i = j
                if start < len(text):
                    self.scr.addstr(y, x + start, text[start:], attr)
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

    def topbar(self, left, right=""):
        self.fill(0, curses.color_pair(BAR))
        self.put(0, 1, left, curses.color_pair(BAR) | curses.A_BOLD, self.size[1] // 2)
        if right:
            self.put(0, self.size[1] - len(right) - 3, f" {right} ", curses.color_pair(BAR) | curses.A_BOLD)

    def banner(self, mood, text, key=None, label="", title=None, max_lines=3):
        """The box at the top that says what needs you, coloured by `mood` (see MOOD), with its key.
        Returns the first free row below it."""
        h, w = self.size
        col, name = MOOD[mood]
        loud = mood in ("stuck", "idle")
        frame = curses.color_pair(col) | (curses.A_BOLD if loud else 0)
        hint = f" {key} " if key else ""
        room = w - 7 - (len(hint) + len(label) + 3 if key else 0)
        lines = wrap(text, room)[:max_lines]
        self.put(1, 0, "╭─" + "─" * (w - 3) + "╮", frame)
        self.put(1, 2, f" {title or name} ", curses.color_pair(col) | curses.A_BOLD
                 | (curses.A_REVERSE if mood != "you" else 0))
        for i, ln in enumerate(lines):
            self.put(2 + i, 0, "│", frame)
            self.put(2 + i, w - 1, "│", frame)
            self.put(2 + i, 2, ("➜ " if i == 0 else "  ") + ln, curses.A_BOLD, room + 2)
        if key:
            kx = w - 3 - len(hint) - len(label) - 1
            self.put(2, kx, hint, curses.color_pair(KEY) | curses.A_BOLD)
            self.put(2, kx + len(hint) + 1, label, curses.color_pair(col) | curses.A_BOLD)
        self.put(2 + len(lines), 0, "╰" + "─" * (w - 2) + "╯", frame)
        return 4 + len(lines)

    def box(self, height, width, title=""):
        """A centred box; returns (top, left, height, width) of its inside."""
        h, w = self.size
        width, height = min(width, w - 8), min(height, h - 4)
        top, left = max(2, (h - height) // 2), max(4, (w - width) // 2)
        edge, fill = curses.color_pair(BOX_DIM), curses.color_pair(BOX)
        self.put(top - 2, left - 3, "╭" + "─" * (width + 4) + "╮", edge)
        for y in range(top - 1, top + height + 1):           # a blank row above and below, two columns aside
            self.put(y, left - 3, "│", edge)
            self.put(y, left - 2, " " * (width + 4), fill)
            self.put(y, left + width + 2, "│", edge)
        self.put(top + height + 1, left - 3, "╰" + "─" * (width + 4) + "╯", edge)
        if title:
            self.put(top - 2, left - 1, f" {title} ", curses.color_pair(BOX_ACC) | curses.A_BOLD)
        return top, left, height, width


ESCAPES = {"A": curses.KEY_UP, "B": curses.KEY_DOWN, "C": curses.KEY_RIGHT, "D": curses.KEY_LEFT,
           "Z": curses.KEY_BTAB, "H": curses.KEY_HOME, "F": curses.KEY_END}


def tung_on():
    """The dancer is a secret: off until you type /tung in the command bar (it remembers, for you)."""
    from .paths import HOME
    try:
        return json.loads((HOME / "console.json").read_text()).get("tung", False)
    except (OSError, ValueError):
        return False


def set_tung(on):
    from .paths import HOME
    f = HOME / "console.json"
    try:
        data = json.loads(f.read_text())
    except (OSError, ValueError):
        data = {}
    data["tung"] = on
    HOME.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data))


def usage_ago(ts):
    s = time.time() - float(ts)
    return f"{s / 60:.0f} min ago" if s < 3600 else f"{s / 3600:.0f} h ago" if s < 86400 else f"{s / 86400:.0f} days ago"


def name_slug(text):
    """A typed name as arpp names go: letters, digits, - and _; spaces become -."""
    import re
    return re.sub(r"-{2,}", "-", re.sub(r"[^A-Za-z0-9_-]", "", re.sub(r"\s+", "-", text.strip()))).strip("-")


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


TICK = 330                                 # ms between screen updates (also the dancer's beat)
ENTER = ("\n", "\r", curses.KEY_ENTER)
BACKSPACE = (curses.KEY_BACKSPACE, "\x7f", "\b")


# ---------------------------------------------------------------- dialogs

def gap_text(delta):
    s = delta.total_seconds()
    span = f"{s / 3600:.0f}h" if s < 86400 else f"{s / 86400:.0f}d"
    return f"· · ·  {span} later"


QUIET_KINDS = {"join", "connected", "rebase", "read", "assign", "spawn", "eval_start", "resumed", "idea"}


def feed_weight(ev, color):
    """("loud" | "normal" | "quiet", curses attributes) for a feed line: what matters most stands out,
    bookkeeping steps back."""
    k = ev["kind"]
    if k == "accept":
        return "loud", curses.color_pair(3) | curses.A_BOLD | curses.A_REVERSE
    if k == "stalled":
        return "loud", curses.color_pair(1) | curses.A_BOLD | curses.A_REVERSE
    if k in ("lease", "succession") or (k == "msg" and ev["agent"] == "human"):
        return "normal", curses.color_pair(3) | curses.A_BOLD
    if k == "reject" or (k == "review" and ev.get("verdict") == "changes"):
        return "normal", curses.color_pair(1)
    if k == "handoff":
        return "normal", curses.color_pair(6) | curses.A_BOLD
    if k in QUIET_KINDS or k == "msg" or color == 2:
        return "quiet", curses.color_pair(DIM_PAIR)
    return "normal", 0


def log_error():
    """The traceback of an error the console survived, for a bug report."""
    import traceback
    from .paths import HOME
    with contextlib.suppress(OSError):
        HOME.mkdir(parents=True, exist_ok=True)
        with open(HOME / "console-errors.log", "a") as f:
            f.write(time.strftime("── %Y-%m-%d %H:%M:%S\n") + traceback.format_exc() + "\n")


def clip(text, width):
    """text cut to width, with … where it was cut."""
    return text if len(text) <= width else text[:max(0, width - 1)] + "…"


def wrap(text, width):
    """Lines of `text` (which may hold newlines) wrapped to `width`, so nothing runs off a box."""
    import textwrap
    out = []
    for para in str(text).split("\n"):
        out += textwrap.wrap(para, max(10, width), break_long_words=True, break_on_hyphens=False) or [""]
    return out


def steps(*fns, state=None):
    """Run dialog steps in order; each takes the state dict and returns True (next), None (Esc: back one;
    from the first step it cancels), False (ask again) or "skip" (doesn't apply: keep going the same
    way). Returns the state, or None when cancelled."""
    state = {} if state is None else state
    i, way = 0, 1
    while 0 <= i < len(fns):
        r = fns[i](state)
        if r is False:
            continue
        way = way if r == "skip" else (1 if r else -1)
        i += way
    return state if i >= len(fns) else None


def outside(scr, fn):
    """Leave the full screen for `fn` (a login, an agent's program, a question), then bring it back."""
    curses.def_prog_mode()
    curses.endwin()
    try:
        fn()
    except KeyboardInterrupt:
        pass
    finally:
        curses.reset_prog_mode()
        scr.refresh()


LIST_KEYS = [("Enter", "open"), ("↑↓ PgUp PgDn", "select"), ("Esc", "back")]


class Dialogs:
    """Small centred dialogs; each waits for its answer (Esc → None). Esc always closes just the one box:
    a flow of several dialogs runs them through steps(), so Esc goes back one step, and a view that opens
    a dialog shows itself again afterwards. tests/test_text.py checks that every flow does."""

    def __init__(self, sc, scr, backdrop):
        self.sc, self.scr, self.backdrop = sc, scr, backdrop

    def _wait(self, draw):
        self.scr.timeout(-1)
        self.scr.redrawwin()              # repaint everything: curses' idea of the screen can drift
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
            self.scr.redrawwin()
            self.scr.timeout(TICK)

    def text(self, title, label, default="", help_="", secret=False):
        value = default

        def draw():
            width = min(self.sc.size[1] - 8, max(64, len(title) + 6, len(label) + 2,
                                                   *(len(x) + 2 for x in help_.split("\n"))))
            lines = wrap(help_, width) if help_ else []
            heads = wrap(label, width)
            top, left, _, w = self.sc.box(2 + len(lines) + len(heads), width, title)
            attr = curses.color_pair(BOX)
            for i, ln in enumerate(lines):
                self.sc.put(top + i, left, ln, attr | curses.A_DIM, w)
            y = top + len(lines)
            for i, ln in enumerate(heads):
                self.sc.put(y + i, left, ln, attr | curses.A_BOLD, w)
            y += len(heads) - 1
            self.sc.put(y + 1, left, " " * w, curses.color_pair(SEL))
            shown = ("•" * len(value) if secret else value)[-(w - 1):]
            self.sc.put(y + 1, left, shown, curses.color_pair(SEL))
            self.sc.put(y + 2, left, "Enter ok · Esc cancel", attr | curses.A_DIM, w)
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

    def name(self, title, label, default="", help_=""):
        """A name for an agent, a sub-team or a person: what is typed, with spaces turned into "-" and
        anything else a name can't hold left out ("console ui" -> "console-ui"). None: cancelled."""
        value = self.text(title, label, default, help_)
        return None if value is None else name_slug(value)

    def editor(self, title, help_="", text="", head="Title", body="Details"):
        """A small form: a one-line title and optional details. Only Enter, Tab and Esc:
        in the title Enter saves and Tab goes to the details; in the details Enter is a new line and Tab
        goes to Save, then "Edit in vim" (your $EDITOR; also Ctrl-E); Esc goes back (→ None).
        → "title\ndetails"."""
        first, _, rest = text.partition("\n")
        name, tc = first, len(first)
        lines = rest.split("\n") if rest else [""]
        r, c = len(lines) - 1, len(lines[-1])
        focus = "title"
        rows, top_line = 7, 0

        def external():
            import shlex
            import shutil as sh
            cmd = os.environ.get("VISUAL") or os.environ.get("EDITOR") or ("vim" if sh.which("vim") else "vi")
            return shlex.split(cmd)

        def in_editor():
            """The details in your editor. Lines starting with # are left out (like a git commit message).
            If the editor fails or exits with an error (vim :cq), nothing changes."""
            import tempfile
            tool = Path(external()[0]).name
            how = (["# Save and come back: Esc, then :wq and Enter.", "# Come back without changes: Esc, then :q! and Enter."]
                   if tool in ("vim", "vi", "nvim") else [f"# Save and close {tool} to come back."])
            head_lines = [f"# {title}: {head} = {name or '(not set yet)'}", f"# Write the {body.lower()} below.",
                          *how, "# Lines starting with # are left out.", ""]
            with tempfile.NamedTemporaryFile("w+", suffix=".md", delete=False) as tmp:
                tmp.write("\n".join(head_lines + lines) + "\n")
            done = []
            try:
                outside(self.scr, lambda: done.append(subprocess.run([*external(), tmp.name]).returncode == 0))
                text = Path(tmp.name).read_text()
                return [x for x in text.rstrip("\n").split("\n") if not x.startswith("#")] if done == [True] else None
            except (OSError, ValueError):
                return None
            finally:
                Path(tmp.name).unlink(missing_ok=True)
                with contextlib.suppress(curses.error):
                    curses.curs_set(0)
                self.scr.clear()
                self.scr.refresh()

        def draw():
            nonlocal top_line
            width = min(self.sc.size[1] - 10, 90)
            helps = wrap(help_, width) if help_ else []
            top, left, _, w = self.sc.box(len(helps) + rows + 7, width, title)
            dim = curses.color_pair(BOX_DIM)
            field, cursor = curses.color_pair(SEL), curses.color_pair(BAR) | curses.A_BOLD
            y = top
            for ln in helps:
                self.sc.put(y, left, ln, dim, w)
                y += 1
            y += 1 if helps else 0
            # the title
            self.sc.put(y, left, head, (curses.color_pair(BOX_ACC) if focus == "title" else dim) | curses.A_BOLD)
            y += 1
            self.sc.put(y, left, " " * w, field)
            shown = name[max(0, tc - w + 2):]
            self.sc.put(y, left, shown, field | curses.A_BOLD, w)
            at = None
            if focus == "title":
                at = (y, left + min(tc, w - 2))
                self.sc.put(*at, name[tc:tc + 1] or " ", cursor)
            y += 2
            # the details
            self.sc.put(y, left, body, (curses.color_pair(BOX_ACC) if focus == "body" else dim) | curses.A_BOLD)
            self.sc.put(y, left + len(body) + 1, "(optional)", dim)
            y += 1
            vis = [(i, s0) for i, ln in enumerate(lines) for s0 in range(0, len(ln) + 1, w - 1)]
            cur = next(j for j, (i, s0) in enumerate(vis) if i == r and s0 <= c < s0 + (w - 1))
            top_line = min(max(top_line, cur - rows + 1), cur)
            for j in range(rows):
                self.sc.put(y + j, left, " " * w, curses.color_pair(KEY) if focus == "body" else field)
            for j, (i, s0) in enumerate(vis[top_line:top_line + rows]):
                self.sc.put(y + j, left, lines[i][s0:s0 + w - 1], curses.color_pair(KEY) if focus == "body" else field, w)
            if focus == "body":
                at = (y + cur - top_line, left + (c - vis[cur][1]))
                self.sc.put(*at, lines[r][c:c + 1] or " ", cursor)
            y += rows + 1
            # Save, and the keys that work where you are
            tool = Path(external()[0]).name
            x = self.sc.put(y, left, " Save ", (cursor if focus == "save" else curses.color_pair(KEY) | curses.A_BOLD))
            x = self.sc.put(y, x + 2, f" Edit in {tool} ", (cursor if focus == "vim" else curses.color_pair(KEY)
                                                            | curses.A_BOLD))
            hints = {"title": "Enter saves · Tab: details · Esc back",
                     "body": "Enter: new line · Tab: Save · Ctrl-E: " + tool + " · Esc back",
                     "save": "Enter saves · Tab: next · Esc back",
                     "vim": f"Enter opens the details in {tool} · Esc back"}[focus]
            self.sc.put(y, x + 3, hints, dim, left + w - x - 3)
            return at
        order = ["title", "body", "save", "vim"]
        for k in self._wait(draw):
            if k == "\x1b":
                return None
            if k in ("\t", curses.KEY_BTAB):
                focus = order[(order.index(focus) + (1 if k == "\t" else -1)) % len(order)]
                continue
            if (k in ENTER and focus == "vim") or k == "\x05":
                got = in_editor()
                if got is not None:
                    while got and not got[0].strip():
                        got.pop(0)
                    lines = got or [""]
                    r, c = len(lines) - 1, len(lines[-1])
                focus = "body"
                continue
            done = k in ENTER and focus in ("title", "save")
            if done:
                if not name.strip():
                    focus = "title"
                    continue
                details = "\n".join(x.rstrip() for x in lines).strip()
                return name.strip() + ("\n" + details if details else "")
            if focus == "title":
                if k in BACKSPACE and tc:
                    name, tc = name[:tc - 1] + name[tc:], tc - 1
                elif k == curses.KEY_LEFT:
                    tc = max(0, tc - 1)
                elif k == curses.KEY_RIGHT:
                    tc = min(len(name), tc + 1)
                elif k in (curses.KEY_HOME, "\x01"):
                    tc = 0
                elif k == curses.KEY_END:
                    tc = len(name)
                elif k == curses.KEY_DOWN:
                    focus = "body"
                elif isinstance(k, str) and k.isprintable():
                    name, tc = name[:tc] + k + name[tc:], tc + len(k)
                continue
            if focus in ("save", "vim"):
                if k == curses.KEY_UP:
                    focus = "body"
                elif k in (curses.KEY_LEFT, curses.KEY_RIGHT):
                    focus = "vim" if focus == "save" else "save"
                continue
            # the details
            if k in ENTER:
                lines[r:r + 1] = [lines[r][:c], lines[r][c:]]
                r, c = r + 1, 0
            elif k in BACKSPACE:
                if c:
                    lines[r], c = lines[r][:c - 1] + lines[r][c:], c - 1
                elif r:
                    c = len(lines[r - 1])
                    lines[r - 1:r + 1] = [lines[r - 1] + lines[r]]
                    r -= 1
            elif k == curses.KEY_UP:
                if r:
                    r, c = r - 1, min(c, len(lines[r - 1]))
                else:
                    focus = "title"
            elif k == curses.KEY_DOWN:
                if r < len(lines) - 1:
                    r, c = r + 1, min(c, len(lines[r + 1]))
                else:
                    focus = "save"
            elif k == curses.KEY_LEFT:
                if c:
                    c -= 1
                elif r:
                    r, c = r - 1, len(lines[r - 1])
            elif k == curses.KEY_RIGHT:
                if c < len(lines[r]):
                    c += 1
                elif r < len(lines) - 1:
                    r, c = r + 1, 0
            elif k in (curses.KEY_HOME, "\x01"):
                c = 0
            elif k == curses.KEY_END:
                c = len(lines[r])
            elif isinstance(k, str) and k.isprintable():
                lines[r], c = lines[r][:c] + k + lines[r][c:], c + len(k)

    def new_file(self, root, typed=""):
        """Write a new .md file in `root` with the form; → its name, or None."""
        typed = typed.strip()
        name = typed if typed.endswith((".md", ".txt")) else (typed + ".md" if typed else "GOAL.md")
        n = 2
        while (root / name).exists():
            name, n = f"{Path(name).stem.rsplit('-', 1)[0]}-{n}{Path(name).suffix}", n + 1
        text = self.editor(f"New file: {name}", f"Saved as {root.name}/{name}.", head="Heading",
                               body="What it should do, and how to tell it works")
        if not text:
            return None
        first, _, rest = text.partition("\n")
        (root / name).write_text(f"# {first.lstrip('# ')}\n\n{rest.strip()}\n")
        return name

    def choose(self, title, options, help_="", filter_=True, start=None, new=None, back=None):
        """options: [(value, label, description)]. Typing filters (when filter_), best matches first.
        start: the value to select first. new: a label like "new area": Enter on a query that matches
        nothing returns the query itself."""
        sel, query = next((i for i, o in enumerate(options) if o[0] == start), 0), ""
        width = min(self.sc.size[1] - 8, 100, max([len(lbl) + len(desc or "") + 6 for _, lbl, desc in options]
                                                   + [40, len(title) + 6, *(len(x) + 2 for x in help_.split("\n"))]))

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
            helps = wrap(help_, width) if help_ else []
            rows = max(1, min(rows, self.sc.size[0] - 8 - len(helps)))
            top, left, _, w = self.sc.box(rows + 3 + len(helps), width, title)
            attr = curses.color_pair(BOX)
            y = top
            for ln in helps:
                self.sc.put(y, left, ln, attr | curses.A_DIM, w)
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
                x = self.sc.put(y + i, left, ("➜ " if on else "  ") + lbl, a | curses.A_BOLD, w)
                if desc:
                    self.sc.put(y + i, x + 2, desc, a | (0 if on else curses.A_DIM), left + w - x - 2)
            if not items:
                self.sc.put(y, left, f"  Enter: {new} \"{query}\"" if new and query else "  nothing matches",
                            attr | (curses.A_BOLD if new and query else curses.A_DIM))
            self.sc.put(y + rows + 1, left, "↑↓ choose · Enter ok · Esc cancel", attr | curses.A_DIM)
            return (top + len(helps), left + 2 + len(query)) if filter_ else None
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
            elif back and k == curses.KEY_LEFT:
                return back
            elif back and k == curses.KEY_RIGHT and items:
                return items[sel][0]
            elif filter_ and k in BACKSPACE:
                query, sel = query[:-1], 0
            elif filter_ and isinstance(k, str) and k.isprintable():
                query, sel = query + k, 0

    def folder(self, title, start, help_=""):
        """Browse to a folder: Enter goes into one, ← goes up; "use this folder" picks it. → Path or None."""
        here = Path(start).expanduser()
        while not here.is_dir():
            here = here.parent
        while True:
            try:
                subs = sorted((p for p in here.iterdir() if p.is_dir() and not p.name.startswith(".")),
                              key=lambda p: p.name.lower())
            except OSError:
                subs = []
            opts = [("use", f"✓ use {here}", ""), ("new", "+ a new folder here ...", ""),
                    ("up", "↑ up to " + str(here.parent), "")] + [(str(p), p.name + "/", "") for p in subs]
            pick = self.choose(title, opts, help_=help_ or "Enter opens a folder · ← goes up · type to filter",
                               back="up")
            if pick is None:
                return None
            if pick == "use":
                return here
            if pick == "up":
                here = here.parent
            elif pick == "new":
                name = self.text(title, f"Name of the new folder in {here}:")
                if name:
                    try:
                        (here / name).mkdir(parents=True, exist_ok=True)
                        here = here / name
                    except OSError as e:
                        self.confirm("Can't make it", str(e), "ok")
            else:
                here = Path(pick)

    def files(self, title, root, preselect=(), help_="", new=""):
        """Tick files under root (Space ticks, Enter is done). → [relative paths] or None. new: a label
        for a first row that writes a new file; Enter on it → ("new", what was typed in the filter)."""
        root = Path(root)
        skip = {".git", ".arpp", "work", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}
        found = []
        for p in sorted(root.rglob("*")):
            rel = p.relative_to(root)
            if any(part in skip or part.startswith(".") for part in rel.parts) or not p.is_file():
                continue
            if len(rel.parts) > 4 or p.stat().st_size > 2_000_000:
                continue
            found.append(str(rel))
            if len(found) >= 400:
                break
        chosen = {x for x in found if x in preselect}
        sel, query = (1 if new and chosen else 0), ""

        NEW = "\x00new"

        def shown():
            return ([NEW] if new else []) + ([x for x in found if query.lower() in x.lower()] if query else found)

        def draw():
            items = shown()
            width = min(self.sc.size[1] - 8, max(60, len(title) + 6, len(help_) + 2,
                                                   *(len(x) + 8 for x in items[:50] or [""])))
            rows = min(len(items), max(3, self.sc.size[0] - 12)) or 1
            top, left, _, w = self.sc.box(rows + 4, width, title)
            attr = curses.color_pair(BOX)
            self.sc.put(top, left, help_ or "Space ticks a file · Enter is done · type to filter", attr | curses.A_DIM, w)
            self.sc.put(top + 1, left, "› " + query, attr | curses.A_BOLD, w)
            start = max(0, min(sel, len(items) - 1) - rows + 1)
            for i, name in enumerate(items[start:start + rows]):
                on = start + i == sel
                a = curses.color_pair(SEL) if on else attr
                self.sc.put(top + 2 + i, left, " " * w, a)
                if name == NEW:
                    self.sc.put(top + 2 + i, left, f" +  {new}" + (f" ({query})" if query else ""),
                                a | curses.A_BOLD | (0 if on else curses.color_pair(BOX_ACC)), w)
                    continue
                self.sc.put(top + 2 + i, left, ("[x] " if name in chosen else "[ ] ") + name,
                            a | (curses.A_BOLD if name in chosen else 0), w)
            if not items:
                self.sc.put(top + 2, left, "  no files match", attr | curses.A_DIM, w)
            self.sc.put(top + 3 + rows, left, f"{len(chosen)} ticked · Space tick · Enter done · Esc cancel",
                        attr | curses.A_DIM, w)
            return None
        for k in self._wait(draw):
            items = shown()
            if k == "\x1b":
                return None
            if k in ENTER:
                if items and items[min(sel, len(items) - 1)] == NEW:
                    return ("new", query)
                return sorted(chosen)
            if k == " " and items and items[min(sel, len(items) - 1)] != NEW:
                name = items[min(sel, len(items) - 1)]
                chosen.symmetric_difference_update({name})
            elif k == curses.KEY_UP:
                sel = max(0, sel - 1)
            elif k == curses.KEY_DOWN:
                sel = min(len(items) - 1, sel + 1)
            elif k in BACKSPACE:
                query, sel = query[:-1], 0
            elif isinstance(k, str) and k.isprintable():
                query, sel = query + k, 0

    def ticks(self, title, items, preselect=None, help_="", yes="ok"):
        """A checklist: items [(value, label, note)], all ticked unless `preselect` says otherwise.
        Space ticks, a ticks all or none, Enter is done (→ [values]), Esc goes back (→ None)."""
        chosen = {v for v, _, _ in items} if preselect is None else set(preselect)
        sel = 0

        def draw():
            width = min(self.sc.size[1] - 10, max(68, len(title) + 6, *(len(lbl) + len(note) + 12
                                                                         for _, lbl, note in items)))
            helps = wrap(help_, width) if help_ else []
            top, left, _, w = self.sc.box(len(helps) + len(items) + 3, width, title)
            attr = curses.color_pair(BOX)
            y = top
            for ln in helps:
                self.sc.put(y, left, ln, curses.color_pair(BOX_DIM), w)
                y += 1
            y += 1 if helps else 0
            for i, (v, lbl, note) in enumerate(items):
                on = i == sel
                a = curses.color_pair(SEL) if on else attr
                self.sc.put(y + i, left, " " * w, a)
                x = self.sc.put(y + i, left, ("[x] " if v in chosen else "[ ] "), a | curses.A_BOLD)
                x = self.sc.put(y + i, x, lbl, a | (curses.A_BOLD if v in chosen else 0), w - x + left)
                if note:
                    self.sc.put(y + i, x + 2, note, a if on else curses.color_pair(BOX_DIM), left + w - x - 2)
            y += len(items) + 1
            x = self.sc.put(y, left, f" Enter {yes} ", curses.color_pair(BAR) | curses.A_BOLD)
            self.sc.put(y, x + 2, f"{len(chosen)} of {len(items)} ticked · Space ticks · a all/none · Esc back",
                        curses.color_pair(BOX_DIM), left + w - x - 2)
            return None
        for k in self._wait(draw):
            if k == "\x1b":
                return None
            if k in ENTER:
                return [v for v, _, _ in items if v in chosen]
            if k == " " and items:
                chosen.symmetric_difference_update({items[sel][0]})
            elif k == "a":
                chosen = set() if len(chosen) == len(items) else {v for v, _, _ in items}
            elif k == curses.KEY_UP:
                sel = max(0, sel - 1)
            elif k == curses.KEY_DOWN:
                sel = min(len(items) - 1, sel + 1)

    def table(self, title, intro, header, rows, notes="", yes="yes"):
        """Confirm, showing rows in aligned columns. rows: [[(text, colour pair), ...]]. → True / False."""
        def draw():
            cols = [max(len(c[0]) for c in col) for col in zip(header, *[[(c, 0) if isinstance(c, str) else c
                                                                          for c in r] for r in rows])]
            want = sum(cols) + 3 * (len(cols) - 1)
            width = min(self.sc.size[1] - 10, max(56, want, len(title) + 6))
            top_lines, foot = wrap(intro, width), wrap(notes, width) if notes else []
            height = len(top_lines) + 1 + 1 + len(rows) + (1 + len(foot) if foot else 0) + 2
            top, left, _, w = self.sc.box(height, width, title)
            y = top
            for ln in top_lines:
                self.sc.put(y, left, ln, curses.color_pair(BOX), w)
                y += 1
            y += 1
            x = left
            for (text, _), cw in zip(header, cols):
                self.sc.put(y, x, text, curses.color_pair(BOX_DIM) | curses.A_BOLD, left + w - x)
                x += cw + 3
            y += 1
            for r in rows:
                x = left
                for (text, pair), cw in zip(r, cols):
                    self.sc.put(y, x, text, curses.color_pair(pair or BOX) | (curses.A_BOLD if pair == BOX_ACC
                                                                             else 0), max(0, left + w - x))
                    x += cw + 3
                y += 1
            if foot:
                y += 1
                for ln in foot:
                    self.sc.put(y, left, ln, curses.color_pair(BOX_DIM), w)
                    y += 1
            y += 1
            x = self.sc.put(y, left, f" Enter {yes} ", curses.color_pair(BAR) | curses.A_BOLD)
            self.sc.put(y, x + 2, " Esc cancel ", curses.color_pair(KEY))
            return None
        for k in self._wait(draw):
            if k in ENTER or k in ("y", "Y"):
                return True
            if k in ("\x1b", "n", "N"):
                return False

    def confirm(self, title, message, yes="yes"):
        def draw():
            width = min(self.sc.size[1] - 8, max(50, *(len(x) + 2 for x in message.split("\n"))))
            lines = wrap(message, width)
            top, left, _, w = self.sc.box(len(lines) + 2, width, title)
            attr = curses.color_pair(BOX)
            for i, ln in enumerate(lines):
                self.sc.put(top + i, left, ln, attr, w)
            x = self.sc.put(top + len(lines) + 1, left, f" Enter {yes} ", curses.color_pair(BAR) | curses.A_BOLD)
            self.sc.put(top + len(lines) + 1, x + 2, " Esc cancel ", curses.color_pair(KEY))
            return None
        for k in self._wait(draw):
            if k in ENTER or k in ("y", "Y"):
                return True
            if k in ("\x1b", "n", "N"):
                return False


# ---------------------------------------------------------------- data

class Data:
    """The project as the console shows it, reloaded when the ledger grows."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.offset = -1
        self.checked = 0
        self.cfg_at = self.cfg_changed()
        self.s, self.evs = None, []
        self.server_up = self.agents_up = False
        self.windows = set()
        self.people = []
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

    @staticmethod
    def cfg_changed():
        from .paths import CONFIG
        try:
            return CONFIG.stat().st_mtime_ns
        except OSError:                       # connected to another machine's project
            return None

    def reload_cfg(self):
        """arpp.toml changed outside this console: an old model or agent shown here would be wrong."""
        at = self.cfg_changed()
        if at is None or at == self.cfg_at:
            return
        from .config import load_config
        try:
            new = load_config()
        except Exception:                     # half written, or a mistake in it: keep the last good one, try again
            return
        self.cfg_at = at
        self.cfg.update(new)                  # in place: the console and its dialogs hold the same dict

    def slow_refresh(self, force=False):
        """What isn't in the ledger (arpp.toml, tmux, server), every few seconds."""
        if not force and time.time() - self.checked < 3:
            return
        self.checked = time.time()
        self.reload_cfg()
        from . import server
        from .paths import ROOT, tmux_session_for
        try:
            self.server_up = server.running()
        except Exception:
            self.server_up = False
        from . import remote
        if remote.connected():                # on another machine: what runs on the owner's
            from .ledger import client
            try:
                self.windows = set(client().call("windows"))
                self.server_up = True
            except Exception:
                self.windows = set()
        else:
            out = subprocess.run(["tmux", "list-windows", "-t", "=" + tmux_session_for(ROOT), "-F", "#W"],
                                 capture_output=True, text=True)
            self.windows = set(out.stdout.split()) if out.returncode == 0 else set()
        from .paths import NOT_AGENTS
        self.agents_up = bool(self.windows - NOT_AGENTS)     # the session alone isn't agents running
        try:                                  # the invited people: from the server, else (no server) the file
            from .ledger import client
            c = client()
            if c:
                self.people = c.call("people")
            else:
                from .people import people
                self.people = [{"name": n, "level": v["level"], "agents": v.get("agents", []), "seen": None,
                                "page_only": v.get("page_only", False)}
                               for n, v in sorted(people().items())]
        except Exception:
            pass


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


def person_client():
    """The server connection when this console belongs to an invited person, else None."""
    from . import ledger, remote
    if not remote.connected():
        return None
    try:
        c = ledger.client()
    except Exception:
        return None
    return c if c and remote.is_person(c.agent) else None


def run_arpp(*argv):
    c = person_client()
    if c:                                     # a person: the owner's machine runs it, if their level allows
        from .util import Fail
        try:
            r = c.call("run", argv=[str(a) for a in argv])
            return r["code"], r["out"]
        except Fail as e:
            return 1, str(e)
    from ..cli import main
    os.environ["ARPP_CONSOLE"] = "1"
    return capture(main, list(argv))


ROLE_TEXT = {
    "developer": "worker: does tasks first; files missing work when nothing suits it",
    "researcher": "finds missing work in the goal and the ledger first; does tasks too",
    "reviewer": "only reviews: approves changes or asks for fixes",
    "analyst": "studies where results are weak; records ideas, changes no code",
    "lead": "decides what is accepted",
}

DIFF = "\x01"                             # page() lines starting with this are drawn as a diff (see diff_lines)


def diff_lines(patch):
    """A unified diff (tree_diff's) as page lines: a bar per file with its counts, '⋯ line N' per hunk,
    then each line with its old and new line numbers, added and removed lines on green and red."""
    import re
    out, files = [], re.split(r"(?m)^diff [^\n]*\n", patch)
    for chunk in files:
        if not chunk.strip():
            continue
        rows = chunk.splitlines()
        name = next((r[4:].split("\t")[0].removeprefix("b/") for r in rows if r.startswith("+++ ")), "?")
        if name == "/dev/null":
            name = next((r[4:].split("\t")[0].removeprefix("a/") for r in rows if r.startswith("--- ")), "?")
        body = [r for r in rows if not r.startswith(("--- ", "+++ "))]
        plus = sum(1 for r in body if r.startswith("+"))
        minus = sum(1 for r in body if r.startswith("-"))
        out += ["", f"{DIFF}F{name}   +{plus} −{minus}"]
        old = new = 0
        for r in body:
            m = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)", r)
            if m:
                old, new = int(m.group(1)), int(m.group(2))
                out.append(f"{DIFF}H⋯ line {new}{('  ' + m.group(3).strip()) if m.group(3).strip() else ''}")
            elif r.startswith("+"):
                out.append(f"{DIFF}A{'':>5}{new:>5} + {r[1:]}")
                new += 1
            elif r.startswith("-"):
                out.append(f"{DIFF}D{old:>5}{'':>5} − {r[1:]}")
                old += 1
            elif r.startswith("\\"):
                continue
            else:
                out.append(f"{DIFF}C{old:>5}{new:>5}   {r[1:]}")
                old += 1
                new += 1
    return out


def agent_window(name):
    return name.replace("/", "--")


def runtime_of(cfg, name):
    """(runtime, model, command, how) for an agent, from its [[agents]] entry and [runtimes]."""
    from .models import model_flag, model_of
    entry = next((a for a in cfg["agents"] if a["name"] == name.split("/")[0]), {})
    runtime = entry.get("runtime", "")
    command = model_flag(cfg["runtimes"].get(runtime, ""), entry.get("model", ""))
    return runtime, model_of(cfg, name), command, runtime_kind(runtime, command)


def score_text(cfg, name):
    """"65%" (the model's Terminal-Bench 4.0 score), or "" when the model is unknown."""
    from .models import agent_score
    value = agent_score(cfg, name)
    return "" if value is None else f"{value:.0f}%"


SESSION = {"none": "runs nothing (prints its prompt)", "fresh": "a fresh session per task",
           "interactive": "one interactive session"}


def runtime_kind(runtime, command):
    from .models import session_kind
    if not command:
        return "not in the team list here"
    return SESSION[session_kind(runtime, command)]


def runtime_label(cfg, name):
    """Short: the runtime, and the model when the runtime pins one (else the CLI's default model)."""
    from .models import effort_of, pretty, score
    runtime, model, command, _ = runtime_of(cfg, name)
    if not command and not model:
        return "another machine"
    label, level = score(cfg, model)[1] or pretty(model) or runtime, effort_of(cfg, name)
    label = re.sub(r"^[\w~.-]+/(.+?)(:free)?$", lambda m: m[1] + (" (free)" if m[2] else ""), label)   # OpenRouter's names
    if level:
        label = re.sub(rf"[-( ]+{level}\)?$", "", label, flags=re.I)         # agy: part of the name already
    return f"{label} · {level}" if level else label


# ---------------------------------------------------------------- the console

class Console:

    def __init__(self, scr, cfg, me):
        self.sc = Screen(scr)
        self.scr = scr
        self.cfg = cfg
        self.me = me
        self.data = Data(cfg)
        self.cur = 0                      # one list: the waiting work, then the team
        self.feed_off = 0                 # lines scrolled back in the feed (PgUp / PgDn)
        self.status, self.status_kind, self.status_at = "", 0, 0
        self.dlg = Dialogs(self.sc, scr, self.draw)
        self.seen_ready, self.seen_stalled = None, None
        c = person_client()                   # an invited person: what they may do here
        self.person = c.agent[1:] if c else None
        self.level = (c.info.get("level") or "watch") if c else None

    def may(self, command):
        return self.level is None or __import__("arpp.core.people", fromlist=["may"]).may(self.level, command)

    def can(self, command):
        """May this console do `command`? Says why not, for a person whose level doesn't allow it."""
        if self.may(command):
            return True
        from .people import needed
        need = needed(command)
        self.say(f"you may {self.level}: " + (f"that needs the {need} level" if need else
                                               "that is the owner's job (starting, stopping, the lead, the team)"), 1)
        return False

    def notify(self):
        """Ring and (on macOS) notify when something new needs the human: work ready to decide, a stall.
        The first look only remembers what is there."""
        s = self.data.s
        if not s:
            return
        ready = {it[0]["id"] for it in self.waiting() if self.ready(it)} if not self.auto() else set()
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
        """The lead: who holds the lease, or held it last (a lead that stopped keeps the job until
        someone else takes over; while it is stopped you act for it and the console renews its lease)."""
        from .state import lease_holder
        s = self.data.s
        if not s:
            return None
        live = lease_holder(s, self.cfg)
        last = (s["lease"] or {}).get("holder")
        if live or not last or last not in s["agents"] or s["agents"][last]["retired"]:
            return live
        return last

    def team_of(self, name):
        """The sub-team an agent belongs to ([[agents]] team = ...; a sub-agent: its parent's), or ""."""
        entry = next((a for a in self.cfg["agents"] if a["name"] == name.split("/")[0]), {})
        return entry.get("team", "")

    def collaborators(self):
        """[{name, level, seen, agents}]: each invited person with the agents they run on their machine, then
        a group per other machine for agents elsewhere that no invited person runs."""
        s = self.data.s
        if not s:
            return []
        live = [n for n, a in s["agents"].items() if not a["retired"]]
        out = []
        for p in self.data.people:
            mine = [n for n in live if n.split("/")[0] in p["agents"]]
            if mine or not p.get("page_only"):        # who only looks at the web page isn't working with us
                out.append({**p, "agents": mine})
        owned = {n for c in out for n in c["agents"]}
        where = {e["agent"]: e.get("host") for e in self.data.evs if e["kind"] == "connected"}
        hosts = {}
        for n in live:
            if n not in owned and (n.split("/")[0] in where or runtime_label(self.cfg, n.split("/")[0]) == "another machine"):
                hosts.setdefault(where.get(n.split("/")[0]) or "elsewhere", []).append(n)
        out += [{"name": h, "level": None, "seen": None, "agents": sorted(ns)} for h, ns in sorted(hosts.items())]
        return out

    def team_rows(self):
        """TEAM as shown: [("group", name) | ("agent", name)]; a folded sub-team shows only its heading. With
        more than 12 agents, sub-teams start folded."""
        team = self.team()
        if not hasattr(self, "folded"):
            self.folded = {self.team_of(n) for n in team if self.team_of(n)} if len(team) > 12 else set()
        rows, group = [], ""
        for n in team:
            g = self.team_of(n)
            if g and g != group:
                rows.append(("group", g))
            group = g
            if not (g and g in self.folded):
                rows.append(("agent", n))
        return rows

    def toggle_group(self, g):
        if not hasattr(self, "folded"):
            self.team_rows()
        self.folded ^= {g}
        self.scr.clear()                          # the rows below move: repaint all of it

    def elsewhere(self):
        """Agents that run on someone else's machine (their terminal isn't here)."""
        return {n for c in self.collaborators() for n in c["agents"]}

    def team(self):
        """The agents on this machine, the agents of each sub-team together (after the rest), each
        sub-agent under its parent. Agents on other machines are under COLLABORATORS."""
        s = self.data.s
        if not s:
            return []
        away = self.elsewhere()
        live = [n for n, a in s["agents"].items() if not a["retired"] and n not in away]
        return sorted(live, key=lambda n: (self.team_of(n), n.split("/")[0], "/" in n, n))

    def waiting(self):
        from .commands.console import waiting
        holder = self.holder()
        return waiting(self.cfg, self.data.s, holder) if holder else []

    def auto(self):
        """Does the lead run (here, or connected from elsewhere)? Then it decides, and you can step in on any
        change. When it doesn't, everything waits for you. There is nothing to switch."""
        holder = self.holder()
        if not holder or not self.data.s:
            return False
        runtime, _, command, _ = runtime_of(self.cfg, holder)
        if command and runs_nothing(command):     # no command here: it may run on another machine
            return False
        connected = any(e["kind"] == "connected" and e["agent"] == holder for e in self.data.evs)
        return agent_window(holder) in self.data.windows or (connected and not command)

    def reviewers_running(self, e):
        """Agents that could review e and are actually running (here, or connected from elsewhere)."""
        from .permissions import caps_of
        from .state import family
        s = self.data.s
        holder = self.holder()
        out = []
        for n, a in s["agents"].items():
            if a["retired"] or n == holder or n in family(s, e["agent"]) or n in s["stalled"]:
                continue
            if "review" not in caps_of(s, self.cfg, n):
                continue
            command = runtime_of(self.cfg, n)[2]
            connected = any(ev["kind"] == "connected" and ev["agent"] == n for ev in self.data.evs)
            if (agent_window(n) in self.data.windows and not runs_nothing(command)) or connected:
                out.append(n)
        return out

    def review_yourself(self, e, verdict):
        """Approve, or ask for changes, as a reviewer would (for when the lead is an agent)."""
        from .permissions import caps_of
        from .state import family
        s = self.data.s
        who = next((n for n, a in sorted(s["agents"].items()) if not a["retired"] and n != self.holder()
                    and n not in family(s, e["agent"]) and "review" in caps_of(s, self.cfg, n)), None)
        if not who:
            self.say("nobody but the lead and the author's team could review this; the lead decides alone", 1)
            return
        if verdict == "approve":
            note = "approved by the human"
        else:
            note = self.dlg.text(f"Ask for changes to {e['id']}", "What should change?")
            if not note:
                return
        self.act(f"review {e['id']}", "--as", who, "review", e["id"], verdict, f"{note} (by the human)")

    def ready(self, item):
        e, ok, no = item
        need = self.cfg["review"]["min_approvals"] if self.cfg["review"]["required"] else 0
        return not no and len(ok) >= need

    def say(self, text, kind=0):
        self.status, self.status_kind, self.status_at = " ".join(str(text).split())[:300], kind, time.time()

    def unit(self):
        return "task" if self.cfg["project"]["kind"] == "tasks" else "idea"

    def a_unit(self):
        return "a task" if self.unit() == "task" else "an idea"

    def keys(self):
        """{key: (words, the command it needs, what it does)}: the only place where this screen's letters are defined.
        The bottom line shows those with words, key() runs them, and the top box takes its key from here (shown())."""
        kind, what = self.selected()
        who = what if kind == "agent" else ""
        up = bool(who) and agent_window(who) in self.data.windows
        stopped = any(agent_window(n) not in self.data.windows for n in self.team())
        start = f"start {who}" * (not up) if who else "start" * stopped
        stop = f"stop {who}" * up if who else "stop" * bool(self.data.agents_up)
        return {
            "s": (start, "launch", (lambda: self.start_one(who)) if who else self.start_agents),
            "x": (stop, "launch", (lambda: self.stop_one(who)) if who else self.stop_agents),
            "m": (self.several(), "launch", self.many_agents),
            "a": ("your agent", "remote", self.add_own_agent) if self.level else ("", "", self.add_agent),
            "n": ("", "", self.run_next),
            "t": ("", "", self.tasks_view),
            "f": ("", "", self.open_feed),
            "p": ("", "post", self.post),
            "l": ("", "lead", self.choose_lead),
            "/": ("command", "", self.command_bar),
            "?": ("help", "", self.help),
        }

    def shown(self, *keys, words=""):
        """(key, words, action) for the top box: the first of these keys that the bottom line shows too, else the first
        one with these `words`."""
        table = self.keys()
        key = next((k for k in keys if table[k][0]), keys[0])
        return key, table[key][0] or words, table[key][2]

    def next_step(self):
        lines, key, label, action = self._next_step()
        if key and not self.may(self.keys()[key][1] or "show"):
            import re
            lines = [re.sub(rf"\.? {key} [^.]*\.", ".", x) for x in lines]       # no key they can't use
            return lines + [f"That is up to the project's owner; you may {self.level}."], None, None, None
        return lines, key, label, action

    def _next_step(self):
        """(lines, key, label, action) for the NEXT box: what needs the human now. Sets self.mood:
        "stuck" (nothing can move until you act), "you" (your turn), "ok" (nothing needs you)."""
        from .state import CLOSED, open_backlog
        s, d = self.data.s, self.data
        self.mood = "you"
        if not s:
            return ["Reading the project ..."], None, None, None
        holder = self.holder()
        items = self.waiting()
        team = self.team()
        several = self.shown("m", "s", words="start") if not d.agents_up else self.shown("m", "x", words="stop")
        stop = several if self.may("launch") else (None, None, None)
        if holder is None:
            self.mood = "stuck"
            return ["Nobody is the lead, so no work can be accepted."], *self.shown("l", words="choose a lead")
        if not d.agents_up and team and (s["experiments"] or open_backlog(s)):
            self.mood = "idle"                    # stopped comes first: nothing moves until they run
            n = len(items)
            waits = f": {n} change{'s' if n > 1 else ''} wait{'' if n > 1 else 's'} for a decision (Enter opens one)" \
                if n else ""
            return [f"The agents are stopped{waits}."], *several
        blocked = [it[0] for it in items if not it[2] and self.cfg["review"]["required"]
                   and len(it[1]) < self.cfg["review"]["min_approvals"] and not self.reviewers_running(it[0])]

        def deadlock():
            e = blocked[0]
            what = f"{len(blocked)} changes need a review" if len(blocked) > 1 else f"{e['id']} needs a review"
            if self.auto():
                self.mood = "ok"
                return [f"{what[0].upper() + what[1:]} and no reviewer is running, so {holder} (the lead) reviews it itself."], \
                    "n", "look at it", lambda: self.open_item(e)
            return [f"{holder} isn't running, so you decide. {what[0].upper() + what[1:]} and no reviewer is running, so you review it "
                    f"as you decide."], "n", "look at it", lambda: self.open_item(e)
        if blocked and self.auto():
            return deadlock()
        running = [n for n in team if agent_window(n) in d.windows]
        stalled = [n for n in running if n in s["stalled"]]
        if running and len(stalled) == len(running):
            self.mood = "stuck"
            return ["Every running agent has stalled: their CLI keeps exiting. Enter on one shows why."], \
                *several
        if self.auto():
            if not d.agents_up:
                return ["The agents are stopped."], *several
            self.mood = "ok"
            return [f"The agents work and {holder} decides. Nothing needs you."], *stop
        self.me = holder                          # manual mode: you decide, as the lead
        self.keep_lease(holder)
        ready = [it for it in items if self.ready(it)]
        if ready:
            e = ready[0][0]
            more = f" (and {len(ready) - 1} more)" if len(ready) > 1 else ""
            return [f"{e['id']} by {e['agent']} is ready for your decision{more}."], "n", "review it", \
                lambda: self.open_item(e)
        if blocked:
            return deadlock()
        open_work = [e for e in s["experiments"].values() if e["status"] not in CLOSED]
        backlog = open_backlog(s)
        if not s["experiments"] and not backlog:
            return [f"No work yet. Add a few {self.unit()}s" + (", then start the agents (/start)." if self.may("launch")
                                                                else ".")], \
                *self.shown("t", words=f"open the {self.unit()}s")
        if not d.agents_up:
            return [f"The agents are stopped: {len(backlog)} {self.unit()}(s) to do, {len(open_work)} in progress."], \
                *several
        if items:
            self.mood = "ok"
            e = items[0][0]
            return [f"{e['id']} waits for its review; the reviewers were asked."], \
                "n", "look at it", lambda: self.open_item(e)
        if not backlog and not open_work:
            return ["The agents are out of work: the backlog is empty."], *self.shown("t", words=f"open the {self.unit()}s")
        self.mood = "ok"
        return ["The agents are working. Nothing needs you right now."], *stop

    def keep_lease(self, holder):
        """While the lead is stopped you act for it; keep its lease from running out while you do."""
        from .state import lease_holder
        if self.level or lease_holder(self.data.s, self.cfg) == holder or time.time() - getattr(self, "_leased", 0) < 60:
            return
        self._leased = time.time()
        run_arpp("--as", holder, "lease", "take")
        self.data.refresh(force=True)

    # ---- drawing
    def caps(self, name):
        from .permissions import caps_of
        try:
            return caps_of(self.data.s, self.cfg, name)
        except Exception:                         # an agent that left the roster
            return set()

    def team_status(self, name, running, remote):
        """(text, colour pair, bold) for an agent's row."""
        from .state import CLOSED
        s = self.data.s
        if name in s["stalled"] and running:
            return "stalled: its CLI keeps exiting · Enter shows why", 1, True
        mine = [e for e in s["experiments"].values() if e["agent"] == name and e["status"] not in CLOSED]
        work = [e["id"] for e in mine if e["status"] != "handed-off"]
        given = [e["id"] for e in mine if e["status"] == "handed-off"]        # done for now: the lead decides
        more = f"  +{len(work) - 1} more" if len(work) > 1 else ""
        # what waits on it: handoffs it decides (the lead), or changes it hasn't reviewed (reviewers)
        handed = sorted((e for e in s["experiments"].values() if e["status"] == "handed-off"), key=lambda e: e["active"])
        decide = [e["id"] for e in handed if e["handoffs"] and e["handoffs"][-1]["to"] == name]
        review = [e["id"] for e in handed if e["agent"] != name and e["evals"] and "review" in self.caps(name)
                  and not any(r["agent"] == name and r["rev"] == e["evals"][-1]["rev"] for r in e["reviews"])]
        if running or remote:
            if work:
                return f"working on {work[0]}{more}" + (f"  ·  {len(decide)} to decide" if decide else ""), 0, False
            since = None if remote else idle_since(name)
            if since:
                mins = int((time.time() - since) / 60)
                todo = f"{len(decide)} to decide" if decide else f"{len(review)} to review" if review else \
                    f"{given[0]} is with the lead" if given else "waiting for work"
                from . import runners
                if runners.switched_off(self.cfg, name):
                    return "requested model unavailable · its login is off (/usage)" \
                        + (f" · {todo}" if decide or review else ""), 3, False
                back = runners.back_at(self.cfg, name)
                if back:
                    return "out of usage until " + time.strftime("%H:%M" if back - time.time() < 86400 else "%a %H:%M",
                                                                 time.localtime(back)) \
                        + (f" · {todo}" if decide or review else ""), 3, False
                return "idle" + (f" {mins}m" if mins else "") + f" · {todo}", DIM_PAIR, False
            if decide:
                extra = f"  +{len(decide) - 1} more" if len(decide) > 1 else ""
                return f"reviewing and deciding {decide[0]}{extra}", 0, False
            if review:
                extra = f"  +{len(review) - 1} more" if len(review) > 1 else ""
                return f"reviewing {review[0]}{extra}", 0, False
            if remote:                                  # no idle mark from another machine: can't tell
                return "nothing open", DIM_PAIR, False
            return ("planning the next " + self.unit() if "prereg" in self.caps(name) and name != self.holder()
                    else "looking through the results"), 0, False
        waiting = [f"{len(mine)} open"] * bool(mine) + [f"{len(decide)} to decide"] * bool(decide)
        return ("stopped · " + " · ".join(waiting) if waiting else "stopped"), DIM_PAIR, False

    def draw(self):
        from .paths import ROOT
        from .state import last_eval, result_text
        sc, s = self.sc, self.data.s
        h, w = sc.size
        self.scr.erase()
        if h < 16 or w < 60:
            sc.put(0, 0, "Make the terminal a bit bigger (at least 60×16).")
            return
        holder = self.holder()
        auto = self.auto()
        # top bar: the project, and who decides
        sc.topbar(f"arpp · {ROOT.name}" + (f" · you: {self.person} ({self.level})" if self.person else ""),
                  f"{holder} decides" if auto else f"you decide · {holder or 'no lead'} isn't running")
        lines, key, label, _ = self.next_step()
        mood = self.mood
        if self.data.error:
            lines, key, label, mood = [f"Can't read the ledger right now: {self.data.error}. Retrying ..."], None, "", \
                "stuck"
        y = sc.banner(mood, " ".join(lines), key, label)
        bottom = h - 4
        team_n = len(self.team_rows())
        items_n = len(self.waiting())
        # the team is shown whole; the waiting list gets what it needs up to a few; the feed the rest (5 at least)
        collabs = self.collaborators()
        team_n += len(collabs) + 2 if collabs else 0
        feed_room = max(3, bottom - y - team_n - 4 - (min(items_n, 6) + 2 if items_n else 0))

        def heading(y, text, count=None, note=""):
            x = sc.put(y, 1, text, curses.color_pair(ACCENT) | curses.A_BOLD)
            if count is not None:
                x = sc.put(y, x + 1, str(count), curses.color_pair(DIM_PAIR) | curses.A_BOLD)
            if note:
                sc.put(y, x + 3, note, curses.color_pair(DIM_PAIR), w - x - 4)

        # WAITING: only when something waits
        items = self.waiting()
        if items:
            heading(y, f"WAITING FOR {holder.upper()}" if (auto or not self.may("accept")) and holder
                    else "WAITING FOR YOUR DECISION",
                    len(items), "Enter opens it")
            y += 1
            for i, it in enumerate(items):
                if y >= bottom - feed_room - 4:
                    break
                e, ok, no = it
                last = last_eval(e)
                need = self.cfg["review"]["min_approvals"] if self.cfg["review"]["required"] else 0
                gate, gcol = ((f"changes asked by {', '.join(no)}", 1) if no else (f"approved by {', '.join(ok)}", 2)
                              if ok else ("waiting for a review", 3) if need else ("ready", 2))
                on = self.cur == i
                base = curses.color_pair(SEL) if on else 0
                if on:
                    sc.fill(y, base, 0, w)
                good = last.get("class") == "good"
                x = sc.put(y, 1, "➜ " if on else "  ", base | curses.A_BOLD)
                x = sc.put(y, x, e["id"], base | curses.A_BOLD, w // 2)
                x = sc.put(y, x + 2, f"by {e['agent']}", base | (0 if on else curses.color_pair(DIM_PAIR)))
                x = sc.put(y, x + 3, f"{'✓' if good else '✗'} {result_text(last)}",
                           base | (0 if on else curses.color_pair(2 if good else 1)), w - x - 4)
                sc.put(y, x + 3, gate, base | (0 if on else curses.color_pair(gcol)), w - x - 4)
                y += 1
            y += 1
        # TEAM
        team = self.team_rows()
        heading(y, "TEAM", len(self.team()), "Enter on a sub-team folds it" if any(k == "group" for k, _ in team)
                else "")
        y += 1
        where = {e["agent"]: e.get("host") for e in self.data.evs if e["kind"] == "connected"}
        from .config import team_lead
        for i, (kind, name) in enumerate(team):
            if y >= bottom - feed_room - 2:
                break
            on = self.cur == len(items) + i
            if kind == "group":                        # a sub-team: its heading, folded or with its agents below
                members = [n for n in self.team() if self.team_of(n) == name]
                up = sum(agent_window(n) in self.data.windows for n in members)
                folded = name in self.folded
                base = curses.color_pair(SEL) if on else 0
                if on:
                    sc.fill(y, base, 0, w)
                focus = next((a.get("focus") for a in self.cfg["agents"] if a.get("team") == name and a.get("focus")),
                             "")
                x = sc.put(y, 1, ("➜ " if on else "  ") + ("▸ " if folded else "▾ "),
                           base | (0 if on else curses.color_pair(ACCENT)) | curses.A_BOLD)
                x = sc.put(y, x, name, base | (0 if on else curses.color_pair(ACCENT)) | curses.A_BOLD)
                about = (f"{len(members)} agents · {up} running · " if folded else "") + \
                    f"sub-team · led by {team_lead(self.cfg, name)}" + (f" · {focus}" if focus else "")
                sc.put(y, x + 2, about, base | (0 if on else curses.color_pair(DIM_PAIR)), w - x - 4)
                y += 1
                continue
            a = s["agents"][name]
            base = curses.color_pair(SEL) if on else 0
            if on:
                sc.fill(y, base, 0, w)
            running = agent_window(name) in self.data.windows
            remote = where.get(name)
            text, tcol, bold = self.team_status(name, running, remote)
            dot, dcol = ("⚠", 1) if name in s["stalled"] and running else ("●", 2) if running or remote \
                else ("○", DIM_PAIR)
            x = sc.put(y, 1, ("➜ " if on else "  "), base | curses.A_BOLD)
            x = sc.put(y, x, dot + " ", base | (0 if on else curses.color_pair(dcol)) | curses.A_BOLD)
            shown = "└ " + name.split("/")[1] if "/" in name else name     # a sub-agent, under its parent
            sc.put(y, x, shown, base | curses.A_BOLD | (0 if on else curses.color_pair(agent_pair(name))), 12)
            x += 13
            sc.put(y, x, a["role"], base | (0 if on else curses.color_pair(DIM_PAIR)), 11)
            x += 12
            if w > 80:
                sc.put(y, x, runtime_label(runners.as_running(self.cfg, name, not running), name), base | (0 if on else curses.color_pair(DIM_PAIR)), 40)
                x += 42
            sub_lead = self.team_of(name) and "/" not in name and team_lead(self.cfg, self.team_of(name)) == name
            tags = [t for t in (("♛ lead", 3) if name == holder else None, ("★ leads " + self.team_of(name), ACCENT)
                                if sub_lead else None, (f"@{remote}", 6) if remote else None,
                                ("you", DIM_PAIR) if name == self.me and name != holder else None) if t]
            tag_w = sum(len(t) + 2 for t, _ in tags)
            room = max(4, w - x - tag_w - 2)
            sc.put(y, x, clip(text, room), base | (0 if on else curses.color_pair(tcol)) | (curses.A_BOLD if bold else 0),
                   room)
            tx = min(w - tag_w - 1, x + min(len(text), room) + 3)   # just after the status
            for t, c in tags:
                tx = sc.put(y, tx, t, base | curses.A_BOLD | (0 if on else curses.color_pair(c))) + 2
            y += 1
        if collabs and y < bottom - feed_room - 2:
            from .util import parse_iso
            y += 1
            heading(y, "COLLABORATORS", len(collabs), "on their own machines · Enter shows what they run")
            y += 1
            for j, c in enumerate(collabs):
                if y >= bottom - feed_room - 1:
                    break
                on = self.cur == len(items) + len(team) + j
                base = curses.color_pair(SEL) if on else 0
                if on:
                    sc.fill(y, base, 0, w)
                online = c["seen"] and time.time() - c["seen"] < 120 or any(
                    where.get(n.split("/")[0]) and n in s["seen"] and time.time() - parse_iso(s["seen"][n]).timestamp()
                    < 1800 for n in c["agents"])
                x = sc.put(y, 1, ("➜ " if on else "  "), base | curses.A_BOLD)
                x = sc.put(y, x, ("● " if online else "○ "), base | (0 if on else curses.color_pair(2 if online else DIM_PAIR))
                           | curses.A_BOLD)
                me = c["name"] == self.person
                sc.put(y, x, c["name"] + (" (you)" if me else ""), base | curses.A_BOLD, 12)
                x += 13
                sc.put(y, x, c["level"] or "—", base | (0 if on else curses.color_pair(DIM_PAIR)), 11)
                x += 12
                if c["agents"]:
                    for n in c["agents"]:
                        if x > w - 12:
                            break
                        x = sc.put(y, x, n, base | (0 if on else curses.color_pair(DIM_PAIR))) + 3
                else:
                    sc.put(y, x, "no agents", base | (0 if on else curses.color_pair(DIM_PAIR)))
                y += 1
        # the dancer gets a column on the right of everything below the team, when it fits
        from . import dancer
        from .models import tool_of
        crew = [{"claude": "claude", "codex": "codex", "gemini": "gemini", "agy": "gemini"}.get(tool_of(runtime_of(self.cfg, n)[2]))
                for n in s["agents"] if agent_window(n) in self.data.windows]   # one tung per running agent
        if not crew and s["agents"]:              # asleep: dressed as the team's first agent
            crew = [{"claude": "claude", "codex": "codex", "gemini": "gemini", "agy": "gemini"}.get(
                tool_of(runtime_of(self.cfg, next(iter(s["agents"])))[2]))]
        spot = (dancer.area(crew, w - 90, bottom - y - 1) if curses.COLORS >= 256
                and tung_on() else None)
        dance = spot is not None
        dw, dh = (spot[0], dancer.HEIGHT) if dance else (0, 0)
        right = w - (dw + 3 if dance else 0)      # where text below stops
        # PROGRESS: the score (tasks: how many are done), and when it last got better
        rows = self.progress(right - 13)
        if rows:
            y += 1
            heading(y, "PROGRESS")
            for row in rows[:1 if bottom - y < 12 else None]:
                x = 12
                for text, attr in row:
                    x = sc.put(y, x, text, attr, max(0, right - x - 1))
                y += 1
        # USAGE: subscriptions (share of the 5-hour window and the week) and API-key cost
        rows = self.usage_rows()
        if rows and y + len(rows) + 4 < bottom:
            y += 1
            heading(y, "USAGE")
            for i, row in enumerate(rows):
                x = 12
                for text, attr in row:
                    x = sc.put(y + i, x, text, attr, max(0, right - x - 1))
            y += len(rows)
        # FEED: newest at the bottom; the time and the agent only when they change
        y += 1
        heading(y, "FEED", note="f shows everything · PgUp / PgDn scroll")
        fy = y + 1
        from .util import parse_iso
        rows = []
        last_ts = None
        for ev, (sym, color, text) in self.feed_rows():
            try:
                stamp = parse_iso(ev["ts"]).astimezone()
                when = stamp.strftime("%H:%M")
            except (KeyError, ValueError):
                stamp, when = None, "--:--"
            if stamp and last_ts and (stamp - last_ts).total_seconds() > 1800:   # a long pause: say so
                rows.append((None, "", 0, "", gap_text(stamp - last_ts)))
            last_ts = stamp or last_ts
            rows.append((ev, sym, color, when, text))
        space = bottom - fy
        shown = rows[max(0, len(rows) - space - self.feed_off):]
        nw = max(9, min(16, max((len(r[0]["agent"]) for r in shown if r[0]), default=9)))
        col = 8 + nw + 1                          # the symbol's column: after the longest name shown (≤ 16)
        text_w = right - col - 3
        self.feed_off = min(self.feed_off, max(0, len(rows) - space))
        start = max(0, len(rows) - space - self.feed_off)
        prev_when, prev_agent = None, None
        for i, (ev, sym, color, when, text) in enumerate(rows[start:start + space]):
            yy = fy + i
            if ev is None:                        # the pause divider
                sc.put(yy, 8, text, curses.color_pair(DIM_PAIR))
                prev_when = prev_agent = None
                continue
            if when != prev_when:
                sc.put(yy, 1, when, curses.color_pair(DIM_PAIR))
            if ev["agent"] != prev_agent or when != prev_when:
                sc.put(yy, 8, ev["agent"], curses.color_pair(agent_pair(ev["agent"])) | curses.A_BOLD, nw)
            prev_when, prev_agent = when, ev["agent"]
            pair = ANSI.get(color, 0)
            level, attr = feed_weight(ev, color)
            sc.put(yy, col, sym or " ", (curses.color_pair(pair) if pair else 0) | curses.A_BOLD
                   | (curses.A_DIM if level == "quiet" else 0))
            if level == "loud":                   # the line stands out: a coloured band behind it
                sc.put(yy, col + 2, " " + clip(text, text_w - 2) + " ", attr)
            else:
                sc.put(yy, col + 2, clip(text, text_w), attr, text_w)
        if dance:                                 # a little pixel dancer: dancing while the agents work
            dancer.show(sc.put, bottom - dh, w - dw - 2, self.data.agents_up, curses.color_pair(ACCENT),
                        curses.color_pair(DIM_PAIR), crew=crew, width=dw, mode=spot[1])
        if self.feed_off:
            sc.put(bottom - 1, w - 24, " PgDn: newer below ", curses.color_pair(KEY))
        # the command bar, then the keys
        self.draw_bar(h, w)
        sc.fill(h - 1, curses.color_pair(DIM_PAIR))
        sc.keys(h - 1, 0, [("Enter", "open")] + [(k, words) for k, (words, needs, _) in self.keys().items()
                                                 if words and (not needs or self.may(needs))] + [("Esc", "quit")])
        if not getattr(self, "bar", None):        # the command bar keeps its cursor
            with contextlib.suppress(curses.error):
                curses.curs_set(0)

    def style(self, name):
        """curses attributes for a style name: acc, dim, ok, bad, warn, bold, head, key, c<ANSI>, agent:<name>."""
        if isinstance(name, int):
            return curses.color_pair(ANSI.get(name, 0)) if name else 0
        attr = 0
        for part in (name or "").split("+"):
            if part.startswith("agent:"):
                attr |= curses.color_pair(agent_pair(part[6:])) | curses.A_BOLD
            elif part.startswith("c") and part[1:].isdigit():
                attr |= curses.color_pair(ANSI.get(int(part[1:]), 0))
            else:
                attr |= {"acc": curses.color_pair(ACCENT), "dim": curses.color_pair(DIM_PAIR),
                         "ok": curses.color_pair(2), "bad": curses.color_pair(1), "warn": curses.color_pair(3),
                         "bold": curses.A_BOLD, "head": curses.color_pair(ACCENT) | curses.A_BOLD,
                         "key": curses.color_pair(KEY) | curses.A_BOLD, "alert": curses.color_pair(1) | curses.A_REVERSE
                         | curses.A_BOLD}.get(part, 0)
        return attr

    # ---- full-screen views
    def page(self, title, lines, keys=(), live=None, follow=None):
        """A scrollable view. keys: [(key, label)] that close it and are returned. live: () -> lines, refreshed."""
        sc = self.sc
        top, follow = 0, (live is not None) if follow is None else follow
        self.scr.timeout(1000 if live else -1)
        self.scr.redrawwin()
        try:
            while True:
                if live:
                    with contextlib.suppress(Exception):
                        lines = live()
                lines = [x for item in lines for x in (
                    [item] if isinstance(item, list) or str(item).startswith(DIFF) else str(item).split("\n"))]
                h, w = sc.size
                wrapped = []                      # long lines wrap (indented) instead of running off the screen
                for ln in lines:
                    if isinstance(ln, list) or ln.startswith(DIFF) or len(ln) <= w - 3:
                        wrapped.append(ln)
                        continue
                    import textwrap
                    pad = len(ln) - len(ln.lstrip())
                    wrapped += textwrap.wrap(ln, w - 3, subsequent_indent=" " * (pad + 1), drop_whitespace=True,
                                             break_on_hyphens=False) or [ln[:w - 3]]
                lines = wrapped
                body = h - 3
                if follow:
                    top = max(0, len(lines) - body)
                self.scr.erase()
                sc.fill(0, curses.color_pair(BAR))
                sc.put(0, 1, title, curses.color_pair(BAR) | curses.A_BOLD)
                for i, ln in enumerate(lines[top:top + body]):
                    if isinstance(ln, list):          # styled segments: [(text, style), ...]
                        x = 1
                        for text, style in ln:
                            if x >= w - 1:
                                break
                            x = sc.put(1 + i, x, clip(text, w - 1 - x), self.style(style))
                        continue
                    if ln.startswith(DIFF):
                        kind, text = ln[1:2], ln[2:]
                        style = {"F": curses.color_pair(FILEBAR) | curses.A_BOLD, "A": curses.color_pair(ADDED),
                                 "D": curses.color_pair(REMOVED), "H": curses.color_pair(6),
                                 "C": 0}[kind]
                        if kind in "FAD":
                            sc.fill(1 + i, style, 1, w - 2)
                        if kind == "C":
                            x = sc.put(1 + i, 1, text[:10], curses.color_pair(DIM_PAIR))
                            sc.put(1 + i, x, text[10:], 0, w - x - 1)
                        elif kind in "AD":
                            x = sc.put(1 + i, 1, text[:10], style | curses.A_DIM)
                            sc.put(1 + i, x, text[10:], style | curses.A_BOLD, w - x - 1)
                        else:
                            sc.put(1 + i, 2 if kind == "F" else 1, text, style, w - 3)
                        continue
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
                sc.keys(h - 1, 0, list(keys) + [("↑↓", "scroll"), ("Enter", "back")])
                sc.put(h - 1, w - len(pos) - 1, pos, curses.color_pair(DIM_PAIR))
                with contextlib.suppress(curses.error):
                    curses.curs_set(0)
                self.scr.refresh()
                try:
                    k = read_key(self.scr, 1000 if live else -1)
                except curses.error:
                    continue
                if k in ("\x1b", curses.KEY_LEFT) or k in ENTER:
                    return None
                hit = next((key for key, _ in keys if isinstance(k, str) and k.lower() == key.lower()), None)
                if hit and k not in dict(keys):       # M for m: the same key, unless both are used
                    k = hit
                body = sc.size[0] - 3
                if k in dict(keys):
                    return k
                if k in (curses.KEY_DOWN, "j"):
                    top = min(max(0, len(lines) - body), top + 1)
                    follow = live is not None and top >= len(lines) - body
                elif k in (curses.KEY_UP, "k"):
                    top, follow = max(0, top - 1), False
                elif k in (curses.KEY_NPAGE, " "):
                    top = min(max(0, len(lines) - body), top + body)
                elif k == curses.KEY_PPAGE:
                    top, follow = max(0, top - body), False
        finally:
            self.scr.redrawwin()
            self.scr.timeout(TICK)

    def open_item(self, e):
        """Finished work; a dialog cancelled from it comes back to it."""
        while True:
            k = self._open_item(e)
            self.data.refresh(force=True)
            now = self.data.s["experiments"].get(e["id"], e)
            if k is None or now["status"] != "handed-off" or len(now["reviews"]) != len(e["reviews"]):
                return
            e = now

    def _open_item(self, e):
        from .commands.next import change_block, plan_lines
        from .state import last_eval
        e = self.data.s["experiments"].get(e["id"], e)
        is_lead = bool(self.holder()) and (self.level is None or self.me == self.holder())
        lines = [f"▌ {e['id']}  by {e['agent']}  ·  {e['status']}", ""]
        lines += [x.strip() for x in plan_lines(self.cfg, e)]
        if e["handoffs"]:
            lines += ["", "▌ Handoff", "  " + e["handoffs"][-1].get("text", "")]
        if e["reviews"]:
            lines += ["", "▌ Reviews"] + [f"  r{r['rev']} {r['agent']}: {r['verdict']}: {r['text']}" for r in e["reviews"]]
        if e["evals"]:
            try:
                from .workspace import candidate_dir, tree_diff, version_dir
                last = last_eval(e)
                block = change_block(self.cfg, e, with_diff=False)
                lines += ["", "▌ " + block[0]] + block[1:]
                lines += diff_lines(tree_diff(version_dir(last["base"]), candidate_dir(last["candidate"])))
            except Exception as err:
                lines += ["", f"(no change to show: {err})"]
        open_ = e["status"] == "handed-off"
        if is_lead and open_:
            lines[1:1] = [[("  ", ""), (" YOUR DECISION ", "key"), (f"  {self.holder()} decides, but you can do it first: " if self.auto() else "  The lead isn't running, so it's yours: ",
                                                       "dim"),
                           ("a", "acc+bold"), (" accepts it as the next version, ", "dim"), ("r", "acc+bold"),
                           (" rejects it.", "dim")]] + [[("  ⚠ " + x, "warn")] for x in self.concerns(e)]
            keys = [("a", "accept"), ("r", "reject"), ("c", "ask for changes")]
        elif open_:
            lines[1:1] = [[("  ", ""), (" WAITING ", "key"), (f"  {self.holder()} decides. You can still review "
                                                   f"it: ", "dim"), ("v", "acc+bold"), (" approves, ", "dim"),
                           ("c", "acc+bold"), (" asks for changes.", "dim")]]
            keys = [("v", "approve"), ("c", "ask for changes")]
        else:
            keys = []
        k = self.page(f"{e['id']} · {last_eval(e)['verdict'] if e['evals'] else e['status']}", lines, keys)
        if k in ("a", "r") and not self.level:
            self.me = self.holder() or self.me        # you decide in the lead's name
        if k == "a" and self.can("accept"):
            self.accept(e)
        elif k == "r" and self.can("reject"):
            self.reject(e)
        elif k in ("v", "c") and self.can("review"):
            self.review_yourself(e, "approve" if k == "v" else "changes")
        return k

    def task_rows(self):
        """Backlog items (research: ideas) for the overview: open first, then in progress, then done."""
        s = self.data.s
        tasks = self.unit() == "task"
        order = {"open": 0, "taken": 1, "tried": 2, "done": 3, "dropped": 4}
        rows = [i for i in s["ideas"].values() if (i.get("backlog") if tasks else True)]
        return sorted(rows, key=lambda i: (order.get(i["status"], 5), i["n"]))

    def tasks_view(self):
        """Every task: add (a), delete (d), details (Enter). Live."""
        sc = self.sc
        sel = 0
        unit = self.unit()
        self.scr.timeout(1000)
        self.scr.redrawwin()
        try:
            while True:
                self.data.refresh()
                rows = self.task_rows()
                sel = max(0, min(sel, len(rows) - 1))
                h, w = sc.size
                self.scr.erase()
                sc.fill(0, curses.color_pair(BAR))
                n_open = sum(1 for i in rows if i["status"] == "open")
                sc.put(0, 1, f"{unit}s · {n_open} open · {len(rows) - n_open} taken or done", curses.color_pair(BAR)
                       | curses.A_BOLD)
                if not rows:
                    sc.put(2, 3, f"No {unit}s yet." + (" Press a to add the first one." if self.may(unit) else ""), curses.A_BOLD)
                body = h - 3
                start = max(0, sel - body + 1)
                status_style = {"open": ("open", 3), "taken": ("in progress", 6), "tried": ("tried, back open", 3),
                                "done": ("done", 2), "dropped": ("deleted", DIM_PAIR)}
                for k, i in enumerate(rows[start:start + body]):
                    y = 1 + k
                    on = start + k == sel
                    base = curses.color_pair(SEL) if on else 0
                    if on:
                        sc.fill(y, base, 0, w)
                    label, col = status_style.get(i["status"], (i["status"], 0))
                    if i["status"] == "open" and len(i.get("tried", [])) >= 2:
                        label, col = f"stuck: failed {len(i['tried'])}×", 1
                    if i["status"] == "taken" and i.get("exp") in self.data.s["experiments"]:
                        label = f"{self.data.s['experiments'][i['exp']]['agent']} on it"
                    x = sc.put(y, 1, f"#{i['n']:<3}", base | curses.A_BOLD)
                    x = sc.put(y, x + 1, f"{label:<16}", base | (0 if on else curses.color_pair(col)))
                    size = i.get("size", "normal")
                    x = sc.put(y, x + 1, f"{'' if size == 'normal' else size:<6}",
                               base | (0 if on else curses.color_pair({"hard": 1, "easy": 2}.get(size, 0))))
                    x = sc.put(y, x + 1, f"{(i['area'] or '')[:12]:<12}", base | (0 if on else curses.color_pair(DIM_PAIR)))
                    text = i["text"] + (f"   for {i['for']}" if i.get("for") else "")
                    dim = i["status"] in ("done", "dropped")
                    sc.put(y, x + 1, text, base | (curses.color_pair(DIM_PAIR) if dim and not on else 0), w - x - 2)
                if self.status and time.time() - self.status_at < 12:
                    sc.put(h - 2, 1, self.status, curses.color_pair({1: 1, 2: 2}.get(self.status_kind, DIM_PAIR))
                           | curses.A_BOLD)
                sc.fill(h - 1, curses.color_pair(DIM_PAIR))
                sc.keys(h - 1, 0, [("a", f"add {self.a_unit()}")] * self.may(unit) + [("d", "delete")] * self.may("reject")
                        + [("Enter", "details"), ("↑↓", "select"), ("Esc", "back")])
                self.scr.refresh()
                try:
                    k = read_key(self.scr, 1000)
                except curses.error:
                    continue
                cur = rows[sel] if rows else None
                if k in ("\x1b", curses.KEY_LEFT):
                    return
                if k == curses.KEY_UP:
                    sel = max(0, sel - 1)
                elif k == curses.KEY_DOWN:
                    sel = min(len(rows) - 1, sel + 1)
                elif k == "a" and self.can(unit):
                    self.add_task()
                    self.scr.timeout(1000)
                elif k == "d" and cur and self.can("reject"):
                    if cur["status"] not in ("open", "tried"):
                        self.say(f"#{cur['n']} is {cur['status']}; only open {unit}s can be deleted", 1)
                    elif self.dlg.confirm(f"Delete {unit} #{cur['n']}", f"{cur['text']}\nTake it off the backlog?",
                                          "delete"):
                        self.act(f"delete #{cur['n']}", "--as", self.me or self.holder(), unit, "--drop",
                                 str(cur["n"]))
                    self.scr.timeout(1000)
                elif k in ENTER and cur:
                    e = self.data.s["experiments"].get(cur.get("exp") or "")
                    lines = [f"▌ #{cur['n']}  {cur['text']}", "",
                             f"  area: {cur['area']}   size: {cur.get('size', 'normal')}"
                             + (f"   for: {cur['for']}" if cur.get("for") else "") + f"   status: {cur['status']}",
                             f"  filed by {cur['agent']} at {cur['ts'][:16].replace('T', ' ')}"]
                    if cur.get("why"):
                        lines += ["", "▌ Details", "  " + cur["why"]]
                    if cur.get("tried"):
                        lines += ["", "▌ Tried before", "  " + ", ".join(cur["tried"])]
                    if e:
                        lines += ["", f"▌ Work on it: {e['id']} by {e['agent']} ({e['status']})"]
                    self.page(f"{unit} #{cur['n']}", lines)
                    self.scr.timeout(1000)
        finally:
            self.scr.redrawwin()
            self.scr.timeout(TICK)

    def ledger_rows(self, word=""):
        """All work in the ledger, newest first; word keeps what mentions it (id, agent, area, status, plan)."""
        from .state import summary
        q = word.strip().lower()
        return [e for e in sorted(self.data.s["experiments"].values(), key=lambda e: e["ts"], reverse=True)
                if q in " ".join([e["id"], e["agent"], e["area"] or "", e["status"], summary(e),
                                  *(e.get("tags") or [])]).lower()]

    def note_rows(self, word=""):
        """Every note, message and idea of the team, newest first; word keeps what mentions it."""
        q = word.strip().lower()
        s = self.data.s
        rows = [(m["ts"], m["agent"], m.get("to") or "note", m["text"]) for m in s["messages"] if m["kind"] == "msg"]
        rows += [(i["ts"], i["agent"], "idea", i["text"] + (f" ({i['why']})" if i["why"] else "")) for i in s["ideas"].values()]
        rows = [(ts, who, ", ".join(to) if isinstance(to, list) else str(to), text) for ts, who, to, text in rows]
        return sorted((r for r in rows if q in f"{r[1]} {r[2]} {r[3]}".lower()), reverse=True)

    def notes_view(self, word=""):
        """The ledger of a project without experiments: what the agents wrote down, the selected one in full below. Live."""
        from .util import parse_iso
        sc, chosen, sel = self.sc, None, 0
        self.scr.timeout(1000)
        self.scr.redrawwin()
        try:
            while True:
                self.data.refresh()
                rows = self.note_rows(word)
                sel = rows.index(chosen) if chosen in rows else max(0, min(sel, len(rows) - 1))
                h, w = sc.size
                self.scr.erase()
                sc.fill(0, curses.color_pair(BAR))
                sc.put(0, 1, f"ledger{f' · {word.strip()}' if word.strip() else ''} · {len(rows)} notes, messages and ideas",
                       curses.color_pair(BAR) | curses.A_BOLD)
                sc.put(1, 1, f"{'time':<14}{'from':<13}{'to':<13}text", curses.color_pair(DIM_PAIR))
                if not rows:
                    sc.put(3, 3, f"Nothing in the ledger mentions {word.strip()!r}." if word.strip()
                           else "Nothing in the ledger yet.", curses.A_BOLD)
                foot = wrap(rows[sel][3], w - 4)[:max(3, h // 3)] if rows else []
                body = max(1, h - 4 - len(foot))
                start = max(0, sel - body + 1)
                for k, (ts, who, to, text) in enumerate(rows[start:start + body]):
                    y, on = 2 + k, start + k == sel
                    base = curses.color_pair(SEL) if on else 0
                    if on:
                        sc.fill(y, base, 0, w)
                    dim = 0 if on else curses.color_pair(DIM_PAIR)
                    sc.put(y, 1, parse_iso(ts).astimezone().strftime("%d %b %H:%M"), base | dim)
                    sc.put(y, 15, clip(who, 12), base | (0 if on else self.style(f"agent:{who}")))
                    sc.put(y, 28, clip(to, 12), base | dim)
                    if w > 46:
                        sc.put(y, 41, clip(" ".join(text.split()), w - 42), base)
                for k, text in enumerate(foot):
                    sc.put(h - 1 - len(foot) + k, 2, text, curses.color_pair(DIM_PAIR))
                sc.fill(h - 1, curses.color_pair(DIM_PAIR))
                sc.keys(h - 1, 0, LIST_KEYS)
                self.scr.refresh()
                try:
                    k = read_key(self.scr, 1000)
                except curses.error:
                    continue
                if k in ("\x1b", curses.KEY_LEFT):
                    return
                step = {curses.KEY_UP: -1, curses.KEY_DOWN: 1, curses.KEY_PPAGE: -body, curses.KEY_NPAGE: body}.get(k)
                if step and rows:
                    sel = max(0, min(len(rows) - 1, sel + step))
                    chosen = rows[sel]
                elif k in ENTER and rows:
                    chosen = rows[sel]
                    self.page(f"{chosen[1]} · {chosen[2]}", wrap(chosen[3], max(20, w - 6)))
                    self.scr.timeout(1000)
        finally:
            self.scr.redrawwin()
            self.scr.timeout(TICK)

    def ledger_view(self, word=""):
        """The ledger as a table: every piece of work with its result; Enter opens one in full. Live."""
        if not self.cfg["workflow"]["experiments"]:
            return self.notes_view(word)
        from .state import last_eval, outcome, result_text, summary
        sc, sel_id, sel = self.sc, None, 0
        colors = {"accepted": 2, "promising": 2, "passing": 2, "handed-off": 6, "registered": 6, "rejected": 1}
        self.scr.timeout(1000)
        self.scr.redrawwin()
        try:
            while True:
                self.data.refresh()
                rows = self.ledger_rows(word)
                # new work arrives on top: stay on the same entry
                sel = next((i for i, e in enumerate(rows) if e["id"] == sel_id), max(0, min(sel, len(rows) - 1)))
                h, w = sc.size
                self.scr.erase()
                sc.fill(0, curses.color_pair(BAR))
                n_acc = sum(1 for e in rows if e["status"] == "accepted")
                sc.put(0, 1, f"ledger{f' · {word.strip()}' if word.strip() else ''} · {len(rows)} entries · "
                             f"{n_acc} accepted · now {self.data.s['accepted']}",
                       curses.color_pair(BAR) | curses.A_BOLD)
                wide = max(16, min(34, w // 4))
                sc.put(1, 1, f"{'status':<12}{'result':<9}{'name':<{wide}}{'agent':<9}{'area':<14}idea",
                       curses.color_pair(DIM_PAIR))
                if not rows:
                    sc.put(3, 3, f"Nothing in the ledger mentions {word.strip()!r}." if word.strip()
                           else "Nothing in the ledger yet.", curses.A_BOLD)
                foot = wrap(outcome(rows[sel]), w - 4)[:3] if rows and rows[sel]["evals"] else []      # why it ended as it did
                body = max(1, h - 4 - len(foot))
                start = max(0, sel - body + 1)
                for k, e in enumerate(rows[start:start + body]):
                    y, on = 2 + k, start + k == sel
                    base = curses.color_pair(SEL) if on else 0
                    if on:
                        sc.fill(y, base, 0, w)
                    dim = 0 if on else curses.color_pair(DIM_PAIR)
                    label = {"registered": "in progress", "handed-off": "with lead"}.get(e["status"], e["status"])
                    x = 1
                    for text, size, attr in (
                            (label, 12, 0 if on else curses.color_pair(colors.get(e["status"], DIM_PAIR))),
                            (result_text(last_eval(e) or {}), 9, 0), (e["id"], wide, curses.A_BOLD),
                            (e["agent"], 9, 0 if on else self.style(f"agent:{e['agent']}")), (e["area"] or "", 14, dim)):
                        sc.put(y, x, clip(text, size - 1), base | attr)
                        x += size
                    if w - x > 4:
                        sc.put(y, x, clip(summary(e), w - x - 1), base | dim)
                for k, text in enumerate(foot):
                    sc.put(h - 1 - len(foot) + k, 2, text, curses.color_pair(DIM_PAIR))
                sc.fill(h - 1, curses.color_pair(DIM_PAIR))
                sc.keys(h - 1, 0, LIST_KEYS)
                self.scr.refresh()
                try:
                    k = read_key(self.scr, 1000)
                except curses.error:
                    continue
                if k in ("\x1b", curses.KEY_LEFT):
                    return
                step = {curses.KEY_UP: -1, curses.KEY_DOWN: 1, curses.KEY_PPAGE: -body, curses.KEY_NPAGE: body}.get(k)
                if step and rows:
                    sel = max(0, min(len(rows) - 1, sel + step))
                    sel_id = rows[sel]["id"]
                elif k in ENTER and rows:
                    sel_id = rows[sel]["id"]
                    self.open_item(rows[sel])
                    self.scr.timeout(1000)
        finally:
            self.scr.redrawwin()
            self.scr.timeout(TICK)

    def usage_logins(self):
        """([(cli, account)] every login the agents may use, stand-ins too, [(agent, cli)] with an API key)."""
        tools, keyed = [], []
        for a in self.cfg["agents"]:
            if a["name"] not in (self.data.s or {}).get("agents", {}):
                continue
            try:
                every = runners.choices(self.cfg, a["name"])
            except Exception:                 # a runtime that isn't defined: starting it says so
                continue
            for i, c in enumerate(every):
                command = self.cfg["runtimes"][c["runtime"]]
                if clis.tool_of(command) in NOTHING:
                    continue
                tool = runners.quota_of(command)
                if i == 0 and a.get("auth") == "api-key":
                    keyed.append((a["name"], tool))
                elif (tool, c["account"]) not in tools:
                    tools.append((tool, c["account"]))
        return tools, keyed

    def usage_switch(self):
        """/usage: which logins the agents may use. Off: no agent starts a session on it or switches to it."""
        logins, _ = self.usage_logins()
        if not logins:
            self.say("no agent here uses a login", 3)
            return
        off = runners.turned_off()

        def note(tool, account):
            r = runners.reading(tool, account) or {}
            return " · ".join(f"{lbl} {r[k][0]:.0f}%" for k, lbl in (("short", "5h"), ("week", "week"))
                              if k in r and not (r[k][1] and r[k][1] <= time.time()))
        keys = [runners.key(*x) for x in logins]
        on = self.dlg.ticks("Usage: which logins may the agents use?", [(k, k, note(*x)) for k, x in zip(keys, logins)],
                            preselect=[k for k in keys if k not in off], yes="save",
                            help_="Ticked: agents use it, and switch to it when another is used up. Not ticked: never.")
        if on is None:
            return
        runners.turn_off((off - set(keys)) | {k for k in keys if k not in on})
        self._usage_at = 0
        self.say("no login is on: the agents wait" if not on else
                 "saved: counts from each agent's next session; one that is running finishes first", 2 if on else 3)

    def takeover(self):
        """/takeover: every agent's order of logins on one screen."""
        from .takeover import view
        view(self)

    def resources(self):
        """/resources: the places where agents may run tests, and who may use each."""
        from .places import view
        view(self)

    def usage_rows(self):
        """[[(text, attr)]]: one row per CLI the team uses (its subscription meters), one for API keys."""
        from . import usage
        if time.time() - getattr(self, "_usage_at", 0) < 30:
            return self._usage
        self._usage_at = time.time()
        (tools, keyed), off = self.usage_logins(), runners.turned_off()
        rows = []

        def meter(label, pct, reset):
            col = 2 if pct < 70 else 3 if pct < 90 else 1
            size = 10
            done = max(0, min(size, round(pct / 100 * size)))
            return [(f"{label} ", curses.color_pair(DIM_PAIR)), ("━" * done, curses.color_pair(col) | curses.A_BOLD),
                    ("━" * (size - done), curses.color_pair(DIM_PAIR)), (f" {pct:>3.0f}%", curses.color_pair(col)
                                                                          | curses.A_BOLD),
                    (f" ↻{usage.until(reset)}   " if reset else "   ", curses.color_pair(DIM_PAIR))]
        wide = max((len(runners.key(*x)) for x in tools), default=0) + 2
        for tool, account in tools:
            reading, note = runners.reading(tool, account), ""
            row = [(f"{runners.key(tool, account):<{max(8, wide)}}", curses.A_BOLD)]
            if account and not runners.account_dir(tool, account).exists():
                row.append(("not logged in yet: /accounts", curses.color_pair(3)))
            elif reading and "usd" in reading:
                usd = reading["usd"]                # in the same two columns as the meters
                spent = f"${usd.get('total', 0):.2f} spent " + (f"of ${usd['limit']:.0f}" if usd.get("limit") else "in total")
                row += [(f"{spent:<26}", curses.A_BOLD)]
                if "free" in reading and reading["day"][1] > time.time():
                    used, most = reading["free"]
                    row.append((f"{f'free requests {min(used, most)}/{most}':<28}", curses.color_pair(1 if used >= most else 2)))
            elif reading and "tokens" in reading:
                t = reading["tokens"]
                short = lambda n: f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}k"
                row += [(f"{short(t['total']) + ' tokens in total':<26}", curses.A_BOLD),
                        (f"{short(t['today'])} today, {t['requests']} requests", 0)]
            elif tool == "openrouter":
                row.append(("asking OpenRouter what was spent ...", curses.color_pair(DIM_PAIR)))
            elif tool not in ("codex", "claude", "agy"):
                row.append((f"no meter: {tool} doesn't report how much of its quota is used", curses.color_pair(DIM_PAIR)))
            elif reading:
                old = False                         # a window that has started anew since: its use isn't known
                for key, label, size in (("short", "5h", 26), ("week", "week", 28)):      # columns: the same in every row
                    if key not in reading:
                        cell = []
                    elif reading[key][1] and reading[key][1] <= time.time():
                        old = True
                        cell = [(f"{label} ", curses.color_pair(DIM_PAIR)), ("unknown", curses.color_pair(DIM_PAIR))]
                    else:
                        cell = meter(label, *reading[key])
                    row += cell + [(" " * max(0, size - sum(len(x) for x, _ in cell)), 0)]
                age = time.time() - float(reading.get("at", time.time()))
                if old:
                    note = "it has reset · shows the use once an agent runs"
                elif age > 600:                     # the CLI writes it only while one of its sessions runs here
                    note = f"as of {time.strftime('%H:%M' if age < 86400 else '%d %b %H:%M', time.localtime(time.time() - age))}"
            else:
                row.append(("no reading yet: shows once one of its agents starts a session", curses.color_pair(DIM_PAIR)))
            until = runners.used_up(tool, account, self.cfg["usage"]["switch_at"])
            if runners.key(tool, account) in off:
                row, note = row[:1] + [("off: no agent uses it", curses.color_pair(DIM_PAIR))], ""
            elif until:
                row.append((f"{'' if reading else '   '}used up, back in "
                            f"{usage.until(until):<6}", curses.color_pair(1) | curses.A_BOLD))
            if note:
                row.append((note, curses.color_pair(DIM_PAIR)))
            rows.append(row)
        if keyed:
            from .paths import ROOT
            row = [("API keys ", curses.A_BOLD)]
            spent = 0.0
            for name, tool in keyed:
                where = ROOT / "work" / name
                if tool == "claude":
                    cost = usage.claude_cost(where)
                    spent += cost
                    text = f"${cost:.2f}"
                elif tool == "codex":
                    text = usage.tokens_text(usage.codex_tokens(where))
                else:
                    text = "no cost reported"
                row += [(f"{name} ", 0), (text + "   ", curses.color_pair(DIM_PAIR))]
            if spent:
                row.insert(1, (f"${spent:.2f} spent in total · ", curses.color_pair(3) | curses.A_BOLD))
            rows.append(row)
        if tools and self.level is None:
            rows.append([("/usage turns a login on or off · /takeover: who takes over for whom", curses.color_pair(DIM_PAIR))])
        self._usage = rows
        return rows


    def progress(self, width):
        """Rows of (text, attr): only how far it has come and when it last got better. /progress has the rest."""
        from .progress import ago, cells, counts, last_step, score, total
        s = self.data.s
        if not s:
            return []
        dim, bold = curses.color_pair(DIM_PAIR), curses.A_BOLD
        good = curses.color_pair(2) | bold
        whole = total(self.cfg)
        if whole:                                  # the real score comes first; the versions are in /progress
            gain, last = whole["gain"], whole["last"]
            row = [(f"{whole['name']}  ", dim), (f"{whole['start']:,}", 0 if gain else bold)]
            if gain:
                row += [(" → ", dim), (f"{whole['now']:,}", bold), (f"   {abs(gain):,} {'better' if gain > 0 else 'worse'}",
                                                                   curses.color_pair(2 if gain > 0 else 1) | bold)]
            if last:
                return [row, [("last improvement ", dim), (ago(last["ts"]), bold),
                              (f"  ·  {last['gain']:,} on {last['what']} by {last['by']}", dim)]]
            return [row, [("no improvement yet", dim)]]
        step = last_step(s, self.data.evs)
        if self.unit() == "task":
            n = counts(self.cfg, s)
            done, total = n["accepted"], sum(n.values())
            size = dict(cells({"done": done, "left": total - done}, 30))
            rows = [[("━" * size.get("done", 0), good), ("━" * size.get("left", 0), dim), ("  " * bool(size), 0),
                     (f"{done} of {total}", bold), (" tasks done", dim)]]
        else:
            name = self.cfg["metric"].get("name") or "metric"
            sc = score(self.cfg, s, self.data.evs)
            if not sc:
                return [[(f"{name}: no scores yet (the first check gives the baseline)", dim)]]
            rows = [self.score_row(name, sc)]
        if step:
            row = [("last improvement ", dim), (ago(step["ts"]), bold), (f"  ·  {step['version']} by {step['agent']}", dim)]
            if step["gain"] is not None:
                row.append((f", {step['gain']:+.1%}", dim))
        elif self.data.evs:
            row = [("no improvement yet", dim), (f"  ·  started {ago(self.data.evs[0]['ts'])}", dim)]
        else:
            row = []
        return rows + [row] * bool(row)

    def score_row(self, name, sc):
        dim, bold, series = curses.color_pair(DIM_PAIR), curses.A_BOLD, sc["series"]
        row = [(f"{name}  ", dim), (f"{series[0][1]:.4g}", bold)]
        if len(series) > 1:
            vals = [v for _, v in series[-20:]]
            lo, hi = min(vals), max(vals)
            spark = "".join("▁▂▃▄▅▆▇█"[int((v - lo) / (hi - lo) * 7) if hi > lo else 0] for v in vals)
            better = sc["gain"] >= 0
            row += [(" → ", dim), (f"{series[-1][1]:.4g}", bold), (f"   {spark}   ", curses.color_pair(ACCENT)),
                    (f"{abs(sc['gain']):.1%} {'better' if better else 'worse'}", curses.color_pair(2 if better else 1) | bold)]
        return row

    def progress_view(self):
        """Everything about progress: the work by stage, the score, every version, what waits. Live."""
        from .progress import ago, cells, counts, last_step, score, stage
        from .state import last_eval, result_text, summary
        means = {"accepted": "in the current version, or was", "approved": "a reviewer said yes, the lead decides",
                 "passed": "passed the check, not reviewed yet", "in progress": "being worked on",
                 "to do": "nobody has started", "closed": "rejected or replaced by a newer attempt"}

        def styled(k):
            return f"c{ {'accepted': 32, 'approved': 36, 'passed': 33, 'in progress': 34}.get(k, 0)}" \
                if k not in ("to do", "closed") else "dim"

        def lines():
            self.data.refresh()
            s, evs = self.data.s, self.data.evs
            n = counts(self.cfg, s)
            out = [[("▌ Work", "head")], []]
            bar = [("━" * c, styled(k) + "+bold" * (styled(k) != "dim")) for k, c in cells(n, min(60, self.sc.size[1] - 6))]
            out += [[("  ", "")] + bar, []] if bar else []
            out += [[("  ● ", styled(k)), (f"{v:>3} ", "bold"), (f"{k:<13}", ""), (means[k], "dim")]
                    for k, v in n.items() if v or k == "accepted"]
            step = last_step(s, evs)
            out += [[], [("▌ Versions", "head")], []]
            if step:
                out += [[("  last improvement ", "dim"), (ago(step["ts"]), "bold")], []]
            values = {}
            if self.unit() != "task":
                sc = score(self.cfg, s, evs)
                values = dict(sc["series"]) if sc else {}
            for d in reversed(s["decisions"]):
                if d["kind"] == "accept":
                    e = s["experiments"].get(d["exp"], {})
                    gain = f"{d['dev_improvement']:+.1%}" if d.get("dev_improvement") is not None else ""
                    value = f"{values[d['version']]:.4g}" if d["version"] in values else ""
                    out.append([(f"  {d['version']:<5}", "bold"), (f"{value:<8}", ""), (f"{gain:<8}", "ok"),
                                (f"{ago(d['ts']):<18}", "dim"), (f"{e.get('agent', '?'):<9}", f"agent:{e.get('agent', '?')}"),
                                (d["exp"], "bold")])
                    room = max(30, self.sc.size[1] - 11)
                    # a combination only says "apply the changes of X": show what X was
                    parts_of = [s["experiments"][p] for p in e.get("parents") or [] if p in s["experiments"]] or [e]
                    for label, text in (("why", " + ".join(filter(None, map(summary, parts_of)))),
                                        ("change", " + ".join(filter(None, (x.get("change") for x in parts_of))))):
                        parts = wrap(text, room - 8) if text else []
                        if len(parts) > 3:
                            parts = parts[:2] + [parts[2][:room - 10] + " …"]
                        out += [[(f"       {label if not i else '':<8}", "dim"), (x, "")] for i, x in enumerate(parts)]
                    facts = [f"{d['holdout']['improvement']:+.1%} on the holdout cases" if self.unit() != "task" and
                             (d.get("holdout") or {}).get("improvement") is not None else "",
                             f"approved by {', '.join(d['approvals'])}" if d.get("approvals") else "",
                             f"accepted by {d['agent']}"]
                    out += [[("       ", ""), (" · ".join(x for x in facts if x), "dim")], []]
                elif d["kind"] == "rollback":
                    out += [[("  ↺ ", "warn"), (f"rolled back to {d['version']}  {ago(d['ts'])}", "bold"),
                             (f"  {d.get('reason', '')}", "dim")], []]
            if "v0" in values:
                out.append([("  v0   ", "bold"), (f"{values['v0']:<8.4g}", ""), ("the baseline", "dim")])
            elif not step:
                out.append([("  nothing accepted yet", "dim")])
            for title, which in (("Waiting for a decision", ("approved", "passed")), ("In progress", ("in progress",))):
                rows = [e for e in s["experiments"].values() if stage(self.cfg, s, e) in which]
                if rows:
                    out += [[], [(f"▌ {title}", "head")], []]
                for e in sorted(rows, key=lambda e: e["ts"]):
                    out.append([(f"  {e['agent']:<9}", f"agent:{e['agent']}"), (f"{e['id']}  ", "bold"),
                                (f"{result_text(last_eval(e) or {})}  ", "ok"), (summary(e), "dim")])
            return out
        self.page("progress · live", lines(), live=lines, follow=False)

    # ---- logins: one place to add an account, see its quota and choose who uses it
    def accounts_view(self):
        """Every login the team can use, with its quota; Enter changes one, the last row adds another."""
        from concurrent.futures import ThreadPoolExecutor
        start = None
        while True:
            uses = {}
            for a in self.cfg["agents"]:
                with contextlib.suppress(Exception):          # a runtime that isn't defined: starting it says so
                    for i, c in enumerate(runners.choices(self.cfg, a["name"])):
                        tool = clis.tool_of(self.cfg["runtimes"][c["runtime"]])
                        if tool not in NOTHING:
                            uses.setdefault((tool, c["account"]), []).append(a["name"])
            logins = sorted({*uses, *runners.accounts()})

            def state(login):
                tool, account = login
                ok = runners.logged_in(tool, account) if account else clis.check(tool)[0]
                if ok is False:
                    return "✗ not logged in"
                r = runners.reading(tool, account, refresh=True) or {}
                return "✓ logged in" + "".join(f" · {lbl} {r[k][0]:.0f}%" for k, lbl in (("short", "5h"), ("week", "week"))
                                               if k in r)
            self.say("checking the logins …")
            self.draw()
            self.scr.refresh()
            with ThreadPoolExecutor(max(1, len(logins))) as pool:
                states = list(pool.map(state, logins))
                who = list(pool.map(lambda x: runners.identity(*x), logins))
            for i, x in enumerate(who):           # one account twice gives no extra quota
                if x and x in who[:i]:
                    states[i] = f"⚠ now the same account as {runners.key(*logins[who.index(x)])}: Enter logs in to the other one"
            self.say("")
            opts = [(x, runners.key(*x) + ("" if x[1] else " (your login)"),
                     f"{st} · " + (f"for {', '.join(uses[x])}" if x in uses else "no agent uses it"))
                    for x, st in zip(logins, states)]
            pick = self.dlg.choose("Accounts", opts + [("add", "+ add an account", "a second login of Claude or Codex")],
                                   filter_=False, start=start,
                                   help_="Agents switch to their next login when one is used up, and back after its reset."
                                         + (" \"Your login\" is the one Claude Code uses: /login there changes it here too."
                                            if any("now the same" in s for s in states) else ""))
            if not pick:
                return
            start = pick
            if pick == "add":
                self.add_account()
                continue
            tool, account = pick
            what = self.dlg.choose(runners.key(tool, account), [("who", "Choose which agents may use it", "")] * bool(account)
                                   + [("off", "Keep the agents off it", "they use only arpp's own logins; yours can "
                                       "change freely")] * (not account and tool in runners.CONFIG_VAR and pick in uses)
                                   + [("login", "Log in again", "opens the browser" + ("" if account else "; this is the login you use yourself"))],
                                   filter_=False)
            if what == "who":
                self.account_users(tool, account)
            elif what == "off":
                self.keep_off_shared(tool)
            elif what == "login":
                self.log_in(tool, account)

    def keep_off_shared(self, tool):
        """Move the agents from the human's own login of a CLI to arpp's own ones."""
        new = {a["name"]: runners.off_shared(self.cfg, a["name"], tool) for a in self.cfg["agents"]}
        new = {n: x for n, x in new.items() if x}
        if not new:
            self.say(f"nothing to move: add an account of {tool} for the agents first", 1)
            return
        for n, x in new.items():
            if not (self.set_agent(n, "account", x["account"]) and self.set_agent(n, "fallback", x["fallback"])):
                return
        self._usage_at = 0
        self.offer_restart(list(new))

    def add_account(self):
        def tool(st):
            st["tool"] = self.dlg.choose("Add an account of", [(t, t, "") for t in runners.CONFIG_VAR], filter_=False,
                                         start=st.get("tool"),
                                         help_="It is kept apart from your normal login: both stay logged in.")
            return st["tool"] and True

        def name(st):
            taken = {a for t, a in runners.accounts() if t == st["tool"]}
            free = next(n for n in ["second", "third", *(f"account{i}" for i in range(4, 99))] if n not in taken)
            st["name"] = self.dlg.text(f"New {st['tool']} account", st.pop("problem", "A name for it"), free,
                                       "Letters, digits, - and _. Next: its login.")
            if st["name"] is None:
                return None
            if st["name"] in taken or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", st["name"]):
                st["problem"] = "That name is taken: another one" if st["name"] in taken else "That name doesn't work: another one"
                return False
            return True
        import re
        st = steps(tool, name)
        if st and self.log_in(st["tool"], st["name"]):
            self.account_users(st["tool"], st["name"], new=True)

    def log_in(self, tool, account):
        """The CLI's own login in this terminal. True when it worked."""
        import argparse
        from .util import Fail
        if not account:
            self.outside(lambda: clis.login(tool))
            self._usage_at = 0
            return clis.check(tool)[0] is not False
        done = []

        def run():
            print(f"\033[H\033[2JLogging in to {tool} as '{account}'. In the browser, use the account you want to add.\n",
                  flush=True)
            try:
                runners.cmd_login(argparse.Namespace(tool=tool, account=account), self.cfg)
                done.append(1)
            except (Fail, OSError) as e:
                print(f"\n{e}")
            input("\nEnter goes back to arpp. ")
        try:
            self.outside(run)
        except Fail as e:
            self.say(str(e), 1)
        self._usage_at = 0
        self.say(f"{runners.key(tool, account)} is logged in" if done else f"{runners.key(tool, account)}: the login didn't finish",
                 2 if done else 1)
        return bool(done)

    def account_users(self, tool, account, new=False):
        """Tick the agents that may switch to this login; writes their fallback lists."""
        from .models import session_kind
        items, now = [], set()
        for a in self.cfg["agents"]:
            command = self.cfg["runtimes"].get(a.get("runtime"), "")
            if not command or session_kind(a["runtime"], command) != "fresh":
                continue                                      # only one-shot sessions can switch
            own = clis.tool_of(command)
            if (own, a.get("account", "")) == (tool, account):
                continue                                      # it is this agent's own login already
            items.append((a["name"], a["name"], f"normally on {runners.key(own, a.get('account', ''))}"))
            if any((clis.tool_of(self.cfg["runtimes"].get(c["runtime"], "")), c["account"]) == (tool, account)
                   for c in runners.choices(self.cfg, a["name"])[1:]) or new and own == tool:
                now.add(a["name"])
        if not items:
            self.say("no agent here can switch logins (that needs a one-shot runtime such as claude-once)", 1)
            return
        picked = self.dlg.ticks(f"Who may use {runners.key(tool, account)}?", items, preselect=now,
                                help_="They switch to it when their own login is used up.", yes="save")
        if picked is None:
            return
        changed = []
        for n, _, _ in items:
            old = next(a for a in self.cfg["agents"] if a["name"] == n).get("fallback", [])
            fb = runners.fallbacks(self.cfg, n, tool, account, n in picked)
            if fb != old:
                if not self.set_agent(n, "fallback", fb):
                    return
                changed.append(n)
        self._usage_at = 0
        self.offer_restart(changed)

    def offer_restart(self, changed):
        live = [n for n in changed if agent_window(n) in self.data.windows]
        if live and self.dlg.confirm("Restart them now?", f"{', '.join(live)} can use the change after a restart. "
                                     "A restart ends the session they are in; their work so far is kept.", "restart"):
            for n in live:
                self.restart(n)
        elif changed:
            self.say(f"saved for {', '.join(changed)}" + ("; it counts after a restart" if live else ""), 2)

    def feed_rows(self, full=False):
        from .commands.watch import Paint, describe
        p = Paint(False)
        quiet = () if full else ("eval_start", "rebase")    # bookkeeping: only in the full feed
        return [(ev, d) for ev in self.data.evs if not (ev["kind"] == "msg" and ev.get("to"))  # notes between agents
                and ev["kind"] not in quiet for d in [describe(ev, p, True)] if d]       # whole; the screen cuts

    def open_feed(self):
        """The feed full-screen: every line in full (wrapped), live, newest at the bottom."""
        from .util import parse_iso

        def lines():
            self.data.refresh()
            width = max(30, self.sc.size[1] - 30)
            out, prev_when, prev_agent, prev_day = [], None, None, None
            for ev, (sym, color, text) in self.feed_rows(full=True):
                try:
                    stamp = parse_iso(ev["ts"]).astimezone()
                    day, when = stamp.strftime("%A %d %B"), stamp.strftime("%H:%M")
                except (KeyError, ValueError):
                    day, when = prev_day, "--:--"
                if day != prev_day:
                    out += ([[]] if out else []) + [[("▌ ", "acc"), (day or "", "head")]]
                    prev_when = prev_agent = None
                parts = wrap(text, width)
                new_agent = ev["agent"] != prev_agent or when != prev_when
                style = "warn+bold" if ev["kind"] == "accept" else "dim" if color == 2 else ""
                out.append([(f"  {when if when != prev_when else '':<7}", "dim"),
                            (f"{ev['agent'][:10] if new_agent else '':<11}", f"agent:{ev['agent']}"),
                            (f"{sym or ' '} ", color), (parts[0], style)])
                out += [[(" " * 22, ""), (p, style)] for p in parts[1:]]
                prev_when, prev_agent, prev_day = when, ev["agent"], day
            return out or ["nothing has happened yet"]
        self.page("feed · live", lines(), live=lines)

    def open_agent(self, name):
        """The agent's view; after an action from it, the view comes back (Esc leaves it)."""
        while name in self.data.s["agents"] and not self.data.s["agents"][name]["retired"]:
            if self._open_agent(name) is None:
                return

    def _open_agent(self, name):
        from .commands.watch import Paint
        from .paths import ROOT, tmux_session_for
        a = self.data.s["agents"][name]
        target = f"{tmux_session_for(ROOT)}:{agent_window(name)}"

        # only what can be changed here gets a key: not a sub-agent, nor an agent on someone else's machine
        editable = self.level is None and name in [x["name"] for x in self.cfg["agents"]]
        leveled = clis.tool_of(runtime_of(self.cfg, name)[2]) in ("claude", "codex")

        def lines():
            from .commands.watch import describe
            from .models import bench as bench_text, cost_text, model_of, pretty, score
            from .state import CLOSED
            from .util import parse_iso
            self.data.refresh()
            s = self.data.s
            cfg = runners.as_running(self.cfg, name, agent_window(name) not in self.data.windows)
            standing_in = runtime_of(cfg, name)[0] != runtime_of(self.cfg, name)[0]
            runtime, model, command, how = runtime_of(cfg, name)
            tool = clis.tool_of(command)
            ok, login_text = clis.check_agent(cfg, name)
            real = tool not in NOTHING
            running = agent_window(name) in self.data.windows
            where = next((e.get("host") for e in self.data.evs if e["kind"] == "connected" and e["agent"] == name), None)
            stalled = name in s["stalled"] and running
            state = ("⚠ stalled", "bad+bold") if stalled else ("● running", "ok+bold") if running else \
                (f"● on {where}", "ok+bold") if where else ("○ stopped", "dim")
            head = [[("  ", ""), (name, f"agent:{name}+bold"), ("   ", ""), (a["role"], "dim")]
                    + ([("   ♛ lead", "warn+bold")] if name == self.holder() else []) + [("   ", ""), state], []]
            if stalled:
                why = (f"Its CLI exited right away 3 times in a row, so it was stopped. Usually {tool} isn't logged "
                       f"in or installed ({login_text}), or its command is wrong." if real else
                       "Its sessions kept ending, so it was stopped. It runs nothing (manual), so nothing is lost.")
                parts = wrap(why, max(30, self.sc.size[1] - 18))
                head += [[("  ", ""), (" STALLED ", "alert"), ("  " + parts[0], "bad")]]
                head += [[(" " * 13, ""), (p, "bad")] for p in parts[1:]]
                head += ([[(" " * 12, ""), (" s ", "key"), (" starts it again" + (", checking the login first" if real
                                                                                 else ""), "dim")]]
                         if self.may("launch") else []) + [[]]

            def row(label, value, vstyle="", note="", nstyle="dim"):
                return [(f"  {label:<10}", "dim"), (f"{value:<26}" if note else value, vstyle)] + \
                    ([("  " + note, nstyle)] if note else [])
            value, bench = score(self.cfg, model) if model else (None, None)
            pinned = model_of(cfg, name, default=False)
            if real:
                head.append(row("model", bench or pretty(model) or "unknown", "bold",
                                (f"stands in while {pretty(model_of(self.cfg, name))} can't be used" if running else
                                 f"used last; its first choice is {pretty(model_of(self.cfg, name))}") if standing_in else
                                " · ".join(x for x in ("" if pinned else f"{tool}'s default",
                                                       "m changes it" if editable else "") if x)))
                head.append(row("reasoning", effort_of(cfg, name) or "its CLI decides", "bold",
                                "e changes it" if editable and leveled else ""))
                head.append(row("score", f"{value:.0f}%" if value is not None else "unknown",
                                ("ok" if value >= 50 else "warn" if value >= 30 else "bad") if value is not None
                                else "dim", bench_text() + (": no score for this model yet" if value is None else "")))
                head.append(row("cost", cost_text(model) or "unknown", "",
                                "OpenRouter's free tier" if cost_text(model) == "free" else
                                "on that benchmark: a relative price, not your bill"))
                if ok is False:
                    head.append(row("sign-in", "✗ " + re.sub(r"^account '.*?' ", "", login_text), "bad",
                                    "starting it offers the login"))
            head.append(row("CLI", f"{tool or 'none'}", "bold", f"runtime {runtime or '?'} in arpp.toml"))
            if how == SESSION["interactive"]:           # a fresh session per task is the rule: nothing to say
                head.append(row("session", how, "", f"it may stop to ask you something: tmux attach -t {target}"))
            if command:
                head.append(row("command", command.replace("{prompt_q}", "<its prompt>"), "dim"))
            work = [e["id"] for e in s["experiments"].values() if e["agent"] == name and e["status"] not in CLOSED]
            head.append(row("work", f"{len(work)} open" if work else "nothing open", "bold" if work else "dim"))
            head += [[("            · ", "dim"), (x, "")] for x in work]
            head += [[], [("▌ ", "acc"), ("Recently", "head")]]
            p = Paint(False)
            prev = None
            mine = [(ev, d) for ev in self.data.evs if ev["agent"] == name for d in [describe(ev, p)] if d][-14:]
            for ev, (sym, color, text) in mine:
                try:
                    when = parse_iso(ev["ts"]).astimezone().strftime("%H:%M")
                except (KeyError, ValueError):
                    when = "--:--"
                head.append([(f"  {when if when != prev else '':<7}", "dim"), (f"{sym or ' '} ", color),
                             (text, "warn+bold" if ev["kind"] == "accept" else "dim" if color == 2 else "")])
                prev = when
            if not mine:
                head.append([("  nothing yet", "dim")])
            return head
        running = agent_window(name) in self.data.windows
        real = not runs_nothing(runtime_of(self.cfg, name)[2])
        keys = (([("x", "stop it"), ("r", "restart")] if running else [("s", "start it")])
                + ([("m", "model")] + ([("e", "reasoning")] if leveled else []) if real and editable else []) + [("l", "make lead"), ("d", "remove")]
                + ([("+", "sub-agent")] if "/" not in name and "spawn" in self.caps(name) else []))
        k = self.page(f"agent {name}", lines(), keys if self.level is None else [], live=lines, follow=False)
        if k is None:
            return None
        if self.level and k in ("l", "m", "e", "r", "x", "s", "d", "+") and not self.can("launch"):
            return k
        if k == "+" and "/" not in name and "spawn" in self.caps(name):
            self.add_subagent(name)
            return k
        if k == "l":
            self.take_lead(name)
        elif k == "m":
            self.change_model(name)
        elif k == "e":
            self.change_effort(name)
        elif k == "r" and self.logins_ok([name]):
            self.restart(name)
        elif k == "x":
            from .paths import ROOT, tmux_session_for
            tmux_close(tmux_session_for(ROOT), agent_window(name))
            self.say(f"stopped {name}; its work stays in the ledger (s in its view starts it again)", 2)
            self.data.slow_refresh(force=True)
        elif k == "s" and self.logins_ok([name]):
            self.act(f"start {name}", "launch", "--loop", "--only", name)
        elif k == "d":
            self.remove_agent(name)
        self.data.refresh(force=True)
        self.data.slow_refresh(force=True)
        return k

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

    def concerns(self, e):
        """What is unusual about accepting e now, in plain words (empty: nothing)."""
        from .permissions import review_state
        from .state import last_eval
        if not e["evals"]:
            return ["it hasn't been checked yet"]
        last = last_eval(e)
        ok, no = review_state(self.cfg, self.data.s, e, last["rev"])
        out = []
        if e.get("class") != "good":
            out.append(f"its check didn't pass ({last['verdict']})")
        if no:
            out.append(f"{', '.join(no)} asked for changes")
        need = self.cfg["review"]["min_approvals"] if self.cfg["review"]["required"] else 0
        if len(ok) < need:
            rev = last["rev"]
            uncounted = sorted({r["agent"] for r in e["reviews"] if r["verdict"] == "approve" and r["rev"] <= rev}
                               - set(ok))
            out.append((f"{', '.join(uncounted)}'s approval doesn't count (the lead or the author's team can't "
                        f"review)" if uncounted else "nobody has reviewed it yet")
                       + ": accepting counts as your review")
        return out

    def accept(self, e):
        concerns = self.concerns(e)
        v = f"v{len(self.data.s['versions'])}"
        text = f"Accept {e['id']} by {e['agent']} as {v}?"
        if concerns:
            text += "\n" + "\n".join("⚠ " + c[0].upper() + c[1:] + "." for c in concerns)
        text += "\nIf it was made on an older version, it is merged onto the newest and checked again first."
        if not self.dlg.confirm("Accept", text, "accept"):
            return
        extra = []
        if concerns:                              # recorded with the accept, so nobody has to ask why
            extra = ["--override", "accepted by the human as the lead: " + "; ".join(concerns)]
            if any(c.startswith("nobody has reviewed") for c in concerns):
                extra += ["--reviewed", "the human lead read the change"]
        self.act(f"accept {e['id']}", "--as", self.me, "accept", e["id"], *extra)

    def reject(self, e):
        why = self.dlg.text(f"Reject {e['id']}", "Why? One line: its author reads it, and it stays as a lesson.")
        if why:
            self.act(f"reject {e['id']}", "--as", self.me, "reject", e["id"], why, "--lesson", why)

    def add_task(self):
        """Title → area → size → who. Esc goes back one step."""
        from .state import known_areas, tier_of
        unit, s = self.unit(), self.data.s
        d = self.dlg

        def source(st):
            st["source"] = d.choose(f"New {unit}", [
                ("here", "Write it here", "a title and, if you like, details"),
                ("files", "From files in the project", "a spec or notes (.md, .txt) the agents should follow")],
                filter_=False, start=st.get("source"))
            return bool(st["source"]) or None

        def from_files(st):
            if st["source"] != "files":
                return "skip"
            from .paths import ROOT
            pick = d.files(f"New {unit} · which files describe it?", ROOT, preselect=st.get("files", []),
                           new="write a new file", help_="Tick the files the agents should read for it. Space ticks · "
                                                          "Enter done")
            if pick is None:
                return None
            if isinstance(pick, tuple):
                made = d.new_file(ROOT, pick[1])
                if made:
                    st["files"] = sorted(set(st.get("files", [])) | {made})
                return False
            if not pick:
                return False
            st["files"] = pick
            heading = next((ln.lstrip("# ").strip() for f in pick for ln in (ROOT / f).read_text(errors="replace")
                            .splitlines() if ln.strip()), "") if pick else ""
            st["text"] = f"{heading or 'Do what ' + ', '.join(pick) + ' describe'}\nRead: {', '.join(pick)}"
            return True

        def title(st):
            text = d.editor(f"New {unit}", text=st.get("text", ""), head="What should be done?",
                            body="Details" if unit == "task" else "Why it may help")
            if not text:
                return None
            st["text"] = text
            st["title"], _, st["details"] = text.partition("\n")
            return True

        def area(st):
            areas = sorted(known_areas(s)) if s else []
            if areas:
                pick = d.choose("Which part of the code?", [(a, a, "") for a in areas]
                                + [("", "+ a new area ...", "a part of the code, e.g. parser, ui, api")],
                                new="new area", start=st.get("area"),
                                help_="Pick one, or type a new name. Agents don't work in the same area at once.")
                if pick is None:
                    return None
                if pick:
                    st["area"] = pick
                    return True
            name = d.text(f"New {unit}", "Name the area (one or two words):", st.get("area", ""))
            if not name:
                return None if not areas else False
            st["area"] = name
            return True

        def size(st):
            if unit != "task":
                return "skip"
            st["size"] = d.choose("How hard is it?", [
                ("easy", "easy", "small and clear: goes to fast models first"),
                ("normal", "normal", "most work"),
                ("hard", "hard", "needs thought: goes to strong models first")], filter_=False,
                start=st.get("size", "normal"))
            return bool(st["size"]) or None

        def who(st):
            if unit != "task":
                return "skip"
            devs = [n for n, a in sorted(s["agents"].items()) if not a["retired"] and not a["parent"]
                    and "prereg" in self.cfg["roles"].get(a["role"], {}).get("can", [])]
            pick = d.choose("Who should do it?", [("", "whoever fits", "matched by size and model")]
                            + [(n, n, f"{runtime_label(self.cfg, n)} · {tier_of(self.cfg, n)}") for n in devs],
                            filter_=False, start=st.get("who", ""))
            if pick is None:
                return None
            st["who"] = pick
            return True

        st = steps(source, from_files, title, area, size, who)
        if not st:
            return
        extra = (["--size", st["size"]] + (["--for", st["who"]] if st.get("who") else [])) if unit == "task" else []
        if st["details"].strip():
            extra += ["--details" if unit == "task" else "--why", st["details"].strip()]
        self.act(unit, "--as", self.me or self.holder(), unit, st["title"], "--area", st["area"], *extra)

    def post(self):
        msg = self.dlg.text("Message to every agent", "What should they know?",
                            help_="It appears in their next session's notices.")
        if msg:
            self.act("post", "--as", self.me or self.holder(), "post", msg)

    def roster(self):
        """The agents of arpp.toml that are in the team now (an entry can stay after its agent left)."""
        known = (self.data.s or {}).get("agents", {})
        return [a["name"] for a in self.cfg["agents"] if a["name"] in known and not known[a["name"]]["retired"]]

    def stopped_agents(self):
        return [n for n in self.roster() if agent_window(n) not in self.data.windows]

    def several(self):
        """What m does now, in words, for the top box and the bottom line; "" with one agent or none to start or stop."""
        up = sum(agent_window(n) in self.data.windows for n in self.team())
        words = ["start"] * (len(self.team()) - up > 1) + ["stop"] * (up > 1)
        return "/".join(words) + " multiple agents" if words else ""

    def many_agents(self):
        """m: start or stop several at once; asks which of the two only when both are possible."""
        up = [n for n in self.team() if agent_window(n) in self.data.windows]
        down = self.stopped_agents()
        what = "start" if not up else "stop" if not down else self.dlg.choose("Several agents at once", [
            ("start", "Start agents", f"{len(down)} stopped"), ("stop", "Stop agents", f"{len(up)} running")], filter_=False)
        if what == "start":
            self.start_agents()
        elif what == "stop":
            self.stop_agents()

    def start_agents(self):
        from .paths import ROOT, tmux_session_for
        roster = self.stopped_agents()
        if not roster:
            self.say("every agent here is already running (m stops them)" if self.cfg["agents"] else
                     "nobody to start: / adds an agent", 1)
            return
        if len(roster) > 1:
            roster = self.pick_agents("Which agents start?", roster, "start")
            if not roster:
                return
        rows, real, interactive = [], 0, False
        for n in roster:
            cfg = runners.as_next(self.cfg, n)     # what it starts with: a stand-in if its own is used up
            _, model, command, how = runtime_of(cfg, n)
            tool = clis.tool_of(command)
            ok, text = clis.check_agent(cfg, n)
            login = ("runs nothing", BOX_DIM)
            if tool not in NOTHING:
                real += 1
                interactive |= how == SESSION["interactive"]
                login = (("✓ " if ok else "✗ " if ok is False else "? ") + text.replace("Logged in using ", "")
                         .replace("logged in (", "").rstrip(")"), BOX_OK if ok else BOX_BAD if ok is False else BOX_DIM)
            from .models import cost_text
            rows.append([(n, BOX_ACC), (self.data.s["agents"].get(n, {}).get("role", "?"), BOX_DIM),
                         (runtime_label(cfg, n), 0), (cost_text(model) or "—", BOX_DIM),
                         login])
        rows.sort(key=lambda r: r[4][0] == "runs nothing")       # the ones that run a model first
        if not self.dlg.table(f"Start {len(roster)} agent{'s' if len(roster) > 1 else ''}", f"Each agent runs its own CLI in its own window of tmux "
                              f"session {tmux_session_for(ROOT)}, as you: with your login of that CLI, or an API key. "
                              + ("They pick up" if real == len(rows) else f"{real} of them run a model; they pick up") + " where they left off.",
                              [("AGENT", 0), ("ROLE", 0), ("MODEL", 0), ("COST", 0), ("SIGN-IN", 0)], rows,
                              "An interactive session may stop to ask you something: answer in its window "
                              "(Enter on the agent shows it)." if interactive else "", "start"):
            return
        self.say("starting the agents ...")
        self.draw()
        self.scr.refresh()
        self.act("start", "launch", "--loop", "--only", *roster)

    def logins_ok(self, names):
        """Every agent here can sign in (its CLI is installed and logged in, or it has its API key), or the
        human chose to go on anyway. Esc goes back."""
        while True:
            missing = {}
            for n in names:
                tool = clis.tool_of(runtime_of(self.cfg, n)[2])
                ok, text = clis.check_agent(self.cfg, n)
                if ok is False:
                    missing.setdefault((tool, text), []).append(n)
            if not missing:
                return True
            opts = []
            for (tool, text), who in missing.items():
                if text.startswith("API key"):
                    opts.append((f"key:{tool}", f"Save the {clis.KEY_NAMES[tool]} API key", f"for {', '.join(who)}"))
                    continue
                if tool in clis.LOGIN and "not installed" not in text:
                    account = next((a.get("account", "") for a in self.cfg["agents"] if a["name"] == who[0]), "") \
                        if text.startswith("account '") else ""
                    opts.append((f"login:{runners.key(tool, account)}", f"Log in to {runners.key(tool, account)}", f"in this terminal; for {', '.join(who)}"))
                if tool in clis.KEY_VARS:
                    opts.append((f"use:{tool}", f"Give {', '.join(who)} an API key instead",
                                 "your own login stays as it is"))
            opts += [("go", "Start anyway", "they fail at once, and stall after 3 tries"), ("", "Cancel", "")]
            pick = self.dlg.choose("Some agents can't sign in", opts, filter_=False,
                                   help_="Each agent runs its CLI as you: with your login of it, or with an API key.\n"
                                   + "\n".join(f"✗ {', '.join(who)}: {tool}: {text}"
                                               for (tool, text), who in missing.items()))
            if not pick:
                return False
            if pick == "go":
                return True
            what, tool = pick.split(":", 1)
            if what == "login":
                tool, _, account = tool.partition("-")
                clis._cache.pop((tool, account), None)
                self.log_in(tool, account)
            elif what == "key":
                self.get_key(tool)
            elif what == "use" and (clis.key_saved(tool) or self.get_key(tool)):
                for (tl, tx), who in missing.items():
                    if tl == tool and not tx.startswith("API key"):
                        for n in who:
                            self.set_agent(n, "auth", "api-key")

    def get_key(self, tool):
        """Save the API key for a CLI's api-key agents: from the shell, or pasted. True when saved."""
        name = clis.KEY_NAMES.get(tool, tool)
        var = clis.key_in_shell(tool)

        def source(st):
            if not var:
                st["how"] = "paste"
                return "skip"
            st["how"] = self.dlg.choose(f"{name} API key", [
                ("shell", f"Use ${var} from your shell", "arpp keeps a copy; your shell is unchanged"),
                ("paste", "Paste a different key", "")], filter_=False, start=st.get("how"),
                help_=f"Only agents set to use an API key load it, in their own window. Your own {tool} login is "
                      f"never changed.")
            return bool(st["how"]) or None

        def paste(st):
            if st["how"] == "shell":
                st["key"] = os.environ[var]
                return "skip"
            st["key"] = self.dlg.text(f"{name} API key", "Paste the key:", secret=True,
                                      help_=f"Kept in {clis.key_file(tool)} (only you can read it), never in the "
                                            f"project. Only agents set to use an API key load it, in their own "
                                            f"window: your own {tool} login and your shell are never changed.")
            return bool(st["key"]) or None
        st = steps(source, paste)
        if not st:
            return False
        clis.save_key(tool, st["key"].strip())
        self.say(f"{name} key saved" + (f" (from ${var})" if st["how"] == "shell" else ""), 2)
        return True

    def choose_auth(self, name, tool, current=""):
        """"login" or "api-key" for an agent (None: back). Asks for the key when there is none yet."""
        if tool not in clis.KEY_VARS:
            return "login"
        while True:
            ok, text = clis.check(tool)
            saved = clis.key_saved(tool)
            pick = self.dlg.choose(f"How does {name} sign in to {tool}?", [
                ("login", f"Your {tool} login", f"{'✓ ' if ok else '✗ ' if ok is False else ''}{text}; "
                                                f"what you use when you run {tool} yourself"),
                ("api-key", f"An {clis.KEY_NAMES[tool]} API key", ("saved" if saved else "you give it next")
                 + "; billed to the key")], filter_=False, start=current or "login",
                help_=f"Either way your own {tool} login stays as it is: a key is loaded only in {name}'s window.")
            if pick is None:
                return None
            if pick == "login" or saved or self.get_key(tool):
                return pick

    def change_auth(self, name):
        tool = clis.tool_of(runtime_of(self.cfg, name)[2])
        if tool not in clis.KEY_VARS:
            self.say(f"{name} runs {tool or 'nothing'}: nothing to sign in to", 1)
            return
        entry = next((a for a in self.cfg["agents"] if a["name"] == name), {})
        auth = self.choose_auth(name, tool, entry.get("auth", "login"))
        if auth is None or not self.set_agent(name, "auth", "" if auth == "login" else auth):
            return
        running = agent_window(name) in self.data.windows
        self.say(f"{name} signs in with {'an API key' if auth == 'api-key' else 'your ' + tool + ' login'}"
                 + ("; restarting it" if running else "; from its next start"), 2)
        if running:
            self.restart(name)

    def pick_agents(self, title, names, yes):
        """Some of these agents: all are ticked at first, Space unticks. Enter only ever submits the ticks."""
        pick = self.dlg.ticks(title, [(n, n, runtime_label((runners.as_next if yes == "start" else runners.as_running)(self.cfg, n), n)) for n in names], yes=yes)
        if pick == []:
            self.say(f"nobody was ticked: no agent to {yes}", 3)
        return pick

    def start_one(self, name):
        if name in self.elsewhere() or name not in [a["name"] for a in self.cfg["agents"]]:
            self.say(f"{name} isn't started from here", 1)
        elif agent_window(name) in self.data.windows:
            self.say(f"{name} is already running (/start shows the others)", 3)
        elif self.logins_ok([name]) and self.dlg.confirm(f"Start {name}", f"Start {name} with {runtime_label(runners.as_next(self.cfg, name), name)}?",
                                                         "start"):
            self.act(f"start {name}", "launch", "--loop", "--only", name)

    def stop_one(self, name):
        from .paths import ROOT, tmux_session_for
        if agent_window(name) not in self.data.windows:
            self.say(f"{name} isn't running here (/stop shows the others)", 3)
        elif self.dlg.confirm(f"Stop {name}", f"Stop {name}? Only this agent; its work stays in the ledger.", "stop"):
            tmux_close(tmux_session_for(ROOT), agent_window(name))
            self.say(f"stopped {name}", 2)
            self.data.slow_refresh(force=True)

    def stop_agents(self):
        from .commands.console import stop_agents
        from .paths import ROOT, tmux_session_for
        running = [n for n in self.team() if agent_window(n) in self.data.windows]
        if not running:
            self.say("no agents are running here", 1)
            return
        pick = self.pick_agents("Which agents stop?", running, "stop") if len(running) > 1 else (
            running if self.dlg.confirm("Stop the agent", f"Stop {running[0]}? Its work stays in the ledger.",
                                        "stop") else None)
        if not pick:
            return
        if len(pick) == len(running):             # all of them: the whole session, as before
            _, out = capture(stop_agents)
            self.say(out.strip().splitlines()[0] if out.strip() else "stopped", 2)
        else:
            for n in pick:
                tmux_close(tmux_session_for(ROOT), agent_window(n))
            self.say(f"stopped {', '.join(pick)}", 2)
        self.data.slow_refresh(force=True)

    def add_agent(self, team=False):
        """Name → role → CLI → model → sign-in. Esc goes back one step (from the first, it cancels).
        team=True: a sub-team instead: its name, how many, its focus, then the same steps for all of them."""
        roles = self.cfg["roles"]

        from .models import session_kind
        runtimes = self.cfg["runtimes"]

        def tool(st):
            return st["tool"]

        def runtimes_of(name):
            """[(runtime, kind)] that run this CLI ("nothing" = the ones that run no model)."""
            return [(r, session_kind(r, cmd)) for r, cmd in runtimes.items()
                    if (clis.tool_of(cmd) if name != "nothing" else "") == name or (name == "nothing"
                                                                                   and runs_nothing(cmd))]

        def ask_how_many(st):
            n = self.dlg.choose("How many agents?", [(str(i), str(i), "the next questions are asked once, for all"
                                                      if i > 1 else "") for i in (1, 2, 3, 4, 5, 6, 8, 10)],
                                filter_=False, start=st.get("count", "1"))
            st["count"] = n
            return bool(n) or None

        def ask_name(st):
            many = int(st.get("count", "1")) > 1
            st["name"] = self.dlg.name("Add agents" if many else "Add an agent",
                                       "Their names start with:" if many else "Its name:", st.get("name", ""),
                                       help_=f"They are called <name>-1 ... <name>-{st['count']}." if many else
                                       "A new member of the team.")
            taken = set((self.data.s or {}).get("agents", {})) | {x["name"] for x in self.cfg["agents"]}
            if st["name"] and (st["name"] in taken if not many else any(n.startswith(st["name"] + "-") for n in taken)):
                self.say(f"{st['name']} is already in the team", 1)
                return False
            return bool(st["name"]) or None

        def ask_role(st):
            st["role"] = self.dlg.choose(f"{st['name']}'s role", [
                (r, r, ROLE_TEXT.get(r, ", ".join(spec["can"]))) for r, spec in roles.items()
                if "accept" not in spec["can"]], filter_=False,
                start=st.get("role") or next((r for r in ("developer", "researcher") if r in roles), None))
            return bool(st["role"]) or None

        def ask_cli(st):
            tools = []
            for cmd in runtimes.values():
                name = "nothing" if runs_nothing(cmd) else clis.tool_of(cmd)
                if name not in tools:
                    tools.append(name)
            labels = {"claude": "Claude Code", "codex": "Codex", "gemini": "Gemini CLI", "agy": "Antigravity (Gemini)",
                      "nothing": "nothing (manual): it prints its prompt, to try arpp for free"}
            st["tool"] = self.dlg.choose(f"Which CLI runs {st['name']}", [
                (n, n if n != "nothing" else "manual", labels.get(n, n)) for n in tools], filter_=False,
                start=st.get("tool") or "claude",
                help_=f"{st['name']} runs it in its own tmux window. Next: the model, and how it signs in.")
            return bool(st["tool"]) or None

        def ask_model(st):
            if tool(st) == "nothing":
                st["model"] = ""
                return "skip"
            model = self.pick_model(st["name"], tool(st), st.get("model", ""))
            if model is None:
                return None
            st["model"] = model
            return True

        def ask_auth(st):
            if tool(st) == "nothing":
                st["auth"] = "login"
                return "skip"
            st["auth"] = self.choose_auth(st["name"], tool(st), st.get("auth", "login"))
            return bool(st["auth"]) or None

        def pick_runtime(st):
            """A fresh session per task, without asking; one long session only for a CLI that has nothing else."""
            st["runtime"] = min(runtimes_of(tool(st)), key=lambda o: o[1] != "fresh")[0]
            return "skip"
        taken = set((self.data.s or {}).get("agents", {})) | {x["name"] for x in self.cfg["agents"]}

        def ask_team(st):
            st["team"] = self.dlg.name("Add a sub-team", "The sub-team's name:", st.get("team", ""),
                                       help_="A few agents with the same settings and one focus, grouped together "
                                             "in TEAM. They are called <name>-1, <name>-2, ...")
            if st["team"] and (not st["team"].replace("-", "").replace("_", "").isalnum()
                               or any(n.startswith(st["team"] + "-") for n in taken)):
                self.say("pick another name: one word, not used yet", 1)
                return False
            st["name"] = f"{st['team']}-*" if st["team"] else ""
            return bool(st["team"]) or None

        def ask_count(st):
            n = self.dlg.choose(f"How many agents in {st['team']}?", [(str(i), str(i), "") for i in range(2, 7)],
                                filter_=False, start=st.get("count", "3"))
            st["count"] = n
            return bool(n) or None

        def ask_focus(st):
            st["focus"] = self.dlg.text(f"{st['team']}'s focus", "What does this sub-team work on?",
                                        st.get("focus", ""), help_="Each of its agents is told this, and prefers "
                                        "work about it. Empty: no particular focus.")
            return st["focus"] is not None or None
        flow = ([ask_team, ask_count, ask_focus] if team else [ask_how_many, ask_name]) + [
            ask_role, ask_cli, ask_model, ask_auth, pick_runtime]
        a = steps(*flow)
        if not a:
            return
        role, runtime, model = a["role"], a["runtime"], a["model"]
        extra = {"model": model} if model else {}
        if a["auth"] == "api-key":
            extra["auth"] = "api-key"
        if team:
            extra |= {"team": a["team"]} | ({"focus": a["focus"].replace('"', "'")} if a["focus"] else {})
            names = [f"{a['team']}-{i}" for i in range(1, int(a["count"]) + 1)]
        elif int(a.get("count", "1")) > 1:
            names = [f"{a['name']}-{i}" for i in range(1, int(a["count"]) + 1)]
        else:
            names = [a["name"]]
        self.create_agents(names, role, runtime, extra, team_label=a["team"] if team else None)

    def create_agents(self, names, role, runtime, extra, team_label=None):
        """Write the agents to arpp.toml's team list, then start them if the team runs (else they join)."""
        from .paths import CONFIG
        team = bool(team_label)
        with open(CONFIG, "a") as f:
            for i, name in enumerate(names):
                f.write(f'\n[[agents]]\nname = "{name}"\nrole = "{role}"\nruntime = "{runtime}"\n'
                        + "".join(f'{k} = "{v}"\n' for k, v in extra.items())
                        + ("team_lead = true\n" if team and i == 0 else ""))     # the first one leads the sub-team
        for i, name in enumerate(names):
            self.cfg["agents"].append({"name": name, "role": role, "runtime": runtime} | extra
                                      | ({"team_lead": True} if team and i == 0 else {}))
        label = f"sub-team {team_label}" if team else names[0] if len(names) == 1 else f"{len(names)} agents"
        if self.data.agents_up and self.logins_ok(names):
            self.act(f"add {label}", "launch", "--loop", "--only", *names)
        else:
            for name in names:
                self.act(f"add {name}", "--as", name, "join", "--role", role)
            self.say(f"{label} ({len(names)} × {role}, {runtime}, led by {names[0]}) joined the team; s starts the agents"
                     if team else f"{label} ({role}, {runtime}) joined the team; s starts the agents", 2)

    QUICK_PREFIX = {"developer": "dev", "reviewer": "rev", "researcher": "res", "analyst": "ana"}

    def quick_add(self, arg):
        """`add 3`, `add 2 reviewers`, `add 4 codex`, `add 3 like carl`: several agents with one confirmation.
        Without `like`: the CLI most of the team uses, its default model, fresh sessions, your sign-in."""
        import re
        from collections import Counter
        from .models import session_kind
        words = arg.lower().split()
        n = int(words[0]) if words and words[0].isdigit() else 1
        words = words[1:] if words and words[0].isdigit() else words
        if not 1 <= n <= 20:
            self.say("between 1 and 20 at a time", 1)
            return
        roles = [r for r in self.cfg["roles"] if "accept" not in self.cfg["roles"][r]["can"]]
        like = words[words.index("like") + 1] if "like" in words[:-1] else None
        extra = {}
        if like:
            entry = next((x for x in self.cfg["agents"] if x["name"] == like), None)
            if not entry:
                self.say(f"no agent called {like} in arpp.toml's team list", 1)
                return
            role, runtime = entry["role"], entry.get("runtime", "manual")
            extra = {k: entry[k] for k in ("model", "auth") if entry.get(k)}
            if role not in roles:
                role = next((r for r in ("developer", "researcher") if r in roles), roles[0])
            stem = re.sub(r"-\d+$", "", like)
        else:
            role = next((r for r in roles for w in words if w.rstrip("s") == r or w == r), None) \
                or next((r for r in ("developer", "researcher") if r in roles), roles[0])
            tools = Counter(clis.tool_of(runtime_of(self.cfg, x["name"])[2]) for x in self.cfg["agents"])
            tools = [t for t, _ in tools.most_common() if t not in NOTHING]
            tool = next((w for w in words if w in ("claude", "codex", "gemini", "agy", "manual")), None) or \
                (tools[0] if tools else "claude")
            options = [(r, session_kind(r, c)) for r, c in self.cfg["runtimes"].items()
                       if (runs_nothing(c) if tool == "manual" else clis.tool_of(c) == tool)]
            if not options:
                self.say(f"no runtime in arpp.toml runs {tool}", 1)
                return
            runtime = sorted(options, key=lambda o: o[1] != "fresh")[0][0]
            stem = self.QUICK_PREFIX.get(role, role[:3])
        taken = set((self.data.s or {}).get("agents", {})) | {x["name"] for x in self.cfg["agents"]}
        names, i = [], 1
        while len(names) < n:
            if f"{stem}-{i}" not in taken:
                names.append(f"{stem}-{i}")
            i += 1
        model = extra.get("model") or f"{clis.tool_of(self.cfg['runtimes'].get(runtime, '')) or 'its CLI'}'s default"
        ok = self.dlg.confirm(f"Add {n} agent{'s' if n > 1 else ''}", f"{', '.join(names)}\n{role} · {runtime} · "
                              f"{model} · {'API key' if extra.get('auth') == 'api-key' else 'your login'}\n"
                              + ("They start right away." if self.data.agents_up else "They join; s starts them."),
                              "add them" if n > 1 else "add it")
        if ok:
            self.create_agents(names, role, runtime, extra)

    def pick_model(self, who, tool, current=""):
        """A model for `tool` from the benchmark list, best first; "" = the CLI's default; None = cancelled."""
        from .models import choices, cli_default, cost_text, score
        default = cli_default(tool)
        dv = score({}, default)[0] if default else None
        opts = [("=default", f"{tool}'s default".ljust(20), f"{dv:>3.0f}%   {cost_text(default) or '?':<12}  {default}"
                 if dv is not None else (default or "whatever it is set to"))]
        opts += [(mid, name.ljust(20), f"{v:>3.0f}%   {cost_text(mid) or '?':<12}  {mid}") for mid, name, v in choices(tool)]
        if not choices(tool):
            opts += [("=type", "type a model id", f"passed to {tool}")]
        pick = self.dlg.choose(f"{who}: which model?", opts, start=current or "=default", new="use model id",
                               help_="Best first. Score: Terminal-Bench 4; cost: per benchmark task (Vals AI), "
                                     "to compare models, not your bill. Type to filter, or any model id.")
        if pick is None:
            return None
        if pick == "=type":
            typed = self.dlg.text(f"{who}: model id", f"The model {tool} should run:")
            return typed if typed else self.pick_model(who, tool, current)
        return "" if pick == "=default" else pick

    def set_agent(self, name, key, value):
        """Set (or remove, value "" or []) one field of an agent's [[agents]] entry in arpp.toml."""
        import re
        import tomllib
        from .paths import CONFIG
        text = CONFIG.read_text()
        m = re.search(r'\[\[agents\]\]\nname = "' + re.escape(name) + r'"[^\n]*\n(?:[a-z_]+ = .*\n?)*', text)
        if not m:
            self.say(f"{name} isn't in arpp.toml's team list on this machine", 1)
            return False
        block = re.sub(rf"^{key} = .*\n?", "", m.group(0), flags=re.M)
        if value:
            block = block.rstrip("\n") + f"\n{key} = {runners.toml_value(value)}\n"
        text = text[:m.start()] + block + text[m.end():]
        try:                                      # e.g. a list written over several lines: don't break the file
            found = next(a for a in tomllib.loads(text)["agents"] if a["name"] == name)
            if (found.get(key) or "") != (value or ""):
                raise ValueError
        except (ValueError, KeyError, StopIteration):
            self.say(f"couldn't change {key} of {name} in arpp.toml: put its settings on one line each", 1)
            return False
        CONFIG.write_text(text)
        entry = next((a for a in self.cfg["agents"] if a["name"] == name), None)
        if entry is not None:
            entry.pop(key, None)
            if value:
                entry[key] = value
        return True

    def change_model(self, name):
        from .models import model_of
        runtime, _, command, _ = runtime_of(self.cfg, name)
        tool = clis.tool_of(command)
        if tool in NOTHING:
            self.say(f"{name} runs nothing ({runtime}): give it a real CLI first (in arpp.toml)", 1)
            return
        model = self.pick_model(name, tool, model_of(self.cfg, name, default=False))
        if model is None or not self.set_agent(name, "model", model):
            return
        running = agent_window(name) in self.data.windows
        self.say(f"{name} now runs {model or tool + chr(39) + 's default model'}"
                 + ("; restarting it" if running else "; it uses it from its next start"), 2)
        if running:
            self.restart(name)

    def change_effort(self, name):
        """How hard the agent's model thinks ([[agents]] effort)."""
        from .models import EFFORTS, effort_of, tool_of
        if tool_of(runtime_of(self.cfg, name)[2]) not in ("claude", "codex"):
            self.say(f"{name}'s level is part of its model's name: m changes it", 3)
            return
        note = {"low": "quick, small tasks", "medium": "the default", "high": "uses up the subscription sooner",
                "xhigh": "much sooner", "max": "by far the most expensive"}
        level = self.dlg.choose(f"How hard does {name} think?", [(e, e, note[e]) for e in EFFORTS], filter_=False,
                                start=effort_of(self.cfg, name))
        if level and self.set_agent(name, "effort", level):
            self.offer_restart([name])

    def choose_lead(self):
        from .models import agent_score, cost_text, model_of
        s = self.data.s
        last = (s["lease"] or {}).get("holder")
        ranked = sorted(self.team(), key=lambda n: -(agent_score(self.cfg, n) or -1))
        opts = [(n, f"{n:<10}", f"{s['agents'][n]['role']:<11}{runtime_label(self.cfg, n):<24}"
                 f"{cost_text(model_of(self.cfg, n))}" + ("  (the lead now)" if n == last else "")) for n in ranked]

        def pick(st):
            st["who"] = self.dlg.choose("Who should lead?", opts, filter_=False, start=st.get("who") or last,
                                        help_="Best model first (Terminal-Bench 4.0 score). The lead accepts or "
                                              "rejects work.")
            return bool(st["who"]) or None
        st = steps(pick, lambda st: self.confirm_lead(st["who"]))
        if st:
            self.make_lead(st["who"])

    def take_lead(self, name):
        if self.confirm_lead(name):
            self.make_lead(name)

    def confirm_lead(self, name):
        runtime, _, command, how = runtime_of(self.cfg, name)
        warn = ""
        if command and runs_nothing(command):
            warn = (f"\n{name} runs nothing ({runtime}): no agent would make the decisions; you would make "
                    f"them here in its place.")
        elif not command:
            warn = f"\n{name} is not in this machine's team list, so it may not be running anywhere."
        return self.dlg.confirm("Change the lead", f"Make {name} the lead? Everyone is told; if {name}'s role "
                                                   f"can't accept work, it swaps roles with the old lead.{warn}",
                                "yes") or None

    def make_lead(self, name):
        if self.act(f"handover {name}", "handover", name):
            self.me = name

    def add_subagent(self, parent):
        """A sub-agent of `parent` (parent/name): its own workspace, a task from the parent's work, and the
        parent's runtime. It starts at once when the parent runs."""
        def ask_name(st):
            st["name"] = self.dlg.name(f"A sub-agent for {parent}", "Its name:", st.get("name", ""),
                                       help_=f"It is called {parent}/<name>, works in its own copy of the code and "
                                             f"hands its work to {parent}.")
            if st["name"] and f"{parent}/{st['name']}" in self.data.s["agents"]:
                self.say(f"{parent}/{st['name']} already exists", 1)
                return False
            return bool(st["name"]) or None

        def ask_task(st):
            st["task"] = self.dlg.text(f"{parent}/{st['name']}'s task", "What should it do?", st.get("task", ""),
                                       help_=f"Empty: it asks {parent}.")
            return st["task"] is not None or None
        st = steps(ask_name, ask_task)
        if not st:
            return
        launch = ["--launch"] if agent_window(parent) in self.data.windows and \
            not runs_nothing(runtime_of(self.cfg, parent)[2]) else []
        self.act(f"sub-agent {parent}/{st['name']}", "--as", parent, "spawn", st["name"],
                 *(["--task", st["task"]] if st["task"] else []), *launch)

    def invite_person(self):
        """Invite a person: a name and a level, then the line they run on their machine."""
        from .people import LEVEL_TEXT, LEVELS, people

        def ask_name(st):
            st["name"] = self.dlg.name("Invite a person", "Their name:", st.get("name", ""),
                                       help_="They see this project's console on their own machine. What they may "
                                             "change depends on the level you pick next.")
            return bool(st["name"]) or None

        def ask_level(st):
            st["level"] = self.dlg.choose(f"What may {st['name']} do?", [
                (lv, lv, LEVEL_TEXT[lv]) for lv in LEVELS], filter_=False, start=st.get("level", "contribute"))
            return bool(st["level"]) or None

        def ask_how(st):
            import shutil
            st["how"] = self.dlg.choose(f"How does {st['name']} connect?", [
                ("link", "Through a link", "from anywhere, encrypted; Cloudflare passes it on"
                 + ("" if shutil.which("cloudflared") else " (first: brew install cloudflared)")),
                ("network", "Same network", "both computers in the same Wi-Fi or VPN; not encrypted")],
                filter_=False, start=st.get("how", "link"),
                help_="Either way they need arpp on their computer. Only watching? /share needs nothing there.")
            return bool(st["how"]) or None
        st = steps(ask_name, ask_level, ask_how)
        if not st:
            return
        import socket
        link = st["how"] == "link"
        if link:
            self.busy_line("asking Cloudflare for a link …")
        code, out = run_arpp("invite", st["name"], "--level", st["level"], *(["--link"] if link else []))
        if code or "Their code:" not in out:
            self.page("couldn't invite them", out.splitlines())
            return
        invite_code = out.split("Their code:")[1].split()[0]
        host = socket.gethostname().split(".")[0]
        copied = self.copy(f"arpp connect {invite_code}")
        others = [f"  {n:14} {v['level']:11} {LEVEL_TEXT[v['level']]}" for n, v in sorted(people().items())]
        self.page(f"invite {st['name']}", [
            [("▌ ", "acc"), (f"{st['name']} may {st['level']}", "head"), (f": {LEVEL_TEXT[st['level']]}", "dim")], "",
            [("  On their computer, with arpp installed", "dim"), (" (copied)" if copied else "", "dim")], "",
            [("  ", 0), (f" arpp connect {invite_code} ", "key")], "",
            *(["  It works from anywhere, as long as you share. A new link later: they run  arpp connect LINK  in "
               "their copy."] if link else
              ["  It finds this computer on the same network by itself. Over a VPN: "
               f"arpp connect {invite_code}@{host}"]), "",
            [("  · The code works once, for a day. Starting and stopping the team stays with you.", "dim")],
            [("  · Invite only people you trust: their code runs on this computer when it is checked.", "dim")],
            [("  · Encrypted on the way; it passes through Cloudflare. /share ends the link." if link else
              "  · The connection is not encrypted: use it on a network you trust.", "dim")],
            "", [("▌ ", "acc"), ("Everyone invited", "head")], *others])

    def copy(self, text):
        return Path("/usr/bin/pbcopy").exists() and subprocess.run(["/usr/bin/pbcopy"], input=text, text=True).returncode == 0

    def busy_line(self, text):
        """One line at the bottom while something slow runs."""
        h, w = self.sc.size
        with contextlib.suppress(curses.error):
            self.scr.addnstr(h - 1, 0, f" {text}".ljust(w - 1), w - 1, curses.A_REVERSE)
        self.scr.refresh()

    def share(self):
        """Show the project in a browser: a link and a code for one person; or end the link."""
        from . import web
        note = web.shared()
        if note:
            what = self.dlg.choose("Shared now", [
                ("code", "Let someone watch", "a code for one more person"),
                ("stop", "Stop sharing", "the link ends for everyone" + (", also for people who joined through it"
                                                                          if note.get("join") else ""))],
                filter_=False, help_=note["url"])
            if what == "stop":
                web.stop_sharing()
            if what != "code":
                return
        name = self.dlg.name("Share: watch in a browser", "Who is it for?", "",
                             help_="They open a link, type a code and see the score, the team and the ledger, also on a "
                                   "phone. They can't change anything and install nothing.")
        if not name:
            return
        self.busy_line("asking Cloudflare for a link …")
        code, out = run_arpp("share", name, "--background")
        if code or "Their code:" not in out or "The link:" not in out:
            self.page("couldn't share it", out.splitlines())
            return
        url, key = (out.split(x)[1].split()[0] for x in ("The link:", "Their code:"))
        copied = self.copy(url)
        self.page(f"share with {name}", [
            [("▌ ", "acc"), (f"{name} can watch", "head"), (", and change nothing", "dim")], "",
            [("  Link   ", "dim"), (f" {url} ", "key"), ("   (copied)" if copied else "", "dim")],
            [("  Code   ", "dim"), (f" {key} ", "key")], "",
            [("  · The code works once, for a day; that browser then stays signed in.", "dim")],
            [("  · A new link can take a minute to open. It works while this computer is on.", "dim")],
            [("  · /share again: a code for someone else, or stop sharing.", "dim")]])

    def add_own_agent(self):
        """A person adds an agent of their own: it runs on their machine, with their own sign-in."""
        from . import remote
        from .models import session_kind
        from .paths import ROOT

        def ask_name(st):
            st["name"] = self.dlg.name("Add an agent of your own", "Its name:", st.get("name", ""),
                                       help_="It runs here, on your machine, with your own sign-in (claude, codex, "
                                             "...), and joins the team like any other agent.")
            if st["name"] and st["name"] in self.data.s["agents"]:
                self.say(f"{st['name']} already exists; pick another name", 1)
                return False
            return bool(st["name"]) or None

        def ask_role(st):
            st["role"] = self.dlg.choose(f"{st['name']}'s role", [
                (r, r, ROLE_TEXT.get(r, ", ".join(spec["can"]))) for r, spec in self.cfg["roles"].items()
                if "accept" not in spec["can"]], filter_=False, start=st.get("role"))
            return bool(st["role"]) or None

        def ask_runtime(st):
            st["runtime"] = self.dlg.choose("What runs it here?", [
                (r, r, cmd.split()[0]) for r, cmd in self.cfg["runtimes"].items()
                if session_kind(r, cmd) != "interactive" or f"{r}-once" not in self.cfg["runtimes"]], start=st.get("runtime"))
            return bool(st["runtime"]) or None
        st = steps(ask_name, ask_role, ask_runtime)
        if not st:
            return
        code, out = run_arpp("remote", st["name"], "--role", st["role"])
        line = next((x.strip() for x in out.splitlines() if x.strip().startswith("arpp connect")), None)
        if code or not line:
            self.page("couldn't add it", out.splitlines())
            return
        words = line.split()
        folder = ROOT.parent / f"{ROOT.name}-{st['name']}"
        self.outside(lambda: subprocess.run([*remote.arpp_command(), "connect", words[2], words[3], "--dir",
                                             str(folder), "--runtime", st["runtime"]]))
        self.say(f"{st['name']} runs here, in {folder}", 2)

    def outside(self, fn):
        outside(self.scr, fn)
        self.data.refresh(force=True)
        self.data.slow_refresh(force=True)

    def remove_agent(self, name):
        import re
        from .paths import CONFIG, ROOT, tmux_session_for
        if name == self.holder():
            self.say(f"{name} is the lead: hand the lead to someone else first (l)", 1)
            return
        if not self.dlg.confirm("Remove from the team", f"Remove {name} from the team?\nIts window stops and it "
                                f"leaves the team list in arpp.toml. Its open work stays in the ledger.", "remove"):
            return
        tmux_close(tmux_session_for(ROOT), agent_window(name))
        text = CONFIG.read_text()
        CONFIG.write_text(re.sub(r'\n?\[\[agents\]\]\nname = "' + re.escape(name) + r'"[^\n]*\n(?:[a-z_]+ = .*\n?)*', "\n",
                                 text))
        self.cfg["agents"] = [a for a in self.cfg["agents"] if a["name"] != name]
        self.act(f"remove {name}", "--as", self.holder(), "retire", name)

    def restart(self, name):
        from .commands.console import restart_window
        _, out = capture(restart_window, name)
        self.say(out.strip() or "restarted", 2)

    # ---- the command bar (above the keys): type to find a command, Tab completes, Enter runs it
    def bar_commands(self):
        """[(text, argument hint, description, run(arg))]: what the bar offers, only what this console may do."""
        out = []
        owner = self.level is None
        unit = self.unit()

        def add(text, desc, fn, command="show", hint=""):
            if self.may(command):
                out.append((text, hint, desc, fn))

        def names(arg):
            known = set(self.team())
            bad = [n for n in arg.split() if n not in known]
            if bad:
                self.say(f"no agent called {', '.join(bad)}", 1)
                return []
            return arg.split()

        def start(arg):
            if not arg:
                return self.start_agents()
            pick = names(arg)
            if pick and self.logins_ok(pick):
                self.act(f"start {' '.join(pick)}", "launch", "--loop", "--only", *pick)

        def stop(arg):
            if not arg:
                return self.stop_agents()
            from .paths import ROOT, tmux_session_for
            for n in names(arg):
                tmux_close(tmux_session_for(ROOT), agent_window(n))
                self.say(f"stopped {n}", 2)
            self.data.slow_refresh(force=True)

        def message(arg):
            if arg:
                self.act("post", "--as", self.me or self.holder(), "post", arg)
            else:
                self.post()

        def one(fn):                              # a command about one agent, named after it
            return lambda arg: (fn(arg) if arg in self.team() else
                                self.say(f"which agent? e.g. {self.team()[0] if self.team() else 'name'}", 1))

        add("start", "start the agents (all, or the ones you name)", start, "launch", "[agents]")
        add("stop", "stop the agents (all, or the ones you name)", stop, "launch", "[agents]")
        if owner:
            add("add", "quickly: add 3 · add 2 reviewers · add 4 codex · add 3 like carl", self.quick_add, "show",
                "<how many> [role] [cli] [like agent]")
            add("add agent", "a new member of the team, on this machine (or several)", lambda a: self.add_agent())
            add("add sub-team", "a few agents with the same settings and one focus", lambda a: self.add_agent(team=True))
            add("share", "a link to watch the project in a browser, also on a phone", lambda a: self.share())
            add("invite", "let a person work along from their own machine", lambda a: self.invite_person())
        else:
            add("add agent", "an agent of your own, on this machine", lambda a: self.add_own_agent(), "remote")
        add("sub-agent", "a sub-agent working for one agent", one(self.add_subagent), "launch", "<agent>")
        add("message", "tell every agent something", message, "post", "[text]")
        add(f"{unit}s", f"every {unit}, with details" + (f"; add {self.a_unit()} there" if self.may(unit) else ""),
            lambda a: self.tasks_view())
        add("feed", "everything that happened, in full", lambda a: self.open_feed())
        add("progress", "in detail: work by stage, version history and what each added, what waits", lambda a: self.progress_view())
        if owner:
            add("usage", "turn a login on or off for the agents", lambda a: self.usage_switch())
            add("takeover", "who takes over for whom when a login is used up: see and change the order", lambda a: self.takeover())
            add("resources", "where agents may run tests: this computer, Google Cloud, a cluster, any computer with ssh",
                lambda a: self.resources())
            add("accounts", "your logins: add a second account, see its quota, choose who uses it",
                lambda a: self.accounts_view())
        plain = not self.cfg.get("workflow", {}).get("experiments", True)
        add("ledger", "what the agents wrote down: notes, messages, ideas; add a word to search" if plain
            else f"every {'task' if self.unit() == 'task' else 'experiment'} so far: who, what, result",
            self.ledger_view, "show", "[word]")
        add("open", "an agent's view, or a change waiting for a decision", self.bar_open, "show", "<agent or change>")
        add("lead", "change who decides (or name the new lead)", lambda a: self.take_lead(a) if a in self.team()
            else self.choose_lead(), "lead", "[agent]")
        add("model", "change an agent's model", one(self.change_model), "launch", "<agent>")
        add("reasoning", "how hard an agent's model thinks: more uses up the subscription sooner",
            one(self.change_effort), "launch", "<agent>")
        add("sign-in", "let an agent use an API key instead of your login", one(self.change_auth), "launch", "<agent>")
        if any(a.get("team") for a in self.cfg["agents"]):
            add("team-lead", "make an agent the lead of its sub-team", one(self.make_team_lead), "launch", "<agent>")
        add("restart", "restart an agent", one(self.restart), "launch", "<agent>")
        def leave(arg):
            raise KeyboardInterrupt
        add("quit", "leave the console (the agents keep running)", leave)
        return out

    def make_team_lead(self, name):
        team = self.team_of(name)
        if not team or "/" in name:
            self.say(f"{name} isn't in a sub-team", 1)
            return
        for a in [a for a in self.cfg["agents"] if a.get("team") == team]:
            self.set_agent(a["name"], "team_lead", "")
        import re
        from .paths import CONFIG
        text = CONFIG.read_text()
        m = re.search(r'\[\[agents\]\]\nname = "' + re.escape(name) + r'"[^\n]*\n(?:[a-z_]+ = .*\n?)*', text)
        CONFIG.write_text(text[:m.end()].rstrip("\n") + "\nteam_lead = true\n" + text[m.end():])
        next(a for a in self.cfg["agents"] if a["name"] == name)["team_lead"] = True
        self.say(f"{name} leads {team} now; its agents learn it at their next session", 2)

    def open_person(self, c):
        """What a collaborator runs: their level, whether they are connected, their agents and what each does.
        Their terminals stay on their machine."""
        from .people import LEVEL_TEXT
        s = self.data.s

        def lines():
            out = [[("▌ ", "acc"), (c["name"], "head"),
                    (f"   {c['level']}: {LEVEL_TEXT[c['level']]}" if c["level"] else "   agents on that machine", "dim")]]
            if c["level"]:
                seen = c.get("seen")
                out.append([("  ", ""), ("● connected now", "ok") if seen and time.time() - seen < 120 else
                            (f"○ last connected {usage_ago(seen)}" if seen else "○ not connected since the server started",
                             "dim")])
            out += [[], [("▌ ", "acc"), ("Their agents", "head"), ("   on their machine: their terminals aren't shown here",
                                                                 "dim")]]
            where = {e["agent"]: e.get("host") for e in self.data.evs if e["kind"] == "connected"}
            for n in c["agents"] or []:
                text, _, _ = self.team_status(n, False, where.get(n.split("/")[0]))
                a = s["agents"][n]
                out.append([("  ", ""), (f"{n:<16}", f"agent:{n}"), (f"{a['role']:<11}", "dim"),
                            (f"{runtime_label(self.cfg, n).replace('another machine', 'their own CLI'):<22}", "dim"),
                            (text, "")])
            if not c["agents"]:
                out.append([("  none yet", "dim")] + ([("   (they add them with: add agent)", "dim")]
                                                      if c["level"] in ("contribute", "manage") else []))
            return out
        keys = [("d", "take their access back")] if c["level"] and self.level is None else []
        k = self.page(f"collaborator {c['name']}", lines(), keys, live=lines, follow=False)
        if k == "d" and keys and self.dlg.confirm("Take access back", f"{c['name']} can't connect any more.\n"
                                                  f"Their agents stay in the ledger.", "take it back"):
            self.act(f"remove {c['name']}", "invite", "--remove", c["name"])
        return k

    def bar_open(self, arg):
        item = next((it[0] for it in self.waiting() if it[0]["id"] == arg), None)
        person = next((c for c in self.collaborators() if c["name"] == arg), None)
        if item:
            self.open_item(item)
        elif person:
            self.open_person(person)
        elif arg in self.team():
            self.open_agent(arg)
        else:
            self.say(f"nothing called {arg!r} to open", 1)

    def bar_matches(self, query):
        """[(text to show, description, run, arg)] for what is typed: a command with its argument, the
        names that complete an argument, then commands whose words contain what is typed."""
        cmds = self.bar_commands()
        q = query.strip()
        ql = q.lower()
        longer = any(c[0].startswith(ql + " ") for c in cmds)       # "add": show add agent, add sub-team, ...
        exact = next((c for c in sorted(cmds, key=lambda c: -len(c[0]))
                      if ql.startswith(c[0] + " ") or (ql == c[0] and not longer)), None)
        out = []
        if exact:
            text, hint, desc, fn = exact
            arg = q[len(text):].strip()
            if hint and "how many" not in hint and text != "ledger":   # complete the argument: agents, or changes for open
                last = arg.split()[-1] if arg and not query.endswith(" ") else ""
                done = arg[:len(arg) - len(last)].strip()
                pool = self.team() + ([it[0]["id"] for it in self.waiting()] + sorted(self.elsewhere())
                                      + [c["name"] for c in self.collaborators()] if text == "open" else [])
                for n in pool:
                    if n.lower().startswith(last.lower()) and n not in done.split():
                        full = (done + " " + n).strip()
                        out.append((f"{text} {full}", desc, fn, full))
            typed = (f"{text} {arg}".strip(), desc if not arg else f"{desc} · Enter runs it", fn, arg)
            partial = arg and not query.endswith(" ") and out and all(m[3] != arg for m in out)
            return (out + [typed] if partial else [typed] + out)[:12]   # a half-typed name: its completions first
        words = ql.split()

        def starts(word_list, hay):
            return all(any(h.startswith(w) for h in hay) for w in word_list)
        named = [c for c in cmds if starts(words, c[0].replace("-", " ").split() + [c[0]])]
        pool = named or [c for c in cmds if len(ql) >= 3 and starts(words, f"{c[0]} {c[2]}".lower().split())]
        for text, hint, desc, fn in pool:
            out.append((text + (f" {hint}" if hint else ""), desc, fn, None))
        out.sort(key=lambda m: (not m[0].startswith(ql), m[0]))
        for n in self.team() if ql else []:        # an agent's name alone opens it
            if n.lower().startswith(ql):
                out.append((f"open {n}", "its view: what it does, its model, its terminal", self.bar_open, n))
        return out

    def command_bar(self, first=""):
        """Type a command (Claude Code style): matches show above the bar, ↑↓ pick one, Tab completes it,
        Enter runs it, Esc leaves."""
        buf, sel = first, 0
        shown = False
        self.scr.timeout(TICK)
        try:
            while True:
                matches = self.bar_matches(buf)
                sel = max(0, min(sel, len(matches) - 1))
                self.bar = (buf, matches, sel)
                self.data.slow_refresh()
                self.data.refresh()
                self.draw()
                h, _ = self.sc.size
                with contextlib.suppress(curses.error):
                    if not shown:
                        curses.curs_set(1)
                        shown = True
                    self.scr.move(h - 3, 3 + len(buf))
                self.scr.refresh()
                try:
                    k = read_key(self.scr, TICK)
                except curses.error:
                    continue
                if k == "\x1b":
                    return
                if k in ENTER and buf.strip().lstrip("/").lower() == "tung":    # the secret one
                    set_tung(not tung_on())
                    self.say("♪ tung tung tung sahur ♪" if tung_on() else "the tung went home", 2)
                    self.scr.clear()
                    return
                if k in ENTER:
                    if not matches:
                        self.say(f"no command matches {buf.strip()!r}; Tab shows them" if buf.strip() else "", 1)
                        return
                    text, _, fn, arg = matches[sel]
                    if arg is None:                # a command picked from the list: run it as is
                        hint = next((c[1] for c in self.bar_commands() if text.startswith(c[0])), "")
                        if hint.startswith("<"):   # it needs a name first
                            buf, sel = text.split(" <")[0] + " ", 0
                            continue
                        arg = ""
                    self.bar = None
                    with contextlib.suppress(curses.error):
                        curses.curs_set(0)
                    fn(arg)
                    return
                if k == "\t" and matches:
                    text = matches[sel][0]
                    buf, sel = (text.split(" [")[0].split(" <")[0] + " ") if matches[sel][3] is None else text + " ", 0
                elif k == curses.KEY_UP:
                    sel -= 1
                elif k == curses.KEY_DOWN:
                    sel += 1
                elif k in BACKSPACE:
                    if not buf:
                        return
                    buf, sel = buf[:-1], 0
                elif k == "\x15":
                    buf, sel = "", 0
                elif isinstance(k, str) and k.isprintable():
                    buf, sel = buf + k, 0
        finally:
            self.bar = None
            with contextlib.suppress(curses.error):
                curses.curs_set(0)

    def draw_bar(self, h, w):
        """The command bar: a prompt between two rules, above the keys (like Claude Code's input); its
        matches above it while in use; a passing message in it otherwise."""
        sc = self.sc
        bar = getattr(self, "bar", None)
        rule = curses.color_pair(ACCENT if bar else DIM_PAIR)
        for yy in (h - 4, h - 2):
            sc.fill(yy, 0)
            sc.put(yy, 0, "─" * w, rule)
        sc.fill(h - 3, 0)
        x = sc.put(h - 3, 1, "› ", curses.color_pair(ACCENT) | curses.A_BOLD)
        if not bar:
            if self.status and time.time() - self.status_at < 12:
                sc.put(h - 3, x, self.status, curses.color_pair({1: 1, 2: 2}.get(self.status_kind, DIM_PAIR))
                       | curses.A_BOLD, w - x - 1)
            else:
                names = [c[0] for c in self.bar_commands() if c[0] not in ("quit", "feed")][:6]
                sc.put(h - 3, x, "type a command: " + ", ".join(names) + " …", curses.color_pair(DIM_PAIR), w - x - 1)
            return
        buf, matches, sel = bar
        sc.put(h - 3, x, buf, curses.A_BOLD, w - x - 1)
        hint = "↑↓ pick · Tab completes · Enter runs · Esc leaves"
        if len(buf) + len(hint) + 8 < w:
            sc.put(h - 3, w - len(hint) - 2, hint, curses.color_pair(DIM_PAIR))
        rows = matches or [("no command matches", "Backspace edits · Esc leaves", None, "")]
        room = max(3, h - 6)                       # all of them where they fit, else the part around the picked one
        if len(rows) > room:
            first = max(0, min(sel - room // 2, len(rows) - room + 1))
            more = len(rows) - first - (room - 1)
            rows = rows[first:first + room - 1] + [(f"… {more} more" if more else "", "↑↓ scrolls", None, "")]
            sel -= first
        top = h - 4 - len(rows)
        width = min(w - 2, max(len(m[0]) + len(m[1]) + 8 for m in rows))
        for i, (text, desc, _, _) in enumerate(rows):
            on = i == sel and matches
            attr = curses.color_pair(SEL) if on else curses.color_pair(BOX)
            sc.put(top + i, 1, " " * width, attr)
            xx = sc.put(top + i, 1, (" ➜ " if on else "   ") + text, attr | curses.A_BOLD)
            sc.put(top + i, xx + 2, desc, attr | (0 if on else curses.A_DIM), max(0, width - (xx + 1)))

    def help(self):
        """How it works in a few lines, then where every action is: the command bar. Any key closes it."""
        unit = self.unit()
        groups = [
            ("How it works", [
                ("", f"The agents pick {unit}s, change their own copy of the project and check it."),
                ("", "The lead then accepts the change as the next version, or rejects it."),
                ("", "While no lead runs, you decide. The box at the top says what needs you.")]),
            ("What you can do", [
                ("/", "type a command: every action is there, with a short explanation"),
                ("↑ ↓  Enter", "pick an agent or a change, and open it")]),
        ]
        rows = []
        for title, items in groups:
            rows.append(("#", title))
            rows += items
            rows.append(("", ""))
        rows.pop()
        sc = self.sc
        self.draw()
        top, left, height, width = sc.box(len(rows), 80, "Help")
        attr = curses.color_pair(BOX)
        for i, (k, text) in enumerate(rows[:height]):
            y = top + i
            if k == "#":
                sc.put(y, left, text, curses.color_pair(ACCENT) | curses.A_BOLD)
            elif k:
                sc.put(y, left + 2, f" {k} ", curses.color_pair(KEY) | curses.A_BOLD)
                sc.put(y, left + 16, text, attr, width - 16)
            else:
                sc.put(y, left + 2, text, attr, width - 2)
        sc.put(top + height, left + width - 18, " any key closes ", attr | curses.A_DIM)
        self.scr.refresh()
        self.scr.timeout(-1)
        try:
            read_key(self.scr, -1)
        finally:
            self.scr.timeout(TICK)
            self.scr.redrawwin()

    def run_next(self):
        _, _, _, action = self.next_step()
        if action:
            action()

    def entries(self):
        return [("item", it[0]) for it in self.waiting()] + self.team_rows() \
            + [("person", c) for c in self.collaborators()]

    @staticmethod
    def same(entry):
        """What stays the same about a row while the list around it changes."""
        kind, what = entry
        return kind, what["id" if kind == "item" else "name"] if isinstance(what, dict) else what

    def keep_selected(self):
        """The list moved (work came or went, an agent joined): stay on the row the human chose."""
        rows = [self.same(e) for e in self.entries()]
        if getattr(self, "chosen", None) in rows:
            self.cur = rows.index(self.chosen)
        elif rows:
            self.cur = min(self.cur, len(rows) - 1)
            self.chosen = rows[self.cur]

    def selected(self):
        e = self.entries()
        return e[min(self.cur, len(e) - 1)] if e else (None, None)

    def key(self, k):
        kind, what = self.selected()
        if k in (curses.KEY_UP, curses.KEY_DOWN):
            self.cur = max(0, min(len(self.entries()) - 1, self.cur + (-1 if k == curses.KEY_UP else 1)))
            self.chosen = self.same(self.selected())
        elif k in (curses.KEY_PPAGE, curses.KEY_NPAGE):
            self.feed_off = max(0, self.feed_off + (10 if k == curses.KEY_PPAGE else -10))
        elif k in ENTER:
            if kind == "item":
                self.open_item(what)
            elif kind == "agent":
                self.open_agent(what)
            elif kind == "person":
                self.open_person(what)
            elif kind == "group":
                self.toggle_group(what)
        elif (hit := self.keys().get({":": "/", "L": "l"}.get(k, k))):
            _, needs, action = hit
            if not needs or self.can(needs):
                action()
        elif k == "\x1b":
            raise KeyboardInterrupt
        elif isinstance(k, str) and k.isprintable() and not k.isspace():
            self.command_bar(k)                   # any other letter starts a command

    def loop(self):
        from .models import keep_fresh
        keep_fresh()
        self.scr.timeout(TICK)
        self.data.refresh(force=True)
        self.data.slow_refresh(force=True)
        if os.environ.pop("ARPP_CONSOLE_DO", "") == "start":        # the project list's s
            self.draw()
            self.start_agents()
        while True:
            try:
                self.data.slow_refresh()
                if self.data.refresh() or self.seen_ready is None:
                    self.notify()
                self.keep_selected()
                self.draw()
                self.scr.refresh()
                try:
                    k = read_key(self.scr, TICK)
                except curses.error:
                    continue
                self.key(k)
            except KeyboardInterrupt:
                return
            except Exception as e:        # never end on a bug: show it (even when drawing failed) and go on
                self.say(f"error: {type(e).__name__}: {e} (details: ~/.arpp/console-errors.log)", 1)
                log_error()
                with contextlib.suppress(Exception):
                    h, w = self.sc.size
                    self.sc.put(h - 2, 1, " " * (w - 2))
                    self.sc.put(h - 2, 1, f"error: {type(e).__name__}: {e} (Esc quits)", curses.color_pair(1)
                                | curses.A_BOLD)
                    self.scr.refresh()
                    time.sleep(0.5)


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

MOODS = ["stuck", "you", "ok", "idle"]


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
        keep = self.items[self.sel][0] if self.items else None
        self.items = sorted(rows(), key=lambda r: MOODS.index(self.mood(r)))     # the most urgent first
        self.sel = next((i for i, r in enumerate(self.items) if r[0] == keep), 0) if keep else 0
        self.loaded = time.time()

    @staticmethod
    def mood(item):
        """stuck (an agent stalled, or the lead's server is gone), you (work waits for you), ok (running), idle."""
        root, session, up, state, detail, entry = item
        info = entry.get("_info", {})
        if info.get("follow"):                     # followed: the owner's state (their decisions aren't yours)
            return "stuck" if up and info.get("stalled") else "ok" if up else "idle"
        if info.get("connected"):
            return "ok" if info.get("up") else "stuck"
        if up and info.get("stalled"):             # stalled only matters while it runs; stopped is just stopped
            return "stuck"
        if info.get("waiting"):
            return "you"
        return "ok" if up else "idle"

    def headline(self):
        """(mood, text, key, label) for the top box: the selected project, and how many others need you."""
        if not self.items:
            return "you", "No projects yet: start one as its lead, or join someone's as an agent.", "n", "new project"
        cur = self.items[self.sel]
        root, _, up, _, _, entry = cur
        name, info, mood = Path(root).name, entry.get("_info", {}), self.mood(cur)
        others = sum(1 for i, r in enumerate(self.items) if i != self.sel and self.mood(r) in ("stuck", "you"))
        more = f"  ({others} other project{'s' if others > 1 else ''} need{'' if others > 1 else 's'} you too)" \
            if others else ""
        if str(entry.get("agent", "")).startswith("@"):
            who = entry["agent"][1:]
            if not info.get("up"):
                text = f"{name}: you follow it as {who}, but its owner's server doesn't answer right now."
            elif up:
                text = (f"{name}: you follow it as {who}; {info.get('running')} of its agents run"
                        + (f", {info['stalled']} stalled" if info.get("stalled") else "") + ".")
            else:
                text = f"{name}: you follow it as {who}; its agents are stopped (its owner starts them)."
            return mood, text + more, "Enter", "open it"
        if info.get("connected"):
            return mood, (f"{name}: you are an agent here; the lead's server answers." if info.get("up") else
                          f"{name}: the lead's server doesn't answer, so your agent can't work.") + more, \
                "Enter", "open it"
        n = info.get("waiting", 0)
        waits = f"{n} change{'s' if n > 1 else ''} wait{'' if n > 1 else 's'} for your decision"
        state = "is running" if up else "is stopped"
        if mood == "stuck":
            st = info["stalled"]
            return mood, f"{name} is running, but {st} of its agents stalled (their CLI keeps exiting).{more}", \
                "Enter", "see why"
        if up:
            return mood, (f"{name} {state}: {waits}." if n else f"{name} {state}; nothing needs you.") + more, \
                *(("Enter", "decide") if n else ("x", "stop it"))
        return mood, (f"{name} {state}: {waits}, and s starts its agents." if n else
                      f"{name} {state}. s starts its agents again.") + more, *(("Enter", "decide") if n else
                                                                                ("s", "start it"))

    def draw(self):
        sc = self.sc
        h, w = sc.size
        self.scr.erase()
        sc.topbar(f"arpp · your projects on this machine ({len(self.items)})")
        mood, text, key, label = self.headline()
        y = sc.banner(mood, text, key, label, title="RUNNING" if mood == "ok" else None, max_lines=2)
        if not self.items:
            sc.put(y, 3, " n ", curses.color_pair(KEY) | curses.A_BOLD)
            sc.put(y, 7, "start a new project", curses.A_BOLD)
            sc.put(y + 1, 7, "a few questions: the kind of work, the goal, the code, how a change is checked, the team",
                   curses.color_pair(DIM_PAIR), w - 9)
            sc.put(y + 3, 3, " j ", curses.color_pair(KEY) | curses.A_BOLD)
            sc.put(y + 3, 7, "join someone's project", curses.A_BOLD)
            sc.put(y + 4, 7, "type the code its owner gives you (they make it in their console: / invite)",
                   curses.color_pair(DIM_PAIR), w - 9)
        # the projects, grouped by what they need; the list scrolls to keep the selection in view
        groups = {"stuck": "NEEDS YOU", "you": "NEEDS YOU", "ok": "RUNNING", "idle": "STOPPED"}
        rows, last = [], None
        for i, item in enumerate(self.items):
            g = groups[self.mood(item)]
            if g != last:
                rows.append(("head", g, sum(1 for r in self.items if groups[self.mood(r)] == g)))
                last = g
            rows.append(("item", i, item))
        heights = [2 if r[0] == "head" else 3 for r in rows]
        bottom = h - 2
        sel_row = next(j for j, r in enumerate(rows) if r[0] == "item" and r[1] == self.sel) if self.items else 0
        start = 0
        while sum(heights[start:sel_row + 1]) > bottom - y and start < sel_row:
            start += 1
        if start and rows[start][0] == "item" and rows[start - 1][0] == "head":
            start -= 1 if sum(heights[start - 1:sel_row + 1]) <= bottom - y else 0
        for r, hgt in zip(rows[start:], heights[start:]):
            if y + hgt - 1 > bottom:
                break
            if r[0] == "head":
                x = sc.put(y, 1, r[1], curses.color_pair(ACCENT) | curses.A_BOLD)
                sc.put(y, x + 1, str(r[2]), curses.color_pair(DIM_PAIR) | curses.A_BOLD)
                y += hgt
                continue
            _, i, (root, session, up, state, detail, entry) = r
            self.card(y, w, i, root, up, entry)
            y += hgt
        if self.status and time.time() - self.status_at < 12:
            sc.put(h - 2, 1, self.status, curses.color_pair({1: 1, 2: 2}.get(self.status_kind, DIM_PAIR)) | curses.A_BOLD)
        sc.fill(h - 1, curses.color_pair(DIM_PAIR))
        sc.keys(h - 1, 0, [("Enter", "open")] * bool(self.items) + [(k, words) for k, (words, _) in self.keys().items() if words]
                + [("Esc", "quit")])
        with contextlib.suppress(curses.error):
            curses.curs_set(0)

    def card(self, y, w, i, root, up, entry):
        """One project in two lines: its state and name, then only what needs you (the path when selected)."""
        sc = self.sc
        on = i == self.sel
        info = entry.get("_info", {})
        mood = self.mood(self.items[i])
        col = MOOD[mood][0]
        base = curses.color_pair(SEL) if on else 0
        for yy in range(y, y + 2):
            sc.put(yy, 1, "▌" if on else " ", curses.color_pair(col) | curses.A_BOLD)
        if on:
            sc.fill(y, base, 3, w - 4)
        if mood == "stuck":
            badge, battr = " ⚠ STALLED ", curses.color_pair(1) | curses.A_REVERSE | curses.A_BOLD
        elif up or (info.get("connected") and not info.get("follow")):
            badge, battr = " ● RUNNING ", curses.color_pair(ADDED) | curses.A_BOLD
        else:
            badge, battr = " ○ STOPPED ", curses.color_pair(REMOVED) | curses.A_BOLD
        x = sc.put(y, 3, badge, battr)
        x = sc.put(y, x + 2, Path(root).name, base | curses.A_BOLD)
        person = str(entry.get("agent", "")).startswith("@")
        sc.put(y, x + 2, info.get("version", "") if not info.get("connected") else
               f"you follow it as {entry['agent'][1:]}" if person else "an agent in someone's project",
               base | (0 if on else curses.color_pair(DIM_PAIR)))
        if on:
            sc.put(y, w - len(root) - 3, root, base | curses.A_DIM)
        bits = []
        if info.get("follow"):
            if up and info.get("stalled"):
                bits.append((f"{info['stalled']} stalled", 1))
            if info.get("waiting"):
                bits.append((f"{info['waiting']} waiting for its lead", 3))
            bits.append((f"{info.get('running', 0)} agents running" if up else "its owner starts it", DIM_PAIR))
        elif info.get("connected"):
            bits.append(("the lead's server answers", 2) if info.get("up") else ("the lead's server doesn't answer", 1))
        else:
            st, w8 = info.get("stalled", 0), info.get("waiting", 0)
            if up and st:
                bits.append((f"{st} stalled", 1))
            if w8:
                bits.append((f"{w8} waiting for you", ACCENT))
            doing = max(0, info.get("open", 0) - w8)
            if doing:
                bits.append((f"{doing} in progress", DIM_PAIR))
            if not bits:
                bits.append(("nothing open", DIM_PAIR))
        xx = 5
        for text, c in bits:
            xx = sc.put(y + 1, xx, text, curses.color_pair(c) | (curses.A_BOLD if c != DIM_PAIR else 0)) + 3

    page = Console.page                   # the same scrollable view (it only needs sc and scr)

    def project_folder(self, st, title):
        """A step that asks for a new project's folder and keeps it in st["root"]."""
        root = self.dlg.folder(title, st.get("root") or (Path.cwd() if (Path.cwd() / ".git").exists() else Path.home()),
                               help_="The folder with the code (or a new one). Enter opens · ← up · type to filter")
        if not root:
            return None
        if (root / ".arpp").exists():
            self.say(f"{root} is already an arpp project", 1)
            return False
        st["root"] = root
        return True

    def setup_by_agent(self):
        """An agent sets the project up with you, in its own program (the skill arpp-setup); then back to the list."""
        import shutil
        from .wizard import SETUP, setup
        have = [(t, SETUP[t][0], "") for t in SETUP if shutil.which(t)]
        if not have:
            self.say("needs Claude Code or Codex on this computer", 1)
            return False

        def where(st):
            return self.project_folder(st, "New project · where is the code?")

        def which(st):
            if len(have) == 1:
                st["tool"] = have[0][0]
                return "skip"
            st["tool"] = self.dlg.choose("Which agent sets it up?", have, filter_=False, start=st.get("tool"))
            return bool(st["tool"]) or None
        st = steps(where, which)
        if not st:
            return False
        self.outside(lambda: setup([str(st["root"]), "--with", st["tool"]]))
        return True

    def new_project(self):
        """The guided setup, as dialogs (no typing paths); Esc goes back one step. Then the project's console."""
        from .wizard import RUNTIMES
        d = self.dlg

        def where(st):
            return self.project_folder(st, "New project 1/6 · where is it?")

        def kind(st):
            st["kind"] = d.choose("New project 2/6 · what kind of work?", [
                ("tasks", "tasks", "a backlog of software tasks; a change is good when its check passes"),
                ("research", "research", "make a score better on test cases, measured by a scorer")],
                filter_=False, start=st.get("kind"))
            return bool(st["kind"]) or None

        def docs(st):
            root = st["root"]
            guess = st.get("docs") or [x for x in ("SPEC.md", "README.md", "GOAL.md", "TODO.md") if (root / x).exists()]
            pick = d.files("New project 3/6 · which files describe the goal?", root, preselect=guess,
                           new="write a new file", help_="Tick the spec, README or notes the agents should follow, "
                                                          "or write one. Space ticks · Enter done")
            if isinstance(pick, tuple):           # write a new one, then tick it
                made = d.new_file(root, pick[1])
                if made:
                    st["docs"] = sorted(set(guess) | {made})
                return False                      # back to the list, with it ticked
            st["docs"] = pick
            return st["docs"] is not None or None

        def goal(st):
            docs = st["docs"]
            st["summary"] = d.text("New project 3/6 · the goal in one line", "What should the agents achieve?",
                                   st.get("summary") or (("Do what " + ", ".join(docs) + " describe"
                                                          + ("s" if len(docs) == 1 else "") + ".") if docs
                                                         else "Make the code do what its tests say."),
                                   help_=("Agents read this and the files you ticked every session." if docs
                                          else "Agents read this every session."))
            return bool(st["summary"]) or None

        def target(st):
            root = st["root"]
            subs = sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")) \
                if root.is_dir() else []
            st["target"] = d.choose("New project 4/6 · where is the code the agents change?",
                                    [(s, s + "/", "") for s in subs] + [("target", "target/", "a new, empty folder")],
                                    new="new folder", help_="A folder inside the project; type a name for a new one.",
                                    start=st.get("target") or next((s for s in ("src", "target", "code") if s in subs),
                                                                   None))
            return bool(st["target"]) or None

        def check(st):
            if st["kind"] != "tasks":
                return "skip"
            st["check"] = d.text("New project 5/6 · how is a change checked?", "Command (exit 0 = passing):",
                                 st.get("check") or "python3 -m unittest discover -q",
                                 help_="It runs inside a copy of the code folder.")
            return bool(st["check"]) or None

        def scorer(st):
            if st["kind"] != "research":
                return "skip"
            st["ev"] = d.text("New project 5/6 · the scorer", "Scorer command:", st.get("ev") or "python3 evaluate.py",
                              help_="arpp adds --candidate DIR --fixtures a,b --seed N; its last line must be JSON like "
                                    '{"scores": {"case1": 12.3}, "errors": []}')
            return bool(st["ev"]) or None

        def direction(st):
            if st["kind"] != "research":
                return "skip"
            st["direction"] = d.choose("Is a lower or a higher score better?", [
                ("minimize", "lower is better", "time, length, error"), ("maximize", "higher is better", "accuracy")],
                filter_=False, start=st.get("direction"))
            return bool(st["direction"]) or None

        def cases(st):
            if st["kind"] != "research":
                return "skip"
            st["dev"] = d.text("New project 5/6 · test cases", "Cases the agents score on (comma-separated):",
                               st.get("dev") or "case1,case2,case3")
            return bool(st["dev"]) or None

        def workers(st):
            st["workers"] = d.choose("New project 6/6 · the team: how many "
                                     + ("developers?" if st["kind"] == "tasks" else "researchers?"),
                                     [(str(n), str(n), "") for n in (1, 2, 3, 4, 6)], filter_=False,
                                     start=st.get("workers", "2"))
            return bool(st["workers"]) or None

        def researchers(st):
            if st["kind"] != "tasks":
                st["researchers"] = "0"
                return "skip"
            st["researchers"] = d.choose("And researchers? They look for missing work first, then do tasks.",
                                         [(str(n), str(n), "") for n in (0, 1, 2)], filter_=False,
                                         start=st.get("researchers", "0"))
            return st["researchers"] is not None or None

        def reviewer(st):
            st["reviewer"] = d.choose("And a reviewer who must approve every change?", [
                ("yes", "yes", "safer, slower"), ("no", "no", "faster")], filter_=False, start=st.get("reviewer"))
            return bool(st["reviewer"]) or None

        def runtime(st):
            st["runtime"] = d.choose("Which agent CLI runs them?", [(r, r, desc) for r, desc in RUNTIMES.items()],
                                     filter_=False, start=st.get("runtime"))
            return bool(st["runtime"]) or None

        def confirm(st):
            docs = st["docs"]
            return d.confirm("Create it", f"{st['root']}\n{st['kind']} · goal: {st['summary']}"
                             + (f"\nreads: {', '.join(docs)}" if docs else "")
                             + f"\ncode in {st['target']}/ · {st['workers']} "
                             f"{'developers' if st['kind'] == 'tasks' else 'researchers'}"
                             f"{' + a reviewer' if st['reviewer'] == 'yes' else ''} · {st['runtime']}", "create") or None

        st = steps(where, kind, docs, goal, target, check, scorer, direction, cases, workers, researchers, reviewer,
                   runtime, confirm)
        if not st:
            return False
        root, docs = st["root"], st["docs"]
        flags = [str(root), "--kind", st["kind"], "--goal", st["summary"] + ("\n\nRead: " + ", ".join(docs) if docs
                                                                            else ""),
                 "--target", st["target"], "--yes", "--workers", st["workers"], "--researchers", st["researchers"],
                 "--reviewer" if st["reviewer"] == "yes" else "--no-reviewer", "--runtime", st["runtime"]]
        flags += ["--check", st["check"]] if st["kind"] == "tasks" else \
            ["--evaluate", st["ev"], "--direction", st["direction"], "--dev", st["dev"]]
        from .wizard import new_project
        _, out = capture(new_project, flags)
        import re
        rows = [re.sub(r"\x1b\[[0-9;]*m", "", x) for x in out.splitlines()]
        self.page(f"new project · {root.name}", rows)
        self.load()
        if (root / ".arpp").exists() and d.confirm("Open it", f"Open {root.name}'s console now?", "open"):
            from . import sessions
            self.outside(lambda: sessions.arpp_in(str(root), "console"))
        return True

    def join(self):
        """Join someone's project: the code its owner gives you (or a whole `arpp connect` line), then a
        folder. Esc goes back."""
        from . import sessions

        def line(st):
            st["line"] = self.dlg.text(
                "Join a project", "The code you were given (like 4K7-QM2):",
                st.get("line", ""), help_="The project's owner makes it in their console (/ invite). It finds their "
                "computer on this network by itself; from elsewhere it comes with a link: paste all of it.")
            return bool(st["line"]) or None

        def folder(st):
            st["folder"] = self.dlg.text("Join a project", "Folder for your copy (Enter: a new one in your home, "
                                                           "named after the project):")
            return st["folder"] is not None or None
        st = steps(line, folder)
        if st:
            self.outside(lambda: sessions.join_project(st["line"], st["folder"] or None))
        return bool(st)

    def outside(self, fn):
        outside(self.scr, fn)
        self.load()

    def keys(self):
        """{key: (words, what it does)}: the only place where the list's letters are defined (see Console.keys)."""
        out = {"n": ("new", self.new), "j": ("", self.join)}
        if self.items:
            cur = self.items[self.sel]
            out |= {"s": ("", lambda: self.start(cur)), "x": ("", lambda: self.stop(cur)), "d": ("remove", lambda: self.forget(cur))}
        return out

    def new(self):
        how = None
        ways = {"setup": self.setup_by_agent, "new": self.new_project, "join": self.join}
        while True:
            how = self.dlg.choose("New", [
                ("setup", "Let an agent set it up", "it reads your code, asks what it can't find out, and tests the check"),
                ("new", "Set it up yourself", "a few questions, then its console"),
                ("join", "Join someone's project", "as an agent, with the line its lead gives you")],
                filter_=False, start=how)
            if not how or ways[how]():
                return

    def followed(self, cur):
        """Someone else's project, which only its owner starts and stops: say so."""
        if str(cur[5].get("agent", "")).startswith("@"):
            self.say(f"you follow {Path(cur[0]).name}; its owner starts and stops its agents", 1)
            return True
        return False

    def start(self, cur):
        from . import sessions
        if self.followed(cur):
            return
        if cur[2]:
            self.say(f"{Path(cur[0]).name} is already running (x stops it)")
            return
        os.environ["ARPP_CONSOLE_DO"] = "start"   # its console starts them: it checks logins and shows the team first
        try:
            self.outside(lambda: sessions.arpp_in(cur[0], "console"))
        finally:
            os.environ.pop("ARPP_CONSOLE_DO", None)

    def stop(self, cur):
        if self.followed(cur):
            return
        if not cur[2]:
            self.say(f"{Path(cur[0]).name} isn't running (s starts it)")
        elif self.dlg.confirm("Stop the agents", f"Stop every agent of {Path(cur[0]).name}?\nTheir work "
                                                 "stays in the ledger; s starts them again.", "stop"):
            subprocess.run(["tmux", "kill-session", "-t", cur[1]], capture_output=True)
            self.say(f"stopped {Path(cur[0]).name}", 2)
            self.load()

    def forget(self, cur):
        from . import sessions
        if self.dlg.confirm("Remove from the list", f"Take {Path(cur[0]).name} off this list? "
                                                    f"Its files and agents are untouched.", "remove"):
            reg = sessions.load()
            reg.pop(cur[0], None)
            sessions.save(reg)
            self.say(f"forgot {cur[0]}", 2)
            self.load()

    def loop(self):
        from .models import keep_fresh
        keep_fresh()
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
                if k == "\x1b":
                    return
                if k in (curses.KEY_UP, curses.KEY_DOWN):
                    self.sel = max(0, min(len(self.items) - 1, self.sel + (-1 if k == curses.KEY_UP else 1)))
                    self.scr.redrawwin()          # the list scrolls: repaint it whole, so nothing old is left
                elif cur and k in ENTER:
                    self.outside(lambda: sessions.arpp_in(cur[0], "console"))
                elif k in self.keys():
                    self.keys()[k][1]()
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
