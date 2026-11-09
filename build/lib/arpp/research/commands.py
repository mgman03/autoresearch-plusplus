"""The research loop: prereg (which also claims the area), eval, combine, handoff, review,
reject and post."""
import argparse

from ..core.ledger import require_init
from ..core.permissions import require_agent
from ..core.reports import clip
from ..core.search import closest_experiments, match_label, new_tag_warnings, norm_area, parse_tags, similar_areas
from ..core.state import known_areas, open_ideas, outcome, replay
from ..core.util import Fail
from ..core.work import register as register_experiment, tidy_fields
from ..core.workspace import rel_path, workspace
from . import combine
from .evaluation import run_evaluator
from .experiments import create_combination, evaluate_experiment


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
    for pid, conflicts in results:
        print(f"  {pid}: " + (f"CONFLICTS in {', '.join(conflicts)}" if conflicts else "merged cleanly"))
    s = replay()
    shared = combine.overlaps([s["experiments"][p] for p in plan["parents"]])
    for path, where, ids in shared:
        print(f"⚠ {' and '.join(ids)} both change {where} in {path}: check by hand "
              "that the two changes still work together")
    if any(conflicts for _, conflicts in results):
        print(f"next: resolve the <<<<<<< conflict markers in {ws}/ (keep both ideas working together), "
              f"then `arpp eval {args.exp}`")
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


class JoinTags(argparse.Action):
    """--tags a, b c: accept the tags split over several words."""

    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, ",".join(values))


def register(add):
    p = add("prereg", cmd_prereg, "write the plan BEFORE seeing results")
    p.add_argument("exp", help="short unique id, e.g. alice-2opt")
    p.add_argument("--area", required=True, help="what part of the problem this targets")
    p.add_argument("--hypothesis", required=True, help="the mechanism you believe will help, and why")
    p.add_argument("--evidence", default="", help="observed failure that motivated it")
    p.add_argument("--change", default="", help="what you will change")
    p.add_argument("--criteria", required=True, help="what result counts as success / failure")
    p.add_argument("--risks", default="")
    p.add_argument("--tags", nargs="*", type=str, action=JoinTags, required=True, help="the techniques, comma-separated, e.g. 'simulated-annealing,2-opt'")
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
    p.add_argument("--tags", nargs="*", type=str, action=JoinTags, default="", help="added to the parents' tags")
