"""`arpp serve`: one process that owns the ledger, plus a read-only dashboard.

Commands find the server through a unix socket (paths.SERVER_SOCK) and send it the ledger
operations they would otherwise do on the file: read events, append, take the lock, wait for
something new. Requests and replies are single JSON lines. A lock is held on its own
connection and released when that connection closes, so a killed agent never leaves the
ledger locked. The server takes the same flock as file-mode commands, so both work at once.

The dashboard (http://127.0.0.1:<port>/, [server] port) shows `arpp status`, refreshed every
few seconds; /status.txt is the same as text and /events?since=<byte offset> the raw events.
It binds to localhost only and changes nothing.

With --listen HOST:PORT ([server] listen) the server also takes TCP connections, for agents
on other machines: every ledger write then goes through this one process. Their code moves
either through a shared directory (NFS, SMB: no flock needed, since only the server writes the
ledger) or through a git remote ([git] remote, see history.py). Such a connection must first
present an agent's token (`arpp remote NAME` issues one) and can then only append as that agent
or its sub-agents, and can't stop the server. The traffic is not encrypted: use it on a trusted
network, through an SSH tunnel or through a link (`arpp invite NAME --link`, see link.py).
"""
import bisect
import contextlib
import fcntl
import html
import json
import os
import signal
import socketserver
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import ledger
from .config import load_config
from .paths import LEDGER, LOCK, SERVER_SOCK, STATE
from .util import Fail


class Ledger:
    """The ledger file with a parsed, incrementally refreshed cache of its events."""

    def __init__(self):
        self.mutex = threading.Lock()
        self.changed = threading.Condition(self.mutex)
        self.starts, self.evs, self.offset = [], [], 0
        self.requests = 0

    def refresh(self):
        """Read whatever was appended since the last call (by us or by file-mode commands)."""
        if not LEDGER.exists():
            return
        with open(LEDGER, "rb") as f:
            f.seek(self.offset)
            tail = f.read()
        pos = self.offset
        for line in tail.splitlines(keepends=True):
            if not line.endswith(b"\n"):
                break                      # a line still being written; read it next time
            if line.strip():
                try:
                    self.evs.append(json.loads(line))
                    self.starts.append(pos)
                except json.JSONDecodeError:
                    pass                   # damaged by a killed writer, as in ledger.file_events
            pos += len(line)
        self.offset = pos

    def events(self, since):
        with self.mutex:
            self.refresh()
            return self.evs[bisect.bisect_left(self.starts, since):]

    def append(self, kind, agent, data):
        ev = ledger.file_append(kind, agent, **data)
        with self.mutex:
            self.changed.notify_all()
        return ev

    def wait(self, offset, timeout):
        """Until the file grows past `offset`. Appends through us wake waiters at once; appends
        by file-mode commands are noticed within half a second."""
        deadline = timeout
        with self.mutex:
            while ledger.file_size() <= offset and deadline > 0:
                self.changed.wait(min(0.5, deadline))
                deadline -= 0.5
        return ledger.file_size()


PERSON_OPS = {"ping", "exists", "events", "size", "verify", "wait", "windows", "run", "lock", "unlock", "people",
              "overview"}


def overview():
    """The project at a glance, for the project list on other machines: which agents run here, how many of
    them stalled, how many changes wait for a decision."""
    from .sessions import summary
    from .paths import ROOT
    from .paths import NOT_AGENTS
    running = [w for w in windows() if w not in NOT_AGENTS]
    summary(ROOT)
    return {"running": running, "stalled": summary.stalled if running else 0, "waiting": summary.handed}
SEEN_PEOPLE = {}                         # person -> when their console last asked something (online or not)


def people_list():
    """The invited people for consoles: name, level, their agents, when they were last connected."""
    from .people import people
    return [{"name": n, "level": v["level"], "agents": v.get("agents", []), "seen": SEEN_PEOPLE.get(n),
             "page_only": v.get("page_only", False)}
            for n, v in sorted(people().items())]


def windows():
    """The project's tmux windows here: which agents run (for consoles on other machines)."""
    import subprocess
    from .paths import ROOT, tmux_session_for
    out = subprocess.run(["tmux", "list-windows", "-t", tmux_session_for(ROOT), "-F", "#W"],
                         capture_output=True, text=True)
    return out.stdout.split() if out.returncode == 0 else []


DISCOVERY_PORT = 8767
_claims = {"fails": [], "lock": threading.Lock()}


