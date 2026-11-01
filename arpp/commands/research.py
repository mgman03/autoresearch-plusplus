"""The research loop: prereg (which also claims the area), eval, combine, handoff, review,
reject and post."""
import re
from collections import Counter

from .. import combine
from ..evaluation import run_evaluator
from ..experiments import create_combination, evaluate_experiment, register as register_experiment
from ..ledger import append, locked, require_init
from ..permissions import owns, require, require_agent
from ..search import closest_experiments, match_label, new_tag_warnings, norm_area, parse_tags, similar_areas
from ..text import learn, run_together, tidy
from ..reports import clip
from ..state import CLOSED, family, known_areas, lease_holder, open_ideas, outcome, replay
from ..util import Fail
from ..workspace import rel_path, version_dir, workspace


def learn_project_vocabulary():
    """Teach the splitter names agents already write as separate words, and the identifiers in
    the accepted version's code (kept whole), so 'Rythopening' -> 'Ryth opening'."""
    s = replay()
    texts = [m.get("text", "") for m in s["messages"]]
    for e in s["experiments"].values():
        texts += [e.get(k) or "" for k in ("hypothesis", "evidence", "change", "lesson")]
    names = Counter(w for t in texts for w in re.findall(r"(?<![A-Za-z0-9])[A-Z][a-z]{2,}(?![A-Za-z0-9])", t))
    idents = set()
    if s["accepted"]:
        for f in version_dir(s["accepted"]).rglob("*"):
            if f.is_file() and f.stat().st_size < 1_000_000:
                idents |= {w for w in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b", f.read_text(errors="ignore"))
                           if re.search(r"[a-z][A-Z]", w)}
    learn([w for w, n in names.items() if n >= 2], idents)


def tidy_fields(cfg, fields, fix=None):
    """Split run-together words in text fields before they are stored ([text] tidy). Returns
    (tidied fields, the originals of the fields that changed). With tidy off, only warns."""
    if not cfg["text"]["tidy"]:
        glued = run_together(" ".join(v for v in fields.values() if isinstance(v, str)))
        if glued:
            print(f"⚠ write words separately so others can read and find this: {', '.join(glued[:5])}"
                  + (f"\n  {fix}" if fix else ""))
        return fields, {}
    if any(isinstance(v, str) and run_together(v) for v in fields.values()):
        learn_project_vocabulary()
    out, raw, changes = {}, {}, []
    for k, v in fields.items():
        new, changed = tidy(v) if isinstance(v, str) else (v, [])
        out[k] = new
        if changed:
            raw[k] = v
            changes += changed
    if changes:
        shown = ", ".join(f"{a} -> {b}" for a, b in changes[:4]) + (" …" if len(changes) > 4 else "")
        print(f"tidied run-together words before storing: {shown} (original kept in the ledger)")
    return out, raw


def cmd_prereg(args, cfg):
    agent = require_agent(args)
    require_init()
    text, raw = tidy_fields(cfg, {"hypothesis": args.hypothesis, "evidence": args.evidence, "change": args.change,
                                  "criteria": args.criteria, "risks": args.risks},
                            fix=f"fix it by pre-registering {args.exp} again (allowed until it has results)")
    plan = {"area": norm_area(args.area), **text, "tags": parse_tags(args.tags), **({"raw": raw} if raw else {})}
    if not plan["tags"]:
        raise Fail("name the techniques with --tags, e.g. --tags simulated-annealing,2-opt (see `arpp show`)")
    if args.idea is not None:
        plan["idea"] = args.idea
    rewrite = args.exp in replay()["experiments"]
    s = register_experiment(cfg, agent, args.exp, plan, start_fresh=workspace(agent), start_from=args.start_from)
    if rewrite:
        print(f"rewrote the plan of {args.exp} (the previous text stays in the ledger)")
    else:
        print(f"pre-registered {args.exp}; {rel_path(workspace(agent))}/ is a clean copy of {s['accepted']} and "
              f"'{plan['area']}' is yours until you hand off or reject. Edit, then `arpp eval {args.exp}`.")
    warn_about_prior_work(cfg, s, args.exp, plan)


