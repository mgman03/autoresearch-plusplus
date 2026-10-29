#!/usr/bin/env python3
"""autoresearch++ coordinator: many research agents, one goal, one ledger.

Everything shared lives in .arpp/. The ledger (.arpp/ledger.jsonl) is append-only
and is the single source of truth; state is rebuilt by replaying it. Versions and
candidates are immutable snapshots. CHECKPOINT.md is generated, never hand-edited.

Agents have roles (research.toml [roles]) whose permissions every command enforces.
Agents may spawn sub-agents ("alice/scout1") with their own workspace and budget;
their work reaches the lead only through the parent.

Run `python3 arpp.py -h` for commands. Identify yourself with ARPP_AGENT=<name>
or --as <name>.
"""
import argparse
import array
import contextlib
import datetime as dt
import difflib
import functools
import fcntl
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter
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

# Capabilities a role can grant. Reading (status, log, show, diff, inbox), messaging
# (post), and managing your own workspace (join, rebase) are open to every agent.
CAPS = {
    "claim": "claim and release research areas",
    "prereg": "pre-register experiments (and reject your own)",
    "eval": "evaluate your workspace against the accepted version",
    "handoff": "hand promising experiments to the lead (or your parent)",
    "review": "approve or request changes on experiments you did not write",
    "spawn": "create and retire your own sub-agents",
    "accept": "hold the lease: accept, reject, rollback, assign roles",
}
SUB_CAPS = {"claim", "prereg", "eval", "handoff"}  # the most a sub-agent can inherit

