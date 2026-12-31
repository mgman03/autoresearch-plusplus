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


CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"     # no 0/O, 1/I/L, U: easy to read out and type
CODE_HOURS = 24


def new_code():
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))
    return f"{raw[:3]}-{raw[3:]}"


def norm_code(code):
    return "".join(c for c in (code or "").upper() if c in CODE_ALPHABET)


def code_for(name):
    """A short one-time code for person `name`'s invitation (`arpp connect CODE`): it is traded for their
    token once, within CODE_HOURS. Returns the code."""
    import time
    p = people()
    if name not in p:
        raise Fail(f"nobody called {name} is invited")
    token = invite(name, p[name]["level"])                  # a fresh token goes with the code
    p = people()
    code = new_code()
    p[name]["pending"] = {"code": _digest(norm_code(code)), "token": token, "expires": time.time() + CODE_HOURS * 3600}
    _save(p)
    return code


def waiting_codes():
    import time
    return any(v.get("pending", {}).get("expires", 0) > time.time() for v in people().values())


def claim(code):
    """The token an invitation code stands for (used up by this), or Fail."""
    import time
    digest = _digest(norm_code(code))
    p = people()
    for name, v in p.items():
        pend = v.get("pending")
        if pend and secrets.compare_digest(pend["code"], digest):
            v.pop("pending")
            _save(p)
            if pend["expires"] < time.time():
                raise Fail("that code has expired: ask for a new one")
            return {"name": name, "token": pend["token"]}
    raise Fail("no invitation with that code here")


# ---- the same people in a browser (`arpp share`). Kept apart from the token of their arpp, so a code for
# one never ends the other.

WEB_LOGINS = 5                                         # browsers per person; a new one ends the oldest


def web_code(name, level):
    """A one-time code that signs person `name` in on the shared web page. Sets their level."""
    import time
    p = people()
    if name not in p:
        invite(name, level)                            # checks the name and level too
        p = people()
        p[name]["page_only"] = True                    # no agents of their own: not a collaborator in the console
    elif level not in LEVELS:
        raise Fail(f"level must be one of {', '.join(LEVELS)}")
    code = new_code()
    p[name] |= {"level": level, "web_pending": {"code": _digest(norm_code(code)),
                                                "expires": time.time() + CODE_HOURS * 3600}}
    _save(p)
    return code


def web_claim(code):
    """(name, token) for a web code (used up by this), or None."""
    import time
    digest, p = _digest(norm_code(code)), people()
    for name, v in p.items():
        pend = v.get("web_pending")
        if pend and secrets.compare_digest(pend["code"], digest):
            v.pop("web_pending")
            token = secrets.token_urlsafe(32)
            good = pend["expires"] > time.time()
            if good:
                v["web"] = [*v.get("web", []), _digest(token)][-WEB_LOGINS:]
            _save(p)
            return (name, token) if good else None
    return None


def web_person(token):
    """The person signed in with this browser token, or None."""
    digest = _digest(token or "")
    return next((n for n, v in people().items() if any(secrets.compare_digest(x, digest) for x in v.get("web", []))), None)


def web_logout(token):
    digest, p = _digest(token or ""), people()
    for v in p.values():
        if digest in v.get("web", []):
            v["web"].remove(digest)
            _save(p)
            return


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
