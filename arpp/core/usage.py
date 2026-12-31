"""How much of each subscription the team has used, and what API-key agents cost.

Subscriptions (a login): the share of the short window (5 hours) and of the week that is used, with
when each resets. Codex writes them to its session logs (~/.codex/sessions); Claude Code hands them
to its status line, so arpp starts its Claude agents with a status line of its own (`arpp usage-tap`)
that keeps the latest reading in ~/.arpp/usage/claude.json.

API keys: what each agent's sessions cost. Claude Code reports a session's cost to the status line
(kept per agent in .arpp/usage/) and in its transcripts (~/.claude/projects/<workspace>/); Codex
reports tokens only.
"""
import json
import os
import re
import sys
import time
from pathlib import Path

from .paths import HOME, STATE

CLAUDE_FILE = HOME / "usage" / "claude.json"


# ---------------------------------------------------------------- reading

def _newest(paths, n):
    return sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)[:n]


def codex(root=None):
    """{"short": (percent, resets_at), "week": (percent, resets_at), "at": time} from Codex's latest
    session log that has them, or None."""
    root = root or Path.home() / ".codex" / "sessions"
    if not root.exists():
        return None
    try:
        files = _newest(root.rglob("rollout-*.jsonl"), 12)
    except OSError:
        return None
    for f in files:
        try:
            lines = f.read_text(errors="replace").splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            if '"rate_limits"' not in line:
                continue
            try:
                data = json.loads(line)
            except ValueError:
                continue
            rl = _find(data, "rate_limits")
            if not rl:
                continue
            out = {"at": f.stat().st_mtime}
            for key, name in (("primary", "short"), ("secondary", "week")):
                w = rl.get(key) or {}
                if "used_percent" in w:
                    out[name] = (float(w["used_percent"]), w.get("resets_at"))
            if len(out) > 1:
                return out
    return None


def _find(data, key):
    """The first value under `key`, anywhere in nested dicts and lists."""
    if isinstance(data, dict):
        if key in data and data[key]:
            return data[key]
        for v in data.values():
            hit = _find(v, key)
            if hit:
                return hit
    elif isinstance(data, list):
        for v in data:
            hit = _find(v, key)
            if hit:
                return hit
    return None


def claude():
    """The latest Claude subscription reading (same shape as codex()), or None."""
    try:
        return json.loads(CLAUDE_FILE.read_text())
    except (OSError, ValueError):
        return None


def workspace_slug(path):
    """Claude Code's folder name for a working directory under ~/.claude/projects."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def claude_cost(workspace):
    """US dollars Claude Code recorded for sessions run in `workspace` (API-key billing), or 0."""
    total = 0.0
    seen = {}
    try:                                         # sessions the status line saw (interactive ones)
        for f in (STATE / "usage").glob(f"{Path(workspace).name}*.json"):
            seen.update(json.loads(f.read_text()))
    except (OSError, ValueError):
        pass
    total += sum(float(v) for v in seen.values())
    d = Path.home() / ".claude" / "projects" / workspace_slug(Path(workspace).resolve())
    try:
        for f in d.glob("*.jsonl"):
            if f.stem in seen:
                continue
            total += sum(float(x) for x in re.findall(r'"costUSD":([0-9.]+)', f.read_text(errors="replace")))
    except OSError:
        pass
    return total


def codex_tokens(workspace, newest=300):
    """Tokens Codex recorded for sessions run in `workspace` (it reports no cost): the sum over its
    session logs of each session's final total."""
    root = Path.home() / ".codex" / "sessions"
    want = str(Path(workspace).resolve())
    total = 0
    try:
        files = _newest(root.rglob("rollout-*.jsonl"), newest) if root.exists() else []
    except OSError:
        return 0
    for f in files:
        try:
            with f.open(errors="replace") as fh:
                meta = json.loads(fh.readline() or "{}").get("payload") or {}
                if str(Path(meta.get("cwd") or "/nonexistent").resolve()) != want:
                    continue
                last = None
                for line in fh:
                    if '"total_token_usage"' in line:
                        last = line
        except (OSError, ValueError):
            continue
        if last:
            try:
                total += int(_find(json.loads(last), "total_token_usage").get("total_tokens", 0))
            except (ValueError, AttributeError, TypeError):
                pass
    return total


def tokens_text(n):
    return f"{n / 1e6:.1f}M tokens" if n >= 1e6 else f"{n / 1e3:.0f}k tokens" if n >= 1e3 else f"{n} tokens"


# ---------------------------------------------------------------- the status line tap

def cmd_usage_tap(args=None):
    """Claude Code's status line for arpp's agents: keep the subscription reading and the session's
    cost, and print a short line (the agent's name and its usage)."""
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        data = {}
    rl = data.get("rate_limits") or {}
    reading = {"at": time.time()}
    for key, name in (("five_hour", "short"), ("seven_day", "week")):
        w = rl.get(key) or {}
        if "used_percentage" in w:
            reading[name] = (float(w["used_percentage"]), w.get("resets_at"))
    if len(reading) > 1:
        from .runners import save
        own = Path(os.environ.get("CLAUDE_CONFIG_DIR") or "").name       # a second account: ~/.arpp/accounts/claude-NAME
        save(own if own.startswith("claude-") else "claude", reading)
    agent = os.environ.get("ARPP_AGENT", "")
    cost = (data.get("cost") or {}).get("total_cost_usd")
    sid = data.get("session_id")
    if agent and cost is not None and sid and STATE.exists():
        f = STATE / "usage" / f"{agent.replace('/', '--')}.json"
        f.parent.mkdir(exist_ok=True)
        try:
            seen = json.loads(f.read_text())
        except (OSError, ValueError):
            seen = {}
        seen[sid] = cost
        f.write_text(json.dumps(seen))
    bits = [f"arpp · {agent or 'agent'}"]
    for name, label in (("short", "5h"), ("week", "week")):
        if name in reading:
            bits.append(f"{label} {reading[name][0]:.0f}%")
    print("  ".join(bits))


# ---------------------------------------------------------------- for the console

def until(ts):
    """'2h', '3d' until a reset time (seconds since the epoch), or ''."""
    if not ts:
        return ""
    s = float(ts) - time.time()
    if s <= 0:
        return "now"
    return f"{s / 60:.0f}m" if s < 3600 else f"{s / 3600:.0f}h" if s < 86400 else f"{s / 86400:.0f}d"