def warn_about_prior_work(cfg, s, exp_id, plan):
    """Point out near-duplicate experiments, area names and tags right when a plan is written."""
    if plan["area"] not in known_areas(s):
        near = similar_areas(s, plan["area"])
        if near:
            print(f"⚠ new area '{plan['area']}' looks like existing {', '.join(near)}; reuse the existing name so "
                  f"history stays together (pre-register {exp_id} again with --area <name>)")
    text = ". ".join(x for x in (plan["area"], plan["hypothesis"], plan["evidence"], plan["change"],
                                 " ".join(plan["tags"])) if x)
    hits = closest_experiments(cfg, s, text)
    shown = hits[: cfg["search"]["prereg_show"]]
    if shown:
        print("closest earlier work (read it before implementing: `arpp show <id>`):")
    for h in shown:
        d = h["doc"]
        flag = "  ⚠ very similar" if h["very_similar"] else ""
        print(f"  {d['id']} by {d['agent']} [{d['exp']['area']}] {outcome(d['exp'])} ({match_label(h)}){flag}"
              f"\n    {d['exp']['hypothesis'][:160]}")
    if any(h["very_similar"] for h in shown):
        print("  ⚠ Make sure your mechanism is materially different, or combine with it (`arpp combine`).")
    for w in new_tag_warnings(s, plan["tags"]):
        print(w + f" (pre-register {exp_id} again to change it)")
    if plan.get("idea"):
        return
    ideas = open_ideas(s, cfg)
    near = [h for h in closest_experiments(cfg, s, text, kinds=("idea",)) if h["doc"]["idea"]["n"] in
            {i["n"] for i in ideas.values()}][:2]
    for h in near:
        i = h["doc"]["idea"]
        print(f"open idea #{i['n']} by {i['agent']} looks related ({match_label(h)}): {clip(i['text'], 120)}\n"
              f"    if your plan is this idea, pre-register again with --idea {i['n']} (the author is told)")


def cmd_idea(args, cfg):
    """Write an idea down for later, by you or anyone else, or drop one of yours."""
    agent = require_agent(args)
    require_init()
    if args.drop:
        with locked():
            s = replay()
            i = s["ideas"].get(str(args.drop))
            if not i or i["status"] != "open":
                raise Fail(f"no open idea #{args.drop}")
            if i["agent"] not in family(s, agent) and lease_holder(s, cfg) != agent:
                raise Fail(f"idea #{args.drop} is {i['agent']}'s")
            append("idea_drop", agent, n=args.drop)
        print(f"dropped idea #{args.drop}")
        return
    if not args.text or not args.area:
        raise Fail('usage: arpp idea "<one line>" --area <area> [--why "<evidence>"]   (or --drop <n>)')
    text, raw = tidy_fields(cfg, {"text": args.text, "why": args.why or ""})
    area = norm_area(args.area)
    with locked():
        s = replay()
        me = s["agents"].get(agent)
        if not me or me["retired"]:
            raise Fail(f"{agent} is not an active agent")
        mine = sorted(n for n, i in open_ideas(s, cfg).items() if i["agent"] == agent)
        cap = cfg["workflow"]["max_open_ideas"]
        if len(mine) >= cap:
            raise Fail(f"you already have {cap} open ideas (#{', #'.join(mine)}). Keep the best: drop one with "
                       "`arpp idea --drop <n>`, or take one up with `arpp prereg <id> ... --idea <n>`")
        n = len(s["ideas"]) + 1
        append("idea", agent, n=n, area=area, **text, **({"raw": raw} if raw else {}))
    print(f"idea #{n} recorded in '{area}'; anyone can take it up with `arpp prereg <id> ... --idea {n}`")
    if area not in known_areas(s) and similar_areas(s, area):
        print(f"⚠ new area '{area}' looks like existing {', '.join(similar_areas(s, area))}")
    for h in closest_experiments(cfg, s, f"{area}. {text['text']}. {text['why']}", kinds=("exp", "idea"))[:2]:
        d = h["doc"]
        if h["very_similar"] and d["exp"]:
            print(f"⚠ looks like {d['id']} ({outcome(d['exp'])}); check `arpp show {d['id']}`")
        elif h["very_similar"]:
            print(f"⚠ looks like {d['id']} (open idea by {d['agent']})")


