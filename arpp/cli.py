"""Command-line entry point: `python3 arpp.py <command>` or `python3 -m arpp <command>`."""
import argparse
import os
import sys

from pathlib import Path

from . import __doc__ as package_doc
from .core import ledger, profile, remote, resources, runners
from .core import sessions as sessions_mod
from .core.commands import console, coord, hooks, lead, next as next_cmd, reading, setup, watch
from .core.config import load_config
from .core.paths import ROOT
from .core.permissions import caps_of, token_holder
from .core.reports import notices, refresh_views
from .core.state import replay
from .core.util import Fail

CORE_GUIDE = Path(__file__).parent / "core" / "guide"
GROUPS = [setup, next_cmd, coord, lead, reading, hooks, watch, console, sessions_mod, runners, resources]


def current_profile():
    """The project's profile, or None outside a project (help still works there)."""
    try:
        return profile.get(load_config())
    except Fail:
        return None


def guide_topics(prof):
    """{topic: page}; the profile's pages win over the core's of the same name."""
    dirs = [CORE_GUIDE] + ([prof.GUIDE] if prof and prof.GUIDE else [])
    return {p.stem: p for d in dirs for p in sorted(Path(d).glob("*.md"))}


class HintingParser(argparse.ArgumentParser):
    """Usage errors say where the right syntax is: agents often guess flags."""

    def error(self, message):
        cmd = self.prog.split()[-1] if " " in self.prog else next(
            (a for a in sys.argv[1:] if a in getattr(self, "commands", ())), "")
        hint = f"see `arpp help {cmd}` for its options" if cmd else "see `arpp help` for the commands"
        self.exit(2, f"{self.prog}: error: {message}\n  {hint}\n")