def claim_code(code):
    """{"ok", "result": {"name", "token"}} for a valid invitation code. Wrong guesses: at most 20 in 10
    minutes, then nobody may claim for a while (a code is 6 characters)."""
    import time
    with _claims["lock"]:
        recent = [t for t in _claims["fails"] if time.time() - t < 600]
        _claims["fails"] = recent
        if len(recent) >= 20:
            return {"ok": False, "error": "too many wrong codes; try again in a few minutes"}
        try:
            from .people import claim
            from .paths import ROOT
            return {"ok": True, "result": claim(code) | {"project": ROOT.name}}
        except Fail as e:
            _claims["fails"].append(time.time())
            return {"ok": False, "error": str(e)}


def answer_discovery(tcp_port, stop):
    """Answer `arpp connect CODE` on this network: "is a project waiting for an invitation code?" The
    request carries no code; the reply only this server's port and project name."""
    import socket
    from .paths import ROOT
    from .people import waiting_codes
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    with contextlib.suppress(AttributeError, OSError):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)      # several projects on one machine
    try:
        s.bind(("", DISCOVERY_PORT))
    except OSError as e:
        print(f"arpp serve: can't answer invitation codes on this network (port {DISCOVERY_PORT}: {e})", flush=True)
        return
    s.settimeout(1)
    while not stop.is_set():
        try:
            data, addr = s.recvfrom(512)
        except OSError:
            continue
        try:
            if json.loads(data).get("arpp") == "find" and waiting_codes():
                s.sendto(json.dumps({"arpp": "here", "port": tcp_port, "project": ROOT.name}).encode(), addr)
        except (ValueError, AttributeError, OSError):
            pass


def check_remote(holder, req):
    """What a TCP connection may do, once it presented the token of `holder`."""
    op = req.get("op")
    if holder is None:
        if op != "hello":
            raise Fail("present your ARPP_TOKEN first (set ARPP_TOKEN; `arpp remote NAME` issues one)")
        from .permissions import tokens, _digest
        import secrets
        digest = _digest(req.get("token") or "")
        name = next((n for n, d in tokens().items() if secrets.compare_digest(d, digest)), None)
        if not name:
            from .people import person_of
            person = person_of(req.get("token"))
            name = f"@{person}" if person else None
        if not name:
            raise Fail("ARPP_TOKEN is not valid here (not issued by this project, or replaced since)")
        return name
    if holder.startswith("@"):                     # an invited person: reads, and commands checked by level
        from .people import level_of
        if not level_of(holder):
            raise Fail(f"{holder[1:]} is no longer invited to this project")
        if op not in PERSON_OPS:
            raise Fail(f"{holder[1:]} can't {op} directly; what people do goes through `run`")
        return holder
    if op == "shutdown":
        raise Fail("the server can only be stopped from its own machine")
    if op == "append" and req.get("agent") != holder and not str(req.get("agent")).startswith(holder + "/"):
        raise Fail(f"you are {holder}; you can't act as {req.get('agent')}")
    return holder


