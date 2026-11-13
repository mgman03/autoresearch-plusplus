"""A little pixel dancer for the console: a wooden fellow in a sailor uniform with his long bat, after
a dance video the author likes. Drawn with half blocks (two pixels per character cell). He dances while
agents work, and sleeps while they don't (the same sprite on its back, eyes shut, his bat as a pillow,
a bubble at his nose). Between the two he yawns and tips over, or pops back up.

Sprites are rows of one letter per pixel (see PALETTE; "." is empty). Poses come from one body with
arm and leg overlays, so they stay consistent.
"""
import curses
import time

PALETTE = {"W": 180, "L": 223, "g": 137, "d": 94, "E": 255, "P": 25, "H": 255, "w": 137, "b": 217,
           "m": 131, "S": 255, "N": 18, "n": 17, "C": 255, "R": 160, "K": 180, "B": 236, "T": 223,
           "D": 117, "O": 52}

HEAD = [
    "...gWWWWg...",
    "..WWWWWWWW..",
    "..WLWWWgWW..",
    "..WddWWddW..",
    "..WEEWWEEW..",
    "..WEPWWPEW..",
    "..WWWwwWWW..",
    "..WbWWWWbW..",
    "..WWWmmWWW..",
    "..WgWWWWgW..",
    "...WWWWWW...",
]
ASLEEP = HEAD[:3] + ["..WWWWWWWW..", "..WddWWddW..", "..WWWWWWWW.."] + HEAD[6:]          # eyes shut
YAWN = ASLEEP[:7] + ["..WbWOOWbW..", "..WWWOOWWW.."] + HEAD[9:]                           # and mouth wide
BODY = [
    "..NNNNNNNN..",
    ".NCNNNNNNCN.",
    ".NSRRRRRRSN.",
    ".SSSSRRSSSS.",
    ".SSSRSSRSSS.",
    ".SSSSSSSSSS.",
    ".NNNNNNNNNN.",
    ".NnNNnNNnNN.",
    "...KK..KK...",
    "...KK..KK...",
    "..BBB..BBB..",
]
# arms per pose, as (row, col) of skin in BODY; "left"/"right" also kick that foot out
ARMS = {
    "down": [(3, 0), (4, 0), (5, 0), (3, 11), (4, 11), (5, 11)],
    "up": [(2, 0), (1, 0), (0, 0), (2, 11), (1, 11), (0, 11)],
    "left": [(2, 0), (1, 0), (0, 0), (3, 11), (4, 11), (5, 11)],
    "right": [(3, 0), (4, 0), (5, 0), (2, 11), (1, 11), (0, 11)],
}
BAT = [                           # top to bottom as it hangs: the handle, then the club
    ".W.",
    ".W.",
    ".W.",
    ".W.",
    "gWg",
    "gTg",
    "gTg",
    "gTg",
    "gTg",
    "gTg",
    ".g.",
]
STEPS = [("down", 0, 0), ("left", -1, 1), ("up", 0, 0), ("right", 1, 1),
         ("down", 0, 0), ("right", 1, 1), ("up", 0, 0), ("left", -1, 1)]
WIDTH, HEIGHT = 24, 12            # the area, in character cells: wide enough to lie down in
TRANSITION = 1.6                  # seconds to fall asleep or to wake up
_pairs = {}
_state = {"awake": None, "since": 0.0}


def _shift(rows, by):
    if by < 0:
        return [r[1:] + "." for r in rows]
    if by > 0:
        return ["." + r[:-1] for r in rows]
    return rows


