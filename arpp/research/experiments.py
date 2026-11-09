"""Workflows on experiments shared by several commands: registering, combining, evaluating,
and the lead's automatic re-checks after an accept."""
from ..core.ledger import append, locked
from ..core.paths import AUTO_WORK
from ..core.permissions import require
from ..core.state import last_eval, lease_holder, replay
from ..core.util import Fail, fmt, slug
from ..core.work import build_workspace, check_exp_id, check_parents, register, start_check
from ..core.workspace import candidate_dir, rel_path, version_dir, workspace
from . import combine
from .combine import COMBINABLE
from .evaluation import compare, evaluate, notable_fixtures, score_table


def create_combination(cfg, agent, exp_id, parent_ids, ws=None, auto=False, **plan_overrides):
    """Build a workspace with every parent's change applied and register the combination.
    Returns (state before, plan, patch results, warnings, backup of the previous workspace)."""
    s = replay()
    require(s, cfg, agent, "prereg")
    require(s, cfg, agent, "eval")
    parents, warnings = check_parents(s, parent_ids)
    check_exp_id(exp_id)
    if exp_id in s["experiments"]:
        raise Fail(f"experiment {exp_id} exists; pick a new id")
    own = ws is None
    ws = ws or workspace(agent)
    plan = combine.combination_plan(cfg, s, parents, **plan_overrides)
    if not own:
        plan["workspace"] = str(rel_path(ws))
    old, results = build_workspace(ws, s["accepted"], parents)
    rebase = [("rebase", {"version": s["accepted"], "from_version": s["agents"][agent]["base"],
                          "clean": not any(r[1] for r in results)})] if own else []
    register(cfg, agent, exp_id, plan, check_claim=not auto, extra_events=rebase)
    return s, plan, results, warnings, old


def evaluate_experiment(cfg, agent, exp_id, full=False):
    """Snapshot the experiment's workspace, score it (and its parents, for a combination),
    record the verdict and print the result. Returns the eval_done event.

    Only the fixtures that changed most are printed unless `full`: agents pay for every line
    again on each later turn, and `arpp show` has the whole table."""
    fx, seeds = cfg["fixtures"]["dev"], cfg["fixtures"]["seeds"]
    s, e, snap, h, rev, base_v = start_check(cfg, agent, exp_id, revise="pre-register a NEW hypothesis; "
                                             "repeated tweaking under one plan is a parameter sweep")
    parents = [s["experiments"][p] for p in e.get("parents") or []]
    print(f"{exp_id} r{rev}: candidate {h} vs {base_v}" + (f" and parents {', '.join(p['id'] for p in parents)}"
                                                           if parents else "")
          + f" on {len(fx)} fixtures x {len(seeds)} seeds ...")
    base = evaluate(cfg, version_dir(base_v), fx, seeds)
    cand = evaluate(cfg, snap, fx, seeds)
    verdict, imp, worst = compare(cfg, cand, base)
    extra, lines = {}, []
    if parents:
        pres = {p["id"]: evaluate(cfg, candidate_dir(last_eval(p)["candidate"]), fx, seeds) for p in parents}
        pres = {k: v for k, v in pres.items() if v["mean"] is not None}
        if pres and cand["mean"] is not None:
            best_id, best_mean, gain = combine.synergy(cfg, cand, pres)
            extra = {"parent_means": {k: v["mean"] for k, v in pres.items()}, "synergy": gain, "best_parent": best_id}
            lines.append(f"vs best parent ({best_id}): {fmt(gain, True)}")
            fixture, pid, loss = combine.parent_fixture_regression(cfg, cand, pres) or (None, None, 0.0)
            if fixture:
                extra["worst_vs_parents"] = {"fixture": fixture, "parent": pid, "change": loss}
                lines.append(f"worst fixture vs parents: {fixture} {fmt(loss, True)} vs {pid}")
            if verdict == "promising" and gain < cfg["metric"]["min_improvement"]:
                verdict = "no-synergy"
                extra["lesson"] = combine.no_synergy_lesson(list(pres), best_id, cand["mean"], best_mean, gain)
            elif verdict == "promising" and -loss > cfg["metric"]["parent_fixture_regression"]:
                verdict = "mixed"
                lines.append(f"mixed: on {fixture} the combination loses {-loss:.2%} against {pid} alone "
                             f"(allowed: {cfg['metric']['parent_fixture_regression']:.1%}); the ideas interfere there")
        columns = [(base_v, base)] + [(pid, r) for pid, r in pres.items()] + [("combined", cand)]
    else:
        columns = [(base_v, base), ("candidate", cand)]
    with locked():
        done = append("eval_done", agent, exp=exp_id, rev=rev, candidate=str(rel_path(snap)), hash=h,
                      base=base_v, verdict=verdict, improvement=imp, worst_fixture=worst,
                      **{"class": "good" if verdict == "promising" else "bad"},
                      scores=cand["scores"], base_scores=base["scores"], errors=cand["errors"], **extra)
    rows = len(fx) if full else cfg["context"]["eval_rows"]
    shown = fx if len(fx) <= rows else notable_fixtures(cfg, fx, cand, base, rows)
    print(score_table(shown, columns))
    if len(shown) < len(fx):
        hidden = len(fx) - len(shown)
        print(f"  ({hidden} fixture{'s' * (hidden != 1)} with smaller changes not shown: `arpp show {exp_id}`)")
    if cand["errors"]:
        more = f"\n  ... {len(cand['errors']) - 5} more: `arpp show {exp_id}`" if len(cand["errors"]) > 5 else ""
        print("ERRORS:\n  " + "\n  ".join(e[:300] for e in cand["errors"][:5]) + more)
    print(f"verdict: {verdict}  (mean {fmt(imp, True)} vs {base_v}, worst fixture {fmt(worst, True)})")
    for line in lines:
        print(line)
    print_next_step(cfg, agent, exp_id, verdict, base_v, extra)
    return done


