"""A little pixel dancer for the console: a wooden fellow in a sailor uniform, after a dance video the
author likes. Drawn with half blocks (two pixels per character cell). He dances while agents work and
sleeps (lying down, a bubble at his nose) while they don't.

Sprites are rows of one letter per pixel (see PALETTE; "." is empty). Two sizes: BIG (16 x 28 pixels)
where there is room, SMALL (12 x 20) otherwise.
"""
import curses
import time

PALETTE = {"T": 223, "t": 186, "W": 180, "L": 223, "g": 137, "d": 94, "E": 255, "P": 25, "p": 17, "H": 255, "w": 137, "b": 217,
           "m": 131, "S": 255, "s": 252, "N": 18, "n": 17, "C": 255, "R": 160, "K": 180, "B": 236, "D": 117}

# ---------------------------------------------------------------- big

BIG_HEAD = [
    "....gWWWWWWg....",
    "...WWWWWWWWWW...",
    "...WLWWWgWWWW...",
    "...WLWWWWWWgW...",
    "...WddWWWWddW...",
    "...WEEEWWEEEW...",
    "...WEPEWWEPEW...",
    "...WEPEWWEPEW...",
    "...WWWWwwWWWW...",
    "...WbWWWWWWbW...",
    "...WWWWmmWWWW...",
    "...WWWWWWWWWW...",
    "...WgWWWWWWgW...",
    "....WWWWWWWW....",
]
BIG_BODY = [
    "...NNNNNNNNNN...",
    "..NCNNNNNNNNCN..",
    "..NSSRRRRRRSSN..",
    "..SSSSSRRSSSSS..",
    "..SSSSRSSRSSSS..",
    "..SSSSSSSSSSSS..",
    "..SSSSSSSSSSSS..",
    "..NNNNNNNNNNNN..",
    "..NNnNNnNNnNNN..",
    ".NNNNNNNNNNNNNN.",
    "....KK....KK....",
    "....KK....KK....",
    "....KK....KK....",
    "...BBB....BBB...",
]
# arms and legs per pose: (row, col) pixels of skin in the body, and feet moved
ARMS = {
    "down": [(3, 1), (4, 1), (5, 1), (6, 1), (3, 14), (4, 14), (5, 14), (6, 14)],
    "up": [(2, 1), (1, 0), (0, 0), (2, 14), (1, 15), (0, 15)],
    "left": [(2, 1), (1, 0), (0, 0), (3, 14), (4, 14), (5, 14), (6, 14)],
    "right": [(3, 1), (4, 1), (5, 1), (6, 1), (2, 14), (1, 15), (0, 15)],
}
LEGS = {"down": None, "up": None, "left": "left", "right": "right"}

BIG_LYING = [                     # on his back, seen from the side: nose up, legs out to the right
    "...ww.............",
    "..gWWWg...........",
    ".WWWWWWW..........",
    "WWddWWWWWNNNNN....",
    "WbWWWWWWWNCRRSS...",
    "WWWmmWWWWNSSSSNKKB",
    "WWWWWWWWWNNNNNNKKB",
    ".WgWWWWg.NnNNnN...",
    "gTTTTTTTgWWWW.....",
    ".gggggggg.........",
]
BIG_NOSE = (0, 4)                 # where the bubble grows from, in BIG_LYING

# ---------------------------------------------------------------- small

SMALL_HEAD = [
    "....dwwwd...",
    "...wWWWWWw..",
    "...WWWWWWW..",
    "...WEEWEEW..",
    "...WEPWEPW..",
    "...WWWWWWW..",
    "...WWWwWWW..",
    "...WWWWWWW..",
    "...WWdddWW..",
    "....WWWWW...",
]
SMALL_BODY = [
    "...NNNNNNN..",
    "..NsSRRSsSN.",
    "..SSSRRSSS..",
    "..SSSSSSSS..",
    "...SSSSSSS..",
    "...NNNNNNN..",
    "...NNNNNNN..",
    "....K...K...",
    "....K...K...",
    "...BB...BB..",
]
SMALL_ARMS = {"down": [(2, 2), (3, 2), (2, 11), (3, 11)], "up": [(1, 1), (0, 0), (1, 11), (0, 11)],
              "left": [(1, 1), (0, 0), (2, 11), (3, 11)], "right": [(2, 2), (3, 2), (1, 11), (0, 11)]}
SMALL_LYING = [
    "..ww........",
    ".WWWW.......",
    "WddWWNNNN...",
    "WWmWWNRSSKKB",
    ".WWW.NNNN...",
    "gTTTTgWWW...",
]
SMALL_NOSE = (0, 3)

