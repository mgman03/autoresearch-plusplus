"""Everything agents read: status, experiment pages, area briefs, fixture
histories, the generated .arpp/views/ and the inbox. All of it is derived from the ledger."""
import datetime as dt
import shutil
from collections import Counter

from . import profile
from .paths import STATE, VIEWS
from .permissions import review_state
from .search import similar_areas, token_set
from .state import (CLOSED, decision_text, open_backlog, failed, result_text, summary, known_areas, known_tags, last_eval, lease_holder, live_claims,
                    open_ideas, outcome, role_seats)
from .util import iso, now, parse_iso, slug
from .workspace import candidate_dir, merge_change, version_dir, workspace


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
    L += [f"- **{k.title()}:** {e[k]}" for k in profile.get(cfg).TEXT_FIELDS if e.get(k)]
    L += profile.get(cfg).task_sections(cfg, s, e)
    for title, items, render in (
            ("Handoffs", e["handoffs"], lambda h: f"- {h['ts']} {h['agent']} → {h['to']}: {h.get('text', '')}"),
            ("Reviews", e["reviews"], lambda r: f"- {r['ts']} {r['agent']} on r{r['rev']}: **{r['verdict']}** — {r['text']}")):
        if items:
            L += ["", f"## {title}", ""] + ([f"- ({len(items) - 4} earlier, in the ledger)"] if len(items) > 4 else [])
            L += [render(x) for x in items[-4:]]
    return "\n".join(L) + "\n"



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
              ("Failed attempts and their lessons", [e for e in exps if failed(e)]),
              ("Superseded", [e for e in exps if e["status"] == "superseded"]),
              ("Open", [e for e in exps if e["status"] not in CLOSED and not failed(e)])]
    for title, items in groups:
        if items or title != "Superseded by combinations":
            L += ["", f"## {title}", ""]
            L += [f"- **{e['id']}** ({e['agent']}): {outcome(e)} — {summary(e)}" for e in items] or ["- none"]
    ideas = [i for i in s["ideas"].values() if i["area"] == area]
    open_ = [i for i in open_ideas(s, cfg).values() if i["area"] == area]
    L += ["", f"## Open ideas ({profile.take_hint(cfg)} takes one up)", ""]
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
    L += profile.get(cfg).area_sections(cfg, s, area, exps)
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


BACKLOG_SHOWN = 15


def backlog_lines(cfg, s):
    """The open backlog, oldest first (filed work waits its turn), as a status section."""
    items = sorted(open_backlog(s).values(), key=lambda i: i["n"])
    if not items:
        return []
    L = ["", f"## Backlog ({len(items)} open; take one with {profile.take_hint(cfg)})", ""]
    L += [f"- #{i['n']} {i['area']}: {clip(i['text'], 110)}" + (f" (tried before: {', '.join(i['tried'])})"
                                                                 if i.get("tried") else "")
          for i in items[:BACKLOG_SHOWN]]
    if len(items) > BACKLOG_SHOWN:
        L.append(f"- … {len(items) - BACKLOG_SHOWN} more: `arpp search` or `arpp show <area>`")
    return L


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
                f"{e['id']} ({result_text(last_eval(e)) if last_eval(e) else '?'})"
                for e in won[-OVERVIEW_LESSONS * 2:]) + (f" (+{len(won) - OVERVIEW_LESSONS * 2} earlier)"
                                                          if len(won) > OVERVIEW_LESSONS * 2 else ""))
        bad = [e for e in exps if failed(e)]
        if bad:
            lessons = [clip(e.get("lesson") or e.get("auto_lesson") or e.get("reason") or e["status"], 90)
                       for e in bad[-OVERVIEW_LESSONS:]]
            parts.append(f"{len(bad)} failed: " + "; ".join(lessons))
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



