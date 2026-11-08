"""Everything agents read: status, experiment pages, area briefs, fixture
histories, the generated .arpp/views/ and the inbox. All of it is derived from the ledger."""
import datetime as dt
import shutil
from collections import Counter

from . import combine
from .evaluation import evaluate, rel
from .paths import STATE, VIEWS
from .permissions import review_state
from .search import similar_areas, token_set
from .state import (CLOSED, FAILED, decision_text, known_areas, known_tags, last_eval, lease_holder, live_claims,
                    open_ideas, outcome, role_seats)
from .util import fmt, iso, now, parse_iso, slug
from .workspace import version_dir


def experiment_md(cfg, s, e):
    L = [f"# {e['id']}", "",
         f"- **Agent:** {e['agent']}  **Area:** {e['area']}  **Status:** {e['status']}",
         f"- **Registered:** {e['ts']} on {e['base']}" + (f"  **Tags:** {', '.join(e['tags'])}" if e.get("tags") else "")]
    if e.get("lesson") or e.get("reason") or e.get("auto_lesson"):
        L.append(f"- **Lesson:** {e.get('lesson') or e.get('auto_lesson') or '-'}"
                 + (f"  (reason: {e['reason']})" if e.get("reason") else ""))
    if e.get("parents"):
        L.append(f"- **Combines:** {', '.join(e['parents'])}")
    if e["children"]:
        L.append(f"- **Combined into:** {', '.join(e['children'])}")
    if e.get("amendments"):
        L.append("- **Amended:** " + "; ".join(f"{a['ts']} by {a['agent']} ({', '.join(a['fields'])})"
                                               for a in e["amendments"]))
    if e.get("superseded_by"):
        why = (f"the version accepted with it scores at least as well on {', '.join(e['covered'])}" if e.get("covered")
               else "its change is already part of the version accepted with it")
        L.append(f"- **Superseded by:** {e['superseded_by']} ({why})")
    L += ["", "## Plan", ""]
    L += [f"- **{k.title()}:** {e[k]}" for k in ("evidence", "hypothesis", "change", "criteria", "risks") if e.get(k)]
    if e["evals"]:
        L += evaluations_md(cfg, e)
    for title, items, render in (
            ("Handoffs", e["handoffs"], lambda h: f"- {h['ts']} {h['agent']} → {h['to']}: {h.get('text', '')}"),
            ("Reviews", e["reviews"], lambda r: f"- {r['ts']} {r['agent']} on r{r['rev']}: **{r['verdict']}** — {r['text']}")):
        if items:
            L += ["", f"## {title}", ""] + [render(x) for x in items]
    return "\n".join(L) + "\n"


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


