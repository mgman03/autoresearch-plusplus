"""What research adds to the pages agents read: score tables, fixture histories, what accepted
changes did to each fixture, the accepted version's score and combination candidates."""
from collections import Counter

from ..core.state import last_eval, outcome
from ..core.util import fmt
from ..core.workspace import version_dir
from . import combine
from .evaluation import rel, stored


def evaluations_md(cfg, e):
    L = ["", "## Evaluations", "", "| rev | base | verdict | dev mean | worst fixture | candidate |",
         "|---|---|---|---|---|---|"]
    for ev in e["evals"]:
        L.append(f"| r{ev['rev']} | {ev['base']} | {ev['verdict']} | {fmt(ev['improvement'], True)} | "
                 f"{fmt(ev['worst_fixture'], True)} | `{ev['candidate']}` |")
    last = last_eval(e)
    if last.get("parent_means"):
        L += ["", "Combination vs its parents (dev mean):", ""]
        L += [f"- {pid}: {fmt(m)}" for pid, m in last["parent_means"].items()]
        L.append(f"- combined: {fmt(sum(last['scores'].values()) / len(last['scores']) if last['scores'] else None)}"
                 f" ({fmt(last.get('synergy'), True)} vs best parent {last.get('best_parent')})")
    L += ["", "| fixture | base | candidate | change |", "|---|---|---|---|"]
    for f, c in sorted((last.get("scores") or {}).items()):
        b = (last.get("base_scores") or {}).get(f)
        L.append(f"| {f} | {fmt(b)} | {fmt(c)} | {fmt(rel(cfg, c, b), True) if b is not None else '-'} |")
    if last.get("errors"):
        L += ["", "Errors:", ""] + [f"- {x}" for x in last["errors"][:10]]
    return L


def version_scores(s):
    """{version: {fixture: score}} reconstructed from the ledger (dev from evals, holdout from accepts)."""
    vs = {}
    for e in s["experiments"].values():
        for ev in e["evals"]:
            vs.setdefault(ev["base"], {}).update(ev.get("base_scores") or {})
    for d in s["decisions"]:
        if d["kind"] == "accept":
            vs.setdefault(d["version"], {}).update(last_eval(s["experiments"][d["exp"]]).get("scores") or {})
            vs[d["version"]].update(d.get("holdout_scores") or {})
            vs.setdefault(d["previous"], {}).update(d.get("holdout_base_scores") or {})
    return vs


def fixture_effects(cfg, s, fixture):
    """(experiment, relative effect on this fixture vs its base) for every experiment's latest eval."""
    out = []
    for e in s["experiments"].values():
        ev = last_eval(e)
        if ev:
            c, b = (ev.get("scores") or {}).get(fixture), (ev.get("base_scores") or {}).get(fixture)
            if c is not None and b is not None:
                out.append((e, rel(cfg, c, b)))
    return out


def fixture_md(cfg, s, fixture):
    vs = version_scores(s)
    L = [f"# Fixture: {fixture}", "",
         f"Kind: {'holdout' if fixture in cfg['fixtures']['holdout'] else 'dev'} · metric: {cfg['metric']['name']} "
         f"({cfg['metric']['direction']})", "", "## Score by version", "", "| version | from | score |", "|---|---|---|"]
    for v in s["versions"].values():
        mark = " ← accepted" if v["id"] == s["accepted"] else ""
        L.append(f"| {v['id']}{mark} | {v['exp'] or 'baseline'} | {fmt(vs.get(v['id'], {}).get(fixture))} |")
    eff = sorted(fixture_effects(cfg, s, fixture), key=lambda x: -x[1])
    if eff:
        L += ["", "## Experiments that helped most", ""]
        L += [f"- {fmt(d, True)} **{e['id']}** ({e['area']}, {outcome(e)})" for e, d in eff[:5] if d > 0] or ["- none"]
        L += ["", "## Experiments that hurt most", ""]
        L += [f"- {fmt(d, True)} **{e['id']}** ({e['area']}, {outcome(e)})"
              for e, d in reversed(eff[-5:]) if d < 0] or ["- none"]
    return "\n".join(L) + "\n"


def area_sections(cfg, s, area, exps):
    effects = Counter()
    for e in exps:
        if e["status"] == "accepted" and e["evals"]:
            ev = last_eval(e)
            for f, val in (ev.get("scores") or {}).items():
                b = (ev.get("base_scores") or {}).get(f)
                if b is not None:
                    effects[f] += rel(cfg, val, b)
    if not effects:
        return []
    return (["", "## What accepted changes in this area did to each fixture", ""]
            + [f"- {f}: {fmt(v, True)}" for f, v in sorted(effects.items(), key=lambda x: -x[1])])


def status_now(cfg, s):
    base = stored(cfg, version_dir(s["accepted"]), cfg["fixtures"]["dev"], cfg["fixtures"]["seeds"])
    if not base:       # e.g. the evaluator was edited; status holds the ledger lock, so it never scores
        return [f"- Score of {s['accepted']}: not scored with the current evaluator yet (the next `arpp eval` "
                "or `arpp next` does it)"]
    return [f"- Score of {s['accepted']}: dev mean {cfg['metric']['name']} = {fmt(base['mean'])} "
            f"({cfg['metric']['direction']})"]


def status_sections(cfg, s, me, lead):
    pairs, rechecks = combine.suggestions(cfg, s, limit=5)
    if not lead:                                       # only the pairs this agent can act on
        mine = {e["id"] for e in s["experiments"].values() if e["agent"] == me}
        pairs = [p for p in pairs if mine & set(p["ids"])]
        rechecks = [e for e in rechecks if e["id"] in mine]
    if not (pairs or rechecks):
        return []
    return ["", "## Combination candidates", ""] + combine.suggestion_lines(s, pairs, rechecks)


def task_sections(cfg, s, e):
    return evaluations_md(cfg, e) if e["evals"] else []


def pages(cfg, s):
    return {f"fixtures/{f}.md": fixture_md(cfg, s, f) for f in cfg["fixtures"]["dev"] + cfg["fixtures"]["holdout"]}


def show(cfg, s, name):
    return fixture_md(cfg, s, name) if name in cfg["fixtures"]["dev"] + cfg["fixtures"]["holdout"] else None


def search_keep(cfg, args, e):
    """`search --fixture F`: only experiments that moved F by at least min_improvement."""
    if not args.fixture:
        return True
    ev = last_eval(e) or {}
    c, b = (ev.get("scores") or {}).get(args.fixture), (ev.get("base_scores") or {}).get(args.fixture)
    return c is not None and b is not None and abs(rel(cfg, c, b)) >= cfg["metric"]["min_improvement"]
