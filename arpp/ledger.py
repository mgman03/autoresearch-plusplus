"""The append-only event log, the single source of truth for everything shared."""
import contextlib
import fcntl
import hashlib
import json
import os
import sys

from .paths import LEDGER, LOCK, STATE
from .util import Fail, iso

# Events that never change what the generated views show (see cli.py).
BOOKKEEPING = {"read", "eval_start", "lease"}


@contextlib.contextmanager
def locked():
    """Exclusive lock over the ledger. Validate-then-append must happen inside one lock."""
    STATE.mkdir(exist_ok=True)
    with open(LOCK, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def events():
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


def append(kind, agent, **data):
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


def verify_chain():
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
    if not LEDGER.exists():
        raise Fail("not initialised: run `python3 arpp.py init --as <lead>` first")


def size():
    return LEDGER.stat().st_size if LEDGER.exists() else 0


def events_since(offset):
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
    with open(LEDGER, "rb") as f:
        f.seek(offset)
        tail = f.read().decode(errors="replace")
    for line in tail.splitlines():
        try:
            if json.loads(line)["kind"] not in BOOKKEEPING:
                return True
        except (json.JSONDecodeError, KeyError):
            return True
    return False
