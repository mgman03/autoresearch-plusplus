"""research.toml: defaults, roles, roster and runtimes."""
import tomllib

from .paths import CONFIG
from .util import Fail

# Capabilities a role can grant. Reading, messaging and managing your own workspace
# are open to every agent.
CAPS = {
    "prereg": "pre-register (which claims the area) and combine experiments, and reject your own",
    "eval": "evaluate your workspace against the accepted version",
    "handoff": "hand promising experiments to the lead (or your parent)",
    "review": "approve or request changes on experiments you did not write",
    "spawn": "create and retire your own sub-agents",
    "accept": "hold the lease: accept, reject, rollback, assign roles",
}
SUB_CAPS = {"prereg", "eval", "handoff"}  # the most a sub-agent can inherit

DEFAULT_ROLES = {
    "lead": {"count": 1, "can": sorted(CAPS), "self_join": False},
    "researcher": {"count": 0, "can": ["prereg", "eval", "handoff", "spawn"], "self_join": True},
    "reviewer": {"count": 0, "can": ["review"], "self_join": True},
    "analyst": {"count": 0, "can": [], "self_join": True},
}
DEFAULT_RUNTIMES = {
    "claude": "claude {prompt_q}",
    "codex": "codex {prompt_q}",
    "gemini": "gemini -i {prompt_q}",
    "claude-once": "claude -p {prompt_q}",
    "codex-once": "codex exec --skip-git-repo-check -s workspace-write {prompt_q}",
    "manual": "echo {prompt_q}",
}
DEFAULTS = {
    "goal": {"statement": "", "target": "target", "evaluate": "python3 evaluate.py", "timeout_s": 900},
    "metric": {"name": "score", "direction": "maximize", "min_improvement": 0.005,
               "max_fixture_regression": 0.02, "holdout_tolerance": 0.0,
               "parent_fixture_regression": 0.02},
    "fixtures": {"dev": [], "holdout": [], "seeds": [0]},
    "budget": {"evals_per_hour": 60, "reserve": 10, "evals_per_experiment": 3},
    "workflow": {"rotate_after_failures": 3, "rotate_after_minutes": 60, "lease_ttl_minutes": 120,
                 "claim_ttl_minutes": 120, "max_open_ideas": 5, "idea_ttl_hours": 72,
                 "default_role": "researcher", "max_subagents": 3,
                 "auto_combine": False, "auto_combine_max": 2, "combine_smoke": True},
    "review": {"required": False, "min_approvals": 1},
    "text": {"tidy": True},
    "context": {"eval_rows": 8, "max_read_lines": 0},
    "server": {"autostart": True, "port": 8765},
    "search": {"embed": "", "timeout_s": 300, "semantic_min": 0.55, "semantic_duplicate": 0.82,
               "lexical_duplicate": 0.3, "prereg_show": 3},
}


def load_config():
    if not CONFIG.exists():
        raise Fail(f"missing {CONFIG}")
    raw = tomllib.loads(CONFIG.read_text())
    cfg = {k: {**v, **raw.get(k, {})} for k, v in DEFAULTS.items()}
    if cfg["metric"]["direction"] not in ("minimize", "maximize"):
        raise Fail("metric.direction must be 'minimize' or 'maximize'")
    if not cfg["fixtures"]["dev"]:
        raise Fail("fixtures.dev must list at least one fixture")
    cfg["roles"] = load_roles(raw)
    cfg["runtimes"] = {**DEFAULT_RUNTIMES, **raw.get("runtimes", {})}
    cfg["agents"] = raw.get("agents", [])
    for a in cfg["agents"]:
        if a.get("role") not in cfg["roles"]:
            raise Fail(f"roster agent {a.get('name')}: unknown role {a.get('role')!r}")
    return cfg


def load_roles(raw):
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
    return roles


def roster_role(cfg, name):
    """The role the human pinned for this agent in [[agents]], if any."""
    return next((a["role"] for a in cfg["agents"] if a.get("name") == name), None)
