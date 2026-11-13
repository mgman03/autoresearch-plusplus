"""The shared state, rebuilt by replaying the ledger from the start.

Experiment lifecycle (see docs/img/lifecycle-*.png):
  registered -> promising | mixed | no-effect | worse | invalid | no-synergy   (eval)
             -> handed-off                                                     (handoff)
             -> accepted | rejected | superseded                               (closed)
A combination records its parents; when it is accepted, its still-open parents become
`superseded` because their changes are now part of the accepted version. So does any other
open experiment whose change the new version already contains (the accept event lists them).
"""
import datetime as dt
from collections import Counter

from .ledger import events
from .util import fmt, iso, now, parse_iso

CLOSED = {"accepted", "rejected", "superseded"}


def failed(e):
    """Rejected, or still open with a check that came out bad (worse, failing tests, ...)."""
    return e["status"] == "rejected" or (e["status"] not in CLOSED | {"registered", "handed-off"}
                                         and e.get("class") == "bad")


def summary(e):
    """One line on what a piece of work tries: the profile's main plan field."""
    return e.get("hypothesis") or e.get("title") or ""


def result_text(ev):
    """A check's result in a few words, e.g. '+2.10%' or '12/12 tests pass'."""
    if ev.get("result"):
        return ev["result"]
    return fmt(ev["improvement"], True) if ev.get("improvement") is not None else ""


def replay(evs=None):
    s = {"versions": {}, "accepted": None, "lease": None, "agents": {}, "claims": {},
         "experiments": {}, "messages": [], "cursors": {}, "evals": [], "decisions": [], "ideas": {},
         "succession": [], "stalled": set()}
    for seq, ev in enumerate(events() if evs is None else evs):
        ev["seq"] = seq                                       # position in the ledger: orders reads and messages
        APPLY.get(ev["kind"], lambda s, ev: None)(s, ev)
        s.setdefault("seen", {})[ev["agent"]] = ev["ts"]          # each agent's last sign of life
        if s["lease"] and ev["agent"] == s["lease"]["holder"] and ev["kind"] != "stalled":
            s["lease"]["renewed"] = ev["ts"]                  # a lead that does anything is alive
        e = s["experiments"].get(ev.get("exp"))
        if e:
            e["active"] = ev["ts"]                            # last time anything happened to it
    s["claims"] = derived_claims(s)
    failed = {}                                               # every rejected attempt at a backlog task
    for x in s["experiments"].values():
        if x.get("idea") is not None and x["status"] == "rejected":
            failed.setdefault(str(x["idea"]), []).append(x["id"])
    for n, i in s["ideas"].items():
        if i.get("backlog") and failed.get(n):
            i["tried"] = failed[n]
    for i in s["ideas"].values():                             # a taken idea is tried once its work closes
        e = s["experiments"].get(i.get("exp"))
        if not e or i.get("by"):                              # closed by hand as done elsewhere: stays done
            continue
        if not i.get("backlog"):
            i["status"] = "tried" if e["status"] in CLOSED else "taken"
        elif e["status"] == "rejected":                       # a backlog task whose work failed is open again
            i.update(status="open", exp=None)
        else:
            i["status"] = "done" if e["status"] in CLOSED else "taken"
    return s


def derived_claims(s):
    """An area is claimed while its author has an experiment there that is still being worked on:
    registered or evaluated, not yet handed off or closed. Combinations claim nothing (they build
    on others' results). Claims are never stored, so they can't be forgotten; see live_claims()
    for the inactivity limit."""
    out = {}
    for e in sorted(s["experiments"].values(), key=lambda e: e.get("active", e["ts"])):
        author = s["agents"].get(e["agent"], {})
        if e["status"] in CLOSED or e["status"] == "handed-off" or e.get("parents") or author.get("retired"):
            continue
        out[e["area"]] = {"agent": e["agent"], "exp": e["id"], "since": e["ts"],
                          "active": e.get("active", e["ts"]), "note": summary(e)}
    return out


def open_ideas(s, cfg):
    """Ideas nobody has taken up or dropped, newer than [workflow] idea_ttl_hours (backlog items
    are listed separately)."""
    cutoff = iso(now() - dt.timedelta(hours=cfg["workflow"]["idea_ttl_hours"]))
    return {n: i for n, i in s["ideas"].items() if i["status"] == "open" and i["ts"] >= cutoff and not i.get("backlog")}


