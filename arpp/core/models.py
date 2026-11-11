"""How good each agent's model is, from a public benchmark, to decide who gets which work and who leads.

The scores are Terminal-Bench 4.0 accuracy from Vals AI (data/models.json: one harness for every
model, so they compare; names and model ids are matched loosely, e.g. claude-haiku-5-5 is "Claude
Haiku 5.5"). A project can add or correct scores in arpp.toml:

    [models]
    "my-local-model" = 31.0

An agent's model is its [[agents]] `model = "..."`, or the --model / -m its runtime command names.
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


def model_of(cfg, name):
    """The model id an agent runs, or ""."""
    entry = next((a for a in cfg["agents"] if a.get("name") == name.split("/")[0]), {})
    if entry.get("model"):
        return entry["model"]
    command = cfg["runtimes"].get(entry.get("runtime", ""), "")
    m = re.search(r"(?:--model[ =]|(?<!\S)-m )(\S+)", command)
    return m.group(1).strip("'\"") if m else ""


def score(cfg, model):
    """(score, the benchmark's name for it) for a model id, or (None, None) if unknown."""
    if not model:
        return None, None
    want = tokens(model)
    scores = dict(table()["scores"])
    scores.update({k: float(v) for k, v in (cfg.get("models") or {}).items()})
    best = None
    for name, value in scores.items():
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
    flag = {"claude": "--model", "codex": "-m", "gemini": "-m"}.get(Path(tool).name)
    if not flag or "{prompt_q}" not in command:
        return command
    return command.replace("{prompt_q}", f"{flag} {model} {{prompt_q}}", 1)
