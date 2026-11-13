"""A little pixel dancer for the console: a wooden fellow in a sailor uniform, after a dance video the
author likes. Drawn with half blocks (two pixels per character cell), four poses, one every tick.

Each frame is rows of one letter per pixel; see PALETTE for what the letters mean ("." is empty).
"""
import curses
import time

PALETTE = {"W": 180, "w": 137, "d": 94, "E": 255, "P": 25, "S": 255, "s": 252, "N": 18, "R": 160,
           "K": 180, "B": 236}

HEAD = [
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

BODIES = {
    "down": [
        "...NNNNNNN..",
        "..NsSRRSsSN.",
        "..KSSRRSSSK.",
        "..KSSSSSSSK.",
        "...SSSSSSS..",
        "...NNNNNNN..",
        "...NNNNNNN..",
        "....K...K...",
        "....K...K...",
        "...BB...BB..",
    ],
    "up": [
        "K..NNNNNNN.K",
        ".KNsSRRSsSK.",
        "..SSSRRSSS..",
        "..SSSSSSSS..",
        "...SSSSSSS..",
        "...NNNNNNN..",
        "...NNNNNNN..",
        "....K...K...",
        "....K...K...",
        "...BB...BB..",
    ],
    "left": [
        "...NNNNNNN..",
        ".KNsSRRSsSN.",
        "K.SSSRRSSSK.",
        "..SSSSSSSSK.",
        "...SSSSSSS..",
        "...NNNNNNN..",
        "..NNNNNNN...",
        "...K....K...",
        "..K.....K...",
        ".BB....BB...",
    ],
    "right": [
        "...NNNNNNN..",
        "..NsSRRSsSK.",
        "..KSSRRSSS.K",
        "..KSSSSSSS..",
        "...SSSSSSS..",
        "...NNNNNNN..",
        "....NNNNNNN.",
        "....K....K..",
        "....K.....K.",
        "...BB....BB.",
    ],
}

# asleep, lying down: head on the left, eyes shut
LYING = [
    "............",
    ".dwwwd......",
    "wWWWWWNNNNN.",
    "WddWddNSRSSK",
    "WWWWWWNSRSSK",
    "WWWdWWNSSSSN",
    "wWWWWwNNNNNN",
    "..........BB",
]

# the dance: (pose, head shift, bounce)
STEPS = [("down", 0, 0), ("left", -1, 1), ("up", 0, 0), ("right", 1, 1),
         ("down", 0, 0), ("right", 1, 1), ("up", 0, 0), ("left", -1, 1)]
WIDTH, HEIGHT = 12, 11            # in character cells (20 pixels tall, plus room to bounce)
_pairs = {}


def frame(step):
    pose, shift, bounce = STEPS[step % len(STEPS)]
    head = [(row[-shift:] + row[:-shift]) if shift > 0 else (row[-shift:] + row[:-shift] if shift < 0 else row)
            for row in HEAD]
    if shift < 0:
        head = [row[1:] + "." for row in HEAD]
    elif shift > 0:
        head = ["." + row[:-1] for row in HEAD]
    rows = ["." * 12] * (2 - 2 * bounce) + head + BODIES[pose] + ["." * 12] * (2 * bounce)
    return rows


def pair(fg, bg, base):
    """A colour pair for (top pixel, bottom pixel), made on first use from `base` upwards."""
    key = (fg, bg)
    if key not in _pairs:
        n = base + len(_pairs)
        if n >= curses.COLOR_PAIRS:
            return 0
        curses.init_pair(n, fg, bg)
        _pairs[key] = n
    return curses.color_pair(_pairs[key])


def _cells(put, y, x, rows, base):
    for r in range(0, len(rows), 2):
        top, bottom = rows[r], rows[r + 1] if r + 1 < len(rows) else "." * 12
        for c in range(len(top)):
            a, b = PALETTE.get(top[c]), PALETTE.get(bottom[c])
            if a is None and b is None:
                continue
            if b is None:
                put(y + r // 2, x + c, "▀", pair(a, -1, base))
            elif a is None:
                put(y + r // 2, x + c, "▄", pair(b, -1, base))
            else:
                put(y + r // 2, x + c, "▀", pair(a, b, base))


def sleep(put, y, x, z_attr=0, base=60, t=None):
    """Lying down asleep at the bottom of the same area, with z's drifting up."""
    if curses.COLORS < 256:
        return
    t = time.time() if t is None else t
    _cells(put, y + HEIGHT - len(LYING) // 2, x, LYING, base)
    step = int(t * 1.5) % 4
    for i, (dy, dx, ch) in enumerate(((0, 2, "z"), (1, 4, "z"), (2, 6, "Z"))):
        if i <= step - 1 or step == 3:
            put(y + HEIGHT - len(LYING) // 2 - 2 - dy, x + dx, ch, z_attr)


def draw(put, y, x, base=60, t=None):
    """Draw the dancer with its top-left cell at (y, x). put(y, x, text, attr) writes one cell."""
    if curses.COLORS < 256:
        return
    _cells(put, y, x, frame(int((time.time() if t is None else t) * 3)), base)
