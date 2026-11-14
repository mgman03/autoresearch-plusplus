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
import tempfile
from pathlib import Path

from .config import CAPS, SUB_CAPS
from .paths import ROOT, TOKENS
from .state import family, lease_holder
from .util import Fail
from .workspace import candidate_dir, merge_change, tree_hash, version_dir, writable_copy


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


def new_token():
    """A secret for a command line: never starting with "-", which the shell line would read as an option."""
    while True:
        token = secrets.token_urlsafe(24)
        if not token.startswith("-"):
            return token


def issue_token(name):
    """A new secret for `name` (replacing any old one). Call with the ledger lock held."""
    token = new_token()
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
    from . import ledger
    if ledger.remote():                     # on another machine: the server knows the tokens
        return ledger.client().agent
    if not TOKENS.exists():
        raise Fail(f"no arpp project here ({ROOT}): run arpp from inside the project, or set ARPP_ROOT to it")
    holder = next((n for n, d in tokens().items() if secrets.compare_digest(d, _digest(token))), None)
    if not holder:
        raise Fail("ARPP_TOKEN is not valid (it was replaced by a newer launch); restart this agent")
    return holder


def check_identity(name):
    holder = token_holder()
    if holder:
        if name != holder and not name.startswith(holder + "/"):
            raise Fail(f"you are {holder}; you can't act as {name}")
    elif name in tokens() and not sys.stdin.isatty() and not acting_for_person():
        raise Fail(f"{name} was started by `arpp launch`, so only that session can act as {name}")


def acting_for_person():
    """True in a command the server runs for an invited person (people.run_for): it was checked there."""
    from .people import ACTOR_KEY
    key = os.environ.get("ARPP_ACTOR_KEY")
    try:
        return bool(key) and secrets.compare_digest(key, ACTOR_KEY.read_text().strip())
    except OSError:
        return False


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


def same_change(e, old_rev, new_rev):
    """Is revision new_rev the change reviewed in old_rev, only moved onto a newer version? True
    when merging old_rev's change onto new_rev's base gives exactly new_rev's files."""
    evs = {ev["rev"]: ev for ev in e["evals"]}
    a, b = evs.get(old_rev), evs.get(new_rev)
    if not a or not b or "hash" not in a or "hash" not in b:
        return False
    if a["hash"] == b["hash"]:
        return True
    key = (e["id"], old_rev, new_rev)
    if key not in _same:
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp) / "tree"
            writable_copy(version_dir(b["base"]), tree)
            _, conflicts = merge_change(tree, version_dir(a["base"]), candidate_dir(a["candidate"]), e["id"])
            _same[key] = not conflicts and tree_hash(tree) == b["hash"]
    return _same[key]


_same = {}


def other_reviewers(cfg, s, e):
    """Agents besides the lead that may review e and can (not retired, not stalled)."""
    holder = lease_holder(s, cfg)
    return [n for n, a in s["agents"].items() if not a["retired"] and n != holder and n not in s["stalled"]
            and n not in family(s, e["agent"]) and "review" in caps_of(s, cfg, n)]


def running_agents(s, minutes=30):
    """Agents that run now, as far as this machine can tell: a window in this project's tmux session
    here, or any sign of life in the ledger in the last `minutes` (agents elsewhere, or by hand)."""
    import datetime as dt
    import subprocess
    from .paths import tmux_session_for
    from .util import now, parse_iso
    try:
        out = subprocess.run(["tmux", "list-windows", "-t", tmux_session_for(ROOT), "-F", "#W"],
                             capture_output=True, text=True, timeout=5)
        here = {w.replace("--", "/") for w in out.stdout.split()} if out.returncode == 0 else set()
    except (OSError, subprocess.TimeoutExpired):
        here = set()
    cutoff = now() - dt.timedelta(minutes=minutes)
    recent = {n for n, ts in s.get("seen", {}).items() if parse_iso(ts) >= cutoff}
    return here | recent


def lead_may_review(cfg, s, e, running=None):
    """The lead reviews e itself, in place of a reviewer, when nobody else can: no other agent may
    review it, none of those runs (now; see running_agents), or the ones that run haven't reviewed it
    for [review] lead_after_minutes since it was handed off."""
    from .util import now, parse_iso
    others = other_reviewers(cfg, s, e)
    others = [n for n in others if n in (running_agents(s) if running is None else running)]
    if not others:
        return True
    since = e["handoffs"][-1]["ts"] if e["handoffs"] else e["ts"]
    rev = e["evals"][-1]["rev"] if e["evals"] else 0
    reviewed = [r for r in e["reviews"] if r["rev"] == rev]
    waited = (now() - parse_iso(since)).total_seconds() / 60
    return not reviewed and waited >= cfg["review"].get("lead_after_minutes", 20)


def review_state(cfg, s, e, rev):
    """Latest verdict per reviewer on revision `rev`, excluding the author's family and the lease
    holder. A review of an earlier revision still counts if `rev` is the same change rebased onto a
    newer version: re-reviewing an unchanged change only delays it."""
    latest = {}
    for r in e["reviews"]:
        if r["rev"] == rev or (r["rev"] < rev and same_change(e, r["rev"], rev)):
            latest[r["agent"]] = r["verdict"]
    excluded = family(s, e["agent"]) | {lease_holder(s, cfg)}
    approvals = [a for a, v in latest.items() if v == "approve" and a not in excluded]
    objections = [a for a, v in latest.items() if v == "changes"]
    return approvals, objections
