"""Reading the shared state: status (with your unread messages), show and search."""
import json
import os

from .. import profile
from ..changes import change_summary, model_summary
from ..ledger import append, events_since, locked, require_init, size, verify_chain
from ..paths import STATE
from ..reports import brief_md, build_changes, build_status, experiment_md, for_agent
from ..search import Index, corpus, match_label, mentions, norm_area, ranked, similar_areas, snippet
from ..state import known_areas, known_tags, last_eval, outcome, replay, result_text, summary
from ..permissions import require_agent
from ..util import Fail, iso, name_key, slug
from ..workspace import candidate_dir, tree_diff, tree_hash, version_dir


def integrity_problems(s):
    """Ledger lines edited by hand, and snapshots whose files changed after they were recorded."""
    problems = [f"ledger chain broken at line {n}: an earlier event was edited, inserted or deleted"
                for n in verify_chain()]
    for v in s["versions"].values():
        if version_dir(v["id"]).exists() and tree_hash(version_dir(v["id"])) != v["hash"]:
            problems.append(f"version {v['id']} was modified after it was recorded")
    for e in s["experiments"].values():
        for ev in e["evals"]:
            snap = candidate_dir(ev["candidate"])
            if snap.exists() and tree_hash(snap) != ev["hash"]:
                problems.append(f"candidate {ev['candidate']} ({e['id']}) was modified after it was evaluated")
    return problems


def seen_marker(agent):
    """Where `status` remembers how far into the ledger an agent has looked (a byte offset)."""
    return STATE / f"seen-{slug(agent)}"


def mark_seen(agent):
    seen_marker(agent).write_text(f"{size()} {iso()}")


def told_marker(agent):
    """The last message of the human this agent was shown in the middle of its work."""
    return STATE / f"told-{slug(agent)}"


def news_from_human(agent):
    """Messages of the human to this agent that it hasn't been shown yet; they count as shown from now on.
    Agents read their messages when a session starts, and a session can last an hour. They stay unread, so
    a session that ends before acting on them doesn't lose them. Cheap while the ledger hasn't grown."""
    marker, now = told_marker(agent), size()
    try:
        checked, told = map(int, marker.read_text().split())
    except (OSError, ValueError):
        checked, told = -1, -1
    if checked == now:
        return []
    s = replay()
    if agent not in s["agents"]:
        return []
    after = max(told, s["cursors"].get(agent, -1))
    new = [m for m in s["messages"] if m["agent"] == "human" and m["seq"] > after and for_agent(m, agent)]
    marker.write_text(f"{now} {max([after, *(m['seq'] for m in new)])}")
    return [m["text"] for m in new]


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
    L = [f"{'id':<22}{'agent':<16}{'area':<16}{'status':<12}{'result':>16}  plan"]
    for e in sorted(s["experiments"].values(), key=lambda e: e["ts"]):
        last = last_eval(e) or {}
        mark = "⊕ " if e.get("parents") else ""
        L.append(f"{e['id'][:21]:<22}{e['agent'][:15]:<16}{e['area'][:15]:<16}{e['status']:<12}"
                 f"{result_text(last)[:15]:>16}  {mark}{summary(e)[:60]}")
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
    if e and (args.diff or args.stat):
        if not e["evals"]:
            raise Fail(f"{name} has no checked candidate yet")
        last = last_eval(e)
        base, cand = version_dir(last["base"]), candidate_dir(last["candidate"])
        patch = tree_diff(base, cand)
        print(f"{name} r{last['rev']} against {last['base']}:\n  " + "\n  ".join(change_summary(base, cand, patch)))
        said = model_summary(cfg, patch)
        if said:
            print(f"  in words (written by a model, may be wrong; check the diff): {said}")
        if args.diff:
            print("\n" + (patch or "(no changes)"))
    elif e:
        print(json.dumps(e, indent=2) if args.json else experiment_md(cfg, s, e).rstrip())
    elif args.diff or args.stat or args.json:
        raise Fail(f"no work called {name}; --diff, --stat and --json are for pieces of work")
    elif name.lstrip("#") in s["ideas"]:                     # a backlog task or idea by number
        i = s["ideas"][name.lstrip("#")]
        L = [f"# {'Task' if i.get('backlog') else 'Idea'} #{i['n']}: {i['text']}", "",
             f"- **Area:** {i['area']}  **Filed by:** {i['agent']} at {i['ts']}  **Status:** {i['status']}"]
        if i.get("why"):
            L.append(f"- **Details:** {i['why']}")
        if i.get("exp"):
            L.append(f"- **Taken by:** {i['exp']} ({outcome(s['experiments'][i['exp']])})")
        for x in i.get("tried", []):
            L.append(f"- **Tried before:** {x} ({outcome(s['experiments'][x])})")
        print("\n".join(L))
    elif name in s["versions"]:                              # a version: what it brought, against the previous one
        v = s["versions"][name]
        n = int(name[1:])
        L = [f"# {name}" + (" (accepted now)" if name == s["accepted"] else ""), "",
             f"- **From:** {v['exp'] or 'the initial target'} at {v['ts']}  **Hash:** {v['hash']}"]
        if n and f"v{n - 1}" in s["versions"]:
            L += ["", f"Change against v{n - 1}:"] + [f"  {x}" for x in change_summary(version_dir(f"v{n - 1}"),
                                                                                   version_dir(name))]
        L += ["", f"Files: `.arpp/versions/{name}/` · history: `git --git-dir .arpp/history.git show {name}`"]
        print("\n".join(L))
    elif profile.get(cfg).show(cfg, s, name):
        print(profile.get(cfg).show(cfg, s, name).rstrip())
    elif name in known_areas(s) or norm_area(name) in known_areas(s):
        print(brief_md(cfg, s, name if name in known_areas(s) else norm_area(name)).rstrip())
    else:
        hits = [d["id"] for _, d in Index(corpus(s, ("exp",))).query(name)[:3]] + similar_areas(s, norm_area(name))
        raise Fail(f"nothing called {name!r}"
                   + (f". Did you mean: {', '.join(hits)}?" if hits else " (`arpp show` lists them all)"))