def brief_md(cfg, s, area):
    exps = sorted((e for e in s["experiments"].values() if e["area"] == area), key=lambda e: e["ts"])
    L = [f"# Area: {area}", ""]
    c = live_claims(s, cfg).get(area)
    L.append(f"- **Claimed by:** {c['agent']} (working on {c['exp']} since {c['since']})" if c
             else "- **Claimed by:** nobody")
    near = similar_areas(s, area)
    if near:
        L.append(f"- **Similar area names:** {', '.join(near)} (check them too)")
    groups = [("Accepted changes", [e for e in exps if e["status"] == "accepted"]),
              ("Failed attempts and their lessons", [e for e in exps if e["status"] in FAILED]),
              ("Superseded", [e for e in exps if e["status"] == "superseded"]),
              ("Open", [e for e in exps if e["status"] not in CLOSED | FAILED])]
    for title, items in groups:
        if items or title != "Superseded by combinations":
            L += ["", f"## {title}", ""]
            L += [f"- **{e['id']}** ({e['agent']}): {outcome(e)} — {e['hypothesis']}" for e in items] or ["- none"]
    ideas = [i for i in s["ideas"].values() if i["area"] == area]
    open_ = [i for i in open_ideas(s, cfg).values() if i["area"] == area]
    L += ["", "## Open ideas (`prereg <id> ... --idea <n>` takes one up)", ""]
    L += [x + (f"\n  why: {i['why']}" if i["why"] else "") for x, i in zip(idea_lines(open_), open_)] or ["- none"]
    tried = [i for i in ideas if i.get("exp") in s["experiments"]]
    if tried:
        L += ["", "## Ideas taken up", ""]
        L += [f"- #{i['n']} ({i['agent']}): {clip(i['text'], 100)} → {i['exp']}: "
              f"{outcome(s['experiments'][i['exp']])}" for i in tried]
    ids = {e["id"] for e in exps}
    words = token_set(area)
    msgs = [m for m in s["messages"] if m["kind"] in ("msg", "handoff", "review") and
            (m.get("exp") in ids or area in m.get("text", "") or (words and words <= token_set(m.get("text", ""))))]
    if msgs:
        L += ["", "## Related messages", ""] + [f"- {m['ts']} {m['agent']}: {m.get('text', '')}" for m in msgs[-15:]]
    effects = Counter()
    for e in exps:
        if e["status"] == "accepted" and e["evals"]:
            ev = last_eval(e)
            for f, val in (ev.get("scores") or {}).items():
                b = (ev.get("base_scores") or {}).get(f)
                if b is not None:
                    effects[f] += rel(cfg, val, b)
    if effects:
        L += ["", "## What accepted changes in this area did to each fixture", ""]
        L += [f"- {f}: {fmt(v, True)}" for f, v in sorted(effects.items(), key=lambda x: -x[1])]
    return "\n".join(L) + "\n"


OPEN_SHOWN = 15        # open experiments listed in status (the newest)
OVERVIEW_AREAS = 25    # areas listed in the status overview (most recently active first)
OVERVIEW_LESSONS = 2   # failure lessons quoted per area (the newest)


def clip(text, n):
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


IDEAS_SHOWN = 10       # open ideas listed in status (the newest)


def ago(ts):
    mins = max(0, (now() - parse_iso(ts)).total_seconds() / 60)
    return f"{mins:.0f}m ago" if mins < 90 else f"{mins / 60:.0f}h ago" if mins < 2880 else f"{mins / 1440:.0f}d ago"


def idea_lines(ideas):
    return [f"- #{i['n']} {i['area']} ({i['agent']}, {ago(i['ts'])}): {clip(i['text'], 110)}"
            + (f" — {clip(i['why'], 70)}" if i["why"] else "") for i in ideas]


def area_overview(cfg, s):
    """One line per area: what was tried, what got in (and by how much), what failed and why,
    and who works there now. Built from the ledger, so the numbers are exact and it is never
    stale; `arpp show <area>` has the full page."""
    by_area = {}
    for e in s["experiments"].values():
        by_area.setdefault(e["area"], []).append(e)
    claims = live_claims(s, cfg)
    ideas = Counter(i["area"] for i in open_ideas(s, cfg).values())
    for a in ideas:
        by_area.setdefault(a, [])
    latest_idea = {i["area"]: i["ts"] for i in sorted(open_ideas(s, cfg).values(), key=lambda i: i["ts"])}
    order = sorted(by_area, key=lambda a: max([e.get("active", e["ts"]) for e in by_area[a]]
                                              + [latest_idea.get(a, "")]), reverse=True)
    L = []
    for area in order[:OVERVIEW_AREAS]:
        exps = sorted(by_area[area], key=lambda e: e.get("active", e["ts"]))
        parts = [f"{len(exps)} tried"] if exps else []
        won = [e for e in exps if e["status"] == "accepted"]
        if won:
            parts.append("accepted " + ", ".join(
                f"{e['id']} ({fmt(last_eval(e)['improvement'], True) if last_eval(e) else '?'})"
                for e in won[-OVERVIEW_LESSONS * 2:]) + (f" (+{len(won) - OVERVIEW_LESSONS * 2} earlier)"
                                                          if len(won) > OVERVIEW_LESSONS * 2 else ""))
        failed = [e for e in exps if e["status"] in FAILED]
        if failed:
            lessons = [clip(e.get("lesson") or e.get("auto_lesson") or e.get("reason") or e["status"], 90)
                       for e in failed[-OVERVIEW_LESSONS:]]
            parts.append(f"{len(failed)} failed: " + "; ".join(lessons))
        waiting = [e for e in exps if e["status"] in ("promising", "handed-off")]
        if waiting:
            parts.append("waiting: " + ", ".join(f"{e['id']} ({e['status']})" for e in waiting))
        c = claims.get(area)
        if c:
            parts.append(f"{c['agent']} working on {c['exp']}")
        if ideas[area]:
            parts.append(f"{ideas[area]} open idea{'s' * (ideas[area] > 1)}")
        L.append(f"- **{area}**: " + " · ".join(parts))
    if len(order) > OVERVIEW_AREAS:
        L.append(f"- … {len(order) - OVERVIEW_AREAS} older areas: `arpp show`")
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


