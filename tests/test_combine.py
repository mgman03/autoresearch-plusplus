"""Combining experiments, on a toy project where every outcome is predictable: each fixture's
score is 1 + the number of "GOOD" markers in one file of the candidate.

Run: python3 -m unittest discover tests
"""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

EVALUATOR = '''
import argparse, json, pathlib
ap = argparse.ArgumentParser()
for a in ("--candidate", "--fixtures", "--seed"): ap.add_argument(a)
a = ap.parse_args()
d = pathlib.Path(a.candidate)
count = lambda f: (d / f).read_text().count("GOOD") if (d / f).exists() else 0
scores = {"fa": 1 + count("a.txt"), "fb": 1 + count("b.txt"), "fab": 1 + count("a.txt") + count("b.txt")}
print(json.dumps({"scores": {f: scores[f] for f in a.fixtures.split(",")}, "errors": []}))
'''

CONFIG = '''
[goal]
statement = "Collect GOOD markers."
target = "target"
evaluate = "python3 evaluate.py"
[metric]
direction = "maximize"
min_improvement = 0.05
max_fixture_regression = 0.02
[fixtures]
dev = ["fa", "fb"]
holdout = ["fab"]
seeds = [0]
[workflow]
auto_combine = AUTO
[search]
embed = ""
'''


