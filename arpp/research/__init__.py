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

__all__ = ["accept_check", "redundant", "register", "area_sections", "pages", "search_keep", "show", "status_now",
           "status_sections", "task_sections"]   # the profile hooks the core calls (see core/profile.py)

NAME = "research"
ORG = "a multi-agent research org"
UNIT = "experiment"
TEXT_FIELDS = ("evidence", "hypothesis", "change", "criteria", "risks")
START, CHECK = "prereg", "eval"
GUIDE = Path(__file__).with_name("guide")
NEEDS = {"prereg": {"prereg"}, "combine": {"prereg"}, "eval": {"eval"}}
SESSION = ("Each session takes one experiment to a handoff, acceptance or rejection: continue your open "
           "experiment if it still needs work, otherwise start the next one (or an open idea). Write "
           "down ideas you did not get to with `arpp idea`, then end the session: a "
           "fresh one starts automatically with your status, so nothing is lost and your context stays "
           "small.")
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
    return f"Re-check it on top: `arpp combine {exp_id}-on-{accepted} {exp_id}`."


def verdict_class(verdict):
    return "good" if verdict == "promising" else "bad"


def on_init(cfg, version):
    print("scoring baseline on dev fixtures ...")
    base = evaluate(cfg, version_dir(version), cfg["fixtures"]["dev"], cfg["fixtures"]["seeds"])
    if base["errors"]:
        print("BASELINE ERRORS (fix the evaluator before starting agents):\n  " + "\n  ".join(base["errors"]))
    else:
        print(score_table(cfg["fixtures"]["dev"], [(version, base)]))


def after_accept(cfg, agent, e, version, previous):
    auto_recheck(cfg, agent, e["id"], version, previous)