def refresh_views(cfg, s):
    """Regenerate .arpp/views/ (plain markdown, grep-friendly). Call with the ledger lock held."""
    if not s["accepted"]:
        return
    tmp = STATE / "views.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    for d in ("experiments", "areas", "fixtures"):
        (tmp / d).mkdir(parents=True)
    for e in s["experiments"].values():
        (tmp / "experiments" / f"{slug(e['id'])}.md").write_text(experiment_md(cfg, s, e))
    areas = known_areas(s)
    for a in areas:
        (tmp / "areas" / f"{slug(a)}.md").write_text(brief_md(cfg, s, a))
    fixtures = cfg["fixtures"]["dev"] + cfg["fixtures"]["holdout"]
    for f in fixtures:
        (tmp / "fixtures" / f"{slug(f)}.md").write_text(fixture_md(cfg, s, f))
    (tmp / "INDEX.md").write_text(index_md(s, areas, fixtures))
    old = STATE / "views.old"
    shutil.rmtree(old, ignore_errors=True)
    if VIEWS.exists():
        VIEWS.rename(old)
    tmp.rename(VIEWS)
    shutil.rmtree(old, ignore_errors=True)


def index_md(s, areas, fixtures):
    L = ["# Research index (generated — do not edit)", "",
         "Grep this directory, or use `arpp search` and `arpp show <experiment|area|fixture>`.", "",
         f"Accepted version: **{s['accepted']}**", "", "## Areas", ""]
    L += [f"- [{a}](areas/{slug(a)}.md): {n} experiments" for a, n in sorted(areas.items())] or ["- none yet"]
    tag_counts = known_tags(s)
    if tag_counts:
        L += ["", "## Tags", ""]
        for t, n in tag_counts.most_common():
            ids = [e["id"] for e in s["experiments"].values() if t in (e.get("tags") or [])]
            L.append(f"- **{t}** ({n}): " + ", ".join(f"[{i}](experiments/{slug(i)}.md)" for i in ids))
    L += ["", "## Fixtures", ""] + [f"- [{f}](fixtures/{slug(f)}.md)" for f in fixtures]
    L += ["", "## Experiments (newest first)", ""]
    L += [f"- [{e['id']}](experiments/{slug(e['id'])}.md) — {e['area']} — {outcome(e)}"
          for e in sorted(s["experiments"].values(), key=lambda e: e["ts"], reverse=True)] or ["- none yet"]
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------- status and inbox

