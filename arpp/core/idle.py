"""Which agents are really idle. An agent that waits inside `arpp next` or `arpp wait` leaves a mark
while it does; any other running agent is busy, also when no experiment of its own is open yet (it is
reading, or planning the next one). Marks are per machine: agents on other machines have none here."""
import contextlib
import json
import os
import time

from .paths import STATE
from .util import slug


def mark(agent):
    return STATE / f"idle-{slug(agent)}"


@contextlib.contextmanager
def idle(agent):
    path = mark(agent)
    with contextlib.suppress(OSError):
        path.write_text(json.dumps({"pid": os.getpid(), "since": time.time()}))
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            path.unlink()


def idle_since(agent):
    """When the agent began to wait, or None if it isn't waiting (a killed wait leaves a dead pid)."""
    try:
        m = json.loads(mark(agent).read_text())
        os.kill(m["pid"], 0)
        return m["since"]
    except (OSError, ValueError, KeyError):
        return None
