"""The lead's commands: accept, rollback, lease, assign, handover."""
import shutil

from ..evaluation import budget_check, compare, evaluate, score_table
from ..experiments import auto_recheck
from ..ledger import append, locked, require_init
from ..paths import ROOT
from ..permissions import caps_of, require, require_agent, require_lease, review_state
from ..reports import write_checkpoint
from ..state import CLOSED, last_eval, lease_holder, replay, role_seats
from ..util import Fail, fmt
from ..workspace import snapshot, version_dir


def acceptance_gates(cfg, s, e, override):
    """Everything that must hold before the holdout is run. Returns the review approvals."""
    last = last_eval(e)
    if last["verdict"] != "promising" and not override:
        raise Fail(f"last verdict is '{last['verdict']}'; only 'promising' candidates are accepted "
                   "(--override \"<reason>\" records an explicit exception)")
    if last["base"] != s["accepted"]:
        raise Fail(f"stale: candidate is based on {last['base']} but {s['accepted']} is accepted. "
                   f"The author must `arpp rebase` and re-evaluate (or `arpp combine` it onto {s['accepted']}).")
    parent = s["agents"][e["agent"]]["parent"]
    if parent and not any(h["agent"] == parent for h in e["handoffs"]):
        raise Fail(f"{e['id']} is by a sub-agent; its parent {parent} must review and hand it off first")
    approvals, objections = review_state(cfg, s, e, last["rev"])
    if objections and not override:
        raise Fail(f"changes requested by {', '.join(objections)} (see `arpp show {e['id']}`)")
    if cfg["review"]["required"] and len(approvals) < cfg["review"]["min_approvals"] and not override:
        raise Fail(f"review required: {len(approvals)}/{cfg['review']['min_approvals']} independent approvals "
                   f"on r{last['rev']}. Ask a reviewer: `arpp post --to <reviewer> \"please review {e['id']}\"`")
    return approvals


def holdout_check(cfg, exp_id, cand_dir, base_v):
    """Score the candidate on the holdout fixtures. Returns (summary or None, per-fixture scores)."""
    holdout, seeds = cfg["fixtures"]["holdout"], cfg["fixtures"]["seeds"]
    if not holdout:
        return None, {}
    print(f"holdout: {exp_id} vs {base_v} on {len(holdout)} fixtures ...")
    hb = evaluate(cfg, version_dir(base_v), holdout, seeds)
    hc = evaluate(cfg, cand_dir, holdout, seeds)
    print(score_table(holdout, [(base_v, hb), ("candidate", hc)]))
    _, imp, worst = compare(cfg, hc, hb)
    return ({"improvement": imp, "worst_fixture": worst, "errors": hc["errors"]},
            {"holdout_scores": hc["scores"], "holdout_base_scores": hb["scores"]})


