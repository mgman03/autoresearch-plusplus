"""Starting a project and managing agents: init, join, launch, spawn, retire, and wait (for launch --loop)."""
import argparse
import shlex
import time

import os

from .. import history, profile, remote, server
from ..config import roster_role
from ..idle import idle
from ..ledger import BOOKKEEPING, append, client, events_since, exists, locked, require_init, size, wait_change
from ..onboarding import launch_command, onboarding, tmux_open, tmux_windows
from ..paths import ARPP, ROOT, STATE, VERSIONS, WORK
from ..permissions import caps_of, check_name, issue_token, require, require_agent, revoke_token, token_holder
from ..reports import inbox_lines
from ..state import lease_holder, replay, role_seats
from ..util import Fail, slug
from ..workspace import fresh_workspace, rel_path, scratch, snapshot, version_dir, workspace, writable_copy


def cmd_init(args, cfg):
    agent = require_agent(args)
    role = roster_role(cfg, agent) or args.role
    if role not in cfg["roles"] or "accept" not in cfg["roles"][role]["can"]:
        raise Fail(f"init needs a role with 'accept' (the lead); got {role!r}")
    target = ROOT / cfg["goal"]["target"]
    if not target.is_dir():
        raise Fail(f"target directory {target} not found")
    with locked():
        if exists():
            raise Fail("already initialised (delete .arpp/ and work/ to start over)")
        VERSIONS.mkdir(parents=True)
        h = snapshot(target, version_dir("v0"))
        commit = history.record_version("v0", version_dir("v0"), f"initial {cfg['goal']['target']}/", agent)
        append("init", agent, version="v0", hash=h, commit=commit, role=role, goal=cfg["goal"]["statement"].strip())
        WORK.mkdir(exist_ok=True)
        writable_copy(version_dir("v0"), workspace(agent))
    print(f"initialised: v0 = {cfg['goal']['target']}/ ({h}); {agent} is {role} and holds the lease")
    profile.get(cfg).on_init(cfg, "v0")


def join_role(cfg, s, agent, args):
    """The role an agent (re)joins with, enforcing the roster, self_join and seat limits."""
    a = s["agents"].get(agent)
    if a and a["parent"]:
        if a["retired"]:
            raise Fail(f"{agent} was retired; {a['parent']} can `arpp spawn` it again")
        if not args.reset:
            raise Fail(f"{agent} is a sub-agent; its workspace already exists (use --reset to refresh it)")
        return a["role"]
    if a and not a["retired"]:
        if args.role and args.role != a["role"]:
            raise Fail(f"{agent} is already '{a['role']}'; only the lead can change roles (`arpp assign`)")
        return a["role"]
    pinned = roster_role(cfg, agent)
    role = pinned or args.role or cfg["workflow"]["default_role"]
    if pinned and args.role and args.role != pinned:
        raise Fail(f"the roster in arpp.toml makes {agent} a '{pinned}'")
    r = cfg["roles"].get(role)
    if not r:
        raise Fail(f"unknown role {role!r}; roles: {', '.join(cfg['roles'])}")
    if not pinned and not r["self_join"]:
        raise Fail(f"role '{role}' cannot be self-selected; ask the lead to `arpp assign {agent} {role}`")
    if r["count"] and role_seats(s, role) >= r["count"]:
        raise Fail(f"role '{role}' is full ({r['count']} seats)")
    return role


def cmd_join(args, cfg):
    """Add an agent by hand (`launch` joins the roster itself)."""
    agent = require_agent(args)
    require_init()
    ws = workspace(agent)
    with locked():
        s = replay()
        a = s["agents"].get(agent)
        if ws.exists() and not args.reset and a and not a["retired"]:
            raise Fail(f"{rel_path(ws)} exists; use --reset to replace it with the accepted version")
        role = join_agent(cfg, s, agent, args)
    print(f"{agent} ({role}): workspace {rel_path(ws)}/ = {s['accepted']}. Edit files there only; "
          f"put notes, logs and scripts in {rel_path(scratch(agent))}/.")


