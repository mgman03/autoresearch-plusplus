"""arpp.toml: defaults, roles, roster and runtimes. The profile adds its own sections."""
import tomllib

from . import profile
from .paths import CONFIG
from .util import Fail

# Capabilities a role can grant. Reading, messaging and managing your own workspace
# are open to every agent.
CAPS = {
    "prereg": "start work (writing the plan claims its area), combine results, and reject your own",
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
    "analyst": {"count": 0, "can": [], "self_join": True, "max_open_ideas": 15},   # ideas are its output
}
DEFAULT_RUNTIMES = {
    "claude": "claude {prompt_q}",
    "codex": "codex {prompt_q}",
    "gemini": "gemini -i {prompt_q}",
    "agy": "agy -i {prompt_q}",              # Google's Antigravity CLI, which replaced the Gemini CLI
    "agy-once": "agy --mode auto --sandbox -p {prompt_q}",
    "claude-once": "claude -p {prompt_q}",
    "codex-once": "codex exec --skip-git-repo-check -s workspace-write -c sandbox_workspace_write.network_access=true {prompt_q}",
    "manual": "echo {prompt_q}",
}
DEFAULTS = {
    "project": {"kind": "research"},
    "goal": {"statement": "", "target": "target"},
    "budget": {"evals_per_hour": 60, "reserve": 10, "evals_per_experiment": 3},
    "workflow": {"rotate_after_failures": 3, "rotate_after_minutes": 60, "lease_ttl_minutes": 120,
                 "claim_ttl_minutes": 120, "max_open_ideas": 5, "idea_ttl_hours": 72,
                 "default_role": "researcher", "max_subagents": 3, "experiments": True},
    "review": {"required": False, "min_approvals": 1, "lead_after_minutes": 20},
    "text": {"tidy": True},
    "context": {"eval_rows": 8, "max_read_lines": 0},
    "usage": {"switch_at": 95, "effort": "medium"},
    "server": {"autostart": True, "port": 8765, "listen": ""},
    "models": {},
    "git": {"remote": "", "exclude": [".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_ed25519*",
                                     ".claude/settings.local.json"]},
    "summary": {"command": "", "timeout_s": 120, "max_chars": 40000},
    "search": {"embed": "", "timeout_s": 300, "semantic_min": 0.55, "semantic_duplicate": 0.82,
               "lexical_duplicate": 0.3, "prereg_show": 3},
}


def load_config():
    if not CONFIG.exists():
        raise Fail(f"missing {CONFIG}")
    try:
        raw = tomllib.loads(CONFIG.read_text())
    except tomllib.TOMLDecodeError as e:
        raise Fail(f"{CONFIG.name} is not valid TOML: {e}") from None
    kind = raw.get("project", {}).get("kind", DEFAULTS["project"]["kind"])
    prof = profile.get({"project": {"kind": kind}})
    defaults = {k: dict(v) for k, v in DEFAULTS.items()}
    for k, v in prof.DEFAULTS.items():
        defaults[k] = {**defaults.get(k, {}), **v}
    cfg = {k: {**v, **raw.get(k, {})} for k, v in defaults.items()}
    prof.validate(cfg)
    cfg["roles"] = load_roles(raw, prof.ROLES or DEFAULT_ROLES)
    cfg["runtimes"] = {**DEFAULT_RUNTIMES, **raw.get("runtimes", {})}
    cfg["agents"] = raw.get("agents", [])
    from .resources import load as load_resources
    cfg["resources"] = load_resources(raw)
    for a in cfg["agents"]:
        if a.get("role") not in cfg["roles"]:
            raise Fail(f"roster agent {a.get('name')}: unknown role {a.get('role')!r}")
    from .models import EFFORTS
    for who, level in [("[usage]", cfg["usage"]["effort"])] + [(f"agent {a.get('name')}", a.get("effort")) for a in cfg["agents"]]:
        if level and level not in EFFORTS:
            raise Fail(f"{who}: effort must be one of {', '.join(EFFORTS)}, not {level!r}")
    return cfg


def load_roles(raw, defaults=DEFAULT_ROLES):
    roles = {}
    for name, r in (raw.get("roles") or defaults).items():
        r = {"count": 0, "can": [], "self_join": True, "evals_per_hour": 0,
             "prompt": f"roles/{name}.md", **defaults.get(name, {}), **r}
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


def team_lead(cfg, team):
    """Who leads sub-team `team`: its agent marked team_lead = true, else its first one; None if no such team."""
    members = [a["name"] for a in cfg["agents"] if a.get("team") == team]
    return next((a["name"] for a in cfg["agents"] if a.get("team") == team and a.get("team_lead")),
                members[0] if members else None)