DEFAULT_ROLES = {
    "lead": {"count": 1, "can": sorted(CAPS), "self_join": False},
    "researcher": {"count": 0, "can": ["claim", "prereg", "eval", "handoff", "spawn"], "self_join": True},
    "reviewer": {"count": 0, "can": ["review"], "self_join": True},
    "analyst": {"count": 0, "can": [], "self_join": True},
}
DEFAULT_RUNTIMES = {
    "claude": "claude {prompt_q}",
    "codex": "codex {prompt_q}",
    "gemini": "gemini -i {prompt_q}",
    "manual": "echo {prompt_q}",
}
DEFAULTS = {
    "goal": {"statement": "", "target": "target", "evaluate": "python3 evaluate.py", "timeout_s": 900},
    "metric": {"name": "score", "direction": "maximize", "min_improvement": 0.005,
               "max_fixture_regression": 0.02, "holdout_tolerance": 0.0},
    "fixtures": {"dev": [], "holdout": [], "seeds": [0]},
    "budget": {"evals_per_hour": 60, "reserve": 10, "evals_per_experiment": 3},
    "workflow": {"rotate_after_failures": 3, "rotate_after_minutes": 60, "lease_ttl_minutes": 120,
                 "default_role": "researcher", "max_subagents": 3},
    "review": {"required": False, "min_approvals": 1},
    "search": {"embed": "", "timeout_s": 300, "semantic_min": 0.6, "semantic_duplicate": 0.77,
               "lexical_duplicate": 0.3},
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
    roles = {}
    for name, r in (raw.get("roles") or DEFAULT_ROLES).items():
        r = {"count": 0, "can": [], "self_join": True, "evals_per_hour": 0,
             "prompt": f"roles/{name}.md", **DEFAULT_ROLES.get(name, {}), **r}
        unknown = set(r["can"]) - set(CAPS)
        if unknown:
            raise Fail(f"role {name}: unknown capabilities {sorted(unknown)}; known: {sorted(CAPS)}")
        roles[name] = r
    if not any("accept" in r["can"] for r in roles.values()):
        raise Fail("at least one role needs the 'accept' capability (the lead)")
    cfg["roles"] = roles
    cfg["runtimes"] = {**DEFAULT_RUNTIMES, **raw.get("runtimes", {})}
    cfg["agents"] = raw.get("agents", [])
    for a in cfg["agents"]:
        if a.get("role") not in roles:
            raise Fail(f"roster agent {a.get('name')}: unknown role {a.get('role')!r}")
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
    """Parse the ledger. A line cut short by a killed process is skipped, not fatal."""
    if not LEDGER.exists():
        return []
    out = []
    for n, line in enumerate(LEDGER.read_text().splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            print(f"arpp: skipping damaged ledger line {n} (a process was probably killed mid-write)",
                  file=sys.stderr)
    return out


def append(kind, agent, **data):
    """Append one event. Callers that validate against state must hold locked()."""
    ev = {"ts": iso(), "kind": kind, "agent": agent, **data}
    line = json.dumps(ev, sort_keys=True) + "\n"
    with open(LEDGER, "ab+") as f:
        f.seek(0, os.SEEK_END)
        if f.tell():
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":  # a killed writer left a partial line: don't glue onto it
                line = "\n" + line
        f.write(line.encode())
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


def workspace(name):
    return WORK / name.replace("/", "--")


def version_dir(v):
    return VERSIONS / v


# ---------------------------------------------------------------- state

def replay(evs=None):
    s = {"versions": {}, "accepted": None, "lease": None, "agents": {}, "claims": {},
         "experiments": {}, "messages": [], "cursors": {}, "evals": [], "decisions": []}
    for ev in events() if evs is None else evs:
        k, a = ev["kind"], ev["agent"]
        if k == "init":
            s["versions"][ev["version"]] = {"id": ev["version"], "hash": ev["hash"], "exp": None, "ts": ev["ts"]}
            s["accepted"] = ev["version"]
            s["agents"][a] = {"role": ev["role"], "base": ev["version"], "parent": None, "retired": False}
            s["lease"] = {"holder": a, "renewed": ev["ts"]}
        elif k == "join":
            old = s["agents"].get(a, {})
            s["agents"][a] = {**old, "role": ev.get("role", old.get("role")), "base": ev["version"],
                              "parent": old.get("parent"), "retired": False}
        elif k == "rebase":
            s["agents"][a]["base"] = ev["version"]
        elif k == "spawn":
            s["agents"][ev["child"]] = {"role": s["agents"][a]["role"], "base": ev["version"], "parent": a,
                                        "retired": False, "evals_per_hour": ev.get("evals_per_hour", 0),
                                        "task": ev.get("task", "")}
        elif k == "retire":
            s["agents"][ev["target"]]["retired"] = True
            s["claims"] = {c: v for c, v in s["claims"].items() if v["agent"] != ev["target"]}
        elif k == "assign":
            s["agents"][ev["target"]]["role"] = ev["role"]
        elif k == "claim":
            s["claims"][ev["area"]] = {"agent": a, "note": ev.get("note", ""), "since": ev["ts"]}
        elif k == "unclaim":
            s["claims"].pop(ev["area"], None)
        elif k == "prereg":
            s["experiments"][ev["exp"]] = {**ev["plan"], "id": ev["exp"], "agent": a, "ts": ev["ts"],
                                          "status": "registered", "evals": [], "reviews": [], "handoffs": []}
        elif k == "eval_start":
            s["evals"].append({"ts": ev["ts"], "agent": a, "exp": ev.get("exp"), "holdout": ev.get("holdout", False)})
        elif k == "eval_done":
            e = s["experiments"][ev["exp"]]
            e["evals"].append(ev)
            e["status"] = ev["verdict"]
        elif k == "handoff":
            e = s["experiments"][ev["exp"]]
            e["status"] = "handed-off"
            e["handoffs"].append({"agent": a, "to": ev["to"], "ts": ev["ts"]})
            s["messages"].append(ev)
        elif k == "review":
            s["experiments"][ev["exp"]]["reviews"].append(ev)
            s["messages"].append({**ev, "to": s["experiments"][ev["exp"]]["agent"],
                                  "text": f"{ev['verdict'].upper()}: {ev['text']}"})
        elif k == "tag":
            e = s["experiments"][ev["exp"]]
            e["tags"] = sorted(set(e.get("tags") or []) | set(ev["tags"]))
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
            s["experiments"][ev["exp"]]["lesson"] = ev.get("lesson", "")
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


def caps_of(s, cfg, agent):
    a = s["agents"].get(agent)
    if not a or a["retired"]:
        return set()
    caps = set(cfg["roles"].get(a["role"], {}).get("can", []))
    if a["parent"]:
        caps = caps & SUB_CAPS & caps_of(s, cfg, a["parent"])
    return caps


def require(s, cfg, agent, cap):
    a = s["agents"].get(agent)
    if not a:
        raise Fail(f"{agent} has not joined: run `arpp --as {agent} join`")
    if a["retired"]:
        raise Fail(f"{agent} is retired")
    if cap not in caps_of(s, cfg, agent):
        who = f"sub-agent of {a['parent']}" if a["parent"] else f"role '{a['role']}'"
        raise Fail(f"{agent} ({who}) may not {CAPS[cap]}")


def require_agent(args):
    name = args.agent or os.environ.get("ARPP_AGENT")
    if not name:
        raise Fail("who are you? set ARPP_AGENT=<name> or pass --as <name>")
    parts = name.split("/")
    if len(parts) > 2 or not all(p and p.replace("-", "").replace("_", "").isalnum() for p in parts):
        raise Fail("agent names are letters, digits, '-', '_' (sub-agents: parent/child)")
    return name


def require_init():
    if not LEDGER.exists():
        raise Fail("not initialised: run `python3 arpp.py init --as <lead>` first")


def require_lease(s, cfg, agent):
    require(s, cfg, agent, "accept")
    holder = lease_holder(s, cfg)
    if holder != agent:
        raise Fail(f"this needs the lease; holder is {holder or 'nobody'} (see `arpp lease`)")


def family(s, agent):
    """An agent, its parent and its siblings/children: people who cannot review each other."""
    root = s["agents"].get(agent, {}).get("parent") or agent
    return {root} | {n for n, a in s["agents"].items() if a["parent"] == root}


def role_seats(s, role):
    return sum(1 for a in s["agents"].values() if a["role"] == role and not a["retired"] and not a["parent"])


def roster_role(cfg, name):
    return next((a["role"] for a in cfg["agents"] if a.get("name") == name), None)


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
    fam = family(s, root)
    if role_cap and sum(1 for e in recent if e["agent"] in fam) >= role_cap:
        raise Fail(f"{root} and its sub-agents used their {role_cap} evals this hour (role budget)")
    own_cap = me.get("evals_per_hour", 0)
    if own_cap and sum(1 for e in recent if e["agent"] == agent) >= own_cap:
        raise Fail(f"{agent} used its {own_cap} evals this hour (cap set by {me['parent']})")


def review_state(cfg, s, e, rev):
    """Latest verdict per reviewer on revision `rev`, excluding the author's family and the lease holder."""
    latest = {}
    for r in e["reviews"]:
        if r["rev"] == rev:
            latest[r["agent"]] = r["verdict"]
    excluded = family(s, e["agent"]) | {lease_holder(s, cfg)}
    approvals = [a for a, v in latest.items() if v == "approve" and a not in excluded]
    objections = [a for a, v in latest.items() if v == "changes"]
    return approvals, objections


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


# ---------------------------------------------------------------- knowledge: search, briefs, views

STOP = set("a an the and or of to in on for with is are be by as at it its this that from into than then "
           "not no we our they them use using via if so do does was were will can may".split())
VIEWS = STATE / "views"


@functools.lru_cache(maxsize=1 << 16)
def token_set(text):
    return frozenset(tokens(text))


def tokens(text):
    out = []
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if w in STOP or len(w) < 2:
            continue
        for suf in ("ing", "es", "ed", "s"):
            if w.endswith(suf) and len(w) - len(suf) >= 3:
                w = w[: -len(suf)]
                break
        out.append(w)
    return out


def exp_fields(e):
    # Order matters: on equal matches, snippets prefer the earlier (more informative) field.
    f = {k: e.get(k) or "" for k in ("lesson", "reason", "hypothesis", "evidence", "change", "criteria", "risks")}
    f["reviews"] = " ".join(r["text"] for r in e["reviews"])
    f["handoffs"] = " ".join(h.get("text", "") for h in e["handoffs"])
    f["tags"] = " ".join(e.get("tags") or [])
    f["area"], f["id"] = e["area"], e["id"]
    return f


def corpus(s, kinds=("exp", "msg")):
    docs = []
    if "exp" in kinds:
        for e in s["experiments"].values():
            docs.append({"kind": "exp", "id": e["id"], "agent": e["agent"], "ts": e["ts"], "exp": e,
                         "fields": exp_fields(e)})
    if "msg" in kinds:
        for m in s["messages"]:
            if m["kind"] == "msg":
                docs.append({"kind": "msg", "id": f"msg {m['ts']}", "agent": m["agent"], "ts": m["ts"],
                             "exp": None, "fields": {"text": m["text"]}})
    return docs


class Index:
    """TF-IDF with cosine similarity: small, dependency-free, good enough for a research log."""

    def __init__(self, docs):
        self.docs = docs
        toks = [tokens(" ".join(d["fields"].values())) for d in docs]
        df = Counter(w for t in toks for w in set(t))
        n = len(docs)
        self.idf = {w: math.log((n + 1) / (c + 1)) + 1 for w, c in df.items()}
        self.vecs = [self.vector(t) for t in toks]

    def vector(self, toks):
        tf = Counter(toks)
        top = max(self.idf.values(), default=1.0)
        v = {w: (1 + math.log(c)) * self.idf.get(w, top) for w, c in tf.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {w: x / norm for w, x in v.items()}

    def query(self, text, keep=lambda d: True):
        q = self.vector(tokens(text))
        hits = [(sum(q[w] * v.get(w, 0.0) for w in q), d) for d, v in zip(self.docs, self.vecs) if keep(d)]
        return sorted([h for h in hits if h[0] > 0], key=lambda h: -h[0])


def snippet(doc, text, width=110):
    terms = set(tokens(text))
    best, best_hits = "", -1
    for name, val in doc["fields"].items():
        if not val or name == "id":
            continue
        hits = sum(1 for t in tokens(val) if t in terms)
        if hits > best_hits:
            best, best_hits = f"{name}: {val}", hits
    if best_hits == 0 and doc["fields"].get("hypothesis"):  # matched on meaning only: show what was tried
        best = f"hypothesis: {doc['fields']['hypothesis']}"
    best = " ".join(best.split())
    return best if len(best) <= width else best[: width - 1] + "…"


def area_key(a):
    return re.sub(r"[^a-z0-9]", "", a.lower())


def known_areas(s):
    areas = Counter(e["area"] for e in s["experiments"].values())
    for a in s["claims"]:
        areas.setdefault(a, 0)
    return areas


def similar_areas(s, area):
    key = area_key(area)
    return [a for a in known_areas(s) if a != area and
            (area_key(a) == key or difflib.SequenceMatcher(None, area_key(a), key).ratio() >= 0.8)]


def rel(cfg, c, b):
    sign = 1 if cfg["metric"]["direction"] == "maximize" else -1
    return sign * (c - b) / abs(b) if b else sign * (c - b)


def version_scores(s):
    """{version: {fixture: score}} reconstructed from the ledger (dev from evals, holdout from accepts)."""
    vs = {}
    for e in s["experiments"].values():
        for ev in e["evals"]:
            vs.setdefault(ev["base"], {}).update(ev.get("base_scores") or {})
    for d in s["decisions"]:
        if d["kind"] == "accept":
            e = s["experiments"][d["exp"]]
            vs.setdefault(d["version"], {}).update(e["evals"][-1].get("scores") or {})
            vs[d["version"]].update(d.get("holdout_scores") or {})
            vs.setdefault(d["previous"], {}).update(d.get("holdout_base_scores") or {})
    return vs


def fixture_effects(cfg, s, fixture):
    """(experiment, relative effect on this fixture vs its base) for every experiment's latest eval."""
    out = []
    for e in s["experiments"].values():
        if e["evals"]:
            ev = e["evals"][-1]
            c, b = (ev.get("scores") or {}).get(fixture), (ev.get("base_scores") or {}).get(fixture)
            if c is not None and b is not None:
                out.append((e, rel(cfg, c, b)))
    return out


def outcome(e):
    if e["status"] == "rejected":
        return f"rejected — {e.get('lesson') or e.get('reason', '')}"
    last = e["evals"][-1] if e["evals"] else None
    return f"{e['status']}" + (f" ({fmt(last['improvement'], True)})" if last else "")


def experiment_md(cfg, s, e):
    L = [f"# {e['id']}", "",
         f"- **Agent:** {e['agent']}  **Area:** {e['area']}  **Status:** {e['status']}",
         f"- **Registered:** {e['ts']} on {e['base']}" + (f"  **Tags:** {', '.join(e['tags'])}" if e.get("tags") else "")]
    if e.get("lesson") or e.get("reason"):
        L.append(f"- **Lesson:** {e.get('lesson') or '-'}  (reason: {e.get('reason', '-')})")
    L += ["", "## Plan", ""]
    for k in ("evidence", "hypothesis", "change", "criteria", "risks"):
        if e.get(k):
            L.append(f"- **{k.title()}:** {e[k]}")
    if e["evals"]:
        L += ["", "## Evaluations", "", "| rev | base | verdict | dev mean | worst fixture | candidate |", "|---|---|---|---|---|---|"]
        for ev in e["evals"]:
            L.append(f"| r{ev['rev']} | {ev['base']} | {ev['verdict']} | {fmt(ev['improvement'], True)} | "
                     f"{fmt(ev['worst_fixture'], True)} | `{ev['candidate']}` |")
        last = e["evals"][-1]
        L += ["", "| fixture | base | candidate | change |", "|---|---|---|---|"]
        for f, c in sorted((last.get("scores") or {}).items()):
            b = (last.get("base_scores") or {}).get(f)
            L.append(f"| {f} | {fmt(b)} | {fmt(c)} | {fmt(rel(cfg, c, b), True) if b is not None else '-'} |")
        if last.get("errors"):
            L += ["", "Errors:", ""] + [f"- {x}" for x in last["errors"][:10]]
    for title, items, render in (
            ("Handoffs", e["handoffs"], lambda h: f"- {h['ts']} {h['agent']} → {h['to']}: {h.get('text', '')}"),
            ("Reviews", e["reviews"], lambda r: f"- {r['ts']} {r['agent']} on r{r['rev']}: **{r['verdict']}** — {r['text']}")):
        if items:
            L += ["", f"## {title}", ""] + [render(x) for x in items]
    return "\n".join(L) + "\n"


def brief_md(cfg, s, area):
    exps = sorted((e for e in s["experiments"].values() if e["area"] == area), key=lambda e: e["ts"])
    L = [f"# Area: {area}", ""]
    c = s["claims"].get(area)
    L.append(f"- **Claimed by:** {c['agent']} since {c['since']} — {c['note']}" if c else "- **Claimed by:** nobody")
    near = similar_areas(s, area)
    if near:
        L.append(f"- **Similar area names:** {', '.join(near)} (check them too)")
    groups = [("Accepted changes", [e for e in exps if e["status"] == "accepted"]),
              ("Failed attempts and their lessons", [e for e in exps if e["status"] in
                                                     ("rejected", "worse", "no-effect", "invalid", "mixed")]),
              ("Open", [e for e in exps if e["status"] in ("registered", "promising", "handed-off")])]
    for title, items in groups:
        L += ["", f"## {title}", ""]
        L += [f"- **{e['id']}** ({e['agent']}): {outcome(e)} — {e['hypothesis']}" for e in items] or ["- none"]
    ids = {e["id"] for e in exps}
    words = token_set(area)
    msgs = [m for m in s["messages"] if m["kind"] in ("msg", "handoff", "review") and
            (m.get("exp") in ids or area in m.get("text", "") or (words and words <= token_set(m.get("text", ""))))]
    if msgs:
        L += ["", "## Related messages", ""] + [f"- {m['ts']} {m['agent']}: {m.get('text', '')}" for m in msgs[-15:]]
    effects = Counter()
    for e in exps:
        if e["status"] == "accepted" and e["evals"]:
            ev = e["evals"][-1]
            for f, val in (ev.get("scores") or {}).items():
                b = (ev.get("base_scores") or {}).get(f)
                if b is not None:
                    effects[f] += rel(cfg, val, b)
    if effects:
        L += ["", "## What accepted changes in this area did to each fixture", ""]
        L += [f"- {f}: {fmt(v, True)}" for f, v in sorted(effects.items(), key=lambda x: -x[1])]
    return "\n".join(L) + "\n"


def fixture_md(cfg, s, fixture):
    vs = version_scores(s)
    L = [f"# Fixture: {fixture}", "",
         f"Kind: {'holdout' if fixture in cfg['fixtures']['holdout'] else 'dev'} · metric: {cfg['metric']['name']} "
         f"({cfg['metric']['direction']})", "", "## Score by version", "", "| version | from | score |", "|---|---|---|"]
    for v in s["versions"].values():
        sc = vs.get(v["id"], {}).get(fixture)
        mark = " ← accepted" if v["id"] == s["accepted"] else ""
        L.append(f"| {v['id']}{mark} | {v['exp'] or 'baseline'} | {fmt(sc)} |")
    eff = sorted(fixture_effects(cfg, s, fixture), key=lambda x: -x[1])
    if eff:
        L += ["", "## Experiments that helped most", ""]
        L += [f"- {fmt(d, True)} **{e['id']}** ({e['area']}, {outcome(e)})" for e, d in eff[:5] if d > 0] or ["- none"]
        L += ["", "## Experiments that hurt most", ""]
        L += [f"- {fmt(d, True)} **{e['id']}** ({e['area']}, {outcome(e)})" for e, d in reversed(eff[-5:]) if d < 0] or ["- none"]
    return "\n".join(L) + "\n"


def slug(name):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name)


BOOKKEEPING = {"read", "eval_start", "lease"}  # events that never change what the views show


def views_affected(offset):
    """Did the events appended after byte `offset` change anything the views show?"""
    with open(LEDGER, "rb") as f:
        f.seek(offset)
        tail = f.read().decode(errors="replace")
    for line in tail.splitlines():
        try:
            if json.loads(line)["kind"] not in BOOKKEEPING:
                return True
        except (json.JSONDecodeError, KeyError):
            return True
    return False


def refresh_views(cfg, s=None):
    """Regenerate .arpp/views/ (plain markdown, grep-friendly) from the ledger."""
    s = s or replay()
    if not s["accepted"]:
        return
    tmp = STATE / "views.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    for d in ("experiments", "areas", "fixtures"):
        (tmp / d).mkdir(parents=True)
    for e in s["experiments"].values():
        (tmp / "experiments" / f"{slug(e['id'])}.md").write_text(experiment_md(cfg, s, e))
    areas = known_areas(s)
    for a in areas:
        (tmp / "areas" / f"{slug(a)}.md").write_text(brief_md(cfg, s, a))
    fixtures = cfg["fixtures"]["dev"] + cfg["fixtures"]["holdout"]
    for f in fixtures:
        (tmp / "fixtures" / f"{slug(f)}.md").write_text(fixture_md(cfg, s, f))
    L = ["# Research index (generated — do not edit)", "",
         "Grep this directory, or use `arpp search`, `arpp brief <area>`, `arpp fixture <name>`.", "",
         f"Accepted version: **{s['accepted']}**", "", "## Areas", ""]
    L += [f"- [{a}](areas/{slug(a)}.md): {n} experiments" for a, n in sorted(areas.items())] or ["- none yet"]
    tag_counts = known_tags(s)
    if tag_counts:
        L += ["", "## Tags", ""]
        for t, n in tag_counts.most_common():
            ids = [e["id"] for e in s["experiments"].values() if t in (e.get("tags") or [])]
            L.append(f"- **{t}** ({n}): " + ", ".join(f"[{i}](experiments/{slug(i)}.md)" for i in ids))
    L += ["", "## Fixtures", ""] + [f"- [{f}](fixtures/{slug(f)}.md)" for f in fixtures]
    L += ["", "## Experiments (newest first)", ""]
    L += [f"- [{e['id']}](experiments/{slug(e['id'])}.md) — {e['area']} — {outcome(e)}"
          for e in sorted(s["experiments"].values(), key=lambda e: e["ts"], reverse=True)] or ["- none yet"]
    (tmp / "INDEX.md").write_text("\n".join(L) + "\n")
    old = STATE / "views.old"
    shutil.rmtree(old, ignore_errors=True)
    if VIEWS.exists():
        VIEWS.rename(old)
    tmp.rename(VIEWS)
    shutil.rmtree(old, ignore_errors=True)


def semantic_text(d):
    """What gets embedded: the parts of a record that say what was tried and learned."""
    f = d["fields"]
    if d["kind"] == "msg":
        return f["text"]
    return ". ".join(x for x in (f["area"], f["hypothesis"], f["evidence"], f["change"], f["lesson"],
                                 f["tags"]) if x)


_embed_warned = []


# math.sumprod (Python 3.12+) computes dot products in C; fall back to a generator on 3.11.
dot = getattr(math, "sumprod", None) or (lambda a, b: sum(x * y for x, y in zip(a, b)))


def embed_store(cmd):
    """Binary embedding cache for one embed command: a keys file plus packed float32 vectors."""
    h = hashlib.sha256(cmd.encode()).hexdigest()[:12]
    return STATE / f"embeddings-{h}.keys", STATE / f"embeddings-{h}.f32"


def load_embeddings(cmd):
    """{key: vector}. Tolerates a write cut short by a killed process (counts are reconciled)."""
    kp, vp = embed_store(cmd)
    if not kp.exists() or not vp.exists():
        return {}, None
    lines = kp.read_text().splitlines()
    if not lines or not lines[0].startswith("#dim "):
        return {}, None
    dim, keys = int(lines[0][5:]), lines[1:]
    vec = array.array("f")
    vec.frombytes(vp.read_bytes()[: len(keys) * dim * 4])
    n = min(len(keys), len(vec) // dim)
    return {keys[i]: vec[i * dim:(i + 1) * dim] for i in range(n)}, dim


def save_embeddings(cmd, rows):
    """Append (key, unit vector) rows that are not stored yet. Call with the ledger lock held."""
    kp, vp = embed_store(cmd)
    dim = len(rows[0][1])
    lines = kp.read_text().splitlines() if kp.exists() else []
    if not lines or lines[0] != f"#dim {dim}":
        lines = [f"#dim {dim}"]
    keys = lines[1:]
    n = min(len(keys), (vp.stat().st_size if vp.exists() else 0) // (dim * 4))
    keys, have = keys[:n], set(keys[:n])  # drop a half-written tail before appending
    new = [(k, v) for k, v in dict(rows).items() if k not in have]
    if not new and len(lines) - 1 == n:
        return
    with open(vp, "ab" if n else "wb") as f:
        f.truncate(n * dim * 4)
        f.seek(0, os.SEEK_END)
        for _, v in new:
            f.write(array.array("f", v).tobytes())
    kp.write_text("\n".join([f"#dim {dim}"] + keys + [k for k, _ in new]) + "\n")


def embed_texts(cfg, texts):
    """Vectors for texts via the configured [search] embed command, cached in .arpp/. None if unavailable."""
    cmd = cfg["search"]["embed"]
    if not cmd or not texts:
        return None
    key = lambda t: hashlib.sha256(t.encode()).hexdigest()[:24]
    cache, _ = load_embeddings(cmd)
    missing = list(dict.fromkeys(t for t in texts if key(t) not in cache))
    if missing:
        try:
            p = subprocess.run(shlex.split(cmd), cwd=ROOT, input=json.dumps(missing), capture_output=True,
                               text=True, timeout=cfg["search"]["timeout_s"])
            vecs = json.loads(p.stdout.strip().splitlines()[-1]) if p.returncode == 0 else None
            if not vecs or len(vecs) != len(missing):
                raise ValueError(p.stderr.strip()[-300:] or f"exit {p.returncode}")
        except (OSError, ValueError, IndexError, subprocess.TimeoutExpired, json.JSONDecodeError) as e:
            if not _embed_warned:
                _embed_warned.append(1)
                print(f"arpp: semantic search unavailable ({str(e).splitlines()[-1] if str(e) else type(e).__name__}); "
                      "matching words only. Set [search] embed = \"\" to silence.", file=sys.stderr)
            return None
        rows = []
        for t, v in zip(missing, vecs):
            norm = math.sqrt(sum(x * x for x in v)) or 1.0
            cache[key(t)] = [x / norm for x in v]
            rows.append((key(t), cache[key(t)]))
        with locked():
            save_embeddings(cmd, rows)
    return [cache[key(t)] for t in texts]


def ranked(cfg, idx, queries, keep, semantic_min=None):
    """Fuse word and meaning rankings over several phrasings (reciprocal rank fusion)."""
    queries = [q for q in queries if q.strip()]
    floor = cfg["search"]["semantic_min"] if semantic_min is None else semantic_min
    fused = {}

    def add(doc, rank, words=None, meaning=None):
        e = fused.setdefault(doc["id"], {"doc": doc, "rrf": 0.0, "words": 0.0, "meaning": None})
        e["rrf"] += 1 / (60 + rank)
        if words is not None:
            e["words"] = max(e["words"], words)
        if meaning is not None:
            e["meaning"] = max(e["meaning"] or 0.0, meaning)

    for q in queries:
        for rank, (sc, d) in enumerate(idx.query(q, keep)):
            add(d, rank, words=sc)
    vecs = embed_texts(cfg, [semantic_text(d) for d in idx.docs] + queries) if idx.docs else None
    if vecs:
        docs_v, qs_v = vecs[: len(idx.docs)], vecs[len(idx.docs):]
        for qv in qs_v:
            hits = sorted(((dot(qv, dv), d) for d, dv in zip(idx.docs, docs_v) if keep(d)),
                          key=lambda h: -h[0])
            for rank, (sc, d) in enumerate(h for h in hits if h[0] >= floor):
                add(d, rank, meaning=sc)
    return sorted(fused.values(), key=lambda e: -e["rrf"]), vecs is not None


def match_label(e):
    m = f" · meaning {e['meaning']:.2f}" if e["meaning"] is not None else ""
    return f"words {e['words']:.2f}{m}"


def norm_tag(t):
    return re.sub(r"[\s_]+", "-", t.strip().lower())


def known_tags(s):
    return Counter(t for e in s["experiments"].values() for t in (e.get("tags") or []))


def cmd_tag(args, cfg):
    agent = require_agent(args)
    require_init()
    tags = [norm_tag(t) for t in args.tags.split(",") if t.strip()]
    with locked():
        s = replay()
        e = s["experiments"].get(args.exp)
        if not e:
            raise Fail(f"no experiment {args.exp}")
        if agent not in (e["agent"], s["agents"][e["agent"]]["parent"]) and lease_holder(s, cfg) != agent:
            raise Fail("only the author, its parent or the lease holder can tag an experiment")
        append("tag", agent, exp=args.exp, tags=tags)
    print(f"{args.exp}: tags {', '.join(sorted(set(e.get('tags') or []) | set(tags)))}")
    warn_new_tags(s, tags)


def warn_new_tags(s, tags):
    known = known_tags(s)
    for t in tags:
        if t not in known:
            near = [k for k in known if difflib.SequenceMatcher(None, area_key(k), area_key(t)).ratio() >= 0.85]
            if near:
                print(f"⚠ new tag '{t}' looks like existing {', '.join(near)}; prefer the existing one")


def cmd_tags(args, cfg):
    require_init()
    tags = known_tags(replay())
    print("\n".join(f"{n:>4}  {t}" for t, n in tags.most_common()) if tags else "no tags yet")


def cmd_search(args, cfg):
    require_init()
    s = replay()
    kinds = ("exp",) if args.experiments else ("exp", "msg")
    idx = Index(corpus(s, kinds))
    since = args.since or ""

    def keep(d):
        e = d["exp"]
        if args.agent and d["agent"] != args.agent:
            return False
        if since and d["ts"] < since:
            return False
        if (args.area or args.status or args.tag or args.fixture) and not e:
            return False
        if e:
            if args.area and area_key(e["area"]) != area_key(args.area):
                return False
            if args.status and e["status"] != args.status:
                return False
            if args.tag and args.tag not in (e.get("tags") or []):
                return False
            if args.fixture:
                ev = e["evals"][-1] if e["evals"] else {}
                c, b = (ev.get("scores") or {}).get(args.fixture), (ev.get("base_scores") or {}).get(args.fixture)
                if c is None or b is None or abs(rel(cfg, c, b)) < cfg["metric"]["min_improvement"]:
                    return False
        return True

    filtered = any([args.area, args.status, args.tag, args.fixture, args.agent, since])
    limit = args.limit or (30 if args.wide else 10)
    text = " ".join(args.query)
    if text.strip():
        floor = cfg["search"]["semantic_min"] - (0.08 if args.wide else 0.0)
        hits, _ = ranked(cfg, idx, args.query, keep, semantic_min=floor)
    else:
        hits = [{"doc": d, "words": 0.0, "meaning": None} for d in
                sorted(idx.docs, key=lambda d: d["ts"], reverse=True) if keep(d)]
    if not hits:
        print("no matches" + (" (try fewer filters)" if filtered else " (try other phrasings, or --wide)"))
        return
    for h in hits[:limit]:
        d = h["doc"]
        head = f"{d['id']} [{d['exp']['area']} · {outcome(d['exp'])}]" if d["exp"] else f"{d['id']} {d['agent']}"
        tags = f"  #{' #'.join(d['exp']['tags'])}" if d["exp"] and d["exp"].get("tags") else ""
        print(f"{head}{tags}\n      {snippet(d, text)}" + (f"\n      ({match_label(h)})" if text.strip() else ""))
    if len(hits) > limit:
        print(f"… {len(hits) - limit} more (--limit N)")


def cmd_brief(args, cfg):
    require_init()
    s = replay()
    if args.area not in known_areas(s):
        near = similar_areas(s, args.area)
        print(f"no experiments in '{args.area}' yet." + (f" Did you mean: {', '.join(near)}?" if near else ""))
        print("known areas: " + (", ".join(sorted(known_areas(s))) or "none"))
        return
    print(brief_md(cfg, s, args.area), end="")


def cmd_fixture(args, cfg):
    require_init()
    all_fx = cfg["fixtures"]["dev"] + cfg["fixtures"]["holdout"]
    if args.name not in all_fx:
        raise Fail(f"unknown fixture {args.name!r}; fixtures: {', '.join(all_fx)}")
    print(fixture_md(cfg, replay(), args.name), end="")


def cmd_areas(args, cfg):
    require_init()
    s = replay()
    rows = []
    for a, n in sorted(known_areas(s).items()):
        exps = [e for e in s["experiments"].values() if e["area"] == a]
        acc = sum(1 for e in exps if e["status"] == "accepted")
        rej = sum(1 for e in exps if e["status"] == "rejected")
        c = s["claims"].get(a)
        rows.append(f"{a:<24}{n:>4} exp {acc:>3} accepted {rej:>3} rejected   "
                    f"{'claimed by ' + c['agent'] if c else 'unclaimed'}")
    print("\n".join(rows) if rows else "no areas yet")


# ---------------------------------------------------------------- onboarding

def onboarding(cfg, s, name):
    a = s["agents"].get(name)
    role = a["role"] if a else (roster_role(cfg, name) or cfg["workflow"]["default_role"])
    r = cfg["roles"][role]
    arpp = f"python3 arpp.py --as {name}"
    if a and a["parent"]:
        caps = ", ".join(sorted(caps_of(s, cfg, name))) or "none"
        return (f"You are sub-agent {name}, working for {a['parent']} in a multi-agent research org coordinated "
                f"by arpp (see program.md). Your task: {a.get('task') or 'ask ' + a['parent'] + ' via arpp inbox'}. "
                f"ALWAYS identify yourself explicitly: run every command as `{arpp} ...` (your environment "
                f"may still carry your parent's ARPP_AGENT). Your workspace is {workspace(name).relative_to(ROOT)}/ "
                f"and you may only edit files there. Your permissions: {caps}. Read program.md (especially "
                f"'Sub-agents') and research.toml, then work: claim, prereg, eval, and hand promising results to "
                f"{a['parent']} with `{arpp} handoff <exp> --to {a['parent']} \"...\"`. Report findings to "
                f"{a['parent']} with `{arpp} post --to {a['parent']} \"...\"`. Stop when your task is done.")
    join = "" if a else f"First run `{arpp} join`. "
    prompt = f" and {r['prompt']}" if (ROOT / r["prompt"]).exists() else ""
    return (f"You are agent {name} with role '{role}' in a multi-agent research org coordinated by arpp. "
            f"Run every coordination command as `{arpp} ...`. {join}Then read program.md{prompt} and "
            f"research.toml and follow them. Your permissions: {', '.join(r['can']) or 'read and post only'}. "
            f"Keep going until the human stops you.")


def launch_command(cfg, name, runtime):
    tpl = cfg["runtimes"].get(runtime)
    if not tpl:
        raise Fail(f"unknown runtime {runtime!r}; define it under [runtimes] in research.toml")
    prompt = onboarding(cfg, replay(), name)
    inner = tpl.format(prompt=prompt, prompt_q=shlex.quote(prompt), name=name, root=str(ROOT))
    return f"cd {shlex.quote(str(ROOT))} && ARPP_AGENT={shlex.quote(name)} {inner}"


def tmux_open(session, window, command):
    if not shutil.which("tmux"):
        raise Fail("tmux not found; use --print and run the commands yourself")
    if subprocess.run(["tmux", "has-session", "-t", session], capture_output=True).returncode != 0:
        subprocess.run(["tmux", "new-session", "-d", "-s", session, "-n", window, command], check=True)
    else:
        subprocess.run(["tmux", "new-window", "-t", session, "-n", window, command], check=True)


# ---------------------------------------------------------------- commands

def cmd_init(args, cfg):
    agent = require_agent(args)
    role = roster_role(cfg, agent) or args.role
    if role not in cfg["roles"] or "accept" not in cfg["roles"][role]["can"]:
        raise Fail(f"init needs a role with 'accept' (the lead); got {role!r}")
    target = ROOT / cfg["goal"]["target"]
    if not target.is_dir():
        raise Fail(f"target directory {target} not found")
    with locked():
        if LEDGER.exists():
            raise Fail("already initialised (delete .arpp/ and work/ to start over)")
        VERSIONS.mkdir(parents=True)
        h = snapshot(target, version_dir("v0"))
        append("init", agent, version="v0", hash=h, role=role, goal=cfg["goal"]["statement"].strip())
        WORK.mkdir(exist_ok=True)
        writable_copy(version_dir("v0"), workspace(agent))
    print(f"initialised: v0 = {cfg['goal']['target']}/ ({h}); {agent} is {role} and holds the lease")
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
    ws = workspace(agent)
    with locked():
        s = replay()
        a = s["agents"].get(agent)
        if a and a["parent"]:
            if a["retired"]:
                raise Fail(f"{agent} was retired; {a['parent']} can `arpp spawn` it again")
            if not args.reset:
                raise Fail(f"{agent} is a sub-agent; its workspace already exists (use --reset to refresh it)")
            role = a["role"]
        elif a and not a["retired"]:
            role = a["role"]
            if args.role and args.role != role:
                raise Fail(f"{agent} is already '{role}'; only the lead can change roles (`arpp assign`)")
        else:
            pinned = roster_role(cfg, agent)
            role = pinned or args.role or cfg["workflow"]["default_role"]
            if pinned and args.role and args.role != pinned:
                raise Fail(f"the roster in research.toml makes {agent} a '{pinned}'")
            r = cfg["roles"].get(role)
            if not r:
                raise Fail(f"unknown role {role!r}; roles: {', '.join(cfg['roles'])}")
            if not pinned and not r["self_join"]:
                raise Fail(f"role '{role}' cannot be self-selected; ask the lead to `arpp assign {agent} {role}`")
            if r["count"] and role_seats(s, role) >= r["count"]:
                raise Fail(f"role '{role}' is full ({r['count']} seats)")
        if ws.exists() and not args.reset and not (a and a["retired"]):
            if a:
                raise Fail(f"{ws.relative_to(ROOT)} exists; use --reset to replace it with the accepted version")
        if ws.exists():
            shutil.move(ws, WORK / f".{ws.name}.bak-{now():%Y%m%dT%H%M%S}")
        WORK.mkdir(exist_ok=True)
        writable_copy(version_dir(s["accepted"]), ws)
        append("join", agent, version=s["accepted"], role=role)
    print(f"{agent} ({role}): workspace {ws.relative_to(ROOT)}/ = {s['accepted']}. Edit files there only.")


def cmd_rebase(args, cfg):
    """Re-apply your workspace changes on top of the current accepted version."""
    agent = require_agent(args)
    require_init()
    ws = workspace(agent)
    with locked():
        s = replay()
        me = s["agents"].get(agent)
        if not me or not ws.exists():
            raise Fail("join first")
        if me["base"] == s["accepted"]:
            print(f"already based on {s['accepted']}")
            return
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(version_dir(me["base"]), Path(tmp) / "a", ignore=IGNORE)
            shutil.copytree(ws, Path(tmp) / "b", ignore=IGNORE)
            patch = subprocess.run(["/usr/bin/env", "diff", "-ruN", "a", "b"], cwd=tmp,
                                   capture_output=True, text=True).stdout
        backup = WORK / f".{ws.name}.bak-{now():%Y%m%dT%H%M%S}"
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


def cmd_spawn(args, cfg):
    agent = require_agent(args)
    require_init()
    child = f"{agent}/{args.name}"
    with locked():
        s = replay()
        if s["agents"].get(agent, {}).get("parent"):
            raise Fail("sub-agents cannot spawn sub-agents")
        require(s, cfg, agent, "spawn")
        require_agent(argparse.Namespace(agent=child))
        if child in s["agents"] and not s["agents"][child]["retired"]:
            raise Fail(f"{child} already exists")
        live = [n for n, a in s["agents"].items() if a["parent"] == agent and not a["retired"]]
        if len(live) >= cfg["workflow"]["max_subagents"]:
            raise Fail(f"{agent} already has {len(live)} sub-agents (max {cfg['workflow']['max_subagents']}); retire one")
        ws = workspace(child)
        if ws.exists():
            shutil.move(ws, WORK / f".{ws.name}.bak-{now():%Y%m%dT%H%M%S}")
        WORK.mkdir(exist_ok=True)
        writable_copy(version_dir(s["accepted"]), ws)
        append("spawn", agent, child=child, version=s["accepted"], evals_per_hour=args.evals, task=args.task)
    s = replay()
    print(f"spawned {child} (workspace {ws.relative_to(ROOT)}/, caps: {', '.join(sorted(caps_of(s, cfg, child)))})")
    if args.launch:
        runtime = args.runtime or next((a.get("runtime") for a in cfg["agents"] if a.get("name") == agent), None)
        if not runtime:
            raise Fail("no runtime: pass --runtime or give the parent a runtime in the roster")
        tmux_open(args.session, child.replace("/", "--"), launch_command(cfg, child, runtime))
        print(f"launched in tmux session '{args.session}'")
    else:
        print("give this prompt to the sub-agent (a native subagent of your runtime, or a new process):\n")
        print(onboarding(cfg, s, child))


def cmd_retire(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        t = s["agents"].get(args.target)
        if not t or t["retired"]:
            raise Fail(f"no active agent {args.target}")
        if t["parent"] != agent and lease_holder(s, cfg) != agent:
            raise Fail("only the parent or the lease holder can retire an agent")
        if lease_holder(s, cfg) == args.target:
            raise Fail("hand the lease over first")
        append("retire", agent, target=args.target)
    print(f"retired {args.target}; its claims are released, its experiments stay in the ledger")


def cmd_assign(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        require_lease(s, cfg, agent)
        t = s["agents"].get(args.target)
        if not t or t["retired"] or t["parent"]:
            raise Fail(f"{args.target} is not an active top-level agent")
        r = cfg["roles"].get(args.role)
        if not r:
            raise Fail(f"unknown role {args.role!r}")
        if r["count"] and role_seats(s, args.role) >= r["count"] and t["role"] != args.role:
            raise Fail(f"role '{args.role}' is full ({r['count']} seats)")
        if args.target == agent and "accept" not in r["can"]:
            raise Fail("hand over first: `arpp handover <agent>`")
        append("assign", agent, target=args.target, role=args.role)
    print(f"{args.target} is now '{args.role}'")


def cmd_handover(args, cfg):
    """Swap roles with another agent and give them the lease."""
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        require_lease(s, cfg, agent)
        t = s["agents"].get(args.to)
        if not t or t["retired"] or t["parent"]:
            raise Fail(f"{args.to} is not an active top-level agent")
        mine, theirs = s["agents"][agent]["role"], t["role"]
        append("assign", agent, target=args.to, role=mine)
        append("assign", agent, target=agent, role=theirs)
        append("lease", agent, holder=args.to)
        append("msg", agent, to=args.to, text=f"you are now '{mine}' and hold the lease (read roles/{mine}.md)")
    print(f"{args.to} is now '{mine}' with the lease; {agent} is now '{theirs}'")


def cmd_claim(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        require(s, cfg, agent, "claim")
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
        if c["agent"] != agent and c["agent"] not in family(s, agent) and lease_holder(s, cfg) != agent:
            raise Fail(f"only {c['agent']} (or its parent, or the lease holder) can release '{args.area}'")
        append("unclaim", agent, area=args.area)
    print(f"released '{args.area}'")


def cmd_prereg(args, cfg):
    agent = require_agent(args)
    require_init()
    plan = {"area": args.area, "hypothesis": args.hypothesis, "evidence": args.evidence,
            "change": args.change, "criteria": args.criteria, "risks": args.risks,
            "tags": [norm_tag(t) for t in args.tags.split(",") if t.strip()]}
    with locked():
        s = replay()
        require(s, cfg, agent, "prereg")
        if args.exp in s["experiments"]:
            raise Fail(f"experiment {args.exp} exists; pick a new id")
        c = s["claims"].get(args.area)
        if c and c["agent"] not in family(s, agent):
            raise Fail(f"area '{args.area}' is claimed by {c['agent']}; coordinate first (arpp post --to {c['agent']})")
        plan["base"] = s["accepted"]
        append("prereg", agent, exp=args.exp, plan=plan)
    print(f"pre-registered {args.exp} on {plan['base']}. Now edit {workspace(agent).relative_to(ROOT)}/ "
          f"and run `arpp eval {args.exp}`.")
    if args.area not in known_areas(s):
        near = similar_areas(s, args.area)
        if near:
            print(f"⚠ new area '{args.area}' looks like existing {', '.join(near)}; reuse the existing name so "
                  "history stays together (pre-register again under it if so)")
    idx = Index(corpus(s, ("exp",)))
    text = ". ".join(x for x in (args.area, args.hypothesis, args.evidence, args.change, " ".join(plan["tags"])) if x)
    hits, _ = ranked(cfg, idx, [text], lambda d: True)
    sc = cfg["search"]
    similar = [h for h in hits if h["words"] >= sc["lexical_duplicate"] or
               (h["meaning"] or 0) >= sc["semantic_duplicate"]][:3]
    for h in similar:
        d = h["doc"]
        print(f"⚠ similar earlier work ({match_label(h)}): {d['id']} by {d['agent']} [{d['exp']['area']}] "
              f"{outcome(d['exp'])}\n    {d['exp']['hypothesis']}")
    if similar:
        print("  Read it (`arpp show <id>`) and make sure your mechanism is materially different.")
    warn_new_tags(s, plan["tags"])
    tags = known_tags(s)
    if not plan["tags"] and tags:
        related = Counter(t for h in hits[:8] for t in (h["doc"]["exp"].get("tags") or []))
        order = sorted(tags, key=lambda t: (-related[t], -tags[t]))[:12]
        print(f"⚠ no tags. Name the techniques so others can find this, reusing existing tags where they fit:\n"
              f"    arpp tag {args.exp} <tag,tag>      tags in use: {', '.join(order)}")
    elif not plan["tags"]:
        print(f"  tip: tag the techniques by name (`arpp tag {args.exp} simulated-annealing,2-opt`) so others find it")


def cmd_eval(args, cfg):
    agent = require_agent(args)
    require_init()
    ws = workspace(agent)
    fx, seeds = cfg["fixtures"]["dev"], cfg["fixtures"]["seeds"]
    with locked():
        s = replay()
        require(s, cfg, agent, "eval")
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
        if not ws.exists():
            raise Fail("no workspace: `arpp join`")
        budget_check(s, cfg, agent)
        me = s["agents"][agent]
        rev = 1 + sum(1 for x in s["evals"] if x["exp"] == args.exp and not x["holdout"])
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
        to = me["parent"] or lease_holder(s, cfg) or "<lease holder>"
        if to == agent:
            print(f"next: get a review if needed, then `arpp accept {args.exp}` (runs holdout)")
        else:
            print(f"next: `arpp handoff {args.exp} --to {to} \"<what changed and why>\"`")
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
        require(s, cfg, agent, "handoff")
        e = s["experiments"].get(args.exp)
        if not e:
            raise Fail(f"no experiment {args.exp}")
        author = s["agents"][e["agent"]]
        if e["agent"] != agent and author["parent"] != agent:
            raise Fail(f"{args.exp} is not yours or your sub-agent's")
        if not e["evals"]:
            raise Fail("evaluate before handing off")
        if s["agents"][agent]["parent"] and args.to != s["agents"][agent]["parent"]:
            raise Fail(f"sub-agents hand off to their parent ({s['agents'][agent]['parent']}), who forwards it")
        if args.to not in s["agents"]:
            raise Fail(f"no agent {args.to}")
        append("handoff", agent, exp=args.exp, to=args.to, text=args.text)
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
        if e["status"] in ("accepted", "rejected"):
            raise Fail(f"{args.exp} is already {e['status']}")
        append("review", agent, exp=args.exp, rev=e["evals"][-1]["rev"], verdict=args.verdict, text=args.text)
    print(f"{args.verdict} recorded on {args.exp} r{e['evals'][-1]['rev']}")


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
        tag = {"handoff": "HANDOFF", "review": "REVIEW"}.get(m["kind"], "to you" if m.get("to") else "all")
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
    require_init()
    with locked():
        s = replay()
        holder = lease_holder(s, cfg)
        if args.action == "show":
            print(f"lease holder: {holder or 'nobody (free)'}")
            return
        agent = require_agent(args)
        if args.action == "take":
            require(s, cfg, agent, "accept")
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
            if "accept" not in caps_of(s, cfg, args.to):
                raise Fail(f"{args.to} has no 'accept' capability; use `arpp handover {args.to}` to swap roles")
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
        parent = s["agents"][e["agent"]]["parent"]
        if parent and not any(h["agent"] == parent for h in e["handoffs"]):
            raise Fail(f"{args.exp} is by a sub-agent; its parent {parent} must review and hand it off first")
        approvals, objections = review_state(cfg, s, e, last["rev"])
        if objections and not args.override:
            raise Fail(f"changes requested by {', '.join(objections)} (see `arpp show {args.exp}`)")
        if cfg["review"]["required"] and len(approvals) < cfg["review"]["min_approvals"] and not args.override:
            raise Fail(f"review required: {len(approvals)}/{cfg['review']['min_approvals']} independent approvals "
                       f"on r{last['rev']}. Ask a reviewer: `arpp post --to <reviewer> \"please review {args.exp}\"`")
        budget_check(s, cfg, agent)
        append("eval_start", agent, exp=args.exp, holdout=True)
        base_v = s["accepted"]
    cand_dir = ROOT / last["candidate"]
    holdout, seeds = cfg["fixtures"]["holdout"], cfg["fixtures"]["seeds"]
    hold, hold_scores = None, {}
    if holdout:
        print(f"holdout: {args.exp} vs {base_v} on {len(holdout)} fixtures ...")
        hb = evaluate(cfg, version_dir(base_v), holdout, seeds)
        hc = evaluate(cfg, cand_dir, holdout, seeds)
        print(score_table(holdout, hb, hc))
        _, imp, worst = compare(cfg, hc, hb)
        hold = {"improvement": imp, "worst_fixture": worst, "errors": hc["errors"]}
        hold_scores = {"holdout_scores": hc["scores"], "holdout_base_scores": hb["scores"]}
    with locked():
        s = replay()
        if s["accepted"] != base_v:
            raise Fail("accepted version changed during holdout; re-run accept")
        if hold and (hold["errors"] or hold["improvement"] < -cfg["metric"]["holdout_tolerance"]):
            reason = "holdout errors" if hold["errors"] else f"holdout regressed {fmt(hold['improvement'], True)}"
            append("reject", agent, exp=args.exp, reason=reason, holdout=hold,
                   lesson="dev gain did not generalise to the holdout fixtures")
            print(f"REJECTED: {reason}. Recorded; the dev gain did not generalise.")
            return
        v = f"v{len(s['versions'])}"
        if version_dir(v).exists():  # left behind by an accept that was killed mid-snapshot
            shutil.rmtree(version_dir(v))
        h = snapshot(cand_dir, version_dir(v))
        append("accept", agent, exp=args.exp, version=v, hash=h, previous=base_v, author=e["agent"],
               dev_improvement=last["improvement"], holdout=hold, approvals=approvals, override=args.override,
               **hold_scores)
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
        mine = e["agent"] == agent or s["agents"][e["agent"]]["parent"] == agent
        if not mine and lease_holder(s, cfg) != agent:
            raise Fail("only the author, its parent or the lease holder can reject")
        if e["status"] in ("accepted", "rejected"):
            raise Fail(f"{args.exp} is already {e['status']}")
        append("reject", agent, exp=args.exp, reason=args.reason, lesson=args.lesson)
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


def cmd_roles(args, cfg):
    s = replay() if LEDGER.exists() else None
    for name, r in cfg["roles"].items():
        seats = f"{role_seats(s, name)}/{r['count'] or '∞'}" if s else (str(r["count"] or "∞"))
        members = ", ".join(n for n, a in (s or {"agents": {}})["agents"].items()
                            if a["role"] == name and not a["retired"] and not a["parent"])
        how = "self-join" if r["self_join"] else "assigned only"
        print(f"{name:<12} seats {seats:<6} {how:<14} can: {', '.join(r['can']) or '(read/post only)'}")
        if members:
            print(f"{'':<12} members: {members}")
    if cfg["agents"]:
        print("\nroster: " + ", ".join(f"{a['name']}={a['role']}/{a.get('runtime', '?')}" for a in cfg["agents"]))
    print(f"\nreview gate: {'required, ' + str(cfg['review']['min_approvals']) + ' approval(s)' if cfg['review']['required'] else 'optional'}")


def cmd_prompt(args, cfg):
    require_init()
    print(onboarding(cfg, replay(), args.name))


def cmd_launch(args, cfg):
    require_init()
    roster = [a for a in cfg["agents"] if not args.only or a["name"] in args.only]
    if not roster:
        raise Fail("no agents to launch: add [[agents]] entries (name, role, runtime) to research.toml")
    cmds = [(a["name"], launch_command(cfg, a["name"], a.get("runtime", "manual"))) for a in roster]
    if args.print:
        for name, c in cmds:
            print(f"# {name}\n{c}\n")
        return
    for name, c in cmds:
        tmux_open(args.session, name, c)
    print(f"launched {len(cmds)} agents in tmux session '{args.session}': tmux attach -t {args.session}")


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
        if s["agents"].get(agent, {}).get("retired"):
            continue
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
         f"- Review gate: {'required' if cfg['review']['required'] else 'optional'}",
         f"- Evaluations in the last hour: {used}/{cfg['budget']['evals_per_hour']} "
         f"(reserve {cfg['budget']['reserve']} for the lease holder)", "", "## Agents", ""]
    for a, info in sorted(s["agents"].items()):
        if info["retired"]:
            continue
        stale = "" if info["base"] == s["accepted"] else " — STALE, run `arpp rebase`"
        mine = [c for c, v in s["claims"].items() if v["agent"] == a]
        kind = f"sub-agent of {info['parent']}" if info["parent"] else info["role"]
        L.append(f"- {a} ({kind}): workspace on {info['base']}{stale}; claims: {', '.join(mine) or 'none'}")
    L += ["", "## Claimed areas", ""]
    L += [f"- {k}: {v['agent']} — {v['note']}" for k, v in sorted(s["claims"].items())] or ["- none"]
    L += ["", "## Open experiments", ""]
    open_ = [e for e in s["experiments"].values() if e["status"] not in ("accepted", "rejected")]
    for e in sorted(open_, key=lambda e: e["ts"]):
        last = e["evals"][-1] if e["evals"] else None
        res = f"{last['verdict']} {fmt(last['improvement'], True)}" if last else "not evaluated"
        rv = ""
        if last:
            ok, no = review_state(cfg, s, e, last["rev"])
            rv = f", reviews +{len(ok)}/-{len(no)}" if ok or no else ""
        L.append(f"- {e['id']} ({e['agent']}, {e['area']}): {e['status']} — {res}{rv} — {e['hypothesis']}")
    if not open_:
        L.append("- none")
    L += ["", "## Recent decisions", ""]
    L += [f"- {d['ts']} {d['agent']}: {decision_text(d)}" for d in s["decisions"][-10:]] or ["- none yet"]
    warn = rotation_warnings(s, cfg)
    if warn:
        L += ["", "## Rotate", ""] + [f"- {x}" for x in warn]
    if me:
        L += ["", f"## Unread for {me}: {len(inbox_lines(s, me))} (run `arpp inbox`)"]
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
    print(f"{'exp':<22}{'agent':<16}{'area':<16}{'status':<12}{'dev':>9}{'worst':>9}  hypothesis")
    for e in sorted(s["experiments"].values(), key=lambda e: e["ts"]):
        last = e["evals"][-1] if e["evals"] else {}
        print(f"{e['id'][:21]:<22}{e['agent'][:15]:<16}{e['area'][:15]:<16}{e['status']:<12}"
              f"{fmt(last.get('improvement'), True):>9}{fmt(last.get('worst_fixture'), True):>9}  {e['hypothesis'][:60]}")
    print("\nversions: " + ", ".join(f"{v['id']}<-{v['exp'] or 'baseline'}" for v in s["versions"].values())
          + f"   accepted: {s['accepted']}")


def cmd_show(args, cfg):
    require_init()
    s = replay()
    e = s["experiments"].get(args.exp)
    if not e:
        hits = [d["id"] for _, d in Index(corpus(s, ("exp",))).query(args.exp)[:3]]
        raise Fail(f"no experiment {args.exp}" + (f"; did you mean {', '.join(hits)}?" if hits else ""))
    print(json.dumps(e, indent=2) if args.json else experiment_md(cfg, s, e), end="" if not args.json else "\n")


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

    p = add("init", cmd_init, "snapshot target/ as v0, score the baseline; you become the lead")
    p.add_argument("--role", default="lead")
    p = add("join", cmd_join, "register and create your workspace from the accepted version")
    p.add_argument("--role", help="role to take (roster entries in research.toml win)")
    p.add_argument("--reset", action="store_true", help="replace your workspace with the accepted version")
    add("rebase", cmd_rebase, "re-apply your workspace changes onto the current accepted version")
    add("status", cmd_status, "print and regenerate CHECKPOINT.md")
    add("log", cmd_log, "table of every experiment, including failures")
    add("roles", cmd_roles, "roles, seats, permissions, roster and review gate")
    p = add("show", cmd_show, "full record of one experiment")
    p.add_argument("exp")
    p.add_argument("--json", action="store_true")
    p = add("search", cmd_search, "ranked search over experiments, lessons, reviews and messages")
    p.add_argument("query", nargs="*", default=[], help="one or more phrasings; results are merged")
    p.add_argument("--wide", action="store_true", help="more, looser results (default limit 30)")
    p.add_argument("--area")
    p.add_argument("--agent")
    p.add_argument("--status", help="e.g. rejected, accepted, promising")
    p.add_argument("--tag")
    p.add_argument("--fixture", help="only experiments that moved this fixture noticeably")
    p.add_argument("--since", help="ISO timestamp, e.g. 2026-10-28")
    p.add_argument("--experiments", action="store_true", help="skip messages")
    p.add_argument("--limit", type=int, default=0)
    p = add("brief", cmd_brief, "everything known about one area: claims, accepted, failures + lessons, messages")
    p.add_argument("area")
    p = add("fixture", cmd_fixture, "one fixture's score by version and the experiments that moved it")
    p.add_argument("name")
    add("areas", cmd_areas, "every research area with counts and claims")
    add("tags", cmd_tags, "every tag in use, most common first")
    p = add("tag", cmd_tag, "add tags to an experiment (author, parent or lead)")
    p.add_argument("exp")
    p.add_argument("tags", help="comma-separated")
    p = add("diff", cmd_diff, "diff of an experiment's latest candidate against its base")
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
    p.add_argument("--tags", default="", help="comma-separated, e.g. 'construction,speed'")
    p = add("eval", cmd_eval, "snapshot your workspace and score it against the accepted version")
    p.add_argument("exp")
    p = add("handoff", cmd_handoff, "pass an evaluated experiment to the lead (sub-agents: to their parent)")
    p.add_argument("exp")
    p.add_argument("--to", required=True)
    p.add_argument("text")
    p = add("review", cmd_review, "reviewer: approve or request changes on someone else's experiment")
    p.add_argument("exp")
    p.add_argument("verdict", choices=["approve", "changes"])
    p.add_argument("text")
    p = add("post", cmd_post, "message everyone (or --to one agent)")
    p.add_argument("text")
    p.add_argument("--to")
    p = add("inbox", cmd_inbox, "unread messages, handoffs, reviews and decisions")
    p.add_argument("--all", action="store_true")
    p = add("spawn", cmd_spawn, "create a sub-agent <you>/<name> with its own workspace and budget")
    p.add_argument("name")
    p.add_argument("--task", default="", help="what the sub-agent should do")
    p.add_argument("--evals", type=int, default=0, help="its evals per hour (counted against your budget too)")
    p.add_argument("--launch", action="store_true", help="start it in tmux with your runtime")
    p.add_argument("--runtime", help="runtime from [runtimes] (default: your roster runtime)")
    p.add_argument("--session", default="arpp")
    p = add("retire", cmd_retire, "stop a sub-agent (parent) or any agent (lease holder)")
    p.add_argument("target")
    p = add("lease", cmd_lease, "show | take | renew | give <agent> | release")
    p.add_argument("action", nargs="?", default="show", choices=["show", "take", "renew", "give", "release"])
    p.add_argument("to", nargs="?")
    p = add("assign", cmd_assign, "lease holder: change an agent's role")
    p.add_argument("target")
    p.add_argument("role")
    p = add("handover", cmd_handover, "lease holder: swap roles with another agent and give them the lease")
    p.add_argument("to")
    p = add("accept", cmd_accept, "lease holder: review gate + holdout check, then adopt as the next version")
    p.add_argument("exp")
    p.add_argument("--override", help="bypass verdict/review gates, recording why")
    p = add("reject", cmd_reject, "close an experiment as failed, with the reason and the lesson")
    p.add_argument("exp")
    p.add_argument("reason", help="what happened")
    p.add_argument("--lesson", required=True, help="one line others should know before trying something similar")
    p = add("rollback", cmd_rollback, "lease holder: return to an earlier version")
    p.add_argument("reason")
    p.add_argument("--version")
    p = add("prompt", cmd_prompt, "print the onboarding prompt for an agent (paste into any runtime)")
    p.add_argument("name")
    p = add("launch", cmd_launch, "start the [[agents]] roster in tmux, one window per agent")
    p.add_argument("--only", nargs="*", help="launch only these names")
    p.add_argument("--print", action="store_true", help="print the commands instead of running them")
    p.add_argument("--session", default="arpp")

    args = ap.parse_args(argv)
    try:
        cfg = load_config()
        before = LEDGER.stat().st_size if LEDGER.exists() else 0
        try:
            args.fn(args, cfg)
        finally:
            if LEDGER.exists() and LEDGER.stat().st_size != before and views_affected(before):
                with locked():
                    refresh_views(cfg)
    except Fail as e:
        print(f"arpp: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
