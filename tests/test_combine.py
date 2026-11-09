"""Combining experiments, on a toy project where every outcome is predictable: each fixture's
score is 1 + the number of "GOOD" minus "BAD" markers in one file of the candidate.

Run: python3 tests/run.py (all modules in parallel) or python3 -m unittest discover tests
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("ARPP_HOME", tempfile.mkdtemp(prefix="arpp-home-"))   # never the real ~/.arpp

REPO = Path(__file__).resolve().parent.parent

EVALUATOR = '''
import argparse, json, pathlib

ap = argparse.ArgumentParser()
for a in ("--candidate", "--fixtures", "--seed"): ap.add_argument(a)
a = ap.parse_args()
d = pathlib.Path(a.candidate)
text = lambda f: (d / f).read_text() if (d / f).exists() else ""
count = lambda f: text(f).count("GOOD") - text(f).count("BAD")
if "PART1" in text("a.txt") and "PART2" in text("b.txt"):
    raise SystemExit("the two halves clash")   # fine alone, broken together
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


MODULE = """def f():
    x = 1
    y = 2
    z = 3
    w = 4
    v = 5
    u = 6
    t = 7
    return x


def g():
    return 2
"""


class Combine(unittest.TestCase):
    def setUp(self, auto=False):
        self.dir = Path(tempfile.mkdtemp())
        shutil.copy(REPO / "arpp.py", self.dir)
        shutil.copytree(REPO / "arpp", self.dir / "arpp", ignore=shutil.ignore_patterns("__pycache__"))
        (self.dir / "evaluate.py").write_text(EVALUATOR)
        (self.dir / "research.toml").write_text(CONFIG.replace("AUTO", "true" if auto else "false"))
        (self.dir / "target").mkdir()
        for name in ("a.txt", "b.txt", "c.txt"):
            (self.dir / "target" / name).write_text("".join(f"line{i}\n" for i in range(1, 13)))
        (self.dir / "target" / "m.py").write_text(MODULE)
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

    def experiment(self, agent, exp, area, file, old="line2\n", new="line2 GOOD\n"):
        """Pre-register (which starts from a clean copy of the accepted version), change, evaluate."""
        self.arpp(agent, "prereg", exp, "--area", area, "--hypothesis", f"edit {file}", "--criteria", "c", "--tags", "t")
        path = self.dir / "work" / agent.replace("/", "--") / file
        path.write_text(path.read_text().replace(old, new))
        return self.arpp(agent, "eval", exp)

    def test_complementary_experiments_stack(self):
        self.assertIn("verdict: promising", self.experiment("alice", "A", "area-a", "a.txt"))
        self.assertIn("verdict: promising", self.experiment("bob", "B", "area-b", "b.txt"))

        # suggest and status point out the complementary pair
        self.assertIn("combine A + B", self.arpp("lead", "status"))
        self.assertIn("Combination candidates", self.arpp("lead", "status", "--full"))

        out = self.arpp("alice", "combine", "AB", "A", "B")
        self.assertIn("A: merged cleanly", out)
        self.assertIn("B: merged cleanly", out)

        # the ablation compares the combination with the accepted version and each parent
        out = self.arpp("alice", "eval", "AB")
        self.assertIn("combined", out)
        self.assertIn("verdict: promising", out)
        self.assertIn("vs best parent", out)

        self.arpp("alice", "handoff", "AB", "--to", "lead", "A and B stack")
        out = self.arpp("lead", "accept", "AB")
        self.assertIn("ACCEPTED AB as v1", out)
        self.assertIn("superseded (their changes are now part of v1): A, B", out)
        self.assertIn("superseded by AB", self.arpp("lead", "show") + self.arpp("lead", "show", "area-a"))
        show = self.arpp("lead", "show", "AB")
        self.assertIn("**Combines:** A, B", show)
        self.assertIn("Combination vs its parents", show)
        self.assertIn("Combined into:** AB", self.arpp("lead", "show", "A"))
        self.assertNotIn("combine A + B", self.arpp("lead", "status"))   # done, no longer suggested
        self.arpp("alice", "eval", "A", ok=False)                          # superseded experiments are closed

    def test_accept_closes_experiments_it_already_contains(self):
        self.experiment("alice", "A", "area-a", "a.txt")
        self.arpp("alice", "combine", "A2", "A")                           # a re-check of A
        self.arpp("alice", "eval", "A2")
        self.experiment("bob", "B", "area-b", "b.txt")
        self.experiment("bob", "B-dup", "area-b2", "b.txt")                # the same edit again
        self.experiment("alice", "E", "area-e", "a.txt", old="line10\n", new="line10 GOOD\n")  # not included
        self.arpp("lead", "combine", "L", "A2", "B")
        self.arpp("lead", "eval", "L")
        out = self.arpp("lead", "accept", "L")
        self.assertIn("superseded (their changes are now part of v1): A2, B, A, B-dup", out)
        st = self.arpp("lead", "show")
        for x in ("A", "A2", "B", "B-dup"):
            self.assertIn(f"{x}", st)
        self.assertIn("Superseded by:** L", self.arpp("lead", "show", "A"))
        self.assertIn("Superseded by:** L", self.arpp("lead", "show", "B-dup"))
        self.assertNotIn("superseded", self.arpp("lead", "show", "E").split("**Status:**")[-1].split("\n")[0])
        self.assertNotIn("failed", self.arpp("lead", "show", "area-b2").lower().split("accepted")[0])

    def test_accept_proposes_closing_rival_implementations(self):
        self.experiment("alice", "A", "area-a", "a.txt")                                   # fa 1 -> 2
        self.experiment("bob", "R", "area-r", "a.txt", new="line2 also GOOD\n")            # rival: same line, fa 2
        self.experiment("bob", "R2", "area-r2", "a.txt", new="line2 GOOD GOOD\n")          # same line, fa 3: better
        self.experiment("bob", "S", "area-s", "a.txt", old="line10\n", new="line10 GOOD\n")  # elsewhere: may stack
        self.experiment("bob", "B", "area-b", "b.txt")                                     # fb: something else
        out = self.arpp("lead", "accept", "A")
        self.assertIn("proposal: R looks like a rival (v1 scores at least as well on fa, and it changes the same "
                      "code; its author is told). To close it: arpp reject R \"rival of A\" --superseded-by A", out)
        self.assertNotIn("R2 looks like", out)
        self.assertIn("their changes merge cleanly, so they may stack; their authors are asked to re-check or "
                      "reject: S", out)
        for still_open in ("R", "R2", "S", "B"):                                       # nothing is closed by itself
            self.assertNotIn("superseded", self.arpp("lead", "show", still_open).split("**Status:**")[1].split("\n")[0])
        inbox = self.arpp("bob", "status")
        self.assertIn("R looks like a rival of A, accepted as v1", inbox)
        self.assertIn("v1 is already as good as S on fa, but your change merges cleanly", inbox)
        # the lead decides: closing as superseded needs no lesson and is not a failure
        self.arpp("lead", "reject", "R", "no reason given", ok=False)                   # a plain reject needs a lesson
        self.assertIn("closed R as superseded by A", self.arpp("lead", "reject", "R", "rival of A", "--superseded-by", "A"))
        self.assertIn("**Status:** superseded", self.arpp("lead", "show", "R"))
        self.assertNotIn("failed", self.arpp("lead", "show", "area-r").split("## Failed attempts")[1].split("##")[0]
                         .replace("- none", ""))

    def test_status_shows_only_what_changed_since_the_last_look(self):
        first = self.arpp("bob", "status")
        self.assertIn("What has been tried, by area", first)
        self.assertNotIn("## Roles", first)                                    # roles are for the lead
        self.assertIn("## Roles", self.arpp("lead", "status"))
        self.experiment("alice", "A", "area-a", "a.txt")
        self.arpp("alice", "idea", "try c.txt too", "--area", "area-c")
        self.arpp("alice", "post", "--to", "bob", "A works on fa")
        again = self.arpp("bob", "status")
        self.assertIn("# Since your last status", again)
        self.assertNotIn("What has been tried", again)
        self.assertIn("alice started A in area-a: edit a.txt", again)
        self.assertIn("A (alice) checked: promising +50.00%", again)
        self.assertIn("new idea #1 (area-c, alice): try c.txt too", again)
        self.assertIn("A works on fa", again)                                  # unread messages too
        self.assertIn("nothing new from others", self.arpp("bob", "status"))
        self.assertIn("What has been tried, by area", self.arpp("bob", "status", "--full"))
        # a session-start hook shows the overview and counts as a look
        p = subprocess.run([sys.executable, "arpp.py", "hook", "session-start"], cwd=self.dir, input="{}",
                           capture_output=True, text=True, env={**os.environ, "ARPP_AGENT": "bob"})
        self.assertIn("What has been tried, by area", p.stdout)
        self.assertIn("**area-a**: 1 tried", p.stdout)
        self.assertIn("#1 area-c", p.stdout)
        self.assertIn("nothing new from others", self.arpp("bob", "status"))

    def test_next_for_researchers_and_analysts(self):
        self.assertIn("plan a new experiment on v0", self.arpp("alice", "next"))
        self.arpp("ana", "join", "--role", "analyst")
        out = self.arpp("ana", "next")
        self.assertIn("find out why v0 fails where it is weakest", out)
        self.assertIn("arpp idea", out)

    def test_accept_merges_and_rescores_stale_results(self):
        self.experiment("alice", "A", "area-a", "a.txt")
        self.experiment("bob", "B", "area-b", "b.txt")
        self.experiment("alice", "C", "area-c", "a.txt", new="line2 GOOD GOOD\n")   # good, but conflicts with A
        self.arpp("lead", "accept", "A")
        out = self.arpp("lead", "accept", "B")                       # measured on v0; merged onto v1 and re-scored
        self.assertIn("merged it onto v1 cleanly as r2", out)
        self.assertIn("ACCEPTED B as v2", out)
        self.assertIn("conflicts with v2", self.arpp("lead", "accept", "C", ok=False))

    def test_history_is_kept_as_git_commits(self):
        self.experiment("alice", "A", "area-a", "a.txt")
        self.arpp("lead", "accept", "A")
        self.arpp("lead", "rollback", "A broke something")
        git = lambda *a: subprocess.run(["git", "--git-dir", str(self.dir / ".arpp/history.git"), *a],
                                        capture_output=True, text=True, check=True).stdout
        log = git("log", "--format=%an %s", "main")
        self.assertIn("lead rollback to v0: A broke something", log)
        self.assertIn("lead v1: accept A by alice: edit a.txt", log)
        self.assertIn("lead v0: initial target/", log)
        self.assertIn("alice A r1: edit a.txt", git("log", "--format=%an %s", "refs/candidates/A-r1"))
        self.assertIn("line2 GOOD", git("show", "v1:a.txt"))
        self.assertNotIn("GOOD", git("show", "main:a.txt"))                    # rolled back
        self.assertEqual(git("diff", "--stat", "v1", "refs/candidates/A-r1"), "")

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
        self.experiment("bob", "D", "area-d", "a.txt", new="line2 GOOD GOOD\n")   # same line as A
        out = self.arpp("alice", "combine", "AD", "A", "D")
        self.assertIn("D: CONFLICTS in a.txt", out)
        self.assertIn("resolve the <<<<<<< conflict markers", out)
        merged = (self.dir / "work/alice/a.txt").read_text()
        self.assertIn("<<<<<<< workspace", merged)
        self.assertIn(">>>>>>> D", merged)
        self.assertFalse(list((self.dir / "work/alice").glob("*.rej")) + list((self.dir / "work/alice").glob("*.orig")))
        self.assertIn("conflict markers", self.arpp("alice", "eval", "AD", ok=False))   # refused until resolved
        (self.dir / "work/alice/a.txt").write_text(merged.replace("<<<<<<< workspace\n", "").split("=======")[0]
                                                   + merged.split(">>>>>>> D\n")[1])
        self.assertIn("verdict:", self.arpp("alice", "eval", "AD"))

    def test_overlapping_changes_are_flagged(self):
        self.experiment("alice", "A", "area-a", "a.txt")
        self.experiment("bob", "E", "area-e", "a.txt", old="line10\n", new="line10 GOOD\n")  # same file, far away
        out = self.arpp("alice", "combine", "AE", "A", "E")
        self.assertIn("E: merged cleanly", out)
        self.assertIn("A and E both change (file) in a.txt", out)
        # in Python files the warning names the function both parents changed
        self.experiment("alice", "F1", "area-f", "m.py", old="x = 1", new="x = 10")
        self.experiment("bob", "F2", "area-f2", "m.py", old="t = 7", new="t = 70")
        self.experiment("bob", "G", "area-g", "m.py", old="return 2", new="return 3")
        out = self.arpp("alice", "combine", "F12", "F1", "F2")
        self.assertIn("F1 and F2 both change f() in m.py", out)
        self.assertNotIn("both change", self.arpp("alice", "combine", "F1G", "F1", "G"))

    def test_smoke_check_catches_changes_that_break_each_other(self):
        self.experiment("alice", "P1", "area-a", "a.txt", new="line2 GOOD PART1\n")
        self.experiment("bob", "P2", "area-b", "b.txt", new="line2 GOOD PART2\n")
        out = self.arpp("alice", "combine", "P12", "P1", "P2")
        self.assertIn("smoke check on fa failed", out)
        self.assertIn("✓ smoke check", self.arpp("alice", "combine", "P1only", "P1"))

    def test_combination_must_not_lose_a_fixture_against_a_parent(self):
        self.experiment("alice", "A", "area-a", "a.txt")
        # B is great on fb but adds a BAD marker to a.txt, far from A's edit
        self.experiment("bob", "B", "area-b", "b.txt", new="line2 GOOD GOOD GOOD\n")
        self.assertIn("merged B's change", self.arpp("bob", "prereg", "Bbad", "--area", "area-b", "--from", "B",
                                                       "--hypothesis", "h", "--criteria", "c", "--tags", "t"))
        path = self.dir / "work/bob/a.txt"
        path.write_text(path.read_text().replace("line10\n", "line10 BAD\n"))
        self.assertIn("verdict: mixed", self.arpp("bob", "eval", "Bbad"))
        self.arpp("alice", "combine", "ABbad", "A", "Bbad")
        out = self.arpp("alice", "eval", "ABbad")
        self.assertIn("worst fixture vs parents: fa -50.00% vs A", out)
        self.assertIn("verdict: mixed", out)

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
        self.assertIn("re-check B on v1", self.arpp("lead", "status"))       # suggested; accept would also do it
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
        self.assertIn("auto re-check B-on-v1", self.arpp("bob", "status"))
        self.assertTrue((self.dir / "work/.auto/B-on-v1").is_dir())
        self.assertIn("ACCEPTED B-on-v1 as v2", self.arpp("lead", "accept", "B-on-v1"))
        self.assertIn("Superseded by:** B-on-v1", self.arpp("lead", "show", "B"))

    def test_stale_result_is_suggested_for_a_recheck(self):
        # With auto_combine on, accept already re-checks stale results, so nothing is left to suggest.
        self.experiment("alice", "A", "area-a", "a.txt")
        self.experiment("bob", "B", "area-b", "b.txt")
        self.arpp("lead", "accept", "A")
        self.assertNotIn("re-check B", self.arpp("lead", "status"))

    # the other inherited tests also run with auto_combine on
