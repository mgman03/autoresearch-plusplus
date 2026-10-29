"""Deterministic stand-in for tools/embed.py in tests: a tiny concept vocabulary, so
paraphrases with no shared words still land close together. Standard library only."""
import json
import math
import re
import sys

CONCEPTS = {
    "anneal": "sa", "annealing": "sa", "metropolis": "sa", "temperature": "sa", "cooling": "sa",
    "2-opt": "2opt", "two-opt": "2opt", "uncross": "2opt", "crossing": "2opt",
    "kd-tree": "spatial", "k-d": "spatial", "spatial": "spatial", "index": "spatial",
    "greedy": "greedy", "insertion": "insert", "insert": "insert",
}


def vec(text):
    words = re.findall(r"[a-z0-9-]+", text.lower())
    keys = sorted(set(CONCEPTS.values()))
    v = [sum(1 for w in words if CONCEPTS.get(w) == k) for k in keys] + [0.05]
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


print(json.dumps([vec(t) for t in json.load(sys.stdin)]))
