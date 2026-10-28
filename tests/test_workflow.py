"""End-to-end test of the multi-agent workflow on the example task.

Run: python3 -m unittest discover tests
"""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FAST_CONFIG = REPO.joinpath("research.toml").read_text().replace(
    'dev = ["uniform-200-1", "uniform-500-2", "clustered-300-3", "clustered-600-4", "grid-400-5", "ring-300-6"]',
    'dev = ["uniform-120-1", "clustered-150-2"]').replace(
    'holdout = ["uniform-800-7", "clustered-800-8", "grid-625-9", "ring-500-10"]',
    'holdout = ["uniform-160-3"]').replace("seeds = [0, 1]", "seeds = [0]")

TWO_OPT = '''

_nn = solve


def solve(points, seed, time_limit):
    tour = _nn(points, seed, time_limit)
    n, d = len(tour), lambda a, b: math.dist(points[a], points[b])
    improved = True
    while improved:
        improved = False
        for i in range(1, n - 1):
            for j in range(i + 1, n):
                a, b, c, e = tour[i - 1], tour[i], tour[j], tour[(j + 1) % n]
                if d(a, c) + d(b, e) < d(a, b) + d(c, e) - 1e-12:
                    tour[i:j + 1] = reversed(tour[i:j + 1])
                    improved = True
    return tour
'''


class Workflow(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        for name in ("arpp.py", "evaluate.py"):
            shutil.copy(REPO / name, self.dir)
        shutil.copytree(REPO / "target", self.dir / "target")
        (self.dir / "research.toml").write_text(FAST_CONFIG)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def arpp(self, agent, *args, ok=True):
        p = subprocess.run([sys.executable, "arpp.py", "--as", agent, *args], cwd=self.dir,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode == 0, ok, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def test_full_cycle(self):
        self.arpp("lead", "init")
        self.arpp("alice", "join")
        self.arpp("bob", "join")

        # Results require a plan first; claimed areas are exclusive.
        self.assertIn("pre-registration", self.arpp("alice", "eval", "alice-2opt", ok=False))
        self.arpp("alice", "claim", "local-search")
        self.arpp("bob", "prereg", "bob-x", "--area", "local-search", "--hypothesis", "h", "--criteria", "c", ok=False)
        self.arpp("alice", "prereg", "alice-2opt", "--area", "local-search",
                  "--hypothesis", "2-opt removes crossings", "--criteria", "mean improves")

        with open(self.dir / "work/alice/solve.py", "a") as f:
            f.write(TWO_OPT)
        self.assertIn("verdict: promising", self.arpp("alice", "eval", "alice-2opt"))

        # A broken candidate is invalid, and failures are recorded.
        self.arpp("bob", "prereg", "bob-broken", "--area", "construction", "--hypothesis", "h", "--criteria", "c")
        (self.dir / "work/bob/solve.py").write_text("def solve(points, seed, time_limit):\n    return [0]\n")
        self.assertIn("verdict: invalid", self.arpp("bob", "eval", "bob-broken"))
        self.arpp("bob", "reject", "bob-broken", "returns an incomplete tour")

        # Only the lease holder accepts; acceptance runs the holdout.
        self.arpp("alice", "handoff", "alice-2opt", "--to", "lead", "ready")
        self.arpp("alice", "accept", "alice-2opt", ok=False)
        self.assertIn("HANDOFF", self.arpp("lead", "inbox"))
        self.assertIn("ACCEPTED alice-2opt as v1", self.arpp("lead", "accept", "alice-2opt"))

        # Everyone learns about it; stale workspaces are flagged and can be reset.
        self.assertIn("ACCEPTED alice-2opt", self.arpp("bob", "inbox"))
        self.assertIn("STALE", self.arpp("bob", "status"))
        self.arpp("bob", "join", "--reset")
        self.assertIn("_nn = solve", (self.dir / "work/bob/solve.py").read_text())

        # Snapshots are immutable, and rollback restores the previous version.
        self.assertFalse(any(p.stat().st_mode & 0o222 for p in (self.dir / ".arpp/versions/v1").rglob("*") if p.is_file()))
        self.arpp("lead", "rollback", "test")
        self.assertIn("accepted: v0", self.arpp("lead", "log"))


if __name__ == "__main__":
    unittest.main()
