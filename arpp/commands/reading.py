"""Reading the shared state: status, log, show, diff, search, brief, fixture, areas, tags."""
import json
import os

from ..evaluation import rel
from ..ledger import require_init, verify_chain
from ..paths import ROOT
from ..reports import brief_md, build_status, experiment_md, fixture_md
from ..search import Index, corpus, match_label, norm_area, ranked, similar_areas, snippet
from ..state import known_areas, known_tags, last_eval, outcome, replay
from ..util import Fail, fmt, name_key
from ..workspace import tree_diff, tree_hash, version_dir


def integrity_problems(s):
    """Ledger lines edited by hand, and snapshots whose files changed after they were recorded."""
    problems = [f"ledger chain broken at line {n}: an earlier event was edited, inserted or deleted"
                for n in verify_chain()]
    for v in s["versions"].values():
        if version_dir(v["id"]).exists() and tree_hash(version_dir(v["id"])) != v["hash"]:
            problems.append(f"version {v['id']} was modified after it was recorded")
    for e in s["experiments"].values():
        for ev in e["evals"]:
            snap = ROOT / ev["candidate"]
            if snap.exists() and tree_hash(snap) != ev["hash"]:
                problems.append(f"candidate {ev['candidate']} ({e['id']}) was modified after it was evaluated")
    return problems


def cmd_status(args, cfg):
    require_init()
    s = replay()
    print(build_status(cfg, s, args.agent or os.environ.get("ARPP_AGENT")), end="")
    problems = integrity_problems(s)
    if problems:
        print("\n## ⚠ Integrity\n\n" + "\n".join(f"- {p}" for p in problems[:10]) + "\n\nRun `arpp verify` for details.")


def cmd_verify(args, cfg):
    require_init()
    problems = integrity_problems(replay())
    if not problems:
        print("ledger chain intact; every version and candidate snapshot matches its recorded hash")
        return
    print("\n".join(problems))
    raise Fail(f"{len(problems)} integrity problem(s): someone changed shared state outside arpp")


def cmd_log(args, cfg):
    require_init()
    s = replay()
    print(f"{'exp':<22}{'agent':<16}{'area':<16}{'status':<12}{'dev':>9}{'worst':>9}  hypothesis")
    for e in sorted(s["experiments"].values(), key=lambda e: e["ts"]):
        last = last_eval(e) or {}
        mark = "⊕ " if e.get("parents") else ""
        print(f"{e['id'][:21]:<22}{e['agent'][:15]:<16}{e['area'][:15]:<16}{e['status']:<12}"
              f"{fmt(last.get('improvement'), True):>9}{fmt(last.get('worst_fixture'), True):>9}  "
              f"{mark}{e['hypothesis'][:60]}")
    print("\nversions: " + ", ".join(f"{v['id']}<-{v['exp'] or 'baseline'}" for v in s["versions"].values())
          + f"   accepted: {s['accepted']}   (⊕ = combination)")


def cmd_show(args, cfg):
    require_init()
    s = replay()
    e = s["experiments"].get(args.exp)
    if not e:
        hits = [d["id"] for _, d in Index(corpus(s, ("exp",))).query(args.exp)[:3]]
        raise Fail(f"no experiment {args.exp}" + (f"; did you mean {', '.join(hits)}?" if hits else ""))
    print(json.dumps(e, indent=2) if args.json else experiment_md(cfg, s, e).rstrip())


def cmd_diff(args, cfg):
    require_init()
    e = replay()["experiments"].get(args.exp)
    if not e or not e["evals"]:
        raise Fail(f"{args.exp} has no evaluated candidate")
    last = last_eval(e)
    print(tree_diff(version_dir(last["base"]), ROOT / last["candidate"]) or "(no changes)")


def search_filter(cfg, args):
    since = args.since or ""

    def keep(d):
        e = d["exp"]
        if args.agent and d["agent"] != args.agent:
            return False
        if since and d["ts"] < since:
            return False
        if (args.area or args.status or args.tag or args.fixture) and not e:
            return False
        if not e:
            return True
        if args.area and name_key(e["area"]) != name_key(args.area):
            return False
        if args.status and e["status"] != args.status:
            return False
        if args.tag and args.tag not in (e.get("tags") or []):
            return False
        if args.fixture:
            ev = last_eval(e) or {}
            c, b = (ev.get("scores") or {}).get(args.fixture), (ev.get("base_scores") or {}).get(args.fixture)
            if c is None or b is None or abs(rel(cfg, c, b)) < cfg["metric"]["min_improvement"]:
                return False
        return True

    return keep


