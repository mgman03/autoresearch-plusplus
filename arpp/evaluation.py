"""Scoring candidates: running the evaluator, verdicts, the evaluation budget."""
import datetime as dt
import hashlib
import json
import os
import shlex
import subprocess

from .paths import RESULTS, ROOT
from .state import family, lease_holder
from .util import Fail, fmt, now, parse_iso
from .workspace import tree_hash


def rel(cfg, c, b):
    """Relative change from b to c, signed so that positive is always better."""
    sign = 1 if cfg["metric"]["direction"] == "maximize" else -1
    return sign * (c - b) / abs(b) if b else sign * (c - b)


def evaluator_fingerprint(cfg):
    parts = [cfg["goal"]["evaluate"]]
    for tok in shlex.split(cfg["goal"]["evaluate"]):
        p = ROOT / tok
        if p.is_file():
            parts.append(hashlib.sha256(p.read_bytes()).hexdigest())
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:12]


def evaluate(cfg, snap, fixtures, seeds):
    """Score snapshot `snap` on fixtures, averaged over seeds. Cached by content hash."""
    key = f"{tree_hash(snap)}-{evaluator_fingerprint(cfg)}-" + hashlib.sha256(
        json.dumps([fixtures, seeds]).encode()).hexdigest()[:12]
    cache = RESULTS / f"{key}.json"
    if cache.exists():
        return json.loads(cache.read_text())
    runs, errors = [], []
    for seed in seeds:
        out, err = run_evaluator(cfg, snap, fixtures, seed)
        if err:
            errors.append(err)
            continue
        runs.append({"seed": seed, "out": out})
        errors += [f"seed {seed}: {e}" for e in out.get("errors", [])]
        missing = [f for f in fixtures if f not in out.get("scores", {})]
        if missing:
            errors.append(f"seed {seed}: no score for {', '.join(missing)}")
    scores = {}
    for f in fixtures:
        vals = [r["out"]["scores"][f] for r in runs if f in r["out"].get("scores", {})]
        if vals:
            scores[f] = sum(vals) / len(vals)
    result = {"scores": scores, "errors": errors, "seeds": seeds, "fixtures": fixtures,
              "mean": sum(scores.values()) / len(scores) if scores else None, "runs": runs}
    RESULTS.mkdir(parents=True, exist_ok=True)
    if not errors:  # never cache a broken run
        cache.write_text(json.dumps(result, indent=1))
    return result


def run_evaluator(cfg, snap, fixtures, seed):
    """One evaluator run. Returns (parsed output, None) or (None, error message)."""
    cmd = shlex.split(cfg["goal"]["evaluate"]) + [
        "--candidate", str(snap), "--fixtures", ",".join(fixtures), "--seed", str(seed)]
    try:
        p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=cfg["goal"]["timeout_s"],
                           env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    except subprocess.TimeoutExpired:
        return None, f"seed {seed}: evaluator timed out after {cfg['goal']['timeout_s']}s"
    lines = [l for l in p.stdout.splitlines() if l.strip()]
    try:
        return json.loads(lines[-1]), None
    except (IndexError, json.JSONDecodeError):
        return None, f"seed {seed}: exit {p.returncode}, no JSON result; stderr tail: {p.stderr[-400:]}"


def compare(cfg, cand, base):
    """Return (verdict, improvement, worst_regression). Positive numbers are better."""
    m = cfg["metric"]
    if cand["errors"] or cand["mean"] is None:
        return "invalid", None, None
    improvement = rel(cfg, cand["mean"], base["mean"])
    per = {f: rel(cfg, cand["scores"][f], base["scores"][f]) for f in cand["scores"] if f in base["scores"]}
    worst = min(per.values()) if per else 0.0
    if improvement >= m["min_improvement"]:
        verdict = "promising" if -worst <= m["max_fixture_regression"] else "mixed"
    elif improvement <= -m["min_improvement"]:
        verdict = "worse"
    else:
        verdict = "no-effect"
    return verdict, improvement, worst


def budget_check(s, cfg, agent):
    """Refuse an evaluation that would exceed the hourly, role or sub-agent budget."""
    b = cfg["budget"]
    hour_ago = now() - dt.timedelta(hours=1)
    recent = [e for e in s["evals"] if parse_iso(e["ts"]) > hour_ago]
    limit = b["evals_per_hour"] - (0 if lease_holder(s, cfg) == agent else b["reserve"])
    if len(recent) >= limit:
        raise Fail(f"evaluation budget spent: {len(recent)} evals in the last hour (limit {limit} for you). "
                   "Spend the wait reading results, analysing failures or improving tools.")
    me = s["agents"][agent]
    root = me["parent"] or agent
    role_cap = cfg["roles"][s["agents"][root]["role"]].get("evals_per_hour", 0)
    if role_cap and sum(1 for e in recent if e["agent"] in family(s, root)) >= role_cap:
        raise Fail(f"{root} and its sub-agents used their {role_cap} evals this hour (role budget)")
    own_cap = me.get("evals_per_hour", 0)
    if own_cap and sum(1 for e in recent if e["agent"] == agent) >= own_cap:
        raise Fail(f"{agent} used its {own_cap} evals this hour (cap set by {me['parent']})")


def notable_fixtures(cfg, fixtures, cand, base, n):
    """The n fixtures that changed most against the base (missing scores first), in their usual order."""
    def change(f):
        c, b = cand["scores"].get(f), base["scores"].get(f)
        return float("inf") if c is None or b is None else abs(rel(cfg, c, b))
    keep = set(sorted(fixtures, key=change, reverse=True)[:n])
    return [f for f in fixtures if f in keep]


def score_table(fixtures, columns):
    """Fixture-by-column table; `columns` is a list of (label, evaluate() result)."""
    width = max(14, *(len(label) + 2 for label, _ in columns))
    rows = [f"  {'fixture':<24}" + "".join(f"{label[:width - 2]:>{width}}" for label, _ in columns)]
    for f in fixtures:
        rows.append(f"  {f:<24}" + "".join(f"{fmt(r['scores'].get(f)):>{width}}" for _, r in columns))
    rows.append(f"  {'MEAN':<24}" + "".join(f"{fmt(r['mean']):>{width}}" for _, r in columns))
    return "\n".join(rows)
