"""`arpp share`: the web page for people who install nothing. Nobody sees or changes anything without a
code, a code works once, and a person's level decides what the page may do.

Run: python3 tests/run.py (all modules in parallel) or python3 -m unittest discover tests
"""
import http.client
import json
import re
import signal
import subprocess
import sys

import test_server


class Web(test_server.ServerCombine):
    FLAGS = ["--write"]

    locals().update({n: None for n in dir(test_server.ServerCombine) if n.startswith("test_")})   # only this module's tests

    def setUp(self):
        super().setUp()
        self.share = subprocess.Popen([sys.executable, "arpp.py", "share", "--local", *self.FLAGS], cwd=self.dir, text=True,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.web = int(re.search(r":(\d+)$", self.share.stdout.readline().strip())[1])

    def tearDown(self):
        self.share.send_signal(signal.SIGTERM)
        self.share.wait(timeout=10)
        self.share.stdout.close()
        super().tearDown()

    def call(self, path, body=None, cookie="", headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.web, timeout=60)
        h = {"Cookie": cookie, **({"X-Arpp": "1"} if body is not None else {}), **(headers or {})}
        c.request("POST" if body is not None else "GET", path, None if body is None else json.dumps(body),
                  {k: v for k, v in h.items() if v})
        r = c.getresponse()
        data = r.read().decode()
        c.close()
        return r.status, json.loads(data) if data.startswith("{") else data, r

    def code(self, name, level):
        out = subprocess.run([sys.executable, "arpp.py", "share", name, "--level", level], cwd=self.dir,
                             capture_output=True, text=True, check=True).stdout
        return re.search(r"code:\s+(\S+)", out)[1]

    def sign_in(self, name, level):
        st, _, r = self.call("/api/login", {"code": self.code(name, level).lower()})
        self.assertEqual(st, 200)
        full = r.getheader("Set-Cookie")
        self.assertIn("HttpOnly", full)
        self.assertIn("SameSite=Strict", full)
        return full.split(";")[0]

    def test_nothing_without_a_code(self):
        self.arpp("alice", "post", "a secret plan")
        st, page, r = self.call("/")
        self.assertEqual(st, 200)
        self.assertNotIn("secret plan", page)
        self.assertNotIn("NONCE", page)
        self.assertIn("default-src 'none'", r.getheader("Content-Security-Policy"))
        for cookie in ("", "arpp_web=", "arpp_web=guess"):
            self.assertEqual(self.call("/api/state", cookie=cookie)[0], 401)
            self.assertEqual(self.call("/api/send", {"what": "post", "text": "hi"}, cookie)[0], 401)
        for path in ("/status.txt", "/events", "/.arpp/people.json", "/../arpp.toml"):
            self.assertEqual(self.call(path)[0], 404)

    def test_a_code_works_once_and_removing_the_person_ends_it(self):
        code = self.code("pat", "watch")
        self.assertEqual(self.call("/api/login", {"code": code})[0], 200)
        self.assertEqual(self.call("/api/login", {"code": code})[0], 403)
        cookie = self.sign_in("pat", "watch")
        st, d, _ = self.call("/api/state", cookie=cookie)
        self.assertEqual((st, d["me"], d["level"], d["can"], d["accepted"]), (200, "pat", "watch", [], "v0"))
        subprocess.run([sys.executable, "arpp.py", "invite", "--remove", "pat"], cwd=self.dir, check=True, capture_output=True)
        self.assertEqual(self.call("/api/state", cookie=cookie)[0], 401)

    def test_the_level_decides_and_text_is_never_an_option(self):
        watch, helper = self.sign_in("pat", "watch"), self.sign_in("kim", "contribute")
        self.assertEqual(self.call("/api/send", {"what": "post", "text": "hi"}, watch)[0], 403)
        self.assertEqual(self.call("/api/send", {"what": "accept", "text": "x"}, helper)[0], 400)
        self.assertEqual(self.call("/api/send", {"what": "post", "text": "--to alice look"}, helper)[0], 200)
        self.assertEqual(self.ledger_events()[-1]["text"], "to alice look (from kim)")
        self.assertEqual(self.call("/api/send", {"what": "idea", "text": "try hubs"}, helper)[0], 200)
        st, d, _ = self.call("/api/state", cookie=helper)
        self.assertTrue(any("look (from kim)" in f["text"] for f in d["feed"]))
        # another website can't send for a signed-in person
        self.assertEqual(self.call("/api/send", {"what": "post", "text": "x"}, helper, {"X-Arpp": ""})[0], 400)
        self.assertEqual(self.call("/api/logout", {}, helper)[0], 200)
        self.assertEqual(self.call("/api/state", cookie=helper)[0], 401)

    def test_guessing_codes_stops(self):
        for _ in range(20):
            self.assertEqual(self.call("/api/login", {"code": "AAA-AAA"})[0], 403)
        self.assertIn("Too many", self.call("/api/login", {"code": self.code("pat", "watch")})[1]["error"])


class ReadOnlyByDefault(Web):
    FLAGS = []
    locals().update({n: None for n in dir(Web) if n.startswith("test_")})      # those run once, above

    def test_nobody_can_send_whatever_their_level(self):
        boss = self.sign_in("boss", "manage")
        st, d, _ = self.call("/api/state", None, boss)
        self.assertEqual((st, d["level"], d["can"]), (200, "watch", []))
        self.assertEqual(self.call("/api/send", {"what": "post", "text": "hi"}, boss)[0], 403)
