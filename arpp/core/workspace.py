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


def read_or_none(p):
    return p.read_bytes() if p.is_file() else None


def merge_file(ours, base, theirs, label):
    """Three-way merge of one file's contents (bytes or None for absent). Returns (merged, conflicted):
    merged is None for a deleted file; on a conflict that git cannot mark up, ours is kept."""
    if theirs == base or ours == theirs:
        return ours, False
    if ours == base:
        return theirs, False
    if ours is None or theirs is None or any(b"\0" in x for x in (ours, base or b"", theirs)):
        return ours, True                       # deleted on one side, or binary: keep ours, report it
    with tempfile.TemporaryDirectory() as tmp:
        paths = [Path(tmp) / n for n in ("ours", "base", "theirs")]
        for path, data in zip(paths, (ours, base or b"", theirs)):
            path.write_bytes(data)
        p = subprocess.run(["git", "merge-file", "-p", "-L", "workspace", "-L", "base", "-L", label,
                            *map(str, paths)], capture_output=True, cwd=tmp)
    if p.returncode < 0 or p.returncode > 127:
        raise Fail(f"git merge-file failed: {p.stderr.decode(errors='replace')[-300:]}")
    return p.stdout, p.returncode > 0


def merge_change(ws, base, theirs, label, dry_run=False):
    """Apply the change from tree `base` to tree `theirs` onto tree `ws` by three-way merge, file
    by file (git merge-file). Conflicts are written into the file with <<<<<<< / >>>>>>> markers.
    Returns (changed paths, conflicted paths). With dry_run, nothing is written."""
    ws, base, theirs = Path(ws), Path(base), Path(theirs)
    changed, conflicts = [], []
    for rel in sorted(files_of(base) | files_of(theirs)):
        b, t = read_or_none(base / rel), read_or_none(theirs / rel)
        if b == t:
            continue
        o = read_or_none(ws / rel)
        merged, conflicted = merge_file(o, b, t, label)
        if conflicted:
            conflicts.append(rel)
        if merged == o:
            continue
        changed.append(rel)
        if dry_run:
            continue
        if merged is None:
            (ws / rel).unlink()
        else:
            (ws / rel).parent.mkdir(parents=True, exist_ok=True)
            (ws / rel).write_bytes(merged)
    return changed, conflicts


def contains_change(tree, base, theirs):
    """Is the change from `base` to `theirs` already part of `tree`?"""
    changed, conflicts = merge_change(tree, base, theirs, "check", dry_run=True)
    return not changed and not conflicts


CONFLICT_MARK = re.compile(rb"^(<<<<<<< workspace|>>>>>>> )", re.M)


def unresolved_conflicts(ws):
    """Files in ws that still hold merge conflict markers."""
    return sorted(rel for rel in files_of(ws) if CONFLICT_MARK.search((Path(ws) / rel).read_bytes()))
