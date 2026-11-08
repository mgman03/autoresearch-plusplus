"""Reading the shared state: status (with your unread messages), show and search."""
import json
import os

from ..evaluation import rel
from ..ledger import append, events_since, locked, require_init, size, verify_chain
from ..paths import ROOT, STATE
from ..reports import brief_md, build_changes, build_status, experiment_md, fixture_md
from ..search import Index, corpus, match_label, norm_area, ranked, similar_areas, snippet
from ..state import known_areas, known_tags, last_eval, outcome, replay
from ..permissions import require_agent
from ..util import Fail, fmt, iso, name_key, slug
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


def seen_marker(agent):
    """Where `status` remembers how far into the ledger an agent has looked (a byte offset)."""
    return STATE / f"seen-{slug(agent)}"


def mark_seen(agent):
    seen_marker(agent).write_text(f"{size()} {iso()}")


def cmd_status(args, cfg):
    """The full page the first time; after that, only what changed since the agent last looked
    (it already has the rest in its context, and every line it reads is paid for again on each
    later turn). The session-start hook counts as a look."""
    require_init()
    me = args.agent or os.environ.get("ARPP_AGENT")
    with locked():
        s = replay()
        agent = me in s["agents"]
        full = args.full or not agent or not seen_marker(me).exists()
        if not full:
            marker = seen_marker(me)
            offset, since_ts = marker.read_text().split(" ", 1)
            print(build_changes(cfg, s, me, events_since(int(offset)), since_ts.strip()), end="")
        else:
            print(build_status(cfg, s, me), end="")
        if agent:
            try:
                require_agent(args)                           # marking messages read is an action
                append("read", me, upto=iso())
                mark_seen(me)
            except Fail:
                pass                                          # can't prove who it is: show, don't mark
    problems = integrity_problems(s)
    if not problems:
        if full:
            print("\nIntegrity: ledger chain intact; every version and candidate snapshot matches its recorded hash")
        return
    print("\n## ⚠ Integrity\n\n" + "\n".join(f"- {p}" for p in problems))
    raise Fail(f"{len(problems)} integrity problem(s): someone changed shared state outside arpp")


def log_table(s):
    L = [f"{'exp':<22}{'agent':<16}{'area':<16}{'status':<12}{'dev':>9}{'worst':>9}  hypothesis"]
    for e in sorted(s["experiments"].values(), key=lambda e: e["ts"]):
        last = last_eval(e) or {}
        mark = "⊕ " if e.get("parents") else ""
        L.append(f"{e['id'][:21]:<22}{e['agent'][:15]:<16}{e['area'][:15]:<16}{e['status']:<12}"
                 f"{fmt(last.get('improvement'), True):>9}{fmt(last.get('worst_fixture'), True):>9}  "
                 f"{mark}{e['hypothesis'][:60]}")
    L.append("\nversions: " + ", ".join(f"{v['id']}<-{v['exp'] or 'baseline'}" for v in s["versions"].values())
             + f"   accepted: {s['accepted']}   (⊕ = combination)")
    return "\n".join(L)


def cmd_show(args, cfg):
    """One thing in full: an experiment, an area or a fixture. With nothing named, every
    experiment, area and tag."""
    require_init()
    s = replay()
    name = args.name
    if not name:
        print(log_table(s) + "\n\n" + vocabulary(s))
        return
    e = s["experiments"].get(name)
    if e and args.diff:
        if not e["evals"]:
            raise Fail(f"{name} has no evaluated candidate yet")
        last = last_eval(e)
        print(tree_diff(version_dir(last["base"]), ROOT / last["candidate"]) or "(no changes)")
    elif e:
        print(json.dumps(e, indent=2) if args.json else experiment_md(cfg, s, e).rstrip())
    elif args.diff or args.json:
        raise Fail(f"no experiment {name}; --diff and --json are for experiments")
    elif name in cfg["fixtures"]["dev"] + cfg["fixtures"]["holdout"]:
        print(fixture_md(cfg, s, name).rstrip())
    elif name in known_areas(s) or norm_area(name) in known_areas(s):
        print(brief_md(cfg, s, name if name in known_areas(s) else norm_area(name)).rstrip())
    else:
        hits = [d["id"] for _, d in Index(corpus(s, ("exp",))).query(name)[:3]] + similar_areas(s, norm_area(name))
        raise Fail(f"nothing called {name!r}: not an experiment, area or fixture"
                   + (f". Did you mean: {', '.join(hits)}?" if hits else " (`arpp show` lists them all)"))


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
    idx = Index(corpus(s, ("exp",) if args.experiments else ("exp", "msg", "idea")))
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


def vocabulary(s):
    """Every area (with counts and claims) and every tag: the names to reuse."""
    rows = ["areas:"]
    for a, n in sorted(known_areas(s).items()):
        exps = [e for e in s["experiments"].values() if e["area"] == a]
        acc = sum(1 for e in exps if e["status"] == "accepted")
        rej = sum(1 for e in exps if e["status"] == "rejected")
        c = s["claims"].get(a)
        rows.append(f"  {a:<24}{n:>4} exp {acc:>3} accepted {rej:>3} rejected   "
                    f"{'claimed by ' + c['agent'] if c else 'unclaimed'}")
    if len(rows) == 1:
        rows.append("  none yet")
    tags = known_tags(s)
    rows += ["", "tags: " + (", ".join(f"{t} ({n})" for t, n in tags.most_common()) if tags else "none yet")]
    return "\n".join(rows)


def register(add):
    p = add("status", cmd_status, "the current state (per-area overview, open ideas, open work, your unread "
                                  "messages); after the first time, only what changed since you last looked")
    p.add_argument("--full", action="store_true", help="the whole page even if you have seen it")
    p = add("show", cmd_show, "one experiment, area or fixture in full; with no name, every experiment, area and tag")
    p.add_argument("name", nargs="?")
    p.add_argument("--diff", action="store_true", help="an experiment's code change against its base")
    p.add_argument("--json", action="store_true")
    p = add("search", cmd_search, "ranked search over experiments, lessons, reviews, messages and ideas")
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