def refresh_views(cfg, s):
    """Regenerate .arpp/views/ (plain markdown, grep-friendly). Call with the ledger lock held."""
    if not s["accepted"]:
        return
    tmp = STATE / "views.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    for d in ("experiments", "areas"):
        (tmp / d).mkdir(parents=True)
    for e in s["experiments"].values():
        (tmp / "experiments" / f"{slug(e['id'])}.md").write_text(experiment_md(cfg, s, e))
    areas = known_areas(s)
    for a in areas:
        (tmp / "areas" / f"{slug(a)}.md").write_text(brief_md(cfg, s, a))
    extra = profile.get(cfg).pages(cfg, s)
    for path, md in extra.items():
        (tmp / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp / path).write_text(md)
    (tmp / "INDEX.md").write_text(index_md(s, areas, sorted(extra)))
    old = STATE / "views.old"
    shutil.rmtree(old, ignore_errors=True)
    if VIEWS.exists():
        VIEWS.rename(old)
    tmp.rename(VIEWS)
    shutil.rmtree(old, ignore_errors=True)


def index_md(s, areas, pages):
    L = ["# Index (generated — do not edit)", "",
         "Grep this directory, or use `arpp search` and `arpp show <name>`.", "",
         f"Accepted version: **{s['accepted']}**", "", "## Areas", ""]
    L += [f"- [{a}](areas/{slug(a)}.md): {n} experiments" for a, n in sorted(areas.items())] or ["- none yet"]
    tag_counts = known_tags(s)
    if tag_counts:
        L += ["", "## Tags", ""]
        for t, n in tag_counts.most_common():
            ids = [e["id"] for e in s["experiments"].values() if t in (e.get("tags") or [])]
            L.append(f"- **{t}** ({n}): " + ", ".join(f"[{i}](experiments/{slug(i)}.md)" for i in ids))
    if pages:
        L += ["", "## More pages", ""] + [f"- [{p.rsplit('/', 1)[-1][:-3]}]({p})" for p in pages]
    L += ["", "## Work (newest first)", ""]
    L += [f"- [{e['id']}](experiments/{slug(e['id'])}.md) — {e['area']} — {outcome(e)}"
          for e in sorted(s["experiments"].values(), key=lambda e: e["ts"], reverse=True)] or ["- none yet"]
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------- status and inbox

def rotation_warnings(s, cfg):
    if not cfg["workflow"]["experiments"]:
        return []
    w, out, by_area = cfg["workflow"], [], {}
    for e in sorted(s["experiments"].values(), key=lambda e: e["ts"]):
        by_area.setdefault((e["agent"], e["area"]), []).append(e)
    for (agent, area), exps in by_area.items():
        if s["agents"].get(agent, {}).get("retired"):
            continue
        tail = []
        for e in exps:
            tail = [] if e["status"] == "accepted" else tail + [e]
        bad = [e for e in tail if failed(e)]
        if len(bad) >= w["rotate_after_failures"]:
            out.append(f"{agent}: {len(bad)} failed experiments in '{area}' since its last accepted change -> rotate")
        elif tail and now() - parse_iso(tail[0]["ts"]) > dt.timedelta(minutes=w["rotate_after_minutes"]):
            out.append(f"{agent}: >{w['rotate_after_minutes']} min in '{area}' without an accepted change -> rotate")
    return out


UNREAD_SHOWN = 20


def is_lead(cfg, s, me):
    """The human (no agent name) and the lease holder see everything; other agents see what concerns them."""
    return me not in s["agents"] or lease_holder(s, cfg) == me or "accept" in cfg["roles"][s["agents"][me]["role"]]["can"]


def total_line(cfg):
    from .progress import ago, total
    t = total(cfg)
    if not t:
        return []
    last = t["last"]
    return [f"- **The goal, {t['name']}: {t['now']:,}** (start {t['start']:,}, {t['gain']:,} better"
            + (f"; last {ago(last['ts'])}: {last['gain']:,} on {last['what']} by {last['by']})" if last else ")")]


def plain_status(cfg, s, me):
    """An agent's status in a project that runs no experiments now ([workflow] experiments = false): the goal, who
    is there, the newest ideas and its messages. Every line is paid for again on each later turn."""
    fresh = sorted(open_ideas(s, cfg).values(), key=lambda i: i["ts"], reverse=True)[:5]
    unread = inbox_lines(s, me, cfg=cfg)
    L = ["# Status", "", cfg["goal"]["statement"].strip(), "", *total_line(cfg),
         f"- Lead: {lease_holder(s, cfg) or 'nobody'}",
         "- Team: " + ", ".join(a for a, info in sorted(s["agents"].items()) if not info["retired"]),
         "", "Newest ideas (`arpp search \"<phrase>\"` finds the rest):", *(idea_lines(fresh) or ["- none yet"]),
         "", f"## Unread for {me} ({len(unread)}; now marked read)", "", *([f"- {x}" for x in unread[-UNREAD_SHOWN:]] or ["- nothing new"])]
    return "\n".join(L) + "\n"


