"""Evaluator for the example task. Fixed: agents never edit this file.

Protocol (what arpp.py expects from ANY evaluator):
    python3 evaluate.py --candidate DIR --fixtures a,b,c --seed N
    -> last stdout line is JSON {"scores": {fixture: number}, "errors": ["..."]}
A fixture that fails must be left out of "scores" and explained in "errors".

Here a fixture name is "<kind>-<cities>-<id>" and is turned into a deterministic
instance. The score is tour length divided by the Beardwood-Halton-Hammersley
estimate 0.7124*sqrt(n) for random uniform cities in the unit square (lower is better).
"""
import argparse
import hashlib
import json
import math
import random
import subprocess
import sys

TIME_LIMIT = 2.0  # seconds per instance, enforced

RUNNER = """
import json, sys
sys.path.insert(0, sys.argv[1])
from solve import solve
req = json.load(sys.stdin)
print(json.dumps(solve([tuple(p) for p in req["points"]], req["seed"], req["time_limit"])))
"""


def instance(name):
    kind, n, _ = name.split("-")
    n = int(n)
    rng = random.Random(hashlib.sha256(name.encode()).hexdigest())
    if kind == "uniform":
        return [(rng.random(), rng.random()) for _ in range(n)]
    if kind == "clustered":
        centers = [(rng.random(), rng.random()) for _ in range(max(2, n // 60))]
        pts = []
        for _ in range(n):
            cx, cy = rng.choice(centers)
            pts.append((min(1, max(0, rng.gauss(cx, 0.04))), min(1, max(0, rng.gauss(cy, 0.04)))))
        return pts
    if kind == "grid":
        side = math.isqrt(n)
        pts = [((i + 0.5) / side, (j + 0.5) / side) for i in range(side) for j in range(side)]
        rng.shuffle(pts)
        return pts
    if kind == "ring":
        return [(0.5 + (0.3 + rng.gauss(0, 0.02)) * math.cos(a), 0.5 + (0.3 + rng.gauss(0, 0.02)) * math.sin(a))
                for a in (rng.uniform(0, 2 * math.pi) for _ in range(n))]
    raise ValueError(f"unknown fixture kind {kind!r}")


def tour_length(pts, tour):
    return sum(math.dist(pts[tour[i]], pts[tour[i - 1]]) for i in range(len(tour)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--fixtures", required=True)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    scores, errors = {}, []
    for name in a.fixtures.split(","):
        pts = instance(name)
        req = json.dumps({"points": pts, "seed": a.seed, "time_limit": TIME_LIMIT})
        try:
            p = subprocess.run([sys.executable, "-I", "-c", RUNNER, a.candidate], input=req,
                               capture_output=True, text=True, timeout=TIME_LIMIT + 0.5)
        except subprocess.TimeoutExpired:
            errors.append(f"{name}: exceeded {TIME_LIMIT}s")
            continue
        try:
            tour = json.loads(p.stdout.strip().splitlines()[-1])
        except (IndexError, json.JSONDecodeError):
            errors.append(f"{name}: crashed: {p.stderr.strip()[-300:]}")
            continue
        if sorted(tour) != list(range(len(pts))):
            errors.append(f"{name}: not a permutation of all {len(pts)} cities")
            continue
        scores[name] = tour_length(pts, tour) / (0.7124 * math.sqrt(len(pts)))
    print(json.dumps({"scores": scores, "errors": errors}))


if __name__ == "__main__":
    main()
