#!/usr/bin/env python3
"""autoresearch++ coordinator: many research agents, one goal, one ledger.

Everything shared lives in .arpp/. The ledger (.arpp/ledger.jsonl) is append-only
and is the single source of truth; state is rebuilt by replaying it. Versions and
candidates are immutable snapshots. CHECKPOINT.md is generated, never hand-edited.

Run `python3 arpp.py -h` for commands. Identify yourself with ARPP_AGENT=<name>
or --as <name>.
"""
import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(os.environ.get("ARPP_ROOT", Path(__file__).resolve().parent))
CONFIG = ROOT / "research.toml"
STATE = ROOT / ".arpp"
LEDGER = STATE / "ledger.jsonl"
LOCK = STATE / "lock"
VERSIONS = STATE / "versions"
CANDIDATES = STATE / "candidates"
RESULTS = STATE / "results"
WORK = ROOT / "work"
CHECKPOINT = ROOT / "CHECKPOINT.md"
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")

DEFAULTS = {
    "goal": {"statement": "", "target": "target", "evaluate": "python3 evaluate.py", "timeout_s": 900},
    "metric": {"name": "score", "direction": "maximize", "min_improvement": 0.005,
               "max_fixture_regression": 0.02, "holdout_tolerance": 0.0},
    "fixtures": {"dev": [], "holdout": [], "seeds": [0]},
    "budget": {"evals_per_hour": 60, "reserve": 10, "evals_per_experiment": 3},
    "workflow": {"rotate_after_failures": 3, "rotate_after_minutes": 60, "lease_ttl_minutes": 120},
}


class Fail(Exception):
    pass


# ---------------------------------------------------------------- basics

def load_config():
    if not CONFIG.exists():
        raise Fail(f"missing {CONFIG}")
    raw = tomllib.loads(CONFIG.read_text())
    cfg = {k: {**v, **raw.get(k, {})} for k, v in DEFAULTS.items()}
    if cfg["metric"]["direction"] not in ("minimize", "maximize"):
        raise Fail("metric.direction must be 'minimize' or 'maximize'")
    if not cfg["fixtures"]["dev"]:
        raise Fail("fixtures.dev must list at least one fixture")
    return cfg


def now():
    return dt.datetime.now(dt.timezone.utc)


def iso(t=None):
    return (t or now()).isoformat(timespec="seconds")


def parse_iso(s):
    return dt.datetime.fromisoformat(s)