def build_status(cfg, s, me=None):
    lead = is_lead(cfg, s, me)
    if me in s["agents"] and not cfg["workflow"]["experiments"]:
        return plain_status(cfg, s, me)
    acc = s["versions"][s["accepted"]]
    prof = profile.get(cfg)
    used = sum(1 for e in s["evals"] if parse_iso(e["ts"]) > now() - dt.timedelta(hours=1))
    L = ["# Status", "",
         f"Updated {iso()}", "", "## Goal", "", cfg["goal"]["statement"].strip(), "",
         "## Now", "",
         f"- Accepted: **{acc['id']}** ({acc['hash']}" + (f", from {acc['exp']})" if acc["exp"] else ", baseline)"),
         *total_line(cfg), *prof.status_now(cfg, s),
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
    L += backlog_lines(cfg, s)
    fresh = sorted(open_ideas(s, cfg).values(), key=lambda i: i["ts"], reverse=True)
    L += ["", f"## Open ideas ({len(fresh)}; take one with {profile.take_hint(cfg)}, add with `arpp idea`)", ""]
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
    L += ["", f"## Open {prof.UNIT}s ({len(open_)})", ""]
    if len(open_) > OPEN_SHOWN:
        L.append(f"- … {len(open_) - OPEN_SHOWN} older ones: `arpp search --status <status>`")
    for e in open_[-OPEN_SHOWN:]:
        last = last_eval(e)
        res = f"{last['verdict']} {result_text(last)}" if last else "not checked yet"
        rv = ""
        if last:
            ok, no = review_state(cfg, s, e, last["rev"])
            rv = f", reviews +{len(ok)}/-{len(no)}" if ok or no else ""
        lineage = f" [combines {' + '.join(e['parents'])}]" if e.get("parents") else ""
        L.append(f"- {e['id']} ({e['agent']}, {e['area']}){lineage}: {e['status']} — {res}{rv} — "
                 f"{clip(summary(e), 120)}")
    if not open_:
        L.append("- none")
    L += profile.get(cfg).status_sections(cfg, s, me, lead)
    L += ["", "## Recent decisions", ""]
    L += [f"- {d['ts']} {d['agent']}: {decision_text(d)}" for d in s["decisions"][-(10 if lead else 5):]] \
        or ["- none yet"]
    warn = [x for x in rotation_warnings(s, cfg) if lead or x.startswith(f"{me}:")]      # an agent: only its own
    if warn:
        L += ["", "## Rotate", ""] + [f"- {x}" for x in warn]
    if me in s["agents"]:
        unread = inbox_lines(s, me, cfg=cfg)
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
            out.append(f"{who} started {x} in {ev['plan'].get('area', '?')}: {clip(summary(ev['plan']), 90)}")
        elif k == "eval_done":
            out.append(f"{x} ({who}) checked: {ev['verdict']} {result_text(ev)}".rstrip())
        elif k == "handoff":
            out.append(f"{x} handed off by {who} to {ev['to']}")
        elif k == "review":
            out.append(f"{who} reviewed {x}: {ev['verdict']}" + (f" ({e['agent']}'s)" if e.get("agent") else ""))
        elif k == "idea":
            what = "task" if ev.get("backlog") else "idea"
            out.append(f"new {what} #{ev['n']} ({ev['area']}, {who}): {clip(ev['text'], 90)}")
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
    unread = [m for m in inbox_lines(s, me, cfg=cfg) if " -> " in m.split("  ", 1)[-1][:60]]   # messages; decisions are above
    if unread:
        L += ["", f"## Unread for {me} ({len(unread)}; now marked read)", ""] + [f"- {x}" for x in unread[-UNREAD_SHOWN:]]
    return "\n".join(L) + "\n"


def stale_conflicts(s, e, agent):
    """Would e's change (its last checked candidate, or else the author's workspace) conflict
    with the accepted version?"""
    last = last_eval(e)
    if last:
        base, theirs = version_dir(last["base"]), candidate_dir(last["candidate"])
    else:
        base, theirs = version_dir(s["agents"][agent]["base"]), workspace(agent)
    if not theirs.exists():
        return False
    return bool(merge_change(version_dir(s["accepted"]), base, theirs, e["id"], dry_run=True)[1])


def notices(cfg, s, agent):
    """What needs this agent's attention right now, in a few words (shown after every command)."""
    me = s["agents"].get(agent)
    if not me or me["retired"]:
        return []
    out = []
    cursor = s["cursors"].get(agent, -1)
    unread = [m for m in s["messages"] if m["seq"] > cursor and for_agent(m, agent)]
    unread += [d for d in s["decisions"] if d["seq"] > cursor and concerns(s, d, agent)]
    if unread:
        kinds = Counter({"handoff": "handoff", "review": "review"}.get(m["kind"], "decision" if m["kind"] in
                        ("accept", "reject", "rollback") else "message") for m in unread)
        out.append(f"{len(unread)} unread (" + ", ".join(f"{n} {k}{'s' if n > 1 else ''}" for k, n in kinds.items())
                   + ") → arpp status")
    prof = profile.get(cfg)
    for e in [e for e in s["experiments"].values() if e["agent"] == agent and e["status"] not in CLOSED
              and (last_eval(e) or e)["base"] != s["accepted"]][:2]:
        if prof.check_tree and not stale_conflicts(s, e, agent):
            continue        # accept merges it onto the new version itself: nothing for the author to do
        out.append(f"{e['id']} is based on {(last_eval(e) or e)['base']}, accepted is {s['accepted']} → "
                   + prof.stale_hint(e["id"], s["accepted"]))
    out += [w.split(": ", 1)[1] for w in rotation_warnings(s, cfg) if w.startswith(agent + ":")]
    holder = s["lease"] and s["lease"]["holder"]
    if holder == agent:
        left = cfg["workflow"]["lease_ttl_minutes"] - (now() - parse_iso(s["lease"]["renewed"])).total_seconds() / 60
        if 0 < left < 15:
            out.append(f"lease expires in {left:.0f} min → arpp lease renew")
    return out


def for_agent(m, agent):
    """Is this message sent to the agent? Notes are in the ledger for everyone, but sent to nobody."""
    return m["agent"] != agent and not m.get("note") and (not m.get("to") or m["to"] == agent)


def concerns(s, d, agent):
    """Is this decision news for the agent? A new accepted version is for everyone, a rejection only for its author."""
    return d["agent"] != agent and (d["kind"] != "reject" or (s["experiments"].get(d.get("exp")) or {}).get("agent") == agent)


def inbox_lines(s, agent, show_all=False, cfg=None):
    cursor = s["cursors"].get(agent, -1)
    out = []
    for m in s["messages"]:
        if not for_agent(m, agent):
            continue
        if not show_all and m["seq"] <= cursor:
            continue
        ref = f" [{m['exp']}]" if m.get("exp") else ""
        tag = {"handoff": "HANDOFF", "review": "REVIEW"}.get(m["kind"], "to you" if m.get("to") else "all")
        wait = ""
        if m["kind"] == "handoff" and cfg and cfg["review"]["required"] and m.get("exp") in s["experiments"]:
            e = s["experiments"][m["exp"]]
            ok, _ = review_state(cfg, s, e, last_eval(e)["rev"]) if e["evals"] else ([], [])
            if e["status"] == "handed-off" and len(ok) < cfg["review"]["min_approvals"]:
                wait = " (needs a review first; `arpp next` offers it once approved)"
        out.append(f"{m['ts']}  {m['agent']} -> {tag}{ref}: {m['text']}{wait}")
    for d in s["decisions"]:
        if concerns(s, d, agent) and (show_all or d["seq"] > cursor):
            hint = " (new work starts from it)" if d["kind"] in ("accept", "rollback") else ""
            out.append(f"{d['ts']}  {d['agent']} {decision_text(d)}{hint}")
    return sorted(out)
