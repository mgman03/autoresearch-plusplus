"""`arpp share`: the project as a web page, for people who install nothing.

It runs only while the command runs. The page itself listens on this computer alone; a tunnel (cloudflared)
gives it a public https address. Everyone, also through the tunnel, signs in with a one-time code from
`arpp share NAME`; after that a cookie holds a random token whose hash is in people.json. What a person may
do is their level (see people), checked here for every request and again by people.run_for.
"""
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import link, people, progress
from .config import load_config
from .paths import ROOT, STATE, tmux_session_for
from .util import Fail

COOKIE = "arpp_web"
WRONG_CODES, WINDOW = 20, 600            # wrong codes in this many seconds, then no codes for a while
MAX_BODY = 8000
FEED = 80                                # newest events shown


def windows():
    """The agents whose terminal is open here."""
    try:
        out = subprocess.run(["tmux", "list-windows", "-t", tmux_session_for(ROOT), "-F", "#W"], capture_output=True,
                             text=True, timeout=10).stdout.split()
    except (OSError, subprocess.TimeoutExpired):
        return set()
    return {w.replace("--", "/") for w in out}


def snapshot():
    """Everything the page shows. No session logs, sign-ins or message bodies between single agents."""
    from .commands.watch import Paint, describe
    from .idle import idle_since
    from .ledger import events
    from .models import model_of, pretty
    from .runners import as_running
    from .state import CLOSED, last_eval, lease_holder, outcome, replay, result_text, summary
    cfg, evs = load_config(), events()
    s = replay(evs)
    research = cfg["project"]["kind"] != "tasks"
    sc = progress.score(cfg, s, evs) if research else None
    values = dict(sc["series"]) if sc else {}
    exps = s["experiments"]
    versions = []
    for d in reversed(s["decisions"]):
        if d["kind"] == "rollback":
            versions.append({"version": d["version"], "ts": d["ts"], "rollback": d.get("reason", "") or "rolled back"})
        elif d["kind"] == "accept":
            e = exps.get(d["exp"], {})
            src = [exps[p] for p in e.get("parents") or [] if p in exps] or [e]
            versions.append({"version": d["version"], "ts": d["ts"], "exp": d["exp"], "agent": e.get("agent", "?"),
                             "score": values.get(d["version"]), "gain": d.get("dev_improvement"),
                             "holdout": (d.get("holdout") or {}).get("improvement") if research else None,
                             "why": " + ".join(filter(None, map(summary, src))),
                             "change": " + ".join(filter(None, (x.get("change") for x in src))),
                             "approved": d.get("approvals") or [], "by": d["agent"]})
    agents, up = [], windows()
    for name, a in s["agents"].items():
        work = [e["id"] for e in exps.values() if e["agent"] == name and e["status"] not in CLOSED]
        idle = idle_since(name)
        last = next((e["ts"] for e in reversed(evs) if e.get("agent") == name and e["kind"] != "read"), None)
        agents.append({"name": name, "role": a["role"], "on": pretty(model_of(as_running(cfg, name, name not in up), name)), "work": work,
                       "last": last, "state": "stalled" if name in s["stalled"] else "stopped" if name not in up else "waiting" if idle else "working"})
    p, feed = Paint(False), []
    for ev in reversed(evs):
        if ev["kind"] in ("eval_start", "rebase", "read") or ev["kind"] == "msg" and ev.get("to"):
            continue
        d = describe(ev, p, True)
        if d:
            feed.append({"ts": ev["ts"], "agent": ev["agent"], "mark": d[0] or "", "text": d[2]})
            if len(feed) == FEED:
                break
    ledger = [{"id": e["id"], "agent": e["agent"], "area": e.get("area") or "", "status": e["status"], "ts": e["ts"],
               "result": result_text(last_eval(e) or {}), "idea": summary(e), "change": e.get("change") or "",
               "outcome": outcome(e) if e["evals"] or e["status"] in CLOSED else ""}
              for e in sorted(exps.values(), key=lambda e: e["ts"], reverse=True)]
    return {"project": ROOT.name, "goal": cfg["goal"].get("statement", ""), "accepted": s["accepted"],
            "metric": cfg["metric"]["name"] if research else "", "lower": research and cfg["metric"]["direction"] == "minimize",
            "series": sc["series"] if sc else [], "gain": sc["gain"] if sc else None, "lead": lease_holder(s, cfg),
            "total": progress.total(cfg), "counts": progress.counts(cfg, s), "versions": versions, "agents": agents, "feed": feed, "ledger": ledger,
            "unit": "idea" if research else "task", "now": time.time()}


