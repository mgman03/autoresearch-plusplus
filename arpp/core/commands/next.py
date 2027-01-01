"""`arpp next`: the server hands out work.

Instead of every agent reading the status, the help pages and several work pages to decide
what to do, an agent asks for its next piece of work and gets one, with only the context it
needs. What comes first depends on what the agent may do:

  1. its own work that a reviewer sent back, or whose check fails: fix it
  2. the lead: approved handoffs to accept
  3. a reviewer: handoffs waiting for a review
  4. its own work in progress: what to do next with it
     (work it left earlier, 1 and 4, starts with what changed since and "is it still needed?")
  5. new work, from the profile (tasks: the oldest unclaimed backlog task, started for you)

With nothing to do it waits (on the server, which wakes it as soon as something changes) and
says so when the wait is over.
"""
import re
import time

from .. import profile
from ..changes import change_summary, model_summary
from ..idle import idle
from ..ledger import client, require_init, size, wait_change
from ..permissions import caps_of, lead_may_review, other_reviewers, require_agent, review_state, running_agents
from ..reports import clip, stale_conflicts
from ..state import CLOSED, family, last_eval, lease_holder, replay, result_text, summary
from ..paths import STATE
from ..util import Fail, slug
from ..workspace import candidate_dir, tree_diff, version_dir, workspace

DIFF_LINES = 400     # review and accept packets include the diff itself up to this size


def lesson_lines(s, area, skip=()):
    """What earlier work in an area taught: accepted changes and failures with their lessons."""
    out = []
    for e in sorted((e for e in s["experiments"].values() if e["area"] == area and e["id"] not in skip),
                    key=lambda e: e["ts"]):
        if e["status"] == "accepted":
            out.append(f"  accepted {e['id']}: {clip(summary(e), 100)}")
        elif e["status"] == "rejected":
            out.append(f"  failed {e['id']}: {clip(e.get('lesson') or e.get('reason', ''), 110)}")
    return out[-6:]


def change_block(cfg, e, with_diff=False):
    last = last_eval(e)
    base, cand = version_dir(last["base"]), candidate_dir(last["candidate"])
    patch = tree_diff(base, cand)
    L = [f"Change (r{last['rev']} on {last['base']}; check: {last['verdict']} {result_text(last)}):"]
    L += [f"  {x}" for x in change_summary(base, cand, patch)]
    said = model_summary(cfg, patch)
    if said:
        L.append(f"  in words (written by a model, may be wrong): {said}")
    lines = patch.splitlines()
    if with_diff and len(lines) <= DIFF_LINES:
        L += ["", "Diff:", patch.rstrip()]
    elif with_diff:
        L.append(f"  the diff has {len(lines)} lines: `arpp show {e['id']} --diff`")
    return L


def plan_lines(cfg, e):
    return [f"  {k}: {e[k]}" for k in profile.get(cfg).TEXT_FIELDS if e.get(k)]


def latest_objection(e):
    rev = last_eval(e)["rev"] if e["evals"] else 0
    notes = [r for r in e["reviews"] if r["verdict"] == "changes" and r["rev"] == rev]
    return notes[-1] if notes else None


def pick(cfg, s, agent):
    """The next packet for `agent`, or None; for work it left earlier, with a look at whether it is still needed."""
    packet = find(cfg, s, agent)
    m = re.match(r"NEXT for \S+ (?:fix |keep working on )?([\w/.-]+)", packet or "")
    e = s["experiments"].get(m[1].rstrip(";.")) if m else None
    return (still_needed(cfg, s, agent, e) if e and e["agent"] == agent and e["status"] != "handed-off" else "") + packet \
        if packet else None


