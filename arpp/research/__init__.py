"""The research profile: experiments scored against fixtures.

Each piece of work is an experiment: a pre-registered hypothesis (`prereg`), scored against
the accepted version on dev fixtures (`eval`), handed to the lead, and accepted only if it
also holds on holdout fixtures nobody iterated on. Results in different areas can be merged
and must beat every parent (`combine`). See the README for the full story.
"""
from pathlib import Path

from ..core.workspace import version_dir
from .accept import accept_check, redundant
from .commands import register
from .experiments import auto_recheck
from .reports import area_sections, pages, search_keep, show, status_now, status_sections, task_sections
from .evaluation import evaluate, score_table

__all__ = ["check_tree", "accept_check", "redundant", "register", "next_start", "next_observe", "area_sections", "pages", "search_keep", "show", "status_now",
           "status_sections", "task_sections"]   # the profile hooks the core calls (see core/profile.py)

NAME = "research"
ORG = "a multi-agent research org"
UNIT = "experiment"
TEXT_FIELDS = ("evidence", "hypothesis", "change", "criteria", "risks")
START, CHECK = "prereg", "eval"
GUIDE = Path(__file__).with_name("guide")
NEEDS = {"prereg": {"prereg"}, "combine": {"prereg"}, "eval": {"eval"}}
SESSION = ("Start with `arpp next`: it says what needs you (a review, an accept, your experiment) or where to "
           "look for a new one. Each session takes one experiment to a handoff, acceptance or rejection. Write "
           "down ideas you did not get to with `arpp idea`, then end the session: a "
           "fresh one starts automatically with your status, so nothing is lost and your context stays "
           "small.")
SESSION_PLAIN = ("Start with `arpp next`. Each session takes one piece of work to its end. Then end the session: a fresh one "
                 "starts automatically, so your context stays small.")
DEFAULTS = {
    "goal": {"evaluate": "python3 evaluate.py", "timeout_s": 900},
    "metric": {"name": "score", "direction": "maximize", "min_improvement": 0.005,
               "max_fixture_regression": 0.02, "holdout_tolerance": 0.0, "parent_fixture_regression": 0.02},
    "fixtures": {"dev": [], "holdout": [], "seeds": [0]},
    "workflow": {"auto_combine": False, "auto_combine_max": 2, "combine_smoke": True},
}


def validate(cfg):
    from ..core.util import Fail
    if cfg["metric"]["direction"] not in ("minimize", "maximize"):
        raise Fail("metric.direction must be 'minimize' or 'maximize'")
    if not cfg["fixtures"]["dev"]:
        raise Fail("fixtures.dev must list at least one fixture")


def stale_hint(exp_id, accepted):
    return (f"It conflicts with {accepted}: re-implement it on top, or `arpp combine {exp_id}-on-{accepted} {exp_id}` "
            f"and resolve the markers (accept merges and re-scores work that merges cleanly by itself).")


def check_tree(cfg, tree, name, base):
    """accept's merge queue for research: score a stale result merged onto the accepted version
    against that version, as eval does. Only a promising verdict lets the accept go on."""
    from .evaluation import compare
    fx, seeds = cfg["fixtures"]["dev"], cfg["fixtures"]["seeds"]
    b, c = evaluate(cfg, version_dir(base), fx, seeds), evaluate(cfg, tree, fx, seeds)
    verdict, imp, worst = compare(cfg, c, b)
    print(score_table(fx, [(base, b), ("merged", c)]))
    return {"verdict": verdict, "class": verdict_class(verdict), "improvement": imp, "worst_fixture": worst,
            "scores": c["scores"], "base_scores": b["scores"], "errors": c["errors"]}


def verdict_class(verdict):
    return "good" if verdict == "promising" else "bad"


def on_init(cfg, version):
    print("scoring baseline on dev fixtures ...")
    base = evaluate(cfg, version_dir(version), cfg["fixtures"]["dev"], cfg["fixtures"]["seeds"])
    if base["errors"]:
        print("BASELINE ERRORS (fix the evaluator before starting agents):\n  " + "\n  ".join(base["errors"]))
    else:
        print(score_table(cfg["fixtures"]["dev"], [(version, base)]))


def next_start(cfg, s, agent):
    """`arpp next` for a researcher with nothing in progress. An experiment needs a hypothesis,
    so it isn't started for you: this says where the accepted version is weakest, which ideas
    are open and which areas are free."""
    from ..core.reports import area_overview, idea_lines
    from ..core.state import live_claims, open_ideas
    if not cfg["workflow"]["experiments"]:
        return f"NEXT for {agent}: " + (" ".join(cfg["goal"].get("next", "").split()) or "follow program.md.")
    base = evaluate(cfg, version_dir(s["accepted"]), cfg["fixtures"]["dev"], cfg["fixtures"]["seeds"])
    sign = 1 if cfg["metric"]["direction"] == "maximize" else -1
    weakest = sorted(base["scores"].items(), key=lambda kv: sign * kv[1])[:3]
    claimed = live_claims(s, cfg)
    ideas = sorted(open_ideas(s, cfg).values(), key=lambda i: i["ts"], reverse=True)[:3]
    L = [f"NEXT for {agent}: plan a new experiment on {s['accepted']}.",
         "  weakest dev fixtures: " + ", ".join(f"{f} ({v:.4g})" for f, v in weakest)]
    if cfg["goal"].get("next"):                        # the project's own word on what to do first
        L.insert(1, "  " + " ".join(cfg["goal"]["next"].split()))
    if claimed:
        L.append("  areas in use (pick another): " + ", ".join(f"{a} ({c['agent']})" for a, c in claimed.items()))
    if ideas:
        L += ["  open ideas:"] + [f"  {x}" for x in idea_lines(ideas)]
    L += ["What has been tried, by area:"] + [f"  {x}" for x in area_overview(cfg, s)[:12]] or []
    return "\n".join(L + ["", ("For an experiment" if cfg["goal"].get("next") else "Do") + ": find a real failure on a weak fixture, then "
                               "`arpp prereg <you>-<mechanism> --area ... "
                               "--tags ... --hypothesis ... --criteria ...` (add `--idea <n>` to take an open idea)."])


def next_observe(cfg, s, agent):
    """`arpp next` for an analyst: where the accepted version is weakest and what failed lately."""
    from ..core.state import failed
    base = evaluate(cfg, version_dir(s["accepted"]), cfg["fixtures"]["dev"], cfg["fixtures"]["seeds"])
    sign = 1 if cfg["metric"]["direction"] == "maximize" else -1
    weakest = sorted(base["scores"].items(), key=lambda kv: sign * kv[1])[:3]
    bad = sorted((e for e in s["experiments"].values() if failed(e)), key=lambda e: e["ts"])[-5:]
    L = [f"NEXT for {agent}: find out why {s['accepted']} fails where it is weakest.",
         "  weakest dev fixtures: " + ", ".join(f"{f} ({v:.4g}; `arpp show {f}`)" for f, v in weakest)]
    if bad:
        L += ["  recent failures:"] + [f"    {e['id']}: {(e.get('lesson') or e.get('auto_lesson') or e['status'])[:110]}"
                                       for e in bad]
    return "\n".join(L + ["", "Do: study the accepted version on those fixtures (tools in tools/, notes in your scratch "
                               "folder). Publish what you find with `arpp post \"<observation + evidence>\"`, and record "
                               "fixes worth trying as `arpp idea \"<what to try>\" --why \"<evidence>\"`."])


def after_accept(cfg, agent, e, version, previous):
    auto_recheck(cfg, agent, e["id"], version, previous)