def note_file():
    return STATE / "share.json"              # while `arpp share` runs with a link: {"url", "pid", "join"}


def shared():
    """What is shared right now ({"url", "pid", "join"}), or None."""
    try:
        note = json.loads(note_file().read_text())
        os.kill(int(note["pid"]), 0)
        return note if note.get("url") else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def ensure_shared(join=False):
    """The public link, started in its own tmux window when there is none yet. join: people invited by link may
    connect their arpp through it, too."""
    note = shared()
    if not note:
        need_cloudflared()
        from .onboarding import tmux_close, tmux_open
        from .paths import ARPP
        session = tmux_session_for(ROOT)
        tmux_close(session, "share")
        tmux_open(session, "share", f"cd {shlex.quote(str(ROOT))} && {ARPP} share")
        end = time.time() + 45
        while not note and time.time() < end:
            time.sleep(0.3)
            note = shared()
        if not note:
            raise Fail("no link came from Cloudflare within 45 s; is this computer online? Try again, or run "
                       "`arpp share` in a terminal to see why")
    if join and not note.get("join"):
        note["join"] = True
        write_note(note)
    return note


def write_note(note):
    part = note_file().with_suffix(".part")
    part.write_text(json.dumps(note))
    part.replace(note_file())


def stop_sharing():
    """End the link. True if there was one."""
    note = shared()
    if note:
        os.kill(int(note["pid"]), signal.SIGTERM)
    return bool(note)


def need_cloudflared():
    if not shutil.which("cloudflared"):
        raise Fail("a public link needs cloudflared on this computer (only here, and no account): "
                   "`brew install cloudflared`. `arpp share --local` shows the page on this computer without it")


class Web(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, arpp_command, write=False):
        self.write = write               # off: the page is read-only, whatever a person's level
        self.arpp_command, self.lock, self.wrong = arpp_command, threading.Lock(), []
        self.shot = (0.0, None)
        self.joined = threading.BoundedSemaphore(200)       # connections through the link at once
        super().__init__(addr, Page)

    def snapshot(self):
        with self.lock:                  # many open pages share one reading
            if time.time() - self.shot[0] > 3:
                self.shot = (time.time(), snapshot())
            return self.shot[1]

    def sign_in(self, code):
        with self.lock:
            self.wrong = [t for t in self.wrong if t > time.time() - WINDOW]
            if len(self.wrong) >= WRONG_CODES:
                raise Fail("Too many wrong codes. Try again in 10 minutes.")
            got = people.web_claim(code)
            if not got:
                self.wrong.append(time.time())
                raise Fail("That code isn't valid. Codes work once, for 24 hours: ask for a new one.")
            return got

    def handle_error(self, request, client_address):
        if not isinstance(sys.exception(), OSError):       # a browser that went away is no news
            traceback.print_exc()