def find(cfg, s, agent):
    """The next packet itself. May start work (tasks), which appends to the ledger."""
    caps = caps_of(s, cfg, agent)
    prof = profile.get(cfg)
    mine = sorted((e for e in s["experiments"].values() if e["agent"] == agent and e["status"] not in CLOSED),
                  key=lambda e: e["ts"])
    lead = lease_holder(s, cfg) == agent

    # 1. own work sent back by a reviewer, or failing its check
    for e in mine:
        note = latest_objection(e) if e["evals"] else None
        if note:
            return "\n".join([f"NEXT for {agent}: fix {e['id']}; {note['agent']} requested changes.",
                              f"  review: {note['text']}", *plan_lines(cfg, e), "",
                              f"Do: fix it in your workspace, then `arpp {prof.CHECK} {e['id']}` and hand it off "
                              f"again (`arpp handoff {e['id']} --to <lead> \"<what you changed>\"`)."])
        if e["evals"] and prof.check_tree and last_eval(e)["base"] != s["accepted"] and stale_conflicts(s, e, agent):
            return "\n".join([f"NEXT for {agent}: {e['id']} conflicts with {s['accepted']}, which was accepted after "
                              f"you checked it, so it can't be merged automatically.", *plan_lines(cfg, e), "",
                              f"Do: `arpp rebase {e['id']}`, resolve the <<<<<<< markers so both changes work, "
                              f"`arpp {prof.CHECK} {e['id']}`, then hand it off again."])
        if e["evals"] and e.get("class") == "bad" and e["status"] != "handed-off":
            last = last_eval(e)
            tail = last.get("output_tail") or []
            return "\n".join([f"NEXT for {agent}: {e['id']} fails its check ({last['verdict']} {result_text(last)}).",
                              *plan_lines(cfg, e), *(["  last output:"] + [f"    {x}" for x in tail[-8:]] if tail else []),
                              "", f"Do: fix it, then `arpp {prof.CHECK} {e['id']}`. If it can't work, "
                              f"`arpp reject {e['id']} \"<why>\" --lesson \"<one line>\"`."])

    # 2. the lead: handoffs ready to accept
    if lead:
        for e in sorted((e for e in s["experiments"].values() if e["status"] == "handed-off"
                         and e["handoffs"] and e["handoffs"][-1]["to"] == agent), key=lambda e: e["active"]):
            ok, no = review_state(cfg, s, e, last_eval(e)["rev"])
            short = cfg["review"]["required"] and len(ok) < cfg["review"]["min_approvals"]
            if no or (short and not lead_may_review(cfg, s, e)):
                continue
            if last_eval(e)["base"] != s["accepted"] and stale_conflicts(s, e, e["agent"]):
                continue                          # its author has to resolve that first (their next says so)
            h = e["handoffs"][-1]
            if short:
                return "\n".join([f"NEXT for {agent}: review {e['id']} by {e['agent']} yourself, then accept or "
                                  f"reject it: no other reviewer can review it right now.",
                                  *plan_lines(cfg, e), f"  handoff: {clip(h.get('text', ''), 300)}", "",
                                  *change_block(cfg, e, with_diff=True), "",
                                  "Do: check that it does what the plan says, with tests that fail without it, and "
                                  f"breaks nothing else. Then `arpp accept {e['id']} --reviewed \"<what you checked>\"`,"
                                  f" or `arpp reject {e['id']} \"<why>\" --lesson \"<one line>\"`."])
            asked = [n for n in other_reviewers(cfg, s, e) if n in running_agents(s)]
            nobody = "nobody (review is optional" + ("" if asked else "; no reviewer is running, so don't wait for one") + ")"
            return "\n".join([f"NEXT for {agent}: accept or reject {e['id']} by {e['agent']}.",
                              *plan_lines(cfg, e), f"  handoff: {clip(h.get('text', ''), 300)}",
                              f"  approved by: {', '.join(ok) or nobody}", "",
                              *change_block(cfg, e, with_diff=True), "",
                              f"Do: `arpp accept {e['id']}` (work based on an older version is merged and re-checked "
                              f"for you), or `arpp reject {e['id']} \"<why>\" --lesson \"<one line>\"`."])

    # 3. reviewers: handoffs waiting for a review (the lead's approval doesn't count, so not the lead; and
    #    when reviews are optional, only agents whose job is reviewing: developers have their own work)
    if "review" in caps and not lead and (cfg["review"]["required"] or "prereg" not in caps):
        for e in sorted((e for e in s["experiments"].values() if e["status"] == "handed-off"
                         and agent not in family(s, e["agent"])), key=lambda e: e["active"]):
            rev = last_eval(e)["rev"]
            if any(r["agent"] == agent and r["rev"] == rev for r in e["reviews"]):
                continue
            ok, no = review_state(cfg, s, e, rev)
            if len(ok) >= cfg["review"]["min_approvals"] and not no:
                continue                          # enough approvals already
            earlier = [f"  earlier review by {r['agent']} on r{r['rev']}: {r['verdict']}: {clip(r['text'], 250)}"
                       for r in e["reviews"][-3:]]
            return "\n".join([f"NEXT for {agent}: review {e['id']} by {e['agent']}.", *plan_lines(cfg, e),
                              f"  handoff: {clip(e['handoffs'][-1].get('text', ''), 300)}", *earlier, "",
                              *change_block(cfg, e, with_diff=True), "",
                              f"Do: check that it does what the plan says, with tests that fail without it, and "
                              f"breaks nothing else. Then `arpp review {e['id']} approve \"<what you checked>\"` or "
                              f"`arpp review {e['id']} changes \"<the problem and what would fix it>\"`."])

    # 4. own work in progress
    for e in mine:
        if e["status"] == "handed-off":
            continue
        if not e["evals"]:
            return "\n".join([f"NEXT for {agent}: keep working on {e['id']} (not checked yet).", *plan_lines(cfg, e),
                              "", f"Do: change your workspace ({workspace(agent)}/), then `arpp {prof.CHECK} {e['id']}`."])
        to = s["agents"][agent]["parent"] or lease_holder(s, cfg) or "<lead>"
        return "\n".join([f"NEXT for {agent}: {e['id']} passes its check; hand it off.", *plan_lines(cfg, e), "",
                          *change_block(cfg, e), "",
                          f"Do: `arpp handoff {e['id']} --to {to} \"<what changed and how it is tested>\"`."])

    # 5. new work; roles that can't start work get something to look into instead
    if not any(e["status"] != "handed-off" for e in mine):
        packet = prof.next_start(cfg, s, agent) if "prereg" in caps else prof.next_observe(cfg, s, agent)
        if packet:
            return packet
    # 6. the lead, with nothing to integrate and nothing to take: plan more work
    return prof.next_plan(cfg, s, agent) if lead else None


