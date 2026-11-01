"""Runtime hooks: make the important habits automatic instead of relying on agents to choose them.

  arpp hooks install     adds two hooks to .claude/settings.json (Claude Code):
    SessionStart -> `arpp hook session-start`: the agent's status, unread messages and open
                    experiments are put into its context before it starts
    PreToolUse   -> `arpp hook pre-tool`: file edits outside the agent's own workspace (and
                    tools/) are blocked, as are shell commands that write to shared state.
                    With [context] max_read_lines set, whole-file reads of longer files are
                    blocked too (ranged reads pass): a full read is paid for again on every turn.

Hooks know who the agent is from ARPP_AGENT, which `arpp launch` sets. Without it they do
nothing, so a human working in the same folder is never blocked. Only Claude Code is supported:
other runtimes' hook systems are not verified (Codex has none).
"""
import json
import os
import re
import sys
from pathlib import Path

from ..ledger import LEDGER
from ..paths import ROOT
from ..reports import inbox_lines, notices
from ..state import CLOSED, last_eval, replay
from ..util import fmt
from ..workspace import workspace

FILE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash"}
WRITE_OPS = re.compile(r"(>|>>|\brm\b|\bmv\b|\bcp\b|\btee\b|sed\s+-i|\btruncate\b|\bchmod\b|\bln\b|\bdd\b|"
                       r"\btouch\b|\bmkdir\b|\brmdir\b|\bgit\s+(checkout|restore|reset|clean)\b|open\(.*['\"][wa])")
PROTECTED = ("research.toml", "program.md", "roles/", "target/", "arpp.py", "arpp/")
WHOLE_FILE = re.compile(r"^\s*(?:cat|less|more)\s+([^\s|;&<>]+)\s*$")   # `cat x | grep` and the like pass
SETTINGS = ROOT / ".claude" / "settings.json"
HOOK_CMD = 'python3 "$CLAUDE_PROJECT_DIR/arpp.py" hook {event}'
EVENTS = {"SessionStart": ("startup|resume|clear|compact", "session-start"),
          "PreToolUse": ("Write|Edit|MultiEdit|NotebookEdit|Bash", "pre-tool")}


def current_agent():
    return os.environ.get("ARPP_AGENT")


# ---------------------------------------------------------------- the hooks themselves

def session_context(cfg, agent):
    s = replay()
    me = s["agents"].get(agent)
    if not me:
        return f"arpp: you are {agent}, not joined yet. Run `python3 arpp.py --as {agent} join` first."
    role = f"sub-agent of {me['parent']}" if me["parent"] else f"role '{me['role']}'"
    L = [f"arpp status for {agent} ({role}). Accepted version: {s['accepted']}. "
         f"Run every arpp command as `python3 arpp.py --as {agent} ...`."]
    L += [f"Needs attention: {n}" for n in notices(cfg, s, agent)]
    mine = [e for e in s["experiments"].values() if e["agent"] == agent and e["status"] not in CLOSED]
    if mine:
        L.append("Your open experiments: " + "; ".join(
            f"{e['id']} ({e['status']}{', ' + fmt(last_eval(e)['improvement'], True) if last_eval(e) else ''})"
            for e in mine))
    unread = inbox_lines(s, agent)
    if unread:
        L.append(f"Unread ({len(unread)}, newest last; `arpp inbox` marks them read):")
        L += [f"  {line}" for line in unread[-10:]]
    return "\n".join(L)[:9000]


def edit_allowed(agent, path):
    """Inside the project, an agent may only write to its own workspace and tools/."""
    p = Path(path).resolve()
    root = ROOT.resolve()
    if root not in p.parents and p != root:
        return True                                   # outside the project: scratch space, not ours to police
    allowed = [workspace(agent).resolve(), (ROOT / "tools").resolve()]
    return any(a == p or a in p.parents for a in allowed)


def shell_allowed(agent, command):
    """Best effort: refuse shell commands that look like they write to shared state."""
    if not WRITE_OPS.search(command):
        return True
    if ".arpp" in command or any(t in command for t in PROTECTED):
        return False
    own = workspace(agent).name
    return all(m == own for m in re.findall(r"\bwork/([\w.+-]+)", command))


