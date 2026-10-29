"""The append-only event log, the single source of truth for everything shared."""
import contextlib
import fcntl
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


def append(kind, agent, **data):
    """Append one event. Callers that validate against state must hold locked()."""
    ev = {"ts": iso(), "kind": kind, "agent": agent, **data}
    line = json.dumps(ev, sort_keys=True) + "\n"
    with open(LEDGER, "ab+") as f:
        f.seek(0, os.SEEK_END)
        if f.tell():
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":  # a killed writer left a partial line: don't glue onto it
                line = "\n" + line
        f.write(line.encode())
        f.flush()
        os.fsync(f.fileno())
    return ev


def require_init():
    if not LEDGER.exists():
        raise Fail("not initialised: run `python3 arpp.py init --as <lead>` first")


def size():
    return LEDGER.stat().st_size if LEDGER.exists() else 0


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
