"""Who may do what: identities, role capabilities, the lease and sub-agent rules.

Identity: `arpp launch` gives every agent it starts a secret ARPP_TOKEN (only its hash is
stored). A process holding a token can act only as that agent or its sub-agents, whatever
--as says. Acting as a launched agent without its token needs an interactive terminal, i.e. a
human. Agents started by hand have no token and are trusted by name, as before."""
import hashlib
import json
import os
import secrets
import sys

from .config import CAPS, SUB_CAPS
from .paths import TOKENS
from .state import family, lease_holder
from .util import Fail


def require_agent(args):
    """The caller's validated name, from --as or $ARPP_AGENT, checked against its token."""
    name = getattr(args, "agent", None) or os.environ.get("ARPP_AGENT")
    if not name:
        raise Fail("who are you? set ARPP_AGENT=<name> or pass --as <name>")
    check_name(name)
    check_identity(name)
    return name


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def tokens():
    return json.loads(TOKENS.read_text()) if TOKENS.exists() else {}


def issue_token(name):
    """A new secret for `name` (replacing any old one). Call with the ledger lock held."""
    token = secrets.token_urlsafe(24)
    t = tokens()
    t[name] = _digest(token)
    TOKENS.write_text(json.dumps(t, indent=1))
    TOKENS.chmod(0o600)
    return token


def revoke_token(name):
    t = tokens()
    if t.pop(name, None):
        TOKENS.write_text(json.dumps(t, indent=1))


def token_holder():
    """The agent whose token this process carries, or None without one."""
    token = os.environ.get("ARPP_TOKEN")
    if not token:
        return None
    holder = next((n for n, d in tokens().items() if secrets.compare_digest(d, _digest(token))), None)
    if not holder:
        raise Fail("ARPP_TOKEN is not valid (it was replaced by a newer launch); restart this agent")
    return holder


def check_identity(name):
    holder = token_holder()
    if holder:
        if name != holder and not name.startswith(holder + "/"):
            raise Fail(f"you are {holder}; you can't act as {name}")
    elif name in tokens() and not sys.stdin.isatty():
        raise Fail(f"{name} was started by `arpp launch`, so only that session can act as {name}")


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
