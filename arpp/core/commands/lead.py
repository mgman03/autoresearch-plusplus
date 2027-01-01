"""The lead's commands: accept, rollback, lease, assign, handover."""
import shutil
from pathlib import Path

from .. import history, profile
from ..ledger import append, locked, require_init
from ..permissions import caps_of, lead_may_review, other_reviewers, require, require_agent, require_lease, review_state
from ..state import CLOSED, last_eval, lease_holder, replay, role_seats
from ..util import Fail
from ..work import refresh
from ..workspace import candidate_dir, contains_change, snapshot, tree_hash, version_dir


def acceptance_gates(cfg, s, e, override, allow_stale=False, reviewed=None):
    """Everything that must hold before the holdout is run. Returns the review approvals.
    reviewed: the lead's own review, which stands in for a reviewer when nobody else can review."""
    last = last_eval(e)
    if e.get("class") != "good" and not override:
        raise Fail(f"last verdict is '{last['verdict']}'; only good results are accepted "
                   "(--override \"<reason>\" records an explicit exception)")
    if last["base"] != s["accepted"] and not allow_stale:
        raise Fail(f"stale: candidate is based on {last['base']} but {s['accepted']} is accepted. "
                   + profile.get(cfg).stale_hint(e["id"], s["accepted"]))
    parent = s["agents"][e["agent"]]["parent"]
    if parent and not any(h["agent"] == parent for h in e["handoffs"]):
        raise Fail(f"{e['id']} is by a sub-agent; its parent {parent} must review and hand it off first")
    approvals, objections = review_state(cfg, s, e, last["rev"])
    if objections and not override:
        raise Fail(f"changes requested by {', '.join(objections)} (see `arpp show {e['id']}`)")
    short = cfg["review"]["required"] and len(approvals) < cfg["review"]["min_approvals"]
    if short and reviewed and lead_may_review(cfg, s, e):
        return approvals
    if short and reviewed and not override:      # an override (the human lead's decision) still goes through
        raise Fail(f"another reviewer can still review {e['id']} (" + ", ".join(other_reviewers(cfg, s, e))
                   + f"); the lead reviews it itself only when nobody else can, or after "
                   f"{cfg['review'].get('lead_after_minutes', 20)} min without a review")
    if short and not override:
        then = ("The reviewers were asked when it was handed off; `arpp next` offers it to you once it is "
                "approved (do something else meanwhile)" if e["handoffs"] else
                f"Ask a reviewer: `arpp post --to reviewer \"please review {e['id']}\"`")
        raise Fail(f"review required: {len(approvals)}/{cfg['review']['min_approvals']} independent approvals "
                   f"on r{last['rev']}. {then}")
    return approvals



def already_included(s, version, skip):
    """Open experiments whose evaluated change is already part of `version` (e.g. through a
    combination or a re-check that was accepted). They are closed as superseded; they did not fail."""
    out = []
    for e in s["experiments"].values():
        last = last_eval(e)
        if e["id"] == skip or e["status"] in CLOSED or not last:
            continue
        base, cand = version_dir(last["base"]), candidate_dir(last["candidate"])
        if tree_hash(base) != tree_hash(cand) and contains_change(version_dir(version), base, cand):
            out.append(e["id"])
    return out



def cmd_accept(args, cfg):
    agent = require_agent(args)
    require_init()
    prof = profile.get(cfg)
    with locked():
        s = replay()
        require_lease(s, cfg, agent)
        e = s["experiments"].get(args.exp)
        if not e or not e["evals"]:
            raise Fail(f"{args.exp} has no checked candidate")
        if e["status"] in CLOSED:
            raise Fail(f"{args.exp} is already {e['status']}")
        stale = last_eval(e)["base"] != s["accepted"] and prof.check_tree
        acceptance_gates(cfg, s, e, args.override, allow_stale=stale, reviewed=args.reviewed)   # fail early
    if stale:
        refresh(cfg, agent, e, s["accepted"])
    with locked():
        s = replay()
        e = s["experiments"][args.exp]
        approvals = acceptance_gates(cfg, s, e, args.override, reviewed=args.reviewed)
        base_v, last = s["accepted"], last_eval(e)
    try:
        data = prof.accept_check(cfg, agent, e, base_v) or {}
    except profile.Reject as r:
        with locked():
            append("reject", agent, exp=args.exp, reason=r.reason, lesson=r.lesson, **r.data)
        print(f"REJECTED: {r.reason}. Recorded: {r.lesson}.")
        return
    with locked():
        s = replay()
        if s["accepted"] != base_v:
            raise Fail("the accepted version changed meanwhile; re-run accept")
        v = f"v{len(s['versions'])}"
        if version_dir(v).exists():  # left behind by an accept that was killed mid-snapshot
            shutil.rmtree(version_dir(v))
        h = snapshot(candidate_dir(last["candidate"]), version_dir(v))
        parents = [p for p in e.get("parents") or [] if s["experiments"][p]["status"] not in CLOSED]
        superseded = parents + [x for x in already_included(s, v, args.exp) if x not in parents]
        rivals, may_stack = prof.redundant(cfg, s, e, v)
        rivals = {x: f for x, f in rivals.items() if x not in superseded}
        may_stack = {x: f for x, f in may_stack.items() if x not in superseded}
        summary = next((e[k] for k in ("hypothesis", "title") if e.get(k)), "")
        commit = history.record_version(v, version_dir(v), f"accept {args.exp} by {e['agent']}: {summary}",
                                        agent, candidate=f"refs/candidates/{Path(last['candidate']).name}")
        append("accept", agent, exp=args.exp, version=v, hash=h, commit=commit, previous=base_v, author=e["agent"],
               approvals=approvals, override=args.override, lead_review=args.reviewed, superseded=superseded, rivals=rivals,
               may_stack=may_stack, **data)
    print(f"ACCEPTED {args.exp} as {v} (rollback target: {base_v})")
    if superseded:
        print(f"superseded (their changes are now part of {v}): {', '.join(superseded)}")
    for x, fixtures in rivals.items():
        print(f"proposal: {x} looks like a rival ({v} scores at least as well on {', '.join(fixtures)}, and it changes "
              f"the same code; its author is told). To close it: "
              f"arpp reject {x} \"rival of {args.exp}\" --superseded-by {args.exp}")
    if may_stack:
        print(f"{v} is as good on the fixtures these improved, but their changes merge cleanly, so they may "
              f"stack; their authors are asked to re-check or reject: " + ", ".join(may_stack))
    prof.after_accept(cfg, agent, e, v, base_v)


