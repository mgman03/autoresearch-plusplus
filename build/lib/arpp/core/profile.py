"""The workflow a project runs on top of the core, chosen by `[project] kind` in arpp.toml.

The core knows agents, roles, claims, plans, checks, reviews, handoffs, accepted versions,
messages, ideas and search, but not what makes a piece of work good. A profile supplies that:
its own commands (how work is planned and checked), when a checked result may be accepted,
and what extra the status and the pages show. Two ship with arpp:

    research   experiments scored against fixtures; holdout at accept; combining results
    tasks      a backlog of tasks; a task is done when its check command passes and a
               reviewer approves

A profile is a module that defines the attributes of Profile below (module-level names).
"""
import importlib

from .util import Fail

KINDS = {"research": "arpp.research", "tasks": "arpp.tasks"}


class Profile:
    """What the core expects from a profile. The defaults are the plainest choices."""
    NAME = ""
    ORG = "a multi-agent team"                # how the onboarding prompt names the project
    UNIT = "task"                             # what one piece of work is called
    DEFAULTS = {}                             # extra config sections and their defaults
    TEXT_FIELDS = ("title",)                  # plan fields that describe the work (search, pages)
    START = "prereg"                          # the command that starts a piece of work
    CHECK = "eval"                            # the command that checks it
    GUIDE = None                              # directory of `arpp help <topic>` pages
    SESSION = ""                              # one-session instruction for `launch --loop`
    NEEDS = {}                                # profile command -> capabilities, for `help`
    OPEN = set()                              # profile commands every agent may run
    TAKE = "--idea"                           # the START flag that takes up an idea or backlog item
    ROLES = None                              # default roles {name: {count, can, self_join}}

    @staticmethod
    def stale_hint(exp_id, accepted): return f"bring it up to date with {accepted} first"
    @staticmethod
    def next_start(cfg, s, agent): return None   # `arpp next` with nothing else to do: new work, or None
    @staticmethod
    def next_observe(cfg, s, agent): return None  # the same for roles that can't start work (analysts)
    @staticmethod
    def next_plan(cfg, s, agent): return None     # the same for an idle lead: plan more work
    check_tree = None                         # (cfg, tree, name, base version) -> eval_done data; if set, accept merges
                                              # stale work onto the accepted version and re-checks it

    @staticmethod
    def validate(cfg): ...
    @staticmethod
    def register(add): ...                    # add the profile's commands
    @staticmethod
    def verdict_class(verdict): return "good" if verdict == "passing" else "bad"
    @staticmethod
    def on_init(cfg, version): ...            # after `arpp init` snapshot v0
    @staticmethod
    def accept_check(cfg, agent, e, base_version): return {}   # last checks; data for the accept event,
                                                               # or raise Reject
    @staticmethod
    def redundant(cfg, s, e, version): return {}, {}       # ({id: why} to close, {id: why} to tell)
    @staticmethod
    def after_accept(cfg, agent, e, version, previous): ...
    @staticmethod
    def status_now(cfg, s): return []          # extra lines under "Now"
    @staticmethod
    def status_sections(cfg, s, me, lead): return []
    @staticmethod
    def task_sections(cfg, s, e): return []    # extra sections on a work item's page
    @staticmethod
    def area_sections(cfg, s, area, items): return []
    @staticmethod
    def pages(cfg, s): return {}               # extra .arpp/views pages {relative path: markdown}
    @staticmethod
    def show(cfg, s, name): return None        # markdown for a name the core does not know
    @staticmethod
    def search_keep(cfg, args, e): return True


class Reject(Fail):
    """Raised by a profile's accept_check: reject the work instead, with this reason and lesson."""

    def __init__(self, reason, lesson, data=None):
        super().__init__(reason)
        self.reason, self.lesson, self.data = reason, lesson, data or {}


def take_hint(cfg, n="<n>"):
    """How to take up idea or backlog item n, in the profile's words."""
    p = get(cfg)
    return f"`arpp {p.START} <id> {p.TAKE} {n}`"


_loaded = {}


def get(cfg):
    kind = cfg["project"]["kind"]
    if kind not in _loaded:
        if kind not in KINDS:
            raise Fail(f"unknown [project] kind {kind!r}; known: {', '.join(KINDS)}")
        mod = importlib.import_module(KINDS[kind])
        missing = [a for a in vars(Profile) if not a.startswith("_") and not hasattr(mod, a)]
        for a in missing:                      # fill in the defaults
            setattr(mod, a, getattr(Profile, a))
        _loaded[kind] = mod
    return _loaded[kind]
