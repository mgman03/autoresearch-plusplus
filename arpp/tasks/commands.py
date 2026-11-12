"""The tasks loop: task (file one), start (which claims its area), check (run the tests), rebase."""
import argparse
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..core.ledger import append, locked, require_init
from ..core.paths import RESULTS
from ..core.permissions import require, require_agent
from ..core.reports import clip
from ..core.search import closest_experiments, match_label, norm_area, parse_tags
from ..core.state import CLOSED, outcome, replay
from ..core.util import Fail
from ..core.work import register as register_task, start_check, tidy_fields
from ..core.workspace import fresh_workspace, merge_change, rel_path, version_dir, workspace, writable_copy

OUTPUT_LINES = 15     # lines of check output printed; the rest is saved to a file


def run_check(cfg, tree):
    """Run [check] command on a throwaway copy of `tree`, so nothing it writes (caches, build
    output) touches the snapshot. Returns (passed, one-line result, full output)."""
    c = cfg["check"]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "tree"
        writable_copy(tree, work)
        try:
            p = subprocess.run(shlex.split(c["command"]), cwd=work, capture_output=True, text=True,
                               timeout=c["timeout_s"])
        except subprocess.TimeoutExpired:
            return False, f"timed out after {c['timeout_s']} s", ""
        except OSError as e:
            return False, f"could not run {c['command']!r}: {e}", ""
    out = (p.stdout + p.stderr).strip()
    last = next((l.strip() for l in reversed(out.splitlines()) if l.strip()), "")
    result = clip(last, 60) or f"exit {p.returncode}"
    return p.returncode == 0, result if p.returncode == 0 else f"exit {p.returncode}: {result}", out


def check_tree(cfg, tree, name, base=None):
    """Run the check on a snapshot and save its output. Returns the data for the eval_done event."""
    ok, result, out = run_check(cfg, tree)
    log = RESULTS / f"check-{name}.txt"
    RESULTS.mkdir(parents=True, exist_ok=True)
    log.write_text(out + "\n")
    return {"verdict": "passing" if ok else "failing", "class": "good" if ok else "bad", "result": result,
            "log": str(rel_path(log)), "output_tail": out.splitlines()[-OUTPUT_LINES:]}


def cmd_task(args, cfg):
    """File a task on the backlog, for anyone to take up (or close one: --drop)."""
    agent = require_agent(args)
    require_init()
    if args.drop is not None:
        with locked():
            s = replay()
            i = s["ideas"].get(str(args.drop))
            if not i or not i.get("backlog") or i["status"] != "open":
                raise Fail(f"no open task #{args.drop}")
            if args.by and args.by not in s["experiments"]:
                raise Fail(f"no work called {args.by}")
            append("idea_drop", agent, n=args.drop, **({"by": args.by} if args.by else {}))
        print(f"closed task #{args.drop}" + (f": done by {args.by}" if args.by else ""))
        return
    if not args.title or not args.area:
        raise Fail('usage: arpp task "<one line>" --area <area> [--details "..."]   (or --drop <n> [--by <id>])')
    text, raw = tidy_fields(cfg, {"text": args.title, "why": args.details or ""})
    area = norm_area(args.area)
    with locked():
        s = replay()
        me = s["agents"].get(agent)
        if not me or me["retired"]:
            raise Fail(f"{agent} is not an active agent")
        if args.for_ and args.for_ not in s["agents"]:
            raise Fail(f"no agent called {args.for_}")
        n = len(s["ideas"]) + 1
        append("idea", agent, n=n, area=area, backlog=True, tags=parse_tags(args.tags), size=args.size, **text,
               **({"for": args.for_} if args.for_ else {}), **({"raw": raw} if raw else {}))
    print(f"task #{n}" + (f" ({args.size})" if args.size != "normal" else "") + f" filed in '{area}'"
          + (f" for {args.for_}" if args.for_ else "")
          + f"; take it with `arpp start <id> --task {n}`")
    for h in closest_experiments(cfg, s, f"{area}. {text['text']}. {text['why']}", kinds=("exp", "idea"))[:2]:
        if h["very_similar"]:
            d = h["doc"]
            what = d["id"].replace("idea", "task") if d.get("idea", {}).get("backlog") else d["id"]
            print(f"⚠ looks like {what}" + (f" ({outcome(d['exp'])})" if d["exp"] else f" by {d['agent']}"))


