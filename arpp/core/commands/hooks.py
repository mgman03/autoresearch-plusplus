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
import shlex
import sys
from pathlib import Path

from .. import profile
from ..ledger import exists
from .reading import mark_seen, news_from_human
from ..paths import ARPP, ROOT
from ..reports import IDEAS_SHOWN, area_overview, backlog_lines, idea_lines, inbox_lines, notices
from ..state import CLOSED, last_eval, open_ideas, replay, result_text
from ..workspace import scratch, workspace

FILE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash"}
WRITE_OPS = re.compile(r"(>|>>|\brm\b|\bmv\b|\bcp\b|\btee\b|sed\s+-i|\btruncate\b|\bchmod\b|\bln\b|\bdd\b|"
                       r"\btouch\b|\bmkdir\b|\brmdir\b|\bgit\s+(checkout|restore|reset|clean)\b|open\([^)]*,\s*['\"][^'\"]*[wa])")
PROTECTED = ("arpp.toml", "research.toml", "program.md", "roles/", "target/", "arpp.py", "arpp/")
HARMLESS = re.compile(r"\d*>&\d+|&?\d*>>?\s*/dev/null")       # 2>&1, >/dev/null: no file is written
HEREDOC = re.compile(r"(<<-?\s*(['\"]?)(\w+)\2)([^\n]*)\n.*?\n[ \t]*\3[ \t]*(?=\n|$)", re.S)
PY_OPEN = re.compile(r"""open\(\s*(?:(['"])(.*?)\1|[^,)]*)\s*,\s*(?:mode\s*=\s*)?['"][^'"]*[wax+]""")
PY_OTHER_WRITE = re.compile(r"\.write_(?:text|bytes)\(|\bshutil\.|\bos\.(?:remove|unlink|rename|replace)\b|\.unlink\(")
SEPARATORS = {";", "&&", "||", "|", "&", "(", ")", "\n"}
WRITES_ARGS = {"rm", "rmdir", "touch", "mkdir", "truncate", "tee", "mv", "unlink"}
WRITES_LAST = {"cp", "ln", "install", "rsync"}
SHELL_KEYWORDS = {"do", "then", "else", "if", "elif", "while", "until", "!", "{", "done", "fi", "}"}
GIT_WRITES = {"checkout", "restore", "reset", "clean", "stash", "apply", "merge", "pull", "rebase", "switch"}
WHOLE_FILE = re.compile(r"^\s*(?:cat|less|more)\s+([^\s|;&<>]+)\s*$")   # `cat x | grep` and the like pass
SETTINGS = ROOT / ".claude" / "settings.json"
# Inside the project, relative to it (the project can move); otherwise the full path to arpp.py.
HOOK_CMD = ('python3 "$CLAUDE_PROJECT_DIR/arpp.py"' if ARPP == "python3 arpp.py" else ARPP) + " hook {event}"
EVENTS = {"SessionStart": ("startup|resume|clear|compact", "session-start"),
          "PreToolUse": ("Write|Edit|MultiEdit|NotebookEdit|Bash", "pre-tool")}


def current_agent():
    return os.environ.get("ARPP_AGENT")


# ---------------------------------------------------------------- the hooks themselves