def cmd_eval(args, cfg):
    agent = require_agent(args)
    require_init()
    evaluate_experiment(cfg, agent, args.exp, full=args.full)


def cmd_combine(args, cfg):
    agent = require_agent(args)
    require_init()
    text, _ = tidy_fields(cfg, {"hypothesis": args.hypothesis, "criteria": args.criteria})
    _, plan, results, warnings, old = create_combination(
        cfg, agent, args.exp, args.parents, area=args.area, hypothesis=text["hypothesis"],
        criteria=text["criteria"], tags=parse_tags(args.tags))
    for w in warnings:
        print(w)
    ws = rel_path(workspace(agent))
    print(f"combination {args.exp}: {ws}/ = accepted version + " + " + ".join(plan["parents"])
          + (f" (previous workspace kept at {rel_path(old)}/)" if old else ""))
    for pid, clean, out in results:
        print(f"  {pid}: {'applied cleanly' if clean else 'CONFLICTS'}" + (f"\n    {out}" if out and not clean else ""))
    s = replay()
    shared = combine.overlaps([s["experiments"][p] for p in plan["parents"]])
    for path, where, ids in shared:
        print(f"⚠ {' and '.join(ids)} both change {where} in {path}: the patches merged, but check by hand "
              "that the two changes still work together")
    if not all(clean for _, clean, _ in results):
        print(f"next: resolve the *.rej files in {ws}/ (keep both ideas working together), then `arpp eval {args.exp}`")
        return
    if cfg["workflow"]["combine_smoke"]:
        smoke_check(cfg, workspace(agent))
    print(f"next: `arpp eval {args.exp}` scores it against the accepted version and against each parent")


def smoke_check(cfg, ws):
    """Run the evaluator once on one fixture and seed, so a combination that crashes is caught
    in seconds instead of after a full evaluation. Not counted against the budget."""
    fixture, seed = cfg["fixtures"]["dev"][0], cfg["fixtures"]["seeds"][0]
    out, err = run_evaluator(cfg, ws, [fixture], seed)
    errors = [err] if err else out.get("errors", []) + ([] if fixture in out.get("scores", {}) else
                                                      [f"no score for {fixture}"])
    if errors:
        print(f"✗ smoke check on {fixture} failed: {errors[0][:300]}\n  the merged changes break each other; "
              "fix the workspace before evaluating")
    else:
        print(f"✓ smoke check: runs cleanly on {fixture} ({out['scores'][fixture]:.6g})")


