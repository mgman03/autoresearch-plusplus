"""The research loop: claim, prereg, eval, combine, suggest, tag, handoff, review, reject,
post and inbox."""
import re
from collections import Counter

from .. import combine
from ..evaluation import run_evaluator
from ..experiments import create_combination, evaluate_experiment, register as register_experiment
from ..ledger import append, locked, require_init
from ..permissions import owns, require, require_agent
from ..reports import inbox_lines
from ..search import closest_experiments, match_label, new_tag_warnings, norm_area, parse_tags, similar_areas
from ..text import learn, run_together, tidy
from ..state import CLOSED, family, known_areas, known_tags, lease_holder, outcome, replay
from ..util import Fail, iso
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


def cmd_claim(args, cfg):
    agent = require_agent(args)
    require_init()
    area = norm_area(args.area)
    with locked():
        s = replay()
        require(s, cfg, agent, "claim")
        c = s["claims"].get(area)
        if c and c["agent"] != agent:
            raise Fail(f"'{area}' is claimed by {c['agent']} since {c['since']}: {c['note']}")
        append("claim", agent, area=area, note=args.note)
    print(f"{agent} claimed '{area}'")


def cmd_unclaim(args, cfg):
    agent = require_agent(args)
    require_init()
    area = norm_area(args.area)
    with locked():
        s = replay()
        c = s["claims"].get(area)
        if not c:
            raise Fail(f"'{area}' is not claimed")
        if c["agent"] not in family(s, agent) and lease_holder(s, cfg) != agent:
            raise Fail(f"only {c['agent']} (or its parent, or the lease holder) can release '{area}'")
        append("unclaim", agent, area=area)
    print(f"released '{area}'")


def cmd_prereg(args, cfg):
    agent = require_agent(args)
    require_init()
    text, raw = tidy_fields(cfg, {"hypothesis": args.hypothesis, "evidence": args.evidence, "change": args.change,
                                  "criteria": args.criteria, "risks": args.risks},
                            fix=f"fix it with `arpp amend {args.exp} --hypothesis \"...\"`")
    plan = {"area": norm_area(args.area), **text, "tags": parse_tags(args.tags), **({"raw": raw} if raw else {})}
    s = register_experiment(cfg, agent, args.exp, plan)
    print(f"pre-registered {args.exp} on {s['accepted']}. Now edit {rel_path(workspace(agent))}/ "
          f"and run `arpp eval {args.exp}`.")
    warn_about_prior_work(cfg, s, args.exp, plan)


def warn_about_prior_work(cfg, s, exp_id, plan):
    """Point out near-duplicate experiments, area names and tags right when a plan is written."""
    if plan["area"] not in known_areas(s):
        near = similar_areas(s, plan["area"])
        if near:
            print(f"⚠ new area '{plan['area']}' looks like existing {', '.join(near)}; reuse the existing name so "
                  "history stays together (pre-register again under it if so)")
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
        print(w)
    tags = known_tags(s)
    if not plan["tags"] and tags:
        related = Counter(t for h in hits[:8] for t in (h["doc"]["exp"].get("tags") or []))
        order = sorted(tags, key=lambda t: (-related[t], -tags[t]))[:12]
        print(f"⚠ no tags. Name the techniques so others can find this, reusing existing tags where they fit:\n"
              f"    arpp tag {exp_id} <tag,tag>      tags in use: {', '.join(order)}")
    elif not plan["tags"]:
        print(f"  tip: tag the techniques by name (`arpp tag {exp_id} simulated-annealing,2-opt`) so others find it")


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


def cmd_suggest(args, cfg):
    require_init()
    s = replay()
    pairs, rechecks = combine.suggestions(cfg, s, limit=args.limit)
    lines = combine.suggestion_lines(s, pairs, rechecks)
    print("\n".join(lines) if lines else "no combination candidates: they appear once two or more open "
                                         "experiments are promising (or mixed)")


AMENDABLE = ("area", "hypothesis", "evidence", "change", "criteria", "risks", "lesson")