def print_next_step(cfg, agent, exp_id, verdict, base_v, extra):
    s = replay()
    if verdict == "promising":
        to = s["agents"][agent]["parent"] or lease_holder(s, cfg) or "<lease holder>"
        if to == agent:
            print(f"next: get a review if needed, then `arpp accept {exp_id}` (runs holdout)")
        else:
            print(f"next: `arpp handoff {exp_id} --to {to} \"<what changed and why>\"`")
    elif verdict == "no-synergy":
        print(f"lesson recorded: {extra['lesson']}\n"
              f"next: reject it (`arpp reject {exp_id} \"no synergy\" --lesson \"...\"`) and hand off the best parent")
    if base_v != s["accepted"]:
        print(f"note: this was measured against {base_v} but {s['accepted']} is accepted now; before handing it "
              f"off, re-check it on top: `arpp combine {exp_id}-on-{s['accepted']} {exp_id}`")


def auto_recheck(cfg, lead, accepted_exp, new_version, previous):
    """After an accept, re-evaluate the best open results that were measured on the previous
    version on top of the new one ([workflow] auto_combine). Tells each author what happened."""
    if not cfg["workflow"]["auto_combine"]:
        return
    s = replay()
    skip = {accepted_exp, *(s["experiments"][accepted_exp].get("parents") or [])}
    stale = [e for e in s["experiments"].values() if e["status"] in COMBINABLE and e["id"] not in skip
             and last_eval(e) and last_eval(e)["base"] == previous]
    stale.sort(key=lambda e: -(last_eval(e)["improvement"] or 0))
    for e in stale[: cfg["workflow"]["auto_combine_max"]]:
        new_id = f"{e['id']}-on-{new_version}"
        print(f"\nauto re-check: does {e['id']} still help on top of {new_version}?")
        try:
            _, _, results, _, _ = create_combination(
                cfg, lead, new_id, [e["id"]], ws=AUTO_WORK / slug(new_id), auto=True,
                hypothesis=f"{e['id']} still helps on top of {new_version}, which now includes {accepted_exp}")
            if any(conflicts for _, conflicts in results):
                note = (f"{e['id']} conflicts with {new_version}; to keep it, re-implement it in a new experiment "
                        f"(a new prereg starts from {new_version})")
                print(note)
            else:
                done = evaluate_experiment(cfg, lead, new_id)
                note = (f"auto re-check {new_id}: {e['id']} on top of {new_version} is {done['verdict']} "
                        f"({fmt(done['improvement'], True)} vs {new_version})")
        except Fail as err:
            note = f"auto re-check of {e['id']} skipped: {err}"
            print(note)
        with locked():
            append("msg", lead, to=e["agent"], text=note)