def open_backlog(s):
    """Backlog items (filed work, e.g. tasks) nobody is working on. They never lapse."""
    return {n: i for n, i in s["ideas"].items() if i["status"] == "open" and i.get("backlog")}


def live_claims(s, cfg):
    """Claims whose experiment had activity within [workflow] claim_ttl_minutes."""
    cutoff = iso(now() - dt.timedelta(minutes=cfg["workflow"]["claim_ttl_minutes"]))
    return {a: c for a, c in s["claims"].items() if c["active"] >= cutoff}


def _init(s, ev):
    s["versions"][ev["version"]] = {"id": ev["version"], "hash": ev["hash"], "exp": None, "ts": ev["ts"]}
    s["accepted"] = ev["version"]
    s["agents"][ev["agent"]] = {"role": ev["role"], "base": ev["version"], "parent": None, "retired": False}
    s["lease"] = {"holder": ev["agent"], "renewed": ev["ts"]}


def _join(s, ev):
    old = s["agents"].get(ev["agent"], {})
    s["agents"][ev["agent"]] = {**old, "role": ev.get("role", old.get("role")), "base": ev["version"],
                                "parent": old.get("parent"), "retired": False}


def _spawn(s, ev):
    s["agents"][ev["child"]] = {"role": s["agents"][ev["agent"]]["role"], "base": ev["version"],
                                "parent": ev["agent"], "retired": False,
                                "evals_per_hour": ev.get("evals_per_hour", 0), "task": ev.get("task", "")}


def _retire(s, ev):
    s["agents"][ev["target"]]["retired"] = True


def _prereg(s, ev):
    e = {**ev["plan"], "id": ev["exp"], "agent": ev["agent"], "ts": ev["ts"], "status": "registered",
         "evals": [], "reviews": [], "handoffs": [], "children": []}
    s["experiments"][ev["exp"]] = e
    idea = s["ideas"].get(str(e.get("idea")))
    if idea:
        idea.update(status="taken", exp=ev["exp"])
    for p in e.get("parents") or []:
        s["experiments"][p]["children"].append(ev["exp"])


def _eval_done(s, ev):
    e = s["experiments"][ev["exp"]]
    e["evals"].append(ev)
    e["status"] = ev["verdict"]
    e["class"] = ev.get("class") or ("good" if ev["verdict"] in ("promising", "passing") else "bad")
    if ev.get("lesson"):
        e["auto_lesson"] = ev["lesson"]


def _handoff(s, ev):
    e = s["experiments"][ev["exp"]]
    e["status"] = "handed-off"
    e["handoffs"].append({"agent": ev["agent"], "to": ev["to"], "ts": ev["ts"], "text": ev.get("text", "")})
    s["messages"].append(ev)


def _review(s, ev):
    e = s["experiments"][ev["exp"]]
    e["reviews"].append(ev)
    s["messages"].append({**ev, "to": e["agent"], "text": f"{ev['verdict'].upper()}: {ev['text']}"})


def _amend(s, ev):
    e = s["experiments"][ev["exp"]]
    before = {k: e.get(k, "") for k in ev["fields"]}
    e.setdefault("amendments", []).append({"ts": ev["ts"], "agent": ev["agent"], "before": before,
                                           "fields": sorted(ev["fields"])})
    e.update(ev["fields"])


def _tag(s, ev):
    e = s["experiments"][ev["exp"]]
    e["tags"] = sorted(set(e.get("tags") or []) | set(ev["tags"]))