def search_filter(cfg, args):
    since = args.since or ""

    def keep(d):
        e = d["exp"]
        if args.by and d["agent"] != args.by:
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
        return profile.get(cfg).search_keep(cfg, args, e)

    return keep


def cmd_search(args, cfg):
    require_init()
    s = replay()
    idx = Index(corpus(s, ("exp",) if args.experiments else ("exp", "msg", "idea")))
    keep = search_filter(cfg, args)
    limit = args.limit or (30 if args.wide else 10)
    text = " ".join(args.query)
    named = [d for d in mentions(idx.docs, text) if keep(d)]
    if named:                                  # asked by name: exactly what names it, in full enough to use
        for d in named[:limit]:
            print(f"{d['id']} {d['agent']}\n      {snippet(d, text, 600)}")
        if len(named) > limit:
            print(f"… {len(named) - limit} more (--limit N)")
        return
    if text.strip():
        floor = cfg["search"]["semantic_min"] - (0.08 if args.wide else 0.0)
        hits = ranked(cfg, idx, args.query, keep, semantic_min=floor)
    else:
        hits = [{"doc": d, "words": 0.0, "meaning": None}
                for d in sorted(idx.docs, key=lambda d: d["ts"], reverse=True) if keep(d)]
    if not hits:
        filtered = any([args.area, args.status, args.tag, args.fixture, args.by, args.since])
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
    p = add("show", cmd_show, "one piece of work, area or page in full; with no name, all work, areas and tags")
    p.add_argument("name", nargs="?")
    p.add_argument("--diff", action="store_true", help="a piece of work's code change: a summary, then the diff")
    p.add_argument("--stat", action="store_true", help="only the summary: files, functions and tests changed")
    p.add_argument("--json", action="store_true")
    p = add("search", cmd_search, "ranked search over all work, lessons, reviews, messages and ideas")
    p.add_argument("query", nargs="*", default=[], help="one or more phrasings; results are merged")
    p.add_argument("--wide", action="store_true", help="more, looser results (default limit 30)")
    p.add_argument("--area")
    p.add_argument("--agent", dest="by", help="only this agent's work and messages")
    p.add_argument("--status", help="e.g. rejected, accepted, promising")
    p.add_argument("--tag")
    p.add_argument("--fixture", help="only experiments that moved this fixture noticeably")
    p.add_argument("--since", help="ISO timestamp, e.g. 2026-10-28")
    p.add_argument("--experiments", action="store_true", help="skip messages")
    p.add_argument("--limit", type=int, default=0)
