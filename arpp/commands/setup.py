"""Starting a project and managing agents: init, join, rebase, spawn, retire, roles, prompt, launch."""
from ..config import roster_role
from ..evaluation import evaluate, score_table
from ..ledger import append, locked, require_init
from ..onboarding import launch_command, onboarding, tmux_open
from ..paths import LEDGER, ROOT, VERSIONS, WORK
from ..permissions import caps_of, check_name, require, require_agent
from ..state import lease_holder, replay, role_seats
from ..util import Fail
from ..workspace import (apply_patch, backup, fresh_workspace, rel_path, snapshot, tree_diff, version_dir,
                         workspace, writable_copy)


def cmd_init(args, cfg):
    agent = require_agent(args)
    role = roster_role(cfg, agent) or args.role
    if role not in cfg["roles"] or "accept" not in cfg["roles"][role]["can"]:
        raise Fail(f"init needs a role with 'accept' (the lead); got {role!r}")
    target = ROOT / cfg["goal"]["target"]
    if not target.is_dir():
        raise Fail(f"target directory {target} not found")
    with locked():
        if LEDGER.exists():
            raise Fail("already initialised (delete .arpp/ and work/ to start over)")
        VERSIONS.mkdir(parents=True)
        h = snapshot(target, version_dir("v0"))
        append("init", agent, version="v0", hash=h, role=role, goal=cfg["goal"]["statement"].strip())
        WORK.mkdir(exist_ok=True)
        writable_copy(version_dir("v0"), workspace(agent))
    print(f"initialised: v0 = {cfg['goal']['target']}/ ({h}); {agent} is {role} and holds the lease")
    print("scoring baseline on dev fixtures ...")
    base = evaluate(cfg, version_dir("v0"), cfg["fixtures"]["dev"], cfg["fixtures"]["seeds"])
    if base["errors"]:
        print("BASELINE ERRORS (fix the evaluator before starting agents):\n  " + "\n  ".join(base["errors"]))
    else:
        print(score_table(cfg["fixtures"]["dev"], [("v0", base)]))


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
        raise Fail(f"the roster in research.toml makes {agent} a '{pinned}'")
    r = cfg["roles"].get(role)
    if not r:
        raise Fail(f"unknown role {role!r}; roles: {', '.join(cfg['roles'])}")
    if not pinned and not r["self_join"]:
        raise Fail(f"role '{role}' cannot be self-selected; ask the lead to `arpp assign {agent} {role}`")
    if r["count"] and role_seats(s, role) >= r["count"]:
        raise Fail(f"role '{role}' is full ({r['count']} seats)")
    return role


def cmd_join(args, cfg):
    agent = require_agent(args)
    require_init()
    ws = workspace(agent)
    with locked():
        s = replay()
        role = join_role(cfg, s, agent, args)
        a = s["agents"].get(agent)
        if ws.exists() and not args.reset and a and not a["retired"]:
            raise Fail(f"{rel_path(ws)} exists; use --reset to replace it with the accepted version")
        fresh_workspace(ws, s["accepted"])
        append("join", agent, version=s["accepted"], role=role)
    print(f"{agent} ({role}): workspace {rel_path(ws)}/ = {s['accepted']}. Edit files there only.")


def cmd_rebase(args, cfg):
    """Re-apply your workspace changes on top of the current accepted version."""
    agent = require_agent(args)
    require_init()
    ws = workspace(agent)
    with locked():
        s = replay()
        me = s["agents"].get(agent)
        if not me or not ws.exists():
            raise Fail("join first")
        if me["base"] == s["accepted"]:
            print(f"already based on {s['accepted']}")
            return
        patch = tree_diff(version_dir(me["base"]), ws)
        old = backup(ws)
        writable_copy(version_dir(s["accepted"]), ws)
        clean, out = apply_patch(ws, patch)
        if out:
            print(out)
        append("rebase", agent, version=s["accepted"], from_version=me["base"], clean=clean)
    print(f"rebased {me['base']} -> {s['accepted']}; previous workspace kept at {rel_path(old)}/")
    if not clean:
        print("CONFLICTS: resolve the *.rej files in your workspace before evaluating.")


