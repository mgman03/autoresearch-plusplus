"""The tasks profile: a team of agents working through a backlog of software tasks.

Anyone files tasks (`task`). An agent takes one (`start`, which claims its area), changes the
code in its workspace and runs the project's check command on it (`check`: the tests). A
passing task is handed to the lead, reviewed, and accepted as the next version; a rejected
one goes back on the backlog. When another task is accepted first, `rebase` brings yours up
to date. There are no scores, holdout or combinations: the tests and the reviewers decide.
"""
from pathlib import Path

from .commands import check_tree, register

__all__ = ["check_tree", "register"]   # the profile hooks the core calls (see core/profile.py)

NAME = "tasks"
ORG = "a multi-agent software team"
UNIT = "task"
TEXT_FIELDS = ("title", "description", "acceptance")
START, CHECK, TAKE = "start", "check", "--task"
GUIDE = Path(__file__).with_name("guide")
NEEDS = {"start": {"prereg"}, "check": {"eval"}, "rebase": {"prereg"}}
OPEN = {"task"}
ROLES = {
    "lead": {"count": 1, "can": ["prereg", "eval", "handoff", "review", "spawn", "accept"], "self_join": False},
    "developer": {"count": 0, "can": ["prereg", "eval", "handoff", "spawn"], "self_join": True},
    "reviewer": {"count": 0, "can": ["review"], "self_join": True},
}
SESSION = ("Each session takes one task to a handoff or a rejection: continue your open task if it still "
           "needs work, otherwise start the next one from the backlog. File follow-up work you noticed "
           "with `arpp task`, then end the session: a fresh one starts automatically with your status.")
DEFAULTS = {
    "check": {"command": "python3 -m unittest discover -q", "timeout_s": 300},
    "budget": {"evals_per_experiment": 6},
    "workflow": {"default_role": "developer"},
}


def validate(cfg):
    from ..core.util import Fail
    if not cfg["check"]["command"].strip():
        raise Fail("[check] command must say how to test the code, e.g. \"python3 -m pytest -q\"")


def stale_hint(exp_id, accepted):
    return (f"bring it up to date: `arpp rebase {exp_id}`, then `arpp check {exp_id}` again (accept does this "
            f"itself when the change merges cleanly).")


def on_init(cfg, version):
    from ..core.workspace import version_dir
    from .commands import run_check
    ok, result, _ = run_check(cfg, version_dir(version))
    print(f"check on {version}: {'passing' if ok else 'FAILING'} ({result})"
          + ("" if ok else "\n  agents will start from a failing check; fix it first if that is not intended"))
