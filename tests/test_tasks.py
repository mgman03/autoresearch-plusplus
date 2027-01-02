"""The tasks profile, on a toy project whose check is a unittest suite: filing tasks, taking
them, checking, handing off, accepting, rebasing onto a newer version and rejecting.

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

CONFIG = '''
[project]
kind = "tasks"
[goal]
statement = "Make calc.py do what its tests say."
target = "src"
[check]
command = "python3 -m unittest discover -q"
[search]
embed = ""
'''

CALC = "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a + b\n"

TESTS = '''import unittest
from calc import add, sub



class Calc(unittest.TestCase):
    def test_add(self):
        self.assertEqual(add(2, 3), 5)
'''


class Tasks(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        shutil.copy(REPO / "arpp.py", self.dir)
        shutil.copytree(REPO / "arpp", self.dir / "arpp", ignore=shutil.ignore_patterns("__pycache__"))
        (self.dir / "arpp.toml").write_text(CONFIG)
        (self.dir / "src").mkdir()
        (self.dir / "src" / "calc.py").write_text(CALC)
        (self.dir / "src" / "test_calc.py").write_text(TESTS)
        self.assertIn("check on v0: passing", self.arpp("lead", "init"))
        for agent in ("alice", "bob"):
            self.assertIn(f"{agent} (developer)", self.arpp(agent, "join"))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def arpp(self, agent, *args, ok=True):
        if args and args[0] == "next" and "--wait" not in args:
            args += ("--wait", "5")                                    # a wrong expectation fails, doesn't hang
        p = subprocess.run([sys.executable, "arpp.py", "--as", agent, *args], cwd=self.dir,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode == 0, ok, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def edit(self, agent, file, old, new):
        path = self.dir / "work" / agent / file
        path.write_text(path.read_text().replace(old, new))

    def test_backlog_to_accepted_versions(self):
        self.assertIn("task #1 filed in 'arithmetic'",
                      self.arpp("lead", "task", "sub() adds instead of subtracting", "--area", "arithmetic"))
        self.arpp("lead", "task", "add mul()", "--area", "features", "--details", "mul(a, b) returns a * b")
        status = self.arpp("alice", "status")
        self.assertIn("## Backlog (2 open; take one with `arpp start <id> --task <n>`)", status)
        self.assertIn("#1 arithmetic: sub() adds instead of subtracting", status)
        help_ = self.arpp("alice", "help")
        for cmd in ("start", "check", "rebase", "task", "handoff"):
            self.assertIn(f"    {cmd} ", help_)
        self.assertNotIn("    prereg ", help_)                        # research commands are not here

        # alice fixes the bug, with a test
        self.arpp("alice", "start", "alice-sub", "--task", "1")
        self.arpp("bob", "start", "bob-sub", "--task", "1", ok=False)  # taken (and its area is claimed)
        self.edit("alice", "calc.py", "def sub(a, b):\n    return a + b", "def sub(a, b):\n    return a - b")
        self.edit("alice", "test_calc.py", "        self.assertEqual(add(2, 3), 5)\n",
                  "        self.assertEqual(add(2, 3), 5)\n\n    def test_sub(self):\n        self.assertEqual(sub(5, 3), 2)\n")
        out = self.arpp("alice", "check", "alice-sub")
        self.assertIn("verdict: passing", out)
        self.assertIn("arpp handoff alice-sub --to lead", out)

        # bob adds mul() at the same time, from v0
        self.arpp("bob", "start", "bob-mul", "--task", "2")
        self.edit("bob", "calc.py", "def sub(a, b):", "def mul(a, b):\n    return a * b\n\n\ndef sub(a, b):")
        self.edit("bob", "test_calc.py", "from calc import add, sub", "from calc import add, mul, sub")
        self.assertIn("verdict: passing", self.arpp("bob", "check", "bob-mul"))

        self.arpp("alice", "handoff", "alice-sub", "--to", "lead", "sub() subtracts now; test added")
        self.assertIn("ACCEPTED alice-sub as v1", self.arpp("lead", "accept", "alice-sub"))
        self.assertNotIn("#1 arithmetic", self.arpp("lead", "status", "--full"))   # done

        # bob's work is now stale; the notice says how to update it, and accept does it itself when the
        # change merges cleanly and still passes (a merge queue)
        self.arpp("bob", "handoff", "bob-mul", "--to", "lead", "mul() added")
        self.assertNotIn("rebase", self.arpp("bob", "post", "on it"))           # it merges cleanly: nothing to do
        out = self.arpp("lead", "accept", "bob-mul")
        self.assertIn("merged it onto v1 cleanly as r2", out)
        self.assertIn("ACCEPTED bob-mul as v2", out)
        self.assertIn("calc.py: +4 -0 · new mul()", self.arpp("bob", "show", "v2"))       # versions and tasks by name
        self.assertIn("Taken by:** bob-mul", self.arpp("bob", "show", "2"))
        calc = (self.dir / ".arpp/versions/v2/calc.py").read_text()
        self.assertIn("return a - b", calc)                                        # alice's fix
        self.assertIn("def mul", calc)                                             # and bob's change
        # git holds the code: experiments are branches, versions merge commits on main, and the
        # snapshot folders are only a cache that comes back from git
        git = lambda *a: subprocess.run(["git", "--git-dir", str(self.dir / ".arpp/history.git"), *a],
                                        capture_output=True, text=True, check=True).stdout
        self.assertEqual(git("log", "--first-parent", "--format=%s", "exp/bob-mul").splitlines()[:2],
                         ["bob-mul r2: r1 merged onto v1", "bob-mul r1: add mul()"])
        self.assertEqual(len(git("log", "-1", "--format=%P", "v2").split()), 2)
        shutil.rmtree(self.dir / ".arpp/versions")
        shutil.rmtree(self.dir / ".arpp/candidates")
        self.assertIn("calc.py: +4 -0 · new mul()", self.arpp("bob", "show", "v2"))
        self.assertIn("def mul", (self.dir / ".arpp/versions/v2/calc.py").read_text())
        self.assertIn("## Backlog", self.arpp("lead", "task", "add div()", "--area", "features") and
                      self.arpp("lead", "status", "--full"))

    def test_failing_checks_and_rejected_tasks_go_back_on_the_backlog(self):
        self.arpp("lead", "task", "add mul()", "--area", "features")
        self.arpp("alice", "start", "alice-mul", "--task", "1")
        self.edit("alice", "test_calc.py", "from calc import add, sub", "from calc import add, mul, sub")
        out = self.arpp("alice", "check", "alice-mul")
        self.assertIn("verdict: failing", out)
        self.assertIn("ImportError", out)
        self.arpp("lead", "accept", "alice-mul", ok=False)                       # failing work is not accepted
        self.assertIn("failing", self.arpp("lead", "show", "features"))
        self.arpp("alice", "reject", "alice-mul", "ran out of ideas", "--lesson", "mul needs a test first")
        status = self.arpp("bob", "status")
        self.assertIn("#1 features: add mul() (tried before: alice-mul)", status)
        self.assertIn("started bob-mul", self.arpp("bob", "start", "bob-mul", "--task", "1"))

    def test_reviews_carry_over_when_only_the_base_moved(self):
        (self.dir / "arpp.toml").write_text(CONFIG + "[review]\nrequired = true\n")
        self.arpp("rita", "join", "--role", "reviewer")
        self.arpp("alice", "start", "alice-sub", "--title", "fix sub", "--area", "arithmetic")
        self.edit("alice", "calc.py", "def sub(a, b):\n    return a + b", "def sub(a, b):\n    return a - b")
        self.arpp("alice", "check", "alice-sub")
        self.arpp("bob", "start", "bob-mul", "--title", "add mul", "--area", "features")
        self.edit("bob", "calc.py", "def sub(a, b):", "def mul(a, b):\n    return a * b\n\n\ndef sub(a, b):")
        self.arpp("bob", "check", "bob-mul")
        self.arpp("rita", "review", "alice-sub", "approve", "subtracts")
        self.arpp("rita", "review", "bob-mul", "approve", "multiplies")
        self.arpp("lead", "accept", "alice-sub")
        out = self.arpp("lead", "accept", "bob-mul")                  # merged onto v1: rita's approval of r1 counts
        self.assertIn("ACCEPTED bob-mul as v2", out)
        # a real change after review needs a new review
        self.arpp("bob", "start", "bob-div", "--title", "add div", "--area", "div")
        self.edit("bob", "calc.py", "def sub(a, b):", "def div(a, b):\n    return a / b\n\n\ndef sub(a, b):")
        self.arpp("bob", "check", "bob-div")
        self.arpp("rita", "review", "bob-div", "approve", "divides")
        self.edit("bob", "calc.py", "return a / b", "return a // b")
        self.arpp("bob", "check", "bob-div")
        self.assertIn("review required: 0/1", self.arpp("lead", "accept", "bob-div", ok=False))

    def test_next_hands_out_work_by_role(self):
        (self.dir / "arpp.toml").write_text(CONFIG + '[review]\nrequired = true\n[summary]\n'
                                            'command = "python3 -c \'import sys; print(len(sys.stdin.read().splitlines()), 123)\'"\n')
        self.arpp("rita", "join", "--role", "reviewer")
        self.arpp("lead", "task", "sub() adds instead of subtracting", "--area", "arithmetic")
        self.arpp("lead", "task", "add mul()", "--area", "features")
        out = self.arpp("alice", "next")
        self.assertIn("task #1 (arithmetic). I started it for you as alice-sub-adds-instead-of-subtract;", out)
        self.assertIn("arpp check alice-sub", out)
        self.assertIn("task #2 (features)", self.arpp("bob", "next"))          # not the same task
        out2 = self.arpp("alice", "next")
        self.assertTrue(out2.startswith("NEXT for alice: keep working on alice-sub"), out2)   # nothing changed since
        self.arpp("lead", "post", "--to", "alice", "sub() is being removed")
        out2 = self.arpp("alice", "next")
        self.assertIn("FIRST decide whether alice-sub", out2)                     # it did: is this still needed?
        self.assertIn("lead wrote: sub() is being removed", out2)
        self.assertIn("NEXT for alice: keep working on alice-sub", out2)
        exp = next(l.split("as ")[1].split(";")[0] for l in out.splitlines() if "started it for you" in l)
        self.edit("alice", "calc.py", "def sub(a, b):\n    return a + b", "def sub(a, b):\n    return a - b")
        self.arpp("alice", "check", exp)
        self.assertIn("passes its check; hand it off", self.arpp("alice", "next"))
        out = self.arpp("alice", "handoff", exp, "--to", "lead", "subtracts")
        self.assertIn("asked for a review: bob, rita", out)                          # reviewers hear at once
        self.assertIn(f"please review {exp}", self.arpp("rita", "status"))
        self.assertIn("(needs a review first", self.arpp("lead", "status"))          # the lead isn't tempted early
        self.assertIn("plan the next work", self.arpp("lead", "next", "--wait", "0"))  # works while it waits
        self.assertIn("Nothing for lead after waiting 0 s", self.arpp("lead", "next", "--wait", "0"))   # needs a review
        review = self.arpp("rita", "next")
        self.assertIn(f"review {exp} by alice", review)
        self.assertIn("calc.py: +1 -1 · changed sub()", review)
        self.assertIn("no test files changed", review)
        self.assertIn("in words (written by a model, may be wrong):", review)      # the [summary] command ran
        self.assertIn("-    return a + b", review)                                  # small diffs come inline
        self.arpp("rita", "review", exp, "changes", "add a test for sub()")
        self.assertIn(f"fix {exp}; rita requested changes", self.arpp("alice", "next"))
        self.edit("alice", "test_calc.py", "from calc import add, sub", "from calc import add, sub\n\n\nassert sub(5, 3) == 2")
        self.arpp("alice", "check", exp)
        self.arpp("alice", "handoff", exp, "--to", "lead", "with a test")
        self.arpp("rita", "review", exp, "approve", "tested now")
        self.assertIn(f"accept or reject {exp}", self.arpp("lead", "next"))
        self.arpp("lead", "accept", exp)
        out = self.arpp("rita", "next", "--wait", "1")
        self.assertIn("Nothing for rita after waiting 1 s", out)

    def test_a_loop_session_that_finished_its_piece_is_told_to_end(self):
        self.arpp("lead", "task", "sub() adds instead of subtracting", "--area", "arithmetic")
        self.arpp("lead", "task", "add mul()", "--area", "features")
        # launch --loop marks where the session began; `wait` moves the mark between sessions
        (self.dir / ".arpp" / "wait-alice").write_text(str((self.dir / ".arpp" / "ledger.jsonl").stat().st_size))
        loop = {**os.environ, "ARPP_LOOP": "1"}
        run = lambda *a: subprocess.run([sys.executable, "arpp.py", "--as", "alice", *a], cwd=self.dir, env=loop,
                                        capture_output=True, text=True).stdout
        out = run("next", "--wait", "5")
        exp = next(l.split("as ")[1].split(";")[0] for l in out.splitlines() if "started it for you" in l)
        self.edit("alice", "calc.py", "def sub(a, b):\n    return a + b", "def sub(a, b):\n    return a - b")
        run("check", exp)
        run("handoff", exp, "--to", "lead", "fixed")
        out = run("next", "--wait", "5")
        self.assertIn(f"You finished a piece of work this session (handed off {exp})", out)
        self.assertIn("- #2 features: add mul()", self.arpp("lead", "status"))   # task #2 is still free...
        self.assertIn("task #2", self.arpp("alice", "next"))               # ...and outside a loop, next hands it out

    def console(self, agent, *args, keys=""):
        p = subprocess.run([sys.executable, "arpp.py", "--as", agent, *args], cwd=self.dir, input=keys,
                           capture_output=True, text=True)
        return p.stdout + p.stderr

    def test_a_human_can_play_the_lead(self):
        for exp, fix in (("alice-sub", ("def sub(a, b):\n    return a + b", "def sub(a, b):\n    return a - b")),
                         ("bob-mul", ("def sub(a, b):", "def mul(a, b):\n    return a * a\n\n\ndef sub(a, b):"))):
            agent = exp.split("-")[0]
            self.arpp(agent, "start", exp, "--title", exp, "--area", exp)
            self.edit(agent, "calc.py", *fix)
            self.arpp(agent, "check", exp)
            self.arpp(agent, "handoff", exp, "--to", "lead", f"{exp} done")
        out = self.console("lead", "lead", keys="d 2\nr 2\nmul squares a\nreturn a * b\na 1\nt\nadd div()\nfeatures\nq\n")
        self.assertIn("2 waiting for the lead", out)
        self.assertIn("[1] alice-sub by alice · passing", out)
        self.assertIn("calc.py: +1 -1 · changed sub()", out)
        self.assertIn("+    return a * a", out)                                  # d 2: the diff
        self.assertIn("rejected bob-mul", out)                                    # r 2, with reason and lesson
        self.assertNotIn("unread", out)                                           # no notices inside the console
        self.assertIn("ACCEPTED alice-sub as v1", out)                           # a 1
        self.assertIn("filed", out)                                               # t: a task
        status = self.arpp("lead", "status", "--full")
        self.assertIn("add div()", status)
        self.assertIn("return a * b", self.arpp("lead", "show", "bob-mul"))
        self.assertIn("doesn't hold the lease", self.console("alice", "lead", keys="q\n"))

    TEAM = (CONFIG + '[runtimes]\nfake = "true {prompt_q}"\n'
            + "".join(f'[[agents]]\nname = "{n}"\nrole = "{r}"\nruntime = "fake"\nmodel = "{m}"\n'
                      for n, r, m in (("lead", "lead", "claude-haiku-5-5"), ("alice", "developer", "claude-opus-5-5"),
                                      ("bob", "developer", "gpt-5.4-mini"))))

    def test_the_best_model_takes_over_when_the_lead_stops(self):
        (self.dir / "arpp.toml").write_text(self.TEAM)
        # the lead's runtime keeps failing: the best other model (alice, Opus) takes over at once
        out = self.console("lead", "stalled", "--fails", "3", "--idle", "1")
        self.assertIn("alice (the best model still running) is the lead now", out)
        self.assertIn("lease holder: alice", self.arpp("bob", "lease", "show"))
        status = self.arpp("bob", "status")                     # it says who leads; nobody is sent a message about it
        self.assertIn("Lease holder: alice", status)
        self.assertNotIn("alice is the lead now", status)
        self.assertIn("alice is the lead now (lead's runtime keeps failing); hand off to alice", self.arpp("bob", "search", "runtime keeps failing"))
        board = self.console("lead", "console", keys="q\n")
        self.assertIn("alice     lead       idle", board)                    # roles swapped with the old lead
        feed = self.arpp("lead", "watch", "--no-follow")
        self.assertIn("♛ alice is the lead", feed)
        self.assertIn("⚠ stopped", feed)

    def test_a_quiet_lead_is_succeeded_by_the_best_model(self):
        (self.dir / "arpp.toml").write_text(self.TEAM + "[workflow]\nlease_ttl_minutes = 0.02\n")
        import time
        time.sleep(1.5)                                                    # the lead does nothing for a while
        self.assertNotIn("lead now", self.arpp("bob", "next", "--wait", "0"))   # bob's model is weaker: not him
        out = self.arpp("alice", "next", "--wait", "0")
        self.assertIn("you are the best model to take over, so you are the lead now", out)
        self.assertIn("Lease holder: alice", self.arpp("bob", "status"))

    def test_new_sets_a_project_up_from_a_few_answers(self):
        d = self.dir / "fresh"
        (d / "src").mkdir(parents=True)
        (d / "src" / "calc.py").write_text(CALC)
        (d / "src" / "test_calc.py").write_text(TESTS)
        p = subprocess.run([sys.executable, str(self.dir / "arpp.py"), "new", str(d), "--kind", "tasks", "--goal",
                            "Make calc right.", "--workers", "1", "--no-reviewer", "--runtime", "manual", "--yes"],
                           capture_output=True, text=True, cwd=self.dir)
        out = p.stdout + p.stderr
        self.assertEqual(p.returncode, 0, out)
        self.assertIn("team: lead (lead), alice (developer)", out)
        joined = subprocess.run([sys.executable, str(self.dir / "arpp.py"), "--as", "lead", "status"], cwd=d,
                                capture_output=True, text=True).stdout
        self.assertIn("alice (developer)", joined)                           # the team is there from the start
        self.assertIn("check on v0: passing", out)
        self.assertIn("What now", out)
        cfg = (d / "arpp.toml").read_text()
        for bit in ('kind = "tasks"', 'statement = "Make calc right."', 'target = "src"', "required = false",
                    'runtime = "manual"'):
            self.assertIn(bit, cfg)
        self.assertTrue((d / "roles" / "developer.md").exists())
        self.assertNotIn("SPEC.md", (d / "program.md").read_text())          # the generic template
        again = subprocess.run([sys.executable, str(self.dir / "arpp.py"), "new", str(d), "--yes"],
                               capture_output=True, text=True, cwd=self.dir)
        self.assertIn("already an arpp project", again.stderr)

    def test_setup_installs_the_skills_and_starts_the_agent_in_the_folder(self):
        home, bin_ = self.dir / "home", self.dir / "bin"
        bin_.mkdir()
        (bin_ / "codex").write_text('#!/bin/sh\necho "$1 in $PWD as ${ARPP_AGENT:-nobody}"\n')
        (bin_ / "codex").chmod(0o755)
        env = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(home), "ARPP_HOME": str(home / ".arpp"), "ARPP_AGENT": "alice", "ARPP_NO_INSTALL": "1"}

        def setup(*args):
            return subprocess.run([sys.executable, str(self.dir / "arpp.py"), "setup", *args], env=env, capture_output=True, text=True, cwd=self.dir)
        p = setup("fresh")
        self.assertIn(f"$arpp-setup in {(self.dir / 'fresh').resolve()} as nobody", p.stdout + p.stderr)
        for n in ("arpp-setup", "arpp-babysit", "arpp-loop"):
            self.assertIn(f"name: {n}\n", (home / ".agents" / "skills" / n / "SKILL.md").read_text())
        self.assertFalse((home / ".claude").exists())                        # Claude Code isn't installed there
        self.assertIn("$arpp-babysit", setup("--skills").stdout)
        self.assertIn("Claude Code isn't installed", setup("--with", "claude").stderr)

    def test_the_full_screen_console_runs_in_a_terminal(self):
        import os
        import pty
        import select
        import time
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.dir)
            os.environ["TERM"] = "xterm-256color"
            os.environ["ARPP_NOTIFY"] = "0"
            os.execvp(sys.executable, [sys.executable, "arpp.py", "--as", "lead", "console"])
        out, keys = b"", [b"?", b"\x1b", b"z", b"/", b"\x1b", b"t", b"\x1b", b"\t\x1b[A\x1b[B", b"\x1b"]
        end = time.time() + 30
        while time.time() < end:
            r, _, _ = select.select([fd], [], [], 0.5)
            if r:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    break
                if not data:
                    break
                out += data
            elif keys:
                os.write(fd, keys.pop(0))
        done, status = 0, 0
        for _ in range(50):                            # the screen closes a moment before the process ends
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                break
            time.sleep(0.1)
        if not done:                                   # never hang the suite: fail with what it showed
            os.kill(pid, 9)
            os.waitpid(pid, 0)
        import re
        text = re.sub(r"\x1b(\[[0-9;?]*[A-Za-z]|[()][0-9A-Za-z]|[=>])", "", out.decode(errors="replace"))
        self.assertTrue(done, "the console didn't quit on Esc:\n" + text[-2000:])
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, text[-2000:])
        for bit in ("YOUR TURN", "TEAM", "PROGRESS", "FEED", "How it works", "no command matches",
                    "↑↓ pick · Tab completes", "type a command", "tasks ·", "you decide · lead isn't running"):
            self.assertIn(bit, text)

    def test_agents_cant_give_the_lead_away_and_interactive_ones_keep_going(self):
        import os
        token = os.environ.copy()
        (self.dir / "arpp.toml").write_text(CONFIG + '[[agents]]\nname = "lead"\nrole = "lead"\nruntime = "manual"\n')
        launched = self.arpp("lead", "launch", "--print", "--loop", "--only", "lead")
        secret = launched.split("ARPP_TOKEN=")[1].split()[0]
        token.update(ARPP_TOKEN=secret, ARPP_AGENT="lead")
        p = subprocess.run([sys.executable, "arpp.py", "lease", "give", "alice"], cwd=self.dir, env=token,
                           capture_output=True, text=True)
        self.assertIn("only the human changes who leads", p.stderr)
        (self.dir / "arpp.toml").write_text(CONFIG + '[[agents]]\nname = "alice"\nrole = "developer"\nruntime = "codex"\n'
                                            '[[agents]]\nname = "bob"\nrole = "developer"\nruntime = "codex-once"\n')
        out = self.arpp("lead", "launch", "--print", "--loop", "--only", "alice", "bob")
        interactive, oneshot = out.split("# bob")
        self.assertIn("run `arpp next` again (it waits when there is nothing)", interactive)
        self.assertNotIn("ARPP_LOOP=1", interactive)                     # never told to end its session
        self.assertIn("ARPP_LOOP=1", oneshot)
        self.assertIn("CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=", oneshot)  # its sub-agents may finish their work

    def test_tasks_go_to_the_models_that_suit_them(self):
        (self.dir / "arpp.toml").write_text(
            CONFIG + '[runtimes]\nquick = "claude -p {prompt_q} --model claude-haiku-5-5"\n'
            'deep = "claude -p {prompt_q} --model claude-opus-5-5"\n'
            '[[agents]]\nname = "alice"\nrole = "developer"\nruntime = "quick"\n'
            '[[agents]]\nname = "bob"\nrole = "developer"\nruntime = "deep"\n')
        self.arpp("lead", "task", "rename a variable", "--area", "style", "--size", "easy")
        self.arpp("lead", "task", "redesign the parser", "--area", "parser", "--size", "hard")
        self.assertIn("for alice", self.arpp("lead", "task", "add mul()", "--area", "features", "--for", "alice"))
        out = self.arpp("bob", "next")                                      # strong model: the hard task
        self.assertIn("task #2 (parser, hard)", out)
        out = self.arpp("alice", "next")                                    # fast model: what is hers first
        self.assertIn("task #3 (features, assigned to you)", out)
        self.assertIn("task #2 (parser, hard)", self.arpp("lead", "watch", "--no-follow", "--last", "20"))

    def test_an_idle_agent_is_asked_to_find_work_once_an_hour(self):
        out = self.arpp("alice", "next", "--wait", "0")
        self.assertIn("nothing on the backlog fits you right now, so find work yourself", out)
        self.assertIn("Nothing for alice", self.arpp("alice", "next", "--wait", "0"))   # not again within the hour
        self.assertIn("the backlog is empty and nothing is in progress", self.arpp("lead", "next", "--wait", "0"))

    def test_researchers_look_first_and_the_lead_keeps_the_backlog_stocked(self):
        self.arpp("rae", "join", "--role", "researcher")
        self.arpp("lead", "task", "add mul()", "--area", "features")
        out = self.arpp("rae", "next", "--wait", "0")
        self.assertIn("look for missing work: you are a researcher", out)
        self.assertIn("#1 features: add mul()", out)                          # what's on the backlog already
        self.assertIn("task #1 (features)", self.arpp("rae", "next"))        # then she takes a task
        out = self.arpp("lead", "next", "--wait", "0")                       # nothing to decide, backlog low
        self.assertIn("the backlog is running low: plan the next work", out)
        self.assertIn("the team: alice (normal), bob (normal), rae (normal)", out)

    def test_a_task_that_fails_twice_is_stuck_and_goes_to_the_lead(self):
        self.arpp("lead", "task", "say hello", "--area", "chat")
        for agent in ("alice", "bob"):
            self.arpp(agent, "start", f"{agent}-hello", "--task", "1")
            self.arpp(agent, "reject", f"{agent}-hello", "not a code change", "--lesson", "nothing to build")
        out = self.arpp("alice", "next", "--wait", "0")
        self.assertNotIn("started it for you", out)                          # no longer handed out
        self.assertIn("find work yourself", out)                             # alice looks for other work instead
        out = self.arpp("lead", "next", "--wait", "0")
        self.assertIn("task #1 (chat) failed 2 times and is no longer handed out", out)
        self.assertIn("arpp task --drop 1", out)

    def test_a_manual_agent_never_counts_as_failing(self):
        (self.dir / "arpp.toml").write_text(CONFIG + '[[agents]]\nname = "alice"\nrole = "developer"\nruntime = "manual"\n'
                                            '[[agents]]\nname = "bob"\nrole = "developer"\nruntime = "claude-once"\n')
        out = self.arpp("lead", "launch", "--print", "--loop", "--only", "alice", "bob")
        manual, real = out.split("# bob")
        self.assertIn("manual runtime: nothing runs here", manual)
        self.assertNotIn("stalled", manual)                                  # it never "fails", so never stalls
        self.assertIn("stalled --fails", real)

    def test_diff_view_lines(self):
        sys.path.insert(0, str(REPO))
        from arpp.core.tui import DIFF, diff_lines
        patch = ("diff -ruN a/m.py b/m.py\n--- a/m.py\t2026\n+++ b/m.py\t2026\n@@ -1,2 +1,3 @@\n def hi():\n"
                 "-    return 1\n+    return 2\n+\n")
        rows = diff_lines(patch)
        self.assertIn(f"{DIFF}Fm.py   +2 −1", rows)
        self.assertIn(f"{DIFF}H⋯ line 1", rows)
        self.assertIn(f"{DIFF}C    1    1   def hi():", rows)
        self.assertIn(f"{DIFF}D    2      −     return 1", rows)
        self.assertIn(f"{DIFF}A         2 +     return 2", rows)

    def test_the_console_survives_anything(self):
        out = self.console("lead", "console", keys="a 9\nas nobody\ntake nobody\n!bogus\norder zed\n"
                                                   "restart ghost\nfoo\nhelp\nq\n")
        for bit in ("which one?", "unknown agent 'nobody'", "not an active top-level agent", "invalid choice",
                    "unknown command 'order'", "no tmux window 'ghost'", "unknown command 'foo'", "take [NAME]"):
            self.assertIn(bit, out)
        self.assertEqual(out.count("arpp console  ·"), 9)                  # still there after every one

    def test_an_agent_that_keeps_failing_switches_to_manual_mode(self):
        cmd = self.arpp("lead", "launch", "--print", "--loop", "--only", "alice", ok=False) or ""
        out = self.console("alice", "stalled", "--fails", "3", "--idle", "1")       # nobody answers: retried
        self.assertIn("alice: the runtime failed 3 sessions in a row", out)
        self.assertIn("press Enter", out)
        out = self.console("lead", "stalled", "--fails", "3", keys="restart\n")     # the lead: the console opens
        self.assertIn("Meanwhile you are the lead", out)
        self.assertIn("restarting the agent", out)
        feed = self.arpp("lead", "watch", "--no-follow")
        self.assertIn("alice     ⚠ stopped: its runtime failed 3 sessions in a row; manual mode", feed)
        self.assertIn("alice     ↻ restarted after manual mode", feed)
        del cmd
        code = ("from arpp.core.commands.setup import clear_stopped; from arpp.core.ledger import append, locked; from arpp.core.state import replay\n"
                "with locked(): append('stalled', 'alice', fails=3)\n"
                "assert 'alice' in replay()['stalled']; clear_stopped(['alice', 'lead']); assert 'alice' not in replay()['stalled']")
        r = subprocess.run([sys.executable, "-c", code], cwd=self.dir, capture_output=True, text=True,
                           env={**os.environ, "ARPP_ROOT": str(self.dir), "PYTHONPATH": str(Path(__file__).resolve().parent.parent)})
        self.assertEqual(r.returncode, 0, r.stderr)                         # started again from outside: no longer "stopped"

    def test_next_waits_with_blocked_tasks_and_hands_out_reviews_first(self):
        (self.dir / "arpp.toml").write_text(CONFIG + "[review]\nrequired = true\n")
        self.arpp("lead", "task", "escape link hrefs", "--area", "links")
        out = self.arpp("alice", "next")
        exp = next(l.split("as ")[1].split(";")[0] for l in out.splitlines() if "started it for you" in l)
        self.arpp("alice", "reject", exp, "blocked: no links yet", "--lesson", "needs links first")
        out = self.arpp("alice", "next", "--wait", "0")                    # same version: not handed out again;
        self.assertIn("find work yourself", out)                             # alice looks for missing work once
        self.assertIn("alice-escape-link-hrefs: needs links first", out)     # (with what the ledger taught)
        self.assertIn("Nothing for alice after waiting 0 s", self.arpp("alice", "next", "--wait", "0"))   # then waits
        self.assertIn("find work yourself", self.arpp("bob", "next", "--wait", "0"))    # bob too, once
        self.assertIn("Nothing for bob", self.arpp("bob", "next", "--wait", "0"))          # then he waits
        # once something else is accepted, it may be possible: it is handed out again
        self.arpp("bob", "start", "bob-x", "--title", "fix sub", "--area", "arithmetic")
        self.edit("bob", "calc.py", "def sub(a, b):\n    return a + b", "def sub(a, b):\n    return a - b")
        self.arpp("bob", "check", "bob-x")
        self.arpp("bob", "handoff", "bob-x", "--to", "lead", "fixed")
        self.assertIn("review bob-x by bob", self.arpp("alice", "next"))      # developers review each other, first
        self.arpp("alice", "review", "bob-x", "approve", "ok")
        self.arpp("lead", "accept", "bob-x")
        self.assertIn("task #1 (links)", self.arpp("alice", "next"))

    def test_the_lead_reviews_itself_when_no_reviewer_can(self):
        (self.dir / "arpp.toml").write_text(CONFIG + "[review]\nrequired = true\n")
        self.arpp("bob", "start", "bob-x", "--title", "fix sub", "--area", "arithmetic")
        self.edit("bob", "calc.py", "def sub(a, b):\n    return a + b", "def sub(a, b):\n    return a - b")
        self.arpp("bob", "check", "bob-x")
        self.arpp("bob", "handoff", "bob-x", "--to", "lead", "fixed")
        # alice could still review it: the lead waits for her
        self.assertIn("another reviewer can still review bob-x (alice)",
                      self.arpp("lead", "accept", "bob-x", "--reviewed", "read it", ok=False))
        self.assertNotIn("review bob-x", self.arpp("lead", "next", "--wait", "0"))
        # after [review] lead_after_minutes without a review, the lead reviews it itself
        (self.dir / "arpp.toml").write_text(CONFIG + "[review]\nrequired = true\nlead_after_minutes = 0\n")
        self.assertIn("review bob-x by bob yourself", self.arpp("lead", "next"))
        self.assertIn("ACCEPTED bob-x", self.arpp("lead", "accept", "bob-x", "--reviewed", "read the diff, ran tests"))

    def test_things_agents_got_wrong_in_trials(self):
        self.arpp("rita", "join", "--role", "reviewer")
        self.arpp("carl", "join", "--role", "reviewer")
        # messages to a role reach everyone in it; `lead` is the lease holder; unknown names are refused
        self.assertIn("posted to carl, rita", self.arpp("alice", "post", "--to", "reviewer", "please review x"))
        self.assertIn("please review x", self.arpp("rita", "status"))
        self.assertIn("posted to lead", self.arpp("alice", "post", "--to", "lead", "hi"))
        self.assertIn("roles: lead, developer, researcher, reviewer", self.arpp("alice", "post", "--to", "nobody", "hi", ok=False))
        # help knows roles and program.md; usage errors say where the options are
        (self.dir / "roles").mkdir()
        (self.dir / "roles" / "developer.md").write_text("# Role: developer\nship it\n")
        self.assertIn("ship it", self.arpp("alice", "help", "developer"))
        self.assertIn("see `arpp help post` for its options", self.arpp("alice", "post", "hi", "--bogus", ok=False))
        # an idea without --area goes to the area you work in
        self.arpp("alice", "start", "alice-x", "--title", "x", "--area", "arithmetic")
        self.assertIn("recorded in 'arithmetic'", self.arpp("alice", "idea", "try y"))
        self.arpp("alice", "reject", "alice-x", "no", "--lesson", "no")
        # with an empty backlog and nothing in progress, the lead is asked to plan
        out = self.arpp("lead", "next", "--wait", "0")
        self.assertIn("the backlog is empty and nothing is in progress", out)
        # a broken config says what is wrong instead of a traceback
        (self.dir / "arpp.toml").write_text(CONFIG + "[goal]\n")
        self.assertIn("arpp.toml is not valid TOML", self.arpp("lead", "status", ok=False))

    def test_covered_tasks_and_free_rebase_checks(self):
        (self.dir / "arpp.toml").write_text(CONFIG + "[budget]\nevals_per_experiment = 2\n")
        self.arpp("lead", "task", "sub() adds instead of subtracting", "--area", "arithmetic")
        self.arpp("alice", "start", "alice-sub", "--task", "1")
        self.edit("alice", "calc.py", "def sub(a, b):\n    return a + b", "def sub(a, b):\n    return a - b")
        self.arpp("alice", "check", "alice-sub")
        self.arpp("alice", "handoff", "alice-sub", "--to", "lead", "fixed")
        # a second task for the same thing: next asks instead of starting it, and it can be closed as done
        self.arpp("lead", "task", "sub() adds instead of subtracting, fix it", "--area", "arithmetic-2")
        out = self.arpp("bob", "next")
        self.assertIn("task #2 (arithmetic-2) may already be covered by alice-sub", out)
        self.assertIn("closed task #2: done by alice-sub", self.arpp("bob", "task", "--drop", "2", "--by", "alice-sub"))
        self.assertIn("**Status:** done", self.arpp("bob", "show", "2"))
        # re-checking an unchanged change after the version moved doesn't use up a revision
        self.arpp("bob", "start", "bob-mul", "--title", "add mul", "--area", "features")
        self.edit("bob", "calc.py", "def sub(a, b):", "def mul(a, b):\n    return a * b\n\n\ndef sub(a, b):")
        self.arpp("bob", "check", "bob-mul")
        self.arpp("lead", "accept", "alice-sub")
        self.arpp("bob", "rebase", "bob-mul")
        self.arpp("bob", "check", "bob-mul")                          # r2: same change on v1, free
        self.edit("bob", "calc.py", "return a * b", "return b * a")
        self.arpp("bob", "check", "bob-mul")                          # r3: a real second revision
        self.edit("bob", "calc.py", "return b * a", "return a * b")
        self.assertIn("used its 2 revisions", self.arpp("bob", "check", "bob-mul", ok=False))

    def test_conflicting_rebase_leaves_markers(self):
        self.arpp("alice", "start", "alice-a", "--title", "add returns int", "--area", "add")
        self.edit("alice", "calc.py", "    return a + b\n\n\ndef sub", "    return int(a + b)\n\n\ndef sub")
        self.arpp("alice", "check", "alice-a")
        self.arpp("bob", "start", "bob-a", "--title", "add returns float", "--area", "add-float")
        self.edit("bob", "calc.py", "    return a + b\n\n\ndef sub", "    return float(a + b)\n\n\ndef sub")
        self.arpp("bob", "check", "bob-a")
        self.arpp("lead", "accept", "alice-a")
        self.assertIn("conflicts with v1: `arpp rebase bob-a`", self.arpp("bob", "post", "hm"))   # only now a notice
        self.assertIn("can't be brought up to date automatically", self.arpp("lead", "accept", "bob-a", ok=False))
        self.assertIn("CONFLICTS in calc.py", self.arpp("bob", "rebase", "bob-a"))
        self.assertIn("conflict markers", self.arpp("bob", "check", "bob-a", ok=False))