def join_agent(cfg, s, agent, args):
    """Register `agent` with a fresh workspace and scratch folder. Call with the lock held."""
    role = join_role(cfg, s, agent, args)
    fresh_workspace(workspace(agent), s["accepted"])
    scratch(agent).mkdir(parents=True, exist_ok=True)
    append("join", agent, version=s["accepted"], role=role)
    return role


def cmd_spawn(args, cfg):
    agent = require_agent(args)
    require_init()
    from ..paths import tmux_session_for
    args.session = getattr(args, "session", None) or tmux_session_for(ROOT)
    child = f"{agent}/{args.name}"
    with locked():
        s = replay()
        if s["agents"].get(agent, {}).get("parent"):
            raise Fail("sub-agents cannot spawn sub-agents")
        require(s, cfg, agent, "spawn")
        check_name(child)
        if child in s["agents"] and not s["agents"][child]["retired"]:
            raise Fail(f"{child} already exists")
        live = [n for n, a in s["agents"].items() if a["parent"] == agent and not a["retired"]]
        if len(live) >= cfg["workflow"]["max_subagents"]:
            raise Fail(f"{agent} already has {len(live)} sub-agents (max {cfg['workflow']['max_subagents']}); retire one")
        ws = workspace(child)
        fresh_workspace(ws, s["accepted"])
        scratch(child).mkdir(parents=True, exist_ok=True)
        append("spawn", agent, child=child, version=s["accepted"], evals_per_hour=args.evals, task=args.task)
    s = replay()
    print(f"spawned {child} (workspace {rel_path(ws)}/, caps: {', '.join(sorted(caps_of(s, cfg, child)))})")
    if args.launch:
        runtime = args.runtime or next((a.get("runtime") for a in cfg["agents"] if a.get("name") == agent), None)
        if not runtime:
            raise Fail("no runtime: pass --runtime or give the parent a runtime in the roster")
        with locked():
            token = issue_token(child)
        tmux_open(args.session, child.replace("/", "--"), launch_command(cfg, s, child, runtime, token=token))
        print(f"launched in tmux session '{args.session}'")
    else:
        print("give this prompt to the sub-agent (a native subagent of your runtime, or a new process):\n")
        print(onboarding(cfg, s, child))