class Combine(unittest.TestCase):
    def setUp(self, auto=False):
        self.dir = Path(tempfile.mkdtemp())
        shutil.copy(REPO / "arpp.py", self.dir)
        shutil.copytree(REPO / "arpp", self.dir / "arpp", ignore=shutil.ignore_patterns("__pycache__"))
        (self.dir / "evaluate.py").write_text(EVALUATOR)
        (self.dir / "research.toml").write_text(CONFIG.replace("AUTO", "true" if auto else "false"))
        (self.dir / "target").mkdir()
        for name in ("a.txt", "b.txt", "c.txt"):
            (self.dir / "target" / name).write_text("line1\nline2\nline3\n")
        self.arpp("lead", "init")
        for agent in ("alice", "bob"):
            self.arpp(agent, "join")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def arpp(self, agent, *args, ok=True):
        p = subprocess.run([sys.executable, "arpp.py", "--as", agent, *args], cwd=self.dir,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode == 0, ok, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def experiment(self, agent, exp, area, file, old="line2", new="line2 GOOD"):
        """Pre-register, make the change in the agent's workspace, evaluate."""
        self.arpp(agent, "prereg", exp, "--area", area, "--hypothesis", f"edit {file}", "--criteria", "c")
        path = self.dir / "work" / agent.replace("/", "--") / file
        path.write_text(path.read_text().replace(old, new))
        return self.arpp(agent, "eval", exp)

    def test_complementary_experiments_stack(self):
        self.assertIn("verdict: promising", self.experiment("alice", "A", "area-a", "a.txt"))
        self.assertIn("verdict: promising", self.experiment("bob", "B", "area-b", "b.txt"))

        # suggest and status point out the complementary pair
        self.assertIn("combine A + B", self.arpp("lead", "suggest"))
        self.assertIn("Combination candidates", self.arpp("lead", "status"))

        out = self.arpp("alice", "combine", "AB", "A", "B")
        self.assertIn("A: applied cleanly", out)
        self.assertIn("B: applied cleanly", out)

        # the ablation compares the combination with the accepted version and each parent
        out = self.arpp("alice", "eval", "AB")
        self.assertIn("combined", out)
        self.assertIn("verdict: promising", out)
        self.assertIn("vs best parent", out)

        self.arpp("alice", "handoff", "AB", "--to", "lead", "A and B stack")
        out = self.arpp("lead", "accept", "AB")
        self.assertIn("ACCEPTED AB as v1", out)
        self.assertIn("superseded (their changes are now part of v1): A, B", out)
        self.assertIn("superseded by AB", self.arpp("lead", "log") + self.arpp("lead", "brief", "area-a"))
        show = self.arpp("lead", "show", "AB")
        self.assertIn("**Combines:** A, B", show)
        self.assertIn("Combination vs its parents", show)
        self.assertIn("Combined into:** AB", self.arpp("lead", "show", "A"))
        self.assertNotIn("combine A + B", self.arpp("lead", "suggest"))   # done, no longer suggested
        self.arpp("alice", "eval", "A", ok=False)                          # superseded experiments are closed

    def test_combination_that_does_not_stack_records_the_lesson(self):
        self.experiment("alice", "A", "area-a", "a.txt")
        self.assertIn("no-effect", self.experiment("bob", "C", "area-c", "c.txt"))   # no score change
        out = self.arpp("alice", "combine", "AC", "A", "C")
        self.assertIn("C is 'no-effect' on its own", out)
        out = self.arpp("alice", "eval", "AC")
        self.assertIn("verdict: no-synergy", out)
        self.assertIn("A + C don't stack", out)
        self.assertIn("A + C don't stack", self.arpp("lead", "search", "stack"))
        self.arpp("lead", "accept", "AC", ok=False)

    def test_conflicting_changes_are_reported(self):
        self.experiment("alice", "A", "area-a", "a.txt")
        self.experiment("bob", "D", "area-d", "a.txt", new="line2 GOOD GOOD")   # same line as A
        out = self.arpp("alice", "combine", "AD", "A", "D")
        self.assertIn("D: CONFLICTS", out)
        self.assertIn("resolve the *.rej files", out)
        self.assertTrue(list((self.dir / "work/alice").glob("*.rej")))

    def test_validation(self):
        self.experiment("alice", "A", "area-a", "a.txt")
        self.arpp("alice", "combine", "X", "nope", ok=False)
        self.arpp("alice", "combine", "X", "A", "A", ok=False)
        self.arpp("lead", "accept", "A")
        self.assertIn("already accepted", self.arpp("alice", "combine", "X", "A", ok=False))

    def test_stale_result_is_suggested_for_a_recheck(self):
        self.experiment("alice", "A", "area-a", "a.txt")
        self.experiment("bob", "B", "area-b", "b.txt")
        self.arpp("lead", "accept", "A")
        self.assertIn("stale", self.arpp("lead", "accept", "B", ok=False))
        self.assertIn("re-check B on v1", self.arpp("lead", "suggest"))
        self.arpp("bob", "combine", "B-on-v1", "B")
        self.assertIn("verdict: promising", self.arpp("bob", "eval", "B-on-v1"))


class AutoCombine(Combine):
    def setUp(self):
        super().setUp(auto=True)

    def test_accept_rechecks_stale_results_automatically(self):
        self.experiment("alice", "A", "area-a", "a.txt")
        self.experiment("bob", "B", "area-b", "b.txt")
        out = self.arpp("lead", "accept", "A")
        self.assertIn("auto re-check: does B still help on top of v1?", out)
        self.assertIn("verdict: promising", out)
        self.assertIn("auto re-check B-on-v1", self.arpp("bob", "inbox"))
        self.assertTrue((self.dir / "work/.auto/B-on-v1").is_dir())
        self.assertIn("ACCEPTED B-on-v1 as v2", self.arpp("lead", "accept", "B-on-v1"))
        self.assertIn("Superseded by:** B-on-v1", self.arpp("lead", "show", "B"))

    def test_stale_result_is_suggested_for_a_recheck(self):
        # With auto_combine on, accept already re-checks stale results, so nothing is left to suggest.
        self.experiment("alice", "A", "area-a", "a.txt")
        self.experiment("bob", "B", "area-b", "b.txt")
        self.arpp("lead", "accept", "A")
        self.assertNotIn("re-check B", self.arpp("lead", "suggest"))

    # the other inherited tests also run with auto_combine on
