"""Is an agent's CLI installed and logged in? Asked before agents start, so a missing login shows up
before a session fails, with the command that fixes it.

Each agent is its own run of its CLI (claude, codex, gemini, agy) in a tmux window, as you: it uses the
same login as when you run that CLI yourself.
"""
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from .models import tool_of  # noqa: F401  (the CLI a runtime command runs)

LOGIN = {"claude": ["claude", "auth", "login"], "codex": ["codex", "login"], "gemini": ["gemini"], "agy": ["agy"]}
# An agent can sign in with an API key instead of your CLI login ([[agents]] auth = "api-key"). The key
# is kept in ~/.arpp/keys/<cli>.env (only you can read it) and loaded only inside that agent's window:
# never into your shell, and the CLI's own login (what you use yourself) is never touched.
KEY_VARS = {"claude": ["ANTHROPIC_API_KEY"], "codex": ["OPENAI_API_KEY", "CODEX_API_KEY"], "gemini": ["GEMINI_API_KEY"]}
KEY_NAMES = {"claude": "Anthropic", "codex": "OpenAI", "gemini": "Gemini"}
_cache = {}


def key_file(tool):
    from .paths import HOME
    return HOME / "keys" / f"{tool}.env"


def key_saved(tool):
    try:
        return any(line.startswith("export ") and "=" in line and line.split("=", 1)[1].strip("'\" \n")
                   for line in key_file(tool).read_text().splitlines())
    except OSError:
        return False


def key_in_shell(tool):
    """The name of a key variable set in this shell for the CLI, or None."""
    return next((v for v in KEY_VARS.get(tool, []) if os.environ.get(v)), None)


def save_key(tool, value):
    """Store (or with "" remove) the API key arpp's agents of this CLI use when set to auth = "api-key"."""
    import shlex
    path = key_file(tool)
    if not value:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    path.touch(mode=0o600)
    os.chmod(path, 0o600)
    path.write_text(f"# {KEY_NAMES.get(tool, tool)} API key for arpp agents set to auth = \"api-key\"\n"
                    + "".join(f"export {v}={shlex.quote(value)}\n" for v in KEY_VARS[tool]))


def key_loader(tool):
    """Shell code, run first in an api-key agent's window, that loads its key."""
    import shlex
    path = shlex.quote(str(key_file(tool)))
    return f"[ -f {path} ] && . {path}; "


def check_agent(cfg, name):
    """(ok, text) for how an agent signs in: its API key, or your login of its CLI."""
    entry = next((a for a in cfg["agents"] if a.get("name") == name.split("/")[0]), {})
    tool = tool_of(cfg["runtimes"].get(entry.get("runtime", ""), ""))
    if entry.get("auth") == "api-key":
        return (True, "API key") if key_saved(tool) else (False, "API key not saved")
    if entry.get("account"):                      # a login only arpp uses
        from .runners import logged_in
        k = (tool, entry["account"])
        hit = _cache.get(k)
        if not hit or time.time() - hit[0] >= 30:
            hit = _cache[k] = (time.time(), logged_in(*k))
        return hit[1], f"account '{entry['account']}' " + ("logged in" if hit[1] else "not logged in")
    return check(tool)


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
        if tool == "agy":                         # it can't be asked without starting a session
            ok = any((Path.home() / ".gemini" / f).exists() for f in ("jetski-standalone-oauth-token", "oauth_creds.json"))
            return (True, "logged in") if ok else (None, "login unknown")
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
          + (" (then type /exit to come back)" if tool in ("gemini", "agy") else "") + ".\n")
    subprocess.run(cmd)
    input("\nEnter goes back to arpp. ")