def git_bridge(handler, req):
    """Code over the arpp port: `git upload-pack` (fetch) or `git receive-pack` (push) on the lead's
    history, for whoever shows a token issued here. Bytes are piped both ways until git is done."""
    import subprocess
    from .paths import HISTORY
    holder = check_remote(None, {"op": "hello", "token": req.get("token")})
    service = req.get("git")
    if service not in ("git-upload-pack", "git-receive-pack"):
        raise Fail(f"unknown git service {service!r}")
    if holder.startswith("@") and service != "git-upload-pack":
        raise Fail("people can fetch the code, not push it")
    proc = subprocess.Popen(["git", service[4:], str(HISTORY)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    handler.wfile.write(json.dumps({"ok": True, "result": {"agent": holder}}).encode() + b"\n")
    handler.wfile.flush()

    def upstream():
        try:
            while True:
                data = handler.rfile.read1(65536)
                if not data:
                    break
                proc.stdin.write(data)
                proc.stdin.flush()
        except (OSError, ValueError):
            pass
        finally:
            with contextlib.suppress(OSError):
                proc.stdin.close()
    threading.Thread(target=upstream, daemon=True).start()
    try:
        while True:
            data = proc.stdout.read1(65536)
            if not data:
                break
            handler.wfile.write(data)
            handler.wfile.flush()
    finally:
        proc.wait()


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        lock_file = None
        holder = None                      # over TCP: the agent whose token this connection showed
        tcp = isinstance(self.server, RemoteServer)
        try:
            # before it has shown a token, a caller can't make us read more than a short line
            for line in iter(lambda: self.rfile.readline(65536 if tcp and holder is None else -1), b""):
                req = json.loads(line)
                op = req.get("op")
                if tcp and holder is None and op == "claim":     # an invitation code, traded for a token
                    self.wfile.write(json.dumps(claim_code(req.get("code"))).encode() + b"\n")
                    self.wfile.flush()
                    continue
                if tcp and holder is None and req.get("git"):
                    try:
                        git_bridge(self, req)
                    except Fail as e:
                        self.wfile.write(json.dumps({"ok": False, "error": str(e)}).encode() + b"\n")
                    return
                self.server.state.requests += 1
                try:
                    if tcp:
                        known = holder
                        holder = check_remote(holder, req)
                        if holder.startswith("@"):
                            import time
                            SEEN_PEOPLE[holder[1:]] = time.time()
                    if tcp and known is None:
                        from .remote import hello_info
                        from .people import level_of
                        result = {"agent": holder, **hello_info(load_config()),
                                  **({"level": level_of(holder)} if holder.startswith("@") else {})}
                    elif op in ("lock", "unlock") and tcp and holder.startswith("@"):
                        result = True              # people never append, so their reads need no lock
                    elif op == "run":
                        if not (tcp and holder and holder.startswith("@")):
                            raise Fail("run is for people on other machines")
                        from .people import run_for
                        from .remote import arpp_command
                        result = run_for(holder, req.get("argv") or [], arpp_command)
                    elif op == "lock":
                        if lock_file is None:
                            STATE.mkdir(exist_ok=True)
                            lock_file = open(LOCK, "a")
                            fcntl.flock(lock_file, fcntl.LOCK_EX)
                        result = True
                    elif op == "unlock":
                        if lock_file is not None:
                            fcntl.flock(lock_file, fcntl.LOCK_UN)
                            lock_file.close()
                            lock_file = None
                        result = True
                    else:
                        result = self.server.op(op, req)
                    reply = {"ok": True, "result": result}
                except Fail as e:
                    reply = {"ok": False, "error": str(e)}
                except Exception as e:     # report it to the client instead of killing the connection
                    reply = {"ok": False, "error": f"server error in {op}: {type(e).__name__}: {e}"}
                self.wfile.write(json.dumps(reply).encode() + b"\n")
                self.wfile.flush()
        finally:
            if lock_file is not None:      # the client died while holding the lock
                fcntl.flock(lock_file, fcntl.LOCK_UN)
                lock_file.close()


class LedgerServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        """A client that went away mid-request (killed, timed out) is normal, not an error."""
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            return
        socketserver.BaseServer.handle_error(self, request, client_address)

    def __init__(self, state):
        self.state = state
        super().__init__(str(SERVER_SOCK), Handler)

    def op(self, op, req):
        st = self.state
        if op == "ping":
            return {"pid": os.getpid(), "requests": st.requests}
        if op == "exists":
            return LEDGER.exists()
        if op == "events":
            return st.events(req.get("since", 0))
        if op == "size":
            return ledger.file_size()
        if op == "windows":
            return windows()
        if op == "people":
            return people_list()
        if op == "overview":
            return overview()
        if op == "append":
            return st.append(req["kind"], req["agent"], req.get("data") or {})
        if op == "verify":
            return ledger.file_verify_chain()
        if op == "wait":
            return st.wait(req.get("offset", 0), min(float(req.get("timeout", 30)), 300))
        if op == "summary":
            from .changes import model_summary
            return model_summary(load_config(), req.get("patch", ""))
        if op == "shutdown":
            threading.Thread(target=self.shutdown, daemon=True).start()
            return True
        raise Fail(f"unknown request {op!r}")


class RemoteServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    """The same requests over TCP, for agents on other machines; see the module docstring."""
    daemon_threads = True
    allow_reuse_address = True
    handle_error = LedgerServer.handle_error

    def __init__(self, state, addr):
        self.state = state
        super().__init__(addr, Handler)

    op = LedgerServer.op


def parse_listen(text):
    host, _, port = text.rpartition(":")
    try:
        return host.strip("[]") or "0.0.0.0", int(port)
    except ValueError:
        raise Fail(f"--listen {text!r}: expected HOST:PORT, e.g. 0.0.0.0:8766") from None


# ---------------------------------------------------------------- dashboard

PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="5">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>arpp status</title>
<style>
:root {{ --bg: #fbfbfa; --fg: #222; --muted: #777; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg: #17181a; --fg: #ddd; --muted: #888; }} }}
body {{ background: var(--bg); color: var(--fg); margin: 0 auto; max-width: 70rem; padding: 1rem; }}
pre {{ white-space: pre-wrap; font: 13px/1.45 ui-monospace, Menlo, monospace; }}
p {{ color: var(--muted); font: 12px system-ui, sans-serif; }}
</style></head><body><p>arpp status · refreshes every 5 s · read-only</p><pre>{body}</pre></body></html>"""


def status_text():
    from .reports import build_status
    from .state import replay
    if not LEDGER.exists():
        return "not initialised yet"
    return build_status(load_config(), replay())


class Dashboard(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        try:
            if url.path == "/":
                body, ctype = PAGE.format(body=html.escape(status_text())), "text/html"
            elif url.path == "/status.txt":
                body, ctype = status_text(), "text/plain"
            elif url.path == "/events":
                since = int(parse_qs(url.query).get("since", ["0"])[0])
                body, ctype = json.dumps(self.server.state.events(since)), "application/json"
            else:
                self.send_error(404)
                return
        except Fail as e:
            body, ctype = str(e), "text/plain"
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


# ---------------------------------------------------------------- running it

def running():
    """Is a server answering on the socket?"""
    if not SERVER_SOCK.exists():
        return False
    try:
        c = ledger.Client()
        c.call("ping")
        c.close()
        return True
    except (OSError, Fail):
        return False


def summarise_in_background(state, stop):
    """Write the [summary] of every newly checked change ahead of time, so agents whose sandbox
    can't run the model (or reach the server) still find it in the cache."""
    from .changes import model_summary
    from .workspace import candidate_dir, tree_diff, version_dir
    done = set()
    while not stop.wait(5):
        try:
            cfg = load_config()
            if not cfg["summary"]["command"].strip():
                continue
            for ev in state.events(0):
                if ev["kind"] != "eval_done" or ev.get("candidate") in done or not ev.get("candidate"):
                    continue
                done.add(ev["candidate"])
                cand = candidate_dir(ev["candidate"])
                if cand.exists() and version_dir(ev["base"]).exists():
                    model_summary(cfg, tree_diff(version_dir(ev["base"]), cand))
        except Exception as e:           # never take the server down for a summary
            print(f"arpp serve: background summary failed: {type(e).__name__}: {e}", flush=True)


def serve(port, listen=None):
    ledger.SERVER_SIDE = True
    if running():
        raise Fail(f"arpp serve is already running ({SERVER_SOCK})")
    STATE.mkdir(exist_ok=True)
    with contextlib.suppress(FileNotFoundError):
        SERVER_SOCK.unlink()                          # left behind by a server that was killed
    state = Ledger()
    srv = LedgerServer(state)
    web = None
    if port is not None:
        try:
            web = ThreadingHTTPServer(("127.0.0.1", port), Dashboard)
        except OSError as e:                 # another project's dashboard has the port: go on without one
            print(f"arpp serve: no dashboard (port {port}: {e.strerror}); everything else works", flush=True)
        else:
            web.daemon_threads = True
            web.state = state
            threading.Thread(target=web.serve_forever, daemon=True).start()
    tcp = None
    if listen:
        tcp = RemoteServer(state, parse_listen(listen))
        threading.Thread(target=tcp.serve_forever, daemon=True).start()
    stop = threading.Event()
    threading.Thread(target=summarise_in_background, args=(state, stop), daemon=True).start()
    note = None
    if tcp:
        threading.Thread(target=answer_discovery, args=(tcp.server_address[1], stop), daemon=True).start()
        from .paths import HOME, ROOT
        note = HOME / "listening" / f"{tcp.server_address[1]}.json"     # found by `arpp connect CODE` here
        with contextlib.suppress(OSError):
            note.parent.mkdir(parents=True, exist_ok=True)
            note.write_text(json.dumps({"port": tcp.server_address[1], "project": ROOT.name, "pid": os.getpid()}))
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=srv.shutdown, daemon=True).start())
    where = f"; dashboard on http://127.0.0.1:{web.server_address[1]}/" if web else ""
    if tcp:
        where += f"; agents with a token on {tcp.server_address[0]}:{tcp.server_address[1]}"
    print(f"arpp serve: ledger on {SERVER_SOCK}{where} (Ctrl-C stops it)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        srv.server_close()
        if web:
            web.shutdown()
        if tcp:
            tcp.shutdown()
            tcp.server_close()
        with contextlib.suppress(FileNotFoundError):
            SERVER_SOCK.unlink()
        if note:
            with contextlib.suppress(OSError):
                note.unlink()
    print("arpp serve: stopped")


def stop():
    if not running():
        raise Fail("arpp serve is not running")
    c = ledger.Client()
    c.call("shutdown")
    c.close()
