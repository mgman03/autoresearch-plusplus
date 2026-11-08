"""Where everything lives. The project root is the directory containing the arpp package,
unless $ARPP_ROOT says otherwise."""
import hashlib
import os
from pathlib import Path

ROOT = Path(os.environ.get("ARPP_ROOT") or Path(__file__).resolve().parent.parent)
CONFIG = ROOT / "research.toml"
STATE = ROOT / ".arpp"
LEDGER = STATE / "ledger.jsonl"
LOCK = STATE / "lock"
VERSIONS = STATE / "versions"
CANDIDATES = STATE / "candidates"
RESULTS = STATE / "results"
VIEWS = STATE / "views"
HISTORY = STATE / "history.git"  # versions and candidates as git commits (see history.py)
TOKENS = STATE / "tokens.json"  # sha256 of each launched agent's ARPP_TOKEN
GUIDE = ROOT / "guide"         # `arpp help <topic>`
WORK = ROOT / "work"
AUTO_WORK = WORK / ".auto"      # workspaces of automatic re-checks (see combine.py)
# `arpp serve` listens here. Unix socket paths are limited to about 104 bytes, so long project
# paths fall back to a short name in /tmp.
SERVER_SOCK = STATE / "server.sock"
if len(str(SERVER_SOCK)) > 100:
    SERVER_SOCK = Path("/tmp") / f"arpp-{hashlib.sha256(str(ROOT).encode()).hexdigest()[:16]}.sock"
