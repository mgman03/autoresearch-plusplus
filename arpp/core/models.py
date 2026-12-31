"""How good each agent's model is, from a public benchmark, to decide who gets which work and who leads.

The scores are Terminal-Bench 4 accuracy from Vals AI (data/models.json, renewed once a day by the
console, see fetch: one harness for every model, so they compare; names and model ids are matched loosely, e.g. claude-haiku-5-5 is "Claude
Haiku 5.5"). A project can add or correct scores in arpp.toml:

    [models]
    "my-local-model" = 31.0

An agent's model is its [[agents]] `model = "..."`, or the --model / -m its runtime command names,
or else the default its CLI is set to (~/.codex/config.toml, ~/.claude/settings.json,
~/.gemini/settings.json). Ranking is by that model's own score, never by who makes it.
"""
import html
import json
import os
import re
import threading
import time
from pathlib import Path

from .paths import HOME

TABLE = Path(__file__).with_name("data") / "models.json"
STRONG, FAST = 50.0, 30.0                 # score bands for tiers (see tier_of)
NEWER = HOME / "models.json"              # what the console fetched since
PAGE = "https://www.vals.ai/benchmarks/terminal-bench-4"
DAY = 86400
_table = {}


def _read(path):
    try:
        t = json.loads(path.read_text())
        return t if isinstance(t.get("scores"), dict) and isinstance(t.get("costs"), dict) else None
    except (OSError, ValueError, AttributeError):
        return None


def table():
    """The newer of the table shipped with arpp and the one fetched since."""
    try:
        stamp = NEWER.stat().st_mtime
    except OSError:
        stamp = 0
    if _table.get("stamp") != stamp:
        own, new = _read(TABLE) or {"scores": {}, "costs": {}}, _read(NEWER) if stamp else None
        _table.update(stamp=stamp, data=new if new and new.get("updated", "") >= own.get("updated", "") else own)
    return _table["data"]


ROW = re.compile(r'<tr>\s*<td>\d+</td>\s*<th scope="row">\s*<a href="/models/[^"]+">([^<]+)</a>\s*</th>\s*<td>[^<]*</td>'
                 r'\s*<td>([\d.]+)%</td>\s*<td>\$?([\d.]+|-)</td>')


def parse(page):
    """({name: score}, {name: cost}, "YYYY-MM-DD") from a Vals AI benchmark page."""
    scores, costs = {}, {}
    rows = [(html.unescape(n).strip(), float(v), c) for n, v, c in ROW.findall(page)]
    plain = {n for n, *_ in rows}
    for name, value, dollars in rows:
        short = re.sub(r"\s*\([^)]*\)$", "", name)          # "Ergo 1.0 (12/11/26)": a rerun, unless it's the only one
        if short != name and short in plain or not re.fullmatch(r"[\w .+-]{2,50}", short) or not 0 <= value <= 100:
            continue
        scores[short] = value
        if dollars != "-":
            costs[short] = float(dollars)
    m = re.search(r"Updated\s+(\d+)/(\d+)/(\d{4})", page)
    return scores, costs, f"{m[3]}-{int(m[1]):02}-{int(m[2]):02}" if m else ""


def fetch():
    """Get today's table: the newest 4.x of the benchmark; models that only an earlier 4.x ran keep that score.
    None when the site can't be read or looks different: the table there is stays."""
    import urllib.request

    def get(url):
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as r:
            return r.read(5_000_000).decode("utf-8", "replace")
    try:
        first = get(PAGE)
        minor = max((int(x) for x in re.findall(r"terminal-bench-4-(\d{1,2})\b", first)), default=0)
        scores, costs, updated = parse(first)
        if minor:
            new = parse(get(f"{PAGE}-{minor}"))
            if len(new[0]) < 20:
                return None
            old = {n for n in scores if n not in new[0]}
            scores, costs = {**scores, **new[0]}, {**{n: c for n, c in costs.items() if n in old}, **new[1]}
            updated = new[2]
    except (OSError, ValueError):
        return None
    if len(scores) < 20 or not updated:
        return None
    return {"benchmark": f"Terminal-Bench 4.{minor}", "source": "Vals AI, mini-swe-agent harness",
            "url": f"{PAGE}-{minor}" if minor else PAGE, "updated": updated,
            "note": "Scores: accuracy in %; costs: US dollars per benchmark task. One harness for every model; models "
                    "missing in the newest 4.x keep their 4.0 numbers. Override per project in arpp.toml: "
                    "[models] \"my-model\" = 42.0",
            "scores": dict(sorted(scores.items(), key=lambda x: -x[1])), "costs": costs}