def cmd_start(args, cfg):
    agent = require_agent(args)
    require_init()
    s = replay()
    item = None
    if args.task is not None:
        item = s["ideas"].get(str(args.task))                # a backlog task, or an idea
        if not item:
            raise Fail(f"no task or idea #{args.task} (`arpp status` lists them)")
    title = args.title or (item and item["text"])
    area = args.area or (item and item["area"])
    if not title or not area:
        raise Fail("say what you will do: --task <n> from the backlog, or --title \"...\" --area <area>")
    text, raw = tidy_fields(cfg, {"title": title, "description": args.details or (item and item["why"]) or "",
                                  "acceptance": args.acceptance or ""})
    plan = {"area": norm_area(area), **text, "tags": parse_tags(args.tags), **({"raw": raw} if raw else {})}
    if item:
        plan["idea"] = item["n"]
    s = register_task(cfg, agent, args.id, plan, start_fresh=workspace(agent), start_from=args.start_from)
    print(f"started {args.id}; {rel_path(workspace(agent))}/ is a clean copy of {s['accepted']} and "
          f"'{plan['area']}' is yours until you hand off or reject. Change the code (and its tests), "
          f"then `arpp check {args.id}`.")
    hits = [h for h in closest_experiments(cfg, s, f"{plan['area']}. {plan['title']}. {plan['description']}")
            if h["doc"]["id"] != args.id][: cfg["search"]["prereg_show"]]
    if hits:
        print("related earlier work (`arpp show <id>`):")
    for h in hits:
        d = h["doc"]
        print(f"  {d['id']} by {d['agent']} [{d['exp']['area']}] {outcome(d['exp'])} ({match_label(h)})")


def cmd_check(args, cfg):
    agent = require_agent(args)
    require_init()
    s, e, snap, h, rev, base_v = start_check(cfg, agent, args.id, revise="start a new task")
    print(f"{args.id} r{rev}: running `{cfg['check']['command']}` on candidate {h} (based on {base_v}) ...")
    data = check_tree(cfg, snap, f"{args.id}-r{rev}")
    with locked():
        append("eval_done", agent, exp=args.id, rev=rev, candidate=str(rel_path(snap)), hash=h, base=base_v, **data)
    ok, verdict, result = data["class"] == "good", data["verdict"], data["result"]
    print("\n".join(data["output_tail"]))
    print(f"  (full output: {data['log']})")
    print(f"verdict: {verdict} ({result})")
    s = replay()
    if ok:
        to = s["agents"][agent]["parent"] or s["lease"] and s["lease"]["holder"]
        print(f"next: `arpp handoff {args.id} --to {to} \"<what changed and how it was tested>\"`"
              if to and to != agent else f"next: get a review, then `arpp accept {args.id}`")
    if base_v != s["accepted"]:
        print(f"note: {s['accepted']} was accepted meanwhile; accept merges your change onto it when it merges "
              f"cleanly, so only `arpp rebase {args.id}` if the notice says it conflicts")


def cmd_rebase(args, cfg):
    """Bring your task's work up to date with the accepted version: your changes (evaluated or
    not) are merged onto a fresh copy of it, with conflict markers where they clash."""
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        require(s, cfg, agent, "prereg")
        e = s["experiments"].get(args.id)
        if not e or e["agent"] != agent:
            raise Fail(f"{args.id} is not one of your tasks")
        if e["status"] in CLOSED:
            raise Fail(f"{args.id} is already {e['status']}")
        me = s["agents"][agent]
        if me["base"] == s["accepted"]:
            print(f"{args.id}: already based on {s['accepted']}")
            return
        ws = workspace(agent)
        with tempfile.TemporaryDirectory() as tmp:
            mine = Path(tmp) / "mine"
            shutil.copytree(ws, mine)
            old = fresh_workspace(ws, s["accepted"])
            changed, conflicts = merge_change(ws, version_dir(me["base"]), mine, args.id)
        if old:
            shutil.rmtree(old)
        append("rebase", agent, version=s["accepted"], from_version=me["base"], clean=not conflicts)
    print(f"{args.id}: your changes ({len(changed)} file(s)) are now on top of {s['accepted']}"
          + (f"; CONFLICTS in {', '.join(conflicts)}: resolve the <<<<<<< markers" if conflicts else "")
          + f". Then `arpp check {args.id}`.")


