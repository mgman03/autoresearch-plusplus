"""Agents on two "machines" that share nothing but the server's TCP port and git: `arpp remote`
on the lead's side prints one `arpp connect` line, which sets the other directory up. The
ledger goes through the server, the code and the project files through git.

Run: python3 tests/run.py (all modules in parallel) or python3 -m unittest discover tests
"""
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import test_combine
from test_tasks import CALC, CONFIG, REPO, TESTS


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TwoMachines(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.a, self.b = self.tmp / "a", self.tmp / "b"            # the lead's machine and carol's (empty)
        self.b.mkdir()
        self.port = free_port()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("ARPP_") or k == "ARPP_HOME"}
        self.server = None

    def start(self, git_remote, research=False):
        """The lead's machine: a project, `arpp serve` taking TCP, and carol's connect line."""
        base = test_combine.CONFIG.replace("AUTO", "false") if research else CONFIG
        config = base + f'[server]\nlisten = "127.0.0.1:{self.port}"\n'
        if git_remote:
            remote = self.tmp / "code.git"
            subprocess.run(["git", "init", "--bare", "--quiet", str(remote)], check=True)
            config += f'[git]\nremote = "{remote}"\n'
        self.a.mkdir()
        shutil.copy(REPO / "arpp.py", self.a)
        shutil.copytree(REPO / "arpp", self.a / "arpp", ignore=shutil.ignore_patterns("__pycache__"))
        (self.a / "arpp.toml").write_text(config)
        if research:
            (self.a / "evaluate.py").write_text(test_combine.EVALUATOR)
            (self.a / "target").mkdir()
            for name in ("a.txt", "b.txt"):
                (self.a / "target" / name).write_text("".join(f"line{i}\n" for i in range(1, 13)))
        else:
            (self.a / "src").mkdir()
            (self.a / "src" / "calc.py").write_text(CALC)
            (self.a / "src" / "test_calc.py").write_text(TESTS)
        (self.a / ".env").write_text("API_KEY=secret\n")                # never leaves this machine
        self.lead("init")
        self.log = open(self.tmp / "server.log", "w")
        self.server = subprocess.Popen([sys.executable, "arpp.py", "serve", "--port", "0"], cwd=self.a, env=self.env,
                                       stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(100):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", self.port)) == 0:
                    break
            time.sleep(0.05)
        out = self.run_in(self.a, "remote", "carol", "--role", "researcher" if research else "developer")
        self.assertIn("Shared with connected machines:", out)
        line = next(l.strip() for l in out.splitlines() if l.strip().startswith("arpp connect"))
        return line.split()[2:]                                     # HOST:PORT TOKEN

    def tearDown(self):
        if self.server:
            self.server.send_signal(signal.SIGTERM)
            self.server.wait(timeout=10)
            self.log.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_in(self, where, *args, ok=True):
        p = subprocess.run([sys.executable, str(REPO / "arpp.py"), *args], cwd=where, env=self.env,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode == 0, ok, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def lead(self, *args, ok=True):
        return self.run_in(self.a, "--as", "lead", *args, ok=ok)

    def carol(self, *args, ok=True):                                # no exports: connect saved them
        return self.run_in(self.b, *args, ok=ok)

    def connect(self, address, token, *extra):
        out = self.run_in(self.b, "connect", f"127.0.0.1:{self.port}", token, *extra, "--no-launch")
        self.assertIn("as carol", out)
        return out

    def fix_sub(self, exp):
        self.carol("start", exp, "--title", "fix sub", "--area", "arithmetic")
        calc = self.b / "work" / "carol" / "calc.py"                # her workspace, made here via git
        calc.write_text(calc.read_text().replace("def sub(a, b):\n    return a + b", "def sub(a, b):\n    return a - b"))
        self.assertIn("passing", self.carol("check", exp))         # the check runs on her machine
        self.carol("handoff", exp, "--to", "lead", "sub subtracts")

    def test_code_moves_through_git_and_the_ledger_through_the_server(self):
        address, token = self.start(git_remote=True)
        self.connect(address, token)
        self.assertTrue((self.b / "arpp.toml").exists())            # the project files came over
        self.assertTrue((self.b / "src" / "calc.py").exists())
        self.assertFalse((self.b / ".env").exists())
        cmd = self.carol("launch", "--print", "--runtime", "manual")    # how connect starts her agent
        self.assertIn("ARPP_AGENT=carol", cmd)
        self.assertIn(f"cd {self.b.resolve()}", cmd)
        self.assertNotIn("serve", cmd)                               # the server is the lead's
        self.fix_sub("carol-sub")
        self.assertFalse((self.a / ".arpp" / "candidates" / "carol-sub-r1").exists())
        self.assertIn("ACCEPTED carol-sub as v1", self.lead("accept", "carol-sub"))
        self.assertIn("return a - b", (self.a / ".arpp" / "versions" / "v1" / "calc.py").read_text())
        # the new version reaches her machine the same way
        self.carol("start", "carol-mul", "--title", "add mul", "--area", "features")
        self.assertIn("return a - b", (self.b / ".arpp" / "versions" / "v1" / "calc.py").read_text())
        # the lead changes the project files: her next command brings her copy up to date first
        (self.a / "notes.md").write_text("checks run with python3\n")
        self.assertIn("updated 1 project file from the lead", self.carol("status"))
        self.assertTrue((self.b / "notes.md").exists())
        (self.a / "notes.md").unlink()
        self.carol("status")
        self.assertFalse((self.b / "notes.md").exists())
        self.assertNotIn("project file", self.carol("status"))      # nothing changed: nothing to do

    def test_watch_shows_the_same_story_on_both_sides(self):
        address, token = self.start(git_remote=True)
        follow = subprocess.Popen([sys.executable, str(REPO / "arpp.py"), "watch", "--last", "0", "--minutes", "0.25"],
                                  cwd=self.a, env=self.env, stdout=subprocess.PIPE, text=True)
        time.sleep(1)
        self.connect(address, token)
        self.fix_sub("carol-sub")
        self.lead("accept", "carol-sub", "--override", "test")
        here, there = self.run_in(self.a, "watch", "--no-follow"), self.carol("watch", "--no-follow")
        for out in (here, there):
            self.assertIn("carol     developer", out)
            self.assertIn("⇄ connected from", out)
            self.assertIn("▶ started carol-sub (arithmetic): fix sub", out)
            self.assertIn("✓ carol-sub r1 passing", out)
            self.assertIn("→ handed carol-sub to lead: sub subtracts", out)
            self.assertIn("★ ACCEPTED carol-sub by carol as v1", out)
        self.assertEqual(here.split("────")[-1], there.split("────")[-1])
        live = follow.communicate(timeout=60)[0]                  # followed as it happened
        for bit in ("⇄ connected", "▶ started carol-sub", "✓ carol-sub r1 passing", "★ ACCEPTED", "── v1 · 1 accepted"):
            self.assertIn(bit, live)

    def test_sessions_lists_every_project_here(self):
        address, token = self.start(git_remote=True)
        self.connect(address, token)
        self.fix_sub("carol-sub")
        out = self.run_in(self.tmp, "sessions", "--list")                   # from anywhere, not just a project
        self.assertIn("arpp projects on this machine (2)", out)
        self.assertIn("v0 · 2 agents · 1 open · server up", out)           # the lead's project, from its ledger
        self.assertIn(f"connected as carol to 127.0.0.1:{self.port} (answers)", out)
        self.assertIn("last: carol handoff carol-sub", out)
        self.assertIn("Make calc.py do what its tests say.", out)
        self.assertEqual(out, self.run_in(self.tmp))                          # plain `arpp` (no terminal): the list
        shutil.rmtree(self.b)                                                  # gone projects drop out
        self.assertIn("arpp projects on this machine (1)", self.run_in(self.tmp, "sessions", "--list"))

    def test_a_branch_moved_elsewhere_doesnt_block_a_check(self):
        address, token = self.start(git_remote=True)
        self.connect(address, token)
        self.carol("start", "carol-x", "--title", "x", "--area", "x")
        calc = self.b / "work" / "carol" / "calc.py"
        calc.write_text(calc.read_text() + "\n\ndef mul(a, b):\n    return a * b\n")
        self.carol("check", "carol-x")
        # another machine adds a revision to her branch (as the lead's merge queue does)
        git = ["git", "--git-dir", str(self.tmp / "code.git")]
        head = subprocess.run(git + ["rev-parse", "exp/carol-x"], capture_output=True, text=True).stdout.strip()
        tree = subprocess.run(git + ["rev-parse", f"{head}^{{tree}}"], capture_output=True, text=True).stdout.strip()
        moved = subprocess.run(git + ["commit-tree", tree, "-p", head, "-m", "carol-x r2: elsewhere"],
                               capture_output=True, text=True, env={**self.env, "GIT_AUTHOR_NAME": "lead",
                               "GIT_AUTHOR_EMAIL": "l@x", "GIT_COMMITTER_NAME": "lead", "GIT_COMMITTER_EMAIL": "l@x"}
                               ).stdout.strip()
        subprocess.run(git + ["update-ref", "refs/heads/exp/carol-x", moved], check=True)
        calc.write_text(calc.read_text() + "\n\ndef neg(a):\n    return -a\n")
        self.assertIn("passing", self.carol("check", "carol-x"))
        log = subprocess.run(git + ["log", "--first-parent", "--format=%s", "exp/carol-x"], capture_output=True,
                             text=True).stdout.splitlines()
        self.assertEqual(log[:2], ["carol-x r2: x", "carol-x r2: elsewhere"])

    def test_research_across_machines(self):
        address, token = self.start(git_remote=True, research=True)
        self.connect(address, token)
        self.run_in(self.a, "--as", "alice", "join")
        # alice, on the lead's machine, improves a.txt; carol, elsewhere, b.txt (her scorer runs there)
        self.run_in(self.a, "--as", "alice", "prereg", "A", "--area", "area-a", "--hypothesis", "edit a",
                    "--criteria", "c", "--tags", "t")
        p = self.a / "work" / "alice" / "a.txt"
        p.write_text(p.read_text().replace("line2\n", "line2 GOOD\n"))
        self.assertIn("promising", self.run_in(self.a, "--as", "alice", "eval", "A"))
        self.carol("prereg", "C", "--area", "area-b", "--hypothesis", "edit b", "--criteria", "c", "--tags", "t")
        p = self.b / "work" / "carol" / "b.txt"
        p.write_text(p.read_text().replace("line2\n", "line2 GOOD\n"))
        self.assertIn("promising", self.carol("eval", "C"))
        self.carol("handoff", "C", "--to", "lead", "b improves")
        self.lead("accept", "A")
        out = self.lead("accept", "C")             # measured on v0 elsewhere: merged onto v1 and re-scored here
        self.assertIn("merged it onto v1 cleanly", out)
        self.assertIn("ACCEPTED C as v2", out)
        v2 = self.a / ".arpp" / "versions" / "v2"
        self.assertIn("GOOD", (v2 / "a.txt").read_text())
        self.assertIn("GOOD", (v2 / "b.txt").read_text())

    def test_the_leads_own_history_can_be_the_git_remote(self):
        address, token = self.start(git_remote=False)
        self.connect(address, token, "--git", str(self.a / ".arpp" / "history.git"))   # a local path here
        self.fix_sub("carol-sub")
        self.assertIn("ACCEPTED carol-sub as v1", self.lead("accept", "carol-sub"))

    def test_without_a_git_remote_the_code_comes_through_the_leads_port(self):
        address, token = self.start(git_remote=False)
        self.assertNotIn("--git", " ".join([address, token]))       # the line is just HOST:PORT TOKEN
        self.connect(address, token)
        self.assertTrue((self.b / "src" / "calc.py").exists())     # the code came through arpp's port, no ssh
        self.fix_sub("carol-sub")                                    # and her candidate goes back the same way
        self.assertIn("ACCEPTED carol-sub as v1", self.lead("accept", "carol-sub"))


    def test_everything_goes_through_a_shared_link(self):
        import json
        address, token = self.start(git_remote=False)
        port, note = free_port(), self.a / ".arpp" / "share.json"
        page = subprocess.Popen([sys.executable, "arpp.py", "share", "--local", "--port", str(port)], cwd=self.a,
                                env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                with socket.socket() as s:
                    if s.connect_ex(("127.0.0.1", port)) == 0:
                        break
                time.sleep(0.05)
            link = f"http://127.0.0.1:{port}"
            self.assertIn("only shown there", self.run_in(self.b, "connect", link, token, "--no-launch", ok=False))         # sharing alone: no joining
            note.write_text(json.dumps({"url": link, "pid": page.pid, "join": True}))
            self.assertIn("not valid here", self.run_in(self.b, "connect", link, "wrong", "--no-launch", ok=False))
            self.assertIn("as carol", self.run_in(self.b, "connect", link, token, "--no-launch"))
            self.assertEqual(json.loads((self.b / ".arpp" / "remote.json").read_text())["server"], link)
            self.fix_sub("carol-sub")                                # ledger, code down and code up
            self.assertIn("ACCEPTED carol-sub as v1", self.lead("accept", "carol-sub"))
            big = self.b / "work" / "carol" / "big.txt"
            self.carol("start", "carol-big", "--title", "a big file", "--area", "data")
            big.write_text("".join(f"{i * 7919 % 1000003}\n" for i in range(400000)))      # over a frame, both ways
            self.carol("check", "carol-big")
            self.carol("handoff", "carol-big", "--to", "lead", "big")
            self.assertIn("ACCEPTED carol-big", self.lead("accept", "carol-big"))
            # a person with a one-time code, and a new address later
            code = next(x.split(":")[1].strip() for x in self.run_in(self.a, "invite", "ann").splitlines() if "Their code:" in x)
            c = self.tmp / "c"
            c.mkdir()
            self.assertIn("as ann", self.run_in(c, "connect", f"{code}@{link}", "--no-launch"))
            self.assertIn("carol-big", self.run_in(c, "status", "--full"))
            self.assertIn("now follows", self.run_in(c, "connect", link))
            self.run_in(c, "connect", f"{code}@{link}", "--no-launch", ok=False)              # used up
            # a browser on another site can't use the way in
            with socket.create_connection(("127.0.0.1", port)) as s:
                s.sendall(b"GET /join HTTP/1.1\r\nHost: x\r\nOrigin: https://evil.example\r\nUpgrade: websocket\r\n"
                          b"Sec-WebSocket-Key: AAAAAAAAAAAAAAAAAAAAAA==\r\n\r\n")
                self.assertIn(b"403", s.recv(200))
        finally:
            page.terminate()
            page.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
