"""What accepting means for research: the holdout check, and closing experiments the new
version makes redundant by score."""
from ..core.ledger import append, locked
from ..core.state import CLOSED, last_eval, replay
from ..core.profile import Reject
from ..core.util import fmt
from ..core.work import budget_check
from ..core.workspace import candidate_dir, merge_change, version_dir
from .evaluation import compare, evaluate, rel, score_table


def holdout_check(cfg, exp_id, cand_dir, base_v):
    """Score the candidate on the holdout fixtures. Returns (summary or None, per-fixture scores)."""
    holdout, seeds = cfg["fixtures"]["holdout"], cfg["fixtures"]["seeds"]
    if not holdout:
        return None, {}
    print(f"holdout: {exp_id} vs {base_v} on {len(holdout)} fixtures ...")
    hb = evaluate(cfg, version_dir(base_v), holdout, seeds)
    hc = evaluate(cfg, cand_dir, holdout, seeds)
    print(score_table(holdout, [(base_v, hb), ("candidate", hc)]))
    _, imp, worst = compare(cfg, hc, hb)
    return ({"improvement": imp, "worst_fixture": worst, "errors": hc["errors"]},
            {"holdout_scores": hc["scores"], "holdout_base_scores": hb["scores"]})


def covered(cfg, s, version, new_scores, skip):
    """Open experiments the new version makes redundant by score: they improved at least one
    fixture, and the new version is at least as good on every fixture they improved. This
    catches rival implementations of the same thing, which share no code.

    Two different improvements to the same fixture often stack, so a covered experiment is
    only closed when its change also conflicts with the new version (it rewrote the same
    code: a rival). One that merges cleanly may still add to it; its author is told instead.
    Returns ({id: fixtures} to close, {id: fixtures} to tell)."""
    rivals, may_stack = {}, {}
    for e in s["experiments"].values():
        last = last_eval(e)
        if e["id"] == skip or e["status"] in CLOSED or not last or last["verdict"] == "invalid":
            continue
        base, scores = last.get("base_scores") or {}, last.get("scores") or {}
        improved = [f for f in scores if f in base and rel(cfg, scores[f], base[f]) > 0]
        if improved and all(f in new_scores and rel(cfg, new_scores[f], scores[f]) >= 0 for f in improved):
            _, conflicts = merge_change(version_dir(version), version_dir(last["base"]), candidate_dir(last["candidate"]),
                                        e["id"], dry_run=True)
            (rivals if conflicts else may_stack)[e["id"]] = improved
    return rivals, may_stack


def accept_check(cfg, agent, e, base_v):
    """Score the candidate on the holdout fixtures nobody iterated on. Returns the data to
    record with the accept, or raises a reject: (reason, lesson)."""
    with locked():
        budget_check(replay(), cfg, agent)
        append("eval_start", agent, exp=e["id"], holdout=True)
    last = last_eval(e)
    hold, hold_scores = holdout_check(cfg, e["id"], candidate_dir(last["candidate"]), base_v)
    if hold and (hold["errors"] or hold["improvement"] < -cfg["metric"]["holdout_tolerance"]):
        reason = "holdout errors" if hold["errors"] else f"holdout regressed {fmt(hold['improvement'], True)}"
        raise Reject(reason, "dev gain did not generalise to the holdout fixtures", {"holdout": hold})
    return {"dev_improvement": last["improvement"], "holdout": hold, **hold_scores}


def redundant(cfg, s, e, version):
    rivals, may_stack = covered(cfg, s, version, last_eval(e)["scores"], e["id"])
    return rivals, may_stack