def session_context(cfg, agent):
    s = replay()
    me = s["agents"].get(agent)
    if not me:
        return f"arpp: you are {agent}, not joined yet. Run `{ARPP} --as {agent} join` first."
    role = f"sub-agent of {me['parent']}" if me["parent"] else f"role '{me['role']}'"
    L = [f"arpp status for {agent} ({role}). Accepted version: {s['accepted']}. "
         f"Run every arpp command as `{ARPP} --as {agent} ...`."]
    L += [f"Needs attention: {n}" for n in notices(cfg, s, agent)]
    mine = [e for e in s["experiments"].values() if e["agent"] == agent and e["status"] not in CLOSED]
    if mine:
        L.append("Your open experiments: " + "; ".join(
            f"{e['id']} ({e['status']}{', ' + result_text(last_eval(e)) if last_eval(e) else ''})"
            for e in mine))
    from ..resources import line_for
    L += [x for x in [line_for(cfg, agent)] if x]
    unread = inbox_lines(s, agent, cfg=cfg)
    if unread:
        L.append(f"Unread ({len(unread)}, newest last; `arpp status` shows them and marks them read):")
        L += [f"  {line}" for line in unread[-10:]]
    L += ["", "Goal: " + " ".join(cfg["goal"]["statement"].split()), "",
          "What has been tried, by area (`arpp show <area>` for one area in full):"]
    L += [f"  {line}" for line in area_overview(cfg, s)] or ["  nothing yet"]
    L += [x for x in backlog_lines(cfg, s) if x]
    ideas = sorted(open_ideas(s, cfg).values(), key=lambda i: i["ts"], reverse=True)
    if ideas:
        L.append(f"Open ideas ({len(ideas)}; take one with {profile.take_hint(cfg)}):")
        L += [f"  {line}" for line in idea_lines(ideas[:IDEAS_SHOWN])]
    L.append("Your next `arpp status` shows only what changes after this (`--full` for the whole page).")
    return "\n".join(L)[:12000]


def edit_allowed(agent, path):
    """Inside the project, an agent may only write to its own workspace, its scratch folder and tools/."""
    p = Path(path).resolve()
    root = ROOT.resolve()
    if root not in p.parents and p != root:
        return True                                   # outside the project: scratch space, not ours to police
    allowed = [workspace(agent).resolve(), scratch(agent).resolve(), (ROOT / "tools").resolve()]
    return any(a == p or a in p.parents for a in allowed)


def write_targets(command, cwd):
    """The paths a shell command writes to, or None when that can't be told from the text.
    Quoted text and heredoc bodies are data, not commands, so they are never mistaken for writes."""
    bodies = []

    def keep_body(m):                                         # heredoc bodies leave the command text
        bodies.append(m.group(0).split("\n", 1)[1])
        return f"<< __heredoc{len(bodies) - 1}__{m.group(4)}"
    text = HEREDOC.sub(keep_body, HARMLESS.sub(" ", command))
    text = re.sub(r"(?<![\w\-])\d+(?=>)", "", text)                   # 2>file: the fd number is not an argument
    try:
        lex = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>")
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return None
    targets, words, code, cwd, shell_vars = [], [], [], Path(cwd), {}

    def expand(word):
        """`word` with the variables set earlier in this command filled in (a loop variable
        gives one result per value). Unknown variables are left for the final check."""
        out = [word]
        for name in sorted(shell_vars, key=len, reverse=True):
            pat = re.compile(r"\$\{" + name + r"\}|\$" + name + r"(?!\w)")
            out = [pat.sub(lambda _: v, w) for w in out for v in shell_vars[name]] if any(pat.search(w) for w in out) else out
        return out

    tokens.append(";")
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in (">", ">>", ">|", "&>", "&>>") and i + 1 < len(tokens):
            targets += [cwd / t for t in expand(tokens[i + 1])]
            i += 2
            continue
        if tok in ("<", "<<", "<<<", "<<-"):
            body = re.fullmatch(r"__heredoc(\d+)__", tokens[i + 1]) if i + 1 < len(tokens) else None
            if body:
                code.append(bodies[int(body.group(1))])
            i += 2
            continue
        if tok not in SEPARATORS:
            words.append(tok)
            i += 1
            continue
        while words and words[0] in SHELL_KEYWORDS:           # do, then, if, while, ...
            words.pop(0)
        if words and all(re.match(r"^\w+=", w) for w in words):  # S=work/.scratch/me
            for w in words:
                name, value = w.split("=", 1)
                shell_vars[name] = expand(value)[:1]
            words = []
        if words[:1] == ["for"] and len(words) > 2 and words[2] == "in":
            shell_vars[words[1]] = [v for w in words[3:] for v in expand(w)]
            words = []
        while words and re.match(r"^\w+=", words[0]):            # FOO=bar cmd
            words.pop(0)
        words = [v for w in words for v in expand(w)]
        if words:
            prog = os.path.basename(words[0])
            args = [w for w in words[1:] if w and not w.startswith("-")]
            if prog == "cd":
                cwd = cwd / os.path.expanduser(args[0]) if args else Path.home()
            elif prog in WRITES_ARGS:
                targets += [cwd / a for a in args]
            elif prog == "chmod":
                targets += [cwd / a for a in args[1:]]
            elif prog in WRITES_LAST:
                targets += [cwd / a for a in args[-1:]]
            elif prog == "sed" and any(w.startswith("-i") for w in words):
                targets += [cwd / a for a in (args if any(w == "-e" for w in words) else args[1:])]
            elif prog == "dd":
                targets += [cwd / a[3:] for a in args if a.startswith("of=")]
            elif prog == "git" and GIT_WRITES & set(args):
                targets.append(cwd)
            elif prog.startswith("python"):                  # python -c "..." or python - <<EOF ... EOF
                inline = [words[words.index("-c") + 1]] if "-c" in words[:-1] else []
                written = python_writes(inline + code, cwd)
                if written is None:
                    return None
                targets += written
        words, code = [], []
        i += 1
    paths = [os.path.expandvars(os.path.expanduser(str(t))) for t in targets]
    if any("$" in p or "`" in p for p in paths):                  # a variable we can't resolve
        return None
    return [Path(p) for p in paths]