def cmd_spawn(args, cfg):
    agent = require_agent(args)
    require_init()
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
        append("spawn", agent, child=child, version=s["accepted"], evals_per_hour=args.evals, task=args.task)
    s = replay()
    print(f"spawned {child} (workspace {rel_path(ws)}/, caps: {', '.join(sorted(caps_of(s, cfg, child)))})")
    if args.launch:
        runtime = args.runtime or next((a.get("runtime") for a in cfg["agents"] if a.get("name") == agent), None)
        if not runtime:
            raise Fail("no runtime: pass --runtime or give the parent a runtime in the roster")
        tmux_open(args.session, child.replace("/", "--"), launch_command(cfg, s, child, runtime))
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
    print(f"retired {args.target}; its claims are released, its experiments stay in the ledger")


def cmd_roles(args, cfg):
    s = replay() if LEDGER.exists() else {"agents": {}}
    for name, r in cfg["roles"].items():
        seats = f"{role_seats(s, name)}/{r['count'] or '∞'}"
        members = ", ".join(n for n, a in s["agents"].items()
                            if a["role"] == name and not a["retired"] and not a["parent"])
        how = "self-join" if r["self_join"] else "assigned only"
        print(f"{name:<12} seats {seats:<6} {how:<14} can: {', '.join(r['can']) or '(read/post only)'}")
        if members:
            print(f"{'':<12} members: {members}")
    if cfg["agents"]:
        print("\nroster: " + ", ".join(f"{a['name']}={a['role']}/{a.get('runtime', '?')}" for a in cfg["agents"]))
    gate = cfg["review"]
    print(f"\nreview gate: {'required, ' + str(gate['min_approvals']) + ' approval(s)' if gate['required'] else 'optional'}")


def cmd_prompt(args, cfg):
    require_init()
    print(onboarding(cfg, replay(), args.name))


def cmd_launch(args, cfg):
    require_init()
    roster = [a for a in cfg["agents"] if not args.only or a["name"] in args.only]
    if not roster:
        raise Fail("no agents to launch: add [[agents]] entries (name, role, runtime) to research.toml")
    s = replay()
    cmds = [(a["name"], launch_command(cfg, s, a["name"], a.get("runtime", "manual"), args.loop)) for a in roster]
    if args.print:
        for name, c in cmds:
            print(f"# {name}\n{c}\n")
        return
    for name, c in cmds:
        tmux_open(args.session, name, c)
    print(f"launched {len(cmds)} agents in tmux session '{args.session}': tmux attach -t {args.session}")
    claude_settings = ROOT / ".claude" / "settings.json"
    if any(a.get("runtime") == "claude" for a in roster) and (
            not claude_settings.exists() or 'arpp.py\" hook' not in claude_settings.read_text()):
        print("tip: `arpp hooks install` makes Claude Code agents see their status at start and stops them "
              "editing outside their own workspace")


def register(add):
    p = add("init", cmd_init, "snapshot target/ as v0, score the baseline; you become the lead")
    p.add_argument("--role", default="lead")
    p = add("join", cmd_join, "register and create your workspace from the accepted version")
    p.add_argument("--role", help="role to take (roster entries in research.toml win)")
    p.add_argument("--reset", action="store_true", help="replace your workspace with the accepted version")
    add("rebase", cmd_rebase, "re-apply your workspace changes onto the current accepted version")
    p = add("spawn", cmd_spawn, "create a sub-agent <you>/<name> with its own workspace and budget")
    p.add_argument("name")
    p.add_argument("--task", default="", help="what the sub-agent should do")
    p.add_argument("--evals", type=int, default=0, help="its evals per hour (counted against your budget too)")
    p.add_argument("--launch", action="store_true", help="start it in tmux with your runtime")
    p.add_argument("--runtime", help="runtime from [runtimes] (default: your roster runtime)")
    p.add_argument("--session", default="arpp")
    p = add("retire", cmd_retire, "stop a sub-agent (parent) or any agent (lease holder)")
    p.add_argument("target")
    add("roles", cmd_roles, "roles, seats, permissions, roster and review gate")
    p = add("prompt", cmd_prompt, "print the onboarding prompt for an agent (paste into any runtime)")
    p.add_argument("name")
    p = add("launch", cmd_launch, "start the [[agents]] roster in tmux, one window per agent")
    p.add_argument("--only", nargs="*", help="launch only these names")
    p.add_argument("--print", action="store_true", help="print the commands instead of running them")
    p.add_argument("--loop", action="store_true",
                   help="one experiment per session, restarting fresh (pair with a one-shot runtime: claude-once)")
    p.add_argument("--session", default="arpp")
