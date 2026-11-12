"""Is an agent's CLI installed and logged in? Asked before agents start, so a missing login shows up
before a session fails, with the command that fixes it.

Each agent is its own run of its CLI (claude, codex, gemini) in a tmux window, as you: it uses the
same login as when you run that CLI yourself.
"""
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

LOGIN = {"claude": ["claude", "auth", "login"], "codex": ["codex", "login"], "gemini": ["gemini"]}
_cache = {}


def tool_of(command):
    return Path(command.split()[0]).name if command.split() else ""


def check(tool):
    """(ok, text): ok is True (logged in), False (not), or None (can't tell, or not an agent CLI)."""
    hit = _cache.get(tool)
    if hit and time.time() - hit[0] < 30:
        return hit[1]
    result = _check(tool)
    _cache[tool] = (time.time(), result)
    return result


def _check(tool):
    if tool in ("", "echo"):
        return None, "runs nothing"
    if not shutil.which(tool):
        return False, f"{tool} is not installed (not on PATH)"
    try:
        if tool == "claude":
            p = subprocess.run(["claude", "auth", "status"], capture_output=True, text=True, timeout=20)
            try:
                data = json.loads(p.stdout)
                return (True, f"logged in ({data.get('authMethod', 'yes')})") if data.get("loggedIn") \
                    else (False, "not logged in")
            except ValueError:
                return (None, "login unknown") if p.returncode == 0 else (False, "not logged in")
        if tool == "codex":
            p = subprocess.run(["codex", "login", "status"], capture_output=True, text=True, timeout=20)
            text = (p.stdout + p.stderr).strip().splitlines()[:1]
            ok = p.returncode == 0 and "not logged" not in " ".join(text).lower()
            return ok, (text[0] if text else ("logged in" if ok else "not logged in"))
        if tool == "gemini":
            ok = bool(os.environ.get("GEMINI_API_KEY")) or (Path.home() / ".gemini" / "oauth_creds.json").exists()
            return ok, "logged in" if ok else "not logged in"
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"couldn't ask {tool}: {e}"
    return None, "login unknown"


def login(tool):
    """Run the CLI's own login in this terminal (the console steps aside meanwhile)."""
    cmd = LOGIN.get(tool)
    _cache.pop(tool, None)
    print("\033[H\033[2J", end="", flush=True)
    if not cmd:
        input(f"Log in to {tool} the way its documentation says, then press Enter. ")
        return
    print(f"Running `{' '.join(cmd)}`. Finish the login it asks for"
          + (" (then type /exit to come back)" if tool == "gemini" else "") + ".\n")
    subprocess.run(cmd)
    input("\nEnter goes back to arpp. ")
