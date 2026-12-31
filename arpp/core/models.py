"""How good each agent's model is, from a public benchmark, to decide who gets which work and who leads.

The scores are Terminal-Bench 4.0 accuracy from Vals AI (data/models.json: one harness for every
model, so they compare; names and model ids are matched loosely, e.g. claude-haiku-5-5 is "Claude
Haiku 5.5"). A project can add or correct scores in arpp.toml:

    [models]
    "my-local-model" = 31.0

An agent's model is its [[agents]] `model = "..."`, or the --model / -m its runtime command names,
or else the default its CLI is set to (~/.codex/config.toml, ~/.claude/settings.json,
~/.gemini/settings.json). Ranking is by that model's own score, never by who makes it.
"""
import json
import re
from pathlib import Path

TABLE = Path(__file__).with_name("data") / "models.json"
STRONG, FAST = 50.0, 30.0                 # score bands for tiers (see tier_of)
_table = []


def table():
    if not _table:
        try:
            _table.append(json.loads(TABLE.read_text()))
        except (OSError, ValueError):
            _table.append({"scores": {}})
    return _table[0]


def tokens(name):
    name = re.sub(r"\(.*?\)", " ", str(name).lower())
    return tuple(t for t in re.split(r"[^a-z0-9]+", name) if t)


# what the CLIs' short model names mean today
ALIASES = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5",
           "fable": "claude-fable-5-1", "default": ""}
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
    value = cost(model)
    return "" if value is None else f"${value:.2f}/task"


def lookup(values, model):
    want = tokens(model)
    best = None
    for name, value in values.items():
        t = tokens(name)
        if t == want:
            return value, name
        if want[:len(t)] == t and (best is None or len(t) > len(tokens(best[1]))):
            best = (value, name)           # e.g. a dated id: claude-haiku-5-5-20261001
    return best or (None, None)


def agent_score(cfg, name):
    return score(cfg, model_of(cfg, name))[0]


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
