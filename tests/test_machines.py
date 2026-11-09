"""Agents on two "machines" that share nothing but a git remote and the server's TCP port: the
ledger goes through `arpp serve --listen`, the code through [git] remote.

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

from test_tasks import CALC, CONFIG, REPO, TESTS


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TwoMachines(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.remote = self.tmp / "code.git"
        subprocess.run(["git", "init", "--bare", "--quiet", str(self.remote)], check=True)
        self.a, self.b = self.tmp / "a", self.tmp / "b"            # the lead's machine and carol's
        self.port = free_port()
        config = CONFIG + f'[git]\nremote = "{self.remote}"\n[server]\nlisten = "127.0.0.1:{self.port}"\n'
        for d in (self.a, self.b):
            d.mkdir()
            shutil.copy(REPO / "arpp.py", d)
            shutil.copytree(REPO / "arpp", d / "arpp", ignore=shutil.ignore_patterns("__pycache__"))
            (d / "arpp.toml").write_text(config)
        (self.a / "src").mkdir()
        (self.a / "src" / "calc.py").write_text(CALC)
        (self.a / "src" / "test_calc.py").write_text(TESTS)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("ARPP_")}
        self.run_in(self.a, "--as", "lead", "init")
        self.log = open(self.tmp / "server.log", "w")
        self.server = subprocess.Popen([sys.executable, "arpp.py", "serve", "--port", "0"], cwd=self.a, env=self.env,
                                       stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(100):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", self.port)) == 0:
                    break
            time.sleep(0.05)
        out = self.run_in(self.a, "remote", "carol", "--role", "developer")
        self.carol = {**self.env, "ARPP_ROOT": str(self.b), "ARPP_AGENT": "carol",
                      "ARPP_SERVER": f"127.0.0.1:{self.port}", "ARPP_TOKEN": out.split("ARPP_TOKEN=")[1].split()[0]}

    def tearDown(self):
        self.server.send_signal(signal.SIGTERM)
        self.server.wait(timeout=10)
        self.log.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_in(self, where, *args, env=None, ok=True):
        p = subprocess.run([sys.executable, "arpp.py", *args], cwd=where, env=env or self.env,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode == 0, ok, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def carol_does(self, *args, ok=True):
        return self.run_in(self.b, *args, env=self.carol, ok=ok)

    def test_code_moves_through_git_and_the_ledger_through_the_server(self):
        self.assertFalse((self.b / ".arpp").exists())
        self.carol_does("start", "carol-sub", "--title", "fix sub", "--area", "arithmetic")
        calc = self.b / "work" / "carol" / "calc.py"                  # her workspace, made here from v0 via git
        calc.write_text(calc.read_text().replace("return a + b\n", "return a - b\n").replace(
            "def add(a, b):\n    return a - b", "def add(a, b):\n    return a + b"))
        self.assertIn("passing", self.carol_does("check", "carol-sub"))          # the check ran on her machine
        self.assertFalse((self.a / ".arpp" / "candidates" / "carol-sub-r1").exists())
        self.carol_does("handoff", "carol-sub", "--to", "lead", "sub subtracts")
        self.assertIn("ACCEPTED carol-sub as v1", self.run_in(self.a, "--as", "lead", "accept", "carol-sub"))
        self.assertIn("return a - b", (self.a / ".arpp" / "versions" / "v1" / "calc.py").read_text())
        # and the new version reaches her machine the same way
        self.assertIn("v1", self.carol_does("status"))
        self.carol_does("start", "carol-mul", "--title", "add mul", "--area", "features")
        self.assertIn("return a - b", (self.b / ".arpp" / "versions" / "v1" / "calc.py").read_text())
        tags = subprocess.run(["git", "--git-dir", str(self.remote), "tag"], capture_output=True, text=True).stdout
        self.assertEqual(tags.split(), ["v0", "v1"])

    def test_an_agent_without_the_code_is_told_how_to_get_it(self):
        (self.b / "arpp.toml").write_text((self.b / "arpp.toml").read_text().replace(f'remote = "{self.remote}"',
                                                                                      'remote = ""'))
        self.assertIn("set [git] remote", self.carol_does("status", ok=False))


if __name__ == "__main__":
    unittest.main()