def waiting_on(s, agent):
    """One line on why there is nothing, so the agent knows it isn't stuck."""
    mine = [e["id"] for e in s["experiments"].values() if e["agent"] == agent and e["status"] == "handed-off"]
    return (f"your handed-off work ({', '.join(mine)}) is waiting for review or the lead" if mine
            else "no unclaimed work fits your role right now")


AWAY = 30 * 60       # seconds without working on something: look again before going on


def still_needed(cfg, s, agent, e):
    """Before an agent goes on with work it left (it was stopped, or a session ended): what happened since it last
    touched it, and the order to decide first whether the work still makes sense. "" when nothing did."""
    from ..ledger import events_since
    from ..progress import ago
    from ..util import parse_iso
    evs = list(events_since(0))
    own = [i for i, ev in enumerate(evs) if ev.get("agent") == agent and ev.get("exp") == e["id"]]
    at = evs[own[-1]]["ts"] if own else e["ts"]
    since = evs[own[-1] + 1:] if own else [ev for ev in evs if ev["ts"] > e["ts"]]
    L = []
    for ev in since:
        if ev["kind"] == "accept":
            L.append(f"  - {ev['version']} was accepted: {ev['exp']} by {ev.get('author') or ev['agent']}")
        elif ev["kind"] == "reject" and s["experiments"].get(ev.get("exp"), {}).get("area") == e["area"]:
            L.append(f"  - {ev['exp']} (same area) was closed: {clip(ev.get('lesson') or ev.get('reason', ''), 160)}")
        elif ev["kind"] == "msg" and ev["agent"] != agent and (ev.get("to") == agent or e["id"] in ev.get("text", "")
                                                               or ev["agent"] in (lease_holder(s, cfg), "human")
                                                               and ev.get("to") in (None, "", "all")):
            L.append(f"  - {ev['agent']} wrote: {clip(ev.get('text', ''), 200)}")
    idea = s["ideas"].get(str(e.get("idea")), {})
    if idea.get("status") == "dropped":
        L.append(f"  - #{e['idea']}, which it came from, was dropped")
    try:
        import os
        from ..paths import ROOT
        if os.path.getmtime(ROOT / "program.md") > parse_iso(at).timestamp():
            L.append("  - program.md changed: read it again")
    except OSError:
        pass
    if not L and time.time() - parse_iso(at).timestamp() < AWAY:
        return ""
    more = [f"  - ... and {len(L) - 8} earlier things (`arpp log`)"] if len(L) > 8 else []
    return "\n".join([f"FIRST decide whether {e['id']} is still needed. You last worked on it {ago(at)}"
                      + ("; since then:" if L else "; nothing important happened since."), *more, *L[-8:],
                      f"Not needed any more, already done by others, or aimed at an old goal: `arpp reject {e['id']} "
                      f"\"<why>\" --lesson \"<one line>\"`, then `arpp next`. Still useful, but the situation "
                      f"changed: adapt the plan. Otherwise go on:", "", ""])


