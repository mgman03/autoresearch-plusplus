"""People who follow a project from their own machine, and what each may do there.

The owner (whoever runs the project's machine) invites a person with a level:

    watch       sees everything the owner sees; changes nothing
    contribute  also adds tasks and ideas, messages the team, and adds agents of their own (they run on
                the person's machine, with the person's own sign-in)
    manage      also decides work: accepts, rejects, reviews, assigns

Starting and stopping the team, inviting people, changing the lead and removing agents stay with the
owner. A person joins with the same `arpp connect HOST:PORT TOKEN` line an agent gets; the token tells
the server it is a person (holder "@name"). People read the ledger like anyone, but never write it
directly: what they do is sent as a command (op "run") that the server checks against their level and
then runs on the owner's machine, acting for the lead.
"""
import hashlib
import json
import os
import re
import secrets
import subprocess

from .paths import ROOT, STATE
from .util import Fail

PEOPLE = STATE / "people.json"
ACTOR_KEY = STATE / "actor.key"         # proves to a command that the server runs it for a checked person
LEVELS = ("watch", "contribute", "manage")
LEVEL_TEXT = {
    "watch": "sees everything, changes nothing",
    "contribute": "adds tasks, ideas, messages and agents of their own",
    "manage": "also accepts, rejects and reviews work",
}
ALLOWS = {"watch": set(), "contribute": {"task", "idea", "post", "remote"}}
ALLOWS["manage"] = ALLOWS["contribute"] | {"accept", "reject", "review", "assign", "rollback"}
READS = {"status", "show", "search", "help"}            # anyone may run these


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def people():
    """{name: {"digest", "level", "agents"}}."""
    try:
        return json.loads(PEOPLE.read_text())
    except (OSError, ValueError):
        return {}


def _save(p):
    STATE.mkdir(exist_ok=True)
    PEOPLE.write_text(json.dumps(p, indent=1))
    PEOPLE.chmod(0o600)


def invite(name, level):
    """A new token for person `name` at `level` (replacing an earlier one). Returns the token."""
    if level not in LEVELS:
        raise Fail(f"level must be one of {', '.join(LEVELS)}")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", name or ""):
        raise Fail("a person's name: letters, digits, - and _ (up to 32), starting with a letter")
    from .permissions import new_token
    token = new_token()
    p = people()
    p[name] = {"digest": _digest(token), "level": level, "agents": p.get(name, {}).get("agents", [])}
    _save(p)
    return token


def remove(name):
    p = people()
    if p.pop(name, None) is None:
        raise Fail(f"nobody called {name} is invited")
    _save(p)


def person_of(token):
    """The invited person a token belongs to, or None."""
    digest = _digest(token or "")
    return next((n for n, v in people().items() if secrets.compare_digest(v["digest"], digest)), None)


def level_of(holder):
    """The level of holder "@name", or None (not a person)."""
    if not holder or not holder.startswith("@"):
        return None
    return people().get(holder[1:], {}).get("level")


def may(level, command):
    return command in READS or command in ALLOWS.get(level, set())


def needed(command):
    """The lowest level that may run `command`, or None (only the owner)."""
    return next((lv for lv in LEVELS if may(lv, command)), None)


def split(argv):
    """(the --as value or None, the command, the rest) of an arpp argv."""
    argv = list(argv)
    who = None
    while argv[:1] == ["--as"] and len(argv) > 1:
        who, argv = argv[1], argv[2:]
    if not argv:
        raise Fail("no command")
    rest = argv[1:]
    if "--as" in rest[:-1]:
        i = rest.index("--as")
        who, rest = rest[i + 1], rest[:i] + rest[i + 2:]
    return who, argv[0], rest


def actor_key():
    try:
        return ACTOR_KEY.read_text().strip()
    except OSError:
        key = secrets.token_urlsafe(24)
        STATE.mkdir(exist_ok=True)
        ACTOR_KEY.write_text(key)
        ACTOR_KEY.chmod(0o600)
        return key


def run_for(holder, argv, arpp_command, timeout=180):
    """Run `arpp argv` on the owner's machine for person `holder` ("@name"), if their level allows it.
    Returns {"code", "out"}. Decisions are made as the lead; messages say who sent them."""
    from .config import load_config
    from .state import lease_holder, replay
    name = holder[1:]
    level = level_of(holder)
    if not level:
        raise Fail(f"{name} is no longer invited")
    who, command, rest = split(argv)
    if not may(level, command):
        need = needed(command)
        raise Fail(f"{name} may {level}; `{command}` " + (f"needs the {need} level" if need else
                                                         "is for the owner of the project") + ": ask them")
    if "--drop" in rest and not may(level, "reject"):
        raise Fail(f"{name} may {level}; closing a backlog item needs the manage level: ask the owner")
    if command in READS:
        who = None
    else:
        s = replay()
        cfg = load_config()
        lead = lease_holder(s, cfg) or (s["lease"] or {}).get("holder")
        if command in ("task", "idea", "post"):
            if command == "post" and rest:
                rest[-1] = f"{rest[-1]} (from {name})"
            who = lead or next(iter(s["agents"]), None)
        else:
            who = lead
        if not who:
            raise Fail("the project has no lead yet: ask its owner to start it")
    env = {k: v for k, v in os.environ.items() if k not in ("ARPP_TOKEN", "ARPP_SERVER", "ARPP_AGENT")}
    env |= {"ARPP_ROOT": str(ROOT), "ARPP_CONSOLE": "1", "ARPP_ACTOR": name, "ARPP_ACTOR_KEY": actor_key()}
    cmd = [*arpp_command(), *(["--as", who] if who else []), command, *rest]
    try:
        p = subprocess.run(cmd, env=env, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Fail(f"`{command}` took over {timeout} s on the owner's machine") from None
    if command == "remote" and p.returncode == 0 and rest:          # the person's own agent
        p_ = people()
        if name in p_ and rest[0] not in p_[name]["agents"]:
            p_[name]["agents"].append(rest[0])
            _save(p_)
    return {"code": p.returncode, "out": p.stdout + p.stderr}
