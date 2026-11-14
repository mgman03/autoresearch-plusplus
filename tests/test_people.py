"""People on other machines: the owner invites them with a level (watch, contribute, manage); they join
with the same `arpp connect` line an agent gets and see the project, but what they may change is checked
by the owner's server. Starting and stopping the team stays with the owner.

Run: python3 tests/run.py (all modules in parallel) or python3 -m unittest discover tests
"""
import json
import socket
import subprocess
import sys
import unittest

import test_machines
from test_tasks import REPO

CALL = """
import json, sys
sys.path.insert(0, {repo!r})
from arpp.core import ledger, remote
from arpp.core.util import Fail
remote.load_env()
try:
    c = ledger.client()
    print(json.dumps({{"ok": c.call(*json.loads(sys.argv[1]), **json.loads(sys.argv[2]))}}))
except Fail as e:
    print(json.dumps({{"error": str(e)}}))
"""


class People(test_machines.TwoMachines):
    locals().update({n: None for n in dir(test_machines.TwoMachines) if n.startswith("test_")})   # only this module's tests
    def invite(self, name, level):
        out = self.run_in(self.a, "invite", name, "--level", level)
        code = out.split("Their code:")[1].split()[0]
        self.assertRegex(code, r"^[0-9A-Z]{3}-[0-9A-Z]{3}$")            # short enough to read out
        where = self.tmp / name
        where.mkdir()
        out = self.run_in(where, "connect", f"{code}@127.0.0.1:{self.port}", "--no-launch")
        self.assertIn(f"as {name}", out)
        token = __import__("json").loads((where / ".arpp" / "remote.json").read_text())["token"]
        return where, token

    def call(self, where, op, **args):
        """A request from that machine's console, as the person."""
        p = subprocess.run([sys.executable, "-c", CALL.format(repo=str(REPO)), json.dumps([op]), json.dumps(args)],
                           cwd=where, env=self.env | {"ARPP_ROOT": str(where)}, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout.strip().splitlines()[-1])

    def ask(self, where, *argv):
        return self.call(where, "run", argv=list(argv))

    def test_a_contributor_adds_work_but_doesnt_decide_or_run_the_team(self):
        self.start(git_remote=False)
        pat, _ = self.invite("pat", "contribute")
        self.assertTrue((pat / "arpp.toml").exists())                 # the project's files came over
        self.assertIn("Goal", self.run_in(pat, "status"))             # and the same overview reads there
        hello = self.call(pat, "ping")
        self.assertIn("ok", hello)
        r = self.ask(pat, "--as", "@pat", "post", "hello team")
        self.assertEqual(r["ok"]["code"], 0, r)
        r = self.ask(pat, "--as", "@pat", "task", "add a pow function", "--area", "arithmetic")
        self.assertEqual(r["ok"]["code"], 0, r)
        status = self.lead("status")
        self.assertIn("add a pow function", self.run_in(self.a, "show", "arithmetic") + status)
        feed = self.run_in(self.a, "--as", "lead", "next")              # the message reached the team
        self.assertTrue("hello team (from pat)" in feed or "hello team" in json.dumps(self.call(pat, "events", since=0)))
        for argv, why in ((["accept", "x"], "needs the manage level"), (["launch", "--loop"], "owner"),
                          (["retire", "carol"], "owner"), (["task", "--drop", "1"], "manage level")):
            r = self.ask(pat, *argv)
            self.assertIn(why, r.get("error", ""), (argv, r))
        r = self.call(pat, "append", kind="msg", agent="lead", data={"text": "sneaky"})
        self.assertIn("goes through `run`", r.get("error", ""))       # never the ledger directly
        r = self.call(pat, "shutdown")
        self.assertIn("error", r)
        r = self.ask(pat, "remote", "pat-dev", "--role", "developer")     # an agent of their own
        self.assertEqual(r["ok"]["code"], 0, r)
        listed = {p["name"]: p for p in self.call(pat, "people")["ok"]}  # what consoles show as COLLABORATORS
        self.assertEqual(listed["pat"]["agents"], ["pat-dev"])
        self.assertEqual(listed["pat"]["level"], "contribute")
        self.assertIsNotNone(listed["pat"]["seen"])                     # online: their console asked just now
        self.assertNotIn("digest", json.dumps(listed))                   # no secrets leave the owner's machine
        self.assertNotIn("token", json.dumps(listed))

    def test_a_watcher_changes_nothing_and_can_only_fetch_code(self):
        self.start(git_remote=False)
        wes, token = self.invite("wes", "watch")
        self.assertIn("watch", self.call(wes, "run", argv=["post", "hi"]).get("error", ""))
        self.assertIsInstance(self.call(wes, "windows")["ok"], list)
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:   # pushing code: refused
            f = s.makefile("rwb")
            f.write(json.dumps({"git": "git-receive-pack", "token": token}).encode() + b"\n")
            f.flush()
            self.assertIn("not push", json.loads(f.readline())["error"])

    def test_a_code_works_once_and_is_found_on_this_network(self):
        self.start(git_remote=False)
        out = self.run_in(self.a, "invite", "ann", "--level", "watch")
        code = out.split("Their code:")[1].split()[0]
        where = self.tmp / "ann"
        where.mkdir()
        out = self.run_in(where, "connect", code.lower().replace("-", ""), "--no-launch")   # no address at all
        self.assertIn("as ann", out)
        again = self.tmp / "again"
        again.mkdir()
        out = self.run_in(again, "connect", f"{code}@127.0.0.1:{self.port}", "--no-launch", ok=False)
        self.assertIn("no invitation with that code", out)                 # used up

    def test_a_manager_decides_and_an_invitation_can_be_taken_back(self):
        address, token = self.start(git_remote=False)
        self.connect(address, token)
        self.fix_sub("carol-sub")
        max_, _ = self.invite("max", "manage")
        r = self.ask(max_, "--as", "@max", "accept", "carol-sub", "--reviewed", "checked the diff")
        self.assertEqual(r["ok"]["code"], 0, r)
        self.assertIn("ACCEPTED carol-sub", r["ok"]["out"])
        self.assertIn("max", self.run_in(self.a, "invite"))            # the owner sees who is invited
        self.run_in(self.a, "invite", "--remove", "max")
        self.assertIn("error", self.call(max_, "ping"))               # their token no longer works


if __name__ == "__main__":
    unittest.main()
