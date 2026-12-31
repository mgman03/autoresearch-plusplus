"""Scoring candidates: running the evaluator, verdicts, the evaluation budget."""
import fcntl
import hashlib
import json
import os
import shlex
import subprocess

from ..core.paths import RESULTS, ROOT
from ..core.util import fmt
from ..core.workspace import tree_hash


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


def result_file(cfg, snap, fixtures, seeds):
    key = f"{tree_hash(snap)}-{evaluator_fingerprint(cfg)}-" + hashlib.sha256(
        json.dumps([fixtures, seeds]).encode()).hexdigest()[:12]
    return RESULTS / f"{key}.json"


def stored(cfg, snap, fixtures, seeds):
    """The recorded result, or None. Never runs the evaluator, so it is safe under the ledger lock."""
    cache = result_file(cfg, snap, fixtures, seeds)
    return json.loads(cache.read_text()) if cache.exists() else None


def evaluate(cfg, snap, fixtures, seeds):
    """Score snapshot `snap` on fixtures, averaged over seeds. Cached by content hash. Can take
    minutes: don't call it with the ledger locked (use `stored` there). Agents that need the same
    score at the same time wait for one run instead of each starting their own."""
    cache = result_file(cfg, snap, fixtures, seeds)
    if cache.exists():
        return json.loads(cache.read_text())
    RESULTS.mkdir(parents=True, exist_ok=True)
    with open(cache.with_suffix(".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if cache.exists():                 # someone else scored it while we waited
            return json.loads(cache.read_text())
        return run_seeds(cfg, snap, fixtures, seeds, cache)


def run_seeds(cfg, snap, fixtures, seeds, cache):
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
    if not errors:  # never cache a broken run
        tmp = cache.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, indent=1))
        tmp.replace(cache)                 # `stored` reads without the lock: never show it half a file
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
