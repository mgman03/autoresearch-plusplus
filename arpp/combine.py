"""Combining experiments: merging their changes, judging whether they stack, suggesting pairs.

A combination is an ordinary experiment with `parents`. Its workspace is the accepted
version with each parent's change (its candidate minus the version it was built on)
merged in, file by file, with a three-way merge. It only counts as promising if it beats the accepted version AND every
parent on its own; otherwise the verdict is `no-synergy` and the lesson is recorded.
"""
import ast
import re
from itertools import combinations

from .evaluation import rel
from .search import norm_area
from .paths import ROOT
from .state import COMBINABLE, last_eval
from .util import Fail, fmt
from .workspace import fresh_workspace, merge_change, tree_diff, version_dir

MAX_PARENTS = 4


def parent_patch(e):
    last = last_eval(e)
    return tree_diff(version_dir(last["base"]), ROOT / last["candidate"])


def check_parents(s, ids):
    """The parent experiments, validated. Returns (experiments, warnings)."""
    if not ids or len(ids) > MAX_PARENTS:
        raise Fail(f"combine 1 to {MAX_PARENTS} experiments")
    if len(set(ids)) != len(ids):
        raise Fail("each experiment can only be combined once")
    parents, warnings = [], []
    for pid in ids:
        e = s["experiments"].get(pid)
        if not e:
            raise Fail(f"no experiment {pid}")
        last = last_eval(e)
        if not last or last["verdict"] == "invalid":
            raise Fail(f"{pid} has no valid evaluated candidate to combine")
        if e["status"] == "accepted":
            raise Fail(f"{pid} is already accepted, so its change is part of the accepted version")
        if e["status"] == "superseded":
            raise Fail(f"{pid} was superseded by {e['superseded_by']}; combine that instead")
        if e["status"] not in COMBINABLE:
            warnings.append(f"⚠ {pid} is '{e['status']}' on its own; it may still help in combination")
        parents.append(e)
    return parents, warnings


def merge_parent(ws, e):
    """Merge experiment e's change into ws. Returns the files left with conflict markers."""
    last = last_eval(e)
    return merge_change(ws, version_dir(last["base"]), ROOT / last["candidate"], e["id"])[1]


def build_workspace(ws, version, parents):
    """Fresh copy of `version` at ws with every parent's change merged in, in order.
    Returns (backup of the old ws or None, [(parent id, files with conflicts)])."""
    old = fresh_workspace(ws, version)
    return old, [(e["id"], merge_parent(ws, e)) for e in parents]


def combination_plan(cfg, s, parents, area=None, hypothesis=None, criteria=None, tags=()):
    m = cfg["metric"]
    areas = {e["area"] for e in parents}
    ids = " + ".join(e["id"] for e in parents)
    return {
        "area": norm_area(area) if area else (areas.pop() if len(areas) == 1 else "combination"),
        "hypothesis": hypothesis or f"Combining {ids} stacks their gains: "
                      + "; ".join(e["hypothesis"] for e in parents),
        "evidence": "parents: " + ", ".join(f"{e['id']} ({e['area']}, {e['status']} "
                                            f"{fmt(last_eval(e)['improvement'], True)})" for e in parents),
        "change": f"apply the changes of {ids} on top of {s['accepted']}",
        "criteria": criteria or (f"beats {s['accepted']} and each parent alone by >= {m['min_improvement']:.1%} "
                                 f"on the dev mean; no fixture worse than {s['accepted']} by more than "
                                 f"{m['max_fixture_regression']:.1%}"),
        "risks": "the changes may interact or conflict",
        "tags": sorted({t for e in parents for t in (e.get("tags") or [])} | set(tags)),
        "parents": [e["id"] for e in parents],
    }


def changed_lines(patch):
    """{file: set of line numbers in the old version touched by the patch} (insertions count
    as touching the line they are inserted before)."""
    out, path, old = {}, None, 0
    for line in patch.splitlines():
        if line.startswith("--- "):
            path = None
        elif line.startswith("+++ "):
            path = line[4:].split("\t")[0].split("/", 1)[-1]
            out.setdefault(path, set())
        elif line.startswith("@@"):
            old = int(re.match(r"@@ -(\d+)", line).group(1))
        elif path is not None and line[:1] == "-":
            out[path].add(old)
            old += 1
        elif path is not None and line[:1] == "+":
            out[path].add(old)
        elif path is not None and line[:1] == " ":
            old += 1
    return out


