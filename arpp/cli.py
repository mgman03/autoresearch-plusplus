"""Command-line entry point: `python3 arpp.py <command>` or `python3 -m arpp <command>`."""
import argparse
import os
import sys

from . import __doc__ as package_doc
from . import ledger
from .commands import hooks, lead, reading, research, setup
from .config import load_config
from .paths import GUIDE
from .permissions import caps_of, token_holder
from .reports import notices, refresh_views
from .state import replay
from .util import Fail

GROUPS = [("setting up and managing agents", setup), ("the research loop", research),
          ("the lead", lead), ("reading the shared state", reading), ("runtime hooks", hooks)]


def build_parser(visible=None):
    """`visible`: the command names `help` lists (None: all)."""
    ap = argparse.ArgumentParser(prog="arpp", description=package_doc.split("\n\n")[0],
                                 epilog="Identify yourself with --as <name> or ARPP_AGENT=<name>.")
    ap.add_argument("--as", dest="agent", help="agent name (default: $ARPP_AGENT)")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="<command>")

    def add(name, fn, help_):
        hidden = name in INTERNAL or (visible is not None and name not in visible)
        listed = {} if hidden else {"help": help_}                 # without help=, argparse doesn't list it
        p = sub.add_parser(name, description=help_, **listed)
        p.add_argument("--as", dest="agent", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        p.set_defaults(fn=fn)
        return p

    for _, module in GROUPS:
        module.register(add)
    def show_help(args, cfg):
        topics = sorted(p.stem for p in GUIDE.glob("*.md"))
        if not args.topic:
            ap.print_help()
            if topics:
                print(f"\nIn depth: arpp help <topic>, one of: {', '.join(topics)}")
        elif args.topic in topics:
            print((GUIDE / f"{args.topic}.md").read_text().rstrip())
        elif args.topic in sub.choices:                        # agents also ask about a command
            sub.choices[args.topic].print_help()
        else:
            raise Fail(f"no help topic {args.topic!r}; topics: {', '.join(topics) or 'none'}")

    add("help", show_help, "list the commands you may run; `help <topic>` explains one thing in depth") \
        .add_argument("topic", nargs="?")
    return ap


INTERNAL = {"hook", "wait"}   # called by the runtime hooks and by launch --loop, not by people or agents
HUMAN = {"init", "join", "launch", "hooks", "serve"}   # set the project up; refused to launched agents
EVERYONE = {"status", "show", "search", "post", "idea", "help"}
NEEDS = {"prereg": {"prereg"}, "combine": {"prereg"}, "eval": {"eval"}, "handoff": {"handoff"},
         "reject": {"prereg", "accept"}, "spawn": {"spawn"}, "retire": {"spawn", "accept"}, "review": {"review"},
         "accept": {"accept"}, "rollback": {"accept"}, "lease": {"accept"}, "assign": {"accept"}}
QUIET = {"status", "launch", "hook", "wait", "help", "serve"}   # commands whose output is the notice, or machine-read


def commands_for(argv):
    """What `help` lists for the caller: everything for a human, the commands its role allows for an agent."""
    flag = argv[argv.index("--as") + 1] if "--as" in argv[:-1] else None
    name = flag or os.environ.get("ARPP_AGENT")
    try:
        s = replay() if name and ledger.exists() else None
        if not s or name not in s["agents"]:
            return None
        caps = caps_of(s, load_config(), name)
    except Fail:
        return None
    return EVERYONE | {c for c, need in NEEDS.items() if need & caps}


def show_notices(args, cfg):
    """Push what needs attention instead of relying on agents to check (unread, stale, rotate)."""
    agent = getattr(args, "agent", None) or os.environ.get("ARPP_AGENT")
    if not agent or args.cmd in QUIET or getattr(args, "json", False) or not ledger.exists():
        return
    lines = notices(cfg, replay(), agent)
    if lines:
        print("── arpp: " + " · ".join(lines))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    asks_help = bool({"help", "-h", "--help"} & set(argv))
    args = build_parser(commands_for(argv) if asks_help else None).parse_args(argv)
    try:
        holder = token_holder()
        if holder and args.cmd in HUMAN:
            raise Fail(f"`{args.cmd}` is for the human running the project, not for agents ({holder})")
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