class Page(BaseHTTPRequestHandler):
    timeout = 30
    server_version, sys_version = "arpp", ""

    def token(self):
        try:
            c = SimpleCookie(self.headers.get("Cookie", "")).get(COOKIE)
        except CookieError:
            return ""
        return c.value if c else ""

    def reply(self, code, body, ctype="application/json", nonce="", cookie=None):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("Content-Security-Policy", "default-src 'none'; connect-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'"
                         + (f"; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'" if nonce else ""))
        if cookie is not None:
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
            age = 30 * 86400 if cookie else 0
            self.send_header("Set-Cookie", f"{COOKIE}={cookie}; Path=/; HttpOnly; SameSite=Strict; Max-Age={age}{secure}")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/":
            nonce = secrets.token_urlsafe(16)
            page = Path(__file__).with_name("web.html").read_text().replace("NONCE", nonce)
            return self.reply(200, page, "text/html", nonce)
        if self.path == link.PATH:
            return self.join()
        if self.path != "/api/state":
            return self.reply(404, {"error": "not found"})
        who = people.web_person(self.token())
        if not who:
            return self.reply(401, {"error": "sign in"})
        level = people.level_of("@" + who) if self.server.write else "watch"
        try:
            self.reply(200, {**self.server.snapshot(), "me": who, "level": level,
                             "can": [c for c in ("post", "idea", "task") if people.may(level, c)]})
        except Fail as e:
            self.reply(503, {"error": str(e)})

    def join(self):
        """Another person's arpp: its bytes go to the arpp server's port here, which checks who it is."""
        from .remote import listen_port
        key = self.headers.get("Sec-WebSocket-Key", "")
        port = listen_port(load_config())
        # a browser always says which site it comes from; arpp never does
        if not (shared() or {}).get("join") or not port or self.headers.get("Origin"):
            return self.reply(403, {"error": "not open for joining"})
        if self.headers.get("Upgrade", "").lower() != "websocket" or not 16 <= len(key) <= 64:
            return self.reply(400, {"error": "bad request"})
        if not self.server.joined.acquire(blocking=False):
            return self.reply(503, {"error": "too many connections"})
        try:
            try:
                plain = socket.create_connection(("127.0.0.1", port), timeout=5)
            except OSError:
                return self.reply(503, {"error": "the project's server isn't running"})
            self.close_connection = True
            self.connection.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                                     f"Sec-WebSocket-Accept: {link.accept_key(key)}\r\n\r\n").encode())
            link.relay(self.connection, plain, client=False)
        finally:
            self.server.joined.release()

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            size = -1
        # The header can't be sent from another website without asking first, which this server never allows.
        if not 0 <= size <= MAX_BODY or self.headers.get("X-Arpp") != "1":
            self.close_connection = True
            return self.reply(400, {"error": "bad request"})
        try:
            body = json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self.reply(400, {"error": "bad request"})
        try:
            if self.path == "/api/login":
                name, token = self.server.sign_in(str(body.get("code", "")))
                return self.reply(200, {"name": name}, cookie=token)
            who = people.web_person(self.token())
            if not who:
                return self.reply(401, {"error": "sign in"})
            if self.path == "/api/logout":
                with self.server.lock:
                    people.web_logout(self.token())
                return self.reply(200, {}, cookie="")
            if self.path != "/api/send":
                return self.reply(404, {"error": "not found"})
            if not self.server.write:
                return self.reply(403, {"error": "this page is read-only"})
            what, text = body.get("what"), " ".join(str(body.get("text", "")).split()).lstrip("-– ")[:2000]
            if what not in ("post", "idea", "task") or not text:
                return self.reply(400, {"error": "Write something first."})
            argv = [what, text]                       # one argument, never an option
            r = people.run_for("@" + who, argv, self.server.arpp_command)
            self.server.shot = (0.0, None)
            self.reply(200 if not r["code"] else 400, {} if not r["code"] else {"error": r["out"].strip()[-300:]})
        except Fail as e:
            self.reply(403, {"error": str(e)})

    def log_message(self, *args):
        pass


def own_address():
    """This computer's address on its network (nothing is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            raise Fail("this computer isn't on a network") from None


def share(cfg, port=0, local=False, wifi=False, write=False):
    from .remote import arpp_command
    if not local and not wifi:
        need_cloudflared()
        if shared():
            raise Fail(f"already shared: {shared()['url']}  (`arpp share --stop` ends that link)")
    host = own_address() if wifi else "127.0.0.1"
    web = Web((host, port), arpp_command, write)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    here = f"http://{host}:{web.server_address[1]}"
    tunnel, url = None, None

    def stop(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)       # its terminal was closed: the link ends too
    try:
        if local or wifi:
            print(f"The page: {here}" + ("  (for devices on the same network)" if wifi else ""), flush=True)
        else:
            print("Asking Cloudflare for a link …", flush=True)
            tunnel = subprocess.Popen(["cloudflared", "tunnel", "--no-autoupdate", "--url", here], text=True,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            for line in tunnel.stderr:
                m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
                if m:
                    url = m[0]
                    break
            if not url:
                raise Fail("cloudflared ended without giving a link; try again in a minute")
            threading.Thread(target=lambda: [None for _ in tunnel.stderr], daemon=True).start()
            write_note({"url": url, "pid": os.getpid(), "join": False})
            print(f"The link: {url}\nA new link every time you start this.", flush=True)
        print("Anyone who opens it needs a code: `arpp share NAME --level watch|contribute|manage`.\n"
              "Ctrl-C stops sharing.", flush=True)
        if tunnel:
            tunnel.wait()
            raise Fail("the link stopped working (cloudflared ended): start `arpp share` again")
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        print("\nNot shared any more.")
    finally:
        if url and (shared() or {}).get("pid") == os.getpid():
            note_file().unlink(missing_ok=True)
        web.shutdown()
        if tunnel:
            tunnel.terminate()
