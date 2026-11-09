"""Snapshots, private workspaces, and moving changes between them by three-way merge."""
import hashlib
import re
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
    """The snapshot of version v; fetched through [git] remote if this machine doesn't have it."""
    d = VERSIONS / v
    if not d.exists():
        from . import history
        history.materialize(f"refs/tags/{v}", d)
    return d


def candidate_dir(rel):
    """A checked candidate's snapshot, from the path the ledger records (fetched if need be)."""
    d = ROOT / rel
    if not d.exists():
        from . import history
        history.materialize(f"refs/candidates/{d.name}", d)
    return d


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


def files_of(path):
    """Relative paths of the files in a tree, skipping caches."""
    root = Path(path)
    return {str(p.relative_to(root)) for p in root.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc" and p.name != ".DS_Store"}


def merge_change(ws, base, theirs, label, dry_run=False):
    """Apply the change from tree `base` to tree `theirs` onto tree `ws`: git's three-way merge
    (git merge-tree, so renames and deletions are handled as git does). Conflicts are written into
    the file with <<<<<<< workspace / >>>>>>> <label> markers. Returns (changed paths, conflicted
    paths). With dry_run, nothing is written."""
    from . import history
    merged, ours, conflicts = history.merge(base, ws, theirs)
    changes = history.changed_paths(ours, merged)
    if not dry_run:
        ws = Path(ws)
        for status, rel in changes:
            if status == "D":
                (ws / rel).unlink(missing_ok=True)
                continue
            data = history.blob(merged, rel)
            if rel in conflicts:          # git labels the sides with commit ids; name them instead
                data = re.sub(rb"^<<<<<<< [0-9a-f]{7,64}(:\S*)?$", b"<<<<<<< workspace", data, flags=re.M)
                data = re.sub(rb"^>>>>>>> [0-9a-f]{7,64}(:\S*)?$", b">>>>>>> " + label.encode(), data, flags=re.M)
            (ws / rel).parent.mkdir(parents=True, exist_ok=True)
            if (ws / rel).exists():
                (ws / rel).chmod((ws / rel).stat().st_mode | stat.S_IWUSR)
            (ws / rel).write_bytes(data)
    return [rel for _, rel in changes], conflicts


def contains_change(tree, base, theirs):
    """Is the change from `base` to `theirs` already part of `tree`?"""
    changed, conflicts = merge_change(tree, base, theirs, "check", dry_run=True)
    return not changed and not conflicts


CONFLICT_MARK = re.compile(rb"^(<<<<<<< workspace|>>>>>>> )", re.M)


def unresolved_conflicts(ws):
    """Files in ws that still hold merge conflict markers."""
    return sorted(rel for rel in files_of(ws) if CONFLICT_MARK.search((Path(ws) / rel).read_bytes()))