def cmd_search(args, cfg):
    require_init()
    s = replay()
    idx = Index(corpus(s, ("exp",) if args.experiments else ("exp", "msg")))
    keep = search_filter(cfg, args)
    limit = args.limit or (30 if args.wide else 10)
    text = " ".join(args.query)
    if text.strip():
        floor = cfg["search"]["semantic_min"] - (0.08 if args.wide else 0.0)
        hits = ranked(cfg, idx, args.query, keep, semantic_min=floor)
    else:
        hits = [{"doc": d, "words": 0.0, "meaning": None}
                for d in sorted(idx.docs, key=lambda d: d["ts"], reverse=True) if keep(d)]
    if not hits:
        filtered = any([args.area, args.status, args.tag, args.fixture, args.agent, args.since])
        print("no matches" + (" (try fewer filters)" if filtered else " (try other phrasings, or --wide)"))
        return
    for h in hits[:limit]:
        d = h["doc"]
        head = f"{d['id']} [{d['exp']['area']} · {outcome(d['exp'])}]" if d["exp"] else f"{d['id']} {d['agent']}"
        tags = f"  #{' #'.join(d['exp']['tags'])}" if d["exp"] and d["exp"].get("tags") else ""
        print(f"{head}{tags}\n      {snippet(d, text)}" + (f"\n      ({match_label(h)})" if text.strip() else ""))
    if len(hits) > limit:
        print(f"… {len(hits) - limit} more (--limit N)")


def cmd_brief(args, cfg):
    require_init()
    s = replay()
    area = args.area if args.area in known_areas(s) else norm_area(args.area)
    if area not in known_areas(s):
        near = similar_areas(s, area)
        print(f"no experiments in '{area}' yet." + (f" Did you mean: {', '.join(near)}?" if near else ""))
        print("known areas: " + (", ".join(sorted(known_areas(s))) or "none"))
        return
    print(brief_md(cfg, s, area).rstrip())


def cmd_fixture(args, cfg):
    require_init()
    all_fx = cfg["fixtures"]["dev"] + cfg["fixtures"]["holdout"]
    if args.name not in all_fx:
        raise Fail(f"unknown fixture {args.name!r}; fixtures: {', '.join(all_fx)}")
    print(fixture_md(cfg, replay(), args.name).rstrip())


def cmd_areas(args, cfg):
    require_init()
    s = replay()
    rows = []
    for a, n in sorted(known_areas(s).items()):
        exps = [e for e in s["experiments"].values() if e["area"] == a]
        acc = sum(1 for e in exps if e["status"] == "accepted")
        rej = sum(1 for e in exps if e["status"] == "rejected")
        c = s["claims"].get(a)
        rows.append(f"{a:<24}{n:>4} exp {acc:>3} accepted {rej:>3} rejected   "
                    f"{'claimed by ' + c['agent'] if c else 'unclaimed'}")
    print("\n".join(rows) if rows else "no areas yet")


def cmd_tags(args, cfg):
    require_init()
    tags = known_tags(replay())
    print("\n".join(f"{n:>4}  {t}" for t, n in tags.most_common()) if tags else "no tags yet")


def register(add):
    add("status", cmd_status, "the current state: accepted version, lease, agents, open work, suggestions")
    add("log", cmd_log, "table of every experiment, including failures")
    p = add("show", cmd_show, "full record of one experiment")
    p.add_argument("exp")
    p.add_argument("--json", action="store_true")
    p = add("diff", cmd_diff, "diff of an experiment's latest candidate against its base")
    p.add_argument("exp")
    p = add("search", cmd_search, "ranked search over experiments, lessons, reviews and messages")
    p.add_argument("query", nargs="*", default=[], help="one or more phrasings; results are merged")
    p.add_argument("--wide", action="store_true", help="more, looser results (default limit 30)")
    p.add_argument("--area")
    p.add_argument("--agent")
    p.add_argument("--status", help="e.g. rejected, accepted, promising")
    p.add_argument("--tag")
    p.add_argument("--fixture", help="only experiments that moved this fixture noticeably")
    p.add_argument("--since", help="ISO timestamp, e.g. 2026-10-28")
    p.add_argument("--experiments", action="store_true", help="skip messages")
    p.add_argument("--limit", type=int, default=0)
    p = add("brief", cmd_brief, "everything known about one area: claims, accepted, failures + lessons, messages")
    p.add_argument("area")
    p = add("fixture", cmd_fixture, "one fixture's score by version and the experiments that moved it")
    p.add_argument("name")
    add("areas", cmd_areas, "every research area with counts and claims")
    add("tags", cmd_tags, "every tag in use, most common first")
    add("verify", cmd_verify, "check that nobody edited the ledger or snapshots by hand")
