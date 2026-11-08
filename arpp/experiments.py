"""Workflows on experiments shared by several commands: registering, combining, evaluating,
and the lead's automatic re-checks after an accept."""
import re
import shutil

from . import combine, history
from .evaluation import budget_check, compare, evaluate, notable_fixtures, score_table
from .ledger import append, locked
from .paths import AUTO_WORK, CANDIDATES, ROOT
from .permissions import require
from .state import CLOSED, COMBINABLE, family, last_eval, lease_holder, live_claims, replay
from .util import Fail, fmt, slug
from .workspace import fresh_workspace, unresolved_conflicts, rel_path, snapshot, tree_hash, version_dir, workspace


EXP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9+._-]{0,79}")


def check_exp_id(exp_id):
    if not EXP_ID.fullmatch(exp_id):
        raise Fail(f"experiment ids are letters, digits and + . _ - (no spaces), e.g. alice-2opt or "
                   f"alice-2opt+bob-start; got {exp_id!r}")


def register(cfg, agent, exp_id, plan, check_claim=True, extra_events=(), start_fresh=None, start_from=None):
    """Validate and append a pre-registration. Returns the state just before it.

    Registering an id again rewrites its plan, as long as it has no results yet. With
    `start_fresh` (the author's workspace), a new experiment starts from a clean copy of the
    accepted version, so leftovers from earlier experiments never leak into its measurement;
    `start_from` (an experiment id) applies that experiment's change on top, to build on it."""
    check_exp_id(exp_id)
    with locked():
        s = replay()
        require(s, cfg, agent, "prereg")
        old = s["experiments"].get(exp_id)
        if old and (old["agent"] != agent or old["evals"] or old.get("parents") or old["status"] in CLOSED):
            raise Fail(f"experiment {exp_id} exists" + (" and has results" if old["evals"] else "")
                       + "; pick a new id")
        c = live_claims(s, cfg).get(plan["area"])
        if check_claim and not plan.get("parents") and c and c["agent"] not in family(s, agent):
            raise Fail(f"area '{plan['area']}' is claimed by {c['agent']} (working on {c['exp']}); pick "
                       f"another area or coordinate first (arpp post --to {c['agent']})")
        plan = {**plan, "base": s["accepted"]}
        idea = s["ideas"].get(str(plan.get("idea"))) if plan.get("idea") else None
        if plan.get("idea") and (not idea or (idea["status"] != "open" and idea.get("exp") != exp_id)):
            raise Fail(f"idea #{plan['idea']} is not open" + (f" ({idea['status']}"
                       + (f" by {idea['exp']})" if idea.get("exp") else ")") if idea else ""))
        source = combine.check_parents(s, [start_from])[0][0] if start_from else None
        if source:
            plan["builds_on"] = source["id"]
        if start_fresh is not None and not old:
            reset_workspace(s, agent, start_fresh, source)
        for kind, data in extra_events:
            append(kind, agent, **data)
        append("prereg", agent, exp=exp_id, plan=plan)
        if idea and idea["status"] == "open" and idea["agent"] != agent:
            append("msg", agent, to=idea["agent"], text=f"took up your idea #{idea['n']} with {exp_id}")
    return s


def reset_workspace(s, agent, ws, source=None):
    """Replace the workspace with the accepted version (plus `source`'s change). Work that was
    never evaluated is kept aside."""
    me = s["agents"][agent]
    saved = {s["versions"][me["base"]]["hash"]} | {ev["hash"] for e in s["experiments"].values()
                                                  if e["agent"] == agent for ev in e["evals"]}
    unsaved = ws.exists() and tree_hash(ws) not in saved
    old = fresh_workspace(ws, s["accepted"])
    if old and not unsaved:
        shutil.rmtree(old)
    elif old:
        print(f"note: your workspace had changes that were never evaluated; they are kept at {rel_path(old)}/")
    if source:
        conflicts = combine.merge_parent(ws, source)
        print(f"merged {source['id']}'s change" + ("" if not conflicts else
              f" WITH CONFLICTS in {', '.join(conflicts)}: resolve the <<<<<<< markers"))
    append("rebase", agent, version=s["accepted"], from_version=me["base"], reset=True)


def create_combination(cfg, agent, exp_id, parent_ids, ws=None, auto=False, **plan_overrides):
    """Build a workspace with every parent's change applied and register the combination.
    Returns (state before, plan, patch results, warnings, backup of the previous workspace)."""
    s = replay()
    require(s, cfg, agent, "prereg")
    require(s, cfg, agent, "eval")
    parents, warnings = combine.check_parents(s, parent_ids)
    check_exp_id(exp_id)
    if exp_id in s["experiments"]:
        raise Fail(f"experiment {exp_id} exists; pick a new id")
    own = ws is None
    ws = ws or workspace(agent)
    plan = combine.combination_plan(cfg, s, parents, **plan_overrides)
    if not own:
        plan["workspace"] = str(rel_path(ws))
    old, results = combine.build_workspace(ws, s["accepted"], parents)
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
    with locked():
        s = replay()
        require(s, cfg, agent, "eval")
        e = s["experiments"].get(exp_id)
        if not e:
            raise Fail(f"no pre-registration for {exp_id}: run `arpp prereg` first (plan before results)")
        if e["agent"] != agent:
            raise Fail(f"{exp_id} belongs to {e['agent']}")
        if e["status"] in ("accepted", "rejected", "superseded"):
            raise Fail(f"{exp_id} is closed ({e['status']}); pre-register a new experiment")
        if len(e["evals"]) >= cfg["budget"]["evals_per_experiment"]:
            raise Fail(f"{exp_id} used its {cfg['budget']['evals_per_experiment']} revisions. Reject it or "
                       "pre-register a NEW hypothesis; repeated tweaking under one plan is a parameter sweep.")
        ws = ROOT / e["workspace"] if e.get("workspace") else workspace(agent)
        if not ws.exists():
            raise Fail(f"no workspace for {agent}: the human adds agents with `arpp launch` or `arpp join`")
        conflicts = unresolved_conflicts(ws)
        if conflicts:
            raise Fail(f"{', '.join(conflicts)} still hold merge conflict markers (<<<<<<< / >>>>>>>); "
                       "resolve them first")
        budget_check(s, cfg, agent)
        me = s["agents"][agent]
        base_v = e["base"] if e.get("workspace") else me["base"]
        rev = 1 + sum(1 for x in s["evals"] if x["exp"] == exp_id and not x["holdout"])
        snap = CANDIDATES / f"{exp_id}-r{rev}"
        CANDIDATES.mkdir(parents=True, exist_ok=True)
        h = snapshot(ws, snap)
        commit = history.record_candidate(snap.name, snap, base_v, f"{exp_id} r{rev}: {e.get('hypothesis', '')}", agent)
        append("eval_start", agent, exp=exp_id, rev=rev, commit=commit)
    parents = [s["experiments"][p] for p in e.get("parents") or []]
    print(f"{exp_id} r{rev}: candidate {h} vs {base_v}" + (f" and parents {', '.join(p['id'] for p in parents)}"
                                                           if parents else "")
          + f" on {len(fx)} fixtures x {len(seeds)} seeds ...")
    base = evaluate(cfg, version_dir(base_v), fx, seeds)
    cand = evaluate(cfg, snap, fx, seeds)
    verdict, imp, worst = compare(cfg, cand, base)
    extra, lines = {}, []
    if parents:
        pres = {p["id"]: evaluate(cfg, ROOT / last_eval(p)["candidate"], fx, seeds) for p in parents}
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
