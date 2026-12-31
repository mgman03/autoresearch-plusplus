"""How far the team has come, for the console's PROGRESS and `arpp watch`: how much work is at each
stage, and (research) the score of the accepted versions and of the best result still waiting."""
from .permissions import review_state
from .state import CLOSED, last_eval

STAGES = ("accepted", "approved", "passed", "in progress", "to do", "closed")   # furthest first


def stage(cfg, s, e):
    """Where one piece of work is. Approved is not accepted: a reviewer said yes, the lead still has to."""
    if e["status"] == "accepted":
        return "accepted"
    if e["status"] in CLOSED:
        return "closed"
    last = last_eval(e)
    if not last or e.get("class") != "good":
        return "in progress"
    ok, no = review_state(cfg, s, e, last["rev"])
    return "in progress" if no else "approved" if ok else "passed"


def counts(cfg, s):
    """{stage: how many}. A task project also counts the backlog, and leaves out what was given up."""
    n = dict.fromkeys(STAGES, 0)
    exps = s["experiments"]
    if cfg["project"]["kind"] != "tasks":
        for e in exps.values():
            n[stage(cfg, s, e)] += 1
        return n
    items = [i for i in s["ideas"].values() if i.get("backlog") and i["status"] != "dropped"]
    linked = {i.get("exp") for i in items} | {x for i in items for x in i.get("tried", [])}
    for i in items:
        e = exps.get(i.get("exp"))
        n["accepted" if i["status"] == "done" else stage(cfg, s, e) if i["status"] == "taken" and e else "to do"] += 1
    for e in exps.values():                        # work started without a filed task
        if e["id"] not in linked and not e.get("idea") and e["status"] not in ("rejected", "superseded"):
            n[stage(cfg, s, e)] += 1
    return n


def cells(n, size):
    """[(stage, cells)] of a bar `size` wide: in proportion, but whatever exists gets at least one cell."""
    have = [(k, v) for k, v in n.items() if v]
    if not have or size < len(have):
        return []
    total = sum(v for _, v in have)
    exact = {k: v / total * size for k, v in have}
    out = {k: max(1, int(x)) for k, x in exact.items()}
    while sum(out.values()) < size:
        out[max(out, key=lambda k: exact[k] - out[k])] += 1
    while sum(out.values()) > size:
        out[max((k for k in out if out[k] > 1), key=lambda k: out[k] - exact[k])] -= 1
    return list(out.items())


def mean(scores):
    return sum(scores.values()) / len(scores)


def score(cfg, s, evs):
    """Research: {"series": [(version, mean)], "gain": first to now, "waiting": (experiment, mean, gain) or None}."""
    lower = cfg["metric"]["direction"] == "minimize"

    def gain(a, b):
        return ((a - b) if lower else (b - a)) / abs(a) if a else 0.0
    last, by_version, series = {}, {}, []
    for ev in evs:
        if ev["kind"] == "eval_done" and not ev.get("holdout") and ev.get("scores"):
            last[ev["exp"]] = ev
            if not series and ev.get("base") == "v0" and ev.get("base_scores"):
                by_version["v0"] = mean(ev["base_scores"])
                series.append(("v0", by_version["v0"]))
        elif ev["kind"] == "accept" and ev["exp"] in last:
            by_version[ev["version"]] = mean(last[ev["exp"]]["scores"])
            series.append((ev["version"], by_version[ev["version"]]))
        elif ev["kind"] == "rollback" and ev["version"] in by_version:      # the older version counts again
            series.append((ev["version"], by_version[ev["version"]]))
    if not series:
        return None
    now = series[-1][1]
    waiting = [(e["id"], mean(last[e["id"]]["scores"])) for e in s["experiments"].values()
               if e["id"] in last and stage(cfg, s, e) in ("approved", "passed")]
    best = max(waiting, key=lambda x: gain(now, x[1]), default=None)
    if best and gain(now, best[1]) <= 0:
        best = None
    return {"series": series, "gain": gain(series[0][1], now),
            "waiting": best and (*best, gain(now, best[1]))}


def last_step(s, evs):
    """The accepted version in use: {"version", "exp", "agent", "ts", "gain"}, or None while it is still v0."""
    v = s["versions"].get(s["accepted"]) or {}
    if not v.get("exp"):
        return None
    ev = next((e for e in reversed(evs) if e["kind"] == "accept" and e["version"] == v["id"]), {})
    return {"version": v["id"], "exp": v["exp"], "agent": s["experiments"].get(v["exp"], {}).get("agent", "?"),
            "ts": v["ts"], "gain": ev.get("dev_improvement")}


def total(cfg):
    """The project's real score when experiments are only compared on test cases: a JSON file that the project keeps
    up to date ([metric] total = "path"): {"name", "direction", "start", "now", "last": {"ts", "gain", "by", "what"} or null}."""
    import json
    from .paths import ROOT
    name = cfg.get("metric", {}).get("total")
    if not name:
        return None
    try:
        t = json.loads((ROOT / name).read_text())
        sign = -1 if t.get("direction") == "minimize" else 1
        return {"name": str(t.get("name") or "total"), "start": t["start"], "now": t["now"],
                "gain": sign * (t["now"] - t["start"]), "last": t.get("last") or None}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def ago(ts, now=None):
    """'just now', '12 min ago', '2 h 05 min ago', '3 days ago' for an ISO time."""
    import time
    from .util import parse_iso
    mins = int(((now or time.time()) - parse_iso(ts).timestamp()) / 60)
    if mins < 1:
        return "just now"
    if mins < 60:
        return f"{mins} min ago"
    return f"{mins // 60} h {mins % 60:02d} min ago" if mins < 1440 else f"{mins // 1440} day{'s' * (mins >= 2880)} ago"