class JoinTags(argparse.Action):
    """--tags a, b c: accept the tags split over several words."""

    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, ",".join(values))


def register(add):
    p = add("task", cmd_task, "file a task on the backlog for anyone to take up")
    p.add_argument("title", nargs="?", help="what needs doing, in one line")
    p.add_argument("--area", help="which part of the code it concerns")
    p.add_argument("--details", help="context, the failing case, or how to tell it is done")
    p.add_argument("--size", choices=["easy", "normal", "hard"], default="normal",
                   help="how hard it is: hard tasks go to strong models, easy ones to fast models")
    p.add_argument("--for", dest="for_", metavar="AGENT", help="give it to this agent only")
    p.add_argument("--tags", nargs="*", type=str, action=JoinTags, default="", help="optional labels, comma-separated")
    p.add_argument("--drop", type=int, metavar="N", help="close backlog task #N (not needed, or done elsewhere)")
    p.add_argument("--by", metavar="ID", help="with --drop: the work that already does it")
    p = add("start", cmd_start, "take a task: write what you will do (claims its area, resets your workspace)")
    p.add_argument("id", help="short unique id, e.g. alice-lists")
    p.add_argument("--task", type=int, metavar="N", help="take task #N from the backlog")
    p.add_argument("--title", help="what you will do (default: the backlog task's title)")
    p.add_argument("--area", help="default: the backlog task's area")
    p.add_argument("--details", help="how you will do it")
    p.add_argument("--acceptance", help="how a reviewer can tell it is done")
    p.add_argument("--from", dest="start_from", metavar="ID", help="build on another checked task's change")
    p.add_argument("--tags", nargs="*", type=str, action=JoinTags, default="", help="optional labels, comma-separated")
    p = add("check", cmd_check, "snapshot your workspace and run the project's check command on it")
    p.add_argument("id")
    p = add("rebase", cmd_rebase, "move your task's changes onto the newly accepted version")
    p.add_argument("id")


STUCK_AFTER = 2     # failed attempts after which a task is no longer handed out (the lead rewrites or drops it)


