"""A solver for examples/tsp in three steps, for the README's picture of a research project: text(1) to text(3).
Lines between "# step N" and "# end" are left out of the earlier steps, so every score in the picture is a real one."""
import re
from pathlib import Path

SOLVER = '''import math
import random
import time


def solve(points, seed, time_limit):
    end = time.time() + 0.6 * time_limit
    n, rng = len(points), random.Random(seed)
    d = lambda a, b: math.dist(points[a], points[b])
    near = [sorted(range(n), key=lambda b: d(a, b))[1:8] for a in range(n)]
    left, tour = set(range(1, n)), [0]
    while left:
        nxt = next((c for c in near[tour[-1]] if c in left), None)
        nxt = min(left, key=lambda c: d(tour[-1], c)) if nxt is None else nxt
        left.remove(nxt)
        tour.append(nxt)
    pos = [0] * n

    def renumber(i, j):
        for k in range(i, j):
            pos[tour[k]] = k

    def two_opt(a):
        """Uncross: replace two edges by two shorter ones."""
        for c in near[a]:
            ac = d(a, c)
            for side in (1, -1):
                a2, c2 = tour[(pos[a] + side) % n], tour[(pos[c] + side) % n]
                if d(a, a2) + d(c, c2) - ac - d(a2, c2) > 1e-10:
                    i, j = sorted((pos[a], pos[c]))
                    i, j = (i + 1, j + 1) if side == 1 else (i, j)
                    tour[i:j] = tour[i:j][::-1]
                    renumber(i, j)
                    return (a, a2, c, c2)
# step 2

    def or_opt(a):
        """Move one to three cities in a row to a better place."""
        for size in (1, 2, 3):
            for i in (pos[a], pos[a] - size + 1):
                if i < 1 or i + size >= n:
                    continue
                part = tour[i:i + size]
                before, after = tour[i - 1], tour[i + size]
                saved = d(before, part[0]) + d(part[-1], after) - d(before, after)
                for c in near[a]:
                    if c in part:
                        continue
                    for p in (pos[c], pos[c] - 1):
                        if not 0 <= p < n - 1 or i - 1 <= p < i + size:
                            continue
                        x, y = tour[p], tour[p + 1]
                        for way in (part, part[::-1]):
                            if saved - d(x, way[0]) - d(way[-1], y) + d(x, y) > 1e-10:
                                if p < i:
                                    tour[p + 1:i + size] = way + tour[p + 1:i]
                                    renumber(p + 1, i + size)
                                else:
                                    tour[i:p + 1] = tour[i + size:p + 1] + way
                                    renumber(i, p + 1)
                                return (before, after, x, y, part[0], part[-1])
# end

    def improve(todo):
        while todo and time.time() < end:
            a = todo.pop()
            changed = two_opt(a)
# step 2
            changed = changed or or_opt(a)
# end
            if changed:
                todo.extend(changed)

    renumber(0, n)
    improve(tour[:])
# step 3
    length = lambda: sum(map(d, tour, tour[1:] + tour[:1]))
    best = length()
    while time.time() < end:                 # swap two short neighbouring pieces, repair, keep it if it's shorter
        old, old_pos = tour[:], pos[:]
        i = rng.randrange(1, n - 62)
        j = i + rng.randint(1, 30)
        k = j + rng.randint(1, 30)
        ends = [tour[x] for x in (i - 1, i, j - 1, j, k - 1, k)]
        tour[i:k] = tour[j:k] + tour[i:j]
        renumber(i, k)
        improve(ends)
        now = length()
        if now < best - 1e-10:
            best = now
        else:
            tour[:], pos[:] = old, old_pos
# end
    return tour
'''


def text(step):
    return re.sub(r"# step (\d)\n(.*?)# end\n", lambda m: m[2] if int(m[1]) <= step else "", SOLVER, flags=re.S)


if __name__ == "__main__":
    import sys
    Path(sys.argv[2]).write_text(text(int(sys.argv[1])))
