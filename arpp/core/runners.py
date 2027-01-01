"""Which CLI and login runs an agent's next session, so work goes on when a subscription runs out.

    [[agents]]
    name = "alice"
    runtime = "claude-once"
    fallback = [{ runtime = "claude-once", account = "second" }, "codex-once"]

`launch --loop` asks `arpp pick-runtime` before every session: the first choice that has quota left
runs it, so an agent also returns to its own runtime once that has reset. When none has, it waits.

An account is a second login of the same CLI, made with `arpp login claude second`. It lives in its own
folder (~/.arpp/accounts/), so your normal login is never touched and both work at the same time.
"""
import json
import os
import re
import shlex
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import usage
from .models import tool_of
from .paths import HOME, STATE
from .util import Fail, slug

FRESH = 300            # seconds a reading counts as current
BLOCK = 1800           # seconds to leave a login alone when it said "limit" but not until when
CONFIG_VAR = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}      # where each CLI keeps its login
LIMIT = re.compile(r"(hit|reached|exceeded) your [\w\- ]*limit|(usage|session|weekly|rate) limit (was )?(reached|exceeded|hit)"
                   r"|quota (exceeded|exhausted|reached)|RESOURCE_EXHAUSTED", re.I)


# ---------------------------------------------------------------- accounts

def account_dir(tool, account):
    if tool not in CONFIG_VAR:
        raise Fail(f"arpp can't keep a second login of {tool}: only of {', '.join(CONFIG_VAR)}")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", account):
        raise Fail(f"account name {account!r}: use letters, digits, - and _")
    return HOME / "accounts" / f"{tool}-{account}"


def env_of(tool, account):
    return {CONFIG_VAR[tool]: str(account_dir(tool, account))} if account else {}


OTHER = re.compile(r"\bmodel_provider=[\"']*(?:arpp_)?([\w-]+)")


def quota_of(command):
    """Whose quota a command uses: its CLI's login ("codex"), or another provider the CLI is pointed at
    ("openrouter"), whose limit says nothing about the login and the other way round."""
    other = OTHER.search(command)
    if not other and tool_of(command) == "opencode":          # its models are named provider/model
        other = re.search(r"(?:--model[ =]|(?<!\S)-m )[\"']?([\w-]+)/", command)
    return other.group(1) if other else tool_of(command)


def key(tool, account=""):
    return f"{tool}-{account}" if account else tool


def accounts():
    """[(tool, account)] of every second login made on this machine."""
    out = []
    for d in sorted((HOME / "accounts").glob("*-*")):
        tool, _, account = d.name.partition("-")
        if tool in CONFIG_VAR and d.is_dir():
            out.append((tool, account))
    return out


def cmd_login(args, cfg):
    """The CLI's own login, for a second account in its own folder."""
    from .clis import LOGIN
    if args.tool not in LOGIN:
        raise Fail(f"unknown CLI {args.tool!r}; one of {', '.join(LOGIN)}")
    env = env_of(args.tool, args.account)
    for d in env.values():
        Path(d).mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    if subprocess.run(LOGIN[args.tool], env={**os.environ, **env}).returncode:
        raise Fail("the login didn't finish")
    if args.account:
        reading(args.tool, args.account, refresh=True)       # its meter shows at once
        print(f"Saved as account '{args.account}'; your normal {args.tool} login is unchanged. Agents use it with\n"
              f"  fallback = [{{ runtime = \"{args.tool}-once\", account = \"{args.account}\" }}]\n"
              "in their [[agents]] entry (or account = ... to always use it); /accounts in the console sets that for you.")


def identity(tool, account=""):
    """Who a login belongs to, to notice two logins of one account; None when the CLI doesn't say."""
    if tool != "claude":
        return None
    try:
        p = subprocess.run(["claude", "auth", "status"], capture_output=True, text=True, timeout=20,
                           env={**os.environ, **env_of(tool, account)})
        d = json.loads(p.stdout)
        return (d.get("email"), d.get("orgId")) if d.get("loggedIn") and d.get("email") else None
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
        return None


def logged_in(tool, account):
    """False only when we know it isn't."""
    if not account:
        return True
    if not account_dir(tool, account).exists():
        return False
    cmd = {"claude": ["claude", "auth", "status"], "codex": ["codex", "login", "status"]}[tool]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=20, env={**os.environ, **env_of(tool, account)})
        return p.returncode == 0 and '"loggedIn": false' not in p.stdout
    except (OSError, subprocess.TimeoutExpired):
        return True