def standing(pose="down", shift=0, head=HEAD, bat=True):
    """The upright sprite (no bounce): head, body with this pose's arms and legs, and the bat."""
    body = [list(r) for r in BODY]
    for r, c in ARMS[pose]:
        body[r][c] = "K"
    if pose == "left":                                 # a foot kicks out
        body[-2][3], body[-2][4] = "K", "."
        body[-1][1:5] = list("BBB.")
    elif pose == "right":
        body[-2][8], body[-2][7] = "K", "."
        body[-1][7:11] = list(".BBB")
    rows = [list(r) for r in _shift(head, shift)] + body
    for r in rows:
        r.extend(["."] * len(BAT[0]))
    if bat:
        top = len(head)                                # the first body row
        raised = pose in ("up", "right")
        seq = BAT[::-1] if raised else BAT             # the club away from his hand
        start = top - len(seq) + 2 if raised else top + 5
        for i, line in enumerate(seq):
            if 0 <= start + i < len(rows):
                for j, ch in enumerate(line):
                    if ch != ".":
                        rows[start + i][len(BODY[0]) - 1 + j] = ch
    return ["".join(r) for r in rows]


def frame(step):
    pose, shift, bounce = STEPS[step % len(STEPS)]
    rows = standing(pose, shift)
    blank = "." * len(rows[0])
    return [blank] * (2 - 2 * bounce) + rows + [blank] * (2 * bounce)


def lying(radius=0):
    """On his back, head to the left: the standing sprite turned a quarter, eyes shut, the bat under
    his head, and a bubble of `radius` pixels at his nose."""
    up = standing("down", head=ASLEEP, bat=False)
    w = len(up[0])
    rows = [[up[j][w - 1 - i] for j in range(len(up))] for i in range(w)]   # a quarter turn, head left
    while rows and all(c == "." for c in rows[0]):
        rows.pop(0)
    # the bat under his head, running from above it to below it: drawn behind, so its ends peek out
    rows = [["."] * 2 + r for r in rows]
    rows = [["."] * len(rows[0])] + rows + [["."] * len(rows[0]), ["."] * len(rows[0])]
    head = [i for i, r in enumerate(rows) if any(c in "WLg" for c in r[2:9])]
    pillow = ["g"] + ["T"] * (head[-1] - head[0] + 2) + ["W", "W", "W", "g"]
    for i, ch in enumerate(pillow):
        r = head[0] - 1 + i
        if 0 <= r < len(rows):
            for c in (1, 2, 3):
                if rows[r][c] == ".":
                    rows[r][c] = ch if c != 1 or ch not in "T" else "g"
    width = len(rows[0])
    ny = next(i for i, r in enumerate(rows) if "w" in r)                   # his nose, after the turn
    nx = rows[ny].index("w")
    top_pad = 4
    rows = [["."] * width for _ in range(top_pad)] + rows
    for dy in range(radius):
        for dx in range(radius):
            if radius >= 3 and dy in (0, radius - 1) and dx in (0, radius - 1):
                continue                                # round, not square
            yy, xx = ny + top_pad - 1 - dy, nx + 1 + dx
            if 0 <= yy < len(rows) and 0 <= xx < width:
                rows[yy][xx] = "H" if radius >= 3 and dy == radius - 2 and dx == 1 else "D"
    return ["".join(r) for r in rows]


def leaning(amount):
    """Tipping over to the left (0 upright .. 1 flat), eyes shut: the sprite turned about his feet."""
    import math
    rows = standing("down", head=ASLEEP, bat=False)
    h, w = len(rows), len(rows[0])
    a = math.radians(90 * amount)
    px, py = w / 2, h - 0.5                              # the pivot: between his feet
    size = h + w
    out = [["."] * size for _ in range(size)]
    cx, cy = size / 2, size - 1                          # where the pivot lands
    for oy in range(size):
        for ox in range(size):
            dx, dy = ox + 0.5 - cx, oy + 0.5 - cy        # turn back to find the source pixel
            sx = math.cos(a) * dx - math.sin(a) * dy + px
            sy = math.sin(a) * dx + math.cos(a) * dy + py
            if 0 <= int(sy) < h and 0 <= int(sx) < w and sx >= 0 and sy >= 0:
                out[oy][ox] = rows[int(sy)][int(sx)]
    lines = ["".join(r) for r in out]
    while lines and set(lines[0]) == {"."}:              # trim what stays empty
        lines.pop(0)
    while lines and set(lines[-1]) == {"."}:
        lines.pop()
    cols = [i for i in range(size) if any(r[i] != "." for r in lines)]
    return [r[cols[0]:cols[-1] + 1] for r in lines]


