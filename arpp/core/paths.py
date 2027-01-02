"""Where everything lives.

The project root is $ARPP_ROOT if set, else the nearest directory at or above the current one
that holds an arpp.toml (or research.toml, its older name), else the directory of arpp.py.
So arpp can live next to the project or anywhere else, as git finds its repository."""
import hashlib
import os
import shlex
import shutil
import sys
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent.parent       # the directory holding arpp.py
CONFIG_NAMES = ("arpp.toml", "research.toml")


def find_root():
    if os.environ.get("ARPP_ROOT"):
        return Path(os.environ["ARPP_ROOT"]).resolve()
    try:
        here = Path.cwd().resolve()
    except FileNotFoundError:          # the shell sits in a folder that was replaced (e.g. a reset workspace)
        here = Path(os.environ.get("PWD", "/")).parent
    return next((d for d in (here, *here.parents) if any((d / n).is_file() for n in CONFIG_NAMES)), TOOL)


ROOT = find_root()
CONFIG = next((ROOT / n for n in CONFIG_NAMES if (ROOT / n).is_file()), ROOT / CONFIG_NAMES[0])
# How agents and hooks run arpp: `python3 arpp.py` when it sits in the project, `arpp` when this
# copy is installed as a command (pip install), else the full path to arpp.py.
def _installed():
    exe = shutil.which("arpp")
    return bool(exe) and Path(sys.argv[0]).name == "arpp" or bool(exe) and not (TOOL / "arpp.py").exists()


ARPP = ("python3 arpp.py" if (ROOT / "arpp.py").resolve() == (TOOL / "arpp.py")
        else "arpp" if _installed() else f"python3 {shlex.quote(str(TOOL / 'arpp.py'))}")
STATE = ROOT / ".arpp"
LEDGER = STATE / "ledger.jsonl"
LOCK = STATE / "lock"
VERSIONS = STATE / "versions"
CANDIDATES = STATE / "candidates"
RESULTS = STATE / "results"
VIEWS = STATE / "views"
HISTORY = STATE / "history.git"  # versions and candidates as git commits (see history.py)
TOKENS = STATE / "tokens.json"  # sha256 of each launched agent's ARPP_TOKEN
WORK = ROOT / "work"
AUTO_WORK = WORK / ".auto"      # workspaces of automatic re-checks (see combine.py)
# `arpp serve` listens here. Unix socket paths are limited to about 104 bytes, so long project
# paths fall back to a short name in /tmp.
def server_sock_for(root):
    sock = Path(root) / ".arpp" / "server.sock"
    if len(str(sock)) > 100:
        sock = Path("/tmp") / f"arpp-{hashlib.sha256(str(root).encode()).hexdigest()[:16]}.sock"
    return sock


def tmux_session_for(root):
    """Each project's own tmux session, so several can run at once."""
    name = "".join(c if c.isalnum() or c in "-_" else "-" for c in Path(root).name)[:24] or "project"
    return name if name.startswith("arpp") else f"arpp-{name}"


SERVER_SOCK = server_sock_for(ROOT)
NOT_AGENTS = {"server", "watch", "share", "runs"}         # arpp's own windows in the tmux session


# Per-user list of arpp projects on this machine (`arpp sessions`); ARPP_HOME moves it (tests do).
HOME = Path(os.environ.get("ARPP_HOME") or Path.home() / ".arpp")
