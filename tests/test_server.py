"""`arpp serve`: the combination tests again, with every command going through a live server,
plus what only a server does (waking waiters, releasing a dead client's lock, the dashboard).

Run: python3 tests/run.py (all modules in parallel) or python3 -m unittest discover tests
"""
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request

import test_combine


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ServerCombine(test_combine.Combine):
    def setUp(self, auto=False):
        super().setUp(auto)
        self.port = free_port()
        self.start_server()

    def start_server(self):
        self.log = open(self.dir / "server.log", "a")
        self.server = subprocess.Popen([sys.executable, "arpp.py", "serve", "--port", str(self.port)], cwd=self.dir,
                                       stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(100):
            if (self.dir / ".arpp/server.sock").exists() and self.requests() is not None:
                return
            time.sleep(0.05)
        self.fail("arpp serve did not start: " + (self.dir / "server.log").read_text())

    def tearDown(self):
        if self.server.poll() is None:
            self.server.send_signal(signal.SIGTERM)
            self.server.wait(timeout=10)
        self.log.close()
        super().tearDown()

    def requests(self):
        """How many requests the server has answered, or None if it is not answering."""
        try:
            with socket.socket(socket.AF_UNIX) as s:
                s.connect(str(self.dir / ".arpp/server.sock"))
                s.sendall(b'{"op": "ping"}\n')
                with s.makefile() as f:
                    return json.loads(f.readline())["result"]["requests"]
        except (OSError, ValueError):
            return None

    def ledger_events(self):
        return [json.loads(l) for l in (self.dir / ".arpp/ledger.jsonl").read_text().splitlines() if l.strip()]

    def chain_breaks(self):
        return subprocess.run([sys.executable, "-c", "from arpp.core import ledger; print(ledger.file_verify_chain())"],
                              cwd=self.dir, capture_output=True, text=True, check=True).stdout.strip()

    def test_agents_on_other_machines_connect_over_tcp_with_a_token(self):
        self.server.send_signal(signal.SIGTERM)
        self.server.wait(timeout=10)
        self.log.close()
        tcp = free_port()
        self.log = open(self.dir / "server.log", "a")
        self.server = subprocess.Popen([sys.executable, "arpp.py", "serve", "--port", "0", "--listen", f"127.0.0.1:{tcp}"],
                                       cwd=self.dir, stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(100):
            if self.requests() is not None:
                break
            time.sleep(0.05)
        out = subprocess.run([sys.executable, "arpp.py", "remote", "alice"], cwd=self.dir, capture_output=True,
                             text=True, check=True, env={k: v for k, v in os.environ.items() if k != "ARPP_TOKEN"}).stdout
        token = out.split("arpp connect ")[1].split()[1]
        far = {**os.environ, "ARPP_SERVER": f"127.0.0.1:{tcp}", "ARPP_TOKEN": token, "ARPP_AGENT": "alice"}
        before = self.requests()
        run = subprocess.run([sys.executable, "arpp.py", "post", "from afar"], cwd=self.dir, env=far,
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.ledger_events()[-1]["text"], "from afar")
        self.assertGreater(self.requests(), before + 2)

        def ask(*reqs):
            with socket.create_connection(("127.0.0.1", tcp)) as s, s.makefile("rw") as f:
                out = []
                for r in reqs:
                    f.write(json.dumps(r) + "\n")
                    f.flush()
                    out.append(json.loads(f.readline()))
                return out
        self.assertIn("present your ARPP_TOKEN", ask({"op": "events"})[0]["error"])
        self.assertIn("not valid", ask({"op": "hello", "token": "guess"})[0]["error"])
        hello, as_bob, stop = ask({"op": "hello", "token": token},
                                  {"op": "append", "kind": "msg", "agent": "bob", "data": {"text": "x"}},
                                  {"op": "shutdown"})
        self.assertEqual(hello["result"]["agent"], "alice")
        self.assertIn("you are alice", as_bob["error"])
        self.assertIn("only be stopped from its own machine", stop["error"])
        # an unreachable server is an error, never a silent switch to the (maybe unlockable) file
        gone = subprocess.run([sys.executable, "arpp.py", "post", "lost"], cwd=self.dir, capture_output=True, text=True,
                              env={**far, "ARPP_SERVER": f"127.0.0.1:{free_port()}"})
        self.assertNotEqual(gone.returncode, 0)
        self.assertIn("can't reach arpp serve", gone.stderr)
        # a newcomer is joined by `remote`, since an agent holding a token can't join by itself
        out = subprocess.run([sys.executable, "arpp.py", "remote", "carol"], cwd=self.dir, capture_output=True,
                             text=True, env={k: v for k, v in os.environ.items() if k != "ARPP_TOKEN"})
        self.assertIn("carol joined as", out.stdout, out.stderr)
        carol = {**far, "ARPP_AGENT": "carol", "ARPP_TOKEN": out.stdout.split("arpp connect ")[1].split()[1]}
        run = subprocess.run([sys.executable, "arpp.py", "post", "hi from carol"], cwd=self.dir, env=carol,
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_commands_go_through_the_server(self):
        before = self.requests()
        self.arpp("alice", "post", "hello")
        self.assertGreater(self.requests(), before + 2)
        self.assertEqual(self.ledger_events()[-1]["text"], "hello")

    def test_concurrent_writers_keep_the_ledger_intact(self):
        procs = [subprocess.Popen([sys.executable, "arpp.py", "--as", ("alice", "bob")[i % 2], "post", f"m{i}"],
                                  cwd=self.dir, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
                 for i in range(12)]
        for p in procs:
            self.assertEqual(p.wait(timeout=60), 0, p.stderr.read())
            p.stderr.close()
        texts = {e.get("text") for e in self.ledger_events() if e["kind"] == "msg"}
        self.assertTrue({f"m{i}" for i in range(12)} <= texts)
        self.assertEqual(self.chain_breaks(), "[]")

    def test_commands_fall_back_to_the_file_when_the_server_dies(self):
        self.server.kill()                                     # leaves a stale socket behind
        self.server.wait()
        self.log.close()
        self.assertTrue((self.dir / ".arpp/server.sock").exists())
        self.arpp("alice", "post", "still works")
        self.assertEqual(self.ledger_events()[-1]["text"], "still works")
        self.start_server()                                    # and a new server picks up from there
        self.assertIn("still works", self.arpp("bob", "status"))

    def test_wait_wakes_up_as_soon_as_something_arrives(self):
        self.arpp("alice", "wait", "--max", "0")               # sets the marker
        waiting = subprocess.Popen([sys.executable, "arpp.py", "--as", "alice", "wait", "--max", "60"],
                                   cwd=self.dir, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        time.sleep(1)
        t = time.time()
        self.arpp("bob", "post", "--to", "alice", "look at fa")
        waiting.wait(timeout=20)
        self.assertLess(time.time() - t, 3)

    def test_a_dead_clients_lock_is_released(self):
        holder = subprocess.Popen([sys.executable, "-c", "from arpp.core import ledger; import time\n"
                                   "with ledger.locked():\n    print('locked', flush=True); time.sleep(60)"],
                                  cwd=self.dir, stdout=subprocess.PIPE, text=True)
        self.assertEqual(holder.stdout.readline().strip(), "locked")
        holder.kill()
        holder.wait()
        holder.stdout.close()
        t = time.time()
        self.arpp("bob", "post", "after the crash")
        self.assertLess(time.time() - t, 5)

    def test_dashboard_shows_the_status(self):
        self.arpp("alice", "post", "visible on the dashboard")
        page = urllib.request.urlopen(f"http://127.0.0.1:{self.port}/", timeout=10).read().decode()
        self.assertIn("# Status", page)
        self.assertIn("refresh", page)
        text = urllib.request.urlopen(f"http://127.0.0.1:{self.port}/status.txt", timeout=10).read().decode()
        self.assertIn("Accepted: **v0**", text)
        evs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{self.port}/events?since=0", timeout=10).read())
        self.assertEqual(evs[0]["kind"], "init")
        self.assertEqual(evs[-1]["text"], "visible on the dashboard")

    def test_agents_cannot_stop_or_start_the_server(self):
        env = {**os.environ, "ARPP_TOKEN": "x"}
        p = subprocess.run([sys.executable, "arpp.py", "serve", "--stop"], cwd=self.dir, env=env,
                           capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIsNotNone(self.requests())                  # still running