def next_start(cfg, s, agent):
    """`arpp next` for a developer with nothing in progress: start the oldest backlog task in an
    area nobody else is working in, and say what is known about it."""
    from ..core.commands.next import lesson_lines
    from ..core.state import TIER_PREFS, family, live_claims, open_backlog, tier_of
    from ..core.util import slug
    claims = live_claims(s, cfg)
    prefs = TIER_PREFS[tier_of(cfg, agent)]

    def fits(i):
        owner = i.get("for")
        if owner and owner != agent and owner in s["agents"] and not s["agents"][owner]["retired"]:
            return False                  # meant for someone else
        return owner == agent or i.get("size", "normal") in prefs

    stuck = [i for i in open_backlog(s).values() if len(i.get("tried", [])) >= STUCK_AFTER]
    from ..core.state import lease_holder
    role = s["agents"][agent]["role"]
    if role == "researcher" and ideas_due(s, agent) and not backlog_full(cfg, s):
        return ideas_packet(cfg, s, agent, f"look for missing work: you are a researcher, and {s['accepted']} is "
                                           "new to you.")
    if stuck and lease_holder(s, cfg) == agent:
        i = min(stuck, key=lambda i: i["n"])
        return "\n".join([f"NEXT for {agent}: task #{i['n']} ({i['area']}) failed {len(i['tried'])} times and is no "
                          "longer handed out.", f"  task: {i['text']}",
                          *[f"  {x}: {clip(s['experiments'][x].get('reason', ''), 150)}" for x in i["tried"]
                            if x in s["experiments"]], "",
                          f"Do: if it can be done, file it again as a clearer task (`arpp task ...`), then drop this "
                          f"one: `arpp task --drop {i['n']}`. If it isn't needed, just drop it."])
    ranked = sorted((i for i in open_backlog(s).values() if fits(i) and len(i.get("tried", [])) < STUCK_AFTER),
                    key=lambda i: (i.get("for") != agent, prefs.index(i.get("size", "normal"))
                                   if i.get("size", "normal") in prefs else 9, i["n"]))
    for item in ranked:
        c = claims.get(item["area"])
        if c and c["agent"] not in family(s, agent):
            continue
        if any(s["experiments"].get(x, {}).get("closed_on") == s["accepted"] for x in item.get("tried", [])):
            continue        # given up on this very version: nothing has changed that could unblock it
        cover = [h["doc"]["exp"] for h in closest_experiments(cfg, s, f"{item['area']}. {item['text']}. {item['why']}")
                 if h["very_similar"] and h["doc"]["exp"]["status"] not in CLOSED and h["doc"]["agent"] != agent][:1]
        if cover and not item.get("checked_cover"):
            c = cover[0]
            return "\n".join([f"NEXT for {agent}: task #{item['n']} ({item['area']}) may already be covered by {c['id']} "
                              f"({c['agent']}, {c['status']}).", f"  task: {item['text']}",
                              f"  {c['id']}: {clip(c.get('title', ''), 150)}", "",
                              f"Do: if {c['id']} does this task, close it: `arpp task --drop {item['n']} --by {c['id']}`. "
                              f"If not, take it: `arpp start {agent}-<what> --task {item['n']}`."])
        base = f"{agent.replace('/', '-')}-{slug(item['text'].lower())[:28].strip('_-')}".replace("_", "-")
        exp_id, k = base, 2
        while exp_id in s["experiments"]:
            exp_id, k = f"{base}-{k}", k + 1
        plan = {"area": item["area"], "title": item["text"], "description": item["why"], "acceptance": "",
                "tags": [], "idea": item["n"]}
        s = register_task(cfg, agent, exp_id, plan, start_fresh=workspace(agent))
        size = item.get("size", "normal")
        L = [f"NEXT for {agent}: task #{item['n']} ({item['area']}" + (f", {size}" if size != "normal" else "")
             + (", assigned to you" if item.get("for") == agent else "") + f"). I started it for you as {exp_id}; "
             f"'{item['area']}' is yours until you hand off or reject.",
             f"  title: {item['text']}"] + ([f"  details: {item['why']}"] if item["why"] else [])
        if item.get("tried"):
            L.append(f"  tried before: {', '.join(item['tried'])} (`arpp show <id>` for what happened)")
        earlier = lesson_lines(s, item["area"])
        if earlier:
            L += ["Earlier work in this area:"] + earlier
        return "\n".join(L + ["", f"Do: work in {workspace(agent)}/ (code and tests), then "
                                  f"`arpp check {exp_id}`; when it passes, hand it off. If you get stuck, "
                                  f"`arpp reject {exp_id} \"<why>\" --lesson \"<one line>\"` puts it back; if other "
                                  f"work already does it, `arpp reject {exp_id} \"<why>\" --superseded-by <that id>` "
                                  f"closes the task as done."])
    lead = lease_holder(s, cfg) == agent
    if not ideas_due(s, agent, ("idle_ask",) if lead else ("idea", "idle_ask")) or backlog_full(cfg, s):
        return None
    if lead:
        empty = not open_backlog(s) and not any(e["status"] not in CLOSED for e in s["experiments"].values())
        why = ("the backlog is empty and nothing is in progress, so the team is waiting." if empty
               else "nothing needs your decision, and the backlog is running low: plan the next work.")
        return ideas_packet(cfg, s, agent, why)
    return ideas_packet(cfg, s, agent, "nothing on the backlog fits you right now, so find work yourself.")


def ideas_due(s, agent, kinds=("idea", "idle_ask")):
    """Has `agent` not proposed work (or been asked to) since the last accepted version? Then it's its
    turn: once per version. For the lead only being asked counts: filing a task doesn't mean it planned."""
    from ..core.ledger import events
    last_accept, last_mine = -1, -1
    for k, e in enumerate(events()):
        if e["kind"] in ("accept", "init", "rollback"):
            last_accept = k
        elif e.get("agent") == agent and e["kind"] in kinds:
            last_mine = k
    return last_mine < last_accept


def backlog_full(cfg, s):
    """Enough open work for the team already (two per worker): more proposals would only pile up."""
    from ..core.state import open_backlog
    workers = sum(1 for a in s["agents"].values() if not a["retired"] and not a["parent"]
                  and "prereg" in cfg["roles"].get(a["role"], {}).get("can", []))
    ready = [i for i in open_backlog(s).values() if len(i.get("tried", [])) < STUCK_AFTER]
    return len(ready) >= 2 * max(1, workers)