def _accept(s, ev):
    s["versions"][ev["version"]] = {"id": ev["version"], "hash": ev["hash"], "exp": ev["exp"], "ts": ev["ts"]}
    s["accepted"] = ev["version"]
    e = s["experiments"][ev["exp"]]
    e["status"] = "accepted"
    for p in ev.get("superseded", e.get("parents") or []):     # older ledgers only recorded parents
        parent = s["experiments"][p]
        if parent["status"] not in CLOSED:
            parent["status"], parent["superseded_by"] = "superseded", ev["exp"]
    for p, fixtures in (ev.get("rivals") or {}).items():          # proposed only: the lead decides
        x = s["experiments"][p]
        x["rival_of"] = {"exp": ev["exp"], "fixtures": fixtures}
        s["messages"].append({"ts": ev["ts"], "seq": ev["seq"], "kind": "msg", "agent": ev["agent"],
                              "to": x["agent"], "exp": p, "text": f"{p} looks like a rival of {ev['exp']}, accepted as "
                                      f"{ev['version']}: it scores at least as well on {', '.join(fixtures)} and changes "
                                      f"the same code. The lead may close {p} as superseded; if it does something the "
                                      f"fixtures don't measure, say so (arpp post --to {ev['agent']})"})
    for p, fixtures in (ev.get("covered") or {}).items():          # older ledgers closed rivals at once
        x = s["experiments"][p]
        x["covered"] = fixtures
        s["messages"].append({"ts": ev["ts"], "seq": ev["seq"], "kind": "msg", "agent": ev["agent"],
                              "to": x["agent"], "exp": p, "text": f"closed {p} as superseded: {ev['version']} scores at least as well on "
                                      f"{', '.join(fixtures)}. If it does something the fixtures don't measure, "
                                      f"re-check it on top: arpp combine {p}-on-{ev['version']} {p}"})
    for p, fixtures in (ev.get("may_stack") or {}).items():
        x = s["experiments"][p]
        s["messages"].append({"ts": ev["ts"], "seq": ev["seq"], "kind": "msg", "agent": ev["agent"],
                              "to": x["agent"], "exp": p, "text": f"{ev['version']} is already as good as {p} on {', '.join(fixtures)}, but "
                                      f"your change merges cleanly, so the two may stack. Re-check it on top "
                                      f"(arpp combine {p}-on-{ev['version']} {p}) or reject it"})
    s["decisions"].append(ev)


def _reject(s, ev):
    e = s["experiments"][ev["exp"]]
    e["closed_on"] = s["accepted"]               # the version it was given up on
    if ev.get("superseded_by"):                  # closed because other work does the job: not a failure
        e.update(status="superseded", superseded_by=ev["superseded_by"], reason=ev["reason"])
    else:
        e.update(status="rejected", reason=ev["reason"], lesson=ev.get("lesson", ""))
    s["decisions"].append(ev)


def _rollback(s, ev):
    s["accepted"] = ev["version"]
    s["decisions"].append(ev)


APPLY = {
    "init": _init,
    "join": _join,
    "rebase": lambda s, ev: s["agents"][ev["agent"]].update(base=ev["version"]),
    "spawn": _spawn,
    "retire": _retire,
    "assign": lambda s, ev: s["agents"][ev["target"]].update(role=ev["role"]),
    "prereg": _prereg,
    "eval_start": lambda s, ev: s["evals"].append({"ts": ev["ts"], "agent": ev["agent"], "exp": ev.get("exp"),
                                                   "holdout": ev.get("holdout", False)}),
    "eval_done": _eval_done,
    "handoff": _handoff,
    "review": _review,
    "tag": _tag,
    "amend": _amend,
    "msg": lambda s, ev: s["messages"].append(ev),
    "idea": lambda s, ev: s["ideas"].update({str(ev["n"]): {
        "n": ev["n"], "agent": ev["agent"], "area": ev["area"], "text": ev["text"], "why": ev.get("why", ""),
        "ts": ev["ts"], "status": "open", "exp": None, "backlog": ev.get("backlog", False),
        "size": ev.get("size", "normal"), "for": ev.get("for")}}),
    "idea_drop": lambda s, ev: s["ideas"][str(ev["n"])].update(status="done" if ev.get("by") else "dropped",
                                                                 **({"exp": ev["by"], "by": ev["by"]} if ev.get("by") else {})),
    "read": lambda s, ev: s["cursors"].update({ev["agent"]: ev["seq"]}),   # everything before it was shown
    "accept": _accept,
    "reject": _reject,
    "rollback": _rollback,
    "lease": lambda s, ev: s.update(lease={"holder": ev["holder"], "renewed": ev["ts"]} if ev["holder"] else None),
    "succession": lambda s, ev: s.update(succession=list(ev["order"])),
    "stalled": lambda s, ev: s["stalled"].add(ev["agent"]),
    "resumed": lambda s, ev: s["stalled"].discard(ev["agent"]),
}


