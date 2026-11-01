"""Command-line entry point: `python3 arpp.py <command>` or `python3 -m arpp <command>`."""
import argparse
import os
import sys

from . import __doc__ as package_doc
from . import ledger
from .commands import hooks, lead, reading, research, setup
from .config import load_config
from .reports import notices, refresh_views
from .state import replay
from .util import Fail

GROUPS = [("setting up and managing agents", setup), ("the research loop", research),
          ("the lead", lead), ("reading the shared state", reading), ("runtime hooks", hooks)]


def build_parser():
    ap = argparse.ArgumentParser(prog="arpp", description=package_doc.split("\n\n")[0],
                                 epilog="Identify yourself with --as <name> or ARPP_AGENT=<name>.")
    ap.add_argument("--as", dest="agent", help="agent name (default: $ARPP_AGENT)")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="<command>")

    def add(name, fn, help_):
        listed = {} if name in INTERNAL else {"help": help_}       # without help=, argparse doesn't list it
        p = sub.add_parser(name, description=help_, **listed)
        p.add_argument("--as", dest="agent", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        p.set_defaults(fn=fn)
        return p

    for _, module in GROUPS:
        module.register(add)
    add("help", lambda args, cfg: ap.print_help(), "list every command")
    return ap


INTERNAL = {"hook", "wait"}   # called by the runtime hooks and by launch --loop, not by people or agents
QUIET = {"status", "inbox", "prompt", "launch", "hook", "wait", "help"}   # commands whose output is the notice, or machine-read


def show_notices(args, cfg):
    """Push what needs attention instead of relying on agents to check (unread, stale, rotate)."""
    agent = getattr(args, "agent", None) or os.environ.get("ARPP_AGENT")
    if not agent or args.cmd in QUIET or getattr(args, "json", False) or not ledger.LEDGER.exists():
        return
    lines = notices(cfg, replay(), agent)
    if lines:
        print("── arpp: " + " · ".join(lines))


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        cfg = load_config()
        before = ledger.size()
        try:
            args.fn(args, cfg)
            show_notices(args, cfg)
        finally:
            # Keep .arpp/views/ in step with the ledger whenever a command changed what they show.
            if ledger.size() != before and ledger.changed_views_since(before):
                with ledger.locked():
                    refresh_views(cfg, replay())
    except Fail as e:
        print(f"arpp: {e}", file=sys.stderr)
        return 1
    return 0