def line_count(path):
    """Lines in a text file, or 0 for binaries (images, PDFs) and anything unreadable."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return 0
    return 0 if b"\0" in data[:4096] else data.count(b"\n")


def read_too_long(path, max_lines):
    n = line_count(path) if max_lines else 0
    if n <= max_lines:
        return None
    return (f"arpp: {path} has {n} lines (limit for whole-file reads: {max_lines}). Read only the part you "
            "need: find it with grep -n, then read that range (Read with offset/limit, or sed -n 'a,bp'). "
            "Or have a helper read it and report back only the answer. A full read stays in your context and "
            "is paid for again on every later turn.")


def pre_tool_decision(agent, event, max_lines=0):
    tool, args = event.get("tool_name", ""), event.get("tool_input") or {}
    cwd = event.get("cwd") or str(ROOT)
    if tool == "Read" and not (args.get("offset") or args.get("limit")) and args.get("file_path"):
        reason = read_too_long(Path(cwd) / args["file_path"], max_lines)
        if reason:
            return reason
    whole = WHOLE_FILE.match(args.get("command", "")) if tool in SHELL_TOOLS else None
    if whole:
        reason = read_too_long(Path(cwd) / whole.group(1), max_lines)
        if reason:
            return reason
    if tool in FILE_TOOLS:
        path = args.get("file_path") or args.get("notebook_path") or args.get("path") or args.get("absolute_path")
        if path and not edit_allowed(agent, Path(cwd) / path):
            return (f"arpp: {agent} may only edit files in {workspace(agent).relative_to(ROOT)}/ (and tools/). "
                    "Shared state changes go through arpp commands: prereg, eval, post, amend, ...")
    if tool in SHELL_TOOLS and not shell_allowed(agent, args.get("command", "")):
        return (f"arpp: this command seems to write to shared state (.arpp/, config, instructions, the target or "
                f"another agent's workspace). {agent} may only write to its own workspace; use arpp commands "
                "for everything shared. If this is a false alarm, write the file from inside your workspace.")
    return None


def cmd_hook(args, cfg):
    """Entry point for runtime hooks. Never fails the agent's session: errors mean 'no decision'."""
    agent = current_agent()
    try:
        raw = sys.stdin.read() if not sys.stdin.isatty() else ""
        event = json.loads(raw) if raw.strip() else {}
    except (OSError, ValueError):
        event = {}
    if not agent or not LEDGER.exists():
        return
    if args.event == "session-start":
        print(session_context(cfg, agent))
    elif args.event == "pre-tool":
        reason = pre_tool_decision(agent, event, cfg["context"]["max_read_lines"])
        if reason:
            print(reason, file=sys.stderr)
            raise SystemExit(2)                       # exit code 2 = block (Claude Code hooks)


# ---------------------------------------------------------------- installing them

def ours(entry):
    return any("arpp.py\" hook" in h.get("command", "") for h in entry.get("hooks", []))


def cmd_hooks(args, cfg):
    path = SETTINGS
    settings = json.loads(path.read_text()) if path.exists() else {}
    hooks = settings.setdefault("hooks", {})
    if args.action == "status":
        found = [ev for ev, entries in hooks.items() if any(ours(e) for e in entries)]
        print(f"{path.relative_to(ROOT)}: " + (f"arpp hooks on {', '.join(found)}" if found else "no arpp hooks"))
        return
    for ev in list(hooks):                            # remove ours first (install is idempotent)
        hooks[ev] = [e for e in hooks[ev] if not ours(e)]
        if not hooks[ev]:
            del hooks[ev]
    if args.action == "install":
        for ev, (matcher, name) in EVENTS.items():
            hook = {"type": "command", "command": HOOK_CMD.format(event=name)}
            hooks.setdefault(ev, []).append({"matcher": matcher, "hooks": [hook]})
    if not hooks:
        del settings["hooks"]
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(settings, indent=2) + "\n")
    verb = "installed" if args.action == "install" else "removed"
    print(f"arpp hooks {verb} in {path.relative_to(ROOT)} (other settings and hooks kept)")


def register(add):
    p = add("hook", cmd_hook, "called by runtime hooks (session-start, pre-tool); not for direct use")
    p.add_argument("event", choices=["session-start", "pre-tool"])
    p = add("hooks", cmd_hooks, "install | status | uninstall the Claude Code hooks that enforce arpp's rules")
    p.add_argument("action", choices=["install", "status", "uninstall"])