def cmd_amend(args, cfg):
    """Rewrite text fields of an experiment, e.g. to make them readable and searchable. The old
    text stays in the ledger. Success criteria can only change before the first evaluation."""
    agent = require_agent(args)
    require_init()
    fields = {k: getattr(args, k) for k in AMENDABLE if getattr(args, k) is not None}
    if not fields:
        raise Fail("nothing to amend: pass e.g. --hypothesis \"...\" (fields: " + ", ".join(AMENDABLE) + ")")
    if "area" in fields:
        fields["area"] = norm_area(fields["area"])
    fields, raw = tidy_fields(cfg, fields)
    with locked():
        s = replay()
        e = s["experiments"].get(args.exp)
        if not e:
            raise Fail(f"no experiment {args.exp}")
        if not owns(s, agent, e) and lease_holder(s, cfg) != agent:
            raise Fail("only the author, its parent or the lease holder can amend an experiment")
        if "criteria" in fields and e["evals"]:
            raise Fail("success criteria are fixed once results exist (plan before results); "
                       "pre-register a new experiment instead")
        if "lesson" in fields and e["status"] != "rejected":
            raise Fail("only rejected experiments have a lesson to amend")
        c = s["claims"].get(fields.get("area", e["area"]))
        if "area" in fields and c and c["agent"] not in family(s, e["agent"]):
            raise Fail(f"area '{fields['area']}' is claimed by {c['agent']}")
        append("amend", agent, exp=args.exp, fields=fields, **({"raw": raw} if raw else {}))
    print(f"amended {args.exp}: {', '.join(fields)} (the previous text stays in the ledger)")


def cmd_tag(args, cfg):
    agent = require_agent(args)
    require_init()
    tags = parse_tags(args.tags)
    with locked():
        s = replay()
        e = s["experiments"].get(args.exp)
        if not e:
            raise Fail(f"no experiment {args.exp}")
        if not owns(s, agent, e) and lease_holder(s, cfg) != agent:
            raise Fail("only the author, its parent or the lease holder can tag an experiment")
        append("tag", agent, exp=args.exp, tags=tags)
    print(f"{args.exp}: tags {', '.join(sorted(set(e.get('tags') or []) | set(tags)))}")
    for w in new_tag_warnings(s, tags):
        print(w)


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
        text, raw = tidy_fields(cfg, {"reason": args.reason, "lesson": args.lesson},
                                fix=f"the lesson is what others will find; `arpp amend {args.exp} --lesson \"...\"`")
        append("reject", agent, exp=args.exp, **text, **({"raw": raw} if raw else {}))
    print(f"rejected {args.exp}: recorded so nobody repeats it blindly")


def cmd_post(args, cfg):
    agent = require_agent(args)
    require_init()
    text, raw = tidy_fields(cfg, {"text": args.text})
    with locked():
        append("msg", agent, to=args.to, **text, **({"raw": raw} if raw else {}))
    print("posted" + (f" to {args.to}" if args.to else " to everyone"))


def cmd_inbox(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        lines = inbox_lines(s, agent, args.all)
        append("read", agent, upto=iso())
    print("\n".join(lines) if lines else "(nothing new)")


def register(add):
    p = add("claim", cmd_claim, "claim a research area so nobody duplicates it")
    p.add_argument("area")
    p.add_argument("note", nargs="?", default="")
    p = add("unclaim", cmd_unclaim, "release an area")
    p.add_argument("area")
    p = add("prereg", cmd_prereg, "write the plan BEFORE seeing results")
    p.add_argument("exp", help="short unique id, e.g. alice-2opt")
    p.add_argument("--area", required=True, help="what part of the problem this targets")
    p.add_argument("--hypothesis", required=True, help="the mechanism you believe will help, and why")
    p.add_argument("--evidence", default="", help="observed failure that motivated it")
    p.add_argument("--change", default="", help="what you will change")
    p.add_argument("--criteria", required=True, help="what result counts as success / failure")
    p.add_argument("--risks", default="")
    p.add_argument("--tags", default="", help="comma-separated, e.g. 'construction,speed'")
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
    p = add("suggest", cmd_suggest, "complementary experiments worth combining, and stale ones to re-check")
    p.add_argument("--limit", type=int, default=10)
    p = add("amend", cmd_amend, "rewrite an experiment's text fields (history is kept)")
    p.add_argument("exp")
    for field in AMENDABLE:
        p.add_argument(f"--{field}")
    p = add("tag", cmd_tag, "add tags to an experiment (author, parent or lead)")
    p.add_argument("exp")
    p.add_argument("tags", help="comma-separated")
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
    p = add("post", cmd_post, "message everyone (or --to one agent)")
    p.add_argument("text")
    p.add_argument("--to")
    p = add("inbox", cmd_inbox, "unread messages, handoffs, reviews and decisions")
    p.add_argument("--all", action="store_true")