FINISHED = {"handoff": "handed off", "review": "reviewed", "accept": "accepted", "reject": "closed"}


def finished_this_session(agent):
    """In a `launch --loop` session: what the agent already finished since the session began.
    One piece per session keeps every session's context small; the loop starts the next one."""
    import os
    from ..ledger import events_since
    marker = STATE / f"wait-{slug(agent)}"
    if not os.environ.get("ARPP_LOOP") or not marker.exists():
        return None
    done = [f"{FINISHED[e['kind']]} {e.get('exp', '')}".strip() for e in events_since(int(marker.read_text()))
            if e.get("agent") == agent and e.get("kind") in FINISHED]
    return ", ".join(done) or None


def succeed_if_due(cfg, agent):
    """Nobody holds the lease (the lead went quiet past [workflow] lease_ttl_minutes) and this
    agent is the best-scoring one to take over: it becomes the lead."""
    from ..ledger import locked
    from ..state import successor
    from .lead import transfer_lead
    with locked():
        s = replay()
        if lease_holder(s, cfg) or successor(s, cfg) != agent:
            return
        old = (s["lease"] or {}).get("holder")
        transfer_lead(s, cfg, agent, agent, f"{old or 'the lead'} went quiet; you are the best model to take over")
    print(f"arpp: {old or 'the lead'} went quiet for over {cfg['workflow']['lease_ttl_minutes']} min and you are next "
          f"you are the best model to take over, so you are the lead now.", flush=True)


def cmd_next(args, cfg):
    agent = require_agent(args)
    require_init()
    try:
        (STATE / f"asked-{slug(agent)}").touch()       # `worked`: the session ran, however short it was
    except OSError:                                    # a sandboxed or remote agent can't write here
        pass
    succeed_if_due(cfg, agent)
    done = finished_this_session(agent)
    if done:
        print(f"You finished a piece of work this session ({done}). End the session now: the next one starts "
              f"with a fresh context, and `arpp next` there gives you the next piece.")
        return
    deadline = time.time() + args.wait
    announced, races = False, 0
    while True:
        seen = size()
        s = replay()
        if agent not in s["agents"]:
            raise Fail(f"{agent} has not joined")
        try:
            packet = pick(cfg, s, agent)
        except Fail as e:                         # e.g. another agent took the same task a moment earlier
            races += 1
            if races > 3:
                raise
            print(f"arpp: {e}; looking again", flush=True)
            continue
        if packet:
            print(packet)
            return
        left = deadline - time.time()
        if left <= 0:
            print(f"Nothing for {agent} after waiting {args.wait} s: {waiting_on(s, agent)}. "
                  "End your session; a new one starts when something arrives.")
            return
        if not announced:
            print(f"Nothing for {agent} yet ({waiting_on(s, agent)}); waiting up to "
                  f"{args.wait} s ...", flush=True)
            announced = True
        with idle(agent):
            wait_change(seen, min(left, 60 if client() else 2))


def register(add):
    p = add("next", cmd_next, "your next piece of work, with what you need to know (waits if there is none)")
    p.add_argument("--wait", type=int, default=600, metavar="SECONDS", help="how long to wait for work (default 600)")