def fits(rows_free, cols_free):
    return rows_free >= HEIGHT and cols_free >= WIDTH


def pair(fg, bg, base, twin=False):
    """A colour pair for (top pixel, bottom pixel), made on first use from `base` upwards. Each comes
    with a twin (the same colours, another number): neighbours alternate, so a row of identical cells
    is never sent as one repeated character, which old ncurses (macOS) draws with holes."""
    key = (fg, bg)
    if key not in _pairs:
        n = base + 2 * len(_pairs)
        if n + 1 >= curses.COLOR_PAIRS:
            return 0
        curses.init_pair(n, fg, bg)
        curses.init_pair(n + 1, fg, bg)
        _pairs[key] = n
    return curses.color_pair(_pairs[key] + (1 if twin else 0))


def _cells(put, y, x, rows, base):
    for r in range(0, len(rows), 2):
        top, bottom = rows[r], rows[r + 1] if r + 1 < len(rows) else "." * len(rows[r])
        last, twin = None, False
        for c in range(len(top)):
            a, b = PALETTE.get(top[c]), PALETTE.get(bottom[c])
            if a is None and b is None:
                last = None
                continue
            ch, fg, bg = ("▀", a, -1) if b is None else ("▄", b, -1) if a is None else ("▀", a, b)
            twin = not twin if (ch, fg, bg) == last else False
            last = (ch, fg, bg)
            put(y + r // 2, x + c, ch, pair(fg, bg, base, twin))


def _place(put, y, x, rows, base):
    """At the bottom right of the WIDTH x HEIGHT area at (y, x). Returns the sprite's top-left cell."""
    top, left = y + HEIGHT - (len(rows) + 1) // 2, x + WIDTH - len(rows[0])
    _cells(put, top, left, rows, base)
    return top, left


def show(put, y, x, awake, accent=0, dim=0, base=60, t=None):
    """The dancer in the WIDTH x HEIGHT area at (y, x): dancing when `awake`, asleep when not, and the
    way between when that just changed."""
    if curses.COLORS < 256:
        return
    t = time.time() if t is None else t
    if _state["awake"] is None:                         # the first look: no transition
        _state.update(awake=awake, since=t - TRANSITION)
    elif _state["awake"] != awake:
        _state.update(awake=awake, since=t)
    p = (t - _state["since"]) / TRANSITION              # 0..1 through the change
    if awake and p < 1:                                 # waking: pops up from lying, a "!"
        rows = leaning(1 - p) if p > 0.25 else lying()
        top, left = _place(put, y, x, rows, base)
        put(top - 1, left + 6, "!", accent | curses.A_BOLD)
    elif awake:
        rows = frame(int(t * 3))
        top, left = _place(put, y, x, rows, base)
        put(top, left, "♪" if int(t * 3) % 2 else "♫", accent | curses.A_BOLD)
    elif p < 1:                                         # falling asleep: a yawn, then tipping over
        if p < 0.35:
            rows = standing("up", head=YAWN, bat=False)
        else:
            rows = leaning((p - 0.35) / 0.65)
        _place(put, y, x, rows, base)
    else:
        radius = {0: 0, 1: 1, 2: 1, 3: 2, 4: 2, 5: 3, 6: 0, 7: 0}[int(t * 2) % 8]
        rows = lying(radius)
        top, left = _place(put, y, x, rows, base)
        step = int(t * 1.5) % 4
        for i, (dy, dx, ch) in enumerate(((0, 9, "z"), (1, 11, "z"), (2, 13, "Z"))):
            if i < step:
                put(top + 1 - dy, left + dx, ch, dim)