# the dance: (pose, head shift, bounce)
STEPS = [("down", 0, 0), ("left", -1, 1), ("up", 0, 0), ("right", 1, 1),
         ("down", 0, 0), ("right", 1, 1), ("up", 0, 0), ("left", -1, 1)]
SIZES = {"big": (20, 16), "small": (16, 11)}       # (width, height) in cells, with room to bounce
WIDTH, HEIGHT = SIZES["small"]
_pairs = {}


def size_for(rows_free, cols_free):
    """"big", "small" or None: the largest dancer that fits."""
    for name in ("big", "small"):
        w, h = SIZES[name]
        if rows_free >= h and cols_free >= w:
            return name
    return None


def _shift(rows, by):
    if by < 0:
        return [r[1:] + "." for r in rows]
    if by > 0:
        return ["." + r[:-1] for r in rows]
    return rows


def frame(step, size="small"):
    pose, shift, bounce = STEPS[step % len(STEPS)]
    head, body = (BIG_HEAD, BIG_BODY) if size == "big" else (SMALL_HEAD, SMALL_BODY)
    arms = (ARMS if size == "big" else SMALL_ARMS)[pose]
    body = [list(r) for r in body]
    for r, c in arms:
        body[r][c] = "K"
    if LEGS[pose] and size == "big":                  # one foot kicks out
        feet = body[-1]
        if LEGS[pose] == "left":
            body[-2][4] = "."
            body[-2][3] = "K"
            feet[2:6] = list("BBB.")
        else:
            body[-2][11] = "."
            body[-2][12] = "K"
            feet[10:14] = list(".BBB")
    width = len(head[0])
    rows = [list(r) for r in ["." * width] * (2 - 2 * bounce) + _shift(head, shift) + ["".join(r) for r in body]
            + ["." * width] * (2 * bounce)]
    # his wooden bat, in the right hand: the club end up when that arm is raised, down when it hangs
    for r in rows:
        r.extend(["."] * 3)
    top = (2 - 2 * bounce) + len(head)                # the first body row
    raised = pose in ("up", "right")
    if size == "big":
        bat = [".g.", "gTg", "gTg", "gTg", "gtg", ".W.", ".W.", ".W."]
        col = width - 1
        start = top - len(bat) + 1 if raised else top + 6
    else:
        bat = ["gTg", "gtg", ".W.", ".W.", ".W."]
        col = width - 1
        start = top - len(bat) + 1 if raised else top + 3
    if not raised:
        bat = bat[::-1]
    for i, line in enumerate(bat):
        r = start + i
        if 0 <= r < len(rows):
            for j, ch in enumerate(line):
                if ch != "." and col + j < len(rows[r]):
                    rows[r][col + j] = ch
    return ["".join(r) for r in rows]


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


def draw(put, y, x, size="small", base=60, t=None):
    """Dancing, with its top-left cell at (y, x). put(y, x, text, attr) writes one cell."""
    if curses.COLORS < 256:
        return
    _cells(put, y, x, frame(int((time.time() if t is None else t) * 3), size), base)


def sleep(put, y, x, size="small", z_attr=0, base=60, t=None):
    """Asleep on his back at the bottom of the same area: a bubble swells at his nose and pops,
    and z's drift up."""
    if curses.COLORS < 256:
        return
    t = time.time() if t is None else t
    lying, nose = (BIG_LYING, BIG_NOSE) if size == "big" else (SMALL_LYING, SMALL_NOSE)
    rows = [list(r) for r in lying]
    phase = int(t * 2) % 8                         # the bubble grows for 6 beats, pops, rests
    radius = {0: 0, 1: 1, 2: 1, 3: 2, 4: 2, 5: 3, 6: 0, 7: 0}[phase]
    ny, nx = nose
    top_pad = 4
    rows = [["."] * len(rows[0]) for _ in range(top_pad)] + rows
    for dy in range(radius):
        for dx in range(radius):
            if radius >= 3 and dy in (0, radius - 1) and dx in (0, radius - 1):
                continue                          # round, not square
            yy, xx = ny + top_pad - 1 - dy, nx + 1 + dx
            if 0 <= yy < len(rows) and xx < len(rows[0]):
                rows[yy][xx] = "H" if (radius >= 3 and dy == radius - 2 and dx == 1) else "D"   # with a shine
    rows = ["".join(r) for r in rows]
    h = SIZES[size][1]
    top = y + h - (len(rows) + 1) // 2
    _cells(put, top, x, rows, base)
    step = int(t * 1.5) % 4
    for i, (dy, dx, ch) in enumerate(((0, 2, "z"), (1, 4, "z"), (2, 6, "Z"))):
        if i < step:
            put(top - 1 - dy, x + len(lying[0]) // 2 + dx, ch, z_attr)