def functions_touched(source, lines):
    """Names of the functions/classes (innermost) whose bodies contain any of `lines`."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    spans = [(n.lineno, n.end_lineno, n.name) for n in ast.walk(tree)
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    names = set()
    for ln in lines:
        inside = [s for s in spans if s[0] <= ln <= s[1]]
        names.add(min(inside, key=lambda s: s[1] - s[0])[2] + "()" if inside else "module level")
    return names


def overlaps(parents):
    """Places changed by more than one parent: [(file, what, [parent ids])]. Changes that merge
    cleanly can still clash here, so these deserve a look before spending an evaluation."""
    touched = {}
    for e in parents:
        base = version_dir(last_eval(e)["base"])
        for path, lines in changed_lines(parent_patch(e)).items():
            src = base / path
            if path.endswith(".py") and src.exists():
                where = functions_touched(src.read_text(), lines)
            else:
                where = {"(file)"}
            for w in where:
                touched.setdefault((path, w), []).append(e["id"])
    return [(path, w, ids) for (path, w), ids in sorted(touched.items()) if len(ids) > 1]


def parent_fixture_regression(cfg, cand, parent_results):
    """The combination's worst fixture compared with the best parent on that fixture:
    (fixture, parent id, relative change). Negative = the combination lost ground."""
    sign = 1 if cfg["metric"]["direction"] == "maximize" else -1
    worst = None
    for f, c in cand["scores"].items():
        scored = [(pid, r["scores"][f]) for pid, r in parent_results.items() if f in r["scores"]]
        if not scored:
            continue
        pid, best = max(scored, key=lambda x: sign * x[1])
        change = rel(cfg, c, best)
        if worst is None or change < worst[2]:
            worst = (f, pid, change)
    return worst


def synergy(cfg, cand, parent_results):
    """Compare a combination with its best parent: (parent id, parent mean, gain). Positive = better."""
    sign = 1 if cfg["metric"]["direction"] == "maximize" else -1
    pid, best = max(parent_results.items(), key=lambda kv: sign * kv[1]["mean"])
    return pid, best["mean"], rel(cfg, cand["mean"], best["mean"])


def no_synergy_lesson(parent_ids, best_id, cand_mean, best_mean, gain):
    return (f"{' + '.join(parent_ids)} don't stack: combined {fmt(cand_mean)} vs {best_id} alone "
            f"{fmt(best_mean)} ({fmt(gain, True)})")


# ---------------------------------------------------------------- suggestions

def fixture_gains(cfg, e):
    last = last_eval(e)
    base = last.get("base_scores") or {}
    return {f: rel(cfg, c, base[f]) for f, c in (last.get("scores") or {}).items() if f in base}


def already_combined(s, ids):
    return any(set(ids) <= set(e.get("parents") or []) for e in s["experiments"].values())


def suggestions(cfg, s, limit=5):
    """Combination candidates: complementary open pairs, and stale results worth re-checking."""
    open_ = [e for e in s["experiments"].values() if e["status"] in COMBINABLE and last_eval(e)]
    pairs = []
    for a, b in combinations(sorted(open_, key=lambda e: e["ts"]), 2):
        if a["id"] in (b.get("parents") or []) or b["id"] in (a.get("parents") or []):
            continue
        if already_combined(s, [a["id"], b["id"]]):
            continue
        ga, gb = fixture_gains(cfg, a), fixture_gains(cfg, b)
        shared = set(ga) & set(gb)
        if not shared:
            continue
        mean = lambda g: sum(g[f] for f in shared) / len(shared)
        best_of_each = sum(max(ga[f], gb[f]) for f in shared) / len(shared)
        complement = best_of_each - max(mean(ga), mean(gb))
        pairs.append({"ids": [a["id"], b["id"]], "complement": complement, "total": mean(ga) + mean(gb),
                      "areas": [a["area"], b["area"]],
                      "wins": {f for f in shared if ga[f] > gb[f]}, "losses": {f for f in shared if gb[f] > ga[f]}})
    pairs.sort(key=lambda p: (-p["complement"], p["areas"][0] == p["areas"][1], -p["total"]))
    rechecks = []
    for e in open_:
        if last_eval(e)["base"] != s["accepted"] and not any(
                s["experiments"][c].get("base") == s["accepted"] for c in e["children"]):
            rechecks.append(e)
    rechecks.sort(key=lambda e: -(last_eval(e)["improvement"] or 0))
    return pairs[:limit], rechecks[:limit]


def suggestion_lines(s, pairs, rechecks):
    lines = []
    for p in pairs:
        a, b = p["ids"]
        why = (f"{a} is better on {len(p['wins'])} fixture(s), {b} on {len(p['losses'])}"
               if p["complement"] > 0 else "both improve the same fixtures")
        lines.append(f"- combine {a} + {b} ({p['areas'][0]} / {p['areas'][1]}; {why}): "
                     f"`arpp combine {a}+{b} {a} {b}`")
    for e in rechecks:
        lines.append(f"- re-check {e['id']} on {s['accepted']} (it was measured on {last_eval(e)['base']}): "
                     f"`arpp combine {e['id']}-on-{s['accepted']} {e['id']}`")
    return lines
