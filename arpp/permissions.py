"""Who may do what: identities, role capabilities, the lease and sub-agent rules."""
import os

from .config import CAPS, SUB_CAPS
from .state import family, lease_holder
from .util import Fail


def require_agent(args):
    """The caller's validated name, from --as or $ARPP_AGENT."""
    name = getattr(args, "agent", None) or os.environ.get("ARPP_AGENT")
    if not name:
        raise Fail("who are you? set ARPP_AGENT=<name> or pass --as <name>")
    check_name(name)
    return name


def check_name(name):
    parts = name.split("/")
    if len(parts) > 2 or not all(p and p.replace("-", "").replace("_", "").isalnum() for p in parts):
        raise Fail("agent names are letters, digits, '-', '_' (sub-agents: parent/child)")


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


def require_lease(s, cfg, agent):
    require(s, cfg, agent, "accept")
    holder = lease_holder(s, cfg)
    if holder != agent:
        raise Fail(f"this needs the lease; holder is {holder or 'nobody'} (see `arpp lease`)")


def owns(s, agent, e):
    """The author or the author's parent: who may tag, reject or hand off an experiment."""
    return agent in (e["agent"], s["agents"][e["agent"]]["parent"])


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
