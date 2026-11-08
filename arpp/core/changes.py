"""Describing a change exactly, so agents can judge it without reading the whole diff: per
file, the lines added and removed, the functions it changed or added (Python), and the
tests it added. Built from the files themselves, so it is never wrong; the diff stays one
command away."""
import ast
import hashlib
import re
import shlex
import subprocess
import sys
from pathlib import Path

from .paths import ROOT, STATE
from .workspace import tree_diff


def changed_lines(patch):
    """{file: set of line numbers in the old version touched by the patch} (insertions count
    as touching the line they are inserted before)."""
    out, path, old = {}, None, 0
    for line in patch.splitlines():
        if line.startswith("--- "):
            path = None
        elif line.startswith("+++ "):
            path = line[4:].split("\t")[0].split("/", 1)[-1]
            out.setdefault(path, set())
        elif line.startswith("@@"):
            old = int(re.match(r"@@ -(\d+)", line).group(1))
        elif path is not None and line[:1] == "-":
            out[path].add(old)
            old += 1
        elif path is not None and line[:1] == "+":
            out[path].add(old)
        elif path is not None and line[:1] == " ":
            old += 1
    return out


def functions_touched(source, lines):
    """Names of the functions/classes (innermost) whose bodies contain any of `lines`."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    spans = [(n.lineno, n.end_lineno, n.name) for n in ast.walk(tree)
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    names = set()
    for ln in lines:
        inside = [s for s in spans if s[0] <= ln <= s[1]]
        names.add(min(inside, key=lambda s: s[1] - s[0])[2] + "()" if inside else "module level")
    return names


def edited_lines(patch):
    """{file: old line numbers a change edits}: removed lines, and for inserted lines the line
    they follow, so code added just above a function doesn't count as changing it."""
    out, path, old = {}, None, 0
    for line in patch.splitlines():
        if line.startswith("--- "):
            path = None
        elif line.startswith("+++ "):
            path = line[4:].split("\t")[0].split("/", 1)[-1]
            out.setdefault(path, set())
        elif line.startswith("@@"):
            old = int(re.match(r"@@ -(\d+)", line).group(1))
        elif path is not None and line[:1] == "-":
            out[path].add(old)
            old += 1
        elif path is not None and line[:1] == "+":
            out[path].add(old - 1)
        elif path is not None and line[:1] == " ":
            old += 1
    return out


def defined_names(source):
    """Top-level and nested function/class names defined in Python source (empty if it doesn't parse)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    return {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}


def file_counts(patch):
    """{file: [lines added, lines removed]} from a tree_diff patch."""
    out, path = {}, None
    for line in patch.splitlines():
        if line.startswith("+++ "):
            path = line[4:].split("\t")[0].split("/", 1)[-1]
            out.setdefault(path, [0, 0])
        elif line.startswith("--- ") or line.startswith("diff "):
            path = None if line.startswith("diff ") else path
        elif path and line[:1] == "+":
            out[path][0] += 1
        elif path and line[:1] == "-":
            out[path][1] += 1
    return out


def change_summary(base, cand, patch=None):
    """Lines describing the change from tree `base` to tree `cand`, one per file, plus a total."""
    patch = tree_diff(base, cand) if patch is None else patch
    if not patch.strip():
        return ["no changes"]
    counts, touched = file_counts(patch), edited_lines(patch)
    lines, tests, total = [], [], [0, 0]
    for path, (add, rem) in sorted(counts.items()):
        total[0] += add
        total[1] += rem
        b, c = Path(base) / path, Path(cand) / path
        parts = [f"{path}: +{add} -{rem}" + (" (new file)" if not b.exists() else " (deleted)" if not c.exists() else "")]
        if path.endswith(".py") and c.exists():
            old_src = b.read_text(errors="replace") if b.exists() else ""
            old, new = defined_names(old_src), defined_names(c.read_text(errors="replace"))
            added = sorted(new - old)
            changed = sorted(n.rstrip("()") for n in functions_touched(old_src, touched.get(path, set()))
                             if n != "module level" and n.rstrip("()") in new)
            test_file = "test" in Path(path).name.lower()     # in a test file, new classes are tests too
            tests += [n for n in added if n.startswith("test") or (test_file and n[:1].isupper())]
            added = [n for n in added if not (n.startswith("test") or (test_file and n[:1].isupper()))]
            if changed:
                parts.append("changed " + ", ".join(f"{n}()" for n in changed))
            if added:
                parts.append("new " + ", ".join(f"{n}()" for n in added))
            removed = sorted(old - new)
            if removed:
                parts.append("removed " + ", ".join(f"{n}()" for n in removed))
        lines.append(" · ".join(parts))
    if tests:
        lines.append(f"tests added: {', '.join(tests)}")
    elif not any(re.search(r"test", p, re.I) for p in counts):
        lines.append("no test files changed")
    lines.append(f"total: {len(counts)} file(s), +{total[0]} -{total[1]}")
    return lines


def model_summary(cfg, patch):
    """A few sentences about a change from [summary] command (a small model), or None when no
    command is set or it fails. It reads the diff on stdin and prints the summary. Cached per
    diff. Always shown labelled and next to the exact summary, never instead of the diff:
    models get details wrong."""
    cmd = cfg["summary"]["command"].strip()
    if not cmd or not patch.strip():
        return None
    cache = STATE / "summaries" / f"{hashlib.sha256((cmd + patch).encode()).hexdigest()[:20]}.txt"
    if cache.exists():
        return cache.read_text()
    from . import ledger
    c = ledger.client()
    if c:                              # the server runs it: an agent's sandbox may block the model
        try:
            return c.call("summary", patch=patch)
        except ledger.Fail:
            pass
    try:
        cmd = cmd.replace("{arpp}", str(Path(__file__).resolve().parent.parent))   # the arpp package
        p = subprocess.run(shlex.split(cmd), input=patch[: cfg["summary"]["max_chars"]], capture_output=True,
                           text=True, timeout=cfg["summary"]["timeout_s"], cwd=ROOT)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"arpp: [summary] command failed ({type(e).__name__}); showing the exact summary only", file=sys.stderr)
        return None
    text = " ".join(p.stdout.split())
    if p.returncode != 0 or not text:
        why = (p.stderr.strip().splitlines() or [""])[-1][:160]
        print(f"arpp: [summary] command failed (exit {p.returncode}{': ' + why if why else ''}); showing the exact "
              "summary only", file=sys.stderr)
        return None
    text = text[:700]
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(text)
    return text
