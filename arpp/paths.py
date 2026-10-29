"""Where everything lives. The project root is the directory containing the arpp package,
unless $ARPP_ROOT says otherwise."""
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
WORK = ROOT / "work"
AUTO_WORK = WORK / ".auto"      # workspaces of automatic re-checks (see combine.py)
CHECKPOINT = ROOT / "CHECKPOINT.md"