# ---------------------------------------------------------------- how much is used

def claude_reset(text, now=None):
    """'5:50pm', 'Dec 31 at 5:50pm' or 'Jan 5, 2027 at 8am', all with '(Europe/Berlin)' -> epoch, or None."""
    m = re.match(r"(?:(\w{3}) (\d+)(?:, (\d{4}))? at )?(\d+)(?::(\d\d))?(am|pm)(?: \(([\w/+\-]+)\))?", text)
    if not m:
        return None
    try:
        zone = ZoneInfo(m[7]) if m[7] else None
        now = now or datetime.now(zone).astimezone(zone)
        at = now.replace(hour=int(m[4]) % 12 + 12 * (m[6] == "pm"), minute=int(m[5] or 0), second=0, microsecond=0)
        if m[1]:
            at = at.replace(year=int(m[3] or now.year), month=datetime.strptime(m[1], "%b").month, day=int(m[2]))
            if not m[3] and at < now - timedelta(days=2):
                at = at.replace(year=at.year + 1)
        elif at < now:
            at += timedelta(days=1)
        return at.timestamp()
    except (ValueError, KeyError, OSError):
        return None


def parse_claude(text, now=None):
    out = {}
    for name, label in (("short", "Current session"), ("week", r"Current week \(all models\)")):
        m = re.search(label + r": (\d+)% used(?:.*?resets ([^\n]+))?", text)
        if m:
            out[name] = (float(m[1]), claude_reset(m[2], now) if m[2] else None)
    return out


def parse_agy(text):
    out = {}
    for g in json.loads(text)["command"]["data"]["groups"]:
        for b in g["buckets"]:
            name = "week" if "week" in b.get("window", "") else "short"
            pct = 100 * (1 - float(b["remaining_fraction"]))
            reset = datetime.fromisoformat(b["reset_time"].replace("Z", "+00:00")).timestamp() if b.get("reset_time") else None
            if name not in out or pct > out[name][0]:
                out[name] = (pct, reset)
    return out


def quiet_env(tool, account):
    """The environment for a question to a CLI: with that login, and unknown to the terminal app around us (its
    hooks would announce it as an agent's run)."""
    return {**{k: v for k, v in os.environ.items() if not k.startswith("SUPERSET_")}, **env_of(tool, account)}


def ask_codex(account="", wait=15):
    """Codex's own answer (its app server; no model runs, no session is saved). A reading, or None."""
    try:
        p = subprocess.Popen(["codex", "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, cwd=tempfile.gettempdir(),
                             env=quiet_env("codex", account))
    except OSError:
        return None
    timer = threading.Timer(wait, p.kill)
    timer.start()
    try:
        for m in ({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "arpp", "version": "1"}}},
                  {"method": "initialized"}, {"id": 2, "method": "account/rateLimits/read"}):
            p.stdin.write(json.dumps(m) + "\n")
        p.stdin.flush()
        for line in p.stdout:
            m = json.loads(line)
            if m.get("id") == 2:
                limits, out = (m.get("result") or {}).get("rateLimits") or {}, {}
                for k, name in (("primary", "short"), ("secondary", "week")):
                    w = limits.get(k) or {}
                    if "usedPercent" in w:
                        out[name] = (float(w["usedPercent"]), w.get("resetsAt"))
                return {**out, "at": time.time()} if out else None
    except (OSError, ValueError, AttributeError):
        pass
    finally:
        timer.cancel()
        p.kill()
        p.wait()
        p.stdin.close()
        p.stdout.close()
    return None


def ask(tool, account=""):
    """Ask the CLI itself (its /usage: no model runs, nothing is spent). A reading, or None."""
    if account and not logged_in(tool, account):  # asking would only create its folder
        return None
    if tool == "openrouter":
        return ask_openrouter()
    if tool == "codex":                          # an older Codex: its session logs say it
        return ask_codex(account) or usage.codex(
            Path(env_of(tool, account).get("CODEX_HOME") or Path.home() / ".codex") / "sessions")
    if tool not in CONFIG_VAR and tool not in ("agy", "gemini"):
        return ask_proxy(tool)
    cmd = {"claude": ["claude", "-p", "--no-session-persistence", "--strict-mcp-config", "/usage"],
           "agy": ["agy", "-p", "/usage", "--output-format", "json"]}.get(tool)
    if not cmd:
        return None
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=45, stdin=subprocess.DEVNULL,
                           cwd=tempfile.gettempdir(), env=quiet_env(tool, account))
        out = parse_claude(p.stdout) if tool == "claude" else parse_agy(p.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        return None
    return {**out, "at": time.time()} if out else None


def reading_file(k):
    return HOME / "usage" / f"{k}.json"


def saved(k):
    try:
        return json.loads(reading_file(k).read_text())
    except (OSError, ValueError):
        return None


def save(k, data):
    f = reading_file(k)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, f)


