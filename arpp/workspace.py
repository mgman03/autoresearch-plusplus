"""Snapshots, private workspaces, and moving changes between them as patches."""
import hashlib
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

from .paths import ROOT, VERSIONS, WORK
from .util import Fail, now

IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")


def workspace(name):
    return WORK / name.replace("/", "--")


def scratch(name):
    """Notes, logs and analysis scripts: outside the workspace, so never part of a snapshot."""
    return WORK / ".scratch" / name.replace("/", "--")


def version_dir(v):
    return VERSIONS / v


def rel_path(p):
    return Path(p).relative_to(ROOT)


def tree_hash(path):
    h = hashlib.sha256()
    for p in sorted(Path(path).rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc" and p.name != ".DS_Store":
            h.update(str(p.relative_to(path)).encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()[:16]


def snapshot(src, dest):
    """Copy src to dest and make it read-only. Returns the content hash."""
    if dest.exists():
        raise Fail(f"snapshot {dest} already exists")
    shutil.copytree(src, dest, ignore=IGNORE)
    for p in dest.rglob("*"):
        if p.is_file():
            p.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    return tree_hash(dest)


def writable_copy(src, dest):
    shutil.copytree(src, dest, ignore=IGNORE)
    for p in dest.rglob("*"):
        p.chmod(p.stat().st_mode | stat.S_IWUSR)


def backup(ws):
    """Move a workspace aside (never delete an agent's work). Returns the backup path."""
    dest = ws.parent / f".{ws.name}.bak-{now():%Y%m%dT%H%M%S%f}"
    shutil.move(ws, dest)
    return dest


def fresh_workspace(ws, version):
    """Replace ws with a writable copy of `version`, backing up whatever was there."""
    old = backup(ws) if ws.exists() else None
    ws.parent.mkdir(parents=True, exist_ok=True)
    writable_copy(version_dir(version), ws)
    return old


def tree_diff(old, new):
    """Unified diff from directory `old` to directory `new`, with paths relative to them."""
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(old, Path(tmp) / "a", ignore=IGNORE)
        shutil.copytree(new, Path(tmp) / "b", ignore=IGNORE)
        return subprocess.run(["/usr/bin/env", "diff", "-ruN", "a", "b"], cwd=tmp,
                              capture_output=True, text=True).stdout


def apply_patch(ws, patch):
    """Apply a tree_diff patch to ws. Returns (clean, patch output); conflicts leave *.rej files."""
    if not patch:
        return True, ""
    p = subprocess.run(["patch", "-p1", "-E", "--forward", "-d", str(ws)], input=patch,
                       capture_output=True, text=True)
    out = p.stdout.strip()
    if "Binary files" in patch:
        out += "\n(binary file changes are not carried over by patches; copy them by hand)"
    return p.returncode == 0, out
