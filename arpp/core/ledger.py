"""The append-only event log, the single source of truth for everything shared.

Two backends behind the same functions: the file itself (with an flock), or `arpp serve`,
which owns the file and answers over a local socket. Commands use the server whenever it is
running and the file otherwise. The server takes the same flock for every client lock, so
the two can be mixed safely, and a server that dies just sends commands back to the file.
"""
import contextlib
import fcntl
import hashlib
import json
import os
import socket
import sys
import time

from .paths import LEDGER, LOCK, SERVER_SOCK, STATE
from .util import Fail, iso

# Events that never change what the generated views show (see cli.py).
BOOKKEEPING = {"read", "eval_start", "lease", "idle_ask"}


@contextlib.contextmanager
def file_locked():
    """Exclusive flock over the ledger."""
    STATE.mkdir(exist_ok=True)
    with open(LOCK, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def file_events():
    """Parse the ledger. A line cut short by a killed process is skipped, not fatal."""
    if not LEDGER.exists():
        return []
    out = []
    for n, line in enumerate(LEDGER.read_text().splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            print(f"arpp: skipping damaged ledger line {n} (a process was probably killed mid-write)",
                  file=sys.stderr)
    return out


def line_hash(line):
    return hashlib.sha256(line.rstrip(b"\n")).hexdigest()[:16]


def last_line(f):
    """The last line of the open ledger file (possibly a partial one), without reading it all."""
    end = f.seek(0, os.SEEK_END)
    chunk, pos = b"", end
    while pos > 0 and b"\n" not in chunk.rstrip(b"\n"):
        step = min(65536, pos)
        pos -= step
        f.seek(pos)
        chunk = f.read(step) + chunk
    return chunk.rstrip(b"\n").rsplit(b"\n", 1)[-1]


def file_append(kind, agent, **data):
    """Append one event, chained to the previous line by its hash (see verify()). Callers that
    validate against state must hold locked()."""
    with open(LEDGER, "ab+") as f:
        prev = last_line(f)
        ev = {"ts": iso(), "kind": kind, "agent": agent, **data, **({"prev": line_hash(prev)} if prev else {})}
        line = json.dumps(ev, sort_keys=True) + "\n"
        f.seek(0, os.SEEK_END)
        if f.tell():
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":  # a killed writer left a partial line: don't glue onto it
                line = "\n" + line
        f.write(line.encode())
        f.flush()
        os.fsync(f.fileno())
    return ev


def file_verify_chain():
    """Check that no ledger line was edited, inserted or deleted by hand. Returns the 1-based
    line numbers where the chain breaks. (The newest line is protected once another follows.)"""
    if not LEDGER.exists():
        return []
    lines = [l for l in LEDGER.read_bytes().split(b"\n") if l.strip()]
    broken = []
    for i in range(1, len(lines)):
        try:
            prev = json.loads(lines[i]).get("prev")
        except json.JSONDecodeError:
            continue                    # a damaged line from a killed writer; its successor still chains to it
        if prev is not None and prev != line_hash(lines[i - 1]):
            broken.append(i + 1)
    return broken


def require_init():
    if not exists():
        raise Fail("not initialised: run `arpp init --as <lead>` first")


def file_size():
    return LEDGER.stat().st_size if LEDGER.exists() else 0


def file_events_since(offset):
    """Events appended after byte `offset` (damaged lines are skipped, as in events())."""
    with open(LEDGER, "rb") as f:
        f.seek(offset)
        tail = f.read().decode(errors="replace")
    out = []
    for line in tail.splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def changed_views_since(offset):
    """Did the events appended after byte `offset` change anything the views show?"""
    return any(e.get("kind") not in BOOKKEEPING for e in events_since(offset))


# ---------------------------------------------------------------- the server backend

SERVER_SIDE = False   # set in the `arpp serve` process, which uses the file directly


def remote():
    """(host, port) from ARPP_SERVER=host:port, for agents on another machine; else None."""
    addr = os.environ.get("ARPP_SERVER", "")
    if ":" not in addr:
        return None
    host, _, port = addr.rpartition(":")
    try:
        return host.strip("[]"), int(port)
    except ValueError:
        raise Fail(f"ARPP_SERVER={addr!r}: expected host:port") from None


class Client:
    """One connection to `arpp serve`: newline-delimited JSON requests and replies. Over TCP
    (ARPP_SERVER=host:port) the first request presents the agent's ARPP_TOKEN."""

    def __init__(self, timeout=None):
        addr = remote()
        if addr:
            try:
                from .link import dial
                self.sock = dial(*addr, timeout=5)
            except OSError as e:
                raise Fail(f"can't reach arpp serve at {addr[0]}:{addr[1]} (ARPP_SERVER): {e}") from None
        else:
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.settimeout(0.5)
            self.sock.connect(str(SERVER_SOCK))
        self.sock.settimeout(timeout)
        self.f = self.sock.makefile("rwb")
        self.agent, self.info = None, {}
        if addr:
            self.info = self.call("hello", token=os.environ.get("ARPP_TOKEN", ""))
            self.agent = self.info["agent"]

    def call(self, op, **args):
        try:
            self.f.write(json.dumps({"op": op, **args}).encode() + b"\n")
            self.f.flush()
            line = self.f.readline()
        except OSError as e:
            self.close()
            raise ServerGone(f"lost the connection to arpp serve ({e}); run the command again") from None
        if not line:
            self.close()
            raise ServerGone("arpp serve went away; run the command again")
        reply = json.loads(line)
        if not reply.get("ok"):
            raise Fail(reply.get("error", "arpp serve refused the request"))
        return reply.get("result")

    def close(self):
        with contextlib.suppress(OSError, ValueError):
            self.f.detach()            # no flush of a half-written request on a dead socket
        with contextlib.suppress(OSError):
            self.sock.close()


class ServerGone(Fail):
    """The server stopped answering mid-command."""


_client = []


def via_server(op, fallback, **args):
    """Ask the server, or use the file. A read that loses the server mid-way falls back to the
    file (the server takes the same lock, so the file is always complete) and stays there."""
    c = client()
    if not c:
        return fallback()
    try:
        return c.call(op, **args)
    except ServerGone:
        if remote():                    # the file may be on a filesystem whose locks can't be trusted
            raise
        _client[:] = [None]
        return fallback()


def client():
    """The connection to a running server, or None to use the file."""
    if SERVER_SIDE or os.environ.get("ARPP_SERVER") == "off":
        return None
    if not _client and remote():
        _client.append(Client())        # no file fallback for a remote agent: fail loudly instead
    if not _client:
        c = None
        if SERVER_SOCK.exists():
            try:
                c = Client()
                c.call("ping")
            except (OSError, Fail):
                c = None
        _client.append(c)
    return _client[0]


def exists():
    return via_server("exists", LEDGER.exists)


def events():
    return via_server("events", file_events, since=0)


def events_since(offset):
    return via_server("events", lambda: file_events_since(offset), since=offset)


def size():
    return via_server("size", file_size)


def append(kind, agent, **data):
    c = client()
    if not c:
        return file_append(kind, agent, **data)
    try:
        return c.call("append", kind=kind, agent=agent, data=data)
    except ServerGone:                  # unknown whether it was written: never guess, let the agent re-run
        _client[:] = [None]
        raise


def verify_chain():
    return via_server("verify", file_verify_chain)


@contextlib.contextmanager
def locked():
    """Exclusive lock over the ledger. Validate-then-append must happen inside one lock. With a
    server, the lock lives on its own connection, so it is released if this process dies."""
    if not client():
        with file_locked():
            yield
        return
    lock = Client()
    try:
        lock.call("lock")
        yield
    finally:
        with contextlib.suppress(Fail):
            lock.call("unlock")
        lock.close()


def wait_change(offset, timeout):
    """Return once the ledger has grown past byte `offset`, or after `timeout` seconds. The
    server wakes the caller as soon as something is appended; without one this just sleeps."""
    via_server("wait", lambda: time.sleep(min(timeout, 2)), offset=offset, timeout=timeout)