def keep_fresh():
    """Renew the table in the background, once a day while a console is open."""
    def run():
        while True:
            try:
                age = time.time() - NEWER.stat().st_mtime
            except OSError:
                age = DAY
            if age >= DAY:
                new = fetch()
                if new:
                    try:
                        NEWER.parent.mkdir(parents=True, exist_ok=True)
                        part = NEWER.with_name(f"models.{os.getpid()}.part")
                        part.write_text(json.dumps(new, indent=1))
                        part.replace(NEWER)
                    except OSError:
                        pass
            time.sleep(3600)
    threading.Thread(target=run, daemon=True).start()


def bench():
    """"Terminal-Bench 4.1, 22 Dec 2026": where the numbers come from and how old they are."""
    t = table()
    try:
        when = time.strftime("%d %b %Y", time.strptime(t["updated"], "%Y-%m-%d"))
    except (KeyError, ValueError):
        when = ""
    return ", ".join(x for x in (t.get("benchmark", ""), when) if x)


def tokens(name):
    name = re.sub(r"\(.*?\)", " ", str(name).lower())
    return tuple(t for t in re.split(r"[^a-z0-9]+", name) if t)


# what the CLIs' short model names mean today
ALIASES = {"opus": "claude-opus-5-6", "sonnet": "claude-sonnet-5-6", "haiku": "claude-haiku-5-5",
           "fable": "claude-fable-5-2", "default": ""}
VENDOR = {"claude": "Claude", "codex": "GPT", "gemini": "Gemini", "agy": "Gemini"}
_defaults = {}


def cli_default(tool):
    """The model a CLI uses when none is named, from its own settings, or ""."""
    if tool in _defaults:
        return _defaults[tool]
    home, model = Path.home(), ""
    try:
        if tool == "codex":
            import tomllib
            model = tomllib.loads((home / ".codex" / "config.toml").read_text()).get("model", "")
        elif tool == "claude":
            model = json.loads((home / ".claude" / "settings.json").read_text()).get("model", "")
        elif tool == "gemini":
            model = (json.loads((home / ".gemini" / "settings.json").read_text()).get("model") or {}).get("name", "")
        elif tool == "agy":
            model = json.loads((home / ".gemini" / "antigravity-cli" / "settings.json").read_text()).get("model", "")
    except (OSError, ValueError, AttributeError):
        model = ""
    model = str(model or "").split("[")[0]
    _defaults[tool] = ALIASES.get(model, model)
    return _defaults[tool]


NOTHING = ("", "echo")                 # tools that run no model (the manual runtime prints its prompt)


def tool_of(command):
    return Path(command.split()[0]).name if command.split() else ""


def runs_nothing(command):
    return tool_of(command or "") in NOTHING


def session_kind(runtime, command):
    """"none" (runs no model), "fresh" (a new one-shot session per piece of work: claude -p, codex exec,
    a -once runtime) or "interactive" (one long session)."""
    if runs_nothing(command):
        return "none"
    if runtime.endswith("-once") or " -p " in f" {command} " or " exec " in f" {command} ":
        return "fresh"
    return "interactive"


def model_of(cfg, name, default=True):
    """The model id an agent runs, or "". default: fall back to its CLI's configured default."""
    entry = next((a for a in cfg["agents"] if a.get("name") == name.split("/")[0]), {})
    if entry.get("model"):
        return ALIASES.get(entry["model"], entry["model"])
    command = cfg["runtimes"].get(entry.get("runtime", ""), "")
    m = re.search(r"(?:--model[ =]|(?<!\S)-m )(\S+)", command)
    if m:
        return ALIASES.get(m.group(1).strip("'\""), m.group(1).strip("'\""))
    return cli_default(tool_of(command)) if default else ""


def model_id(tool, name):
    """The id a CLI takes for a benchmark name: "Claude Opus 5.5" -> claude-opus-5-5, "GPT-6.1 Sol" -> gpt-6.1-sol."""
    slug = re.sub(r"[^a-z0-9.]+", "-", name.lower()).strip("-")
    return slug.replace(".", "-") if tool == "claude" else slug


def choices(tool):
    """[(model id, benchmark name, score)] a CLI can run, best first."""
    vendor = VENDOR.get(tool)
    if not vendor:
        return []
    rows = [(model_id(tool, n), n, v) for n, v in table()["scores"].items() if n.split()[0].startswith(vendor)]
    return sorted(rows, key=lambda r: -r[2])


def score(cfg, model):
    """(score, the benchmark's name for it) for a model id, or (None, None) if unknown."""
    if not model:
        return None, None
    scores = dict(table()["scores"])
    scores.update({k: float(v) for k, v in (cfg.get("models") or {}).items()})
    return lookup(scores, model)