# ---------------------------------------------------------------- derived queries

def lease_holder(s, cfg):
    lease = s["lease"]
    if not lease:
        return None
    if now() - parse_iso(lease["renewed"]) > dt.timedelta(minutes=cfg["workflow"]["lease_ttl_minutes"]):
        return None
    return lease["holder"]


def successor(s, cfg, exclude=()):
    """Who takes over as lead: the best-scoring agent (see default_order) that is active, not stalled
    and not excluded. Without an order set, the agents by their model's benchmark score, best first."""
    for name in default_order(cfg, s):
        a = s["agents"].get(name)
        if a and not a["retired"] and not a["parent"] and name not in s["stalled"] and name not in exclude:
            return name
    return None


TIER_PREFS = {"strong": ["hard", "normal", "easy"], "normal": ["normal", "easy", "hard"], "fast": ["easy", "normal"]}


def tier_of(cfg, name):
    """How capable an agent's model is: "strong", "normal" or "fast". [[agents]] tier = ... wins;
    otherwise its benchmark score decides (see models.py); an unknown model counts as normal."""
    from .models import agent_score, tier
    entry = next((a for a in cfg["agents"] if a.get("name") == name.split("/")[0]), {})
    if entry.get("tier") in TIER_PREFS:
        return entry["tier"]
    return tier(agent_score(cfg, name))


def default_order(cfg, s):
    """Who leads next if the lead stops: the agents by their model's score, best first
    (unknown models last; agents whose runtime runs nothing never)."""
    from .models import agent_score, runs_nothing
    out = []
    for n, a in s["agents"].items():
        if a["retired"] or a["parent"]:
            continue
        entry = next((x for x in cfg["agents"] if x.get("name") == n), {})
        command = cfg["runtimes"].get(entry.get("runtime", ""), "")
        if runs_nothing(command):
            continue                      # not in the team list here, or runs nothing: can't take over
        out.append(n)
    return sorted(out, key=lambda n: -(agent_score(cfg, n) if agent_score(cfg, n) is not None else -1))


def family(s, agent):
    """An agent, its parent and its siblings/children: people who cannot review each other."""
    root = s["agents"].get(agent, {}).get("parent") or agent
    return {root} | {n for n, a in s["agents"].items() if a["parent"] == root}


def role_seats(s, role):
    return sum(1 for a in s["agents"].values() if a["role"] == role and not a["retired"] and not a["parent"])


def last_eval(e):
    return e["evals"][-1] if e["evals"] else None


def known_areas(s):
    areas = Counter(e["area"] for e in s["experiments"].values())
    for i in s["ideas"].values():                             # an area may so far hold only ideas
        if i["status"] != "dropped":
            areas.setdefault(i["area"], 0)
    return areas


def known_tags(s):
    return Counter(t for e in s["experiments"].values() for t in (e.get("tags") or []))


def outcome(e):
    """One-line status of an experiment, with its lesson when it failed."""
    if e["status"] == "rejected":
        return f"rejected — {e.get('lesson') or e.get('reason', '')}"
    if e["status"] == "superseded":
        return f"superseded by {e['superseded_by']}"
    last = last_eval(e)
    text = e["status"] + (f" ({result_text(last)})" if last and result_text(last) else "")
    return text + (f" — {e['auto_lesson']}" if e["status"] == "no-synergy" and e.get("auto_lesson") else "")


def decision_text(d):
    if d["kind"] == "accept":
        dev = f" (dev {fmt(d['dev_improvement'], True)})" if d.get("dev_improvement") is not None else ""
        return f"ACCEPTED {d['exp']} as {d['version']}{dev}"
    if d["kind"] == "reject" and d.get("superseded_by"):
        return f"closed {d['exp']} as superseded by {d['superseded_by']}: {d['reason']}"
    if d["kind"] == "reject":
        return f"rejected {d['exp']}: {d['reason']}"
    return f"rolled back to {d['version']}: {d.get('reason', '')}"