def cmd_retire(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        t = s["agents"].get(args.target)
        if not t or t["retired"]:
            raise Fail(f"no active agent {args.target}")
        if t["parent"] != agent and lease_holder(s, cfg) != agent:
            raise Fail("only the parent or the lease holder can retire an agent")
        if lease_holder(s, cfg) == args.target:
            raise Fail("hand the lease over first")
        append("retire", agent, target=args.target)
        revoke_token(args.target)
    print(f"retired {args.target}; its claims are released, its experiments stay in the ledger")


def open_watch(session):
    """A tmux window following the team (`arpp watch`), unless the session has one already."""
    import subprocess
    have = subprocess.run(["tmux", "list-windows", "-t", session, "-F", "#W"], capture_output=True, text=True).stdout
    if "watch" not in have.split():
        tmux_open(session, "watch", f"cd {shlex.quote(str(ROOT))} && {ARPP} watch")


def mark_session_start(names, loop):
    """Where each loop session begins in the ledger (`wait` moves it on between sessions), so `next`
    can tell an agent that finished its piece to end the session instead of taking more."""
    if loop:
        here = size()
        for name in names:
            (STATE / f"wait-{slug(name)}").write_text(str(here))


def clear_stopped(names):
    """A stopped agent that is started again is running: without this the console showed its old failure for good."""
    with locked():
        for name in names:
            if name in replay()["stalled"]:
                append("resumed", name)


def cmd_launch(args, cfg):
    require_init()
    from ..paths import tmux_session_for
    args.session = args.session or tmux_session_for(ROOT)
    if remote.connected():                # a machine set up by `arpp connect`: start its one agent
        me = token_holder()
        entry = next((a for a in cfg["agents"] if a["name"] == me), {})
        runtime = args.runtime or entry.get("runtime")
        if not runtime:
            raise Fail(f"{me} has no runtime in [[agents]]; pass --runtime (one of {', '.join(cfg['runtimes'])})")
        c = launch_command(cfg, replay(), me, runtime, args.loop, token=os.environ.get("ARPP_TOKEN"))
        if args.print:
            print(f"# {me}\n{c}\n")
            return
        mark_session_start([me], args.loop)
        tmux_open(args.session, me, c)
        open_watch(args.session)
        print(f"launched {me} in tmux session '{args.session}' (window 'watch' follows the team): "
              f"tmux attach -t {args.session}")
        return
    only = [n for x in args.only or [] for n in x.split(",") if n]                   # --only a,b works like --only a --only b
    roster = [a for a in cfg["agents"] if not only or a["name"] in only]
    if not roster:
        raise Fail("no agents to launch: add [[agents]] entries (name, role, runtime) to arpp.toml")
    if not args.print:                   # a second window would be the same agent twice
        up = tmux_windows(args.session)
        busy = [a["name"] for a in roster if a["name"].replace("/", "--") in up]
        roster = [a for a in roster if a["name"] not in busy]
        if busy:
            print(f"already running: {', '.join(busy)}")
        if not roster:
            return
    with locked():                       # join whoever isn't yet, and give everyone a fresh token
        s = replay()
        for a in roster:
            me = s["agents"].get(a["name"])
            if not me or me["retired"]:
                join_agent(cfg, s, a["name"], argparse.Namespace(role=None, reset=False))
        s = replay()
        cmds = [(a["name"], launch_command(cfg, s, a["name"], a.get("runtime", "manual"), args.loop,
                                           token=issue_token(a["name"]))) for a in roster]
    serve = None
    if cfg["server"]["autostart"] and not server.running():
        serve = ("server", f"cd {shlex.quote(str(ROOT))} && {ARPP} serve")
    if args.print:
        for name, c in ([serve] if serve else []) + cmds:
            print(f"# {name}\n{c}\n")
        return
    if serve:
        tmux_open(args.session, *serve)
        for _ in range(50):                                   # agents should find it from the start
            if server.running():
                break
            time.sleep(0.1)
        port = cfg["server"]["port"]
        print("started arpp serve" + (f"; dashboard on http://127.0.0.1:{port}/" if port else ""))
    from ..resources import ensure_runner
    if ensure_runner(cfg, args.session):
        print("started the runner (window 'runs'): it runs the agents' tests on the places in /resources")
    mark_session_start([name for name, _ in cmds], args.loop)
    for name, c in cmds:
        tmux_open(args.session, name, c)
    clear_stopped([name for name, _ in cmds])
    open_watch(args.session)
    print(f"launched {len(cmds)} agents in tmux session '{args.session}' (window 'watch' follows the team): "
          f"tmux attach -t {args.session}")
    claude_settings = ROOT / ".claude" / "settings.json"
    if any(a.get("runtime") == "claude" for a in roster) and (
            not claude_settings.exists() or "hook session-start" not in claude_settings.read_text()):
        print("tip: `arpp hooks install` makes Claude Code agents see their status at start and stops them "
              "editing outside their own workspace")


def cmd_serve(args, cfg):
    if args.stop:
        server.stop()
        print("arpp serve: asked to stop")
        return
    port = cfg["server"]["port"] if args.port is None else args.port
    server.serve(port or None, args.listen or cfg["server"]["listen"] or None)


def cmd_remote(args, cfg):
    """Issue a token for an agent that runs on another machine and print how to start it there."""
    if os.environ.get("ARPP_TOKEN"):
        raise Fail("agents can't issue tokens; run `arpp remote` yourself, outside an agent session")
    check_name(args.name)
    require_init()
    with locked():                       # an agent with a token can't join by itself, so join it here
        s = replay()
        me = s["agents"].get(args.name)
        if not me or me["retired"]:
            print(f"{args.name} joined as {join_agent(cfg, s, args.name, args)}")
        token = issue_token(args.name)
    history.publish_all()
    print(remote.shared_summary(cfg) + "\n")
    print(f"On the other machine (arpp installed, git able to reach the code), in an empty directory:\n\n"
          f"  {remote.connect_line(cfg, token)}\n\n"
          f"It fetches the project, makes {args.name}'s workspace and starts it (--runtime R picks the runtime, "
          f"--no-launch only sets up). The token replaces any earlier one for {args.name}; keep it secret. The "
          f"server connection is not encrypted: use a trusted network or an SSH tunnel. (With this directory "
          f"shared over NFS/SMB instead, export ARPP_ROOT, ARPP_AGENT={args.name}, ARPP_SERVER and ARPP_TOKEN "
          f"there.)")


def cmd_share(args, cfg):
    """The project as a web page for people who install nothing: a link, and a code per person."""
    from .. import people, web
    if os.environ.get("ARPP_TOKEN"):
        raise Fail("only the project's owner shares it")
    require_init()
    if args.stop:
        print("Not shared any more." if web.stop_sharing() else "It wasn't shared.")
        return
    if args.name:
        code = people.web_code(args.name, args.level)
        note = web.ensure_shared() if args.background else web.shared()
        if note:
            print(f"The link:  {note['url']}")
        print(f"{args.name} may {args.level}: {people.LEVEL_TEXT[args.level]}.\n\n  Their code:  {code}\n\n"
              f"They open the link `arpp share` shows and type the code. It works once, for {people.CODE_HOURS} hours; "
              f"that browser stays signed in.\n`arpp invite --remove {args.name}` ends it.")
        return
    web.share(cfg, args.port, local=args.local, wifi=args.wifi, write=args.write)


def cmd_invite(args, cfg):
    """Invite a person to follow the project from their machine, at a level; or list or remove people."""
    from .. import people
    if os.environ.get("ARPP_TOKEN"):
        raise Fail("only the project's owner invites people")
    require_init()
    if args.remove:
        people.remove(args.remove)
        print(f"{args.remove} can no longer connect")
        return
    if not args.name:
        p = people.people()
        if not p:
            print("nobody is invited; `arpp invite NAME --level watch|contribute|manage`")
        for n, v in sorted(p.items()):
            mine = f"  agents: {', '.join(v['agents'])}" if v.get("agents") else ""
            print(f"{n:16} {v['level']:11} {people.LEVEL_TEXT[v['level']]}{mine}")
        return
    note = None
    if args.link:
        from .. import web
        note = web.ensure_shared()                       # first: without a link there is nothing to invite to
    people.invite(args.name, args.level)
    code = people.code_for(args.name)
    did = remote.ensure_listening(link=args.link)
    if note:
        web.ensure_shared(join=True)
    if did:
        print(f"── {did}")
    history.publish_all()
    if note:
        print(f"{args.name} may {args.level}: {people.LEVEL_TEXT[args.level]}.\n\n"
              f"  Their code:  {code}@{note['url'].split('://')[1]}\n\n"
              f"On their machine (arpp installed): `arpp connect` and the whole code, or in `arpp`: n, Join, then the "
              f"code. It works from anywhere, once, for {people.CODE_HOURS} hours. The link lasts as long as you "
              f"share; after a new one they run `arpp connect NEW-LINK` in their copy. Invite only people you "
              f"trust: their code runs here when it is checked. `arpp invite --remove {args.name}` takes it back.")
        return
    import socket
    host = socket.gethostname().split(".")[0]
    print(f"{args.name} may {args.level}: {people.LEVEL_TEXT[args.level]}.\n\n"
          f"  Their code:  {code}\n\n"
          f"On their machine (arpp installed): `arpp connect {code}`, or in `arpp`: n, Join, then the code. It "
          f"finds this computer on the same network by itself; elsewhere: `arpp connect {code}@{host}`. The "
          f"code works once, for {people.CODE_HOURS} hours. Starting and stopping the team stays with you; "
          f"`arpp invite --remove {args.name}` takes it back.")


RETHINK = 120       # seconds a researcher rests after a session without results, before it looks again
NOT_PROGRESS = BOOKKEEPING | {"msg", "join", "rebase", "stalled", "resumed", "connected"}


def cmd_wait(args, cfg):
    """Between `launch --loop` sessions. If the last session got something done, return at once.
    Otherwise wait until something new arrives for this agent (a message, handoff, review or
    decision) or --max seconds pass: an idle agent restarting every few seconds only re-reads
    the same state and asks the same questions. Only items that arrive during the wait count:
    sessions see unread items at start without marking them read, so old ones would end every wait."""
    agent = require_agent(args)
    require_init()
    marker = STATE / f"wait-{slug(agent)}"
    since = int(marker.read_text()) if marker.exists() else 0
    progress = any(e.get("agent") == agent and e.get("kind") not in NOT_PROGRESS for e in events_since(since))
    deadline, seen, unread = time.time() + args.max, -1, None
    s = replay()
    hands_out = not cfg["workflow"]["experiments"] and lease_holder(s, cfg) == agent     # the lead: a message wakes it
    no_work = args.idle and not cfg["workflow"]["experiments"]     # its session ended within seconds: nothing for it to do
    if cfg["project"]["kind"] != "tasks" and "prereg" in caps_of(s, cfg, agent) and not (hands_out or no_work):
        deadline = min(deadline, time.time() + RETHINK)    # it can always look for the next idea: no long rest
    if not progress:
        print(f"arpp: {agent}'s last session changed nothing; waiting for something new (up to {deadline - time.time():.0f} s)",
              flush=True)
    renewed = time.time()
    while not progress and time.time() < deadline:
        if time.time() - renewed > 300:                       # an idle lead is still alive: keep its lease
            renewed = time.time()
            if lease_holder(replay(), cfg) == agent:
                with locked():
                    append("lease", agent, holder=agent, renew=True)
        if size() != seen:                                    # replay only when the ledger grew
            seen = size()
            n = len(inbox_lines(replay(), agent))           # only grows while the agent is away
            if unread is not None and n > unread:
                break
            unread = n
        with idle(agent):
            wait_change(seen, max(0.0, min(deadline - time.time(), 60 if client() else args.poll)))
    marker.write_text(str(size()))


def register(add):
    p = add("init", cmd_init, "snapshot the target as v0 (and check it); you become the lead")
    p.add_argument("--role", default="lead")
    p = add("join", cmd_join, "register and create your workspace from the accepted version")
    p.add_argument("--role", help="role to take (roster entries in arpp.toml win)")
    p.add_argument("--reset", action="store_true", help="replace your workspace with the accepted version")
    p = add("spawn", cmd_spawn, "create a sub-agent <you>/<name> with its own workspace and budget")
    p.add_argument("name")
    p.add_argument("--task", default="", help="what the sub-agent should do")
    p.add_argument("--evals", type=int, default=0, help="its evals per hour (counted against your budget too)")
    p.add_argument("--launch", action="store_true", help="start it in tmux with your runtime")
    p.add_argument("--runtime", help="runtime from [runtimes] (default: your roster runtime)")
    p.add_argument("--session", help="tmux session (default: arpp-<project directory>)")
    p = add("retire", cmd_retire, "stop a sub-agent (parent) or any agent (lease holder)")
    p.add_argument("target")
    p = add("launch", cmd_launch, "start the [[agents]] roster in tmux, one window per agent")
    p.add_argument("--only", nargs="*", help="launch only these names")
    p.add_argument("--print", action="store_true", help="print the commands instead of running them")
    p.add_argument("--loop", action="store_true",
                   help="one experiment per session, restarting fresh (pair with a one-shot runtime: claude-once)")
    p.add_argument("--session", help="tmux session (default: arpp-<project directory>)")
    p.add_argument("--runtime", help="on a machine set up by `arpp connect`: the runtime to start the agent with")
    p = add("serve", cmd_serve, "run the local server that owns the ledger, with a dashboard (launch starts it)")
    p.add_argument("--port", type=int, help="dashboard port (default [server] port; 0: no dashboard)")
    p.add_argument("--stop", action="store_true", help="stop a running server")
    p.add_argument("--listen", metavar="HOST:PORT",
                   help="also take agents on other machines over TCP (they need a token: `arpp remote`)")
    p = add("remote", cmd_remote, "issue a token for an agent on another machine sharing this directory")
    p.add_argument("name")
    p.add_argument("--role", help="its role, if it hasn't joined yet (default: from [[agents]] or the profile)")
    p.set_defaults(reset=False)
    p = add("share", cmd_share, "show the project as a web page others can open without installing anything; with a "
            "name: a sign-in code for that person")
    p.add_argument("name", nargs="?")
    p.add_argument("--level", choices=("watch", "contribute", "manage"), default="watch")
    p.add_argument("--local", action="store_true", help="no public link: only this computer can open it")
    p.add_argument("--wifi", action="store_true", help="no public link: devices on the same network can open it "
                   "(not encrypted: for a network you trust)")
    p.add_argument("--write", action="store_true", help="let people with the level contribute or manage send "
                   "messages, ideas and tasks from the page (without it the page is read-only for everyone)")
    p.add_argument("--background", action="store_true", help="with a name: also start the link, in its own tmux "
                   "window, if there is none yet")
    p.add_argument("--stop", action="store_true", help="end the link")
    p.add_argument("--port", type=int, default=0, help=argparse.SUPPRESS)
    p = add("invite", cmd_invite, "invite a person to follow the project from their machine (watch, contribute "
            "or manage); no name lists them")
    p.add_argument("name", nargs="?")
    p.add_argument("--level", choices=("watch", "contribute", "manage"), default="contribute")
    p.add_argument("--link", action="store_true", help="they join from anywhere, through a Cloudflare link "
                   "(encrypted; only this computer needs cloudflared) instead of the local network")
    p.add_argument("--remove", metavar="NAME", help="take an invitation back")
    p = add("connect", None, "on another machine: connect this directory to the lead's server and start the agent")
    p.add_argument("address", metavar="HOST:PORT|CODE", help="the owner's address, or an invitation code alone")
    p.add_argument("token", nargs="?")
    p.add_argument("--dir", help="where to put the project (default: here)")
    p.add_argument("--git", metavar="URL", help="get the code from this git URL instead of the lead's arpp port")
    p.add_argument("--runtime", help="the runtime to start the agent with (default: its [[agents]] entry)")
    p.add_argument("--no-launch", action="store_true", help="set up only; start the agent yourself")
    add("usage-tap", None, "used by Claude Code's status line in agent windows: notes subscription usage and cost")
    p = add("git-bridge", None, "used by git on a connected machine: fetch and push code over the lead's port")
    p.add_argument("address", metavar="HOST:PORT")
    p.add_argument("service")
    p = add("wait", cmd_wait, "used by launch --loop: after an idle session, wait until something is new")
    p.add_argument("--max", type=int, default=900, help="give up waiting after this many seconds")
    p.add_argument("--idle", action="store_true", help="the last session ended within seconds: no work for it, rest longer")
    p.add_argument("--poll", type=float, default=5.0, help=argparse.SUPPRESS)