def cost(model):
    """US dollars per benchmark task (Vals AI, same harness for every model), or None if unknown."""
    return lookup(table().get("costs", {}), model)[0] if model else None


def cost_text(model):
    if str(model or "").endswith(":free"):
        return "free"
    value = cost(model)
    return "" if value is None else f"${value:.2f}/task"


def lookup(values, model):
    want = tokens(str(model).split("/")[-1].removesuffix(":free"))          # OpenRouter: vendor/model:free
    best = None
    for name, value in values.items():
        t = tokens(name)
        if t == want:
            return value, name
        # a dated id (claude-haiku-5-5-20261001), but not a later version (Opus 5.6 is not Opus 5)
        if want[:len(t)] == t and all(len(x) >= 6 or not x.isdigit() for x in want[len(t):]) and (best is None or len(t) > len(tokens(best[1]))):
            best = (value, name)
    return best or (None, None)


def agent_score(cfg, name):
    """For ranking agents: a model too new for the table counts like the newest one of its family there."""
    model = model_of(cfg, name)
    value = score(cfg, model)[0]
    if value is None and model:
        def family(t):
            return tuple(x for x in t if not x.isdigit())
        mine = family(tokens(model))
        older = [([int(x) for x in tokens(n) if x.isdigit()], v) for n, v in table()["scores"].items()
                 if family(tokens(n)) == mine]
        value = max(older)[1] if older else None
    return value


def pretty(model):
    """claude-opus-5-6 -> Claude Opus 5.6; other ids stay as they are."""
    m = re.fullmatch(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{6,})?", model or "")
    return f"Claude {m[1].capitalize()} {m[2]}{'.' + m[3] if m[3] else ''}" if m else model


def tier(value):
    if value is None:
        return "normal"
    return "strong" if value >= STRONG else "fast" if value < FAST else "normal"


def model_flag(command, model):
    """The runtime command with `model` passed to the CLI, if it doesn't name one already."""
    if not model or re.search(r"(?:--model[ =]|(?<!\S)-m )", command):
        return command
    tool = command.split()[0] if command.split() else ""
    flag = {"claude": "--model", "codex": "-m", "gemini": "-m", "agy": "--model"}.get(Path(tool).name)
    if not flag or "{prompt_q}" not in command:
        return command
    if Path(tool).name == "agy":      # its -p takes the next word as the prompt: flags go first
        return command.replace(tool, f"{tool} {flag} {model}", 1)
    return command.replace("{prompt_q}", f"{flag} {model} {{prompt_q}}", 1)


# ---------------------------------------------------------------- how hard a model thinks

EFFORTS = ("low", "medium", "high", "xhigh", "max")      # more: slower, and the subscription is used up sooner
NAMED = re.compile(r"(?:--effort[ =]|model_reasoning_effort=)[\"']*(\w+)")
IN_NAME = re.compile(r"-(low|medium|high|xhigh)$")         # agy: the level is part of the model's name


def effort_of(cfg, name):
    """The reasoning level an agent runs at ("" when its CLI has none): what its command or model name says,
    else its [[agents]] effort, else [usage] effort."""
    entry = next((a for a in cfg["agents"] if a.get("name") == name.split("/")[0]), {})
    command = cfg["runtimes"].get(entry.get("runtime", ""), "")
    said = NAMED.search(command)
    if said:
        return said.group(1)
    tool = tool_of(command)
    if tool == "agy":
        m = IN_NAME.search(model_of(cfg, name))
        return m.group(1) if m else ""
    level = entry.get("effort") or cfg.get("usage", {}).get("effort", "")
    return ("xhigh" if level == "max" else level) if tool == "codex" else level if tool == "claude" else ""


def effort_flag(command, level):
    """The runtime command with the reasoning level passed to the CLI, if it doesn't name one already."""
    tool = tool_of(command)
    if not level or NAMED.search(command) or "{prompt_q}" not in command or tool not in ("claude", "codex"):
        return command
    flag = f"--effort {level}" if tool == "claude" else \
        f"-c model_reasoning_effort={'xhigh' if level == 'max' else level}"
    return command.replace("{prompt_q}", f"{flag} {{prompt_q}}", 1)


def unsaved(command):
    """A one-shot command that leaves no conversation behind in the CLI's own list of sessions."""
    tool, words = tool_of(command), f" {command} "
    if tool == "claude" and " -p " in words and "--no-session-persistence" not in words:
        return command.replace(" -p ", " -p --no-session-persistence ", 1)
    if tool == "codex" and " exec " in words and "--ephemeral" not in words:
        return command.replace(" exec ", " exec --ephemeral ", 1)
    return command