def cmd_accept(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        require_lease(s, cfg, agent)
        e = s["experiments"].get(args.exp)
        if not e or not e["evals"]:
            raise Fail(f"{args.exp} has no evaluated candidate")
        if e["status"] in CLOSED:
            raise Fail(f"{args.exp} is already {e['status']}")
        approvals = acceptance_gates(cfg, s, e, args.override)
        budget_check(s, cfg, agent)
        append("eval_start", agent, exp=args.exp, holdout=True)
        base_v, last = s["accepted"], last_eval(e)
    hold, hold_scores = holdout_check(cfg, args.exp, ROOT / last["candidate"], base_v)
    with locked():
        s = replay()
        if s["accepted"] != base_v:
            raise Fail("accepted version changed during holdout; re-run accept")
        if hold and (hold["errors"] or hold["improvement"] < -cfg["metric"]["holdout_tolerance"]):
            reason = "holdout errors" if hold["errors"] else f"holdout regressed {fmt(hold['improvement'], True)}"
            append("reject", agent, exp=args.exp, reason=reason, holdout=hold,
                   lesson="dev gain did not generalise to the holdout fixtures")
            print(f"REJECTED: {reason}. Recorded; the dev gain did not generalise.")
            return
        v = f"v{len(s['versions'])}"
        if version_dir(v).exists():  # left behind by an accept that was killed mid-snapshot
            shutil.rmtree(version_dir(v))
        h = snapshot(ROOT / last["candidate"], version_dir(v))
        append("accept", agent, exp=args.exp, version=v, hash=h, previous=base_v, author=e["agent"],
               dev_improvement=last["improvement"], holdout=hold, approvals=approvals, override=args.override,
               **hold_scores)
        superseded = [p for p in e.get("parents") or [] if s["experiments"][p]["status"] not in CLOSED]
    print(f"ACCEPTED {args.exp} as {v} (rollback target: {base_v})")
    if superseded:
        print(f"superseded (their changes are now part of {v}): {', '.join(superseded)}")
    write_checkpoint(cfg, replay())
    auto_recheck(cfg, agent, args.exp, v, base_v)


def cmd_rollback(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        require_lease(s, cfg, agent)
        target = args.version or next((d["previous"] for d in reversed(s["decisions"])
                                       if d["kind"] == "accept" and d["version"] == s["accepted"]), None)
        if not target or target not in s["versions"]:
            raise Fail("no rollback target; pass a version id (see `arpp log`)")
        append("rollback", agent, version=target, previous=s["accepted"], reason=args.reason)
    print(f"accepted is now {target}")
    write_checkpoint(cfg, replay())


def cmd_lease(args, cfg):
    require_init()
    with locked():
        s = replay()
        holder = lease_holder(s, cfg)
        if args.action == "show":
            print(f"lease holder: {holder or 'nobody (free)'}")
            return
        agent = require_agent(args)
        if args.action == "take":
            require(s, cfg, agent, "accept")
            if holder and holder != agent:
                raise Fail(f"{holder} holds the lease; ask them to `arpp lease give {agent}`")
            append("lease", agent, holder=agent)
        elif args.action == "renew":
            require_lease(s, cfg, agent)
            append("lease", agent, holder=agent)
        elif args.action == "give":
            require_lease(s, cfg, agent)
            if not args.to:
                raise Fail("lease give needs a recipient")
            if "accept" not in caps_of(s, cfg, args.to):
                raise Fail(f"{args.to} has no 'accept' capability; use `arpp handover {args.to}` to swap roles")
            append("lease", agent, holder=args.to)
            append("msg", agent, to=args.to, text="you now hold the lease (accept/rollback/holdout)")
        elif args.action == "release":
            require_lease(s, cfg, agent)
            append("lease", agent, holder=None)
    print(f"lease: {replay()['lease']}")


def top_level_agent(s, name):
    t = s["agents"].get(name)
    if not t or t["retired"] or t["parent"]:
        raise Fail(f"{name} is not an active top-level agent")
    return t


def cmd_assign(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        require_lease(s, cfg, agent)
        t = top_level_agent(s, args.target)
        r = cfg["roles"].get(args.role)
        if not r:
            raise Fail(f"unknown role {args.role!r}")
        if r["count"] and role_seats(s, args.role) >= r["count"] and t["role"] != args.role:
            raise Fail(f"role '{args.role}' is full ({r['count']} seats)")
        if args.target == agent and "accept" not in r["can"]:
            raise Fail("hand over first: `arpp handover <agent>`")
        append("assign", agent, target=args.target, role=args.role)
    print(f"{args.target} is now '{args.role}'")


def cmd_handover(args, cfg):
    """Swap roles with another agent and give them the lease."""
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        require_lease(s, cfg, agent)
        t = top_level_agent(s, args.to)
        mine, theirs = s["agents"][agent]["role"], t["role"]
        append("assign", agent, target=args.to, role=mine)
        append("assign", agent, target=agent, role=theirs)
        append("lease", agent, holder=args.to)
        append("msg", agent, to=args.to, text=f"you are now '{mine}' and hold the lease (read roles/{mine}.md)")
    print(f"{args.to} is now '{mine}' with the lease; {agent} is now '{theirs}'")


def register(add):
    p = add("accept", cmd_accept, "lease holder: gates + holdout check, then adopt as the next version")
    p.add_argument("exp")
    p.add_argument("--override", help="bypass verdict/review gates, recording why")
    p = add("rollback", cmd_rollback, "lease holder: return to an earlier version")
    p.add_argument("reason")
    p.add_argument("--version")
    p = add("lease", cmd_lease, "show | take | renew | give <agent> | release")
    p.add_argument("action", nargs="?", default="show", choices=["show", "take", "renew", "give", "release"])
    p.add_argument("to", nargs="?")
    p = add("assign", cmd_assign, "lease holder: change an agent's role")
    p.add_argument("target")
    p.add_argument("role")
    p = add("handover", cmd_handover, "lease holder: swap roles with another agent and give them the lease")
    p.add_argument("to")