def rotation_warnings(s, cfg):
    w, out, by_area = cfg["workflow"], [], {}
    for e in sorted(s["experiments"].values(), key=lambda e: e["ts"]):
        by_area.setdefault((e["agent"], e["area"]), []).append(e)
    for (agent, area), exps in by_area.items():
        if s["agents"].get(agent, {}).get("retired"):
            continue
        tail = []
        for e in exps:
            tail = [] if e["status"] == "accepted" else tail + [e]
        failed = [e for e in tail if e["status"] in FAILED]
        if len(failed) >= w["rotate_after_failures"]:
            out.append(f"{agent}: {len(failed)} failed experiments in '{area}' since its last accepted change -> rotate")
        elif tail and now() - parse_iso(tail[0]["ts"]) > dt.timedelta(minutes=w["rotate_after_minutes"]):
            out.append(f"{agent}: >{w['rotate_after_minutes']} min in '{area}' without an accepted change -> rotate")
    return out


UNREAD_SHOWN = 20


def is_lead(cfg, s, me):
    """The human (no agent name) and the lease holder see everything; other agents see what concerns them."""
    return me not in s["agents"] or lease_holder(s, cfg) == me or "accept" in cfg["roles"][s["agents"][me]["role"]]["can"]


def build_status(cfg, s, me=None):
    lead = is_lead(cfg, s, me)
    acc = s["versions"][s["accepted"]]
    base = evaluate(cfg, version_dir(s["accepted"]), cfg["fixtures"]["dev"], cfg["fixtures"]["seeds"])
    used = sum(1 for e in s["evals"] if parse_iso(e["ts"]) > now() - dt.timedelta(hours=1))
    L = ["# Research status", "",
         f"Updated {iso()}", "", "## Goal", "", cfg["goal"]["statement"].strip(), "",
         "## Now", "",
         f"- Accepted: **{acc['id']}** ({acc['hash']}" + (f", from {acc['exp']})" if acc["exp"] else ", baseline)")
         + f" — dev mean {cfg['metric']['name']} = {fmt(base['mean'])} ({cfg['metric']['direction']})",
         f"- Lease holder: {lease_holder(s, cfg) or 'nobody (free)'}",
         f"- Review gate: {'required' if cfg['review']['required'] else 'optional'}",
         f"- Evaluations in the last hour: {used}/{cfg['budget']['evals_per_hour']} "
         f"(reserve {cfg['budget']['reserve']} for the lease holder)"]
    if lead:
        L += ["", "## Roles", ""]
        for name, r in cfg["roles"].items():
            how = "self-join" if r["self_join"] else "assigned only"
            L.append(f"- {name} ({role_seats(s, name)}/{r['count'] or '∞'} seats, {how}): "
                     f"{', '.join(r['can']) or 'read and post only'}")
    L += ["", "## What has been tried, by area (`arpp show <area>` for the full page)", ""]
    L += area_overview(cfg, s) or ["- nothing yet"]
    fresh = sorted(open_ideas(s, cfg).values(), key=lambda i: i["ts"], reverse=True)
    L += ["", f"## Open ideas ({len(fresh)}; take one with `prereg <id> ... --idea <n>`, add with `arpp idea`)", ""]
    L += idea_lines(fresh[:IDEAS_SHOWN]) or ["- none yet"]
    if len(fresh) > IDEAS_SHOWN:
        L.append(f"- … {len(fresh) - IDEAS_SHOWN} more: `arpp show <area>`")
    L += ["", "## Agents", ""]
    claims = live_claims(s, cfg)
    for a, info in sorted(s["agents"].items()):
        if info["retired"]:
            continue
        mine = [c for c, v in claims.items() if v["agent"] == a]
        kind = f"sub-agent of {info['parent']}" if info["parent"] else info["role"]
        L.append(f"- {a} ({kind}): workspace on {info['base']}; working in: {', '.join(mine) or 'nothing'}")
    open_ = sorted((e for e in s["experiments"].values() if e["status"] not in CLOSED), key=lambda e: e["ts"])
    L += ["", f"## Open experiments ({len(open_)})", ""]
    if len(open_) > OPEN_SHOWN:
        L.append(f"- … {len(open_) - OPEN_SHOWN} older ones: `arpp search --status <status>`")
    for e in open_[-OPEN_SHOWN:]:
        last = last_eval(e)
        res = f"{last['verdict']} {fmt(last['improvement'], True)}" if last else "not evaluated"
        rv = ""
        if last:
            ok, no = review_state(cfg, s, e, last["rev"])
            rv = f", reviews +{len(ok)}/-{len(no)}" if ok or no else ""
        lineage = f" [combines {' + '.join(e['parents'])}]" if e.get("parents") else ""
        L.append(f"- {e['id']} ({e['agent']}, {e['area']}){lineage}: {e['status']} — {res}{rv} — "
                 f"{clip(e['hypothesis'], 120)}")
    if not open_:
        L.append("- none")
    pairs, rechecks = combine.suggestions(cfg, s, limit=5)
    if not lead:                                       # only the pairs this agent can act on
        mine = {e["id"] for e in s["experiments"].values() if e["agent"] == me}
        pairs = [p for p in pairs if mine & set(p["ids"])]
        rechecks = [e for e in rechecks if e["id"] in mine]
    if pairs or rechecks:
        L += ["", "## Combination candidates", ""] + combine.suggestion_lines(s, pairs, rechecks)
    L += ["", "## Recent decisions", ""]
    L += [f"- {d['ts']} {d['agent']}: {decision_text(d)}" for d in s["decisions"][-(10 if lead else 5):]] \
        or ["- none yet"]
    warn = rotation_warnings(s, cfg)
    if warn:
        L += ["", "## Rotate", ""] + [f"- {x}" for x in warn]
    if me in s["agents"]:
        unread = inbox_lines(s, me)
        L += ["", f"## Unread for {me} ({len(unread)}; now marked read)", ""]
        L += [f"- {x}" for x in unread[-UNREAD_SHOWN:]] or ["- nothing new"]
        if len(unread) > UNREAD_SHOWN:
            L.append(f"- … {len(unread) - UNREAD_SHOWN} older ones: `arpp search --since <date>`")
    return "\n".join(L) + "\n"