def ledger_digest(cfg, s):
    """What the shared ledger says, for someone looking for missing work."""
    from ..core.state import open_backlog
    L = [f"  goal: {' '.join(cfg['goal']['statement'].split())}", f"  accepted: {s['accepted']}"]
    done = [e for e in s["experiments"].values() if e["status"] == "accepted"][-6:]
    if done:
        L += ["  done so far:"] + [f"    {e['id']}: {clip(e.get('title', ''), 90)}" for e in done]
    bad = [e for e in s["experiments"].values() if e["status"] == "rejected" and (e.get("lesson") or e.get("reason"))][-5:]
    if bad:
        L += ["  failed, with what was learned:"] + [f"    {e['id']}: {clip(e.get('lesson') or e.get('reason'), 110)}"
                                                    for e in bad]
    todo = sorted(open_backlog(s).values(), key=lambda i: i["n"])
    if todo:
        L += ["  already on the backlog (don't file these again):"] + [
            f"    #{i['n']} {i['area']}: {clip(i['text'], 90)}" for i in todo[:12]]
    return L


def ideas_packet(cfg, s, agent, why):
    """Find missing work in the ledger and the goal, and file it (sized). Recorded, so it comes once per version."""
    from ..core.ledger import append, locked
    from ..core.state import lease_holder, tier_of
    with locked():
        append("idle_ask", agent)
    lead = lease_holder(s, cfg) == agent
    tier = tier_of(cfg, agent)
    team = [f"{n} ({tier_of(cfg, n)})" for n, a in sorted(s["agents"].items())
            if not a["retired"] and not a["parent"] and n != agent
            and "prereg" in cfg["roles"].get(a["role"], {}).get("can", [])]
    size = {"strong": "hard or normal", "fast": "easy", "normal": "normal or easy"}[tier]
    L = [f"NEXT for {agent}: {why}", *ledger_digest(cfg, s)]
    if lead:
        L += ["  the team: " + (", ".join(team) or "nobody yet"), "",
              "Do: compare the goal (and the files it names) with what is done, and file the work that is still "
              "missing as small, independent tasks: `arpp task \"<one line>\" --area <area> --size <easy|normal|hard> "
              "--details \"<how to tell it is done>\"`. Hard ones go to strong models, easy ones to fast ones; "
              "`--for <name>` gives one to a particular agent. If the goal is reached, say so: `arpp post \"<why>\"`."]
    else:
        L += ["", "Do: from the goal and the ledger above, find work that is missing (a gap, a follow-up to a failure, "
              f"a weak spot) and file one to three tasks, preferably ones that suit you ({size}): `arpp task \"<one "
              "line>\" --area <area> --size <easy|normal|hard> --details \"<how to tell it is done>\"`. `arpp search` "
              "first, so you don't file what exists. Then `arpp next` again: it may give you one of them."]
    return "\n".join(L)


def next_plan(cfg, s, agent):
    """The lead with nothing to accept and no backlog task to take: if nothing is in progress
    either, the backlog needs filling (an empty backlog leaves every developer waiting)."""
    from ..core.state import open_backlog, tier_of
    if open_backlog(s) or any(e["status"] not in CLOSED for e in s["experiments"].values()):
        return None
    goal = " ".join(cfg["goal"]["statement"].split())
    team = [f"{n} ({tier_of(cfg, n)})" for n, a in sorted(s["agents"].items())
            if not a["retired"] and not a["parent"] and "prereg" in cfg["roles"].get(a["role"], {}).get("can", [])
            and n != agent]
    return "\n".join([f"NEXT for {agent}: the backlog is empty and nothing is in progress, so the developers are "
                      "waiting.", f"  goal: {goal}",
                      f"  accepted: {s['accepted']} (`arpp show` lists what was done)", "",
                      "Do: compare the goal (and any spec it names) with the accepted version, and file the work that "
                      "is missing as small tasks that can be done independently, one per area: "
                      "`arpp task \"<one line>\" --area <area> --size <easy|normal|hard> --details \"<where in the "
                      "spec, how to tell it's done>\"`. Size every task: hard ones go to strong models, easy ones "
                      "to fast models. To give one to a particular agent, add `--for <name>`.",
                      "  the team: " + (", ".join(team) or "nobody yet"),
                      "If the goal is reached, say so: `arpp post \"<why>\"`."])