def ask_openrouter():
    """What the project's OpenRouter key has spent: {"usd": {"total"}, "at"}, and with only free
    models "day": (percent of today's free requests, resets_at) and "free": (used, limit). None: no answer."""
    import urllib.request
    from .config import load_config
    from .models import model_of
    cfg = load_config()
    mine = [a["name"] for a in cfg["agents"] if quota_of(cfg["runtimes"].get(a.get("runtime"), "")) == "openrouter"]
    commands = [c for c in cfg["runtimes"].values() if quota_of(c) == "openrouter"]
    file = next((m.group(1) for c in commands for m in [re.search(r'auth\.args=\["([^"]+)"\]', c)] if m), "")
    try:
        secret = Path(file).read_text().strip() if file else os.environ.get("OPENROUTER_API_KEY", "")
        if not secret:
            return None
        q = urllib.request.Request("https://openrouter.ai/api/v1/key", headers={"Authorization": f"Bearer {secret}"})
        with urllib.request.urlopen(q, timeout=15) as r:
            d = json.load(r)["data"]
        out = {"at": time.time(), "usd": {"total": float(d.get("usage") or 0)}}
        free = d.get("free_model_daily_requests") or {}
        if free.get("limit") and mine and all(model_of(cfg, n).endswith(":free") for n in mine):
            out["free"] = (free["used"], free["limit"])
            out["day"] = (100 * free["used"] / free["limit"], (time.time() // 86400 + 1) * 86400)      # midnight UTC
        return out
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def ask_opencode(tool):
    """What this machine's OpenCode agents sent to a provider that reports no use itself, counted from OpenCode's
    own records: {"tokens": {"total", "today", "requests"}, "at"} (requests: today's)."""
    import contextlib
    import sqlite3
    own = HOME / "opencode" / "data" / "opencode" / "opencode.db"
    file = own if own.exists() else Path.home() / ".local" / "share" / "opencode" / "opencode.db"
    midnight = 1000 * time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
    n = "(json_extract(data, '$.tokens.input') + json_extract(data, '$.tokens.output') + json_extract(data, " \
        "'$.tokens.reasoning') + json_extract(data, '$.tokens.cache.read') + json_extract(data, '$.tokens.cache.write'))"
    try:
        with contextlib.closing(sqlite3.connect(f"file:{file}?mode=ro", uri=True, timeout=2)) as db:
            total, today, requests = db.execute(
                f"select sum({n}), sum(case when time_created >= ? then {n} end), sum(time_created >= ?) from message "
                f"where json_extract(data, '$.providerID') = ? and {n} > 0", (midnight, midnight, tool)).fetchone()
    except sqlite3.Error:
        return None
    return {"at": time.time(), "tokens": {"total": total or 0, "today": today or 0, "requests": requests or 0}}


def ask_proxy(tool):
    """What a key has spent on another provider's server, if that is LiteLLM: {"usd": {"total", "limit"},
    "day": (percent of the budget, None), "at"}. It says so only in the headers of an answer, so this asks
    the agent's model for one token (far below a cent). None: no answer, or a server that doesn't say."""
    import urllib.request
    from .config import load_config
    from .models import model_of
    try:
        cfg = load_config()
        name, command = next((a["name"], c) for a in cfg["agents"]
                             for c in [cfg["runtimes"].get(a.get("runtime"), "")] if quota_of(c) == tool)
        if tool_of(command) == "opencode":
            return ask_opencode(tool)
        base = re.search(r"\.base_url=[\"']*(https://[^\s\"']+)", command).group(1).rstrip("/")
        secret = Path(re.search(r'auth\.args=\["([^"]+)"\]', command).group(1)).read_text().strip()
        q = urllib.request.Request(base + "/chat/completions", headers={
            "Authorization": f"Bearer {secret}", "Content-Type": "application/json", "User-Agent": "arpp"},
            data=json.dumps({"model": model_of(cfg, name), "max_tokens": 16,
                             "messages": [{"role": "user", "content": "ok"}]}).encode())
        with urllib.request.urlopen(q, timeout=30) as r:
            spent, limit = r.headers.get("x-litellm-key-spend"), r.headers.get("x-litellm-key-max-budget")
        if spent is None:
            return None
        out = {"at": time.time(), "usd": {"total": float(spent)}}
        if limit and float(limit) > 0:
            out["usd"]["limit"] = float(limit)
            out["day"] = (100 * float(spent) / float(limit), None)      # used_up() stops the agent before it is gone
        return out
    except (OSError, ValueError, KeyError, TypeError, AttributeError, StopIteration):
        return None


_asking = {}                                     # login: when this process may ask it again


def reading(tool, account="", refresh=False):
    """The latest reading: {"short": (percent, resets_at), "week": ..., "at": time}, or None."""
    k = key(tool, account)
    old = saved(k)
    api = tool not in ("claude", "agy", "gemini", "codex")
    current = old and time.time() - old.get("at", 0) < (60 if api else FRESH)
    if (api or tool == "codex") and not refresh and not current and time.time() >= _asking.get(k, 0):
        _asking[k] = time.time() + 60            # it answers in a second and for (almost) free: renew it meanwhile

        def renew():
            new = ask(tool, account)
            if new:
                save(k, new)
        threading.Thread(target=renew, daemon=True).start()
    if not refresh or current:
        return old
    new = ask(tool, account)
    if new:
        save(k, new)
    return new or old


def turned_off():
    """The logins you turned off (/usage in the console): no agent starts a session on them."""
    try:
        return set(json.loads((HOME / "logins-off.json").read_text()))
    except (OSError, ValueError, TypeError):
        return set()


def turn_off(keys):
    HOME.mkdir(parents=True, exist_ok=True)
    tmp = HOME / f"logins-off.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(sorted(keys)))
    os.replace(tmp, HOME / "logins-off.json")


def used_up(tool, account, at, refresh=False):
    """Until when this login has no quota left (epoch), or None if it has. A share of `at` percent counts
    as used up: a session that starts just below the limit would break off in the middle."""
    now = time.time()
    block = (saved(key(tool, account) + "-limit") or {}).get("until", 0)
    until = [block] if block > now else []
    now_used = reading(tool, account, refresh) or {}
    if (now_used.get("usd") or {}).get("limit"):       # a budget in dollars is there to be spent: until it is gone
        at = 100
    for name in ("short", "day", "week"):
        pct, reset = (now_used.get(name) or (0, None))
        if pct >= at and (reset is None or reset > now):
            until.append(reset or now + BLOCK)
    return max(until, default=None)


# ---------------------------------------------------------------- which one runs next

def choices(cfg, name):
    """[{"runtime", "account", "model"}]: the agent's own runtime first, then its fallbacks."""
    entry = next((a for a in cfg["agents"] if a.get("name") == name.split("/")[0]), {})
    out = [{"runtime": entry.get("runtime", "manual"), "account": entry.get("account", ""), "model": entry.get("model", "")}]
    for f in entry.get("fallback", []):
        f = {"runtime": f} if isinstance(f, str) else f
        out.append({"runtime": f.get("runtime", ""), "account": f.get("account", ""), "model": f.get("model", "")})
    level = entry.get("effort") or cfg.get("usage", {}).get("effort", "")
    for c in out:
        c["effort"] = level
        if c["runtime"] not in cfg["runtimes"]:
            raise Fail(f"agent {name}: unknown runtime {c['runtime']!r}")
        if c["account"]:
            account_dir(tool_of(cfg["runtimes"][c["runtime"]]), c["account"])       # says so if it can't have one
    return out


def fallbacks(cfg, name, tool, account, on):
    """The agent's fallback list with this login added or taken out. A second login of the agent's own CLI
    goes before other CLIs and keeps its model: the work changes least."""
    entry = next(a for a in cfg["agents"] if a["name"] == name)
    out = list(entry.get("fallback", []))

    def login_of(f):
        f = {"runtime": f} if isinstance(f, str) else f
        return tool_of(cfg["runtimes"].get(f.get("runtime"), "")), f.get("account", "")
    if not on:
        return [f for f in out if login_of(f) != (tool, account)]
    if (tool, account) in map(login_of, out):
        return out
    own = tool_of(cfg["runtimes"].get(entry.get("runtime"), "")) == tool
    new = {"runtime": entry["runtime"] if own else f"{tool}-once", "account": account}
    if own and entry.get("model"):
        new["model"] = entry["model"]
    at = next((i for i, f in enumerate(out) if login_of(f)[0] != tool), len(out)) if own else len(out)
    return out[:at] + [new] + out[at:]


def off_shared(cfg, name, tool):
    """{"account", "fallback"} that keep an agent on arpp's own logins of a CLI instead of the one the human uses
    (and may log in to something else at any time), or None if there is nothing to change or no such login."""
    entry = next(a for a in cfg["agents"] if a["name"] == name)
    every = choices(cfg, name)
    is_tool = [tool_of(cfg["runtimes"][c["runtime"]]) == tool for c in every]
    out = {"account": every[0]["account"], "fallback": list(entry.get("fallback", []))}
    if not any(t and c["account"] for t, c in zip(is_tool, every)):
        return None
    if is_tool[0] and not every[0]["account"]:
        own = next((i for i, c in enumerate(every) if i and is_tool[i] and c["account"]
                    and c["runtime"] == every[0]["runtime"] and c["model"] in ("", every[0]["model"])), None)
        if own is None or entry.get("auth") == "api-key":
            return None
        out["account"] = every[own]["account"]
        every[own] = None
    out["fallback"] = [f for f, c, t in zip(out["fallback"], every[1:], is_tool[1:]) if c and (c["account"] or not t)]
    return out if out != {"account": entry.get("account", ""), "fallback": entry.get("fallback", [])} else None


def toml_value(v):
    """A string, or a list of strings and flat tables, as it goes into arpp.toml (on one line)."""
    if isinstance(v, list):
        return "[" + ", ".join(map(toml_value, v)) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{k} = {toml_value(x)}" for k, x in v.items()) + " }"
    return json.dumps(v)


def session_file(name):
    return STATE / f"runs-{slug(name)}"


def running(cfg, name):
    """(index, choice) of what runs the agent's current session: 0 is its own runtime."""
    every = choices(cfg, name)
    try:
        m = json.loads(session_file(name).read_text())
        if isinstance(m, dict):
            return m["i"], m["choice"]
        return m, every[m]                     # written by an older arpp
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return 0, every[0]


def as_running(cfg, name, stopped=False):
    """cfg with the runtime and model that run the agent's session right now as its own, so that everything
    said about it is true while another subscription stands in. stopped: what it ran on last, unless its
    settings were changed since."""
    try:
        nth, c = running(cfg, name)
        if stopped and (nth >= len(choices(cfg, name)) or own_then(name) not in (None, choices(cfg, name)[0])):
            return cfg
    except Exception:                          # a runtime that isn't defined: starting it says so
        return cfg
    return standing_in(cfg, name, nth, c)


def own_then(name):
    """The agent's own runtime and model when its last session started (None: not recorded)."""
    m = json.loads(session_file(name).read_text()) if session_file(name).exists() else None
    return m.get("own") if isinstance(m, dict) else None


def as_next(cfg, name):
    """cfg with what a start would run now as the agent's own: the first choice with quota left, as far as
    the last readings tell."""
    try:
        for i, c in enumerate(choices(cfg, name)):
            if label(cfg, c) in turned_off() and not (i == 0 and has_key(cfg, name)):
                continue
            if not used_up(quota_of(cfg["runtimes"][c["runtime"]]), c["account"], cfg["usage"]["switch_at"]):
                return standing_in(cfg, name, i, c)
    except Exception:                          # as above
        pass
    return cfg


def standing_in(cfg, name, nth, c):
    now = {"runtime": c["runtime"], "model": c["model"], "account": c["account"], "auth": ""} if nth else {}
    if c.get("effort"):
        now["effort"] = c["effort"]
    return {**cfg, "agents": [{**a, **now}
                              if a["name"] == name.split("/")[0] else a for a in cfg["agents"]]}


def launched(cfg, name):
    """The choices the agent's window was started with: its loop runs them by number, so a list changed in
    arpp.toml since then counts only after a restart."""
    try:
        return json.loads(os.environ["ARPP_RUNS"])
    except (KeyError, ValueError):
        return choices(cfg, name)


def hit_limit(name):
    """Whether the session that just ended in this window stopped because of a usage limit."""
    pane = os.environ.get("TMUX_PANE")
    if not pane or not session_file(name).exists():
        return False
    out = subprocess.run(["tmux", "capture-pane", "-pJ", "-t", pane, "-S", "-40"], capture_output=True, text=True).stdout
    tail = [x for x in out.splitlines() if x.strip() and not x.startswith("arpp:")][-4:]
    return any(LIMIT.search(x) and len(x) < 250 for x in tail)


def has_key(cfg, name):
    """The agent's own runtime uses an API key, so no login and no quota."""
    return next((a.get("auth") for a in cfg["agents"] if a.get("name") == name.split("/")[0]), "") == "api-key"


def back_at(cfg, name):
    """When an agent whose subscriptions are all used up can go on (seconds), or None while one has quota left."""
    try:
        if has_key(cfg, name):
            return None
        off = turned_off()
        ends = [used_up(quota_of(cfg["runtimes"][c["runtime"]]), c["account"], cfg["usage"]["switch_at"])
                for c in launched(cfg, name) if label(cfg, c) not in off]
    except Exception:                          # a runtime that isn't defined, a broken reading: nothing to say
        return None
    return min(ends) if ends and all(ends) else None


def switched_off(cfg, name):
    """Every login the agent may use is turned off in /usage: it can't start a session until one is on."""
    try:
        off = turned_off()
        return bool(off) and not has_key(cfg, name) and all(label(cfg, c) in off for c in launched(cfg, name))
    except Exception:                          # a runtime that isn't defined: nothing to say
        return False


def cmd_pick(args, cfg):
    """Print the number of the choice to run (0: the agent's own runtime); waits while none has quota left."""
    import sys
    from .idle import idle
    name = args.agent or os.environ.get("ARPP_AGENT")
    every = launched(cfg, name)
    at = cfg["usage"]["switch_at"]
    tools = [quota_of(cfg["runtimes"][c["runtime"]]) for c in every]
    keyed = has_key(cfg, name)
    before = min(running(cfg, name)[0], len(every) - 1)      # keyed: an API key has no quota to use up
    if hit_limit(name):
        k = key(tools[before], every[before]["account"])
        now = time.time()
        known = [r for p, r in ((ask(tools[before], every[before]["account"]) or {}).get(n) or (0, None)
                                for n in ("short", "week")) if p >= at and r and r > now]
        save(k + "-limit", {"until": max(known, default=now + BLOCK)})
    told = False
    while True:
        until, off = [], turned_off()
        for i, c in enumerate(every):
            if key(tools[i], c["account"]) in off and not (i == 0 and keyed):
                continue
            u = None if i == 0 and keyed else used_up(tools[i], c["account"], at, refresh=True)
            if not u and logged_in(tools[i], c["account"]):
                session_file(name).write_text(json.dumps({"i": i, "choice": c, "own": every[0]}))
                print(f"\narpp: {time.strftime('%H:%M')} {name} starts a session"
                      + ("; its result shows here when it ends" if tools[i] == "claude" else ""),
                      file=sys.stderr, flush=True)
                print(i)
                return
            if u:
                until.append(u)
        wait = min(until, default=time.time() + BLOCK) - time.time()
        if not told:
            print(f"arpp: every subscription {name} may use is used up; the first is back in {usage.until(time.time() + wait)}"
                  if until else f"arpp: requested model unavailable: every login {name} may use is off (/usage in the console)",
                  file=sys.stderr, flush=True)
            told = True
        with idle(name):
            time.sleep(max(30, min(wait + 30, 60 if off else 600)))


def label(cfg, c):
    return key(quota_of(cfg["runtimes"][c["runtime"]]), c["account"])


def loop_case(commands):
    """Shell: run the command `arpp pick-runtime` chose. Anything unexpected runs the agent's own."""
    return "case \"$run\" in " + " ".join(f"{i}) {c};;" for i, c in enumerate(commands) if i) + f" *) {commands[0]};; esac"


def with_account(command, tool, account):
    """`command` run with that account's login (only this command: nothing else in the window changes)."""
    return " ".join([*(f"{k}={shlex.quote(v)}" for k, v in env_of(tool, account).items()), command])


def register(add):
    p = add("login", cmd_login, "log in to a CLI; with a name, as a second account next to your normal login")
    p.add_argument("tool", help="claude, codex, ...")
    p.add_argument("account", nargs="?", default="", help="a name for the second account, e.g. second")
    add("pick-runtime", cmd_pick, "used by launch --loop: which runtime has quota left")