@contextlib.contextmanager
def locked():
    STATE.mkdir(exist_ok=True)
    with open(LOCK, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def events():
    if not LEDGER.exists():
        return []
    return [json.loads(line) for line in LEDGER.read_text().splitlines() if line.strip()]


def append(kind, agent, **data):
    """Append one event. Callers that validate against state must hold locked()."""
    ev = {"ts": iso(), "kind": kind, "agent": agent, **data}
    with open(LEDGER, "a") as f:
        f.write(json.dumps(ev, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())
    return ev


def tree_hash(path):
    h = hashlib.sha256()
    for p in sorted(Path(path).rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc" and p.name != ".DS_Store":
            h.update(str(p.relative_to(path)).encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()[:16]


def snapshot(src, dest):
    """Copy src to dest and make it read-only. Returns the content hash."""
    if dest.exists():
        raise Fail(f"snapshot {dest} already exists")
    shutil.copytree(src, dest, ignore=IGNORE)
    for p in dest.rglob("*"):
        if p.is_file():
            p.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    return tree_hash(dest)


def writable_copy(src, dest):
    shutil.copytree(src, dest, ignore=IGNORE)
    for p in dest.rglob("*"):
        p.chmod(p.stat().st_mode | stat.S_IWUSR)


# ---------------------------------------------------------------- state

def replay(evs=None):
    s = {"versions": {}, "accepted": None, "lease": None, "agents": {}, "claims": {},
         "experiments": {}, "messages": [], "cursors": {}, "evals": [], "decisions": []}
    for ev in events() if evs is None else evs:
        k, a = ev["kind"], ev["agent"]
        if k == "init":
            s["versions"][ev["version"]] = {"id": ev["version"], "hash": ev["hash"], "exp": None, "ts": ev["ts"]}
            s["accepted"] = ev["version"]
            if a:
                s["lease"] = {"holder": a, "renewed": ev["ts"]}
        elif k in ("join", "rebase"):
            s["agents"][a] = {"base": ev["version"], "since": s["agents"].get(a, {}).get("since", ev["ts"])}
        elif k == "claim":
            s["claims"][ev["area"]] = {"agent": a, "note": ev.get("note", ""), "since": ev["ts"]}
        elif k == "unclaim":
            s["claims"].pop(ev["area"], None)
        elif k == "prereg":
            s["experiments"][ev["exp"]] = {**ev["plan"], "id": ev["exp"], "agent": a, "ts": ev["ts"],
                                          "status": "registered", "evals": []}
        elif k == "eval_start":
            s["evals"].append({"ts": ev["ts"], "agent": a, "exp": ev.get("exp"), "holdout": ev.get("holdout", False)})
        elif k == "eval_done":
            e = s["experiments"][ev["exp"]]
            e["evals"].append(ev)
            e["status"] = ev["verdict"]
        elif k == "handoff":
            s["experiments"][ev["exp"]]["status"] = "handed-off"
            s["messages"].append(ev)
        elif k == "msg":
            s["messages"].append(ev)
        elif k == "read":
            s["cursors"][a] = ev["upto"]
        elif k == "accept":
            s["versions"][ev["version"]] = {"id": ev["version"], "hash": ev["hash"], "exp": ev["exp"], "ts": ev["ts"]}
            s["accepted"] = ev["version"]
            s["experiments"][ev["exp"]]["status"] = "accepted"
            s["decisions"].append(ev)
        elif k == "reject":
            s["experiments"][ev["exp"]]["status"] = "rejected"
            s["experiments"][ev["exp"]]["reason"] = ev["reason"]
            s["decisions"].append(ev)
        elif k == "rollback":
            s["accepted"] = ev["version"]
            s["decisions"].append(ev)
        elif k == "lease":
            s["lease"] = {"holder": ev["holder"], "renewed": ev["ts"]} if ev["holder"] else None
    return s


def lease_holder(s, cfg):
    l = s["lease"]
    if not l:
        return None
    if now() - parse_iso(l["renewed"]) > dt.timedelta(minutes=cfg["workflow"]["lease_ttl_minutes"]):
        return None
    return l["holder"]


def require_agent(args):
    name = args.agent or os.environ.get("ARPP_AGENT")
    if not name:
        raise Fail("who are you? set ARPP_AGENT=<name> or pass --as <name>")
    if not name.replace("-", "").replace("_", "").isalnum():
        raise Fail("agent names may contain letters, digits, '-' and '_' only")
    return name


def require_init():
    if not LEDGER.exists():
        raise Fail("not initialised: run `python3 arpp.py init --as <lead>` first")


def require_lease(s, cfg, agent):
    holder = lease_holder(s, cfg)
    if holder != agent:
        raise Fail(f"this needs the lease; holder is {holder or 'nobody'} (see `arpp lease`)")


def version_dir(v):
    return VERSIONS / v


# ---------------------------------------------------------------- evaluation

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
        cmd = shlex.split(cfg["goal"]["evaluate"]) + [
            "--candidate", str(snap), "--fixtures", ",".join(fixtures), "--seed", str(seed)]
        try:
            p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=cfg["goal"]["timeout_s"],
                               env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        except subprocess.TimeoutExpired:
            errors.append(f"seed {seed}: evaluator timed out after {cfg['goal']['timeout_s']}s")
            continue
        lines = [l for l in p.stdout.splitlines() if l.strip()]
        try:
            out = json.loads(lines[-1])
        except (IndexError, json.JSONDecodeError):
            errors.append(f"seed {seed}: exit {p.returncode}, no JSON result; stderr tail: {p.stderr[-400:]}")
            continue
        runs.append({"seed": seed, "out": out, "stderr_tail": p.stderr[-2000:]})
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


def compare(cfg, cand, base):
    """Return (verdict, improvement, worst_regression). Positive numbers are better."""
    m = cfg["metric"]
    sign = 1 if m["direction"] == "maximize" else -1
    if cand["errors"] or cand["mean"] is None:
        return "invalid", None, None

    def rel(c, b):
        return sign * (c - b) / abs(b) if b else sign * (c - b)

    improvement = rel(cand["mean"], base["mean"])
    per = {f: rel(cand["scores"][f], base["scores"][f]) for f in cand["scores"] if f in base["scores"]}
    worst = min(per.values()) if per else 0.0
    if improvement >= m["min_improvement"]:
        verdict = "promising" if -worst <= m["max_fixture_regression"] else "mixed"
    elif improvement <= -m["min_improvement"]:
        verdict = "worse"
    else:
        verdict = "no-effect"
    return verdict, improvement, worst


def budget_check(s, cfg, agent):
    b = cfg["budget"]
    hour_ago = now() - dt.timedelta(hours=1)
    used = sum(1 for e in s["evals"] if parse_iso(e["ts"]) > hour_ago)
    limit = b["evals_per_hour"] - (0 if lease_holder(s, cfg) == agent else b["reserve"])
    if used >= limit:
        raise Fail(f"evaluation budget spent: {used} evals in the last hour (limit {limit} for you). "
                   "Spend the wait reading results, analysing failures or improving tools.")
    return used


def fmt(x, pct=False):
    if x is None:
        return "-"
    return f"{x:+.2%}" if pct else f"{x:.6g}"


def score_table(fixtures, base, cand):
    rows = [f"  {'fixture':<24}{'accepted':>14}{'candidate':>14}"]
    for f in fixtures:
        rows.append(f"  {f:<24}{fmt(base['scores'].get(f)):>14}{fmt(cand['scores'].get(f)):>14}")
    rows.append(f"  {'MEAN':<24}{fmt(base['mean']):>14}{fmt(cand['mean']):>14}")
    return "\n".join(rows)


# ---------------------------------------------------------------- commands

def cmd_init(args, cfg):
    agent = require_agent(args)
    target = ROOT / cfg["goal"]["target"]
    if not target.is_dir():
        raise Fail(f"target directory {target} not found")
    with locked():
        if LEDGER.exists():
            raise Fail("already initialised (delete .arpp/ and work/ to start over)")
        VERSIONS.mkdir(parents=True)
        h = snapshot(target, version_dir("v0"))
        append("init", agent, version="v0", hash=h, goal=cfg["goal"]["statement"].strip())
    print(f"initialised: v0 = {cfg['goal']['target']}/ ({h}); {agent} holds the lease")
    print("scoring baseline on dev fixtures ...")
    base = evaluate(cfg, version_dir("v0"), cfg["fixtures"]["dev"], cfg["fixtures"]["seeds"])
    if base["errors"]:
        print("BASELINE ERRORS (fix the evaluator before starting agents):\n  " + "\n  ".join(base["errors"]))
    else:
        print(score_table(cfg["fixtures"]["dev"], base, base))
    write_checkpoint(cfg)


def cmd_join(args, cfg):
    agent = require_agent(args)
    require_init()
    ws = WORK / agent
    with locked():
        s = replay()
        if ws.exists() and not args.reset:
            raise Fail(f"{ws} exists; use --reset to replace it with the accepted version (old copy is backed up)")
        if ws.exists():
            shutil.move(ws, WORK / f".{agent}.bak-{now():%Y%m%dT%H%M%S}")
        WORK.mkdir(exist_ok=True)
        writable_copy(version_dir(s["accepted"]), ws)
        append("join", agent, version=s["accepted"])
    print(f"{agent}: workspace {ws.relative_to(ROOT)}/ = {s['accepted']}. Edit files there only.")


def cmd_rebase(args, cfg):
    """Re-apply your workspace changes on top of the current accepted version."""
    agent = require_agent(args)
    require_init()
    ws = WORK / agent
    with locked():
        s = replay()
        me = s["agents"].get(agent) or {}
        if not me or not ws.exists():
            raise Fail("join first")
        if me["base"] == s["accepted"]:
            print(f"already based on {s['accepted']}")
            return
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(version_dir(me["base"]), Path(tmp) / "a", ignore=IGNORE)
            shutil.copytree(ws, Path(tmp) / "b", ignore=IGNORE)
            d = subprocess.run(["/usr/bin/env", "diff", "-ruN", "a", "b"], cwd=tmp, capture_output=True, text=True)
            patch = d.stdout
        backup = WORK / f".{agent}.bak-{now():%Y%m%dT%H%M%S}"
        shutil.move(ws, backup)
        writable_copy(version_dir(s["accepted"]), ws)
        ok = True
        if patch:
            p = subprocess.run(["patch", "-p1", "-E", "--forward", "-d", str(ws)], input=patch,
                               capture_output=True, text=True)
            ok = p.returncode == 0
            print(p.stdout.strip())
        append("rebase", agent, version=s["accepted"], from_version=me["base"], clean=ok)
    print(f"rebased {me['base']} -> {s['accepted']}; previous workspace kept at {backup.relative_to(ROOT)}/")
    if not ok:
        print("CONFLICTS: resolve the *.rej files in your workspace before evaluating.")


def cmd_claim(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        c = s["claims"].get(args.area)
        if c and c["agent"] != agent:
            raise Fail(f"'{args.area}' is claimed by {c['agent']} since {c['since']}: {c['note']}")
        append("claim", agent, area=args.area, note=args.note)
    print(f"{agent} claimed '{args.area}'")


def cmd_unclaim(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        c = s["claims"].get(args.area)
        if not c:
            raise Fail(f"'{args.area}' is not claimed")
        if c["agent"] != agent and lease_holder(s, cfg) != agent:
            raise Fail(f"only {c['agent']} or the lease holder can release '{args.area}'")
        append("unclaim", agent, area=args.area)
    print(f"released '{args.area}'")


def cmd_prereg(args, cfg):
    agent = require_agent(args)
    require_init()
    plan = {"area": args.area, "hypothesis": args.hypothesis, "evidence": args.evidence,
            "change": args.change, "criteria": args.criteria, "risks": args.risks}
    with locked():
        s = replay()
        if args.exp in s["experiments"]:
            raise Fail(f"experiment {args.exp} exists; pick a new id")
        c = s["claims"].get(args.area)
        if c and c["agent"] != agent:
            raise Fail(f"area '{args.area}' is claimed by {c['agent']}; coordinate first (arpp post --to {c['agent']})")
        plan["base"] = s["accepted"]
        append("prereg", agent, exp=args.exp, plan=plan)
    print(f"pre-registered {args.exp} on {plan['base']}. Now edit work/{agent}/ and run `arpp eval {args.exp}`.")


def cmd_eval(args, cfg):
    agent = require_agent(args)
    require_init()
    ws = WORK / agent
    fx, seeds = cfg["fixtures"]["dev"], cfg["fixtures"]["seeds"]
    with locked():
        s = replay()
        e = s["experiments"].get(args.exp)
        if not e:
            raise Fail(f"no pre-registration for {args.exp}: run `arpp prereg` first (plan before results)")
        if e["agent"] != agent:
            raise Fail(f"{args.exp} belongs to {e['agent']}")
        if e["status"] in ("accepted", "rejected"):
            raise Fail(f"{args.exp} is closed ({e['status']}); pre-register a new experiment")
        if len(e["evals"]) >= cfg["budget"]["evals_per_experiment"]:
            raise Fail(f"{args.exp} used its {cfg['budget']['evals_per_experiment']} revisions. Reject it or "
                       "pre-register a NEW hypothesis; repeated tweaking under one plan is a parameter sweep.")
        me = s["agents"].get(agent)
        if not me or not ws.exists():
            raise Fail("join first: `arpp join`")
        budget_check(s, cfg, agent)
        rev = len(e["evals"]) + 1
        snap = CANDIDATES / f"{args.exp}-r{rev}"
        CANDIDATES.mkdir(parents=True, exist_ok=True)
        h = snapshot(ws, snap)
        append("eval_start", agent, exp=args.exp, rev=rev)
    base_v = me["base"]
    print(f"{args.exp} r{rev}: candidate {h} vs {base_v} on {len(fx)} fixtures x {len(seeds)} seeds ...")
    base = evaluate(cfg, version_dir(base_v), fx, seeds)
    cand = evaluate(cfg, snap, fx, seeds)
    verdict, imp, worst = compare(cfg, cand, base)
    with locked():
        append("eval_done", agent, exp=args.exp, rev=rev, candidate=str(snap.relative_to(ROOT)), hash=h,
               base=base_v, verdict=verdict, improvement=imp, worst_fixture=worst,
               scores=cand["scores"], base_scores=base["scores"], errors=cand["errors"])
    print(score_table(fx, base, cand))
    if cand["errors"]:
        print("ERRORS:\n  " + "\n  ".join(cand["errors"][:20]))
    print(f"verdict: {verdict}  (mean {fmt(imp, True)}, worst fixture {fmt(worst, True)})")
    s = replay()
    if verdict == "promising":
        holder = lease_holder(s, cfg)
        print(f"next: `arpp handoff {args.exp} --to {holder or '<lease holder>'} \"<what changed and why>\"`"
              if holder != agent else f"next: `arpp accept {args.exp}` (runs holdout)")
    if base_v != s["accepted"]:
        print(f"note: your workspace is based on {base_v} but {s['accepted']} is accepted; `arpp rebase` before handoff.")


def cmd_diff(args, cfg):
    require_init()
    s = replay()
    e = s["experiments"].get(args.exp)
    if not e or not e["evals"]:
        raise Fail(f"{args.exp} has no evaluated candidate")
    last = e["evals"][-1]
    d = subprocess.run(["/usr/bin/env", "diff", "-ruN", str(version_dir(last["base"])), str(ROOT / last["candidate"])],
                       capture_output=True, text=True)
    print(d.stdout or "(no changes)")


def cmd_handoff(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        e = s["experiments"].get(args.exp)
        if not e or e["agent"] != agent:
            raise Fail(f"{args.exp} is not your experiment")
        if not e["evals"]:
            raise Fail("evaluate before handing off")
        append("handoff", agent, exp=args.exp, to=args.to, text=args.text)
    print(f"handed {args.exp} to {args.to}")


def cmd_post(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        append("msg", agent, to=args.to, text=args.text)
    print("posted" + (f" to {args.to}" if args.to else " to everyone"))


def inbox_lines(s, agent, show_all=False):
    cursor = s["cursors"].get(agent, "")
    out = []
    for m in s["messages"]:
        if m["agent"] == agent or (m.get("to") and m["to"] != agent):
            continue
        if not show_all and m["ts"] <= cursor:
            continue
        ref = f" [{m['exp']}]" if m.get("exp") else ""
        tag = "HANDOFF" if m["kind"] == "handoff" else ("to you" if m.get("to") else "all")
        out.append(f"{m['ts']}  {m['agent']} -> {tag}{ref}: {m['text']}")
    for d in s["decisions"]:
        if d["agent"] != agent and (show_all or d["ts"] > cursor):
            hint = " — run `arpp rebase`" if d["kind"] in ("accept", "rollback") else ""
            out.append(f"{d['ts']}  {d['agent']} {decision_text(d)}{hint}")
    return sorted(out)


def cmd_inbox(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        lines = inbox_lines(s, agent, args.all)
        append("read", agent, upto=iso())
    print("\n".join(lines) if lines else "(nothing new)")


def cmd_lease(args, cfg):
    agent = require_agent(args) if args.action != "show" else (args.agent or os.environ.get("ARPP_AGENT"))
    require_init()
    with locked():
        s = replay()
        holder = lease_holder(s, cfg)
        if args.action == "show":
            print(f"lease holder: {holder or 'nobody (free)'}")
            return
        if args.action == "take":
            if holder and holder != agent:
                raise Fail(f"{holder} holds the lease; ask them to `arpp lease give {agent}`")
            append("lease", agent, holder=agent)
        elif args.action == "renew":
            require_lease(s, cfg, agent)
            append("lease", agent, holder=agent)
        elif args.action == "give":
            require_lease(s, cfg, agent)
            if not args.to:
                raise Fail("lease give needs a recipient")
            append("lease", agent, holder=args.to)
            append("msg", agent, to=args.to, text="you now hold the lease (accept/rollback/holdout)")
        elif args.action == "release":
            require_lease(s, cfg, agent)
            append("lease", agent, holder=None)
    print(f"lease: {replay()['lease']}")


def cmd_accept(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        require_lease(s, cfg, agent)
        e = s["experiments"].get(args.exp)
        if not e or not e["evals"]:
            raise Fail(f"{args.exp} has no evaluated candidate")
        last = e["evals"][-1]
        if e["status"] in ("accepted", "rejected"):
            raise Fail(f"{args.exp} is already {e['status']}")
        if last["verdict"] != "promising" and not args.override:
            raise Fail(f"last verdict is '{last['verdict']}'; only 'promising' candidates are accepted "
                       "(--override \"<reason>\" records an explicit exception)")
        if last["base"] != s["accepted"]:
            raise Fail(f"stale: candidate is based on {last['base']} but {s['accepted']} is accepted. "
                       f"The author must `arpp rebase` and re-evaluate.")
        budget_check(s, cfg, agent)
        append("eval_start", agent, exp=args.exp, holdout=True)
        base_v = s["accepted"]
    cand_dir = ROOT / last["candidate"]
    holdout, seeds = cfg["fixtures"]["holdout"], cfg["fixtures"]["seeds"]
    hold = None
    if holdout:
        print(f"holdout: {args.exp} vs {base_v} on {len(holdout)} fixtures ...")
        hb = evaluate(cfg, version_dir(base_v), holdout, seeds)
        hc = evaluate(cfg, cand_dir, holdout, seeds)
        print(score_table(holdout, hb, hc))
        _, imp, worst = compare(cfg, hc, hb)
        hold = {"improvement": imp, "worst_fixture": worst, "errors": hc["errors"]}
    with locked():
        s = replay()
        if s["accepted"] != base_v:
            raise Fail("accepted version changed during holdout; re-run accept")
        if hold and (hold["errors"] or hold["improvement"] < -cfg["metric"]["holdout_tolerance"]):
            reason = "holdout errors" if hold["errors"] else f"holdout regressed {fmt(hold['improvement'], True)}"
            append("reject", agent, exp=args.exp, reason=reason, holdout=hold)
            print(f"REJECTED: {reason}. Recorded; the dev gain did not generalise.")
            return
        v = f"v{len(s['versions'])}"
        h = snapshot(cand_dir, version_dir(v))
        append("accept", agent, exp=args.exp, version=v, hash=h, previous=base_v,
               dev_improvement=last["improvement"], holdout=hold, override=args.override)
    print(f"ACCEPTED {args.exp} as {v} (rollback target: {base_v})")
    write_checkpoint(cfg)


def cmd_reject(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        e = s["experiments"].get(args.exp)
        if not e:
            raise Fail(f"no experiment {args.exp}")
        if e["agent"] != agent and lease_holder(s, cfg) != agent:
            raise Fail("only the author or the lease holder can reject")
        if e["status"] in ("accepted", "rejected"):
            raise Fail(f"{args.exp} is already {e['status']}")
        append("reject", agent, exp=args.exp, reason=args.reason)
    print(f"rejected {args.exp}: recorded so nobody repeats it blindly")


def cmd_rollback(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        require_lease(s, cfg, agent)
        target = args.version or next((d["previous"] for d in reversed(s["decisions"])
                                       if d["kind"] == "accept" and d["version"] == s["accepted"]), None)
        if not target or target not in s["versions"]:
            raise Fail("no rollback target; pass a version id (see `arpp log`)")
        append("rollback", agent, version=target, previous=s["accepted"], reason=args.reason)
    print(f"accepted is now {target}")
    write_checkpoint(cfg)


def decision_text(d):
    if d["kind"] == "accept":
        return f"ACCEPTED {d['exp']} as {d['version']} (dev {fmt(d.get('dev_improvement'), True)})"
    if d["kind"] == "reject":
        return f"rejected {d['exp']}: {d['reason']}"
    return f"rolled back to {d['version']}: {d.get('reason', '')}"


def rotation_warnings(s, cfg):
    w, out = cfg["workflow"], []
    by_area = {}
    for e in sorted(s["experiments"].values(), key=lambda e: e["ts"]):
        by_area.setdefault((e["agent"], e["area"]), []).append(e)
    for (agent, area), exps in by_area.items():
        tail = []
        for e in exps:
            tail = [] if e["status"] == "accepted" else tail + [e]
        failed = [e for e in tail if e["status"] in ("rejected", "worse", "no-effect", "invalid", "mixed")]
        if len(failed) >= w["rotate_after_failures"]:
            out.append(f"{agent}: {len(failed)} failed experiments in '{area}' since its last accepted change -> rotate")
        elif tail and now() - parse_iso(tail[0]["ts"]) > dt.timedelta(minutes=w["rotate_after_minutes"]):
            out.append(f"{agent}: >{w['rotate_after_minutes']} min in '{area}' without an accepted change -> rotate")
    return out


def build_status(cfg, s, me=None):
    acc = s["versions"][s["accepted"]]
    base = evaluate(cfg, version_dir(s["accepted"]), cfg["fixtures"]["dev"], cfg["fixtures"]["seeds"])
    hour_ago = now() - dt.timedelta(hours=1)
    used = sum(1 for e in s["evals"] if parse_iso(e["ts"]) > hour_ago)
    L = ["# CHECKPOINT (generated by `arpp status` — do not edit)", "",
         f"Updated {iso()}", "", "## Goal", "", cfg["goal"]["statement"].strip(), "",
         "## Now", "",
         f"- Accepted: **{acc['id']}** ({acc['hash']}" + (f", from {acc['exp']})" if acc["exp"] else ", baseline)")
         + f" — dev mean {cfg['metric']['name']} = {fmt(base['mean'])} ({cfg['metric']['direction']})",
         f"- Lease holder: {lease_holder(s, cfg) or 'nobody (free)'}",
         f"- Evaluations in the last hour: {used}/{cfg['budget']['evals_per_hour']} "
         f"(reserve {cfg['budget']['reserve']} for the lease holder)", "", "## Agents", ""]
    for a, info in sorted(s["agents"].items()):
        stale = "" if info["base"] == s["accepted"] else f" — STALE, run `arpp rebase`"
        mine = [c for c, v in s["claims"].items() if v["agent"] == a]
        L.append(f"- {a}: workspace on {info['base']}{stale}; claims: {', '.join(mine) or 'none'}")
    L += ["", "## Claimed areas", ""]
    L += [f"- {k}: {v['agent']} — {v['note']}" for k, v in sorted(s["claims"].items())] or ["- none"]
    L += ["", "## Open experiments", ""]
    open_ = [e for e in s["experiments"].values() if e["status"] not in ("accepted", "rejected")]
    for e in sorted(open_, key=lambda e: e["ts"]):
        last = e["evals"][-1] if e["evals"] else None
        res = f"{last['verdict']} {fmt(last['improvement'], True)}" if last else "not evaluated"
        L.append(f"- {e['id']} ({e['agent']}, {e['area']}): {e['status']} — {res} — {e['hypothesis']}")
    if not open_:
        L.append("- none")
    L += ["", "## Recent decisions", ""]
    L += [f"- {d['ts']} {d['agent']}: {decision_text(d)}" for d in s["decisions"][-10:]] or ["- none yet"]
    warn = rotation_warnings(s, cfg)
    if warn:
        L += ["", "## Rotate", ""] + [f"- {x}" for x in warn]
    if me:
        unread = inbox_lines(s, me)
        L += ["", f"## Unread for {me}: {len(unread)} (run `arpp inbox`)"]
    return "\n".join(L) + "\n"


def write_checkpoint(cfg, me=None):
    s = replay()
    text = build_status(cfg, s)
    tmp = CHECKPOINT.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.replace(CHECKPOINT)
    return build_status(cfg, s, me) if me else text


def cmd_status(args, cfg):
    require_init()
    print(write_checkpoint(cfg, args.agent or os.environ.get("ARPP_AGENT")))


def cmd_log(args, cfg):
    require_init()
    s = replay()
    print(f"{'exp':<18}{'agent':<10}{'area':<16}{'status':<12}{'dev':>9}{'worst':>9}  hypothesis")
    for e in sorted(s["experiments"].values(), key=lambda e: e["ts"]):
        last = e["evals"][-1] if e["evals"] else {}
        print(f"{e['id']:<18}{e['agent']:<10}{e['area'][:15]:<16}{e['status']:<12}"
              f"{fmt(last.get('improvement'), True):>9}{fmt(last.get('worst_fixture'), True):>9}  {e['hypothesis'][:60]}")
    print("\nversions: " + ", ".join(f"{v['id']}<-{v['exp'] or 'baseline'}" for v in s["versions"].values())
          + f"   accepted: {s['accepted']}")


def cmd_show(args, cfg):
    require_init()
    e = replay()["experiments"].get(args.exp)
    if not e:
        raise Fail(f"no experiment {args.exp}")
    print(json.dumps(e, indent=2))


# ---------------------------------------------------------------- cli

def main(argv=None):
    ap = argparse.ArgumentParser(prog="arpp", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--as", dest="agent", help="agent name (default: $ARPP_AGENT)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_):
        p = sub.add_parser(name, help=help_)
        p.add_argument("--as", dest="agent", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        p.set_defaults(fn=fn)
        return p

    add("init", cmd_init, "snapshot target/ as v0, score the baseline; you get the lease")
    p = add("join", cmd_join, "create your private workspace work/<you>/ from the accepted version")
    p.add_argument("--reset", action="store_true")
    add("rebase", cmd_rebase, "re-apply your workspace changes onto the current accepted version")
    add("status", cmd_status, "print and regenerate CHECKPOINT.md")
    add("log", cmd_log, "table of every experiment, including failures")
    p = add("show", cmd_show, "full record of one experiment")
    p.add_argument("exp")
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
    p = add("eval", cmd_eval, "snapshot your workspace and score it against the accepted version")
    p.add_argument("exp")
    p = add("diff", cmd_diff, "diff of an experiment's latest candidate against its base")
    p.add_argument("exp")
    p = add("handoff", cmd_handoff, "ask the lease holder to review/accept an experiment")
    p.add_argument("exp")
    p.add_argument("--to", required=True)
    p.add_argument("text")
    p = add("post", cmd_post, "message everyone (or --to one agent)")
    p.add_argument("text")
    p.add_argument("--to")
    p = add("inbox", cmd_inbox, "unread messages, handoffs and decisions")
    p.add_argument("--all", action="store_true")
    p = add("lease", cmd_lease, "show | take | renew | give <agent> | release")
    p.add_argument("action", nargs="?", default="show", choices=["show", "take", "renew", "give", "release"])
    p.add_argument("to", nargs="?")
    p = add("accept", cmd_accept, "lease holder: holdout-check and adopt an experiment as the new version")
    p.add_argument("exp")
    p.add_argument("--override", help="accept a non-'promising' candidate, recording why")
    p = add("reject", cmd_reject, "close an experiment as failed, with the reason")
    p.add_argument("exp")
    p.add_argument("reason")
    p = add("rollback", cmd_rollback, "lease holder: return to an earlier version")
    p.add_argument("reason")
    p.add_argument("--version")

    args = ap.parse_args(argv)
    try:
        args.fn(args, load_config())
    except Fail as e:
        print(f"arpp: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