def change_lines(s, evs, me):
    """One line per event since an agent last looked, leaving out its own and the bookkeeping."""
    out = []
    for ev in evs:
        who, k, x = ev["agent"], ev["kind"], ev.get("exp", "")
        if who == me and k not in ("accept", "reject", "rollback"):
            continue
        e = s["experiments"].get(x) or {}
        if k == "accept":
            gone = ", ".join(ev.get("superseded") or [])
            out.append(f"{who} ACCEPTED {x} as {ev['version']}" + (f"; superseded: {gone}" if gone else ""))
        elif k == "reject":
            out.append(f"{x} rejected ({who}): {clip(ev.get('lesson') or ev.get('reason', ''), 110)}")
        elif k == "rollback":
            out.append(f"{who} rolled back to {ev['version']}: {clip(ev.get('reason', ''), 90)}")
        elif k == "prereg":
            out.append(f"{who} started {x} in {ev['plan'].get('area', '?')}: {clip(ev['plan'].get('hypothesis', ''), 90)}")
        elif k == "eval_done":
            out.append(f"{x} ({who}) evaluated: {ev['verdict']} {fmt(ev.get('improvement'), True)}")
        elif k == "handoff":
            out.append(f"{x} handed off by {who} to {ev['to']}")
        elif k == "review":
            out.append(f"{who} reviewed {x}: {ev['verdict']}" + (f" ({e['agent']}'s)" if e.get("agent") else ""))
        elif k == "idea":
            out.append(f"new idea #{ev['n']} ({ev['area']}, {who}): {clip(ev['text'], 90)}")
        elif k in ("join", "spawn", "retire", "assign"):
            out.append(f"{who} {k}{' ' + (ev.get('target') or ev.get('child') or '') if k != 'join' else 'ed'}")
    return out