def cmd_handoff(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        require(s, cfg, agent, "handoff")
        e = s["experiments"].get(args.exp)
        if not e:
            raise Fail(f"no experiment {args.exp}")
        if not owns(s, agent, e):
            raise Fail(f"{args.exp} is not yours or your sub-agent's")
        if not e["evals"]:
            raise Fail("evaluate before handing off")
        parent = s["agents"][agent]["parent"]
        if parent and args.to != parent:
            raise Fail(f"sub-agents hand off to their parent ({parent}), who combines or forwards it")
        if args.to not in s["agents"]:
            raise Fail(f"no agent {args.to}")
        text, raw = tidy_fields(cfg, {"text": args.text})
        append("handoff", agent, exp=args.exp, to=args.to, **text, **({"raw": raw} if raw else {}))
    print(f"handed {args.exp} to {args.to}")


def cmd_review(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        require(s, cfg, agent, "review")
        e = s["experiments"].get(args.exp)
        if not e or not e["evals"]:
            raise Fail(f"{args.exp} has no evaluated candidate to review")
        if agent in family(s, e["agent"]):
            raise Fail("you cannot review your own (or your family's) experiment")
        if e["status"] in CLOSED:
            raise Fail(f"{args.exp} is already {e['status']}")
        rev = e["evals"][-1]["rev"]
        text, raw = tidy_fields(cfg, {"text": args.text})
        append("review", agent, exp=args.exp, rev=rev, verdict=args.verdict, **text, **({"raw": raw} if raw else {}))
    print(f"{args.verdict} recorded on {args.exp} r{rev}")


def cmd_reject(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        e = s["experiments"].get(args.exp)
        if not e:
            raise Fail(f"no experiment {args.exp}")
        if not owns(s, agent, e) and lease_holder(s, cfg) != agent:
            raise Fail("only the author, its parent or the lease holder can reject")
        if e["status"] in CLOSED:
            raise Fail(f"{args.exp} is already {e['status']}")
        text, raw = tidy_fields(cfg, {"reason": args.reason, "lesson": args.lesson})
        append("reject", agent, exp=args.exp, **text, **({"raw": raw} if raw else {}))
    print(f"rejected {args.exp}: recorded so nobody repeats it blindly")


def cmd_post(args, cfg):
    agent = require_agent(args)
    require_init()
    text, raw = tidy_fields(cfg, {"text": args.text})
    with locked():
        append("msg", agent, to=args.to, **text, **({"raw": raw} if raw else {}))
    print("posted" + (f" to {args.to}" if args.to else " to everyone"))


def register(add):
    p = add("prereg", cmd_prereg, "write the plan BEFORE seeing results")
    p.add_argument("exp", help="short unique id, e.g. alice-2opt")
    p.add_argument("--area", required=True, help="what part of the problem this targets")
    p.add_argument("--hypothesis", required=True, help="the mechanism you believe will help, and why")
    p.add_argument("--evidence", default="", help="observed failure that motivated it")
    p.add_argument("--change", default="", help="what you will change")
    p.add_argument("--criteria", required=True, help="what result counts as success / failure")
    p.add_argument("--risks", default="")
    p.add_argument("--tags", required=True, help="the techniques, comma-separated, e.g. 'simulated-annealing,2-opt'")
    p.add_argument("--idea", type=int, metavar="N", help="this plan takes up open idea #N (its author is told)")
    p.add_argument("--from", dest="start_from", metavar="EXP",
                   help="build on an evaluated experiment: start from the accepted version plus its change")
    p = add("eval", cmd_eval, "snapshot your workspace and score it against the accepted version")
    p.add_argument("exp")
    p.add_argument("--full", action="store_true", help="print every fixture, not just the biggest changes")
    p = add("combine", cmd_combine, "merge the changes of evaluated experiments into a new experiment")
    p.add_argument("exp", help="id of the new combination, e.g. alice-oropt+restarts")
    p.add_argument("parents", nargs="+", help="experiments to combine, applied in this order")
    p.add_argument("--area", help="default: the parents' area, or 'combination'")
    p.add_argument("--hypothesis", help="default: why the parents should stack")
    p.add_argument("--criteria", help="default: beat the accepted version and every parent")
    p.add_argument("--tags", default="", help="added to the parents' tags")
    p = add("handoff", cmd_handoff, "pass an evaluated experiment to the lead (sub-agents: to their parent)")
    p.add_argument("exp")
    p.add_argument("--to", required=True)
    p.add_argument("text")
    p = add("review", cmd_review, "reviewer: approve or request changes on someone else's experiment")
    p.add_argument("exp")
    p.add_argument("verdict", choices=["approve", "changes"])
    p.add_argument("text")
    p = add("reject", cmd_reject, "close an experiment as failed, with the reason and the lesson")
    p.add_argument("exp")
    p.add_argument("reason", help="what happened")
    p.add_argument("--lesson", required=True, help="one line others should know before trying something similar")
    p = add("idea", cmd_idea, "write an idea down for anyone to take up later (or --drop <n> one of yours)")
    p.add_argument("text", nargs="?")
    p.add_argument("--area")
    p.add_argument("--why", help="the evidence or reasoning behind it")
    p.add_argument("--drop", type=int, metavar="N", help="drop your open idea #N")
    p = add("post", cmd_post, "message everyone (or --to one agent)")
    p.add_argument("text")
    p.add_argument("--to")
