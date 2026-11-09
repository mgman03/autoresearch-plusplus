"""Starting and checking work, the parts every profile shares: registering a plan (which
claims its area), resetting the author's workspace, the check budget, tidying what agents
write, snapshotting a candidate, and merging one piece of work's change into another tree."""
import datetime as dt
import re
import shutil
from collections import Counter

from . import history, profile
from .ledger import append, locked
from .paths import CANDIDATES, ROOT
from .permissions import require
from .state import CLOSED, family, last_eval, lease_holder, live_claims, replay, result_text
from .text import learn, run_together, tidy
from .util import Fail, now, parse_iso
from .workspace import (candidate_dir, fresh_workspace, merge_change, rel_path, snapshot, tree_hash, unresolved_conflicts,
                        version_dir, workspace)

MAX_PARENTS = 4      # pieces of work merged into one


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
        source = check_parents(s, [start_from])[0][0] if start_from else None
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
        conflicts = merge_parent(ws, source)
        print(f"merged {source['id']}'s change" + ("" if not conflicts else
              f" WITH CONFLICTS in {', '.join(conflicts)}: resolve the <<<<<<< markers"))
    append("rebase", agent, version=s["accepted"], from_version=me["base"], reset=True)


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


def learn_project_vocabulary():
    """Teach the splitter names agents already write as separate words, and the identifiers in
    the accepted version's code (kept whole), so 'Rythopening' -> 'Ryth opening'."""
    s = replay()
    texts = [m.get("text", "") for m in s["messages"]]
    for e in s["experiments"].values():
        texts += [e.get(k) or "" for k in ("hypothesis", "title", "evidence", "description", "change", "lesson")]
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
        if e["status"] != "handed-off" and e.get("class") != "good":
            warnings.append(f"⚠ {pid} is '{e['status']}' on its own; it may still help in combination")
        parents.append(e)
    return parents, warnings


def merge_parent(ws, e):
    """Merge experiment e's change into ws. Returns the files left with conflict markers."""
    last = last_eval(e)
    return merge_change(ws, version_dir(last["base"]), candidate_dir(last["candidate"]), e["id"])[1]


def build_workspace(ws, version, parents):
    """Fresh copy of `version` at ws with every parent's change merged in, in order.
    Returns (backup of the old ws or None, [(parent id, files with conflicts)])."""
    old = fresh_workspace(ws, version)
    return old, [(e["id"], merge_parent(ws, e)) for e in parents]



def revisions_used(e):
    """Checks that changed the work. Re-checking the same change on a newer version (after a
    rebase, or by accept's merge queue) doesn't use up a revision."""
    from .permissions import same_change
    evs = e["evals"]
    return sum(1 for i, ev in enumerate(evs) if not ev.get("refreshed_from")
               and not (i and same_change(e, evs[i - 1]["rev"], ev["rev"])))


def start_check(cfg, agent, exp_id, revise="start a new piece of work"):
    """Everything before a profile checks a piece of work: it must be the caller's and open,
    within its revisions and the budget, with no merge conflicts left. The workspace is
    snapshotted (immutable) and committed to the history. Returns (state, item, snapshot path,
    content hash, revision, base version)."""
    with locked():
        s = replay()
        require(s, cfg, agent, "eval")
        e = s["experiments"].get(exp_id)
        if not e:
            raise Fail(f"no plan for {exp_id}: run `arpp {profile.get(cfg).START}` first (plan before results)")
        if e["agent"] != agent:
            raise Fail(f"{exp_id} belongs to {e['agent']}")
        if e["status"] in CLOSED:
            raise Fail(f"{exp_id} is closed ({e['status']}); start a new one")
        if revisions_used(e) >= cfg["budget"]["evals_per_experiment"]:
            raise Fail(f"{exp_id} used its {cfg['budget']['evals_per_experiment']} revisions. Reject it or {revise}.")
        ws = ROOT / e["workspace"] if e.get("workspace") else workspace(agent)
        if not ws.exists():
            raise Fail(f"no workspace for {agent}: the human adds agents with `arpp launch` or `arpp join`")
        conflicts = unresolved_conflicts(ws)
        if conflicts:
            raise Fail(f"{', '.join(conflicts)} still hold merge conflict markers (<<<<<<< / >>>>>>>); "
                       "resolve them first")
        budget_check(s, cfg, agent)
        base_v = e["base"] if e.get("workspace") else s["agents"][agent]["base"]
        rev = 1 + sum(1 for x in s["evals"] if x["exp"] == exp_id and not x["holdout"])
        snap = CANDIDATES / f"{exp_id}-r{rev}"
        CANDIDATES.mkdir(parents=True, exist_ok=True)
        h = snapshot(ws, snap)
        summary = next((e[k] for k in ("hypothesis", "title") if e.get(k)), "")
        commit = history.record_candidate(snap.name, snap, base_v, f"{exp_id} r{rev}: {summary}", agent, exp=exp_id)
        append("eval_start", agent, exp=exp_id, rev=rev, commit=commit)
    return s, e, snap, h, rev, base_v


def refresh(cfg, agent, e, version):
    """accept's merge queue: merge e's checked change onto `version` and run the profile's check
    on the result, recorded as a new revision. Raises if the change conflicts or the check fails;
    the author then has to bring it up to date by hand."""
    import tempfile
    from pathlib import Path
    prof = profile.get(cfg)
    last = last_eval(e)
    with locked():
        s = replay()
        rev = 1 + sum(1 for x in s["evals"] if x["exp"] == e["id"] and not x["holdout"])
        snap = CANDIDATES / f"{e['id']}-r{rev}"
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp) / "tree"
            shutil.copytree(version_dir(version), tree)
            for p in tree.rglob("*"):
                p.chmod(p.stat().st_mode | 0o200)
            _, conflicts = merge_change(tree, version_dir(last["base"]), candidate_dir(last["candidate"]), e["id"])
            if conflicts:
                raise Fail(f"{e['id']} conflicts with {version} in {', '.join(conflicts)}, so it can't be brought up "
                           f"to date automatically; its author must: " + prof.stale_hint(e["id"], version))
            CANDIDATES.mkdir(parents=True, exist_ok=True)
            h = snapshot(tree, snap)
        commit = history.record_candidate(snap.name, snap, version, f"{e['id']} r{rev}: r{last['rev']} merged onto "
                                          f"{version}", agent, exp=e["id"])
        append("eval_start", agent, exp=e["id"], rev=rev, commit=commit)
    print(f"{e['id']} is based on {last['base']}; merged it onto {version} cleanly as r{rev}, checking ...")
    data = prof.check_tree(cfg, snap, f"{e['id']}-r{rev}", version)
    with locked():
        append("eval_done", agent, exp=e["id"], rev=rev, candidate=str(rel_path(snap)), hash=h, base=version,
               refreshed_from=last["rev"], **data)
    if data["class"] != "good":
        raise Fail(f"merged onto {version}, {e['id']} fails its check ({data['verdict']} {result_text(data)}); its "
                   f"author must fix it: "
                   + prof.stale_hint(e["id"], version))
    print(f"r{rev}: {data['verdict']} ({result_text(data)})")