def build_parser(visible=None):
    """`visible`: the command names `help` lists (None: all)."""
    ap = HintingParser(prog="arpp", description=package_doc.split("\n\n")[0],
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

    prof = current_profile()
    for module in GROUPS + ([prof] if prof else []):
        module.register(add)

    def show_help(args, cfg):
        pages = guide_topics(prof)
        topics = sorted(pages)
        if not args.topic:
            ap.print_help()
            if topics:
                print(f"\nIn depth: arpp help <topic>, one of: {', '.join(topics)}")
        elif args.topic in pages:
            print(pages[args.topic].read_text().rstrip())
        elif args.topic in sub.choices:                        # agents also ask about a command
            sub.choices[args.topic].print_help()
        elif args.topic in ("program", "program.md") and (ROOT / "program.md").exists():
            print((ROOT / "program.md").read_text().rstrip())
        elif args.topic in cfg["roles"] and (ROOT / cfg["roles"][args.topic]["prompt"]).exists():
            print((ROOT / cfg["roles"][args.topic]["prompt"]).read_text().rstrip())   # and about a role
        else:
            raise Fail(f"no help topic {args.topic!r}; topics: {', '.join(topics) or 'none'}; also a command, a role "
                       f"({', '.join(cfg['roles'])}) or `program`")

    add("help", show_help, "list the commands you may run; `help <topic>` explains one thing in depth") \
        .add_argument("topic", nargs="?")
    ap.commands = set(sub.choices)
    return ap


INTERNAL = {"hook", "wait", "stalled", "pick-runtime"}   # called by the runtime hooks and by launch --loop, not by people or agents
HUMAN = {"login", "init", "join", "launch", "hooks", "serve", "remote", "watch", "lead", "console", "invite", "share",
         "handover", "sessions", "new", "setup", "runner"}   # set the project up; refused to launched agents
EVERYONE = {"next", "status", "show", "search", "post", "idea", "help"}
NEEDS = {"handoff": {"handoff"}, "reject": {"prereg", "accept"}, "spawn": {"spawn"}, "retire": {"spawn", "accept"}, "review": {"review"},
         "accept": {"accept"}, "rollback": {"accept"}, "lease": {"accept"}, "assign": {"accept"}}
QUIET = {"login", "pick-runtime", "invite", "share", "git-bridge", "usage-tap", "status", "launch", "hook", "wait", "help", "serve", "remote", "connect", "watch", "lead", "stalled", "console",
         "handover", "runner"}   # commands whose output is the notice, or machine-read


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
    prof = current_profile()
    needs = {**NEEDS, **(prof.NEEDS if prof else {})}
    places = {"run", "runs"} if resources.allowed(load_config(), name) else set()
    return EVERYONE | places | (prof.OPEN if prof else set()) | {c for c, need in needs.items() if need & caps}


def show_notices(args, cfg):
    """Push what needs attention instead of relying on agents to check (unread, stale, rotate)."""
    agent = getattr(args, "agent", None) or os.environ.get("ARPP_AGENT")
    if not agent or args.cmd in QUIET or getattr(args, "json", False) or os.environ.get("ARPP_CONSOLE") \
            or not ledger.exists():
        return
    from .core.commands.reading import news_from_human
    for text in news_from_human(agent):               # runtimes without hooks (Codex) get them here
        print(f"── arpp: the human just wrote to you: {text}")
    lines = notices(cfg, replay(), agent)
    if lines:
        print("── arpp: " + " · ".join(lines))


def ensure_remote_workspace(agent):
    """An agent on another machine gets its workspace there, from its base version via git."""
    from .core.workspace import fresh_workspace, version_dir, workspace
    if workspace(agent).exists() or not ledger.exists():
        return
    s = replay()
    if agent in s["agents"]:
        if not version_dir(s["agents"][agent]["base"]).exists():
            raise Fail(f"can't get {s['agents'][agent]['base']} here: set [git] remote in arpp.toml (the same as on "
                       "the server's machine), or share the project directory")
        fresh_workspace(workspace(agent), s["agents"][agent]["base"])


def ensure_command():
    """Run from a checkout (python3 arpp.py) with no `arpp` on PATH: put a small launcher in a folder on
    PATH that this user can write (~/.local/bin, Homebrew's bin, ...), so `arpp` works from now on. Once,
    for a person at a terminal, never inside an agent."""
    import shutil
    from .core.paths import HOME, TOOL
    if shutil.which("arpp") or not sys.stdin.isatty() or os.environ.get("ARPP_TOKEN") or os.environ.get("ARPP_NO_INSTALL"):
        return
    mark = HOME / "command-installed"
    if mark.exists():
        return
    path = [Path(p).expanduser() for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    home = Path.home()
    dirs = [d for d in path if d.is_dir() and os.access(d, os.W_OK) and (home in d.parents or
                                                                        str(d).startswith(("/opt/homebrew", "/usr/local")))]
    target = (dirs[0] if dirs else home / ".local" / "bin") / "arpp"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{TOOL / "arpp.py"}" "$@"\n')
        target.chmod(0o755)
        HOME.mkdir(parents=True, exist_ok=True)
        mark.write_text(str(target))
    except OSError:
        return
    note = "" if dirs else f" (add {target.parent} to your PATH)"
    print(f"── arpp: installed the `arpp` command at {target}{note}; from now on just type arpp", file=sys.stderr)


def cli():
    """The `arpp` command installed by pip."""
    sys.exit(main())


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv is sys.argv[1:] or argv == sys.argv[1:]:
        ensure_command()
    if not argv:                                   # plain `arpp`: the projects on this machine
        from .core import sessions
        sessions.cmd_sessions()
        return 0
    if argv[0] in ("new", "setup"):                # sets a project up, so it can't need one
        from .core import wizard
        try:
            if argv[0] == "setup":
                return wizard.setup(argv[1:])
            wizard.new_project(argv[1:])
        except Fail as e:
            print(f"arpp: {e}", file=sys.stderr)
            return 1
        return 0
    asks_help = bool({"help", "-h", "--help"} & set(argv))
    args = build_parser(commands_for(argv) if asks_help else None).parse_args(argv)
    try:
        if args.cmd == "connect":                 # sets a project up, so it can't need one
            remote.cmd_connect(args)
            return 0
        if args.cmd == "usage-tap":               # Claude Code's status line in arpp's agent windows
            from .core import usage
            usage.cmd_usage_tap(args)
            return 0
        if args.cmd == "git-bridge":              # git runs it: the code over the lead's arpp port
            remote.cmd_git_bridge(args)
            return 0
        if args.cmd == "sessions":                # works anywhere
            from .core import sessions
            sessions.cmd_sessions(args)
            return 0
        remote.load_env()
        holder = token_holder()
        person = remote.is_person(holder) and remote.connected()
        if holder and args.cmd in HUMAN and not (args.cmd in ("launch", "watch") and remote.connected()) \
                and not (person and args.cmd in ("console", "watch")):
            raise Fail(f"`{args.cmd}` is for the human running the project, not for agents ({holder})")
        if holder and remote.connected():
            remote.sync({**ledger.client().info, "agent": holder})
        cfg = load_config()
        if args.cmd in HUMAN and not holder or args.cmd in ("launch", "console", "watch"):
            from .core import sessions
            from .core.paths import tmux_session_for
            sessions.remember(ROOT, session=tmux_session_for(ROOT))
        if holder and ledger.remote() and not person:
            ensure_remote_workspace(holder)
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
