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
# API keys, instead of a login: kept in ~/.arpp/keys.env (only you can read it), loaded by every agent's window
KEY_VARS = {"claude": ["ANTHROPIC_API_KEY"], "codex": ["OPENAI_API_KEY", "CODEX_API_KEY"], "gemini": ["GEMINI_API_KEY"]}
KEY_NAMES = {"claude": "Anthropic", "codex": "OpenAI", "gemini": "Gemini"}
_cache = {}


def keys_file():
    from .paths import HOME
    return HOME / "keys.env"


def saved_keys():
    """{VAR: value} from keys.env."""
    out = {}
    try:
        for line in keys_file().read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip().removeprefix("export ").strip()] = v.strip().strip("'\"")
    except OSError:
        pass
    return out


def save_key(tool, value):
    """Store (or with "" remove) the API key for a CLI."""
    import shlex
    keys = {k: v for k, v in saved_keys().items() if k not in KEY_VARS[tool]}
    if value:
        keys.update({var: value for var in KEY_VARS[tool]})
    path = keys_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600)
    os.chmod(path, 0o600)
    path.write_text("# API keys for arpp's agents (arpp console: an agent's view, K). Loaded by every agent window.\n"
                    + "".join(f"export {k}={shlex.quote(v)}\n" for k, v in keys.items()))
    _cache.pop(tool, None)


def has_key(tool):
    return any(saved_keys().get(v) or os.environ.get(v) for v in KEY_VARS.get(tool, []))


def load_keys_shell():
    """Shell code that loads the saved keys, for the start of an agent's command."""
    import shlex
    path = shlex.quote(str(keys_file()))
    return f"[ -f {path} ] && . {path}; "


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
    if has_key(tool):
        return True, "API key"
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
