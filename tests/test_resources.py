"""Tests agents hand in (arpp run): settings, who may, limits, and real runs here and over a pretended ssh, Slurm and gcloud."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TOML = """[project]
kind = "tasks"

[goal]
statement = "test"   # a remark that must stay
target = "src"

[check]
command = "true"

[[agents]]
name = "alice"
role = "developer"
runtime = "manual"

[[agents]]
name = "bob"
role = "developer"
runtime = "manual"
"""
FAKES = {
    # ssh HOST SCRIPT: runs it here, in a folder of its own
    "ssh": '#!/bin/bash\nfor x; do :; done\n[ -f "$FAKE/down" ] && { echo unreachable >&2; exit 255; }\ncd "$FAKE/there" && exec bash -c "$x"\n',
    "setsid": f'#!{sys.executable}\nimport os,sys\nif os.getpid()!=os.getpgrp(): os.setsid()\nos.execvp(sys.argv[1],sys.argv[1:])\n',
    "timeout": f'#!{sys.executable}\nimport subprocess,sys\np=subprocess.Popen(sys.argv[4:])\ntry: sys.exit(p.wait(float(sys.argv[3])))\nexcept subprocess.TimeoutExpired: p.kill(); sys.exit(124)\n',
    "sbatch": '#!/bin/bash\ncp "$2" "$FAKE/job.sh"; (setsid bash "$2" > /dev/null 2>&1 < /dev/null & echo $! > "$FAKE/jobpid"); echo "77;cluster"\n',
    "squeue": '#!/bin/bash\nkill -0 $(cat "$FAKE/jobpid") 2>/dev/null && echo RUNNING\nexit 0\n',
    "scancel": '#!/bin/bash\necho "$1" > "$FAKE/cancelled"; kill -- -$(cat "$FAKE/jobpid")\n',
    "pkill": '#!/bin/bash\nkill $1 -- -$3\n',
    "gcloud": '#!/bin/bash\necho "$*" | head -1 >> "$FAKE/gcloud.log"\nif [ "$2" = ssh ]; then cd "$FAKE/there"; '
              'while [ "$1" != --command ]; do shift; done; exec bash -c "$2"; fi\n[ -f "$FAKE/nomachine" ] && { echo "ERROR: Quota exceeded" >&2; exit 1; }\nexit 0\n',
}


class Resources(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="arpp-res-")).resolve()
        self.p = self.dir / "project"
        self.fake = self.dir / "fake"
        (self.fake / "there").mkdir(parents=True)
        (self.fake / "bin").mkdir()
        for n, text in FAKES.items():
            (self.fake / "bin" / n).write_text(text)
            (self.fake / "bin" / n).chmod(0o755)
        (self.p / ".arpp").mkdir(parents=True)
        (self.p / "arpp.toml").write_text(TOML)
        self.procs = []
        self.log = open(self.dir / "runner.log", "a")
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith("ARPP")}, "ARPP_ROOT": str(self.p), "ARPP_HOME": str(self.dir / "home"),
                    "ARPP_RUN_POLL": "0.3", "ARPP_NO_INSTALL": "1", "PYTHONPATH": str(REPO), "FAKE": str(self.fake),
                    "PATH": f"{self.fake / 'bin'}:{os.environ['PATH']}"}

    def tearDown(self):
        for p in self.procs:
            p.kill()
            p.wait()
        self.log.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def py(self, code, fails=False):
        p = subprocess.run([sys.executable, "-c", "from arpp.core import resources as R\nfrom arpp.core.config import load_config as C\n" + code],
                           cwd=self.p, env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode != 0, fails, p.stdout + p.stderr)
        return p.stdout.strip() if not fails else p.stderr.strip().splitlines()[-1]

    def place(self, name="here", agents=("alice",), **r):
        r = {"kind": "local", "agents": list(agents), "battery": 0, **r}
        if r["kind"] != "local":
            r.pop("battery")
        self.py(f"R.write({name!r}, {r!r})")

    def folder(self, script, name="t1"):
        d = self.p / "work" / "alice" / name
        d.mkdir(parents=True)
        (d / "run.sh").write_text(script)
        return d

    def hand(self, folder, agent="alice", **kw):
        return json.loads(self.py(f"import json; print(json.dumps(R.hand_in(C(), {agent!r}, {str(folder)!r}, **{kw!r})))"))["id"]

    def runner(self):
        p = subprocess.Popen([sys.executable, "-c", "from arpp.core import resources as R; R.cmd_runner(None, __import__('arpp.core.config').core.config.load_config())"],
                             cwd=self.p, env=self.env, stdout=self.log, stderr=subprocess.STDOUT)
        self.procs.append(p)
        return p

    def run_of(self, rid):
        return json.loads((self.p / ".arpp/runs" / rid / "run.json").read_text())

    def until(self, rid, *states, secs=40):
        end = time.time() + secs
        while time.time() < end:
            if self.run_of(rid)["state"] in states:
                return self.run_of(rid)
            time.sleep(0.1)
        self.fail(f"{self.run_of(rid)}\n{(self.dir / 'runner.log').read_text()}")

    def out(self, rid, name):
        return (self.p / ".arpp/runs" / rid / "out" / name).read_text()

    def test_settings_keep_the_rest_of_the_file(self):
        self.place("here")
        self.place("uni", kind="slurm", host="cluster", options="--account=x --gpus=2080ti:1")
        self.place("here", agents=("alice", "bob"), cores=3)
        text = (self.p / "arpp.toml").read_text()
        self.assertIn("# a remark that must stay", text)
        self.assertEqual(text.count("[resources.here]"), 1)
        self.assertEqual(self.py("c=C(); print(c['resources']['here']['cores'], [a['name'] for a in c['agents']], list(R.allowed(c,'bob')), list(R.allowed(c,'alice/sub')))"),
                         "3 ['alice', 'bob'] ['here'] ['here', 'uni']")
        self.py("R.write('here', None)")
        self.assertNotIn("resources.here", (self.p / "arpp.toml").read_text())
        for bad in ("{'kind':'ssh','host':'-oProxyCommand=x'}", "{'kind':'ssh','host':'a;b'}", "{'kind':'moon'}", "{'kind':'local','cores':0}",
                    "{'kind':'gcloud','project':'p','price':0}", "{'kind':'slurm','host':'h','options':'--x=$(id)'}", "{'kind':'local','agents':'alice'}"):
            before = (self.p / "arpp.toml").read_text()
            self.assertIn("Fail", self.py(f"R.write('bad', {bad})", fails=True))
            self.assertEqual((self.p / "arpp.toml").read_text(), before)

    def test_off_by_default_and_limits_at_hand_in(self):
        d = self.folder("true")
        self.assertIn("may not use any", self.py(f"R.hand_in(C(), 'alice', {str(d)!r})", fails=True))
        self.place("here", cores=2, hours=1)
        for agent, kw, why in (("bob", "", "may not use any"), ("alice", "cores=3", "too big"), ("alice", "hours=2", "too big"),
                               ("alice", "on='uni'", "may not use 'uni'"), ("alice", "cores=0", "must be")):
            self.assertIn(why, self.py(f"R.hand_in(C(), {agent!r}, {str(d)!r}, {kw})", fails=True))
        self.assertIn("inside the project", self.py("R.hand_in(C(), 'alice', '/etc')", fails=True))
        self.assertIn("run.sh", self.py(f"R.hand_in(C(), 'alice', {str(d.parent)!r})", fails=True))
        (self.dir / "secret").write_text("s")
        (d / "link").symlink_to(self.dir / "secret")
        (d / "up").symlink_to(self.dir)
        rid = self.hand(d)
        self.assertEqual([p.name for p in (self.p / ".arpp/runs" / rid / "files").iterdir()], ["run.sh"])
        self.assertIn("alice", self.py("print(R.line_for(C(), 'alice'))"))
        self.assertEqual(self.py("print(R.line_for(C(), 'bob'))"), "")

    def test_runs_here_shut_into_its_folder(self):
        if not json.loads(self.py("import json; print(json.dumps(bool(R.Here.box('/'))))")):
            self.skipTest("no sandbox on this computer")
        self.place("here", cores=2)
        home = Path.home()
        ok = self.hand(self.folder(f"echo fine > out/a; ls {home} > out/home 2>&1 && echo open > out/leak; echo x > {self.dir}/outside && echo open > out/leak2; "
                                   "echo \"[$ARPP_TOKEN$FAKE]\" > out/env; python3 -c \"import socket; socket.create_connection(('1.1.1.1', 53), 2)\" && echo open > out/net; true\n"))
        bad = self.hand(self.folder("echo half > out/h; exit 3", "t2"))
        long = self.hand(self.folder("echo on > out/o; sleep 60", "t3"), hours=0.0006)
        stop = self.hand(self.folder("echo on > out/o; sleep 60", "t4"))
        self.runner()
        self.until(ok, "done")
        self.assertEqual(self.out(ok, "a"), "fine\n")
        self.assertEqual(self.out(ok, "env"), "[]\n")
        for leak in ("leak", "leak2", "net"):
            self.assertFalse((self.p / ".arpp/runs" / ok / "out" / leak).exists(), leak)
        self.assertIn("ended with 3", self.until(bad, "failed")["why"])
        self.assertEqual(self.out(bad, "h"), "half\n")
        self.assertIn("longer than", self.until(long, "failed")["why"])
        self.until(stop, "running")
        (self.p / ".arpp/runs" / stop / "stop").touch()
        self.until(stop, "stopped")
        self.assertFalse((self.p / ".arpp/runs" / stop / "box").exists())

    def test_ssh_side_by_side_restart_and_away(self):
        self.place("other", kind="ssh", host="box", cores=2)
        self.env["FAKE"] = str(self.fake)
        ids = [self.hand(self.folder(f"echo {i} > out/r; while [ ! -f {self.fake}/go ]; do sleep 0.1; done; echo end >> out/r", f"t{i}")) for i in range(3)]
        first = self.runner()
        self.until(ids[0], "running")
        self.until(ids[1], "running")
        time.sleep(1)
        self.assertEqual(self.run_of(ids[2])["state"], "waiting")
        self.assertIn("no cores free", self.run_of(ids[2])["wait"])
        first.kill()
        first.wait()
        self.runner()                                              # takes the running tests over
        (self.fake / "down").touch()                               # and waits while the place is away
        time.sleep(1.5)
        self.assertEqual(self.run_of(ids[0])["state"], "running")
        (self.fake / "down").unlink()
        (self.fake / "go").touch()
        for i, rid in enumerate(ids):
            self.until(rid, "done")
            self.assertEqual(self.out(rid, "r"), f"{i}\nend\n")
        self.assertEqual(list((self.fake / "there/arpp-runs").iterdir()), [])

    def test_slurm(self):
        self.place("uni", kind="slurm", host="cluster", cores=4, options="--account=x", total_hours=3)
        a = self.hand(self.folder("echo hi > out/r; sleep 1"), cores=4, hours=2)
        b = self.hand(self.folder("sleep 60", "t2"), cores=1, hours=2)
        self.runner()
        self.until(a, "done")
        self.assertEqual(self.out(a, "r"), "hi\n")
        job = (self.fake / "job.sh").read_text()
        for x in ("--account=x", "--cpus-per-task=4", "--time=120"):
            self.assertIn(x, job)
        self.until(b, "running")
        self.assertGreater(self.run_of(a)["began"], 0)
        c = self.hand(self.folder("true", "t3"), hours=2)
        time.sleep(1)
        self.assertEqual(self.run_of(c)["state"], "waiting")
        (self.p / ".arpp/runs" / b / "stop").touch()
        self.until(b, "stopped")
        self.assertEqual((self.fake / "cancelled").read_text(), "77\n")

    def test_cloud_machine_and_its_spending_limit(self):
        self.place("google", kind="gcloud", project="p-1", price=1.0, limit=3.0, setup="true")
        a = self.hand(self.folder("echo hi > out/r"), hours=2)
        self.runner()
        self.until(a, "done")
        log = (self.fake / "gcloud.log").read_text()
        self.assertEqual(log.count("instances create"), 1)
        self.assertIn("--max-run-duration=10", log)               # 3 dollars at 1 a hour: at most 3 hours, then Google ends it
        self.assertIn("--instance-termination-action=DELETE", log)
        m = json.loads((self.p / ".arpp/runs/machines.json").read_text())
        m["google"][0].update(gone=time.time(), at=time.time() - 3600)          # an hour used: 2 dollars left
        (self.p / ".arpp/runs/machines.json").write_text(json.dumps(m))
        b = self.hand(self.folder("true", "t2"), hours=2)
        time.sleep(1.2)
        self.assertEqual(self.run_of(b)["wait"], "google: its spending limit is reached")
        c = self.hand(self.folder("true", "t3"), hours=1)
        self.until(c, "done")
        self.py("R.write('google', None)")                        # taken out: its machine is deleted
        end = time.time() + 15
        while "instances delete" not in (self.fake / "gcloud.log").read_text() and time.time() < end:
            time.sleep(0.2)
        self.assertIn("instances delete", (self.fake / "gcloud.log").read_text())
        self.assertIn("no longer", self.until(b, "failed")["why"])

    def test_a_machine_google_refuses(self):
        self.place("google", kind="gcloud", project="p-1", setup="true")
        (self.fake / "nomachine").touch()
        a = self.hand(self.folder("true"))
        self.runner()
        end = time.time() + 15
        while "Quota" not in self.run_of(a).get("wait", "") and time.time() < end:
            time.sleep(0.1)
        self.assertIn("Quota", self.run_of(a)["wait"])              # it waits for a machine, and says why


if __name__ == "__main__":
    unittest.main()
