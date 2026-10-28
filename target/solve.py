"""The file the agents edit (example task: travelling salesman).

solve(points, seed, time_limit) -> list of indices visiting every city exactly once.
Points are (x, y) floats in the unit square. evaluate.py kills the process if it
runs longer than the time limit, so leave a margin. Standard library only.
"""
import math


def solve(points, seed, time_limit):
    # Baseline: nearest-neighbour tour from city 0.
    n = len(points)
    unvisited = set(range(1, n))
    tour = [0]
    while unvisited:
        x, y = points[tour[-1]]
        nxt = min(unvisited, key=lambda j: math.hypot(points[j][0] - x, points[j][1] - y))
        unvisited.remove(nxt)
        tour.append(nxt)
    return tour