def build_changes(cfg, s, me, evs, since_ts):
    """`status` for an agent that already saw the full page: only what is new since then."""
    acc = s["versions"][s["accepted"]]
    L = [f"# Since your last status ({since_ts}; `arpp status --full` for everything)", "",
         f"Accepted: **{acc['id']}**" + (f" (from {acc['exp']})" if acc["exp"] else "")
         + f" · lease holder: {lease_holder(s, cfg) or 'nobody'}", ""]
    changes = change_lines(s, evs, me)
    L += [f"- {x}" for x in changes[-30:]] or ["- nothing new from others"]
    if len(changes) > 30:
        L.insert(4, f"- … {len(changes) - 30} earlier changes: `arpp status --full`")
    mine = [e for e in s["experiments"].values() if e["agent"] == me and e["status"] not in CLOSED]
    if mine:
        L += ["", "Your open experiments: " + "; ".join(f"{e['id']} ({outcome(e)})" for e in mine)]
    unread = [m for m in inbox_lines(s, me) if " -> " in m.split("  ", 1)[-1][:60]]   # messages; decisions are above
    if unread:
        L += ["", f"## Unread for {me} ({len(unread)}; now marked read)", ""] + [f"- {x}" for x in unread[-UNREAD_SHOWN:]]
    return "\n".join(L) + "\n"


def notices(cfg, s, agent):
    """What needs this agent's attention right now, in a few words (shown after every command)."""
    me = s["agents"].get(agent)
    if not me or me["retired"]:
        return []
    out = []
    cursor = s["cursors"].get(agent, -1)
    unread = [m for m in s["messages"] if m["agent"] != agent and m["seq"] > cursor and (not m.get("to") or m["to"] == agent)]
    unread += [d for d in s["decisions"] if d["agent"] != agent and d["seq"] > cursor]
    if unread:
        kinds = Counter({"handoff": "handoff", "review": "review"}.get(m["kind"], "decision" if m["kind"] in
                        ("accept", "reject", "rollback") else "message") for m in unread)
        out.append(f"{len(unread)} unread (" + ", ".join(f"{n} {k}{'s' if n > 1 else ''}" for k, n in kinds.items())
                   + ") → arpp status")
    for e in [e for e in s["experiments"].values() if e["agent"] == agent and e["status"] not in CLOSED
              and e["base"] != s["accepted"]][:2]:
        out.append(f"{e['id']} is based on {e['base']}, accepted is {s['accepted']} → re-check it on top: "
                   f"arpp combine {e['id']}-on-{s['accepted']} {e['id']}")
    out += [w.split(": ", 1)[1] for w in rotation_warnings(s, cfg) if w.startswith(agent + ":")]
    holder = s["lease"] and s["lease"]["holder"]
    if holder == agent:
        left = cfg["workflow"]["lease_ttl_minutes"] - (now() - parse_iso(s["lease"]["renewed"])).total_seconds() / 60
        if 0 < left < 15:
            out.append(f"lease expires in {left:.0f} min → arpp lease renew")
    return out


def inbox_lines(s, agent, show_all=False):
    cursor = s["cursors"].get(agent, -1)
    out = []
    for m in s["messages"]:
        if m["agent"] == agent or (m.get("to") and m["to"] != agent):
            continue
        if not show_all and m["seq"] <= cursor:
            continue
        ref = f" [{m['exp']}]" if m.get("exp") else ""
        tag = {"handoff": "HANDOFF", "review": "REVIEW"}.get(m["kind"], "to you" if m.get("to") else "all")
        out.append(f"{m['ts']}  {m['agent']} -> {tag}{ref}: {m['text']}")
    for d in s["decisions"]:
        if d["agent"] != agent and (show_all or d["seq"] > cursor):
            hint = " (your next prereg starts from it)" if d["kind"] in ("accept", "rollback") else ""
            out.append(f"{d['ts']}  {d['agent']} {decision_text(d)}{hint}")
    return sorted(out)
