"""What a one-shot Claude session is doing right now. `claude -p` prints only its final answer, so until then the
agent's terminal still shows the previous session. Its session log has every step, in the folder of the login
that runs it (a second account has its own, see runners)."""
import json
import os
import time
from pathlib import Path

from . import runners
from .paths import ROOT
from .usage import workspace_slug
from .util import parse_iso


def log_of(name, account="", since=0.0):
    """The log of the agent's newest session, if it was written to after `since`."""
    home = Path(runners.env_of("claude", account).get("CLAUDE_CONFIG_DIR") or os.environ.get("CLAUDE_CONFIG_DIR")
                or Path.home() / ".claude")
    try:
        files = [(f.stat().st_mtime, f) for f in (home / "projects" / workspace_slug(ROOT)).glob("*.jsonl")]
    except OSError:
        return None
    for at, f in sorted(files, reverse=True)[:40]:
        if at < since:
            return None
        try:
            with f.open(errors="replace") as fh:
                if f"You are agent {name} with role" in fh.read(60000):     # every agent works in the same folder
                    return f
        except OSError:
            continue
    return None


def steps(path, last=8):
    """[(epoch, text)] of the newest steps: what it said, and the tools it used."""
    with path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        fh.seek(max(0, fh.tell() - 400_000))
        lines = fh.read().decode(errors="replace").splitlines()
    out = []
    for line in lines:
        try:
            d = json.loads(line)
            if d.get("type") != "assistant":
                continue
            at = parse_iso(d["timestamp"]).timestamp()
            for c in d["message"]["content"]:
                if c["type"] == "text" and c["text"].strip():
                    out.append((at, " ".join(c["text"].split())))
                elif c["type"] == "tool_use":
                    i = c.get("input") or {}
                    what = next((i[k] for k in ("description", "command", "file_path", "pattern", "query", "url")
                                 if i.get(k)), "")
                    out.append((at, f"{c['name']}: {' '.join(str(what).split())}"))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return out[-last:]


def current(cfg, name):
    """{"on", "since", "steps"} of the session that runs now, or None when its terminal shows it anyway."""
    _, c = runners.running(cfg, name)
    if runners.tool_of(cfg["runtimes"].get(c["runtime"], "")) != "claude" or not c["runtime"].endswith("-once"):
        return None
    try:
        since = runners.session_file(name).stat().st_mtime         # written when the session was started
    except OSError:
        return None
    log = log_of(name, c["account"], since)
    return {"on": runners.label(cfg, c), "since": since, "steps": steps(log) if log else []}