def python_writes(sources, cwd):
    """Files that inline Python opens for writing, or None when it writes somewhere it doesn't name."""
    found = []
    for src in sources:
        if PY_OTHER_WRITE.search(src):
            return None
        for m in PY_OPEN.finditer(src):
            if m.group(2) is None:                        # open(path_variable, "w")
                return None
            found.append(cwd / m.group(2))
    return found


def shell_allowed(agent, command, cwd=ROOT):
    """Best effort: a shell command may only write where the agent may edit (its workspace and tools/)."""
    targets = write_targets(command, cwd)
    if targets is not None:
        return all(edit_allowed(agent, t) for t in targets)
    if not WRITE_OPS.search(command):                             # can't parse it: fall back to keywords
        return True
    if ".arpp" in command or any(t in command for t in PROTECTED):
        return False
    own = workspace(agent).name
    return all(m == own for m in re.findall(r"\bwork/(?:\.scratch/)?([\w.+-]+)", command))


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
                    "Shared state changes go through arpp commands (`arpp help` lists yours).")
    if tool in SHELL_TOOLS and not shell_allowed(agent, args.get("command", ""), cwd):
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
    if not agent or not exists():
        return
    if args.event == "session-start":
        print(session_context(cfg, agent))
        mark_seen(agent)                              # its next `status` shows only what changed
        news_from_human(agent)                        # shown above, among the unread messages
    elif args.event == "pre-tool":
        reason = pre_tool_decision(agent, event, cfg["context"]["max_read_lines"])
        if reason:
            print(reason, file=sys.stderr)
            raise SystemExit(2)                       # exit code 2 = block (Claude Code hooks)
        asks = re.search(r"\barpp(\.py)?\b.*\bstatus\b", (event.get("tool_input") or {}).get("command", ""))
        news = [] if asks else news_from_human(agent)     # `status` shows them anyway
        if news:                                      # held back once, so that an unwanted run doesn't even start
            print("arpp: NOT run yet, because the human just wrote to you:\n" + "\n".join(f"  {n}" for n in news) +
                  f"\nFollow that first (`{ARPP} --as {agent} status` marks it read). If this step is still right, "
                  "do it again: it won't be held back a second time.", file=sys.stderr)
            raise SystemExit(2)


# ---------------------------------------------------------------- installing them

def ours(entry):
    return any(h.get("command", "").endswith(("hook session-start", "hook pre-tool")) and "arpp.py" in h["command"]
               for h in entry.get("hooks", []))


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
