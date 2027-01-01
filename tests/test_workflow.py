"""End-to-end test of the multi-agent workflow on the example task.

Run: python3 tests/run.py (all modules in parallel) or python3 -m unittest discover tests
"""
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import json
import re
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

os.environ.setdefault("ARPP_HOME", tempfile.mkdtemp(prefix="arpp-home-"))   # never the real ~/.arpp

REPO = Path(__file__).resolve().parent.parent
EXAMPLE = REPO / "examples" / "tsp"
FAST_CONFIG = EXAMPLE.joinpath("arpp.toml").read_text().replace(
    'dev = ["uniform-200-1", "uniform-500-2", "clustered-300-3", "clustered-600-4", "grid-400-5", "ring-300-6"]',
    'dev = ["uniform-120-1", "clustered-150-2"]').replace(
    'holdout = ["uniform-800-7", "clustered-800-8", "grid-625-9", "ring-500-10"]',
    'holdout = ["uniform-160-3"]').replace("seeds = [0, 1]", "seeds = [0]").replace(
    'embed = "uv run --quiet {arpp}/core/embed.py --model BAAI/bge-base-en-v1.5"', 'embed = "python3 fake_embed.py"')
assert 'embed = "python3 fake_embed.py"' in FAST_CONFIG, "the example's [search] embed changed: update FAST_CONFIG"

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
        for path in (REPO / "arpp.py", EXAMPLE / "evaluate.py", REPO / "tests" / "fake_embed.py"):
            shutil.copy(path, self.dir)
        shutil.copytree(EXAMPLE / "target", self.dir / "target")
        shutil.copytree(REPO / "arpp", self.dir / "arpp", ignore=shutil.ignore_patterns("__pycache__"))
        (self.dir / "arpp.toml").write_text(FAST_CONFIG)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def arpp(self, agent, *args, ok=True):
        p = subprocess.run([sys.executable, "arpp.py", "--as", agent, *args], cwd=self.dir,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode == 0, ok, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def test_status_never_scores(self):
        """After the evaluator changes, status must not re-score the accepted version while it holds
        the ledger lock (that blocked every agent), and simultaneous scorers share one run."""
        self.arpp("lead", "init")
        for a in ("alice", "bob"):
            self.arpp(a, "join")
        ev = self.dir / "evaluate.py"
        ev.write_text(ev.read_text().replace("def main():\n", "def main():\n    open('runs.txt', 'a').write('x')\n", 1))
        self.assertIn("not scored with the current evaluator", self.arpp("alice", "status"))
        self.assertFalse((self.dir / "runs.txt").exists())
        with ThreadPoolExecutor(2) as pool:
            outs = list(pool.map(lambda a: self.arpp(a, "next", "--wait", "0"), ("alice", "bob")))
        self.assertTrue(all("weakest dev fixtures" in o for o in outs), outs)
        self.assertEqual((self.dir / "runs.txt").read_text(), "x")          # one seed, scored once
        self.assertIn("dev mean", self.arpp("alice", "status", "--full"))

    def test_full_cycle(self):
        self.arpp("lead", "init")
        self.arpp("alice", "join")
        self.arpp("bob", "join")

        # Results require a plan first, with tags; the plan claims its area until it is handed off.
        self.assertIn("run `arpp prereg` first", self.arpp("alice", "eval", "alice-2opt", ok=False))
        self.assertIn("--tags", self.arpp("alice", "prereg", "alice-2opt", "--area", "local-search",
                                          "--hypothesis", "h", "--criteria", "c", ok=False))
        self.arpp("alice", "prereg", "alice-2opt", "--area", "local-search", "--tags", "2-opt",
                  "--hypothesis", "2-opt removes crossings", "--criteria", "mean improves")
        self.assertIn("claimed by alice", self.arpp("bob", "prereg", "bob-x", "--area", "local-search",
                                                    "--hypothesis", "h", "--criteria", "c", "--tags", "t", ok=False))
        self.assertIn("rewrote the plan", self.arpp("alice", "prereg", "alice-2opt", "--area", "local-search",
                                                     "--tags", "2-opt", "--hypothesis", "2-opt removes crossing edges",
                                                     "--criteria", "mean improves"))   # allowed until it has results

        with open(self.dir / "work/alice/solve.py", "a") as f:
            f.write(TWO_OPT)
        self.assertIn("verdict: promising", self.arpp("alice", "eval", "alice-2opt"))

        # A broken candidate is invalid, and failures are recorded.
        self.prereg("bob", "bob-broken", "construction")
        (self.dir / "work/bob/solve.py").write_text("def solve(points, seed, time_limit):\n    return [0]\n")
        self.assertIn("verdict: invalid", self.arpp("bob", "eval", "bob-broken"))
        self.arpp("bob", "reject", "bob-broken", "returns an incomplete tour", "--lesson", "always return every city")

        # Only the lease holder accepts; acceptance runs the holdout. A handoff frees the area.
        self.arpp("alice", "handoff", "alice-2opt", "--to", "lead", "ready")
        self.prereg("bob", "bob-y", "local-search")
        self.arpp("alice", "accept", "alice-2opt", ok=False)
        self.assertIn("HANDOFF", self.arpp("lead", "status"))
        self.assertIn("ACCEPTED alice-2opt as v1", self.arpp("lead", "accept", "alice-2opt"))

        # The next command anyone runs tells them, without having to check
        note = self.arpp("bob", "show")
        self.assertIn("── arpp: 1 unread (1 decision)", note)
        self.assertNotIn("bob-y is based on v0", note)        # it merges cleanly onto v1: nothing for bob to do
        self.assertNotIn("── arpp", self.arpp("bob", "show", "alice-2opt", "--json"))   # machine-readable output stays clean

        # status shows unread items and marks them read.
        self.assertIn("ACCEPTED alice-2opt", self.arpp("bob", "status"))
        self.assertNotIn("unread", self.arpp("bob", "show"))

        # A new experiment starts from the accepted version; unevaluated work is kept aside.
        (self.dir / "work/bob/notes.txt").write_text("half-done idea")
        self.assertIn("never evaluated; they are kept at", self.prereg("bob", "bob-z", "construction"))
        self.assertIn("_nn = solve", (self.dir / "work/bob/solve.py").read_text())
        self.assertFalse((self.dir / "work/bob/notes.txt").exists())

        # Snapshots are immutable, and rollback restores the previous version.
        self.assertFalse(any(p.stat().st_mode & 0o222 for p in (self.dir / ".arpp/versions/v1").rglob("*") if p.is_file()))
        self.arpp("lead", "rollback", "test")
        self.assertIn("accepted: v0", self.arpp("lead", "show"))

    def prereg(self, agent, exp, area):
        return self.arpp(agent, "prereg", exp, "--area", area, "--hypothesis", "h", "--criteria", "c", "--tags", "t")

    def test_roles_are_enforced(self):
        self.arpp("lead", "init")
        self.arpp("alice", "join")
        self.arpp("rita", "join")
        # Roster pins roles; lead cannot be self-selected; unlisted agents get the default role.
        self.assertIn("roster", self.arpp("alice", "join", "--role", "reviewer", "--reset", ok=False) +
                      self.arpp("bob", "join", "--role", "reviewer", ok=False))
        self.assertIn("cannot be self-selected", self.arpp("eve", "join", "--role", "lead", ok=False))
        self.arpp("eve", "join", "--role", "analyst")
        self.assertIn("may not", self.arpp("eve", "prereg", "eve-x", "--area", "a", "--hypothesis", "h",
                                           "--criteria", "c", "--tags", "t", ok=False))
        self.assertIn("may not", self.arpp("rita", "eval", "x", ok=False))
        self.assertIn("may not", self.arpp("alice", "review", "nothing", "approve", "ok", ok=False) +
                      self.arpp("eve", "review", "nothing", "approve", "ok", ok=False))
        self.assertIn("lease", self.arpp("alice", "rollback", "no", ok=False))
        # The lead can reassign roles and hand over the lease.
        self.arpp("lead", "assign", "eve", "researcher")
        self.prereg("eve", "eve-x", "a")
        self.assertIn("alice is now 'lead'", self.arpp("lead", "lease", "give", "alice"))  # swaps roles
        status = self.arpp("alice", "status", "--full")                              # the lead sees the roles
        self.assertIn("- alice (lead)", status)
        self.assertIn("- lead (researcher)", status)
        self.assertIn("- researcher (", status.split("## Roles")[1])                 # roles are on the status page
        self.assertIn("lease holder: alice", self.arpp("lead", "lease"))

    def test_subagents_and_review_gate(self):
        (self.dir / "arpp.toml").write_text(FAST_CONFIG.replace("required = false", "required = true"))
        self.arpp("lead", "init")
        self.arpp("alice", "join")
        self.arpp("rita", "join")
        out = self.arpp("alice", "spawn", "scout1", "--task", "try 2-opt", "--evals", "1")
        self.assertIn("--as alice/scout1", out)
        self.assertTrue((self.dir / "work/alice--scout1").is_dir())

        # Sub-agent permissions are a subset of the parent's; no nested spawning.
        self.assertIn("cannot spawn", self.arpp("alice/scout1", "spawn", "x", ok=False))
        self.prereg("alice/scout1", "scout-2opt", "local-search")
        with open(self.dir / "work/alice--scout1/solve.py", "a") as f:
            f.write(TWO_OPT)
        self.assertIn("handoff scout-2opt --to alice", self.arpp("alice/scout1", "eval", "scout-2opt"))
        # Its own eval cap (1/hour) is enforced.
        self.prereg("alice/scout1", "scout-2", "other")
        self.assertIn("used its 1 evals", self.arpp("alice/scout1", "eval", "scout-2", ok=False))

        # Sub-agents hand off only to their parent; the lead needs the parent's forward.
        self.assertIn("handed scout-2opt to alice",                    # `lead` means its parent for a sub-agent
                      self.arpp("alice/scout1", "handoff", "scout-2opt", "--to", "lead", "works"))
        self.arpp("alice/scout1", "handoff", "scout-2opt", "--to", "bob", "x", ok=False)
        self.assertIn("parent alice must review", self.arpp("lead", "accept", "scout-2opt", ok=False))
        self.arpp("alice", "handoff", "scout-2opt", "--to", "lead", "reviewed, forwarding")

        # Review gate: family cannot review; changes block; approval unblocks.
        self.assertIn("review required", self.arpp("lead", "accept", "scout-2opt", ok=False))
        self.assertIn("may not", self.arpp("alice", "review", "scout-2opt", "approve", "mine", ok=False))
        self.arpp("rita", "review", "scout-2opt", "changes", "explain the time margin")
        self.assertIn("changes requested", self.arpp("lead", "accept", "scout-2opt", ok=False))
        self.assertIn("REVIEW", self.arpp("alice/scout1", "status"))
        self.arpp("rita", "review", "scout-2opt", "approve", "margin is fine")
        self.assertIn("ACCEPTED scout-2opt as v1", self.arpp("lead", "accept", "scout-2opt"))

        # Parent retires the sub-agent; it can no longer act.
        self.arpp("alice", "retire", "alice/scout1")
        self.assertIn("retired", self.arpp("alice/scout1", "eval", "scout-2", ok=False))

    def test_launch_is_runtime_agnostic(self):
        self.arpp("lead", "init")
        out = self.arpp("lead", "launch", "--print")
        self.assertRegex(out, r"ARPP_AGENT=bob ARPP_TOKEN=\S+ && codex")
        self.assertRegex(out, r"ARPP_AGENT=rita ARPP_TOKEN=\S+ && claude")
        self.assertIn("You are agent rita", out)
        self.assertIn("bob (researcher)", self.arpp("lead", "status"))                # launch joined the roster
        out = self.arpp("lead", "launch", "--print", "--loop", "--only", "rita")
        self.assertIn("while :; do idle=; start=$(date +%s); claude", out)   # a fresh session after each one ends
        self.assertIn("export ARPP_ROOT=", out)                        # the agent finds the project from anywhere
        self.assertIn("the runtime may be failing", out)               # quick failures back off
        cmd = out.split("\n# rita\n")[1].strip()
        self.assertEqual(subprocess.run(["bash", "-n", "-c", cmd], capture_output=True).returncode, 0)
        self.assertIn("python3 arpp.py --as rita wait", out)          # ...unless the last one was idle
        self.assertIn("run `arpp next` again (it waits when there is nothing)", out)   # claude stays open
        self.assertNotIn("ARPP_LOOP=1", out)
        self.assertIn("Run `arpp next` and do what it says", out)
        self.assertNotIn("Keep going until the human stops you", out)

    def test_identity_tokens_and_gates(self):
        self.arpp("lead", "init")
        out = self.arpp("lead", "launch", "--print")
        token = dict(re.findall(r"ARPP_AGENT=(\w+) ARPP_TOKEN=(\S+) &&", out))
        self.assertEqual(set(token), {"lead", "alice", "bob", "rita"})
        self.assertNotIn(token["bob"], (self.dir / ".arpp/tokens.json").read_text())       # only hashes are stored

        def as_agent(tok, name, *args, ok=True):
            env = {**os.environ, "ARPP_TOKEN": tok} if tok else {k: v for k, v in os.environ.items() if k != "ARPP_TOKEN"}
            p = subprocess.run([sys.executable, "arpp.py", "--as", name, *args], cwd=self.dir, env=env,
                               capture_output=True, text=True, stdin=subprocess.DEVNULL)
            self.assertEqual(p.returncode == 0, ok, p.stdout + p.stderr)
            return p.stdout + p.stderr

        as_agent(token["bob"], "bob", "post", "hi")
        self.assertIn("as a note", as_agent(token["bob"], "bob", "post", "zebra finding"))      # in the ledger, sent to nobody
        self.assertNotIn("zebra", self.arpp("alice", "status"))
        self.assertIn("zebra", self.arpp("alice", "search", "zebra"))
        self.assertIn("you are bob; you can't act as lead", as_agent(token["bob"], "lead", "post", "x", ok=False))
        self.assertIn("only that session can act as bob", as_agent(None, "bob", "post", "x", ok=False))
        self.assertIn("not valid", as_agent("forged", "bob", "post", "x", ok=False))
        self.assertIn("for the human", as_agent(token["bob"], "bob", "launch", "--print", ok=False))
        self.assertIn("for the human", as_agent(token["lead"], "lead", "hooks", "uninstall", ok=False))
        # a parent's token covers its sub-agents (runtime-native helpers act through it)
        as_agent(token["bob"], "bob", "spawn", "s1")
        as_agent(token["bob"], "bob/s1", "post", "from the helper")
        # relaunching replaces the tokens; the old ones stop working
        self.arpp("lead", "launch", "--print", "--only", "bob")
        self.assertIn("not valid", as_agent(token["bob"], "bob", "post", "x", ok=False))

        # help lists what the caller's role may run
        reviewer = as_agent(token["rita"], "rita", "help")
        self.assertIn("review", reviewer)
        for cmd in ("prereg", "accept", "launch", "init"):
            self.assertNotRegex(reviewer, rf"\n    {cmd} ")
        self.assertRegex(as_agent(token["lead"], "lead", "help"), r"\n    accept ")
        env = {k: v for k, v in os.environ.items() if k not in ("ARPP_AGENT", "ARPP_TOKEN")}
        human = subprocess.run([sys.executable, "arpp.py", "help"], cwd=self.dir, env=env, capture_output=True, text=True)
        self.assertRegex(human.stdout, r"\n    launch ")                                    # humans see everything

    def test_ideas_are_shared_and_taken_up(self):
        (self.dir / "arpp.toml").write_text(FAST_CONFIG.replace("max_open_ideas = 5", "max_open_ideas = 2"))
        self.arpp("lead", "init")
        self.arpp("alice", "join")
        self.arpp("bob", "join")
        self.assertIn("idea #1 recorded", self.arpp("alice", "idea", "stack or-opt with 2-opt", "--area", "local-search",
                                                    "--why", "both are local moves, never tried together"))
        self.arpp("alice", "idea", "use a kd-tree for neighbour search", "--area", "speed")
        self.assertIn("already have 2 open ideas", self.arpp("alice", "idea", "x", "--area", "y", ok=False))

        # others see them: status, the area overview, the area page (even with no experiments yet), search
        status = self.arpp("bob", "status")
        self.assertIn("#1 local-search (alice", status)
        self.assertRegex(status, r"\*\*speed\*\*: 1 open idea")
        self.assertIn("never tried together", self.arpp("bob", "show", "local-search"))
        self.assertIn("idea #2", self.arpp("bob", "search", "kd tree neighbour lookup"))

        # prereg points at a matching idea; taking it up tells the author
        out = self.arpp("bob", "prereg", "bob-oropt", "--area", "local-search", "--tags", "or-opt", "--criteria", "c",
                        "--hypothesis", "or-opt moves after 2-opt shorten tours further")
        self.assertIn("open idea #1 by alice looks related", out)
        self.arpp("bob", "prereg", "bob-oropt", "--area", "local-search", "--tags", "or-opt", "--criteria", "c",
                  "--hypothesis", "or-opt moves after 2-opt shorten tours further", "--idea", "1")
        self.assertIn("took up your idea #1 with bob-oropt", self.arpp("alice", "status"))
        self.assertIn("not open", self.arpp("lead", "prereg", "lead-x", "--area", "z", "--tags", "t", "--hypothesis",
                                            "h", "--criteria", "c", "--idea", "1", ok=False))
        self.arpp("bob", "reject", "bob-oropt", "no gain", "--lesson", "or-opt adds nothing after 2-opt here")
        self.assertIn("→ bob-oropt: rejected", self.arpp("bob", "show", "local-search"))

        # only the author (or the lead) drops an idea
        self.assertIn("is alice's", self.arpp("bob", "idea", "--drop", "2", ok=False))
        self.arpp("alice", "idea", "--drop", "2")
        self.assertNotIn("#2 speed", self.arpp("bob", "status"))
        self.arpp("alice", "idea", "a third idea now fits", "--area", "speed")                   # the slot is free

    def test_claims_follow_experiments(self):
        self.arpp("lead", "init")
        self.arpp("alice", "join")
        self.arpp("bob", "join")
        self.prereg("alice", "alice-x", "local-search")
        self.assertIn("claimed by alice", self.arpp("bob", "prereg", "bob-x", "--area", "local-search", "--hypothesis", "h",
                                "--criteria", "c", "--tags", "t", ok=False))
        self.assertRegex(self.arpp("lead", "status"), r"\*\*local-search\*\*: 1 tried · alice working on alice-x")
        self.arpp("alice", "reject", "alice-x", "dead end", "--lesson", "l")                     # closing frees it
        self.prereg("bob", "bob-x", "local-search")
        # a claim lapses after [workflow] claim_ttl_minutes without activity
        (self.dir / "arpp.toml").write_text(FAST_CONFIG.replace("claim_ttl_minutes = 120", "claim_ttl_minutes = 0"))
        time.sleep(1.1)                                                                         # timestamps are to the second
        self.prereg("alice", "alice-y", "local-search")

    def test_a_short_session_that_used_the_ledger_is_no_failure(self):
        self.arpp("lead", "init")
        self.arpp("alice", "join")
        now = int(time.time())
        self.arpp("alice", "worked", "--since", str(now + 60), ok=False)            # nothing since: its runtime failed
        self.arpp("alice", "post", "nothing to do")
        self.arpp("alice", "worked", "--since", str(now))
        self.arpp("bob", "join")
        later = int(time.time()) + 1
        time.sleep(1.1)
        self.arpp("bob", "worked", "--since", str(later), ok=False)
        self.arpp("bob", "next")                                                    # only asked, wrote nothing
        self.arpp("bob", "worked", "--since", str(later))

    def test_an_agent_without_work_rests_longer(self):
        cfg = (self.dir / "arpp.toml").read_text()
        self.assertIn("[workflow]", cfg)
        (self.dir / "arpp.toml").write_text(cfg.replace("[workflow]", "[workflow]\nexperiments = false", 1))
        self.arpp("lead", "init")
        self.arpp("alice", "join")
        for flags, rest in (((), "(up to 120 s)"), (("--idle",), "(up to 900 s)")):
            waiting = subprocess.Popen([sys.executable, "arpp.py", "--as", "alice", "wait", *flags], cwd=self.dir,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            try:
                self.assertIn(rest, waiting.stdout.readline())
            finally:
                waiting.kill()
                waiting.communicate()

    def test_wait_between_loop_sessions(self):
        self.arpp("lead", "init")
        self.arpp("alice", "join")
        self.assertIn("changed nothing", self.arpp("alice", "wait", "--max", "1", "--poll", "0.1"))  # joining isn't progress
        self.prereg("alice", "alice-x", "local-search")                            # progress: no waiting
        t = time.time()
        self.assertEqual(self.arpp("alice", "wait", "--max", "30", "--poll", "0.1"), "")
        self.assertLess(time.time() - t, 10)
        t = time.time()                                                            # idle: waits out --max
        self.assertIn("changed nothing", self.arpp("alice", "wait", "--max", "1", "--poll", "0.1"))
        self.assertGreaterEqual(time.time() - t, 1)
        self.arpp("bob", "post", "--to", "alice", "look at ring fixtures")         # old unread: still waits
        t = time.time()
        self.arpp("alice", "wait", "--max", "1", "--poll", "0.1")
        self.assertGreaterEqual(time.time() - t, 1)
        waiting = subprocess.Popen([sys.executable, "arpp.py", "--as", "alice", "wait", "--max", "60", "--poll", "0.1"],
                                   cwd=self.dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        time.sleep(1.5)                                                            # a new message ends the wait
        self.arpp("bob", "post", "--to", "alice", "ring fixtures regress")
        waiting.wait(timeout=20)
        self.assertFalse(list((self.dir / ".arpp").glob("idle-*")))                 # the idle mark goes with the wait

    def test_idle_mark_and_a_researcher_rests_briefly(self):
        self.arpp("lead", "init")
        self.arpp("alice", "join")
        waiting = subprocess.Popen([sys.executable, "arpp.py", "--as", "alice", "wait", "--max", "3600"], cwd=self.dir,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            self.assertIn("(up to 120 s)", waiting.stdout.readline())      # it can always look for the next idea
            mark = self.dir / ".arpp" / "idle-alice"
            for _ in range(50):
                if mark.exists():
                    break
                time.sleep(0.1)
            self.assertEqual(json.loads(mark.read_text())["pid"], waiting.pid)
        finally:
            waiting.kill()
            waiting.communicate()
        self.assertIn("list the commands you may run", self.arpp("alice", "help"))
        self.assertIn("one of: combine,", self.arpp("alice", "help"))
        self.assertIn("three-way merge", self.arpp("alice", "help", "combine"))
        self.assertIn("topics: combine,", self.arpp("alice", "help", "nope", ok=False))
        self.assertIn("--hypothesis", self.arpp("alice", "help", "prereg"))

    def test_eval_prints_only_the_biggest_changes(self):
        (self.dir / "arpp.toml").write_text(FAST_CONFIG.replace("eval_rows = 8", "eval_rows = 1"))
        self.arpp("lead", "init")
        self.arpp("alice", "join")
        self.prereg("alice", "alice-2opt", "local-search")
        with open(self.dir / "work/alice/solve.py", "a") as f:
            f.write(TWO_OPT)
        fixtures = tomllib.loads(FAST_CONFIG)["fixtures"]["dev"]
        shown = lambda out: sum(1 for f in fixtures if f"  {f} " in out)
        out = self.arpp("alice", "eval", "alice-2opt")
        self.assertEqual(shown(out), 1)
        self.assertIn(f"({len(fixtures) - 1} fixture", out)
        self.assertIn("with smaller changes not shown: `arpp show alice-2opt`)", out)
        self.assertIn("MEAN", out)
        self.assertEqual(sum(1 for f in fixtures if f"| {f} |" in self.arpp("alice", "show", "alice-2opt")),
                         len(fixtures))
        self.assertEqual(shown(self.arpp("alice", "eval", "alice-2opt", "--full")), len(fixtures))

    def test_finding_things(self):
        self.arpp("lead", "init")
        self.arpp("alice", "join")
        self.arpp("bob", "join")
        self.arpp("alice", "prereg", "alice-2opt", "--area", "local-search", "--tags", "tour-improvement",
                  "--hypothesis", "2-opt removes crossing edges from nearest neighbour tours",
                  "--change", "add a 2-opt pass after construction", "--criteria", "mean improves")
        with open(self.dir / "work/alice/solve.py", "a") as f:
            f.write(TWO_OPT)
        self.arpp("alice", "eval", "alice-2opt")
        self.arpp("bob", "prereg", "bob-greedy", "--area", "construction", "--hypothesis", "greedy edge matching",
                  "--criteria", "c", "--tags", "greedy-edge")
        self.arpp("bob", "reject", "bob-greedy", "never finished", "--lesson", "greedy edge is O(n^2 log n), too slow")
        self.arpp("bob", "post", "clustered fixtures are where nearest neighbour fails worst")

        # prereg warns about similar earlier work and near-duplicate area names
        out = self.arpp("bob", "prereg", "bob-2opt", "--area", "localsearch",
                        "--hypothesis", "use 2-opt to remove crossing edges", "--change", "2-opt pass", "--criteria", "c",
                        "--tags", "2-opt")
        self.assertIn("closest earlier work", out)
        self.assertIn("very similar", out)
        self.assertIn("alice-2opt", out)
        self.assertIn("looks like existing local-search", out)

        # naming: areas are normalised, ids are checked, run-together words are split before storing
        out = self.arpp("bob", "prereg", "bob-glued", "--area", "Route Repair", "--criteria", "c", "--tags", "t",
                        "--hypothesis", "fullriskDijkstra led84ownfuel and better routes, see `fooBar()`")
        self.assertIn("tidied run-together words", out)
        show = self.arpp("bob", "show", "bob-glued")
        self.assertIn("full risk Dijkstra led 84 own fuel and better routes, see `fooBar()`", show)  # code left alone
        self.assertIn("fullriskDijkstra", self.arpp("bob", "show", "bob-glued", "--json"))   # original kept as raw
        self.assertIn("route-repair", self.arpp("bob", "show"))
        self.assertIn("experiment ids are", self.arpp("bob", "prereg", "bad id", "--area", "x", "--hypothesis", "h",
                                                       "--criteria", "c", "--tags", "t", ok=False))
        # every write command tidies, not only prereg
        self.assertIn("tidied", self.arpp("bob", "post", "routeDijkstrafailsonclusters"))
        self.prereg("bob", "bob-clean2", "x")
        self.assertIn("tidied", self.arpp("bob", "reject", "bob-clean2", "worse", "--lesson", "greedyEdge slow above500cities"))
        self.assertIn("greedy Edge slow above 500 cities", self.arpp("bob", "show", "bob-clean2"))
        # a plan can be rewritten by pre-registering it again, until it has results, and only by its author
        out = self.arpp("bob", "prereg", "bob-glued", "--area", "route-repair", "--criteria", "c", "--tags", "t",
                        "--hypothesis", "full risk Dijkstra led to 84 own fuel and better routes")
        self.assertIn("rewrote the plan", out)
        self.assertIn("full risk Dijkstra led to 84", self.arpp("bob", "show", "bob-glued"))
        self.assertIn("exists", self.arpp("alice", "prereg", "bob-glued", "--area", "x", "--hypothesis", "h", "--criteria", "c",
                                "--tags", "t", ok=False))                                # not alice's
        self.assertNotIn("tidied", self.arpp("bob", "prereg", "bob-clean", "--area", "x", "--tags", "t",
                                              "--hypothesis", "try 2-opt on 800 cities with v3", "--criteria", "c"))

        # search ranks experiments, lessons and messages, with filters
        self.assertIn("bob-greedy", self.arpp("alice", "search", "too slow"))
        self.assertIn("msg", self.arpp("alice", "search", "clustered nearest neighbour"))
        out = self.arpp("alice", "search", "--status", "rejected")
        self.assertIn("bob-greedy", out)
        self.assertNotIn("alice-2opt", out)
        self.assertIn("alice-2opt", self.arpp("alice", "search", "--tag", "tour-improvement"))
        self.assertIn("alice-2opt", self.arpp("alice", "search", "--fixture", "uniform-120-1"))

        # plans are fixed once results exist
        self.assertIn("has results", self.arpp("alice", "prereg", "alice-2opt", "--area", "local-search", "--tags", "t",
                                               "--hypothesis", "h", "--criteria", "any gain", ok=False))

        # show: an area, a fixture, an experiment (and its diff), or everything
        self.assertIn("greedy edge is O(n^2 log n)", self.arpp("alice", "show", "construction"))
        self.assertIn("Did you mean", self.arpp("alice", "show", "constructoin", ok=False))
        self.assertIn("alice-2opt", self.arpp("alice", "show", "uniform-120-1"))
        self.assertIn("construction", self.arpp("alice", "show"))
        self.assertIn("## Evaluations", self.arpp("alice", "show", "alice-2opt"))
        self.assertIn("+", self.arpp("alice", "show", "alice-2opt", "--diff"))

        # generated views exist and stay current
        views = self.dir / ".arpp/views"
        self.assertIn("bob-2opt", (views / "INDEX.md").read_text())
        self.assertTrue((views / "areas/construction.md").exists())
        self.assertIn("v0", (views / "fixtures/uniform-120-1.md").read_text())

    def test_concurrent_agents_keep_the_ledger_consistent(self):
        self.arpp("lead", "init")
        agents = [f"r{i}" for i in range(8)]
        for a in agents:
            self.arpp(a, "join")

        def run(*args):
            return subprocess.run([sys.executable, "arpp.py", "--as", *args], cwd=self.dir,
                                  capture_output=True, text=True).returncode

        with ThreadPoolExecutor(8) as ex:
            claims = list(ex.map(lambda a: run(a, "prereg", f"{a}-hot", "--area", "hot", "--hypothesis", "h",
                                               "--criteria", "c", "--tags", "t"), agents))
            same_id = list(ex.map(lambda a: run(a, "prereg", "dup", "--area", a, "--hypothesis", "h",
                                                "--criteria", "c", "--tags", "t"), agents))
            posts = list(ex.map(lambda i: run(agents[i % 8], "post", f"m{i}"), range(40)))
        self.assertEqual(claims.count(0), 1)   # exactly one agent wins a contested area
        self.assertEqual(same_id.count(0), 1)  # experiment ids stay unique
        self.assertEqual(posts.count(0), 40)
        lines = (self.dir / ".arpp/ledger.jsonl").read_text().splitlines()
        self.assertEqual(sum(json.loads(l)["kind"] == "msg" for l in lines), 40)

    def test_survives_killed_processes(self):
        self.arpp("lead", "init")
        self.arpp("alice", "join")
        # A writer killed mid-line must not brick the ledger, and the next write must not glue onto it.
        with open(self.dir / ".arpp/ledger.jsonl", "a") as f:
            f.write('{"ts": "2026-01-01T00:00:00+00:00", "kind": "msg", "ag')
        self.assertIn("skipping damaged ledger line", self.arpp("alice", "post", "after the crash"))
        self.assertIn("after the crash", self.arpp("lead", "status"))
        # An eval killed after it started (snapshot taken, no result) must not block a retry.
        self.prereg("alice", "x", "a")
        self.arpp("alice", "eval", "x")
        with open(self.dir / ".arpp/ledger.jsonl", "a") as f:
            f.write(json.dumps({"ts": "2026-01-01T00:00:01+00:00", "kind": "eval_start", "agent": "alice",
                                "exp": "x", "rev": 2}) + "\n")
        (self.dir / ".arpp/candidates/x-r2").mkdir()
        self.assertIn("x r3", self.arpp("alice", "eval", "x"))
        # An accept killed while snapshotting the new version must not block the next accept.
        self.prereg("alice", "y", "b")
        with open(self.dir / "work/alice/solve.py", "a") as f:
            f.write(TWO_OPT)
        self.arpp("alice", "eval", "y")
        (self.dir / ".arpp/versions/v1").mkdir()
        (self.dir / ".arpp/versions/v1/partial.py").write_text("half")
        self.assertIn("ACCEPTED y as v1", self.arpp("lead", "accept", "y"))
        self.assertFalse((self.dir / ".arpp/versions/v1/partial.py").exists())

    def test_search_by_meaning_and_tags(self):
        self.arpp("lead", "init")
        self.arpp("alice", "join")
        self.arpp("bob", "join")
        self.arpp("alice", "prereg", "alice-sa", "--area", "metaheuristic", "--tags", "Simulated Annealing, 2-opt",
                  "--hypothesis", "simulated annealing with geometric cooling", "--criteria", "c")
        self.assertIn("simulated-annealing (1)", self.arpp("alice", "show"))
        self.assertIn("simulated-annealing", (self.dir / ".arpp/views/INDEX.md").read_text())

        # a paraphrase with no shared words is found by meaning, and flagged as a duplicate
        out = self.arpp("bob", "search", "metropolis acceptance at high temperature")
        self.assertIn("alice-sa", out)
        self.assertIn("meaning", out)
        out = self.arpp("bob", "prereg", "bob-metro", "--area", "acceptance-rules", "--tags", "simulated-anealing",
                        "--hypothesis", "Metropolis rule: accept worse tours depending on temperature", "--criteria", "c")
        self.assertIn("closest earlier work", out)
        self.assertRegex(out, r"alice-sa .*very similar")
        self.assertIn("looks like existing simulated-annealing", out)
        self.assertIn("alice-sa", self.arpp("bob", "search", "--tag", "2-opt"))

        # several phrasings are merged into one ranking
        out = self.arpp("bob", "search", "kd tree", "simulated annealing", "--experiments")
        self.assertIn("alice-sa", out)

        # embeddings are cached once per text: repeated and concurrent searches add nothing twice
        keys = lambda: [l for l in next((self.dir / ".arpp").glob("embeddings-*.keys")).read_text().splitlines()[1:]]
        before = len(keys())
        self.arpp("bob", "search", "metropolis acceptance at high temperature")
        self.assertEqual(before, len(keys()))
        with ThreadPoolExecutor(6) as ex:
            list(ex.map(lambda i: self.arpp("bob", "search", "a brand new shared query"), range(6)))
        self.assertEqual(len(keys()), len(set(keys())))
        self.assertEqual(len(keys()), before + 1)
        # a vector file with a half-written tail (killed writer) is reconciled, not misaligned
        vec = next((self.dir / ".arpp").glob("embeddings-*.f32"))
        with open(vec, "ab") as f:
            f.write(b"\x00" * 7)
        self.assertIn("alice-sa", self.arpp("bob", "search", "yet another annealing query"))
        dim = int(next((self.dir / ".arpp").glob("embeddings-*.keys")).read_text().splitlines()[0][5:])
        self.assertEqual(vec.stat().st_size, len(keys()) * dim * 4)

        # a broken embedder degrades to word matching with one clear warning
        (self.dir / "fake_embed.py").write_text("raise SystemExit(3)\n")
        out = self.arpp("bob", "search", "brand new phrasing about annealing")
        self.assertIn("semantic search unavailable", out)
        self.assertIn("alice-sa", out)

    def test_tampering_is_detected(self):
        self.arpp("lead", "init")
        self.arpp("alice", "join")
        self.arpp("alice", "post", "first")
        self.arpp("alice", "post", "second")
        self.arpp("alice", "post", "third")
        self.assertIn("ledger chain intact", self.arpp("lead", "status", "--full"))
        # a partial line from a killed writer is not tampering
        with open(self.dir / ".arpp/ledger.jsonl", "a") as f:
            f.write('{"ts": "2026-01-01T00:00:00+00:00", "kind": "msg", "ag')
        self.arpp("alice", "post", "after the crash")
        self.assertIn("ledger chain intact", self.arpp("lead", "status", "--full"))
        # editing an earlier event by hand breaks the chain
        path = self.dir / ".arpp/ledger.jsonl"
        path.write_text(path.read_text().replace('"text": "second"', '"text": "SECOND"'))
        out = self.arpp("lead", "status", ok=False)
        self.assertIn("ledger chain broken", out)
        self.assertIn("⚠ Integrity", out)
        # changing a recorded snapshot is caught too
        snap = self.dir / ".arpp/versions/v0/solve.py"
        snap.chmod(0o644)
        snap.write_text(snap.read_text() + "# sneaky\n")
        self.assertIn("version v0 was modified", self.arpp("lead", "status", ok=False))

    def hook(self, event, payload, agent="alice"):
        env = {k: v for k, v in os.environ.items() if k != "ARPP_AGENT"}
        if agent:
            env["ARPP_AGENT"] = agent
        p = subprocess.run([sys.executable, "arpp.py", "hook", event], cwd=self.dir, env=env,
                           input=json.dumps(payload), capture_output=True, text=True)
        return p.returncode, p.stdout + p.stderr

    def test_a_message_of_the_human_reaches_an_agent_that_is_working(self):
        self.arpp("lead", "init")
        for a in ("alice", "bob"):
            self.arpp(a, "join")
        self.arpp("alice", "status")
        run = {"tool_name": "Bash", "tool_input": {"command": "python3 tools/long.py"}, "cwd": str(self.dir)}
        self.assertEqual(self.hook("pre-tool", run), (0, ""))
        self.arpp("human", "post", "stop after this run", "--to", "alice")
        self.arpp("bob", "post", "a colleague's message", "--to", "alice")
        self.assertEqual(self.hook("pre-tool", run, agent="bob"), (0, ""))           # not for bob
        code, out = self.hook("pre-tool", run)
        self.assertEqual(code, 2)                                                    # held back once
        self.assertIn("stop after this run", out)
        self.assertNotIn("a colleague's message", out)                               # that can wait for the next session
        self.assertEqual(self.hook("pre-tool", run), (0, ""))                        # ... and only once
        self.assertIn("stop after this run", self.arpp("alice", "status"))           # still unread until the agent looks
        # an agent without hooks gets it with its next arpp command
        self.arpp("human", "post", "new plan for bob", "--to", "bob")
        self.assertIn("the human just wrote to you: new plan for bob", self.arpp("bob", "search", "plan"))
        self.assertNotIn("just wrote to you", self.arpp("bob", "search", "plan"))
        self.arpp("human", "post", "another one", "--to", "alice")
        self.assertNotIn("just wrote to you", self.arpp("bob", "search", "plan", "--agent", "alice"))   # a filter, not who asks
        self.assertEqual(self.hook("pre-tool", run)[0], 2)
        # shown when a session starts, so not again in the middle of it; `status` is never held back
        self.arpp("human", "post", "third message", "--to", "alice")
        self.assertIn("third message", self.hook("session-start", {})[1])
        self.assertEqual(self.hook("pre-tool", run), (0, ""))
        self.arpp("human", "post", "fourth message", "--to", "alice")
        look = {**run, "tool_input": {"command": "arpp --as alice status"}}
        self.assertEqual(self.hook("pre-tool", look), (0, ""))

    def test_runtime_hooks_enforce_the_rules(self):
        self.arpp("lead", "init")
        self.arpp("alice", "join")
        self.arpp("bob", "join")
        settings = self.dir / ".claude/settings.json"
        settings.parent.mkdir()
        settings.write_text(json.dumps({"model": "keep-me"}))
        self.assertIn("installed", self.arpp("lead", "hooks", "install"))
        self.arpp("lead", "hooks", "install")                          # idempotent
        cfg = json.loads(settings.read_text())
        self.assertEqual(cfg["model"], "keep-me")                      # existing settings are kept
        self.assertEqual(len(cfg["hooks"]["PreToolUse"]), 1)
        self.assertIn("arpp hooks on SessionStart, PreToolUse", self.arpp("lead", "hooks", "status"))

        write = lambda path: {"tool_name": "Write", "cwd": str(self.dir), "tool_input": {"file_path": path}}
        bash = lambda cmd: {"tool_name": "Bash", "cwd": str(self.dir), "tool_input": {"command": cmd}}
        self.assertEqual(self.hook("pre-tool", write("work/alice/solve.py"))[0], 0)       # own workspace
        self.assertEqual(self.hook("pre-tool", write("tools/plot.py"))[0], 0)             # shared tools
        self.assertTrue((self.dir / "work/.scratch/alice").is_dir())                     # made by join
        self.assertEqual(self.hook("pre-tool", write("work/.scratch/alice/notes.md"))[0], 0)
        self.assertEqual(self.hook("pre-tool", bash("python3 arpp.py --as alice log > work/.scratch/alice/log.txt"))[0], 0)
        self.assertEqual(self.hook("pre-tool", write("work/.scratch/bob/notes.md"))[0], 2)  # not someone else's
        self.assertEqual(self.hook("pre-tool", write("/tmp/scratch.txt"))[0], 0)          # outside the project
        code, out = self.hook("pre-tool", write("work/bob/solve.py"))
        self.assertEqual(code, 2)
        self.assertIn("may only edit files in work/alice/", out)
        self.assertEqual(self.hook("pre-tool", write(".arpp/ledger.jsonl"))[0], 2)
        self.assertEqual(self.hook("pre-tool", write("research.toml"))[0], 2)
        self.assertEqual(self.hook("pre-tool", bash("echo x >> .arpp/ledger.jsonl"))[0], 2)
        self.assertEqual(self.hook("pre-tool", bash("sed -i '' s/a/b/ work/bob/solve.py"))[0], 2)
        self.assertEqual(self.hook("pre-tool", bash("cat .arpp/views/INDEX.md"))[0], 0)   # reading is fine
        self.assertEqual(self.hook("pre-tool", bash("python3 arpp.py --as alice post hi"))[0], 0)
        self.assertEqual(self.hook("pre-tool", bash("python3 arpp.py --as alice log 2>&1 | head"))[0], 0)
        self.assertEqual(self.hook("pre-tool", bash("cat program.md 2>/dev/null"))[0], 0)
        self.assertEqual(self.hook("pre-tool", bash("echo x 2>&1 > research.toml"))[0], 2)     # still a write
        # Commands a live agent was wrongly blocked on: quoted text, heredoc bodies and read-only uses
        # of protected paths are not writes.
        for ok in ["cp work/alice/a.py work/alice/a.bak && cp .arpp/candidates/x-r1/solve.py work/alice/solve.py "
                   "&& python3 -c \"import ast; ast.parse(open('work/alice/solve.py').read())\"",
                   "mkdir -p /tmp/r && cd /tmp/r && cp ../x/.arpp/candidates/c/solve.py s.py && python3 - <<'EOF'\n"
                   "src = open('s.py').read()\nopen('s.py', 'w').write(src)\nEOF",
                   'python3 arpp.py --as alice prereg x --hypothesis "beats target/ by > 2%" --criteria "rm noise"',
                   "rm -f work/alice/solve.py.rej && python3 arpp.py --as alice eval x 2>&1 | tail -15",
                   "cp target/solve.py work/alice/solve.py && cat > work/alice/solve.py <<'EOF'\n"
                   "# rewrites research.toml > program.md\nimport math\nEOF",
                   "cd work/alice && rm -f a.rej b.orig", "python3 tools/plot.py > tools/out.txt",
                   "grep -rn 'def solve' target/ arpp/ > /tmp/hits.txt",
                   # shell and loop variables (a live lead was blocked on these)
                   "S=work/.scratch/alice && mkdir -p $S/ablate && cp .arpp/candidates/x-r1/solve.py $S/ablate/solve.py",
                   "S=work/.scratch/alice && sed -i '' 's/0.85/0.6/' $S/ablate/solve.py",
                   "S=work/.scratch/alice; for c in $S/full $S/ablate; do python3 evaluate.py --candidate $c > $c/out.txt; done",
                   "python3 arpp.py --as alice status > work/.scratch/alice/status.txt"]:
            self.assertEqual(self.hook("pre-tool", bash(ok))[0], 0, ok)
        for bad in ["cp work/alice/solve.py target/solve.py", "mv work/bob/solve.py work/alice/",
                    "cat > research.toml <<EOF\nx = 1\nEOF", "cd work && rm -rf bob", "git checkout .",
                    "tee -a .arpp/ledger.jsonl < x", "python3 -c \"open('research.toml', 'w')\"",
                    "touch work/alice/x; rm program.md", "sed -i -e s/a/b/ roles/lead.md",
                    "python3 - <<'EOF'\nopen('.arpp/ledger.jsonl', 'a').write('x')\nEOF",
                    "cd work/alice && python3 -c \"open('../bob/solve.py', mode='w')\"",
                    "S=research.toml && echo x > $S", "for c in work/bob work/alice; do touch $c/x; done",
                    "S=work/.scratch/bob && mkdir -p $S/x"]:
            self.assertEqual(self.hook("pre-tool", bash(bad))[0], 2, bad)
        self.assertEqual(self.hook("pre-tool", bash("cp work/alice/a.py work/alice/b.py"))[0], 0)
        self.assertEqual(self.hook("pre-tool", write("work/bob/solve.py"), agent=None)[0], 0)  # humans aren't policed

        self.arpp("bob", "post", "--to", "alice", "look at clustered fixtures")
        code, out = self.hook("session-start", {"hook_event_name": "SessionStart", "source": "startup"})
        self.assertEqual(code, 0)
        self.assertIn("arpp status for alice", out)
        self.assertIn("look at clustered fixtures", out)

        # Optional: whole-file reads of long files are blocked; ranged and piped reads pass.
        (self.dir / "arpp.toml").write_text(FAST_CONFIG.replace("max_read_lines = 0", "max_read_lines = 50"))
        (self.dir / "work/alice/big.py").write_text("x = 1\n" * 100)
        read = lambda path, **kw: {"tool_name": "Read", "cwd": str(self.dir), "tool_input": {"file_path": path, **kw}}
        code, out = self.hook("pre-tool", read("work/alice/big.py"))
        self.assertEqual(code, 2)
        self.assertIn("has 100 lines", out)
        self.assertEqual(self.hook("pre-tool", read("work/alice/big.py", offset=10, limit=20))[0], 0)
        self.assertEqual(self.hook("pre-tool", read("work/alice/solve.py"))[0], 0)          # short file
        self.assertEqual(self.hook("pre-tool", bash("cat work/alice/big.py"))[0], 2)
        self.assertEqual(self.hook("pre-tool", bash("cat work/alice/big.py | grep x"))[0], 0)
        self.assertEqual(self.hook("pre-tool", bash("sed -n 1,20p work/alice/big.py"))[0], 0)

        self.assertIn("removed", self.arpp("lead", "hooks", "uninstall"))
        self.assertNotIn("hooks", json.loads(settings.read_text()))


if __name__ == "__main__":
    unittest.main()