def cmd_rollback(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        require_lease(s, cfg, agent)
        target = args.version or next((d["previous"] for d in reversed(s["decisions"])
                                       if d["kind"] == "accept" and d["version"] == s["accepted"]), None)
        if not target or target not in s["versions"]:
            raise Fail("no rollback target; pass a version id (see `arpp show`)")
        commit = history.record_rollback(target, version_dir(target), args.reason, agent)
        append("rollback", agent, version=target, previous=s["accepted"], reason=args.reason, commit=commit)
    print(f"accepted is now {target}")


def cmd_lease(args, cfg):
    require_init()
    with locked():
        s = replay()
        holder = lease_holder(s, cfg)
        if args.action == "show":
            print(f"lease holder: {holder or 'nobody (free)'}")
            return
        agent = require_agent(args)
        from ..permissions import token_holder
        if args.action in ("give", "release") and token_holder():
            raise Fail("only the human changes who leads (arpp console: l, or `arpp handover NAME`); "
                       "if you stop, the best other model takes over")
        if args.action == "take":
            require(s, cfg, agent, "accept")
            if holder and holder != agent:
                raise Fail(f"{holder} holds the lease; ask them to `arpp lease give {agent}`")
            append("lease", agent, holder=agent)
        elif args.action == "renew":
            require_lease(s, cfg, agent)
            append("lease", agent, holder=agent, renew=True)
        elif args.action == "give":
            require_lease(s, cfg, agent)
            if not args.to:
                raise Fail("lease give needs a recipient")
            transfer_lead(s, cfg, agent, args.to)
        elif args.action == "release":
            require_lease(s, cfg, agent)
            append("lease", agent, holder=None)
    print(f"lease: {replay()['lease']}")


def lead_role(s, cfg):
    """The role that may accept, as the current or last lead has it."""
    holder = (s["lease"] or {}).get("holder")
    if holder and holder in s["agents"]:
        return s["agents"][holder]["role"]
    return next((r for r, spec in cfg["roles"].items() if "accept" in spec["can"]), None)


def transfer_lead(s, cfg, by, to, why=""):
    """Make `to` the lead. If its role can't accept, it swaps roles with the old lead. Untrusted
    `by` is whoever acts: the old lead, the successor itself, or "human"."""
    t = top_level_agent(s, to)
    old = (s["lease"] or {}).get("holder")
    note = f" ({why})" if why else ""
    if "accept" in caps_of(s, cfg, to):
        append("lease", by, holder=to)
        append("msg", by, to=to, text=f"you are the lead now: you hold the lease (accept/rollback/holdout){note}")
        append("msg", by, note=True, text=f"{to} is the lead now{note}; hand off to {to}")
        return
    role = lead_role(s, cfg)
    append("assign", by, target=to, role=role)
    if old and old in s["agents"] and old != to:
        append("assign", by, target=old, role=t["role"])
    append("lease", by, holder=to)
    append("msg", by, to=to, text=f"you are now '{role}' and the lead (read roles/{role}.md){note}")
    append("msg", by, note=True, text=f"{to} is the lead now{note}; hand off to {to}")
    print(f"{to} is now '{role}' and the lead" + (f"; {old} is now '{t['role']}'" if old and old != to else ""))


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
            raise Fail("hand over first: `arpp lease give <agent>` (swaps your roles)")
        append("assign", agent, target=args.target, role=args.role)
    print(f"{args.target} is now '{args.role}'")


def register(add):
    p = add("accept", cmd_accept, "lease holder: final checks, then adopt as the next version")
    p.add_argument("exp")
    p.add_argument("--override", help="bypass verdict/review gates, recording why")
    p.add_argument("--reviewed", help="the lead's own review (what you checked), when no reviewer can review it")
    p = add("rollback", cmd_rollback, "lease holder: return to an earlier version")
    p.add_argument("reason")
    p.add_argument("--version")
    p = add("lease", cmd_lease, "show | take | renew | give <agent> | release (give to a non-lead swaps roles)")
    p.add_argument("action", nargs="?", default="show", choices=["show", "take", "renew", "give", "release"])
    p.add_argument("to", nargs="?")
    p = add("assign", cmd_assign, "lease holder: change an agent's role")
    p.add_argument("target")
    p.add_argument("role")
